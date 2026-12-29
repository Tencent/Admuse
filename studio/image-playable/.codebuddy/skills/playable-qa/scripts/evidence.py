"""Freeze one playable input and verify its recording/visual review evidence."""

from copy import copy
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import zipfile
import zlib


_MIB = 1024 * 1024
_BLOCK = 128 * 1024
_MAX_INPUT = 40 * _MIB
_MAX_EXPANDED = 160 * _MIB
_MAX_MEMBERS = 2000
_MAX_RECORDING_JSON = 8 * _MIB
_MAX_REVIEW_JSON = 512 * 1024
_MAX_VIDEO = 64 * _MIB
_MAX_FRAME = 16 * _MIB
_MAX_DURATION_MS = 50_000
_RECORDING = "playable-qa-recording-v1"
_REVIEW = "playable-qa-review-v1"
_RUBRIC = "playable-qa-v1"
_DIMENSIONS = ("guide", "mechanic", "pacing", "layout", "copy", "endcard")
_DIMENSION_LABELS = {
    "guide": "首屏引导", "mechanic": "玩法与反馈", "pacing": "节奏与转场",
    "layout": "布局与视觉可用性", "copy": "文案与可读性", "endcard": "结束卡与 CTA 表达",
}
_EMPTY_STATUSES = {"not_performed", "not_applicable", "needs_human"}
_RECORDING_STATUSES = {"issues_found", "needs_replay", "review_material_ready"}
_SHA256 = re.compile(r"[a-f0-9]{64}")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class QAError(Exception):
    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(detail)


def _open_regular(path: Path, *, follow_symlinks: bool = False):
    # Nonblocking open prevents FIFOs from hanging validation before fstat.
    flags = os.O_RDONLY | os.O_NONBLOCK
    if not follow_symlinks:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _hash_stream(source, *, limit=None, target=None):
    sha = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: source.read(_BLOCK), b""):
        size += len(chunk)
        if limit is not None and size > limit:
            raise OverflowError("file exceeds byte budget")
        sha.update(chunk)
        if target is not None:
            target.write(chunk)
    return sha.hexdigest(), size


def digest(path: Path) -> str:
    with _open_regular(path, follow_symlinks=True) as source:
        return _hash_stream(source)[0]


