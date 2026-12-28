"""Unit tests for repository-wide OSS hygiene guardrails."""

from __future__ import annotations

from scripts import check_oss_hygiene
from scripts.check_oss_hygiene import REPO_ROOT, scan_repo, scan_text


def _j(*parts: str) -> str:
    return "".join(parts)


def test_repo_root_covers_full_monorepo() -> None:
    for name in ("admuse-video", "admuse-image", "admuse-playable"):
        assert (REPO_ROOT / name / "SKILL.md").is_file()
    for name in ("video", "image-playable"):
        assert (REPO_ROOT / "studio" / name).is_dir()
    targets = set(check_oss_hygiene._iter_target_files())
    assert REPO_ROOT / "studio" / "video" / "server" / "app.py" in targets
    assert REPO_ROOT / "studio" / "image-playable" / "server" / "app.py" in targets
    assert REPO_ROOT / "README.md" in targets
    assert REPO_ROOT / "studio" / "image-playable" / "scripts" / "check_oss_hygiene.py" in targets
    for name in ("admuse-video", "admuse-image", "admuse-playable"):
        assert REPO_ROOT / name / "SKILL.md" in targets


def test_upstream_exceptions_are_local_to_the_exact_hit() -> None:
    agent = _j("Work", "Buddy")
    provider = _j("nex", "token")
    proxy = _j("star", "-proxy")
    power = _j("算", "力")
    cases = [
        ("admuse-video/README.md", f"**{agent}**", agent, "internal_identifier_hash"),
        ("admuse-video/videokit/providers/rpc.py", f"endpoints('{provider}')[0]", provider, "internal_identifier_hash"),
        (
            "admuse-video/tests/test_byo_rpc.py",
            f"'/providers/{provider}/signed-a'",
            provider,
            "internal_identifier_hash",
        ),
        ("studio/video/server/sandbox.py", f"宿主靠代理上外网（{proxy} 等）", proxy, "internal_identifier_hash"),
        ("studio/video/server/common.py", f"独占{power}，对所有分组硬生效", power, "forbidden_compute_scale_zh"),
    ]
    for rel, reviewed, token, rule in cases:
        assert scan_text(reviewed, rel) == []
        assert scan_text(reviewed, "other.py") == [f"other.py:1 [{rule}]"]
        assert scan_text(f"{reviewed} {token}.private.invalid", rel) == [f"{rel}:1 [{rule}]"]
    assert scan_text(f"{provider}-admin", "admuse-video/docs/byo-providers.md")


def test_reports_rules_and_locations_without_source_text() -> None:
    source = "Sensitive adjacent text"
    samples = {
        "secret_github": "ghp_" + "A" * 36,
        "secret_huggingface": "hf_" + "a" * 34,
        "secret_gitlab": "glpat-" + "b" * 20,
        "secret_aws_id": "AKIA" + "C" * 16,
        "secret_openai_key": "sk-" + "a" * 30,
    }
    for rel in ("admuse-image/SKILL.md", "studio/video/server/common.py", "studio/image-playable/.env.example"):
        for rule, secret in samples.items():
            prefix = f"独占{_j('算', '力')}，对所有分组硬生效 " if rel.endswith("common.py") else ""
            text = f"heading\n{prefix}{source} {secret}"
            assert scan_text(text, rel) == [f"{rel}:2 [{rule}]"]


def test_cli_failure_does_not_print_a_matching_line(monkeypatch, capsys) -> None:
    sample = "private context " + "ghp_" + "a" * 36
    monkeypatch.setattr(check_oss_hygiene, "_scan_files", lambda: (1, scan_text(sample, "fixture.txt")))
    assert check_oss_hygiene.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == "  - fixture.txt:1 [secret_github]"
    assert "private context" not in captured.err
    assert "ghp_" not in captured.err


