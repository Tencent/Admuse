"""Hash-bound technical verification, explicit visual approval and downstream files."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from jsonschema import Draft202012Validator
from PIL import Image

from ..common import ArtError, SKILL_ROOT, atomic_copy, atomic_write, digest_file, load_json, write_json
from ..quality.glb import inspect_glb
from .contracts import asset_key, digest

# Candidate packages may omit browser/review proof. Everything else — missing
# files, opaque sprites, corrupt GLBs, coverage gaps — is a hard refuse.
CANDIDATE_SOFT_FAILURES = frozenset({'proof_unbound', 'proof_stale'})
# Shared wall-clock budget for all Khronos GLB validations in one verify().
GLB_VALIDATION_BUDGET_SECONDS = 120.0

LOADER = """// Generated loader: file paths are relative to this module, never to the page.
export async function loadAssets(base = new URL('./', import.meta.url)) {
  base = new URL(base, import.meta.url);
  const manifest = await fetch(new URL('manifest.json', base)).then(r => {if (!r.ok) throw Error(r.status); return r.json();});
  const assets = new Map(manifest.assets.map(a => [a.key, a]));
  const images = new Map();
  const get = (id, state = 'normal') => { const a = assets.get(state === 'normal' ? id : `${id}__${state}`); if (!a) throw Error(`Missing asset ${id}/${state}`); return a; };
  const image = async (id, state = 'normal') => { const a = get(id, state); if (a.type === 'model') throw Error('Use model() for GLB'); if (!images.has(a.key)) images.set(a.key, new Promise((resolve,reject) => {const im = new Image(); im.onload = () => resolve(im); im.onerror = reject; im.src = new URL(a.file,base).href;})); return images.get(a.key); };
  const draw = async (ctx,id,x,y,state='normal',scale=1) => {const a=get(id,state),im=await image(id,state); const [w,h]=a.logical_size; ctx.drawImage(im,x-a.pivot[0]*w*scale,y-a.pivot[1]*h*scale,w*scale,h*scale);};
  const model = async id => {const a=get(id); if(a.type!=='model') throw Error(`Asset ${id} is ${a.type}, not a GLB; use image()/draw()`); let mod; try {mod = await import(new URL('vendor/gltf-loader.js',base).href);} catch (e) {throw Error(`Asset ${id} is a GLB but this bundle has no vendor/gltf-loader.js; re-run the skill so 3D assets ship with their loader`);} const gltf=await new mod.GLTFLoader().loadAsync(new URL(a.file,base).href); gltf.scene.userData.asset={key:a.key,bounds:a.model?.bounds,collider:a.model?.collider,units:a.model?.units,up_axis:a.model?.up_axis}; return gltf;};
  return {manifest,assets,get,image,draw,model,base};
}
"""


def inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ArtError('path_invalid', relative)
    return path


def image_record(asset, rendered, bundle: Path):
    key = asset_key(asset)
    path = bundle / 'images' / (key + '.png')
    source = Path(rendered['files']['image'])
    if asset['chain'] == 'code2image' and asset['type'] != 'background':
        # Code SVG already has real alpha. Reserve a small, explicit safe canvas
        # margin for filter tails; this is not background removal of model art.
        from PIL import ImageOps
        import io
        with Image.open(source) as original:
            rgba = original.convert('RGBA')
            width, height = asset['size']
            margin = max(2, min(8, min(width, height) // 12))
            contained = ImageOps.contain(rgba, (width - 2*margin, height - 2*margin), Image.Resampling.LANCZOS)
            canvas = Image.new('RGBA', (width, height), (0,0,0,0))
            canvas.alpha_composite(contained, ((width-contained.width)//2, (height-contained.height)//2))
            data = io.BytesIO()
            canvas.save(data, 'PNG')
            atomic_write(path, data.getvalue())
            rendered = {**rendered, 'provenance': {**rendered.get('provenance', {}),
                        'renderer': 'code2image', 'source_sha256': digest_file(source),
                        'normalization': 'native_alpha_safe_canvas', 'margin': margin}}
    else:
        atomic_copy(source, path)
    with Image.open(path) as image:
        rgba = image.convert('RGBA')
        size = list(image.size)
        bbox = rgba.getchannel('A').getbbox()
        transparent = rgba.getchannel('A').getextrema()[0] < 255
    provenance = rendered.get('provenance', {'renderer': 'code2image'})
    if asset['chain'] == 'image_model':
        # Model-chain provenance nests these under `image_model`; accept either
        # shape so the two backends cannot drift apart.
        detail = provenance.get('image_model') or {}
        merged = {**detail, **provenance}
        for field in ('api_called', 'response_sha256', 'prompt_sha256'):
            if not merged.get(field):
                raise ArtError('model_evidence_missing',
                               f"{asset_key(asset)}: image_model provenance needs {field}")
        requested = (rendered.get('metadata') or {}).get('model')
        if not merged.get('model'):
            if not requested:
                raise ArtError('model_identity_missing',
                               f"{asset_key(asset)}: the ingest step must record which image model "
                               f"produced the sheet; pass --model")
            merged['model'] = requested
        provenance = merged
    return {
        'key': key, 'id': asset['key'], 'state': asset.get('state', 'normal'), 'type': asset['type'],
        'semantic': asset.get('code', {}).get('params', {}) if asset['chain'] == 'code2image' else {'description': asset.get('model', {}).get('prompt', '')},
        # What downstream does with this file. A textless button base and a
        # finished button look alike in a contact sheet but must not be reviewed
        # by the same standard.
        **({'purpose': asset['purpose']} if asset.get('purpose') else {}),
        'file': str(path.relative_to(bundle)), 'sha256': digest_file(path), 'bytes': path.stat().st_size,
        'source': 'image_model' if asset['chain'] == 'image_model' else 'code_render',
        'provenance': provenance,
        'logical_size': asset['size'], 'pixel_size': size, 'pivot': asset.get('pivot', [0.5, 0.5]),
        # A declared facing is a machine-checkable delivery contract; recording it
        # lets downstream rotate/animate by intent instead of inspecting pixels.
        **({'facing': asset['facing']} if asset.get('facing') else {}),
        # The PNG remains on its common logical canvas. Atlas must not reinterpret visible bbox as trim.
        'alpha_bbox': list(bbox) if bbox else None, 'trim_offset': [0, 0], 'source_size': size,
        'background_mode': 'transparent' if transparent else 'opaque',
    }


def model_record(asset, rendered, bundle):
    key = asset_key(asset)
    path = bundle / 'models' / (key + '.glb')
    atomic_copy(Path(rendered['files']['glb']), path)
    # Keep one preview render in the bundle. Without it a 3D asset is invisible
    # to the single-pass visual review, and the delivered GLB has no thumbnail.
    previews, main_preview = {}, None
    for role, source in sorted(rendered['files'].items()):
        if not role.startswith('preview_'):
            continue
        view = role[len('preview_'):]
        target = bundle / 'previews' / f'{key}__{view}.png'
        atomic_copy(Path(source), target)
        previews[view] = str(target.relative_to(bundle))
        main_preview = main_preview or previews[view]
    return {'key': key, 'id': asset['key'], 'state': asset.get('state', 'normal'), 'type': 'model',
            'file': str(path.relative_to(bundle)), 'sha256': digest_file(path), 'bytes': path.stat().st_size,
            'source': 'code_render', 'provenance': rendered.get('provenance', {'builder': 'blender'}),
            **({'purpose': asset['purpose']} if asset.get('purpose') else {}),
            'model': rendered.get('model') or {}, 'previews': previews, 'preview': main_preview}


VENDOR_LOADER = SKILL_ROOT / 'vendor' / 'gltf-loader.js'
VENDOR_THREE = SKILL_ROOT / 'vendor' / 'three.module.js'


def vendor_loader(bundle: Path) -> dict | None:
    """Ship the browser 3D runtime that assets.js and qa actually import.

    `model()` needs gltf-loader.js, and proving a GLB really renders needs
    three.module.js. Shipping only the loader let a 3D bundle load but made any
    real render impossible to verify.
    """
    if not VENDOR_LOADER.is_file():
        return None
    target = bundle / 'vendor' / 'gltf-loader.js'
    atomic_copy(VENDOR_LOADER, target)
    shipped = {'file': 'vendor/gltf-loader.js', 'sha256': digest_file(target),
               'bytes': target.stat().st_size}
    if VENDOR_THREE.is_file():
        three = bundle / 'vendor' / 'three.module.js'
        atomic_copy(VENDOR_THREE, three)
        shipped['three'] = {'file': 'vendor/three.module.js',
                            'sha256': digest_file(three), 'bytes': three.stat().st_size}
    return shipped


def write_manifest(plan, assets, bundle):
    manifest = {'schema_version': '3.0', 'generator': 'code2image-art-assets/4.0.0', 'run_id': plan['run_id'],
                'plan_digest': plan['_digest'], 'status': 'candidate', 'assets': sorted(assets, key=lambda a: a['key'])}
    if any(asset['type'] == 'model' for asset in assets):
        # Only 3D bundles need the loader; do not ship 366 KB of dead weight to
        # pure-2D runs that will never call model().
        manifest['gltf_loader'] = vendor_loader(bundle)
    write_json(bundle / 'manifest.json', manifest)
    atomic_write(bundle / 'assets.js', LOADER.encode())
    atomic_write(bundle / 'HANDOFF.md', (
        '# Playable assets\n\nServe this folder through HTTP. Import `loadAssets` from `./assets.js`; await `image(id,state)` or `model(id)` before rendering.\n'
        'Images use logical_size and pivot, with a common untrimmed state canvas. `draw(ctx,id,x,y,state,scale)` handles their anchor.\n'
        'Use manifest keys rather than guessed filenames. Standalone images remain available even with an atlas.\n'
        'GLB uses the supplied model bounds/coordinate contract; preview PNGs are not interactive models. The local GLTFLoader vendor is required for model().\n'
        'Production approval requires checks.json plus review.json bound to current file hashes. A candidate is not approved art.\n'
    ).encode())
    return manifest


def _load_thumb(path: Path, attempts: int = 3):
    """Read one thumbnail, retrying transient decode failures.

    A single unreadable file (a shared-disk artifact mid-flush, a truncated
    write) used to abort the whole contact sheet and mark a finished run as
    failed, even though the asset itself verified fine afterwards. One asset
    must not be able to fail the whole review pass.
    """
    import time
    last = None
    for attempt in range(attempts):
        try:
            with Image.open(path) as im:
                thumb = im.convert('RGBA')
                thumb.load()
                return thumb
        except (OSError, ValueError) as exc:
            last = exc
            time.sleep(0.2 * (attempt + 1))
    raise last


def _contact_sheet_font(size=15):
    """Font for the review sheet, using the same candidates as the renderer.

    A missing font must not break the whole review pass: labels fall back to the
    bitmap default, which is ugly but still identifies assets.
    """
    from PIL import ImageFont
    from .code_backend import FONT_CANDIDATES, CCJK_FONT_CANDIDATES
    for path in tuple(FONT_CANDIDATES) + tuple(CCJK_FONT_CANDIDATES):
        try:
            if Path(path).is_file():
                return ImageFont.truetype(str(path), size)
        except (OSError, ValueError):
            continue
    return None


def build_contact_sheet(bundle, manifest, *, columns=6, cell=200, label_height=40):
    """Render every delivered asset into one labelled sheet for a single look.

    Reviewing 20 PNGs one call at a time costs 5x13-22s of model latency; one
    sheet costs one call. Labels are drawn so a reviewer can name keys without
    cross-referencing the manifest.

    A file that cannot be decoded is drawn as UNREADABLE instead of aborting the
    sheet: the rest of the bundle still gets reviewed, and the failure is
    reported in `skipped` rather than hidden.
    """
    from PIL import Image, ImageDraw
    entries = []
    for asset in manifest['assets']:
        if asset['type'] == 'model':
            preview = asset.get('preview')
            if preview:
                entries.append({**asset, 'file': preview})
        else:
            entries.append(asset)
    if not entries:
        return None
    rows = (len(entries) + columns - 1) // columns
    width = columns * cell
    height = rows * (cell + label_height)
    sheet = Image.new('RGBA', (width, height), (32, 32, 36, 255))
    draw = ImageDraw.Draw(sheet)
    font = _contact_sheet_font()
    skipped = []
    for index, entry in enumerate(entries):
        row, col = divmod(index, columns)
        x0 = col * cell
        y0 = row * (cell + label_height)
        # Checkerboard makes transparent edges obvious without a separate pass.
        for cy in range(0, cell, 20):
            for cx in range(0, cell, 20):
                shade = (58, 58, 62, 255) if (cx // 20 + cy // 20) % 2 else (44, 44, 48, 255)
                draw.rectangle([x0 + cx, y0 + cy, x0 + cx + 19, y0 + cy + 19], fill=shade)
        path = bundle / entry['file']
        if not path.is_file():
            draw.text((x0 + 6, y0 + cell // 2), 'MISSING', fill=(255, 80, 80), font=font)
            skipped.append({'key': entry['key'], 'file': entry['file'], 'reason': 'missing'})
            continue
        try:
            thumb = _load_thumb(path)
        except (OSError, ValueError) as exc:
            draw.text((x0 + 6, y0 + cell // 2), 'UNREADABLE', fill=(255, 140, 60), font=font)
            skipped.append({'key': entry['key'], 'file': entry['file'],
                            'reason': 'unreadable', 'detail': str(exc)[:200]})
            continue
        thumb.thumbnail((cell - 8, cell - 8), Image.Resampling.LANCZOS)
        sheet.alpha_composite(thumb, (x0 + (cell - thumb.width) // 2,
                                      y0 + (cell - thumb.height) // 2))
        draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], outline=(90, 90, 96, 255))
        draw.text((x0 + 5, y0 + cell + 3), entry['key'][:28], fill=(230, 230, 235), font=font)
        # Purpose is the review standard: a textless base with empty space is
        # correct, not a placeholder. Show it beside the key so a reviewer does
        # not have to open the manifest to know what they are judging.
        purpose = (entry.get('purpose') or '').strip()
        if purpose:
            draw.text((x0 + 5, y0 + cell + 3 + 15), purpose[:30], fill=(150, 195, 235), font=font)
    target = bundle / 'contact-sheet.png'
    # Atomic write: a half-written review image is indistinguishable from a
    # corrupt asset to whoever opens it next.
    import io
    buffer = io.BytesIO()
    sheet.save(buffer, 'PNG', optimize=True)
    atomic_write(target, buffer.getvalue())
    return {'path': target, 'entries': len(entries), 'skipped': skipped}


def build_atlas(bundle, manifest, max_size=2048):
    """Return the manifest with atlas entries filled in, or unchanged if empty."""
    from ..packaging import build_atlas as old_atlas
    entries = [a for a in manifest['assets'] if a['type'] in {'sprite', 'ui'}]
    if not entries:
        return manifest
    atlas = old_atlas(entries, bundle, max_size=max_size, padding=4, extrude=1)
    write_json(bundle / 'atlas.json', atlas)
    for page in atlas['pages']:
        for key, frame in page['frames'].items():
            next(a for a in entries if a['key'] == key)['atlas'] = {'file': page['file'], **frame}
    manifest['atlas'] = atlas
    write_json(bundle / 'manifest.json', manifest)
    return manifest


def binding(bundle, manifest):
    """Hash everything that constitutes the delivered art.

    The contact sheet is deliberately excluded: it is a review aid regenerated
    from the assets, so leaving it in meant regenerating a preview silently
    invalidated a visual review that had already looked at the same pixels.
    """
    files = {}
    # Excluded: the manifest/checks/review describe the bundle rather than being
    # art, the contact sheet is a regenerable review aid, and any proof written
    # inside the bundle would change the digest it is supposed to certify.
    excluded = {'manifest.json', 'checks.json', 'review.json', 'contact-sheet.png',
                'proof.json', 'runtime-proof.json'}
    for path in sorted(bundle.rglob('*')):
        if not path.is_file() or path.name in excluded:
            continue
        if path.relative_to(bundle).as_posix() in excluded:
            continue
        files[path.relative_to(bundle).as_posix()] = digest_file(path)
    return digest({'plan_digest': manifest['plan_digest'], 'assets': manifest['assets'], 'files': files})


def validate_glb(path, validator, *, timeout=None, deadline=None):
    """Run the Khronos glTF validator against one GLB.

    `timeout` is the hard cap for this single subprocess. When `deadline` is
    given (monotonic clock), the effective timeout is the remaining budget so
    a stuck model cannot consume a fresh 120s while siblings wait.
    """
    if not validator or not Path(validator).is_file():
        return {'ok': False, 'reason': 'khronos_validator_missing'}
    if timeout is None:
        timeout = 120.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {'ok': False, 'reason': 'validator_timeout',
                    'detail': 'shared GLB validation budget exhausted', 'error': ''}
        timeout = max(0.5, min(float(timeout), remaining))
    from ..backends.blender_probe import _environment
    command = ['node', str(validator), str(path)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, env=_environment())
    except subprocess.TimeoutExpired as exc:
        stdout = (exc.stdout or b'')
        stderr = (exc.stderr or b'')
        if isinstance(stdout, bytes):
            stdout = stdout.decode('utf-8', errors='replace')
        if isinstance(stderr, bytes):
            stderr = stderr.decode('utf-8', errors='replace')
        return {'ok': False, 'reason': 'validator_timeout',
                'detail': f'timed out after {timeout:.1f}s',
                'error': stderr[-1000:], 'stdout': stdout[-8000:]}
    detail = {}
    try:
        detail = json.loads(proc.stdout)
    except ValueError:
        detail = {}
    errors = ((detail.get('issues') or {}).get('numErrors'))
    return {'ok': proc.returncode == 0 and errors in (0, None),
            'errors': errors, 'validator': detail.get('validatorVersion'),
            'detail': proc.stdout[-8000:], 'error': proc.stderr[-1000:]}


def _failure_code(failure: str) -> str:
    """Machine code for a top-level or rolled-up per-asset failure string."""
    if not failure:
        return ''
    head, _, rest = failure.partition(':')
    # Per-asset rollup is `key:reason` or `key:reason:detail`.
    if rest and head not in CANDIDATE_SOFT_FAILURES and not head.startswith((
            'manifest_schema', 'required_asset_coverage', 'plan_changed',
            'gltf_loader', 'three_runtime', 'atlas_', 'delivery_byte',
            'proof_')):
        return rest.split(':', 1)[0]
    return head


def candidate_hard_failures(report: dict) -> list[str]:
    """Failures that must block `--candidate` (missing/corrupt/opaque art)."""
    hard = []
    for failure in report.get('failures') or []:
        if _failure_code(failure) in CANDIDATE_SOFT_FAILURES:
            continue
        hard.append(failure)
    for entry in report.get('assets') or []:
        if entry.get('technical_pass'):
            continue
        for reason in entry.get('reasons') or []:
            rolled = f"{entry.get('key', '?')}:{reason}"
            if rolled not in hard and reason not in CANDIDATE_SOFT_FAILURES:
                hard.append(rolled)
    return hard


def verify(bundle: Path, plan: dict, *, runtime_proof: dict | None = None, validator=None) -> dict:
    manifest = load_json(bundle / 'manifest.json')
    failures = []
    schema_errors = list(Draft202012Validator(load_json(SKILL_ROOT / 'assets/schemas/delivery.schema.json')).iter_errors(manifest))
    if schema_errors:
        failures.append('manifest_schema: ' + schema_errors[0].message)
    expected = {asset_key(dict(asset, state=state)) for asset in plan['assets'] for state in asset.get('states', ['normal'])}
    actual = [a['key'] for a in manifest['assets']]
    if set(actual) != expected or len(actual) != len(set(actual)):
        failures.append('required_asset_coverage')
    if manifest['plan_digest'] != plan['_digest']:
        failures.append('plan_changed')
    # Downstream loads GLB through model(), which needs the vendored loader in
    # the same bundle. A missing loader is a delivery failure, not a warning.
    has_models = any(a['type'] == 'model' for a in manifest['assets'])
    if has_models:
        loader = bundle / 'vendor' / 'gltf-loader.js'
        if not loader.is_file():
            failures.append('gltf_loader_missing')
        else:
            declared = manifest.get('gltf_loader') or {}
            if declared.get('sha256') and declared['sha256'] != digest_file(loader):
                failures.append('gltf_loader_changed')
        # Without the runtime module a browser cannot render the GLB, so any
        # claim of runtime-rendered 3D would be unprovable.
        three = bundle / 'vendor' / 'three.module.js'
        declared_three = (manifest.get('gltf_loader') or {}).get('three') or {}
        if not three.is_file():
            failures.append('three_runtime_missing')
        elif declared_three.get('sha256') and declared_three['sha256'] != digest_file(three):
            failures.append('three_runtime_changed')
    if schema_errors:
        report = {'schema_version':'3.0','technical_pass':False,'runtime_loaded':False,'visual_reviewed':False,'release_approved':False,'failures':failures,'assets':[]}
        write_json(bundle / 'checks.json', report)
        return report
    expected_items = {asset_key(dict(a, state=s)): dict(a,state=s) for a in plan['assets'] for s in a.get('states',['normal'])}
    per_asset = []
    validation_deadline = time.monotonic() + GLB_VALIDATION_BUDGET_SECONDS
    for asset in manifest['assets']:
        reasons = []
        expected_item = expected_items.get(asset['key'])
        if expected_item:
            expected_source = 'image_model' if expected_item['chain'] == 'image_model' else 'code_render'
            if asset['type'] != expected_item['type'] or asset['source'] != expected_source or asset['state'] != expected_item['state']:
                reasons.append('plan_type_state_source_disagree')
            if asset['type'] != 'model' and (asset['logical_size'] != expected_item['size'] or asset['pivot'] != expected_item['pivot']):
                reasons.append('plan_size_pivot_disagree')
        path = inside(bundle, asset['file'])
        if not path.is_file() or digest_file(path) != asset['sha256'] or path.stat().st_size != asset['bytes']:
            reasons.append('file_missing_or_changed')
        elif asset['type'] == 'model':
            try:
                inspect_glb(path)
                from ..quality.model_contract import glb_triangles
                triangles = glb_triangles(path)
                if triangles > plan.get('target', {}).get('max_triangles', 10000):
                    reasons.append('triangle_budget')
                result = validate_glb(path, validator, deadline=validation_deadline)
                if not result['ok']:
                    # A GLB that no validator has inspected is not a delivery;
                    # downstream WebGL cannot diagnose a malformed container.
                    # Keep validator stdout/stderr so the report names the cause
                    # instead of a bare generic code.
                    code = result.get('reason') or 'khronos_validation_failed'
                    detail = (result.get('error') or result.get('detail') or '').strip()
                    if detail:
                        # Collapse whitespace so CANDIDATE.md stays one line.
                        detail = ' '.join(detail.split())[:400]
                        reasons.append(f'{code}:{detail}')
                    else:
                        reasons.append(code)
                if not asset['model'].get('bounds'):
                    reasons.append('model_bounds_missing')
            except (ArtError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                reasons.append(str(exc))
        else:
            try:
                with Image.open(path) as image:
                    image.load()
                    if list(image.size) != asset['pixel_size'] or list(image.size) != asset['logical_size']:
                        reasons.append('image_dimensions')
                    alpha = image.convert('RGBA').getchannel('A')
                    bbox = alpha.getbbox()
                    if not bbox or list(bbox) != asset['alpha_bbox']:
                        reasons.append('alpha_bbox_changed')
                    if asset['type'] != 'background':
                        if alpha.getextrema()[0] != 0 or bbox == (0, 0, image.width, image.height):
                            reasons.append('subject_not_transparent_or_clipped')
                        # A source sheet is a production intermediate, not art. It is
                        # opaque, and shipping it as a sprite means matting never ran.
                        if alpha.getextrema()[0] == 255:
                            reasons.append('sheet_delivered_as_sprite')
            except OSError as exc:
                reasons.append(f'image_unreadable:{exc}')
            if asset['source'] == 'image_model':
                provenance = asset['provenance']
                serialized = str(provenance).lower()
                if 'fixture' in serialized or 'unknown' in serialized or '0' * 64 in serialized:
                    reasons.append('model_provenance_not_real')
                model_detail = provenance.get('image_model', {})
                if model_detail.get('api_called') is not True:
                    reasons.append('real_model_call_evidence_missing')
                for field in ['model','prompt_sha256','response_sha256','source_image_sha256']:
                    value = model_detail.get(field)
                    if not value or value == 'unknown' or value == '0'*64:
                        reasons.append('model_evidence_missing:' + field)
                if not provenance.get('sheet_sha256'):
                    reasons.append('sheet_provenance_missing')
        proof = (runtime_proof or {}).get('assets', {}).get(asset['key'], {})
        # Rendering must be observed, not inferred from a successful load: a GLB
        # whose scene graph parses has not been drawn.
        runtime_ok = bool(proof.get('sha256') == asset['sha256']
                          and proof.get('loaded') is True
                          and proof.get('rendered') is True)
        per_asset.append({'key': asset['key'], 'technical_pass': not reasons,
                          'reasons': reasons, 'runtime_loaded': runtime_ok})
    if manifest.get('atlas'):
        atlas = manifest['atlas']
        atlas_keys = set()
        for page in atlas['pages']:
            path = inside(bundle, page['file'])
            if not path.is_file():
                failures.append('atlas_missing')
                continue
            with Image.open(path) as image:
                if list(image.size) != page['size']:
                    failures.append('atlas_size')
                rectangles = []
                for key, frame in page['frames'].items():
                    x, y, w, h = frame['frame']
                    if key in atlas_keys or not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
                        failures.append('atlas_frame')
                    for ox,oy,ow,oh in rectangles:
                        if x < ox+ow and ox < x+w and y < oy+oh and oy < y+h:
                            failures.append('atlas_overlap')
                    rectangles.append((x,y,w,h))
                    source_asset = next((a for a in manifest['assets'] if a['key'] == key), None)
                    if source_asset and inside(bundle, source_asset['file']).is_file():
                        with Image.open(inside(bundle, source_asset['file'])) as source_image:
                            if image.crop((x,y,x+w,y+h)).convert('RGBA').tobytes() != source_image.convert('RGBA').tobytes():
                                failures.append('atlas_reconstruction:' + key)
                    atlas_keys.add(key)
        if atlas_keys != {a['key'] for a in manifest['assets'] if a['type'] in {'sprite', 'ui'}}:
            failures.append('atlas_coverage')
    size = sum(p.stat().st_size for p in bundle.rglob('*') if p.is_file())
    if size > plan['budget']['max_delivery_bytes']:
        failures.append('delivery_byte_budget')
    # Roll every per-asset reason into the top-level list. Leaving them only on
    # assets produced `technical_pass: false` with `failures: []`, which made
    # CANDIDATE.md claim "Failures: none" while models had failed checks.
    for entry in per_asset:
        for reason in entry.get('reasons') or []:
            rolled = f"{entry['key']}:{reason}"
            if rolled not in failures:
                failures.append(rolled)
    bundle_digest = binding(bundle, manifest)
    review = load_json(bundle / 'review.json') if (bundle / 'review.json').exists() else {}
    reviewed = bool(review.get('bundle_digest') == bundle_digest and review.get('plan_digest') == plan['_digest'] and review.get('decision') == 'approved' and review.get('reviewer') in {'human', 'vlm'})
    # A proof must name the bundle digest it was collected against, and it must
    # match. An absent digest is rejected too: otherwise older or truncated proof
    # files could approve a bundle whose loader has since changed.
    proof_failures = []
    if runtime_proof:
        declared = runtime_proof.get('bundle_digest')
        if not declared:
            proof_failures.append('proof_unbound')
        elif declared != bundle_digest:
            proof_failures.append('proof_stale')
        if proof_failures:
            failures.extend(proof_failures)
            # Evidence that is not bound to this bundle proves nothing, so it must
            # not be reported as a successful runtime load either.
            for entry in per_asset:
                entry['runtime_loaded'] = False
    # Soft proof codes do not make the art itself technically unfit; they only
    # block release_approved. Hard failures (coverage, files, GLB, alpha) do.
    hard_failures = [f for f in failures if _failure_code(f) not in CANDIDATE_SOFT_FAILURES]
    technical = not hard_failures and all(a['technical_pass'] for a in per_asset)
    loaded = bool(runtime_proof) and all(a['runtime_loaded'] for a in per_asset) and not proof_failures
    status = 'approved' if technical and loaded and reviewed else 'technical_pass' if technical else 'candidate'
    report = {'schema_version': '3.0', 'technical_pass': technical, 'runtime_loaded': loaded,
              'visual_reviewed': reviewed, 'release_approved': status == 'approved', 'failures': failures,
              'assets': per_asset, 'bundle_digest': bundle_digest, 'delivery_bytes': size}
    manifest['status'] = status
    manifest['bundle_digest'] = bundle_digest
    write_json(bundle / 'manifest.json', manifest)
    write_json(bundle / 'checks.json', report)
    return report


def write_visual_review(bundle, plan, evidence):
    manifest = load_json(bundle / 'manifest.json')
    current = binding(bundle, manifest)
    if evidence.get('reviewer') not in {'vlm', 'human'} or not evidence.get('notes'):
        raise ArtError('review_invalid', 'Explicit visual reviewer and actual inspection notes are required')
    if evidence.get('bundle_digest') != current:
        raise ArtError('review_stale', 'Evidence must bind the current bundle_digest')
    items = evidence.get('assets', [])
    by_key = {a['key']: a for a in items}
    if len(items) != len(by_key) or set(by_key) != {a['key'] for a in manifest['assets']}:
        raise ArtError('review_coverage', 'Review must cover every required asset/state')
    for asset in manifest['assets']:
        item = by_key[asset['key']]
        if item.get('sha256') != asset['sha256'] or item.get('viewed') is not True or item.get('decision') not in {'approved', 'rejected'}:
            raise ArtError('review_invalid', 'Explicit per-file viewing, current hash and decision required')
    record = {**evidence, 'schema_version': '3.0', 'plan_digest': plan['_digest'], 'bundle_digest': current,
              'decision': 'approved' if all(i['decision'] == 'approved' for i in items) else 'rejected'}
    write_json(bundle / 'review.json', record)
    return record


def export_candidate(bundle, destination, plan, *, runtime_proof=None, validator=None):
    """Export a package that is explicitly labelled unapproved.

    Running a full build and then being unable to hand anything over is worse than
    shipping a marked candidate: the caller can still integrate and screenshot it,
    while the marker and status keep it from being mistaken for approved art.

    Soft degradation only: missing browser proof or visual review. Hard refuse
    for missing files, corrupt assets, failed transparency, or coverage gaps —
    `--candidate` must not launder unfit art.

    The copied manifest and checks report `candidate` regardless of the source
    bundle's status. A previously approved bundle must not carry its `approved`
    status into a candidate export.
    """
    report = verify(bundle, plan, runtime_proof=runtime_proof, validator=validator)
    hard = candidate_hard_failures(report)
    if hard:
        raise ArtError(
            'candidate_unfit',
            'Candidate export refused: art quality floor failed — ' + '; '.join(hard[:12]))
    if destination.exists():
        raise ArtError('output_not_empty', 'Use a new release directory')
    shutil.copytree(bundle, destination)

    soft = [f for f in report['failures'] if _failure_code(f) in CANDIDATE_SOFT_FAILURES]
    exported_manifest = load_json(destination / 'manifest.json')
    exported_manifest['status'] = 'candidate'
    exported_manifest['candidate_export'] = {
        'source_status': report.get('status') or manifest_status(bundle),
        'technical_pass': report['technical_pass'],
        'runtime_loaded': report['runtime_loaded'],
        'visual_reviewed': report['visual_reviewed'],
        'soft_failures': soft,
    }
    write_json(destination / 'manifest.json', exported_manifest)
    exported_checks = load_json(destination / 'checks.json')
    exported_checks['release_approved'] = False
    exported_checks['status'] = 'candidate'
    exported_checks['candidate_export'] = exported_manifest['candidate_export']
    write_json(destination / 'checks.json', exported_checks)

    (destination / 'CANDIDATE.md').write_text(
        '# Unapproved candidate\n\n'
        f'Technical pass: {report["technical_pass"]}\n'
        f'Browser verified: {report["runtime_loaded"]}\n'
        f'Visually reviewed: {report["visual_reviewed"]}\n'
        f'Soft failures (allowed): {", ".join(soft) or "none"}\n'
        f'Hard failures: none\n'
        f'All failures: {", ".join(report["failures"]) or "none"}\n\n'
        'This package was exported with `pack --candidate`. It is not approved art.\n'
        'Do not publish it as final delivery; run review and qa, then `pack` without\n'
        '`--candidate` to produce a releasable package.\n',
        encoding='utf-8')
    return {'out': str(destination), 'release_approved': False, 'status': 'candidate',
            'technical_pass': report['technical_pass'],
            'runtime_loaded': report['runtime_loaded'],
            'visual_reviewed': report['visual_reviewed'],
            'failures': report['failures'],
            'soft_failures': soft,
            'manifest_status': 'candidate',
            'checks_status': 'candidate',
            'marker': str(destination / 'CANDIDATE.md')}


def manifest_status(bundle: Path) -> str:
    path = bundle / 'manifest.json'
    if not path.is_file():
        return 'unknown'
    try:
        return load_json(path).get('status', 'unknown')
    except (OSError, ValueError):
        return 'unknown'


def missing_evidence(report: dict) -> list[str]:
    """Name the evidence that is absent, not just that release is pending.

    A bare `release_pending` made the caller guess between "re-run qa",
    "record a review" and "fix an asset". The report already knows which.
    """
    missing = []
    if not report.get('technical_pass'):
        detail = ', '.join(report.get('failures') or [])[:300]
        missing.append('technical checks failed: ' + (detail or 'see checks.json'))
    if not report.get('runtime_loaded'):
        missing.append('browser proof is missing: run `qa --proof <outside-bundle>.json`, '
                       'then pass the same file with --proof')
    if not report.get('visual_reviewed'):
        missing.append('visual review is not recorded: fill `review --template` and pass it as --evidence')
    return missing


def pack(bundle, destination, plan, *, runtime_proof, validator=None, embedded=False, archive=False):
    report = verify(bundle, plan, runtime_proof=runtime_proof, validator=validator)
    if not report['release_approved']:
        raise ArtError('release_pending',
                       'Cannot pack yet — ' + '; '.join(missing_evidence(report)))
    if destination.exists():
        raise ArtError('output_not_empty', 'Use a new release directory')
    shutil.copytree(bundle, destination)
    if embedded:
        import base64
        manifest = load_json(bundle / 'manifest.json')
        mapping = {}
        for asset in manifest['assets']:
            mime = 'model/gltf-binary' if asset['type'] == 'model' else 'image/png'
            mapping[asset['key']] = 'data:' + mime + ';base64,' + base64.b64encode(inside(bundle, asset['file']).read_bytes()).decode()
        write_json(destination / 'embedded-assets.json', mapping)
        # This embeds assets, not gameplay or a self-contained loader/HTML.
        if sum(p.stat().st_size for p in destination.rglob('*') if p.is_file()) > plan['budget']['max_delivery_bytes']:
            raise ArtError('budget_delivery', 'Embedded package exceeds delivery budget; candidate retained')
    result = {'out': str(destination), 'release_approved': True}
    if archive:
        result['archive'] = str(_archive(destination))
    return result


def _archive(directory: Path) -> Path:
    """Zip a finished package next to it, so one file can be handed over."""
    target = directory.with_suffix('.zip')
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as bundle_zip:
        for path in sorted(directory.rglob('*')):
            if path.is_file():
                bundle_zip.write(path, path.relative_to(directory).as_posix())
    return target


def _check_evidence(evidence: dict) -> dict:
    """Reject a skeleton that was returned unchanged.

    `review --template` prints placeholder notes and approves every item by
    default. Accepting it back would turn the whole visual gate into a copy-paste
    ritual, which is exactly the failure the command exists to prevent.
    """
    notes = str(evidence.get('notes') or '')
    if '<what you actually saw' in notes or not notes.strip():
        raise ArtError('review_notes_missing',
                       'Fill in what you actually saw; the template placeholder is not evidence')
    for item in evidence.get('assets') or []:
        if '<' in str(item.get('note') or ''):
            raise ArtError('review_note_placeholder', 'Replace the placeholder note with the real observation')
    return evidence


def deliver(bundle, destination, plan, *, evidence, runtime_proof, validator=None,
            archive=False, embedded=False):
    """Record the review, verify, and pack in one call.

    The documented flow was three commands (review, verify, pack) that each
    re-hashed the same bundle. Combining them removes two round trips and, more
    importantly, one class of mistake: packing after changing a file without
    re-recording the review.
    """
    evidence = _check_evidence(evidence)
    record = write_visual_review(bundle, plan, evidence)
    if record['decision'] != 'approved':
        raise ArtError('review_rejected', 'Visual review rejected at least one asset; fix the art first')
    report = verify(bundle, plan, runtime_proof=runtime_proof, validator=validator)
    if not report['release_approved']:
        raise ArtError('release_pending',
                       'Review recorded, but not releasable yet — '
                       + '; '.join(missing_evidence(report)))
    result = pack(bundle, destination, plan, runtime_proof=runtime_proof,
                  validator=validator, embedded=embedded, archive=False)
    if archive:
        result['archive'] = str(_archive(Path(result['out'])))
    result['decision'] = record['decision']
    result['bundle_digest'] = report['bundle_digest']
    return result
