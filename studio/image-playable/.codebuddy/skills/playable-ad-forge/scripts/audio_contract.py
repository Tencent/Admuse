"""Offline evidence contract for selected audio. It validates wiring, not rights or taste."""
import hashlib
import json
import re
from urllib.parse import urlsplit


LEDGER = "assets/audio_sources.json"
RECEIPT = "assets/web/.audio-prep.json"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _text(entry, key):
    return isinstance(entry.get(key), str) and bool(entry[key].strip())


def _public_url(value):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in ("https", "http") and bool(url.hostname) and url.username is None
    except ValueError:
        return False


def load_ledger(root):
    """Return records keyed by runtime/manifest name; errors are actionable before build."""
    data = _read(root / LEDGER)
    if not isinstance(data, dict) or not isinstance(data.get("tracks"), list):
        raise ValueError(f"{LEDGER}: expected an object with a tracks list")
    tracks = {}
    for row in data["tracks"]:
        if not isinstance(row, dict):
            raise ValueError(f"{LEDGER}: expected a track object")
        name = row.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name, re.ASCII) or name in tracks:
            raise ValueError(f"{LEDGER}: invalid or duplicate track name {name!r}")
        if row.get("kind") not in ("music", "sfx") or not _text(row, "use"):
            raise ValueError(f"{name}: record kind (music/sfx) and the scene or action in use")
        origin = row.get("origin")
        if origin == "licensed":
            if not all(_text(row, key) for key in ("title", "author", "license", "edits")) or not all(
                _public_url(row.get(key)) for key in ("source_url", "license_url")
            ):
                raise ValueError(f"{name}: record the asset page, author, licence URL and edits")
            if row["license"].lower().replace(" ", "-").startswith("cc-by") and not _text(row, "attribution"):
                raise ValueError(f"{name}: record how attribution accompanies the deliverable")
        elif origin == "supplied":
            if not _text(row, "rights_evidence"):
                raise ValueError(f"{name}: record the confirmation of advertising rights")
        elif origin == "synthesized":
            if not _text(row, "fallback_reason"):
                raise ValueError(f"{name}: record why synthesis was chosen for this cue")
        else:
            raise ValueError(f"{name}: invalid origin {origin!r}")
        if "probe" in row and row["probe"] not in ("active", "fail"):
            raise ValueError(f"{name}: probe must name the active or fail QA route")
        tracks[name] = row
    if not any(row["kind"] == "music" for row in tracks.values()) and not _text(data, "music_omission"):
        raise ValueError(f"{LEDGER}: record why the build intentionally omits music")
    for kind in ("music", "sfx"):
        entries = [row for row in tracks.values() if row["kind"] == kind]
        if entries and not any("probe" in row for row in entries):
            raise ValueError(f"{LEDGER}: mark a key {kind} track with its probe route")
    return tracks


def audio_inputs(root, manifest):
    """Validate the selected inputs independently of ffmpeg and the current output files."""
    tracks = load_ledger(root)
    entries = manifest.get("audio", [])
    by_name = {}
    for entry in entries:
        name = entry["name"]
        if name in by_name:
            raise ValueError(f"duplicate manifest audio: {name}")
        by_name[name] = entry
    if tracks.keys() != by_name.keys():
        raise ValueError(f"{LEDGER} and manifest audio names differ: {sorted(tracks.keys() ^ by_name.keys())}")
    for name, entry in by_name.items():
        source = (root / entry["src"]).resolve()
        if not source.is_relative_to(root.resolve()) or not source.is_file():
            raise ValueError(f"{name}: manifest audio must point to a local project file")
    return tracks, by_name


def audio_fingerprints(root, entries):
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    return {name: {"entry": entry, "source": digest(root / entry["src"]),
                   "encoded": digest(root / "assets/web" / f"{name}.mp3")}
            for name, entry in entries.items()}


def prepared_audio(root):
    """Reject missing or stale encoded audio before using it as build/QA evidence."""
    tracks, entries = audio_inputs(root, _read(root / "assets/manifest.json"))
    fingerprints = audio_fingerprints(root, entries)
    if _read(root / RECEIPT) != fingerprints:
        raise ValueError("selected audio or encoding changed; rerun prep_assets.py")
    return {name: {**row, "sha256": fingerprints[name]["encoded"]} for name, row in tracks.items()}