def dump_json(path: Path, obj) -> None:
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".json-", dir=path.parent, delete=False
        ) as out:
            temp = Path(out.name)
            json.dump(obj, out, ensure_ascii=False, allow_nan=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _regular_parts(name: str, *, normalize: bool = False) -> tuple:
    # Treat ZIP names and manifest paths as POSIX, not as host-dependent paths.
    if (
        not name or len(name.encode("utf-8")) > 1024 or name.startswith("/")
        or "\\" in name or ":" in name or any(ord(char) < 32 or ord(char) == 127 for char in name)
    ):
        raise ValueError(f"unsafe relative path: {name!r}")
    parts = name.split("/")
    if normalize:
        parts = [part for part in parts if part not in {"", "."}]
    if len(parts) > 32 or any(
        part in {"", ".", ".."} or len(part.encode("utf-8")) > 255 for part in parts
    ):
        raise ValueError(f"unsafe relative path: {name!r}")
    return tuple(parts)


def _check_zip_directory(path: Path) -> None:
    # Check actual central-directory entries before ZipFile builds an in-memory
    # list. A small archive can otherwise contain hundreds of thousands of entries.
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        start = max(0, size - (65_535 + 22))
        source.seek(start)
        ending = source.read()
        offset = ending.rfind(b"PK\x05\x06")
        if offset < 0 or len(ending) - offset < 22:
            raise ValueError("ZIP end of central directory not found")
        _, disk, directory_disk, disk_count, count, length, _, comment_size = (
            struct.unpack_from("<4s4H2IH", ending, offset)
        )
        if count > _MAX_MEMBERS:
            raise QAError("input_too_large", f"ZIP exceeds {_MAX_MEMBERS} members")
        end = start + offset
        pos = end - length
        if disk or directory_disk or disk_count != count or pos < 0 or offset + 22 + comment_size != len(ending):
            raise ValueError("invalid or unsupported ZIP central directory")
        actual = 0
        while pos < end:
            source.seek(pos)
            header = source.read(46)
            if len(header) != 46 or not header.startswith(b"PK\x01\x02"):
                raise ValueError("invalid ZIP central directory member")
            pos += 46 + sum(struct.unpack_from("<3H", header, 28))
            actual += 1
            if actual > _MAX_MEMBERS:
                raise QAError("input_too_large", f"ZIP exceeds {_MAX_MEMBERS} members")
        if pos != end or actual != count:
            raise ValueError("inconsistent ZIP central directory")


def _extract_zip(path: Path, resources: Path) -> None:
    _check_zip_directory(path)
    with zipfile.ZipFile(path) as archive:
        members = {}
        declared = 0
        for info in archive.infolist():
            parts = _regular_parts(info.orig_filename, normalize=True)
            mode = stat.S_IFMT(info.external_attr >> 16)
            directory = info.is_dir() or mode == stat.S_IFDIR or bool(info.external_attr & 0x10)
            if mode not in {0, stat.S_IFDIR if directory else stat.S_IFREG}:
                raise ValueError(f"unsupported ZIP member type: {info.orig_filename!r}")
            if info.flag_bits & 1 or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise ValueError(f"unsupported ZIP member encoding: {info.orig_filename!r}")
            if (not parts and not directory) or (directory and info.file_size):
                raise ValueError(f"invalid ZIP member: {info.orig_filename!r}")
            if parts in members:
                raise ValueError(f"duplicate ZIP path: {info.orig_filename!r}")
            members[parts] = (info, directory)
            declared += info.file_size
            if declared > _MAX_EXPANDED:
                raise QAError("input_too_large", "ZIP exceeds 160 MiB expanded")

        entry = members.get(("index.html",))
        if entry is None or entry[1]:
            raise ValueError("ZIP must contain a root index.html")
        for parts in members:
            for index in range(1, len(parts)):
                ancestor = members.get(parts[:index])
                if ancestor is not None and not ancestor[1]:
                    raise ValueError(f"ZIP path crosses a file: {'/'.join(parts)!r}")

        expanded = 0
        for parts, (info, directory) in members.items():
            target = resources.joinpath(*parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            # ZipExtFile truncates at the declared size. Let an extra byte
            # through so a forged small header cannot silently hide output.
            probe = copy(info)
            probe.file_size += 1
            with archive.open(probe) as source, target.open("xb") as out:
                for chunk in iter(lambda: source.read(_BLOCK), b""):
                    size += len(chunk)
                    expanded += len(chunk)
                    if expanded > _MAX_EXPANDED:
                        raise QAError("input_too_large", "ZIP exceeds 160 MiB expanded")
                    if size > info.file_size:
                        raise ValueError(f"inconsistent ZIP member size: {info.orig_filename!r}")
                    out.write(chunk)
            if size != info.file_size:
                raise ValueError(f"inconsistent ZIP member size: {info.orig_filename!r}")
            target.chmod(0o444)


def _snapshot(path: Path, target: Path) -> str:
    try:
        with _open_regular(path, follow_symlinks=True) as source:
            before = os.fstat(source.fileno())
            if before.st_size > _MAX_INPUT:
                raise OverflowError
            with target.open("xb") as out:
                sha, size = _hash_stream(source, limit=_MAX_INPUT, target=out)
            after = os.fstat(source.fileno())
    except OverflowError as exc:
        raise QAError("input_too_large", "input exceeds 40 MiB") from exc
    except FileNotFoundError as exc:
        raise QAError("artifact_not_found", str(exc)) from exc
    if size != before.st_size or (before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_mtime_ns, after.st_ctime_ns
    ):
        raise QAError("input_not_self_contained", "input changed while staging")
    return sha


def stage_input(path: Path, root: Path) -> dict:
    """Publish a frozen input under root/resources; entry is relative to that directory."""
    suffix = path.suffix.lower()
    if suffix not in {".html", ".htm", ".zip"}:
        raise QAError("input_not_self_contained", "input must be a single HTML, HTM or ZIP file")
    resources = root / "resources"
    try:
        root.mkdir(parents=True, exist_ok=True)
        if resources.is_symlink() or (
            resources.exists() and (not resources.is_dir() or any(resources.iterdir()))
        ):
            raise ValueError("resource directory is not empty")
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=root) as work:
            snapshot = Path(work) / "input"
            staged = Path(work) / "resources"
            staged.mkdir()
            artifact_sha = _snapshot(path, snapshot)
            entry = "index.html"
            if suffix == ".zip":
                _extract_zip(snapshot, staged)
                entry_sha = digest(staged / entry)
            else:
                os.replace(snapshot, staged / entry)
                (staged / entry).chmod(0o444)
                entry_sha = artifact_sha
            os.rename(staged, resources)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, struct.error) as exc:
        raise QAError("input_not_self_contained", str(exc)) from exc
    return {"artifact_sha256": artifact_sha, "entry_sha256": entry_sha, "entry": entry}


def _unique_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"non-finite JSON number: {value}")
    return parsed


