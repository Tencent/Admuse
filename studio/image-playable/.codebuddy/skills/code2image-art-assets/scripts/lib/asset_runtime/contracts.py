"""Validate one public plan; derive bounded code jobs and image sheets internally."""
from __future__ import annotations

import copy
import hashlib
import math
from collections import defaultdict
from pathlib import Path

from jsonschema import Draft202012Validator
from PIL import Image

from ..common import ArtError, SKILL_ROOT, canonical_json, digest_file, load_json

SCHEMA = SKILL_ROOT / 'assets/schemas/asset-plan.schema.json'

# A 3D asset is its own chain, not a flavour of code2image. Downstream loads a
# GLB through model(key), so routing decides whether the delivery is even usable.
CHAIN_CODE = 'code2image'
CHAIN_IMAGE = 'image_model'
CHAIN_MODEL = 'model_3d'
CHAINS = (CHAIN_CODE, CHAIN_IMAGE, CHAIN_MODEL)


def resolve_chain(asset) -> str:
    """Pick the production chain for one asset, refusing ambiguous inputs.

    auto resolution is mechanical: geometry wins over pixels, and a bare type
    never silently degrades a 3D asset into a rendered view.
    """
    declared = asset.get('chain', 'auto')
    code = asset.get('code') or {}
    has_model = bool(code.get('model'))
    if declared == CHAIN_MODEL:
        if asset['type'] != 'model' or not has_model:
            raise ArtError('model_type_required',
                           f"{asset['key']}: chain=model_3d needs type=model plus code.model")
        return CHAIN_MODEL
    if asset['type'] == 'model':
        if not has_model:
            raise ArtError('model_requires_blender',
                           f"{asset['key']}: a 3D asset needs code.model with a recipe, "
                           f"not image_model. A rendered view cannot be loaded as a model.")
        if declared == CHAIN_IMAGE:
            raise ArtError('model_requires_blender',
                           f"{asset['key']}: a 3D asset needs code.model with a recipe, "
                           f"not image_model. A rendered view cannot be loaded as a model.")
        return CHAIN_MODEL
    if has_model:
        raise ArtError('model_type_required',
                       f"{asset['key']}: code.model builds a GLB, so the asset must use "
                       f"type=model; type={asset['type']!r} cannot hold a 3D model")
    if declared in (CHAIN_CODE, CHAIN_IMAGE):
        return declared
    return CHAIN_CODE if (code.get('template') or code.get('svg')) else CHAIN_IMAGE


def digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def asset_key(asset) -> str:
    state = asset.get('state', 'normal')
    return asset['key'] if state == 'normal' else asset['key'] + '__' + state


def validate_plan(plan: dict, base: Path) -> dict:
    def reject_secrets(value):
        if isinstance(value, dict):
            if any(str(k).lower() in {'api_key','authorization','token','password','cookie','headers','secret'} for k in value):
                raise ArtError('secret_in_plan', 'Credentials and request headers must remain in the runtime environment')
            for child in value.values():
                reject_secrets(child)
        elif isinstance(value, list):
            for child in value:
                reject_secrets(child)
    reject_secrets(plan)
    errors = sorted(Draft202012Validator(load_json(SCHEMA)).iter_errors(plan), key=lambda e: str(e.path))
    if errors:
        error = errors[0]
        raise ArtError('plan_invalid', f'{list(error.path)}: {error.message}')
    result = copy.deepcopy(plan)
    refs = {}
    for reference in result['references']:
        if reference['id'] in refs:
            raise ArtError('plan_invalid', 'Duplicate reference id')
        path = (base / reference['file']).resolve()
        if not path.is_file():
            raise ArtError('reference_missing', str(path))
        with Image.open(path) as image:
            if image.width * image.height > 64_000_000:
                raise ArtError('reference_invalid', 'Reference exceeds 64 megapixels')
            image.verify()
        actual = digest_file(path)
        if reference.get('sha256') and reference['sha256'] != actual:
            raise ArtError('reference_changed', reference['id'])
        reference['sha256'] = actual
        reference['resolved_file'] = str(path)
        refs[reference['id']] = reference
    seen = set()
    for asset in result['assets']:
        if asset['key'] in seen:
            raise ArtError('plan_invalid', 'Duplicate asset key: ' + asset['key'])
        seen.add(asset['key'])
        for ref in asset.get('reference_ids', []):
            if ref not in refs:
                raise ArtError('plan_invalid', 'Unknown reference ' + ref)
        chain = resolve_chain(asset)
        asset['chain'] = chain
        asset.setdefault('pivot', [0.5, 0.5])
        if asset['type'] == 'model':
            # A model must be built as geometry. Never let it fall through to a
            # 2D chain: a rendered view cannot be loaded as a 3D asset.
            if not asset.get('code', {}).get('model'):
                raise ArtError('model_unsupported',
                               f"{asset['key']}: type=model requires code.model with a recipe, "
                               f"so it routes to the Blender 3D chain")
        elif chain == CHAIN_MODEL:
            raise ArtError('model_type_required',
                           f"{asset['key']}: code.model builds a GLB, so the asset must use "
                           f"type=model; type={asset['type']!r} cannot hold a 3D model")
        elif chain == 'code2image':
            code = asset.get('code') or {}
            if bool(code.get('template')) == bool(code.get('svg')):
                raise ArtError('plan_invalid', 'Code image requires exactly one template or SVG')
        elif not asset.get('model', {}).get('prompt'):
            raise ArtError('plan_invalid', 'Image model requires a prompt')
        if chain == 'image_model' and asset.get('model', {}).get('reference_mode') == 'image_conditioned':
            # This version has no verified image-conditioning wire protocol.
            raise ArtError('provider_capability_unknown', 'Reference-image conditioning is not verified; text_analysis must be explicit')
    jobs, sheets = compile_jobs(result)
    result['_sheet_plan'] = [
        {'sheet_id': s['id'], 'items': [asset_key(i) for i in s['items']],
         'size': s['size'], 'columns': s['columns'], 'rows': s['rows'],
         'facings': s.get('facings', [])}
        for s in sheets
    ]
    keys = [asset_key(job['asset']) for job in jobs if job['kind'] == 'code']
    keys += [asset_key(item) for sheet in sheets for item in sheet['items']]
    if len(set(keys)) != len(keys):
        raise ArtError('plan_invalid', 'Expanded state keys collide')
    budget = result['budget']
    if len(keys) > budget['max_assets']:
        raise ArtError('budget_assets', 'Expanded assets exceed max_assets')
    if len(sheets) > budget['max_model_calls']:
        raise ArtError('budget_model_calls', 'Sheets exceed max_model_calls')
    result['_digest'] = digest({k: v for k, v in result.items() if k != '_digest'})
    return result


