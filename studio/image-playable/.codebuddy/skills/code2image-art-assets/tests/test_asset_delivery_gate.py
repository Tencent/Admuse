"""Review gate, provenance, candidate export, and matching helpers.

These lock the delivery-contract gaps reported from a real run:

- image-model provenance lacked the model name, so verify could never pass and
  the only escape was hand-editing the manifest;
- there was no `review` subcommand, so "I looked at it" had no structure;
- `pack` refused outright when proof was missing, leaving nothing to hand over;
- the contact sheet had no tolerant read path, so one bad PNG failed the run;
- the contact sheet itself was inside the bundle digest, so regenerating it
  invalidated a review that had looked at identical art.
"""
import json
from pathlib import Path

import pytest
from PIL import Image

from lib.common import ArtError, digest_file, write_json
from lib.asset_runtime.contracts import validate_plan
from lib.asset_runtime.delivery import (
    binding, export_candidate, image_record, pack, verify, write_manifest, write_visual_review,
)
from lib.asset_runtime.masking import derive_matching


def base_plan(tmp_path, assets, **extra):
    Image.new('RGB', (32, 32), (240, 200, 100)).save(tmp_path / 'ref.png')
    plan = {
        'schema_version': '3.0', 'run_id': 'gate',
        'references': [{'id': 'ref', 'file': 'ref.png', 'analysis': 'warm', 'license': 'user_owned'}],
        'budget': {'max_assets': 12, 'max_model_calls': 4, 'max_delivery_bytes': 20_000_000},
        'assets': assets,
    }
    plan.update(extra)
    return plan


def code_plan(tmp_path):
    return base_plan(tmp_path, [
        {'key': 'ball', 'type': 'sprite', 'size': [64, 64],
         'code': {'template': 'sort_ball', 'params': {'color': '#F3263F'}}},
    ])


def candidate_bundle(tmp_path):
    plan = validate_plan(code_plan(tmp_path), tmp_path)
    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    canvas = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    canvas.paste((243, 38, 63, 255), (8, 8, 56, 56))
    source = tmp_path / 'ball.png'
    canvas.save(source)
    item = dict(plan['assets'][0], state='normal')
    record = image_record(item, {'files': {'image': source}}, bundle)
    manifest = write_manifest(plan, [record], bundle)
    return plan, bundle, manifest


def test_image_model_provenance_needs_a_model_name(tmp_path):
    """verify demands provenance.image_model.model; ingest must supply it."""
    plan = validate_plan(base_plan(tmp_path, [
        {'key': 'cat', 'type': 'sprite', 'size': [64, 64], 'model': {'prompt': 'a cat'}},
    ]), tmp_path)
    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    source = tmp_path / 'cat.png'
    Image.new('RGBA', (64, 64), (10, 20, 30, 255)).save(source)
    item = dict(plan['assets'][0], state='normal')
    with pytest.raises(ArtError) as error:
        image_record(item, {'files': {'image': source},
                            'provenance': {'api_called': True, 'prompt_sha256': 'a' * 64,
                                           'response_sha256': 'b' * 64}}, bundle)
    assert error.value.code == 'model_identity_missing'


def test_image_model_provenance_accepts_ingest_metadata(tmp_path):
    plan = validate_plan(base_plan(tmp_path, [
        {'key': 'cat', 'type': 'sprite', 'size': [64, 64], 'model': {'prompt': 'a cat'}},
    ]), tmp_path)
    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    source = tmp_path / 'cat.png'
    Image.new('RGBA', (64, 64), (10, 20, 30, 255)).save(source)
    item = dict(plan['assets'][0], state='normal')
    record = image_record(item, {'files': {'image': source}, 'metadata': {'model': 'HY-Image-3.5'},
                                 'provenance': {'api_called': True, 'prompt_sha256': 'a' * 64,
                                                'response_sha256': 'b' * 64,
                                                'source_image_sha256': 'c' * 64}}, bundle)
    assert record['provenance']['model'] == 'HY-Image-3.5'


def test_contact_sheet_is_outside_the_bundle_digest(tmp_path):
    """Regenerating the review aid must not void a review of the same art."""
    plan, bundle, manifest = candidate_bundle(tmp_path)
    before = binding(bundle, manifest)
    (bundle / 'contact-sheet.png').write_bytes(b'unrelated preview bytes')
    assert binding(bundle, manifest) == before


