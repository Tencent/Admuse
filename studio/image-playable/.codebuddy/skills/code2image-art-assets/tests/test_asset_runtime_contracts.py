"""The new public contract rejects silent lowering and budget expansion."""
import copy
import json
from pathlib import Path

import pytest
from PIL import Image

from lib.common import ArtError, write_json
from lib.asset_runtime.contracts import validate_plan, compile_jobs
from lib.asset_runtime.delivery import image_record, write_manifest, verify, write_visual_review, binding, pack


def example(tmp_path):
    ref = tmp_path / 'reference.png'
    Image.new('RGB', (32, 32), (240, 200, 100)).save(ref)
    return {'schema_version': '3.0', 'run_id': 'test',
            'references': [{'id': 'ref', 'file': 'reference.png', 'analysis': 'Warm orange and rounded UI.', 'license': 'user_owned'}],
            'style': {'preset': 'soft_casual', 'description': 'Warm orange, readable outlined casual game art'},
            'budget': {'max_assets': 10, 'max_model_calls': 2, 'max_delivery_bytes': 1000000},
            'assets': [{'key': 'button', 'type': 'ui', 'size': [64, 64], 'code': {'template': 'ui_button', 'params': {'label': 'PLAY'}}, 'states': ['normal', 'pressed', 'disabled']}]}


def test_unique_contract_routes_real_ui(tmp_path):
    plan = validate_plan(example(tmp_path), tmp_path)
    jobs, sheets = compile_jobs(plan)
    assert len(jobs) == 3 and sheets == []
    assert all(job['asset']['code']['template'] == 'ui_button' for job in jobs)
    assert plan['budget']['max_assets'] == 10


@pytest.mark.parametrize('change', ['duplicate', 'budget', 'no_renderer', 'fake_model', 'reference_changed', 'old_version'])
def test_invalid_contracts_fail(tmp_path, change):
    plan = example(tmp_path)
    if change == 'duplicate':
        plan['assets'] *= 2
    elif change == 'budget':
        plan['budget']['max_assets'] = 1
    elif change == 'no_renderer':
        plan['assets'][0]['code'] = {}
    elif change == 'fake_model':
        plan['assets'][0]['type'] = 'model'
    elif change == 'reference_changed':
        plan['references'][0]['sha256'] = 'a' * 64
    else:
        plan['schema_version'] = '1.0'
    with pytest.raises(ArtError):
        validate_plan(plan, tmp_path)


def test_many_model_assets_one_sheet(tmp_path):
    plan = example(tmp_path)
    for name in ['cat', 'dog', 'bird', 'fish']:
        plan['assets'].append({'key': name, 'type': 'sprite', 'size': [256, 256], 'model': {'prompt': name}})
    resolved = validate_plan(plan, tmp_path)
    jobs, sheets = compile_jobs(resolved)
    assert len(sheets) == 1 and len(sheets[0]['items']) == 4
    assert 'paper' not in str(jobs)


def test_model_state_groups_never_split(tmp_path):
    plan = example(tmp_path)
    plan['budget']['max_assets'] = 20
    plan['budget']['max_model_calls'] = 3
    for key in ['cat', 'dog']:
        plan['assets'].append({'key': key, 'type': 'sprite', 'size': [64,64],
                              'states': ['normal','walk','jump','sleep'],
                              'model': {'prompt': key}})
    resolved = validate_plan(plan, tmp_path)
    _, sheets = compile_jobs(resolved)
    assert len(sheets) == 2
    assert all(len({item['key'] for item in sheet['items']}) == 1 for sheet in sheets)


def test_model_state_group_over_capacity_blocks(tmp_path):
    plan = example(tmp_path)
    plan['assets'][0].pop('code')
    plan['assets'][0]['model'] = {'prompt': 'cat states'}
    plan['assets'][0]['states'] = ['normal','walk','jump','sleep','sit','eat','run']
    with pytest.raises(ArtError) as error:
        validate_plan(plan, tmp_path)
    assert error.value.code == 'sheet_state_capacity'


def test_image_conditioning_not_faked(tmp_path):
    plan = example(tmp_path)
    plan['assets'][0].pop('code')
    plan['assets'][0]['model'] = {'prompt': 'bird', 'reference_mode': 'image_conditioned'}
    with pytest.raises(ArtError):
        validate_plan(plan, tmp_path)


def candidate(tmp_path):
    plan = example(tmp_path)
    plan['assets'][0]['states'] = ['normal']
    plan = validate_plan(plan, tmp_path)
    canvas = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    canvas.paste((240, 100, 20, 255), (8, 8, 56, 56))
    image = tmp_path / 'source.png'
    canvas.save(image)
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    item = dict(plan['assets'][0], state='normal')
    record = image_record(item, {'files': {'image': image}}, bundle)
    manifest = write_manifest(plan, [record], bundle)
    return plan, bundle, manifest