def compile_jobs(plan):
    jobs = []
    groups = defaultdict(list)
    execution = plan.get('execution', {})
    for asset in plan['assets']:
        for state in asset.get('states', ['normal']):
            item = copy.deepcopy(asset)
            item['state'] = state
            item.pop('states', None)
            if item['chain'] in (CHAIN_CODE, CHAIN_MODEL):
                jobs.append({'id': 'code_' + asset_key(item), 'kind': 'code', 'asset': item})
            else:
                model = item['model']
                group = (item['type'], tuple(item['size']), model.get('sheet_group', 'default'))
                groups[group].append(item)
    sheets = []
    capacity = execution.get('sheet_capacity', 6)
    default_size = execution.get('sheet_size', [1536, 1536])
    for group, items in groups.items():
        cap = 1 if group[0] == 'background' else capacity
        # Keep every state of an object in one sheet so extraction can use a
        # common scale/anchor. Never split an animation/state group silently.
        state_groups = defaultdict(list)
        for item in items:
            state_groups[item['key']].append(item)
        batches, current = [], []
        for states in state_groups.values():
            if len(states) > cap:
                raise ArtError('sheet_state_capacity', 'All states of an image-model asset must fit a single approved sheet')
            if current and len(current) + len(states) > cap:
                batches.append(current)
                current = []
            current.extend(states)
        if current:
            batches.append(current)
        for batch in batches:
            cols = math.ceil(math.sqrt(len(batch)))
            rows = math.ceil(len(batch) / cols)
            size = list(default_size)
            if any(item['size'][0] > size[0] // cols - 32 or item['size'][1] > size[1] // rows - 32 for item in batch):
                raise ArtError('sheet_resolution', 'Increase sheet_size or reduce sheet_capacity; target pixels must fit each slot')
            semantic = {'group': group, 'keys': [asset_key(i) for i in batch]}
            sheet_id = 'sheet_' + digest(semantic)[:16]
            descriptions = [f'Slot {index + 1}, {asset_key(i)}: {i["model"]["prompt"]}; state={i["state"]}'
                            + (f'; facing {i["facing"]}' if i.get("facing") else "")
                            for index, i in enumerate(batch)]
            reference_ids = sorted({r for item in batch for r in item.get('reference_ids', [])})
            references = [r for r in plan['references'] if not reference_ids or r['id'] in reference_ids]
            # State facing once, in the shared block, so every slot obeys the same
            # rule. Leaving it to free-text style is how a sheet came back facing
            # lower-left after the plan asked for upper-right.
            facings = sorted({i["facing"] for i in batch if i.get("facing")})
            facing_lines = []
            if facings:
                facing_lines = ["Uniform facing for every subject: " + ", ".join(facings) + ".",
                                "Keep that direction in the image; do not mirror or rotate individual slots."]
            prompt = '\n'.join([
                'Create ONE game art production sheet, not a screenshot or review card.',
                f'{cols} columns and {rows} rows; exactly {len(batch)} separate subjects in row-major order.',
                'Keep complete subjects inside separate slots with generous empty gutters. No captions, borders, watermarks or UI text.',
                'Use the same camera, light direction and visual style for all items.',
                *facing_lines,
                # Name the two things models most often fake: a checkerboard drawn
                # as pixels, or a scene behind the subject. Both break matting.
                'Place every subject on one solid flat background color chosen to contrast with the artwork.',
                'Do NOT draw a checkerboard or grey-square pattern anywhere; that is a transparency indicator, not a background.',
                'Do NOT add scenery, floor, ground shadow cast onto the background, or gradient behind the subjects.',
                'Keep each subject fully inside its cell with a visible margin; preserve thin details.',
                'Shared style: ' + plan.get('style', {}).get('description', ''),
                'Reference analysis (text only): ' + '\n'.join(r['analysis'] for r in references),
                *descriptions,
            ])
            sheet = {'id': sheet_id, 'prompt': prompt, 'size': size, 'columns': cols, 'rows': rows,
                     'items': batch,
                     'facings': facings,
                     'requested_size': list(size)}
            sheets.append(sheet)
            jobs.append({'id': sheet_id, 'kind': 'sheet', 'sheet': sheet})
    return jobs, sheets


def load_plan(path: Path):
    return validate_plan(load_json(path), path.parent)
