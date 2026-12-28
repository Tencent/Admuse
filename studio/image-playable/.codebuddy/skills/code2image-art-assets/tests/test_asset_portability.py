"""Portability: no host-specific paths, and writable state stays out of the skill.

The skill package may be mounted read-only, and only the host knows where Blender
or a cache directory lives. These tests pin that contract so a later change
cannot quietly reintroduce an invented path or a write into the package.
"""
import ast
import os
import re
from pathlib import Path

import pytest

from lib.backends import blender_probe

SKILL_ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------- discovery sources only

def test_blender_discovery_uses_only_host_provided_sources(tmp_path, monkeypatch):
    """No guessed directories: a fake install under /tmp must not be picked up."""
    fake = tmp_path / "blender" / "blender"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)

    # Point the resolver's every documented source at nothing.
    monkeypatch.delenv("ASSET_BLENDER_PATH", raising=False)
    monkeypatch.delenv("ASSET_BLENDER_LOCAL_PATH", raising=False)
    monkeypatch.setattr(blender_probe.shutil, "which", lambda name: None)
    monkeypatch.setattr(blender_probe, "_local_stage", lambda: None)
    monkeypatch.setattr(blender_probe, "SKILL_ROOT", tmp_path / "empty-skill")
    assert blender_probe.find_blender() is None

    # The same file is found once a host-provided source names it.
    monkeypatch.setenv("ASSET_BLENDER_PATH", str(fake))
    assert blender_probe.find_blender() == str(fake)


def test_blender_path_file_is_honoured(tmp_path, monkeypatch):
    skill = tmp_path / "skill"
    skill.mkdir()
    binary = tmp_path / "b2"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    (skill / ".blender_path").write_text(str(binary), encoding="utf-8")
    monkeypatch.setattr(blender_probe, "SKILL_ROOT", skill)
    monkeypatch.setattr(blender_probe, "_local_stage", lambda: None)
    monkeypatch.delenv("ASSET_BLENDER_PATH", raising=False)
    monkeypatch.setattr(blender_probe.shutil, "which", lambda name: None)
    assert blender_probe.find_blender() == str(binary)


# ------------------------------------------------------- no invented cache path