def _read_json(path: Path, limit: int, code: str, *, follow_symlinks: bool = False, root_type=dict):
    try:
        with _open_regular(path, follow_symlinks=follow_symlinks) as source:
            raw = source.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("JSON exceeds byte budget")
        obj = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_finite_float, parse_float=_finite_float,
        )
        if not isinstance(obj, root_type):
            raise ValueError("expected a JSON array" if root_type is list else "expected a JSON object")
        return obj, hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, RecursionError) as exc:
        raise QAError(code, f"{path.name}: {exc}") from exc


def _require(condition, code: str, detail: str) -> None:
    if not condition:
        raise QAError(code, detail)


def _text(value, max_length: int) -> bool:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        return False
    return not any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def _is_time(value, limit=None) -> bool:
    return (
        type(value) in {int, float} and value >= 0
        and (type(value) is int or math.isfinite(value))
        and (limit is None or value <= limit)
    )


def _is_hash(value) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _evidence_parts(item: dict, used_paths: set, label: str) -> tuple:
    code = "recording_invalid"
    _require(_is_hash(item.get("sha256")), code, f"{label}.sha256 is invalid")
    path = item.get("path")
    _require(_text(path, 1024), code, f"{label}.path is invalid")
    try:
        parts = _regular_parts(path)
    except ValueError as exc:
        raise QAError(code, f"{label}.path: {exc}") from exc
    _require(parts not in used_paths, code, f"duplicate or reserved evidence path: {path!r}")
    used_paths.add(parts)
    return parts


def _verify_file(root: Path, parts: tuple, expected_sha: str, limit: int, expected_size=None) -> int:
    path = root
    try:
        for part in parts[:-1]:
            path = path / part
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise ValueError("evidence paths must not traverse symlinks or non-directories")
        path = path / parts[-1]
        with _open_regular(path) as source:
            size = os.fstat(source.fileno()).st_size
            _require(0 < size <= limit, "evidence_invalid", f"invalid evidence size: {path.name}")
            _require(expected_size is None or size == expected_size, "evidence_stale", f"size changed: {path.name}")
            sha, actual_size = _hash_stream(source, limit=limit)
    except FileNotFoundError as exc:
        raise QAError("evidence_missing", str(exc)) from exc
    except (ValueError, OSError, OverflowError) as exc:
        raise QAError("evidence_invalid", str(exc)) from exc
    _require(actual_size == size and sha == expected_sha, "evidence_stale", f"evidence changed: {path.name}")
    return size


def _load_recording(recording_path: Path, artifact: Path):
    code = "recording_invalid"
    _require(recording_path.name != "review.json", code, "review.json is reserved for the review")
    record, recording_sha = _read_json(recording_path, _MAX_RECORDING_JSON, code)
    _require(record.get("schema") == _RECORDING, code, "unsupported recording schema")
    _require(record.get("ok", True) is True, code, "recording is not successful")
    run_id = record.get("run_id")
    _require(isinstance(run_id, str) and _RUN_ID.fullmatch(run_id), code, "invalid run_id")
    artifact_path = record.get("artifact_path")
    _require(
        _text(artifact_path, 4096) and "\x00" not in artifact_path and Path(artifact_path).is_absolute(),
        code, "artifact_path must be absolute",
    )
    expected_artifact_sha = record.get("artifact_sha256")
    _require(_is_hash(expected_artifact_sha), code, "invalid artifact_sha256")
    review_status = record.get("review_status")
    _require(
        isinstance(review_status, str) and review_status in _RECORDING_STATUSES,
        code, "invalid review_status",
    )
    for name in ("checks", "machine_scores"):
        _require(isinstance(record.get(name), dict), code, f"{name} must be an object")
    for name in ("failed_checks", "coverage_gaps"):
        _require(isinstance(record.get(name), list), code, f"{name} must be an array")

    video = record.get("video")
    _require(isinstance(video, dict), code, "video must be an object")
    duration = video.get("duration_ms")
    _require(_is_time(duration, _MAX_DURATION_MS) and duration > 0, code, "invalid video.duration_ms")
    if "summary_start_ms" in video:
        summary = video["summary_start_ms"]
        _require(_is_time(summary, duration) and 0 < summary < duration, code, "invalid video.summary_start_ms")
    video_size = video.get("bytes")
    _require(type(video_size) is int and 0 < video_size <= _MAX_VIDEO, code, "invalid video.bytes")
    paths = {(recording_path.name,), ("review.json",)}
    video_parts = _evidence_parts(video, paths, "video")

    frames = record.get("frames")
    _require(isinstance(frames, list) and len(frames) <= _MAX_MEMBERS, code, "invalid frames array")
    frame_ids = set()
    frame_paths = []
    for frame in frames:
        _require(isinstance(frame, dict), code, "frame must be an object")
        frame_id = frame.get("id")
        _require(
            _text(frame_id, 128) and frame_id != "video" and frame_id not in frame_ids,
            code, "invalid, duplicate or reserved frame id",
        )
        frame_ids.add(frame_id)
        _require(_is_time(frame.get("video_ms"), duration), code, f"invalid video_ms for {frame_id!r}")
        if "source_ms" in frame:
            _require(_is_time(frame["source_ms"]), code, f"invalid source_ms for {frame_id!r}")
        frame_paths.append(_evidence_parts(frame, paths, f"frame {frame_id!r}"))

    try:
        with _open_regular(artifact, follow_symlinks=True) as source:
            artifact_sha, _ = _hash_stream(source, limit=_MAX_INPUT)
    except FileNotFoundError as exc:
        raise QAError("artifact_not_found", str(exc)) from exc
    except (OSError, OverflowError) as exc:
        raise QAError("evidence_invalid", f"cannot read artifact: {exc}") from exc
    _require(artifact_sha == expected_artifact_sha, "evidence_stale", "artifact hash changed")
    root = recording_path.parent.resolve()
    _verify_file(root, video_parts, video["sha256"], _MAX_VIDEO, video_size)
    budget = _MAX_EXPANDED
    for frame, parts in zip(frames, frame_paths):
        budget -= _verify_file(root, parts, frame["sha256"], min(budget, _MAX_FRAME))
    return record, recording_sha


