#!/usr/bin/env python3
"""Plan public YouTube evidence downloads and import host-staged files; never fetch video."""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image

from play_intake import IntakeError, read_local, save_image

HOST = "https://www.youtube.com"
IMAGE_HOST = "https://i.ytimg.com"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
INITIAL_DATA = re.compile(r'(?:\bvar\s+ytInitialData|window\["ytInitialData"\])\s*=\s*')


def local_json(path, *, html=False):
    raw = read_local(path).decode("utf-8-sig")
    if html:
        match = INITIAL_DATA.search(raw)
        if not match:
            raise ValueError("No YouTube search data (blocked page or unsupported response).")
        return json.JSONDecoder().raw_decode(raw, match.end())[0]
    return json.loads(raw)


def text(value):
    if not isinstance(value, dict):
        return ""
    if isinstance(value.get("simpleText"), str):
        return value["simpleText"][:300]
    runs = value.get("runs")
    return "".join(r["text"] for r in runs if isinstance(r, dict) and
                   isinstance(r.get("text"), str))[:300] if isinstance(runs, list) else ""


def search_rows(payload):
    stack, rows = [payload], {}
    while stack and len(rows) < 12:
        node = stack.pop()
        if isinstance(node, dict):
            video = node.get("videoRenderer")
            if isinstance(video, dict):
                vid = video.get("videoId")
                if isinstance(vid, str) and VIDEO_ID.fullmatch(vid) and vid not in rows:
                    duration = text(video.get("lengthText"))
                    seconds = None
                    if re.fullmatch(r"[0-9]{1,3}(?::[0-5][0-9]){1,2}", duration):
                        seconds = 0
                        for part in duration.split(":"):
                            seconds = seconds * 60 + int(part)
                    rows[vid] = {"video_id": vid, "title": text(video.get("title")),
                                 "uploader": text(video.get("ownerText")), "duration_seconds": seconds}
            stack.extend(reversed(node.values()))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return list(rows.values())


def rank(row, name, developer):
    title = row["title"].casefold()
    signals = {
        "title_matches_game": (name.casefold() in title, 3),
        "gameplay": ("gameplay" in title, 2),
        "walkthrough": ("walkthrough" in title, 1),
        "no_commentary": ("no commentary" in title, 2),
        "android": ("android" in title, 1),
        "longplay": ("longplay" in title, 1),
        "long_session": ((row["duration_seconds"] or 0) >= 120, 3),
        "developer_match": (bool(developer and developer.casefold() in row["uploader"].casefold()), 2),
    }
    return dict(row, score=sum(weight for matched, weight in signals.values() if matched),
                score_reasons=[reason for reason, (matched, _) in signals.items() if matched])


def watch(vid):
    return f"{HOST}/watch?v={vid}"


def query_plan(name):
    queries = [f'"{name}" gameplay', f"{name} gameplay android", f"{name} walkthrough"]
    return [{"url": f"{HOST}/results?{urlencode({'search_query': query, 'sp': 'EgIQAQ=='})}",
             "filename": f"yt-search-{i}.html", "query": query} for i, query in enumerate(queries)]


def assets(row, trailer):
    vid = row["video_id"]
    roles = [("trailer" if trailer else "poster", "trailer_poster" if trailer else "youtube_thumbnail",
              ("hqdefault", "mqdefault"))]
    if not trailer:
        roles.extend((f"still-{n}", "youtube_preview_frame", (f"hq{n}", str(n))) for n in (1, 2, 3))
    return [{"role": role, "video_id": vid, "download_options": [
        {"url": f"{IMAGE_HOST}/vi/{vid}/{variant}.jpg",
         "filename": f"yt-{vid}-{key}-{variant}.bin"} for variant in variants]}
        for key, role, variants in roles]