def test_review_gate_still_rejects_untouched_evidence(tmp_path):
    plan, bundle, manifest = candidate_bundle(tmp_path)
    with pytest.raises(ArtError) as error:
        write_visual_review(bundle, plan, {'reviewer': 'vlm', 'notes': 'x',
                                           'bundle_digest': 'deadbeef', 'assets': []})
    assert error.value.code == 'review_stale'


def test_review_records_approval_bound_to_current_bundle(tmp_path):
    plan, bundle, manifest = candidate_bundle(tmp_path)
    asset = manifest['assets'][0]
    evidence = {'reviewer': 'vlm', 'notes': 'Saw one round ball, correct colour.',
                'bundle_digest': binding(bundle, manifest),
                'assets': [{'key': asset['key'], 'sha256': asset['sha256'],
                            'viewed': True, 'decision': 'approved'}]}
    record = write_visual_review(bundle, plan, evidence)
    assert record['decision'] == 'approved'


def test_pack_still_requires_approval(tmp_path):
    plan, bundle, _ = candidate_bundle(tmp_path)
    with pytest.raises(ArtError) as error:
        pack(bundle, tmp_path / 'release', plan, runtime_proof=None)
    assert error.value.code == 'release_pending'


def test_candidate_export_is_marked_and_deliverable(tmp_path):
    """A finished-but-unproven bundle must still be exportable."""
    plan, bundle, _ = candidate_bundle(tmp_path)
    result = export_candidate(bundle, tmp_path / 'candidate', plan, runtime_proof=None)
    assert result['release_approved'] is False
    assert (tmp_path / 'candidate' / 'CANDIDATE.md').is_file()
    assert result['technical_pass'] is True


def test_candidate_export_refuses_opaque_or_missing_art(tmp_path):
    """`--candidate` may skip QA/review, never missing or opaque sprites."""
    plan, bundle, _ = candidate_bundle(tmp_path)
    # Replace the delivered sprite with a fully opaque sheet-like PNG.
    target = bundle / 'images' / 'ball.png'
    Image.new('RGBA', (64, 64), (243, 38, 63, 255)).save(target)
    # Refresh manifest hashes so verify reaches the alpha check rather than
    # stopping at file_missing_or_changed.
    from lib.common import digest_file as _digest, load_json, write_json
    manifest = load_json(bundle / 'manifest.json')
    asset = manifest['assets'][0]
    asset['sha256'] = _digest(target)
    asset['bytes'] = target.stat().st_size
    asset['alpha_bbox'] = [0, 0, 64, 64]
    write_json(bundle / 'manifest.json', manifest)
    with pytest.raises(ArtError) as error:
        export_candidate(bundle, tmp_path / 'bad-candidate', plan, runtime_proof=None)
    assert error.value.code == 'candidate_unfit'


def test_verify_rolls_asset_reasons_into_top_level_failures(tmp_path):
    """technical_pass:false must not ship with failures:[]."""
    plan, bundle, _ = candidate_bundle(tmp_path)
    target = bundle / 'images' / 'ball.png'
    target.write_bytes(b'not-a-png')
    from lib.common import digest_file as _digest, load_json, write_json
    manifest = load_json(bundle / 'manifest.json')
    asset = manifest['assets'][0]
    asset['sha256'] = _digest(target)
    asset['bytes'] = target.stat().st_size
    write_json(bundle / 'manifest.json', manifest)
    report = verify(bundle, plan)
    assert report['technical_pass'] is False
    assert report['failures'], 'per-asset reasons must roll into top-level failures'
    assert any(f.startswith('ball:') for f in report['failures'])


def test_validate_glb_timeout_is_structured(tmp_path, monkeypatch):
    import subprocess
    import lib.asset_runtime.delivery as delivery

    validator = tmp_path / 'validator.js'
    validator.write_text('unused')
    glb = tmp_path / 'a.glb'
    glb.write_bytes(b'glTF' + b'\0' * 20)

    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get('timeout', 1))

    monkeypatch.setattr(delivery.subprocess, 'run', boom)
    result = delivery.validate_glb(glb, validator, timeout=1.5)
    assert result['ok'] is False
    assert result['reason'] == 'validator_timeout'