def test_blocks_secrets_and_hash_blocklist_mechanism() -> None:
    secret_samples = (
        f"key = {_j('sk-', 'proj-', 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4')}",
        f"e2b = {_j('e2b_', '1234567890abcdefghijkl')}",
        f"ak = {_j('AKID', '1234567890abcdefghijkl')}",
        _j("-----BEGIN ", "RSA PRIVATE KEY-----"),
    )
    for sample in secret_samples:
        hits = scan_text(sample, rel="sample.env")
        assert hits, f"Expected secret violation for {sample!r}"

    # Verify hashed token/domain/ip/path detectors work on synthetic fixtures
    synthetic_token = "synthetic-forbidden-token-99"
    synthetic_domain = "blocked.internal-test.example"
    synthetic_ip = "198.51.100.77"
    synthetic_path = "/srv/private-vault"
    tok_h = check_oss_hygiene._sha256_prefix(synthetic_token)
    dom_h = check_oss_hygiene._sha256_prefix("internal-test.example")
    ip_h = check_oss_hygiene._sha256_prefix(synthetic_ip)
    path_h = check_oss_hygiene._sha256_prefix(synthetic_path)

    orig_tok = check_oss_hygiene.FORBIDDEN_TOKEN_HASHES
    orig_dom = check_oss_hygiene.FORBIDDEN_DOMAIN_HASHES
    orig_ip = check_oss_hygiene.FORBIDDEN_IP_HASHES
    orig_path = check_oss_hygiene.FORBIDDEN_PATH_HASHES
    try:
        check_oss_hygiene.FORBIDDEN_TOKEN_HASHES = orig_tok | {tok_h}
        check_oss_hygiene.FORBIDDEN_DOMAIN_HASHES = orig_dom | {dom_h}
        check_oss_hygiene.FORBIDDEN_IP_HASHES = orig_ip | {ip_h}
        check_oss_hygiene.FORBIDDEN_PATH_HASHES = orig_path | {path_h}

        assert any("internal_identifier_hash" in h for h in scan_text(f"ref={synthetic_token}", rel="a.py"))
        assert any("internal_domain_hash" in h for h in scan_text(f"https://{synthetic_domain}/api", rel="a.py"))
        assert any("internal_ip_hash" in h for h in scan_text(f"host={synthetic_ip}", rel="a.py"))
        assert any("internal_path_hash" in h for h in scan_text(f"root={synthetic_path}/data", rel="a.py"))
    finally:
        check_oss_hygiene.FORBIDDEN_TOKEN_HASHES = orig_tok
        check_oss_hygiene.FORBIDDEN_DOMAIN_HASHES = orig_dom
        check_oss_hygiene.FORBIDDEN_IP_HASHES = orig_ip
        check_oss_hygiene.FORBIDDEN_PATH_HASHES = orig_path


def test_blocks_datacenter_accelerator_models() -> None:
    models = (
        _j("H", "1", "0", "0"),
        _j("H", "2", "0", "0"),
        _j("H", "8", "0", "0"),
        _j("A", "1", "0", "0"),
        _j("A", "8", "0", "0"),
        _j("B", "1", "0", "0"),
        _j("B", "2", "0", "0"),
        _j("G", "B", "2", "0", "0"),
        _j("V", "1", "0", "0"),
        _j("L", "4", "0", "S"),
    )
    for model in models:
        for sample in (
            f"Uses {model} nodes",
            f"lower {model.lower()} ref",
            f"8x{model} server",
            f"plural {model}s",
            f"采用{model}加速",
        ):
            hits = scan_text(sample, rel="sample.md")
            assert any("forbidden_datacenter_accelerator" in h for h in hits), (
                f"Expected violation for {sample!r}, got {hits!r}"
            )


def test_blocks_chinese_compute_scale_phrases() -> None:
    g = _j("G", "PU")
    samples = (
        _j("建", "设", "超", "大", "算", "力", "中", "心"),
        _j("大", "规", "模", "部", "署", g),
        _j(g, "大", "规", "模", "部", "署", "方", "案"),
        _j("大", "规", "模", "部", "署", "显", "卡"),
        _j("万", "卡", "集", "群"),
        _j("千", "卡", "训", "练", "集", "群"),
        _j("百", "卡", "推", "理", "集", "群"),
        _j("超", "算", "中", "心"),
        _j("智", "算", "基", "座"),
        _j("算", "力", "集", "群"),
        _j(g, "集", "群"),
    )
    for sample in samples:
        hits = scan_text(sample, rel="sample.md")
        assert any("forbidden_compute_scale_zh" in h for h in hits), f"Expected violation for {sample!r}, got {hits!r}"


def test_blocks_english_compute_scale_phrases() -> None:
    g = _j("G", "PU")
    c = _j("cl", "uster")
    samples = (
        f"Provision a compute {c} for training",
        f"Deploy a {g} {c} across nodes",
        f"large-scale {g} deployment in production",
        f"large-scale deployment of {g}s",
        _j("building ultra-", "large ", "compute capacity"),
        _j("mass", "ive ", "compute infrastructure"),
        f"multi-node training {c}",
        _j("super", "computing", " center"),
        _j("1000 ", "PFL", "OPS"),
        _j("NV", "Link interconnect"),
        _j("Infini", "Band fabric"),
        f"data center {g} fleet",
    )
    for sample in samples:
        hits = scan_text(sample, rel="sample.md")
        assert any("forbidden_compute_scale_en" in h for h in hits), f"Expected violation for {sample!r}, got {hits!r}"


def test_allows_harmless_local_rendering_and_hex_colors() -> None:
    g = _j("G", "PU")
    benign_lines = (
        _j("background: linear-gradient(100deg, #a", "800c8 0%, #d6003a 52%, #e85a12 100%);"),
        f"只用 transform / opacity，{g} 合成",
        f"Cap WebGL buffer to be kind to low-end {g}s on mobile phones.",
        f"{g} rendering stays disabled until a local driver is confirmed.",
        f"so a bundle with many models does not exhaust the {g} context.",
        "chromium --headless --disable-g" + "pu",
        "export/clustered.json with cluster_id=derived_01",
        "页面崩溃或明显卡顿可记警告",
    )
    for line in benign_lines:
        hits = scan_text(line, rel="benign.txt")
        assert not hits, f"Unexpected false positive for {line!r}: {hits!r}"


def test_repository_passes_oss_hygiene_scan() -> None:
    findings = scan_repo()
    assert not findings, f"OSS hygiene violations found: {findings[:20]}"
