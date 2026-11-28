#!/usr/bin/env python3
"""Run the presentation locally.

    python3 presentation/serve.py          # → http://127.0.0.1:8200/
    python3 presentation/serve.py 9000     # other port

Serves the repo root, because the deck loads Markus from ../pipeline/assets/. Listens on localhost only.
Supports HTTP Range requests, which Safari needs to play intro.mov and which let Chrome seek in it.

The deck embeds the live demo and signs it in by itself. It reads the demo's address, sign-in token and
password from /presentation/demo.json, which this server builds from the repo-root .env (git-ignored):
    DEMO_TOKEN=...                           # = GATE_TOKEN on the server: sign-in link, no password typing
    DEMO_PASSWORD=...                        # the site's gate password (fallback when there is no token)
    DEMO_URL=https://solivea.melihy.net      # optional, this is the default

Most reliable of all: open the deck on the demo's own site, https://solivea.melihy.net/presentation/intro.html
(see README → "Pitch deck on the server"). Then the demo frame is the same site and no browser blocks its login.
"""
import json
import os
import re
import shutil
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8200
DECK = "/presentation/intro.html"


def _env(key: str, default: str = "") -> str:
    if os.environ.get(key):
        return os.environ[key]
    try:
        with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == key:
                    return v.split(" #")[0].strip().strip("'\"")
    except FileNotFoundError:
        pass
    return default


class Handler(SimpleHTTPRequestHandler):
    # .mov is H.264/AAC in an MP4-compatible container; Chrome plays it when it's labelled video/mp4
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".mov": "video/mp4", ".webp": "image/webp"}

    def __init__(self, *args, **kwargs):
        self._remaining = None
        super().__init__(*args, directory=ROOT, **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")   # edits show up on reload
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):
        if self.path in ("/", "/presentation", "/presentation/"):
            self.send_response(302)
            self.send_header("Location", DECK)
            self.end_headers()
            return None
        if self.path.split("?")[0] == "/presentation/demo.json":
            body = json.dumps({"url": _env("DEMO_URL", "https://solivea.melihy.net").rstrip("/"),
                               "token": _env("DEMO_TOKEN"), "password": _env("DEMO_PASSWORD")}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self._remaining = None
            return BytesIO(body)
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        path = self.translate_path(self.path)
        if not m or m.groups() == ("", "") or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        a, b = m.groups()
        if a == "":                       # "bytes=-N": the last N bytes
            start, end = max(0, size - int(b)), size - 1
        else:
            start, end = int(a), min(int(b) if b else size - 1, size - 1)
        if start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        f = open(path, "rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        self._remaining = end - start + 1
        return f

    def copyfile(self, source, outputfile):
        try:
            if self._remaining is None:
                shutil.copyfileobj(source, outputfile)
                return
            left = self._remaining
            while left > 0:
                chunk = source.read(min(64 * 1024, left))
                if not chunk:
                    break
                outputfile.write(chunk)
                left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass                          # the browser dropped a video request it no longer needs


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Solivea deck: http://127.0.0.1:{PORT}/  (Ctrl+C to stop)", flush=True)
    print(f"  rehearse one scene: http://127.0.0.1:{PORT}{DECK}?from=5", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