def execute(out, stage, *, search=None, videos=2, media_dir=None, listing=None):
    report_path = out / "youtube.json"
    separate_report = listing is None
    if separate_report and media_dir is not None and (report_path.exists() or report_path.is_symlink()):
        raise IntakeError("youtube.json already exists; reuse it or use a fresh intake directory.")
    if not 1 <= videos <= 4 or (search is not None and not 1 <= len(search.strip()) <= 200):
        raise IntakeError("Use a nonempty game name of at most 200 characters and 1–4 videos.")
    if separate_report:
        listing = local_json(out / "store.json")
    if not isinstance(listing, dict) or not listing.get("reference_only"):
        raise IntakeError("Expected an existing Google Play store.json.")
    trailers = []
    seen = set()
    for row in listing.get("videos", []):
        vid = row.get("video_id") if isinstance(row, dict) else None
        if isinstance(vid, str) and VIDEO_ID.fullmatch(vid) and vid not in seen:
            seen.add(vid)
            trailers.append({"video_id": vid, "url": watch(vid), "identity_verified": False})
        if len(trailers) == 4:
            break
    queries = query_plan(search.strip()) if search is not None else []
    if stage is None and separate_report:
        return {"search_requests": queries}

    warnings, rows, used, parsed = [], [], None, False
    developer = listing.get("developer") or ""
    for request in queries if stage is not None else ():
        saved = stage / request["filename"]
        if not saved.is_file():
            continue
        try:
            payload = local_json(saved, html=True)
            if not isinstance(payload, dict) or "contents" not in payload:
                raise ValueError("Search response has no contents.")
            candidates = search_rows(payload)
        except (OSError, ValueError, RecursionError) as exc:
            warnings.append(f"{request['filename']}: {exc}")
            continue
        parsed = True
        if candidates:
            used = request["query"]
            rows = sorted((rank(r, search.strip(), developer) for r in candidates),
                          key=lambda r: -r["score"])[:videos]
            break
    for row in rows:
        row.update(url=watch(row["video_id"]), identity_verified=False)
    if queries and not rows:
        warnings.append("No YouTube candidates imported; keep Google Play evidence.")
    groups = [(row, True) for row in trailers] + [(row, False) for row in rows]
    metadata = {row["video_id"]: {"url": f"{HOST}/oembed?{urlencode({'url': row['url'], 'format': 'json'})}",
                                 "filename": f"yt-{row['video_id']}-oembed.json"} for row in trailers}
    if media_dir is None:
        return {"query_used": used, "search_requests": queries, "warnings": warnings,
                "metadata_requests": list(metadata.values()),
                "image_requests": [item for row, trailer in groups for item in assets(row, trailer)]}

    files = []
    for row, trailer in groups:
        row["files"] = []
        if trailer:
            request = metadata[row["video_id"]]
            try:
                info = local_json(media_dir / request["filename"])
                if not isinstance(info, dict) or info.get("type") != "video":
                    raise ValueError("Expected video oEmbed metadata.")
                row["metadata_url"] = request["url"]
                for key in ("title", "author_name"):
                    if isinstance(info.get(key), str):
                        row[key] = info[key][:300]
            except (OSError, ValueError, RecursionError):
                warnings.append(f"{row['video_id']}: trailer metadata unavailable.")
        for item in assets(row, trailer):
            for option in item["download_options"]:
                stem = Path(option["filename"]).stem
                try:
                    record = save_image(option["url"], out, stem, item["role"], media_dir)
                except (OSError, EOFError, ValueError, SyntaxError, Image.DecompressionBombError):
                    continue
                record.update(video_id=row["video_id"], video_url=row["url"])
                row["files"].append(record)
                files.append(record)
                break
            else:
                warnings.append(f"{item['download_options'][0]['filename']}: image unavailable or invalid.")
    if not queries:
        status = "not_requested"
    elif rows:
        status = "ok" if any(row["files"] for row in rows) else "images_unavailable"
    else:
        status = "no_results" if parsed else "unavailable"
    result = {"status": status, "query_used": used, "video_downloaded": False, "reference_only": True,
              "evidence_limits": "Unverified identity/version; stills are not a timeline, audio or touch evidence.",
              "trailers": trailers, "videos": rows, "files": files, "warnings": warnings}
    if not separate_report:
        result["preview_frame_count"] = sum(f["role"] == "youtube_preview_frame" for f in files)
        return result
    with report_path.open("x", encoding="utf-8") as report:
        json.dump(result, report, ensure_ascii=False, indent=2)
        report.write("\n")
    return {"status": status, "report": str(report_path), "files": len(files), "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="intake folder containing store.json")
    parser.add_argument("--youtube-search", metavar="GAME")
    parser.add_argument("--youtube-videos", type=int, default=2)
    parser.add_argument("--search-dir", type=Path, help="host-staged search HTML folder")
    parser.add_argument("--media-dir", type=Path, help="host-staged images and oEmbed; writes youtube.json")
    args = parser.parse_args()
    if args.media_dir is not None and args.search_dir is None:
        parser.error("--media-dir requires --search-dir (can be an empty folder for trailers only)")
    try:
        result = execute(args.out, args.search_dir, search=args.youtube_search,
                         videos=args.youtube_videos, media_dir=args.media_dir)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
