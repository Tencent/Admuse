"""One labelled contact sheet replaces per-asset visual review calls."""
import json
from pathlib import Path

from PIL import Image

from lib.asset_runtime.delivery import build_contact_sheet, image_record, write_manifest
from lib.asset_runtime.contracts import validate_plan


def _plan(tmp_path_mod=1):
    base = Path(__file__).resolve().parents[1]
    doc = json.loads((base / 'assets/schemas/asset-plan.schema.json').read_text())
    return {'schema_version': '3.0', 'run_id': 'sheet',
            'references': [{'id': 'r', 'file': 'ref.png', 'analysis': 'warm', 'license': 'user_owned'}],
            'budget': {'max_assets': 8, 'max_model_calls': 0, 'max_delivery_bytes': 1000000},
            'assets': [
                {'key': 'a', 'type': 'sprite', 'size': [64, 64],
                 'code': {'template': 'sort_ball', 'params': {'color': '#F3263F'}}},
                {'key': 'b', 'type': 'sprite', 'size': [64, 64],
                 'code': {'template': 'sort_ball', 'params': {'color': '#36D2DE'}}},
            ]}


def test_contact_sheet_lays_out_every_asset_with_labels(tmp_path):
    Image.new('RGB', (32, 32), '#F6EFE2').save(tmp_path / 'ref.png')
    plan = validate_plan(_plan(), tmp_path)
    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    records = []
    for key, color in (('ball_a', (243, 38, 63, 255)), ('ball_b', (54, 210, 222, 255))):
        canvas = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        canvas.paste(color, (8, 8, 56, 56))
        path = bundle / 'images' / f'{key}.png'
        canvas.save(path)
        records.append({
            'key': key, 'id': key, 'state': 'normal', 'type': 'sprite',
            'file': f'images/{key}.png', 'sha256': 'a' * 64, 'bytes': path.stat().st_size,
            'source': 'code_render', 'provenance': {'renderer': 'code2image'},
            'logical_size': [64, 64], 'pixel_size': [64, 64], 'pivot': [0.5, 0.5],
            'alpha_bbox': [8, 8, 56, 56], 'trim_offset': [0, 0], 'source_size': [64, 64],
            'background_mode': 'transparent',
        })
    manifest = write_manifest(plan, records, bundle)
    result = build_contact_sheet(bundle, manifest, columns=4, cell=100)

    assert result is not None and result['path'].is_file()
    with Image.open(result['path']) as im:
        assert im.width == 400 and im.height >= 100
    # A single sheet is all the reviewer needs; no per-asset files are produced.
    assert not list(bundle.glob('*-review*.png'))
    assert result['skipped'] == []


def test_contact_sheet_marks_missing_files(tmp_path):
    Image.new('RGB', (32, 32), '#F6EFE2').save(tmp_path / 'ref.png')
    plan = validate_plan(_plan(), tmp_path)
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    manifest = {'assets': [{'key': 'gone', 'type': 'sprite', 'file': 'images/gone.png'}]}
    result = build_contact_sheet(bundle, manifest, columns=2, cell=80)
    assert result is not None and result['path'].is_file()
    # A missing file is reported, not silently dropped.
    assert result['skipped'][0]['reason'] == 'missing'


def test_contact_sheet_survives_one_unreadable_file(tmp_path):
    """One corrupt asset must not fail the review of every other asset."""
    bundle = tmp_path / 'bundle'
    (bundle / 'images').mkdir(parents=True)
    Image.new('RGBA', (64, 64), (255, 0, 0, 255)).save(bundle / 'images' / 'good.png')
    (bundle / 'images' / 'bad.png').write_bytes(b'not a png')
    manifest = {'assets': [
        {'key': 'good', 'type': 'sprite', 'file': 'images/good.png'},
        {'key': 'bad', 'type': 'sprite', 'file': 'images/bad.png'},
    ]}
    result = build_contact_sheet(bundle, manifest, columns=2, cell=80)
    assert result is not None and result['path'].is_file()
    assert [entry['key'] for entry in result['skipped']] == ['bad']
    assert result['skipped'][0]['reason'] == 'unreadable'


def test_contact_sheet_skips_model_assets(tmp_path):
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    assert build_contact_sheet(bundle, {'assets': [{'key': 'm', 'type': 'model', 'file': 'models/m.glb'}]}) is None
