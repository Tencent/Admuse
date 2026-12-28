#!/usr/bin/env python3
"""Repository-wide OSS desensitization & secret hygiene checker.

Scans tracked and non-ignored untracked text files from the repository root for forbidden
internal identifiers (via truncated SHA-256 hash sets so no plaintext internal
domains, staff usernames, IPs, bucket IDs, or paths appear in public source),
generic secret patterns, internal workspace paths, and compute-scale red-line
terms.

Usage:
    python3 studio/image-playable/scripts/check_oss_hygiene.py
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

# Resolve the repository even before all three bundles have been checked out.
REPO_ROOT = Path(__file__).resolve().parents[3]

# Only used outside a Git checkout. Git's tracked files are always included.
EXCLUDED_DIRS = {".git", ".venv", "node_modules", "logs", "var", "__pycache__"}

BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp4",
    ".webm",
    ".mp3",
    ".wav",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".pyc",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".glb",
    ".onnx",
}


def _j(*parts: str) -> str:
    return "".join(parts)


@lru_cache(maxsize=65536)
def _sha256_prefix(value: str) -> str:
    return hashlib.sha256(value.lower().encode("utf-8")).hexdigest()[:16]


# Truncated SHA-256 (16 hex chars, lowercased) blocklists — zero plaintext internal identifiers in source.
FORBIDDEN_DOMAIN_HASHES = frozenset(
    {
        "0cec54323032c10c",
        "5c2439062f28cacf",
        "81b8d557c15aeaaf",
        "84768c08cbb6985a",
        "9d4f9361f33b9611",
        "b01507e7eddfc8ce",
    }
)
FORBIDDEN_EMAIL_DOMAIN_HASHES = frozenset(
    {
        "0cec54323032c10c",
        "401b457be7135b30",
        "84768c08cbb6985a",
    }
)
FORBIDDEN_IP_HASHES = frozenset(
    {
        "055e344548c46d44",
        "486a4dcaa074690d",
        "6a5d23a1bddb9d83",
        "dabf1e8cb60927f3",
        "fb5f7b784c3b590f",
    }
)
FORBIDDEN_PATH_HASHES = frozenset(
    {
        "01fb82c22a0e3b61",
        "1b8fa555d62e1a13",
        "52e4f5ca07d6624e",
        "7f3c521cf4a20265",
        "a731d8a00368b320",
        "bc56448033491528",
        "e0dd5a4bde3a1dc0",
    }
)
FORBIDDEN_TOKEN_HASHES = frozenset(
    {
        "0654252d56e1985a",
        "141de3607294359e",
        "1becf677c3a77429",
        "2822a9d48d2b2cc5",
        "3cbb44edb1a1ca81",
        "46ab0a05d0674ee3",
        "5f5471ad1800c42c",
        "73ce1fd55fdecea6",
        "8e34831c7a0f3b9d",
        "9031361b49e05ce3",
        "9ffc5cd8f7ebe768",
        "a9bfac7bde13f13a",
        "aa71e457fd883c07",
        "ad7cc35577d1d5db",
        "b194aec3246fe06c",
        "b473cd1c9499b794",
        "b4933fd37505fe1f",
        "c545d8c9e26b305a",
        "c6e573f4aa3a1da1",
        "d871c7c97c936a34",
        "de3af9b4fa976952",
        "dfc32dbed67e7239",
        "e93d9d8e7eb860b9",
        "ed2e1ef7856eed9d",
        "edaf25c57cdd1fde",
        "ee77890cfe97fed4",
        "f4a0640872e74e7c",
    }
)

_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.IGNORECASE)
_EMAIL_DOMAIN_RE = re.compile(r"@((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_PATH_RE = re.compile(r"/?[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,2}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")

_DATACENTER_ACCEL_MODELS = "|".join(
    (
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
)

_GPU_TOK = _j("g", "pu")
_ZH_COMPUTE_POWER = _j("算", "力")
_ZH_SUPER_COMPUTE = _j("超", "算")
_ZH_AI_COMPUTE = _j("智", "算")
_ZH_CLUSTER = _j("集", "群")
_ZH_CARD_SCALES = "|".join((_j("万", "卡"), _j("千", "卡"), _j("百", "卡")))
_ZH_LARGE_DEPLOY = _j("大", "规", "模", "部", "署")
_ZH_LARGE_SCALE = "|".join(
    (_j("超", "大", "规", "模"), _j("超", "大"), _j("大", "规", "模"), _j("海", "量"), _j("超", "级"))
)
_ZH_HW_TARGETS = "|".join((_GPU_TOK, _j("显", "卡"), _j("加", "速", "卡"), _ZH_COMPUTE_POWER, _ZH_CLUSTER))

_ZH_COMPUTE_SCALE_PATTERN = "|".join(
    (
        _ZH_COMPUTE_POWER,
        _ZH_SUPER_COMPUTE,
        _ZH_AI_COMPUTE,
        _ZH_CARD_SCALES,
        _j("(?:训练|推理|计算|服务器|", _GPU_TOK, "|", _j("显", "卡"), "|卡)", _ZH_CLUSTER),
        _j(_ZH_LARGE_DEPLOY, r".{0,12}(?:", _ZH_HW_TARGETS, ")"),
        _j("(?:", _ZH_HW_TARGETS, r").{0,12}", _ZH_LARGE_DEPLOY),
        _j("(?:", _ZH_LARGE_SCALE, ")(?:", _ZH_HW_TARGETS, ")"),
    )
)

_EN_COMPUTE_SCALE_PATTERN = "|".join(
    (
        _j(r"\b(?:", _GPU_TOK, r"|compute|training|inference|ai)\s+cl", r"uster(?:s)?\b"),
        _j(
            r"\b(?:large[- ]scale|massive|ultra[- ]large|hyper[- ]scale)\s+(?:(?:deploy(?:ment|ing)?|build(?:ing)?)\s+(?:of\s+)?)?(?:",
            _GPU_TOK,
            r"|compute|accelerator|cl",
            r"uster|ai\s+compute)",
        ),
        _j(r"\bdata\s*center\s+(?:", _GPU_TOK, r"|compute|cl", r"uster|accelerator)"),
        _j(r"\b(?:", _GPU_TOK, r"|compute)\s+(?:farm|fleet|super", r"computer)(?:s)?\b"),
        _j(r"\bsuper", r"comput(?:er|ing)\b"),
        _j(r"\b(?:t|p|e)fl", r"ops\b"),
        _j(r"\b(?:nv", r"link|infini", r"band)\b"),
    )
)

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("secret_openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("secret_e2b_key", re.compile(r"\be2b_[A-Za-z0-9]{20,}\b")),
    ("secret_cos_akid", re.compile(r"\bAKID[A-Za-z0-9]{20,}\b")),
    ("secret_github", re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{30,}\b")),
    ("secret_gitlab", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("secret_huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("secret_aws_id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("secret_private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "forbidden_datacenter_accelerator",
        re.compile(
            rf"(?:(?<![A-Za-z0-9#])|(?<=\d[xX]))(?:{_DATACENTER_ACCEL_MODELS})s?(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
    ),
    ("forbidden_compute_scale_zh", re.compile(_ZH_COMPUTE_SCALE_PATTERN, re.IGNORECASE)),
    ("forbidden_compute_scale_en", re.compile(_EN_COMPUTE_SCALE_PATTERN, re.IGNORECASE)),
]


# A few published product names and ordinary UI phrases in the video project
# overlap the blocklists. Only exempt the exact occurrence in its reviewed
# context. A second finding on the same line must still be reported.
_AGENT_NAME = re.compile(_j(r"(?:(?<=\*\*)|(?<=Codex / )|(?<=with )|(?<=用 ))Work", r"Buddy(?=$|[*,、)])"))
_PROVIDER = _j("nex", "token")
_VIDEO_IDENTIFIERS = {
    "CONTRIBUTING.md": _AGENT_NAME,
    ".github/ISSUE_TEMPLATE/bug_report.yml": _AGENT_NAME,
    "admuse-video/docs/byo-providers.md": re.compile(
        rf"(?<=`){_PROVIDER}(?=`)|(?<=for provider in h3 ){_PROVIDER}(?= qwen3asr )"
    ),
    "admuse-video/tests/test_byo_rpc.py": re.compile(rf"(?<=/providers/){_PROVIDER}(?=/(?:signed-a|key)')"),
    "admuse-video/videokit/providers/rpc.py": re.compile(rf"(?<=endpoints\('){_PROVIDER}(?='\)\[0\])"),
    "studio/video/server/sandbox.py": re.compile(_j(r"(?<=宿主靠代理上外网（)star", r"-proxy(?= 等）)")),
}

_VIDEO_UI = {
    "admuse-video/docs/subtitles.md": re.compile(rf"(?<=更省){_ZH_COMPUTE_POWER}(?=可设 `--sample-fps)"),
    "admuse-video/videokit/gen/runner.py": re.compile(rf"(?<=生成服务暂时没有空闲){_ZH_COMPUTE_POWER}(?=')"),
    "studio/video/server/app.py": re.compile(rf"(?<=独占){_ZH_COMPUTE_POWER}(?=，对所有分组生效)"),
    "studio/video/server/canvas_agent.py": re.compile(rf"(?<=会消耗){_ZH_COMPUTE_POWER}(?=）；默认 false)"),
    "studio/video/server/common.py": re.compile(
        rf"(?<=独占){_ZH_COMPUTE_POWER}(?=，对所有分组硬生效)|(?<=不是){_ZH_COMPUTE_POWER}(?=）。)"
    ),
}


def _reviewed(match: re.Match[str], pattern: re.Pattern[str] | None) -> bool:
    if pattern is None:
        return False
    occurrence = pattern.match(match.string, match.start())
    return occurrence is not None and occurrence.end() == match.end()


def _scan_hashed_line(line: str, rel: str) -> list[str]:
    rules: list[str] = []

    for m in _DOMAIN_RE.finditer(line):
        parts = m.group(0).lower().split(".")
        for k in (2, 3, 4):
            if len(parts) >= k and _sha256_prefix(".".join(parts[-k:])) in FORBIDDEN_DOMAIN_HASHES:
                rules.append("internal_domain_hash")
                break

    for m in _EMAIL_DOMAIN_RE.finditer(line):
        parts = m.group(1).lower().split(".")
        for k in (2, 3):
            if len(parts) >= k and _sha256_prefix(".".join(parts[-k:])) in FORBIDDEN_EMAIL_DOMAIN_HASHES:
                rules.append("internal_email_hash")
                break

    for m in _IPV4_RE.finditer(line):
        if _sha256_prefix(m.group(0)) in FORBIDDEN_IP_HASHES:
            rules.append("internal_ip_hash")

    for m in _PATH_RE.finditer(line):
        raw_path = m.group(0)
        leading = "/" if raw_path.startswith("/") else ""
        segs = [s for s in raw_path.split("/") if s]
        for depth in (1, 2):
            if len(segs) >= depth:
                candidate = leading + "/".join(segs[:depth])
                if _sha256_prefix(candidate) in FORBIDDEN_PATH_HASHES:
                    rules.append("internal_path_hash")
                    break

    for m in _TOKEN_RE.finditer(line):
        tok = m.group(0)
        if _sha256_prefix(tok) in FORBIDDEN_TOKEN_HASHES:
            context = _AGENT_NAME if Path(rel).name in {"README.md", "README.zh.md"} else _VIDEO_IDENTIFIERS.get(rel)
            if not _reviewed(m, context):
                rules.append("internal_identifier_hash")
            continue
        if "-" in tok or "_" in tok:
            for part in re.split(r"[-_]+", tok):
                if len(part) >= 3 and _sha256_prefix(part) in FORBIDDEN_TOKEN_HASHES:
                    rules.append("internal_identifier_hash")
                    break

    return list(dict.fromkeys(rules))


def _iter_target_files() -> list[Path]:
    try:
        listing = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
        )
        paths = [REPO_ROOT / name for name in listing.decode(errors="surrogateescape").split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        paths = [p for p in REPO_ROOT.rglob("*") if EXCLUDED_DIRS.isdisjoint(p.relative_to(REPO_ROOT).parts[:-1])]

    return sorted({p for p in paths if p.is_file() and not p.is_symlink() and p.suffix.lower() not in BINARY_SUFFIXES})


def scan_text(text: str, rel: str = "<memory>") -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        # Never print a key, PII, or even a prefix of the matching source line.
        for rule_name, pattern in FORBIDDEN_PATTERNS:
            reviewed = _VIDEO_UI.get(rel) if rule_name == "forbidden_compute_scale_zh" else None
            if reviewed is None:
                report = pattern.search(line) is not None
            else:
                report = any(not _reviewed(hit, reviewed) for hit in pattern.finditer(line))
            if report:
                findings.append(f"{rel}:{lineno} [{rule_name}]")
        for rule_name in _scan_hashed_line(line, rel):
            findings.append(f"{rel}:{lineno} [{rule_name}]")
    return findings


def _scan_files() -> tuple[int, list[str]]:
    findings: list[str] = []
    scanned = 0
    for path in _iter_target_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            raw = path.read_bytes()
        except OSError:
            findings.append(f"{rel} [unreadable_file]")
            continue
        if b"\x00" in raw[:8192]:
            continue
        scanned += 1
        findings.extend(scan_text(raw.decode("utf-8", errors="ignore"), rel=rel))
    return scanned, findings


def scan_repo() -> list[str]:
    return _scan_files()[1]


def main() -> int:
    scanned, findings = _scan_files()
    if findings:
        print(
            f"FAILED: {len(findings)} OSS hygiene violation(s) found across {scanned} files:",
            file=sys.stderr,
        )
        for item in findings[:100]:
            print(f"  - {item}", file=sys.stderr)
        if len(findings) > 100:
            print(f"  ... and {len(findings) - 100} more", file=sys.stderr)
        return 1
    print(f"PASS: 0 OSS hygiene violations found across {scanned} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
