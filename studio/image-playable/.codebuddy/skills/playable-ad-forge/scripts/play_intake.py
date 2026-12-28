#!/usr/bin/env python3
"""Collect reference-only evidence from a public Google Play listing (ported from Playable-Ads)."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

PAGE_HOST = "play.google.com"
MEDIA_HOSTS = {"play-lh.googleusercontent.com", "play-games.googleusercontent.com", "i.ytimg.com"}
DETAILS = "/store/apps/details"
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
MAX_BYTES = 8 * 1024**2


class IntakeError(ValueError):
    pass


def checked_url(url, hosts):
    try:
        p = urllib.parse.urlsplit(url)
        if (p.scheme == "https" and p.hostname in hosts and p.port in (None, 443)
                and p.username is None and p.password is None
                and not any(ord(c) <= 32 or c in "\\\x7f" for c in url)):
            return p
    except ValueError:
        pass
    raise IntakeError("Expected HTTPS on an approved Google host.")


class CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        checked_url(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, hosts):
    checked_url(url, hosts)
    opener = urllib.request.build_opener(CheckedRedirect(hosts))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept-Encoding": "gzip",
    })
    with opener.open(req, timeout=15) as response:
        checked_url(response.geturl(), hosts)
        encoding = response.headers.get("Content-Encoding", "identity").lower().strip()
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise IntakeError("Response exceeds 8 MiB.")
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise IntakeError("Decompressed response exceeds 8 MiB.")
    elif encoding not in ("identity", ""):
        raise IntakeError(f"Unsupported content encoding: {encoding}")
    return raw


class Listing(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.apps = {}, []
        self.shots, self.videos = [], []
        self.icon = self.title = self.description = ""
        self.capture, self.chunks, self.depth = None, [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.capture:
            if self.capture == "description":
                if tag == "div":
                    self.depth += 1
                if tag in ("br", "p", "li"):
                    self.chunks.append("\n")
            return
        if tag == "meta" and a.get("content"):
            self.meta.setdefault(a.get("property") or a.get("name"), a["content"])
        elif tag == "img":
            alt = (a.get("alt") or "").lower()
            if alt.startswith("screenshot"):
                self.shots.append(a.get("src"))
            elif alt == "icon image" and not self.icon:
                self.icon = a.get("src")
        elif tag in ("video", "source"):
            self.videos.extend((a.get("poster"), a.get("src")))
        elif tag == "title":
            self.capture = "title"
        elif tag == "div" and a.get("data-g-id") == "description":
            self.capture, self.depth = "description", 1
        elif tag == "script" and a.get("type") == "application/ld+json":
            self.capture = "jsonld"

    def handle_data(self, data):
        if self.capture:
            self.chunks.append(data)

    def handle_endtag(self, tag):
        if self.capture == "description" and tag == "div":
            self.depth -= 1
            if self.depth:
                return
        if not self.capture or tag != {"title": "title", "description": "div", "jsonld": "script"}[self.capture]:
            return
        value = "".join(self.chunks).strip()
        if self.capture == "jsonld":
            try:
                data = json.loads(value)
                for node in data if isinstance(data, list) else [data]:
                    if not isinstance(node, dict):
                        continue
                    graph = node.get("@graph")
                    for app in graph if isinstance(graph, list) else [node]:
                        if isinstance(app, dict) and app.get("@type") in (
                                "SoftwareApplication", "MobileApplication", "VideoGame"):
                            self.apps.append(app)
            except (ValueError, RecursionError):
                pass
        elif not getattr(self, self.capture):
            setattr(self, self.capture, value[:4000])
        self.capture, self.chunks = None, []


def items(value):
    return value if isinstance(value, list) else [value]


def media_url(value):
    if isinstance(value, dict):
        value = value.get("url") or value.get("contentUrl")
    if isinstance(value, str):
        try:
            checked_url(value, MEDIA_HOSTS)
            return value
        except IntakeError:
            pass
    return None


def trailer_links(values):
    links = {}
    for value in values:
        if isinstance(value, dict):
            value = value.get("embedUrl") or value.get("contentUrl")
        if not isinstance(value, str):
            continue
        try:
            p = checked_url(value, MEDIA_HOSTS | {"www.youtube.com", "youtube.com", "youtu.be"})
        except IntakeError:
            continue
        if p.hostname == "i.ytimg.com":
            match = re.match(r"/vi(?:_webp)?/([^/]+)/", p.path)
            video_id = match[1] if match else ""
        elif p.hostname == "play-games.googleusercontent.com":
            video_id = p.path.rsplit("/", 1)[-1].removesuffix(".mp4")
        elif p.path == "/watch":
            video_id = urllib.parse.parse_qs(p.query).get("v", [""])[0]
        else:
            video_id = p.path.removeprefix("/embed/").lstrip("/")
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            links[video_id] = {"video_id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}"}
    return list(links.values())[:4]


def extract(html):
    page = Listing()
    page.feed(html)
    page.close()
    app = page.apps[0] if page.apps else {}
    title = app.get("name") or page.meta.get("og:title") or page.title
    title = re.sub(r"\s*[-–]\s*(?:Apps|Games) on Google Play\s*$", "", str(title), flags=re.I)
    description = page.description or app.get("description") or ""
    short = page.meta.get("og:description") or page.meta.get("description") or ""
    screenshots = {}
    for url in filter(None, map(media_url, items(app.get("screenshot")) + page.shots)):
        screenshots.setdefault(url.split("=")[0], url)
    if not title.strip() or not (description or short or screenshots):
        raise IntakeError("No usable listing evidence; provide screenshots or a gameplay recording.")
    author = app.get("author") or ""
    return {
        "title": title.strip()[:300], "description": str(description)[:4000],
        "short_description": short[:1000], "category": str(app.get("applicationCategory") or "")[:80],
        "developer": str(author.get("name", "") if isinstance(author, dict) else author)[:200],
        "icon_url": media_url(page.icon) or media_url(app.get("image")) or media_url(page.meta.get("og:image")),
        "screenshot_urls": list(screenshots.values()),
        "videos": trailer_links(items(app.get("trailer")) + items(app.get("video")) + page.videos +
                                [page.meta.get(k) for k in ("og:video", "og:video:url", "og:video:secure_url")]),
    }


def read_local(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise IntakeError(f"{path.name} exceeds 8 MiB.")
    return raw


def save_image(url, out, stem, role, media_dir=None):
    parts = checked_url(url, MEDIA_HOSTS)
    sized = (parts._replace(path=parts.path.split("=", 1)[0] + ("=w512" if role == "icon" else "=w1080"))
             .geturl() if parts.hostname == "play-lh.googleusercontent.com" and not parts.query else url)
    sources = (url,) if media_dir is not None else tuple(dict.fromkeys((sized, url)))
    for source in sources:
        try:
            raw = (read_local(media_dir / f"{stem}.bin") if media_dir is not None
                   else fetch(source, MEDIA_HOSTS))
            with Image.open(io.BytesIO(raw)) as image:
                ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}.get(image.format)
                if not ext or image.width * image.height > 16_000_000:
                    raise IntakeError("Unsupported image format or dimensions.")
                image.verify()
            break
        except (OSError, EOFError, ValueError, SyntaxError, Image.DecompressionBombError):
            if source == url:
                raise
    sha = hashlib.sha256(raw).hexdigest()
    for candidate in (out / f"{stem}.{ext}", out / f"{stem}-{sha[:12]}.{ext}"):
        try:
            with candidate.open("xb") as f:
                f.write(raw)
        except FileExistsError:
            if (candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size != len(raw)
                    or hashlib.sha256(candidate.read_bytes()).hexdigest() != sha):
                continue
        return {"role": role, "path": candidate.name, "source_url": source,
                "listing_url": url, "sha256": sha, "bytes": len(raw)}
    raise IntakeError(f"Could not save {stem} without overwriting an existing file.")


def run(play_url, out, max_shots=6, *, listing_html=None, media_dir=None, plan_only=False,
        direct=False, youtube_name=None, youtube_videos=2):
    if youtube_name is not None:
        if direct:
            raise IntakeError("Stage combined Play and YouTube evidence with the host downloader.")
        if not youtube_name.strip() or len(youtube_name.strip()) > 200 or not 1 <= youtube_videos <= 4:
            raise IntakeError("Use a nonempty YouTube game name up to 200 characters and 1–4 candidates.")
    p = checked_url(play_url, {PAGE_HOST})
    query = urllib.parse.parse_qs(p.query, keep_blank_values=True)
    ids = query.get("id", [])
    if p.path != DETAILS or len(ids) != 1 or not PACKAGE.fullmatch(ids[0]):
        raise IntakeError("Use https://play.google.com/store/apps/details?id=<package>.")
    if not 1 <= max_shots <= 8:
        raise IntakeError("--max-shots must be between 1 and 8.")
    report = out / "store.json"
    if report.exists() or report.is_symlink():
        raise IntakeError("store.json already exists. Reuse it for the same app or use a new directory.")
    canonical = f"https://{PAGE_HOST}{DETAILS}?id={ids[0]}"
    locale = {key: query.get(key, [default])[0] or default for key, default in (("hl", "en"), ("gl", "US"))}
    source = canonical + "&" + urllib.parse.urlencode(locale)
    if listing_html is None and not direct:
        if plan_only:
            listing = {"url": source, "filename": "listing.html"}
            return {"status": "needs_listing", "listing": listing, "downloads": [listing]}
        raise IntakeError("Use download_url to fetch the listing, then pass --listing-html.")
    if not plan_only and not direct and media_dir is None:
        raise IntakeError("Pass --media-dir for images downloaded with download_url.")
    raw = read_local(listing_html) if listing_html is not None else fetch(source, {PAGE_HOST})
    data = extract(raw.decode("utf-8", "replace"))
    data.update(package=ids[0], store_url=canonical, source_url=source,
                reference_only=True, files=[], warnings=[])
    media = [(data["icon_url"], "icon", "icon")] if data["icon_url"] else []
    media.extend((url, f"shot-{i:02d}", "screenshot")
                 for i, url in enumerate(data["screenshot_urls"][:max_shots]))
    if youtube_name is not None:
        from youtube_intake import execute
    if plan_only:
        plan = {"status": "needs_media", "downloads": [
            {"url": url, "filename": f"{stem}.bin", "role": role}
            for url, stem, role in media
        ]}
        if youtube_name is not None:
            plan.update(execute(out, media_dir, search=youtube_name, videos=youtube_videos, listing=data))
        return plan
    out.mkdir(parents=True, exist_ok=True)
    for url, stem, role in media:
        try:
            data["files"].append(save_image(url, out, stem, role, media_dir))
        except (OSError, EOFError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            data["warnings"].append(f"{stem}: {exc}")
    data["status"] = "ok" if any(f["role"] == "screenshot" for f in data["files"]) else "text_only"
    if youtube_name is not None:
        evidence = execute(out, media_dir, search=youtube_name, videos=youtube_videos,
                           media_dir=media_dir, listing=data)
        data["files"].extend(evidence.pop("files"))
        data["warnings"].extend(evidence["warnings"])
        data["youtube"] = evidence
    with report.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return data


def run_host(play_url, out, *, max_shots=6, plan_only=False, listing_html=None,
             media_dir=None, youtube_name=None, youtube_videos=2):
    """Compatibility entry point for combined v2.1 offline Play and YouTube intake."""
    plan = run(play_url, Path(out), max_shots, plan_only=plan_only,
               listing_html=listing_html, media_dir=media_dir,
               youtube_name=youtube_name, youtube_videos=youtube_videos)
    if plan.get("status") == "needs_listing":
        listing = {**plan["listing"], "filename": "play-listing.html"}
        return {**plan, "listing": listing, "downloads": [listing]}
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--play-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-shots", type=int, default=6)
    parser.add_argument("--plan-only", action="store_true", help="list URLs for host download_url, never fetch")
    parser.add_argument("--listing-html", type=Path, help="listing already saved by host download_url")
    parser.add_argument("--media-dir", type=Path, help="directory with the planned *.bin downloads")
    parser.add_argument("--youtube-search", metavar="GAME", help="include host-staged YouTube evidence")
    parser.add_argument("--youtube-videos", type=int, default=2)
    parser.add_argument("--direct", action="store_true", help="explicit standalone network mode outside the host")
    args = parser.parse_args()
    if args.direct and (args.plan_only or args.listing_html or args.media_dir):
        parser.error("--direct cannot be combined with the host download workflow")
    try:
        result = run(args.play_url, args.out, args.max_shots, listing_html=args.listing_html,
                     media_dir=args.media_dir, plan_only=args.plan_only, direct=args.direct,
                     youtube_name=args.youtube_search, youtube_videos=args.youtube_videos)
    except (OSError, EOFError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    payload = (result if args.plan_only else
               {"status": result["status"], "report": str(args.out / "store.json"),
                "warnings": result["warnings"]})
    print(json.dumps({"ok": True, **payload}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