def test_machine_checks_do_not_approve(tmp_path):
    plan, bundle, manifest = candidate(tmp_path)
    report = verify(bundle, plan)
    assert report['technical_pass'] is True
    assert report['release_approved'] is False
    assert report['visual_reviewed'] is False
    with pytest.raises(ArtError):
        pack(bundle, tmp_path / 'release', plan, runtime_proof=None)


def test_review_requires_current_hash_and_complete_coverage(tmp_path):
    plan, bundle, manifest = candidate(tmp_path)
    evidence = {'reviewer': 'vlm', 'notes': 'Unit-test evidence only, not a real visual approval.',
                'bundle_digest': binding(bundle, manifest), 'assets': []}
    with pytest.raises(ArtError) as error:
        write_visual_review(bundle, plan, evidence)
    assert error.value.code == 'review_coverage'
    evidence['assets'] = [{'key': 'button', 'sha256': '0' * 64, 'viewed': True, 'decision': 'approved'}]
    with pytest.raises(ArtError):
        write_visual_review(bundle, plan, evidence)


def test_visual_approval_invalidated_by_file_change(tmp_path):
    plan, bundle, manifest = candidate(tmp_path)
    asset = manifest['assets'][0]
    evidence = {'reviewer': 'vlm', 'notes': 'Test-only simulated inspection.', 'bundle_digest': binding(bundle, manifest),
                'assets': [{'key': asset['key'], 'sha256': asset['sha256'], 'viewed': True, 'decision': 'approved'}]}
    write_visual_review(bundle, plan, evidence)
    proof = {'bundle_digest': binding(bundle, manifest),
             'assets': {asset['key']: {'sha256': asset['sha256'], 'loaded': True, 'rendered': True}}}
    assert verify(bundle, plan, runtime_proof=proof)['release_approved']
    Image.new('RGBA', (64, 64), (50, 50, 50, 255)).save(bundle / asset['file'])
    changed = verify(bundle, plan, runtime_proof=proof)
    assert changed['release_approved'] is False
    assert changed['visual_reviewed'] is False


def test_stale_proof_cannot_approve_a_changed_bundle(tmp_path):
    """Editing the loader or an asset must invalidate runtime evidence."""
    plan, bundle, manifest = candidate(tmp_path)
    asset = manifest['assets'][0]
    evidence = {'reviewer': 'vlm', 'notes': 'Inspection notes.', 'bundle_digest': binding(bundle, manifest),
                'assets': [{'key': asset['key'], 'sha256': asset['sha256'], 'viewed': True, 'decision': 'approved'}]}
    write_visual_review(bundle, plan, evidence)
    proof = {'bundle_digest': binding(bundle, manifest),
             'assets': {asset['key']: {'sha256': asset['sha256'], 'loaded': True, 'rendered': True}}}
    assert verify(bundle, plan, runtime_proof=proof)['release_approved']
    (bundle / 'assets.js').write_text('// changed loader\nexport async function loadAssets() {}\n')
    report = verify(bundle, plan, runtime_proof=proof)
    assert report['release_approved'] is False
    assert 'proof_stale' in report['failures']


def _bundle_plan(tmp_path, bundle):
    """Build a minimal one-asset bundle and return (plan, bundle, manifest)."""
    plan = example(tmp_path)
    plan['assets'][0]['states'] = ['normal']
    plan = validate_plan(plan, tmp_path)
    (bundle / "images").mkdir(parents=True, exist_ok=True)
    canvas = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    canvas.paste((240, 100, 20, 255), (8, 8, 56, 56))
    source = tmp_path / 'source.png'
    canvas.save(source)
    item = dict(plan['assets'][0], state='normal')
    record = image_record(item, {'files': {'image': source}}, bundle)
    manifest = write_manifest(plan, [record], bundle)
    return plan, bundle, manifest


def test_loaded_without_rendering_does_not_approve(tmp_path):
    """A parsed GLB is not a draw; evidence must observe rendering."""
    plan, bundle, manifest = candidate(tmp_path)
    asset = manifest['assets'][0]
    evidence = {'reviewer': 'vlm', 'notes': 'Inspection notes.', 'bundle_digest': binding(bundle, manifest),
                'assets': [{'key': asset['key'], 'sha256': asset['sha256'], 'viewed': True, 'decision': 'approved'}]}
    write_visual_review(bundle, plan, evidence)
    proof = {'bundle_digest': binding(bundle, manifest),
             'assets': {asset['key']: {'sha256': asset['sha256'], 'loaded': True, 'rendered': False}}}
    report = verify(bundle, plan, runtime_proof=proof)
    assert report['release_approved'] is False
    assert report['runtime_loaded'] is False


