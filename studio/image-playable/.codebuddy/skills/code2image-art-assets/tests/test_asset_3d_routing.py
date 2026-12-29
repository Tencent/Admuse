"""3D routing is a delivery contract: a model must arrive as a loadable GLB.

These tests lock the two failure modes that made 3D assets unusable downstream:

1. `chain: model_3d` was rejected by the plan schema, so the documented 3D route
   could not be written at all.
2. A bundle could contain a GLB but no `vendor/gltf-loader.js`, so `model(key)`
   returned a 404 instead of a mesh.
"""
import copy
import json
from pathlib import Path

import pytest
from PIL import Image

from lib.common import ArtError, write_json
from lib.asset_runtime.contracts import (
    CHAIN_CODE, CHAIN_IMAGE, CHAIN_MODEL, compile_jobs, resolve_chain, validate_plan,
)
from lib.asset_runtime.delivery import build_contact_sheet, verify, write_manifest

RECIPE = {'recipe': 'treasure_chest', 'views': ['front']}


def base_plan(tmp_path):
    Image.new('RGB', (32, 32), (240, 200, 100)).save(tmp_path / 'ref.png')
    return {
        'schema_version': '3.0', 'run_id': 'route',
        'references': [{'id': 'ref', 'file': 'ref.png', 'analysis': 'warm orange', 'license': 'user_owned'}],
        'budget': {'max_assets': 10, 'max_model_calls': 2, 'max_delivery_bytes': 10_000_000},
        'assets': [],
    }


def plan_with(tmp_path, assets):
    plan = base_plan(tmp_path)
    plan['assets'] = assets
    return validate_plan(plan, tmp_path)


def test_explicit_model_3d_chain_is_accepted(tmp_path):
    """The documented 3D chain must be a legal plan value, not a schema error."""
    plan = plan_with(tmp_path, [
        {'key': 'chest', 'type': 'model', 'size': [256, 256], 'chain': 'model_3d', 'code': {'model': RECIPE}},
    ])
    assert plan['assets'][0]['chain'] == CHAIN_MODEL
    jobs, sheets = compile_jobs(plan)
    assert sheets == []
    assert [job['kind'] for job in jobs] == ['code']
    assert jobs[0]['asset']['chain'] == CHAIN_MODEL


def test_model_type_auto_routes_to_3d_not_code2image(tmp_path):
    """type=model must never be planned onto the flat 2D code chain."""
    plan = plan_with(tmp_path, [
        {'key': 'chest', 'type': 'model', 'size': [256, 256], 'code': {'model': RECIPE}},
    ])
    assert plan['assets'][0]['chain'] == CHAIN_MODEL


def test_model_without_geometry_is_rejected_instead_of_downgraded(tmp_path):
    """A 3D asset with only a text prompt cannot become a usable model."""
    plan = base_plan(tmp_path)
    plan['assets'] = [{'key': 'chest', 'type': 'model', 'size': [256, 256], 'model': {'prompt': 'a chest'}}]
    with pytest.raises(ArtError) as error:
        validate_plan(plan, tmp_path)
    assert error.value.code == 'model_requires_blender'


def test_model_declared_image_model_is_rejected(tmp_path):
    plan = base_plan(tmp_path)
    plan['assets'] = [{'key': 'chest', 'type': 'model', 'size': [256, 256], 'chain': 'image_model',
                       'model': {'prompt': 'a chest'}, 'code': {'model': RECIPE}}]
    with pytest.raises(ArtError) as error:
        validate_plan(plan, tmp_path)
    assert error.value.code == 'model_requires_blender'


def test_glb_on_a_flat_type_is_rejected(tmp_path):
    """code.model produces a GLB, so the asset type must be model."""
    plan = base_plan(tmp_path)
    plan['assets'] = [{'key': 'chest', 'type': 'sprite', 'size': [256, 256], 'code': {'model': RECIPE}}]
    with pytest.raises(ArtError) as error:
        validate_plan(plan, tmp_path)
    assert error.value.code == 'model_type_required'


def test_model_3d_chain_without_code_model_is_rejected(tmp_path):
    plan = base_plan(tmp_path)
    plan['assets'] = [{'key': 'chest', 'type': 'model', 'size': [256, 256], 'chain': 'model_3d'}]
    with pytest.raises(ArtError) as error:
        validate_plan(plan, tmp_path)
    assert error.value.code in {'model_type_required', 'model_unsupported'}