def load_recording(recording_path: Path, artifact: Path) -> dict:
    """Return the unchanged manifest after checking its input and evidence files."""
    return _load_recording(recording_path, artifact)[0]


def _validate_sheet(sheet: dict, record: dict, recording_sha: str, *, saved: bool) -> dict:
    code = "review_invalid" if saved else "score_invalid"
    if saved:
        _require(sheet.get("schema") == _REVIEW, code, "unsupported review schema")
    recording_hash = sheet.get("recording_sha256")
    video_hash = sheet.get("video_sha256")
    _require(_is_hash(recording_hash) and _is_hash(video_hash), code, "score sheet requires both SHA-256 bindings")
    _require(
        recording_hash == recording_sha and video_hash == record["video"]["sha256"],
        "review_stale" if saved else code, "score sheet does not match the recording and video",
    )
    _require(sheet.get("rubric") == _RUBRIC, code, "unsupported rubric")
    modality = sheet.get("modality")
    _require(modality in ("video", "frames"), code, "modality must be video or frames")
    scorer = sheet.get("scorer")
    _require(_text(scorer, 256), code, "scorer is required")
    scores = sheet.get("scores")
    _require(
        isinstance(scores, dict) and set(scores) == set(_DIMENSIONS), code,
        "scores must contain exactly guide, mechanic, pacing, layout, copy and endcard",
    )

    video = record["video"]
    duration = video.get("summary_start_ms", video["duration_ms"] + 1) - 1
    frames = {frame["id"]: frame["video_ms"] for frame in record["frames"]}
    validated = {}
    issues = []
    for dimension in _DIMENSIONS:
        score = scores[dimension]
        _require(isinstance(score, dict), code, f"{dimension}: expected an object")
        status = score.get("status")
        value = score.get("score")
        if status != "scored":
            _require(
                isinstance(status, str) and status in _EMPTY_STATUSES and "score" in score
                and value is None and _text(score.get("reason"), 2048),
                code, f"{dimension}: an unscored item requires a null score and a reason",
            )
            validated[dimension] = {"status": status, "score": None, "reason": score["reason"]}
            continue

        start, end = score.get("start_ms"), score.get("end_ms")
        note, refs = score.get("note"), score.get("evidence_refs")
        _require(type(value) is int and value in {0, 2, 5}, code, f"{dimension}: invalid score")
        _require(
            _is_time(start, duration) and _is_time(end, duration) and start <= end,
            code, f"{dimension}: time range must be inside the original footage, before the CTA summary",
        )
        _require(_text(note, 2048), code, f"{dimension}: a note is required")
        _require(isinstance(refs, list) and 0 < len(refs) <= len(frames) + 1, code, f"{dimension}: invalid evidence_refs")
        seen = set()
        for ref in refs:
            _require(_text(ref, 128) and ref not in seen, code, f"{dimension}: invalid or duplicate evidence reference")
            seen.add(ref)
            if ref == "video":
                _require(modality == "video", code, f"{dimension}: frame review cannot reference video")
            else:
                _require(
                    ref in frames and start <= frames[ref] <= end,
                    code, f"{dimension}: frame {ref!r} is unknown or outside the score range",
                )
        item = {
            "status": status, "score": value, "start_ms": start, "end_ms": end,
            "note": note, "evidence_refs": refs,
        }
        validated[dimension] = item
        if value < 5:
            issues.append({"dimension": dimension, **item})

    review = {
        "schema": _REVIEW, "recording_sha256": recording_hash, "video_sha256": video_hash,
        "rubric": _RUBRIC, "modality": modality, "scorer": scorer, "scores": validated,
        "visual_issues": issues, "review_status": record["review_status"],
    }
    if "model_version" in sheet:
        _require(_text(sheet["model_version"], 256), code, "invalid model_version")
        review["model_version"] = sheet["model_version"]
    return review


