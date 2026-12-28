"""Cleared-audio catalogue, local import, and a markup-only audio survey.

The survey counts what any engine's HTML shows. It does not decode media, name
a background bed, or prove playback. This module does not open a network
connection. The main agent downloads a production file with the host
`download_url` tool, then `audio-import` checks the declared licence and
encodes a local MP3. Synthesis stays a fallback.
"""
from __future__ import annotations

import os
import re
import subprocess
from html.parser import HTMLParser
from urllib.parse import urlsplit

ALLOWED_HOSTS = ("opengameart.org", "freepd.cn", "incompetech.com")
BLOCKED_HOSTS = {
    "mixkit.co": "mixkit_excludes_playable",
    "aigei.com": "aigei_item_blocked",
    "pixabay.com": "pixabay_unreachable",
    "sfxmint.com": "sfxmint_needs_credentials",
}
MAX_ENCODED_BYTES = 480 * 1024
AUDIO_EXTS = (".mp3", ".ogg", ".wav", ".m4a", ".aac", ".flac")
_ENGINE_HINTS = (
    ("web_audio", re.compile(r"AudioContext|webkitAudioContext")),
    ("html_audio", re.compile(r"<audio\b", re.I)),
    ("howler", re.compile(r"\bHowl\b")),
    ("cocos_audio", re.compile(r"cc\.audioEngine|AudioSource")),
    ("unity_audio", re.compile(r"UnityLoader|createUnityInstance")),
    ("pixi_sound", re.compile(r"PIXI\.sound|@pixi/sound")),
    ("phaser_audio", re.compile(r"\bthis\.sound\b|Phaser\.Sound")),
)


class _AudioTags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags = self.loops = 0

    def handle_starttag(self, tag, attrs):
        if tag == "audio":
            self.tags += 1
            self.loops += any(key == "loop" for key, _ in attrs)


def survey_html_audio(text):
    """Markup and token hints only. Packed bytes can hide more audio."""
    tags = _AudioTags()
    tags.feed(text)
    tags.close()
    return {
        "html_visible_only": True,
        "data_audio_count": len(re.findall(r"data:audio/", text, re.I)),
        "audio_tag_count": tags.tags,
        "looping_audio_tags": tags.loops,
        "filename_mentions": len(re.findall(r"\.(?:mp3|ogg|wav|m4a|aac)\b", text, re.I)),
        "engine_hints": [name for name, pattern in _ENGINE_HINTS if pattern.search(text)],
        "classified_bed": None,
        "note": "Visible markup and token hints only. A looping tag is not a background bed, and no tag is not silence "
                "when audio is packed. Classify keep, replace, add, or omit before confirmation. "
                "Playback is not claimed.",
    }


def catalogue():
    return {
        "host_tool": "download_url",
        "download_timeout_s": 20,
        "order": ["supplied_cleared_file", "opengameart.org", "freepd.cn", "incompetech.com", "audio-render"],
        "forbidden": ["curl", "wget", "sandbox_http", "external_audio_url_in_html", "mixkit_for_playable"],
        "sources": [
            {"order": 1, "host": "opengameart.org", "page": "https://opengameart.org/",
             "pick": "Music or Sound Effects section, then the File(s) link on the same submission that names the author and licence. Prefer CC0 when it fits."},
            {"order": 2, "host": "freepd.cn", "page": "https://freepd.cn/music",
             "pick": "Detail-page MP3 only after the exact recording matches an upstream licence. A site-wide CC0 claim or a matching title is not enough."},
            {"order": 3, "host": "incompetech.com", "page": "https://incompetech.com/music/royalty-free/music.html",
             "pick": "Use a track only when its licence and attribution can travel inside the distributed playable."},
        ],
        "blocked": [
            {"host": "mixkit.co", "error": "mixkit_excludes_playable",
             "reason": "Mixkit permits online ads and excludes video games."},
            {"host": "aigei.com", "error": "aigei_item_blocked",
             "reason": "The probed item page returned 403. Use the OpenGameArt submission instead."},
            {"host": "pixabay.com", "error": "pixabay_unreachable",
             "reason": "Pixabay returned 403 in the probed environment, so it is not a working source here."},
            {"host": "sfxmint.com", "error": "sfxmint_needs_credentials",
             "reason": "Downloads can require credentials the host downloader cannot supply."},
        ],
        "note": "Probe tracks are not default soundtracks. Stage the asset page, then the published production file. "
                "Run one download_url at a time; request 20 seconds where the host exposes a total deadline. "
                "On timeout record it and move to the next source "
                "without retrying that URL or calling --help. Embed the encoded local MP3. audio-render is only for "
                "a gap after these sources have no fitting track.",
    }