def test_validate_glb_shares_deadline_budget(tmp_path):
    import time
    import lib.asset_runtime.delivery as delivery

    validator = tmp_path / 'validator.js'
    validator.write_text('unused')
    glb = tmp_path / 'a.glb'
    glb.write_bytes(b'glTF' + b'\0' * 20)
    # Budget already exhausted → structured timeout without spawning.
    result = delivery.validate_glb(glb, validator, deadline=time.monotonic() - 1)
    assert result['ok'] is False
    assert result['reason'] == 'validator_timeout'


# ---------------------------------------------------------------- masking

def _sheet_image(tmp_path, background=(255, 0, 255), subjects=((40, 40, 80, 80), (200, 40, 240, 80))):
    image = Image.new('RGBA', (256, 128), (*background, 255))
    for box in subjects:
        image.paste((20, 120, 200, 255), box)
        # A hollow centre proves the component is not a solid blob.
        inner = (box[0] + 8, box[1] + 8, box[2] - 8, box[3] - 8)
        image.paste((*background, 255), inner)
    path = tmp_path / 'sheet.png'
    image.save(path)
    return path


def test_mask_derives_one_box_per_items(tmp_path):
    sheet = {'id': 'sheet_test', 'columns': 2, 'rows': 1,
             'items': [{'key': 'a', 'state': 'normal'}, {'key': 'b', 'state': 'normal'}]}
    image = _sheet_image(tmp_path)
    run = tmp_path / 'run'
    report = derive_matching(sheet, image, run)
    assert report['ok'] is True and report['items_written'] == 2
    record = json.loads((run / 'matches' / 'sheet_test.json').read_text())
    assert record['sheet_sha256'] == digest_file(image)
    assert [item['key'] for item in record['items']] == ['a', 'b']
    # Boxes come from pixels: each must lie inside its own half of the sheet.
    assert record['items'][0]['bbox'][2] <= 128
    assert record['items'][1]['bbox'][0] >= 100


def test_mask_reports_subject_count_mismatch(tmp_path):
    """Guessing which box is which would mislabel paid art; refuse instead."""
    sheet = {'id': 'sheet_test', 'columns': 2, 'rows': 1,
             'items': [{'key': 'a', 'state': 'normal'}, {'key': 'b', 'state': 'normal'},
                       {'key': 'c', 'state': 'normal'}]}
    image = _sheet_image(tmp_path)
    with pytest.raises(ArtError) as error:
        derive_matching(sheet, image, tmp_path / 'run')
    assert error.value.code == 'sheet_subject_count_mismatch'


def test_mask_handles_alpha_sheets(tmp_path):
    image = Image.new('RGBA', (128, 64), (0, 0, 0, 0))
    image.paste((200, 50, 50, 255), (20, 10, 50, 50))
    image.paste((50, 200, 50, 255), (80, 10, 110, 50))
    path = tmp_path / 'alpha.png'
    image.save(path)
    sheet = {'id': 'sheet_alpha', 'columns': 2, 'rows': 1,
             'items': [{'key': 'a', 'state': 'normal'}, {'key': 'b', 'state': 'normal'}]}
    report = derive_matching(sheet, path, tmp_path / 'run')
    assert report['ok'] is True
    assert report['background']['kind'] == 'alpha'


# ---------------------------------------------------------------- facing

def test_facing_is_recorded_in_manifest_and_prompt(tmp_path):
    plan = validate_plan(base_plan(tmp_path, [
        {'key': 'bus', 'type': 'sprite', 'size': [64, 64], 'facing': 'up_right',
         'model': {'prompt': 'a purple bus seen from three quarters'}},
    ]), tmp_path)
    from lib.asset_runtime.contracts import compile_jobs
    _, sheets = compile_jobs(plan)
    assert sheets[0]['facings'] == ['up_right']
    assert 'Uniform facing for every subject: up_right.' in sheets[0]['prompt']

    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    source = tmp_path / 'bus.png'
    canvas = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    canvas.paste((120, 60, 200, 255), (4, 4, 60, 60))
    canvas.save(source)
    item = dict(plan['assets'][0], state='normal', chain='code2image')
    item['code'] = {'template': 'crate', 'params': {}}
    record = image_record(item, {'files': {'image': source}}, bundle)
    assert record['facing'] == 'up_right'


def test_pack_without_proof_is_refused_but_explained(tmp_path):
    plan, bundle, _ = candidate_bundle(tmp_path)
    report = verify(bundle, plan)
    assert report['technical_pass'] is True
    assert report['runtime_loaded'] is False
    assert report['release_approved'] is False