def save_review(recording_path: Path, artifact: Path, sheet_path: Path) -> dict:
    """Validate a score sheet and atomically replace the recording's sidecar review."""
    record, recording_sha = _load_recording(recording_path, artifact)
    sheet, _ = _read_json(sheet_path, _MAX_REVIEW_JSON, "score_invalid", follow_symlinks=True)
    review = _validate_sheet(sheet, record, recording_sha, saved=False)
    review_path = recording_path.with_name("review.json")
    destination = review_path.parent.resolve() / review_path.name
    _require(
        destination not in {artifact.resolve(), artifact.parent.resolve() / artifact.name},
        "review_write_failed", "review destination is the supplied artifact",
    )
    try:
        dump_json(review_path, review)
    except OSError as exc:
        raise QAError("review_write_failed", str(exc)) from exc
    write_report(recording_path, show(recording_path, artifact))
    return review


def _esc(value) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def production_notes(html: str) -> list[dict]:
    """Static checks aligned with playable-ad-forge. They do not change review_status."""
    text = html or ""
    notes = []

    def add(note_id, status, title, detail, prompt):
        notes.append({"id": note_id, "status": status, "title": title, "detail": detail, "prompt": prompt})

    limits = re.findall(r"playLimit\s*:\s*(false|\d+)", text)
    if any(item == "false" or (item.isdigit() and int(item) > 30) for item in limits):
        add("play_limit", "failed", "主动游玩上限",
            "页面把 playLimit 设成 false 或大于 30，30 秒终场不会按制作要求发生。",
            "把 playLimit 留在不超过 30 秒的主动游玩。不要设成 false，也不要为了凑终场去改计分。")
    elif any(item.isdigit() and int(item) <= 30 for item in limits):
        add("play_limit", "passed", "主动游玩上限", "playLimit 不超过 30 秒。", "")
    if re.search(r"autoRedirectNetworks\s*:\s*\[\s*\]", text):
        add("auto_redirect_networks", "failed", "自动跳转网络",
            "autoRedirectNetworks 是空数组，终场条件触发也不会打开商店。",
            "删掉 autoRedirectNetworks。成功或失败应立刻由页面请求商店，约 30 秒的终场再等 1.5 秒后请求。不要把这个数组设成空。")
    elif re.search(r"autoRedirectNetworks\s*:", text):
        add("auto_redirect_networks", "failed", "自动跳转网络",
            "页面显式写了 autoRedirectNetworks。制作要求是不要设置它。",
            "删掉 autoRedirectNetworks，让运行时按当前渠道自己请求商店。")
    labels = []
    for quoted in re.findall(r"""['"]([^'"]{1,48})['"]""", text):
        low = quoted.lower()
        if "http" in low or "play.google" in low or "apple.com" in low:
            continue
        if any(word in low for word in ("app store", "google play", "play store")):
            labels.append(quoted)
        elif re.search(r"\b(ios|android|apple)\b", low) and re.search(r"download|install|获取|下载", low):
            labels.append(quoted)
    if labels:
        add("cta_label", "failed", "下载文案",
            "文案里出现了商店或系统名：" + "、".join(labels[:4]),
            "下载按钮不要写 App Store、Google Play、Play Store、iOS、Android 或 Apple。改成 DOWNLOAD NOW、DESCARGAR AHORA、DESCARREGAR AGORA 或立即下载。")
    quoted = re.findall(r"""['"]([^'"]{1,48})['"]""", text)
    replay_labels = [item for item in quoted if re.search(r"play again|^replay$|^retry$|再玩一次|再试一次|重玩", item, re.I)]
    if replay_labels:
        add("replay", "failed", "终场重玩",
            "按钮文案里有重玩或再试：" + "、".join(replay_labels[:4]),
            "去掉 Play Again、Replay、Retry、再玩一次和对应热区。终场只留一个下载入口，打开商店失败时这颗按钮仍然可用。")
    audio_labels = [item for item in quoted
                    if re.search(r"静音|音量|sound off|sound on", item, re.I)
                    or (re.search(r"\b(mute|unmute|volume)\b", item, re.I) and not re.fullmatch(r"mute|unmute|volume", item, re.I))]
    if audio_labels:
        add("audio_controls", "failed", "声音控件",
            "按钮文案里有声音开关：" + "、".join(audio_labels[:4]),
            "去掉静音、音量、喇叭图标和对应热区。任意一次真实点击可以打开声音，但不要做声音按钮。")
    if "PA.t(" in text:
        def has_locale(name):
            return re.search(rf"""['"]{name}['"]|(?:^|[^\w]){name}\s*:""", text) is not None
        locales = {name for name in ("en", "es", "pt", "es-ES", "pt-PT", "pt-BR") if has_locale(name)}
        missing = [name for name in ("en", "es", "pt") if name not in locales and not (name == "es" and "es-ES" in locales) and not (name == "pt" and ("pt-PT" in locales or "pt-BR" in locales))]
        if missing:
            add("i18n", "failed", "文案语言",
                "使用了 PA.t，但没有看到这些语言：" + "、".join(missing),
                "所有界面、提示、结算和下载文案都走 PA.t。至少补全英文、西班牙文（含 es-ES）和葡萄牙文（含 pt-PT）。不要从浏览器语言或商店链接猜测语言。")
        else:
            add("i18n", "passed", "文案语言", "已看到英文、西班牙文和葡萄牙文的语言标记。", "")
    return notes