def _host(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _need_text(value):
    return isinstance(value, str) and bool(value.strip())


def classify_source(source_url):
    host = _host(source_url)
    if not host:
        raise ValueError("source_url_invalid")
    if host in BLOCKED_HOSTS:
        raise ValueError(BLOCKED_HOSTS[host])
    if host not in ALLOWED_HOSTS:
        raise ValueError("source_not_in_catalogues:%s" % host)
    return host


def licence_record(origin, fields):
    origin = origin or ""
    if origin == "licensed":
        missing = [key for key in ("title", "author", "license", "license_url", "source_url", "edits", "use")
                   if not _need_text(fields.get(key))]
        if missing:
            raise ValueError("missing_license_fields:%s" % ",".join(missing))
        if not _host(fields["license_url"]):
            raise ValueError("license_url_invalid")
        host = classify_source(fields["source_url"])
        if host == "freepd.cn" and not _need_text(fields.get("recording_match")):
            raise ValueError("freepd_recording_unverified")
        normalized = re.sub(r"[\s_-]+", "-", fields["license"].strip().lower())
        license_url = urlsplit(fields["license_url"])
        license_path = license_url.path.strip("/")
        if re.fullmatch(r"cc0(?:-1\.0)?", normalized):
            valid = license_path == "publicdomain/zero/1.0"
        elif re.fullmatch(r"cc-by(?:-[1-4]\.0)?", normalized):
            version = normalized.rsplit("-", 1)[-1]
            valid = bool(re.fullmatch(r"licenses/by/[1-4]\.0", license_path) and
                         (version == "by" or license_path.endswith("/" + version)))
        else:
            raise ValueError("audio_license_unsupported")
        if _host(fields["license_url"]) != "creativecommons.org" or not valid:
            raise ValueError("audio_license_url_mismatch")
        if normalized.startswith("cc-by") and not _need_text(fields.get("attribution")):
            raise ValueError("attribution_required")
        return host
    if origin == "supplied":
        if not _need_text(fields.get("rights_evidence")) or not _need_text(fields.get("use")):
            raise ValueError("missing_rights_evidence")
        return "supplied"
    raise ValueError("invalid_audio_origin")


def encode_mp3(ffmpeg, source, dest, max_seconds=None):
    cmd = [ffmpeg, "-nostdin", "-y", "-loglevel", "error", "-i", source,
           "-map", "0:a:0", "-vn", "-map_metadata", "-1"]
    if max_seconds is not None:
        fade = min(0.05, max_seconds / 4)
        cmd += ["-af", "atrim=0:%s,afade=t=out:st=%s:d=%s" % (max_seconds, max_seconds - fade, fade)]
    cmd += ["-ac", "1", "-ar", "44100", "-b:a", "48k", dest]
    proc = subprocess.run(cmd, capture_output=True, timeout=40)
    if proc.returncode != 0 or not os.path.isfile(dest):
        tail = (proc.stderr or b"").decode("utf-8", "replace")[-300:]
        raise ValueError("ffmpeg_failed:%s" % tail)
    size = os.path.getsize(dest)
    if size > MAX_ENCODED_BYTES:
        os.remove(dest)
        raise ValueError("audio_too_large_for_single_html:%s" % size)
    return size
