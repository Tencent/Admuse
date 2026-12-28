"""Serve only the playable showcase. No directory listings or repository access."""
import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class GalleryHandler(SimpleHTTPRequestHandler):
    def list_directory(self, path):
        self.send_error(404)

    def send_head(self):
        root = Path(self.directory).resolve()
        target = Path(self.translate_path(self.path)).resolve()
        if target == root:
            target = root / "index.html"
        allowed = target.suffix in {".html", ".css", ".js", ".webp", ".mp4"}
        if target == root / "gallery.zip":
            allowed = True
        if not allowed or not target.is_relative_to(root) or not target.is_file():
            self.send_error(404)
            return None
        return super().send_head()

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    from functools import partial

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18796)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2] / "assets/playable")
    args = parser.parse_args()
    if not (args.root / "catalog.js").is_file():
        parser.error("Expected a gallery directory with catalog.js")
    handler = partial(GalleryHandler, directory=str(args.root.resolve()))
    with ThreadingHTTPServer((args.bind, args.port), handler) as server:
        print(f"AdMuse Playable: http://{args.bind}:{args.port}/", flush=True)
        server.serve_forever()
