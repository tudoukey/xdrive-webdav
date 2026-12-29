#!/usr/bin/env python3
"""Minimal WebDAV server (Python stdlib only) for XDRIVE template storage.

Supports PUT/GET/DELETE/PROPFIND/OPTIONS/MKCOL with Basic auth.
Binds 127.0.0.1 by default; put a CDN/reverse proxy in front.
Env: WEBDAV_ROOT, WEBDAV_USER, WEBDAV_PASS, WEBDAV_PORT.
"""
import base64, os, html, hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse, quote

ROOT = os.environ.get("WEBDAV_ROOT", "/opt/xdrive/store")
USER = os.environ.get("WEBDAV_USER", "")
PASS = os.environ.get("WEBDAV_PASS", "")
PORT = int(os.environ.get("WEBDAV_PORT", "18081"))

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _auth(self):
        h = self.headers.get("Authorization", "")
        if not h.startswith("Basic "): return False
        try:
            u, _, p = base64.b64decode(h[6:]).decode().partition(":")
        except Exception:
            return False
        return bool(USER and PASS) and hmac.compare_digest(u, USER) and hmac.compare_digest(p, PASS)  # fail closed
    def _path(self):
        rel = unquote(urlparse(self.path).path)
        rel = rel[4:] if rel.startswith("/dav") else rel
        full = os.path.normpath(os.path.join(ROOT, rel.lstrip("/")))
        root = os.path.normpath(ROOT)
        return full if os.path.commonpath([full, root]) == root else None
    def _deny(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="dav"')
        self.end_headers()
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("DAV", "1")
        self.send_header("Allow", "OPTIONS,GET,PUT,DELETE,PROPFIND,MKCOL")
        self.end_headers()
    def do_PUT(self):
        if not self._auth(): return self._deny()
        p = self._path()
        if p is None: return self.send_error(403)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if n < 0 or n > 16 * 1024 * 1024:  # XDRIVE files are small; cap abuse
            return self.send_error(413)
        with open(p, "wb") as f:
            f.write(self.rfile.read(n))
        self.send_response(201); self.end_headers()
    def do_GET(self):
        if not self._auth(): return self._deny()
        p = self._path()
        if p is None or not os.path.isfile(p): return self.send_error(404)
        data = open(p, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(data)
    def do_DELETE(self):
        if not self._auth(): return self._deny()
        p = self._path()
        if p and os.path.isfile(p): os.remove(p)
        self.send_response(204); self.end_headers()
    def do_MKCOL(self):
        if not self._auth(): return self._deny()
        p = self._path()
        if p: os.makedirs(p, exist_ok=True)
        self.send_response(201); self.end_headers()
    def do_PROPFIND(self):
        if not self._auth(): return self._deny()
        p = self._path()
        if p is None or not os.path.isdir(p): return self.send_error(404)
        n = int(self.headers.get("Content-Length", 0))
        if n: self.rfile.read(n)
        items = []
        for name in sorted(os.listdir(p)):
            items.append(f"<D:response><D:href>/dav/{quote(name)}</D:href></D:response>")
        body = ('<?xml version="1.0" encoding="utf-8"?>'
                '<D:multistatus xmlns:D="DAV:">' + "".join(items) + "</D:multistatus>").encode()
        self.send_response(207)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)

if __name__ == "__main__":
    os.makedirs(ROOT, exist_ok=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