def test_resolve_chain_keeps_flat_chains_unchanged():
    assert resolve_chain({'key': 'a', 'type': 'ui', 'code': {'template': 'ui_button'}}) == CHAIN_CODE
    assert resolve_chain({'key': 'b', 'type': 'sprite', 'model': {'prompt': 'cat'}}) == CHAIN_IMAGE
    assert resolve_chain({'key': 'c', 'type': 'sprite', 'size': [8, 8], 'model': {'prompt': 'cat'},
                          'code': {'template': 'sort_ball'}}) == CHAIN_CODE


def _model_bundle(tmp_path, *, with_loader=True):
    plan = plan_with(tmp_path, [
        {'key': 'chest', 'type': 'model', 'size': [128, 128], 'code': {'model': RECIPE}},
    ])
    bundle = tmp_path / 'bundle'
    (bundle / 'models').mkdir(parents=True)
    (bundle / 'previews').mkdir(parents=True)
    glb = bundle / 'models' / 'chest.glb'
    # Minimal-but-parseable GLB container; verify() checks structure, not art.
    document = json.dumps({'asset': {'version': '2.0'}, 'meshes': [
        {'primitives': [{'attributes': {'POSITION': 0}}]}], 'accessors': [{'count': 3}]}).encode()
    document += b' ' * (-len(document) % 4)
    body = document
    glb.write_bytes(b'glTF' + (2).to_bytes(4, 'little') + (20 + len(body)).to_bytes(4, 'little')
                    + len(body).to_bytes(4, 'little') + b'JSON' + body)
    preview = bundle / 'previews' / 'chest__front.png'
    Image.new('RGBA', (128, 128), (10, 10, 10, 255)).save(preview)
    record = {
        'key': 'chest', 'id': 'chest', 'state': 'normal', 'type': 'model',
        'file': 'models/chest.glb', 'sha256': 'a' * 64, 'bytes': glb.stat().st_size,
        'source': 'code_render', 'provenance': {'builder': 'blender'},
        'model': {'bounds': {'min': [0, 0, 0], 'max': [1, 1, 1], 'size': [1, 1, 1]}},
        'preview': 'previews/chest__front.png', 'previews': {'front': 'previews/chest__front.png'},
    }
    if with_loader:
        (bundle / 'vendor').mkdir()
        (bundle / 'vendor' / 'gltf-loader.js').write_text('export const GLTFLoader = class {};')
    write_manifest(plan, [record], bundle)
    # The stub GLB above is not a real export; hash/bytes are refreshed here so
    # the test isolates loader and preview wiring from GLB byte equality.
    from lib.common import digest_file
    manifest = json.loads((bundle / 'manifest.json').read_text())
    manifest['assets'][0]['sha256'] = digest_file(glb)
    write_json(bundle / 'manifest.json', manifest)
    return plan, bundle


def test_bundle_with_glb_ships_the_loader_it_imports(tmp_path):
    """model(key) imports vendor/gltf-loader.js; the bundle must contain it."""
    plan, bundle = _model_bundle(tmp_path, with_loader=False)
    assert (bundle / 'vendor' / 'gltf-loader.js').is_file()
    manifest = json.loads((bundle / 'manifest.json').read_text())
    assert manifest['gltf_loader']['file'] == 'vendor/gltf-loader.js'


def test_verify_fails_when_loader_disappears(tmp_path):
    plan, bundle = _model_bundle(tmp_path)
    (bundle / 'vendor' / 'gltf-loader.js').unlink()
    report = verify(bundle, plan)
    assert 'gltf_loader_missing' in report['failures']
    assert report['technical_pass'] is False


def test_model_assets_appear_in_contact_sheet(tmp_path):
    """3D must be visually reviewable through its Blender preview render."""
    _, bundle = _model_bundle(tmp_path)
    manifest = json.loads((bundle / 'manifest.json').read_text())
    sheet = build_contact_sheet(bundle, manifest, columns=2, cell=80)
    assert sheet is not None and sheet['path'].is_file()
    assert sheet['skipped'] == []