def test_cache_dir_requires_a_host_provided_root(tmp_path, monkeypatch):
    """With no ASSET_CACHE_DIR/XDG_CACHE_HOME/TMPDIR there is no cache, not a guess."""
    for name in ("ASSET_CACHE_DIR", "XDG_CACHE_HOME", "TMPDIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert blender_probe.writable_cache_dir() is None


def test_cache_dir_uses_host_value(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_CACHE_DIR", str(tmp_path / "cache"))
    resolved = blender_probe.writable_cache_dir()
    assert resolved == (tmp_path / "cache")
    assert resolved.is_dir()


def test_cache_dir_honours_the_host_value(tmp_path, monkeypatch):
    """An explicit value wins; the default path never invents a location."""
    monkeypatch.setenv("ASSET_CACHE_DIR", str(tmp_path / "probe-test"))
    resolved = blender_probe.writable_cache_dir()
    assert resolved == (tmp_path / "probe-test")
    assert resolved.is_dir()


def test_version_cache_is_not_inside_skill_when_host_sets_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_CACHE_DIR", str(tmp_path / "c"))
    path = blender_probe._version_cache_path("/some/blender")
    assert path.parent == tmp_path / "c"
    assert not str(path).startswith(str(SKILL_ROOT))


def test_marker_path_is_outside_skill(tmp_path, monkeypatch):
    monkeypatch.delenv("ASSET_BLENDER_LOCAL_PATH", raising=False)
    monkeypatch.setenv("ASSET_CACHE_DIR", str(tmp_path / "c"))
    marker = blender_probe._marker_path()
    assert marker is not None and str(marker).startswith(str(tmp_path / "c"))


# ------------------------------------------------------- no personal paths in docs

def test_docs_contain_no_personal_or_absolute_install_paths():
    """Docs must not name one machine's Blender install or a home directory."""
    offenders = []
    for path in list(SKILL_ROOT.glob("*.md")) + list((SKILL_ROOT / "references").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        for needle in ("个人空间/", "/data/playable-ad-forge", "blender-4.5.16-linux-x64",
                       "/data/tmp/blender_local"):
            if needle in text:
                offenders.append(f"{path.name}: {needle}")
    assert offenders == [], f"host-specific paths leaked into docs: {offenders}"


def test_stage_script_has_no_default_destination():
    """Only the host knows a fast writable disk; the script must require one."""
    source = (SKILL_ROOT / "scripts" / "stage_blender_local.py").read_text(encoding="utf-8")
    assert '"--dest", required=True' in source
    assert "/tmp/blender_local" not in source
    assert "blender-4.5" not in source


def test_probe_module_does_not_scan_guessed_directories():
    tree = ast.parse((SKILL_ROOT / "scripts/lib/backends/blender_probe.py").read_text(encoding="utf-8"))
    literals = {node.value for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert "/opt" not in literals
    assert "/tmp" not in literals


def test_doctor_reports_a_version():
    """The reported version has one source of truth and matches _meta.json."""
    import re as _re
    source = (SKILL_ROOT / "scripts/art.py").read_text(encoding="utf-8")
    declared = _re.search(r'SKILL_VERSION\s*=\s*"([^"]+)"', source)
    assert declared, "art.py must declare SKILL_VERSION"
    meta = __import__("json").loads((SKILL_ROOT / "_meta.json").read_text(encoding="utf-8"))
    assert declared.group(1) == meta["version"]
    # doctor must actually emit it, not just define it.
    assert '"version": SKILL_VERSION' in source


def test_docs_never_ask_the_user_anything():
    """This skill runs as a subagent: it has no channel to ask questions.

    A rule like "ask once" is not a preference, it is an execution deadlock.
    Decisions are made from the request and stated in the reply.

    Detection is per occurrence: a banned phrase is only allowed when the
    negation applies to *asking* itself (e.g. "不要问用户", "不能停下来等用户").
    A line that merely contains the word 不要 elsewhere does not excuse it.
    """
    import re as _re
    banned = [r"问一次", r"向用户提问", r"询问用户", r"请用户", r"让用户确认",
              r"问用户", r"等用户", r"等待用户"]
    negation = _re.compile(r"(不需要|不要|不能|无需|禁止|不得|不允许)[^。；;\n]{0,20}$")
    offenders = []
    for path in list(SKILL_ROOT.glob("*.md")) + list((SKILL_ROOT / "references").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        for pattern in banned:
            for match in _re.finditer(pattern, text):
                prefix = text[max(0, match.start() - 16):match.start()]
                if negation.search(prefix):
                    continue
                line = text[:match.start()].count("\n") + 1
                offenders.append(f"{path.name}:{line}: {match.group(0)}")
    assert offenders == [], f"docs must not ask the user: {offenders}"


def test_docs_have_no_stale_timing_claims():
    """Tool-call cost varies by host; a fixed number misleads scheduling."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "15 秒" not in text
    assert "启动成本" not in text or "run_skill_script" in text


def test_docs_do_not_fake_glb_with_png():
    """PNG must never stand in for a declared model delivery.

    Routing may choose sprites when fidelity matters and no rotation is
    needed, but once `type: model` is chosen the docs must require a loadable
    GLB and forbid substituting a sprite or three-view PNG.
    """
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "GLB" in text and "model_3d" in text
    assert "三视图" in text
    assert "不能顶替" in text or "不要改交 PNG" in text


def test_routing_weighs_fidelity_and_downstream_use():
    """Procedural parts cannot match a screenshot; docs must say so."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "程序化几何" in text
    assert "相似度" in text
    routing = (SKILL_ROOT / "references" / "planning.md").read_text(encoding="utf-8")
    assert "image-to-3D" in routing or "旋转" in routing


def test_docs_are_playable_flow_driven():
    """Asset lists come from screens/actions, not from counting reference images."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "在哪个屏幕" in text and "被哪个对象使用" in text
    assert "看完全部参考图" not in text


def test_docs_sample_references_instead_of_reviewing_everything():
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "取够用即可" in text
    assert "跳过" in text


def test_docs_default_to_normal_state_only():
    """pressed/disabled are downstream work unless they change pixels."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "默认只出 normal" in text
    assert "下游" in text


def test_docs_review_by_purpose():
    """A textless base is correct, not a placeholder."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "purpose" in text
    assert "按 `purpose` 判断" in text
    assert "无字按钮底板" in text


def test_docs_document_a_real_one_call_delivery():
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "deliver" in text
    assert "--zip" in text
    # Every pack example must be runnable as written: either it carries browser
    # proof, or it is the explicitly marked --candidate escape hatch.
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if '"pack"' not in line:
            continue
        window = " ".join(lines[index:index + 3])
        assert "--proof" in window or "--candidate" in window, (
            f"pack example without --proof/--candidate at line {index + 1}: {line.strip()}")


def test_skill_package_contains_only_skill_content():
    """Host state and build output do not belong in a distributable skill.

    `.blender_path`, `.runtime/` and bytecode caches describe one machine; a copy
    of the package that carries them will report another host's Blender and can
    double in size. `node_modules/` is rebuilt from package.json during deploy.
    """
    forbidden = [".blender_path", ".blender_local_path", ".runtime", ".pytest_cache", "__pycache__"]
    present = [name for name in forbidden if (SKILL_ROOT / name).exists()]
    assert present == [], f"skill package carries host/build state: {present}"


def test_docs_never_ask_the_user_anything_but_state_the_decision():
    """The skill makes routing decisions itself and reports the reasoning."""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "自行决定" in text
    # No instruction to stop and wait for an answer.
    for phrase in ("先问", "询问用户", "让用户确认"):
        assert phrase not in text, f"docs must not stop for confirmation: {phrase}"


def test_skill_package_has_no_superseded_reference_files():
    """Detail files are flat and current; renamed docs must not linger."""
    names = {path.name for path in (SKILL_ROOT / "references").glob("*.md")}
    assert names == {"planning.md", "code-and-3d.md", "image-sheets.md",
                     "delivery-review.md", "runtime-setup.md"}, names


def test_skill_body_stays_within_the_recommended_length():
    """Progressive disclosure: SKILL.md is the index, references hold detail."""
    lines = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) < 500, f"SKILL.md is {len(lines)} lines; move detail into references/"


def test_doc_links_point_at_files_that_exist():
    """A dangling reference is worse than no reference: the agent reads nothing."""
    import re as _re
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    missing = []
    for target in _re.findall(r"\[[^\]]+\]\((references/[^)#]+)", text):
        if not (SKILL_ROOT / target).is_file():
            missing.append(target)
    assert missing == [], f"SKILL.md links to missing files: {missing}"
    # One level deep only: a reference must not chain to another reference.
    for path in (SKILL_ROOT / "references").glob("*.md"):
        body = path.read_text(encoding="utf-8")
        assert "](" not in body or "references/" not in body, (
            f"{path.name} links to another reference; keep references flat")