def test_stale_or_unbound_proof_cannot_approve(tmp_path):
    """Proof must be bound to the current bundle; absence is not a pass."""
    import pytest as _pytest
    from lib.asset_runtime.delivery import write_visual_review

    plan, bundle, manifest = candidate(tmp_path)
    asset = manifest['assets'][0]
    evidence = {'reviewer': 'vlm', 'notes': 'Inspection notes.', 'bundle_digest': binding(bundle, manifest),
                'assets': [{'key': asset['key'], 'sha256': asset['sha256'], 'viewed': True, 'decision': 'approved'}]}
    write_visual_review(bundle, plan, evidence)

    # No digest at all: cannot be trusted, because it may predate a code change.
    unbound = {'assets': {asset['key']: {'sha256': asset['sha256'], 'loaded': True, 'rendered': True}}}
    report = verify(bundle, plan, runtime_proof=unbound)
    assert report['release_approved'] is False
    assert 'proof_unbound' in report['failures']
    assert report['runtime_loaded'] is False

    # A digest from a different bundle state must also be rejected.
    stale = {'bundle_digest': 'a' * 64,
             'assets': {asset['key']: {'sha256': asset['sha256'], 'loaded': True, 'rendered': True}}}
    report = verify(bundle, plan, runtime_proof=stale)
    assert report['release_approved'] is False
    assert 'proof_stale' in report['failures']


def test_qa_refuses_to_write_proof_inside_bundle(tmp_path, monkeypatch):
    """Proof inside the bundle would change the digest it certifies."""
    import lib.asset_runtime.browser_qa as qa

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(bundle / "images" / "a.png")
    plan, _, _ = _bundle_plan(tmp_path, bundle)
    monkeypatch.setattr(qa, "available_driver",
                        lambda budget=None: {"kind": "playwright_python",
                                             "browser_executable": "/usr/bin/true"})
    with pytest.raises(ArtError) as error:
        qa.run_bundle_qa(bundle, plan, proof_path=bundle / "proof.json", timeout=30)
    assert error.value.code == "qa_proof_inside_bundle"


def test_qa_binding_failure_writes_no_proof(tmp_path, monkeypatch):
    """If the digest cannot be computed, no usable evidence may be produced."""
    import lib.asset_runtime.browser_qa as qa
    import lib.asset_runtime.delivery as delivery

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(bundle / "images" / "a.png")
    plan, _, _ = _bundle_plan(tmp_path, bundle)
    monkeypatch.setattr(qa, "available_driver",
                        lambda budget=None: {"kind": "playwright_python",
                                             "browser_executable": "/usr/bin/true"})
    monkeypatch.setattr(qa, "_run_with_python_playwright",
                        lambda url, driver, timeout: {"webgl": True, "assets": {
                            "a": {"loaded": True, "rendered": True, "painted_pixels": 10}}})
    monkeypatch.setattr(delivery, "binding",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone")))
    proof = tmp_path / "proof.json"
    with pytest.raises(ArtError) as error:
        qa.run_bundle_qa(bundle, plan, proof_path=proof, timeout=30)
    assert error.value.code == "qa_binding_failed"
    assert not proof.exists()


def test_qa_total_budget_is_not_extended(tmp_path, monkeypatch):
    """The subprocess must receive the remaining budget, with no extra padding."""
    import lib.asset_runtime.browser_qa as qa

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(bundle / "images" / "a.png")
    plan, _, _ = _bundle_plan(tmp_path, bundle)
    monkeypatch.setattr(qa, "available_driver",
                        lambda budget=None: {"kind": "playwright_python",
                                             "browser_executable": "/usr/bin/true"})
    seen = {}

    def fake_run(url, driver, timeout):
        seen["timeout"] = timeout
        return {"webgl": True, "assets": {"a": {"loaded": True, "rendered": True,
                                                "painted_pixels": 10}}}
    monkeypatch.setattr(qa, "_run_with_python_playwright", fake_run)
    qa.run_bundle_qa(bundle, plan, proof_path=tmp_path / "proof.json", timeout=30)
    assert 0 < seen["timeout"] <= 30


def test_missing_required_asset_not_ignored(tmp_path):
    plan, bundle, manifest = candidate(tmp_path)
    plan['assets'][0]['states'] = ['normal', 'pressed']
    assert not verify(bundle, plan)['technical_pass']