def revision_prompts(shown: dict) -> list[dict]:
    """Paste-ready revision prompts for playable-ad-forge. Only gaps become prompts."""
    checks = shown.get("checks") or {}
    scores = shown.get("visual_scores") or {}
    profile = shown.get("profile") or {}
    events = (shown.get("timeline") or {}).get("events") or []
    prompts = []

    def add(title, text):
        prompts.append({"title": title, "text": text.strip()})

    end = checks.get("end_rule") or {}
    if end.get("status") == "failed" and end.get("reason") == "end_rule_without_store_request":
        add("终场要自己请求商店",
            "这次终场条件已经触发，但页面没有发出商店请求。请按现有玩法补上："
            "第一次有效操作调用 PA.session.start()，每次真实成功调用 success()，每次真实失败调用 fail()。"
            "成功达到约定次数、失败 3 次，或主动游玩约 30 秒时，由页面自己请求商店。不要用结束按钮或 Download 代替这次自动请求。")
    elif end.get("status") == "failed":
        add("补上成功、失败和 30 秒终场",
            "这次实玩超过终场窗口，页面仍没有自己请求商店。请保留现在的操作，不要改规则去凑次数。"
            "默认在成功若干次、失败 3 次或主动游玩约 30 秒后请求商店。playLimit 不要大于 30，也不要设成 false。"
            "不要设置 autoRedirectNetworks。未操作的观众不能自动打开商店。")
    if not profile.get("audio_track") and not any(e.get("kind") == "audio_output" for e in events):
        add("补上配乐和动作音效",
            "这次没有采到页面自己播放的声音。请加上与玩法匹配的器乐配乐和动作音效。"
            "任意一次落在可见画面上的真实点击可以打开声音；只有有效游戏操作才开始游玩、推进进度或播放动作音。"
            "画面上不要音量、静音或重玩控件。")
    first = next((e for e in events if e.get("kind") == "cta" and e.get("action_id") == "a1" and e.get("trusted_input")), None)
    if first:
        add("第一下不要打开商店",
            "第一次可信操作就请求了商店。开场下载不能让游戏开始，第一次有效游玩也不能直接打开商店。"
            "applovin、unity 和 mraid 上第一下点 PLAY FREE 不能打开商店。")
    for note in shown.get("production") or []:
        if note.get("status") == "failed" and note.get("prompt"):
            add(note.get("title") or note["id"], note["prompt"])
    for name in _DIMENSIONS:
        item = scores.get(name) or {}
        if item.get("status") == "scored" and item.get("score") in {0, 2}:
            add(_DIMENSION_LABELS[name],
                f"观感「{_DIMENSION_LABELS[name]}」是 {item['score']} 分。{item.get('note') or ''}"
                "请只改这一处的可见表现，保留已经成立的操作和终场。")
    if not prompts:
        add("保持已观察到的终场",
            "这次实玩已经看到页面自己的终场或商店请求。若还要打磨，只改画面和手感，不要改掉现有的成功、失败和约 30 秒跳转。")
    scope = (
        "请按 playable-ad-forge 修订这份现有试玩 HTML：从当前文件改，保留没有问题的机制、素材、语言和渠道，不要整份重做。\n"
        "一个动作要在大约 2 秒内看懂。游戏等待玩家，不能自己代打、自动选牌或救援。\n"
        "终场展示这一局的真实结果，只留一个下载入口。"
    )
    return [{"title": "修订范围", "text": scope}, *prompts]


def render_report(shown: dict) -> str:
    """Self-contained HTML report. Visual rows stay empty until score runs."""
    video = shown.get("video") or {}
    profile = shown.get("profile") or {}
    timeline = shown.get("timeline") or {}
    actions = timeline.get("actions") or []
    events = timeline.get("events") or []
    checks = shown.get("checks") or {}
    scores = shown.get("visual_scores") or {}
    width, height = video.get("width"), video.get("height")
    duration = video.get("duration_ms")
    caption = (shown.get("caption") or "").replace("\n", " / ")
    check_rows = []
    for name, item in checks.items():
        if isinstance(item, dict):
            check_rows.append(
                f"<tr><td>{_esc(name)}</td><td>{_esc(item.get('status'))}</td><td>{_esc(item.get('reason') or '')}</td></tr>"
            )
    notable = [e for e in events if e.get("kind") in {"cta", "end_rule", "store_navigation", "host_message"}]
    event_rows = "".join(
        f"<li>{_esc(e.get('source_ms'))} ms · {_esc(e.get('kind'))} · {_esc(e.get('reason') or e.get('api') or '')}</li>"
        for e in notable
    ) or "<li>窗口内没有终场规则或商店请求。</li>"
    score_rows = []
    for name in _DIMENSIONS:
        item = scores.get(name) or {}
        score = item.get("score")
        score_rows.append(
            "<tr><td>{label}</td><td>{status}</td><td>{score}</td><td>{note}</td></tr>".format(
                label=_esc(_DIMENSION_LABELS[name]),
                status=_esc(item.get("status") or "not_performed"),
                score="" if score is None else _esc(score),
                note=_esc(item.get("note") or item.get("reason") or "未评分"),
            )
        )
    note_rows = []
    for note in shown.get("production") or []:
        note_rows.append(
            f"<tr><td>{_esc(note.get('title'))}</td><td>{_esc(note.get('status'))}</td><td>{_esc(note.get('detail') or '')}</td></tr>"
        )
    prompt_blocks = []
    for index, prompt in enumerate(revision_prompts(shown), 1):
        prompt_blocks.append(
            f"<article><h3>{_esc(prompt['title'])}</h3>"
            f"<button type=\"button\" data-copy=\"p{index}\">复制</button>"
            f"<pre id=\"p{index}\">{_esc(prompt['text'])}</pre></article>"
        )
    production_table = (
        "<table><thead><tr><th>要求</th><th>状态</th><th>这次看到的</th></tr></thead>"
        f"<tbody>{''.join(note_rows)}</tbody></table>"
        if note_rows else "<p>这次没有从源码读到制作项。终场、声音和观感仍以下面的实玩结果为准。</p>"
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>试玩实操质检</title>
<style>
body {{ margin: 0; background: #f4f1ea; color: #1c1915; font: 16px/1.5 "Songti SC", "Noto Serif CJK SC", serif; }}
main {{ max-width: 880px; margin: 0 auto; padding: 32px 20px 64px; }}
h1 {{ font-size: 32px; line-height: 1.2; margin: 0 0 8px; }}
h2 {{ font-size: 22px; margin: 36px 0 12px; }}
h3 {{ font-size: 16px; margin: 0 0 8px; }}
p, li {{ font-family: "Avenir Next", "PingFang SC", sans-serif; }}
.meta {{ display: grid; gap: 6px; padding: 16px; background: #fffdf8; border: 1px solid #ded6c8; }}
table {{ width: 100%; border-collapse: collapse; background: #fffdf8; }}
th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #ded6c8; vertical-align: top; font-family: "Avenir Next", "PingFang SC", sans-serif; font-size: 14px; }}
article {{ position: relative; margin: 0 0 16px; padding: 12px 12px 8px; background: #fffdf8; border: 1px solid #ded6c8; }}
pre {{ white-space: pre-wrap; margin: 0; font: 14px/1.45 ui-monospace, "Sarasa Mono SC", monospace; }}
button {{ float: right; font: 13px sans-serif; padding: 4px 10px; }}
</style>
</head>
<body>
<main>
<h1>试玩实操质检</h1>
<p>机器检查和观感分分开。未看见的维度留空。这里不是送审结论，也没有总分。</p>
<section class="meta">
<div>画面 {_esc(width)}×{_esc(height)}，成片 {_esc(duration)} ms，路径 {_esc(profile.get('play_path') or 'unknown')}</div>
<div>操作 {_esc(len(actions))} 次，音轨 {_esc(profile.get('audio_track'))}</div>
<div>机器结论 {_esc(shown.get('review_status'))}，失败项 {_esc(', '.join(shown.get('failed_checks') or []) or '无')}</div>
<div>片尾 {_esc(caption)}</div>
</section>
<h2>机器检查</h2>
<table><thead><tr><th>检查</th><th>状态</th><th>原因</th></tr></thead><tbody>{''.join(check_rows)}</tbody></table>
<h2>终场与商店请求</h2>
<ul>{event_rows}</ul>
<h2>六维观感</h2>
<table><thead><tr><th>维度</th><th>状态</th><th>分数</th><th>说明</th></tr></thead><tbody>{''.join(score_rows)}</tbody></table>
<h2>制作要求</h2>
<p>对照 playable-ad-forge：终场由页面在成功、失败 3 次或约 30 秒时自己请求商店；下载文案不写商店名；终场不重玩；画面无声音开关；文案至少覆盖英文、西班牙文和葡萄牙文。</p>
{production_table}
<h2>下次优化可粘贴的提示</h2>
<p>下面每段都可以直接交给试玩制作。修订范围始终保留，其余只列出这次确实看到的缺口。</p>
{''.join(prompt_blocks)}
</main>
<script>
document.addEventListener('click', (event) => {{
  const button = event.target.closest('button[data-copy]');
  if (!button) return;
  const text = document.getElementById(button.dataset.copy).innerText;
  navigator.clipboard.writeText(text).then(() => {{ button.textContent = '已复制'; }});
}});
</script>
</body>
</html>
"""


def write_report(recording_path: Path, shown: dict) -> None:
    path = Path(recording_path).with_name("report.html")
    path.write_text(render_report(shown), encoding="utf-8")


def agent_summary(shown: dict, root: Path) -> dict:
    """Return the fields needed to review a recording without its event trace."""
    video = shown.get("video") if isinstance(shown.get("video"), dict) else {}
    video_path = video.get("path")
    if isinstance(video_path, str) and not Path(video_path).is_absolute():
        video = {**video, "path": str((root / video_path).resolve())}
    checks = {}
    for name, item in (shown.get("checks") or {}).items():
        if isinstance(item, dict):
            checks[name] = {key: item.get(key) for key in ("status", "reason", "score") if key in item}
    frames = []
    for frame in shown.get("frames") or []:
        if not isinstance(frame, dict):
            continue
        relative = frame.get("path")
        frames.append({
            "id": frame.get("id"),
            "path": str((root / relative).resolve()) if isinstance(relative, str) else None,
            "video_ms": frame.get("video_ms"),
            "source_ms": frame.get("source_ms"),
        })
    profile = shown.get("profile") if isinstance(shown.get("profile"), dict) else {}
    actions = (shown.get("timeline") or {}).get("actions") or []
    feedback_count = sum(action.get("feedback") == "visible_change" for action in actions)
    return {
        "ok": True, "command": "show", "summary": True,
        "recording_sha256": shown.get("recording_sha256"),
        "artifact_sha256": shown.get("artifact_sha256"),
        "review_status": shown.get("review_status"),
        "failed_checks": shown.get("failed_checks"),
        "coverage_gaps": shown.get("coverage_gaps"),
        "caption": shown.get("caption"),
        "user_accepted": shown.get("user_accepted"),
        "submit_ready": shown.get("submit_ready"),
        "video": {key: video.get(key) for key in ("path", "sha256", "duration_ms", "width", "height") if key in video},
        "frames": frames, "checks": checks, "page_hint": profile.get("page_hint"),
        "playback": {"actions": len(actions), "visible_feedback_actions": feedback_count,
                     "gameplay_progress_requires_review": True},
        "note": "Use these frame paths for the one visual review. Do not read recording.json.",
    }


def show(recording_path: Path, artifact: Path) -> dict:
    """Compose the verified recording and visual scores without writing anything."""
    record, recording_sha = _load_recording(recording_path, artifact)
    review_path = recording_path.with_name("review.json")
    if review_path.exists() or review_path.is_symlink():
        sheet, _ = _read_json(review_path, _MAX_REVIEW_JSON, "review_invalid")
        review = _validate_sheet(sheet, record, recording_sha, saved=True)
        scores, issues = review["scores"], review["visual_issues"]
    else:
        review = None
        scores = {
            name: {"status": "not_performed", "score": None, "reason": "No visual review saved."}
            for name in _DIMENSIONS
        }
        issues = []
    return {
        **record, "recording_sha256": recording_sha, "review": review,
        "visual_scores": scores, "visual_issues": issues,
        "user_accepted": "NOT VERIFIED", "submit_ready": False,
    }
