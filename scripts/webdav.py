#!/usr/bin/env python3
"""Minimal WebDAV server (Python stdlib only) for XDRIVE template storage.

Supports PUT/GET/DELETE/PROPFIND/OPTIONS/MKCOL with Basic auth.
Binds 127.0.0.1 by default; put a CDN/reverse proxy in front.
Env: WEBDAV_ROOT, WEBDAV_USER, WEBDAV_PASS, WEBDAV_PORT,
     WEBDAV_MAX_CONCURRENT (default 32), WEBDAV_QUEUE_TIMEOUT (default 5s),
     WEBDAV_AUTH_FAIL_LIMIT (default 30/min/IP), WEBDAV_QUOTA_MB (default 1024, 0 = off).
"""
import base64
import hmac
import os
import secrets
import shutil
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse, quote, parse_qs

ROOT = os.path.realpath(os.environ.get("WEBDAV_ROOT", "/opt/xdrive/store"))
USER = os.environ.get("WEBDAV_USER", "")
PASS = os.environ.get("WEBDAV_PASS", "")
PORT = int(os.environ.get("WEBDAV_PORT", "18081"))
MAX_CONCURRENT = max(1, int(os.environ.get("WEBDAV_MAX_CONCURRENT", "32")))
QUEUE_TIMEOUT = max(0.0, float(os.environ.get("WEBDAV_QUEUE_TIMEOUT", "5")))
AUTH_FAIL_LIMIT = max(1, int(os.environ.get("WEBDAV_AUTH_FAIL_LIMIT", "30")))
AUTH_FAIL_WINDOW = 60.0
_AUTH_FAILS = {}
_AUTH_FAILS_LOCK = threading.Lock()
QUOTA_MB = int(os.environ.get("WEBDAV_QUOTA_MB", "1024"))
MAX_PUT = 16 * 1024 * 1024        # XDRIVE files are small; cap abuse
MAX_PROPFIND_BODY = 64 * 1024
DISK_RESERVE = 16 * 1024 * 1024
CHUNK = 64 * 1024

# O(1) store usage accounting (bytes of non-temp files), guarded by _USAGE_LOCK.
_USAGE_LOCK = threading.Lock()
# Serialize quota-affecting requests across their full read/write/replace lifecycle.
# A check-only lock is insufficient: concurrent uploads can both pass before either commits.
_PUT_LOCK = threading.Lock()
_USAGE_TOTAL = 0

def _quota_serialized(fn):
    def wrapped(self, *args, **kwargs):
        with _PUT_LOCK:
            return fn(self, *args, **kwargs)
    return wrapped


def _is_tmp(name):
    """Temp files written by PUT: .<name>.part-<pid>-<rand> (plus .part-* leftovers)."""
    return name.startswith(".part-") or (name.startswith(".") and ".part-" in name)


def _store_usage(root):
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if _is_tmp(name):
                continue
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def _usage_init(root):
    """Initialise the in-memory usage counter from disk (once at startup)."""
    global _USAGE_TOTAL
    total = _store_usage(root)
    with _USAGE_LOCK:
        _USAGE_TOTAL = total
    return total


class _PutError(Exception):
    """Abort a PUT with an HTTP status; close the connection if body is unread."""

    def __init__(self, code, close=False):
        super().__init__(code)
        self.code = code
        self.close = close


def _safe(fn):
    """Wrap a do_* handler so no exception escapes with a traceback."""
    def wrapper(self):
        try:
            fn(self)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            try:
                if not self._responded:
                    self._error(500)
                else:
                    self.close_connection = True
            except Exception:
                self.close_connection = True
    wrapper.__name__ = fn.__name__
    return wrapper


class H(BaseHTTPRequestHandler):
    timeout = 30
    protocol_version = "HTTP/1.1"
    _responded = False
    _body_consumed = False

    def log_message(self, *a):
        pass

    def send_response(self, code, message=None):
        self._responded = True
        super().send_response(code, message)

    def handle_one_request(self):
        self._responded = False
        self._body_consumed = False
        super().handle_one_request()

    def _body_pending(self):
        """True when the request carried a body that this handler did not read."""
        if self._body_consumed:
            return False
        if self.headers.get("Transfer-Encoding"):
            return True
        cl = self.headers.get("Content-Length")
        if cl is None:
            return False
        try:
            return int(cl.strip()) > 0
        except (TypeError, ValueError):
            return True

    # ---------- helpers ----------
    def _auth(self):
        h = self.headers.get("Authorization", "")
        ok = False
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:], validate=True).decode("utf-8").partition(":")
                ok = (bool(USER and PASS)
                      and hmac.compare_digest(u.encode("utf-8"), USER.encode("utf-8"))
                      and hmac.compare_digest(p.encode("utf-8"), PASS.encode("utf-8")))  # fail closed
            except Exception:
                ok = False
        client = self.client_address[0] if self.client_address else "unknown"
        now = time.monotonic()
        with _AUTH_FAILS_LOCK:
            fails = _AUTH_FAILS.setdefault(client, deque())
            while fails and now - fails[0] > AUTH_FAIL_WINDOW:
                fails.popleft()
            if ok:
                fails.clear()
                return True
            fails.append(now)
            self._auth_rate_limited = len(fails) > AUTH_FAIL_LIMIT
        return False

    def _path(self):
        raw = unquote(urlparse(self.path).path)
        if "\x00" in raw:
            return None
        if raw == "/dav":
            rel = "/"
        elif raw.startswith("/dav/"):
            rel = raw[4:]
        else:
            rel = raw
        root = os.path.realpath(ROOT)
        full = os.path.realpath(os.path.join(root, rel.lstrip("/")))
        try:
            if os.path.commonpath([full, root]) != root:
                return None
        except ValueError:
            return None
        return full

    def _deny(self):
        if getattr(self, "_auth_rate_limited", False):
            body = b"429 Too Many Requests\n"
            self.send_response(429)
            self.send_header("Retry-After", "60")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            if self._body_pending():
                self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"401 Unauthorized\n"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="dav"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        if self._body_pending():
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, close=False):
        body = ("%d %s\n" % (code, self.responses.get(code, ("", ""))[0])).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        if close or self._body_pending():
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _reply(self, code, body=b"", ctype=None, extra=None):
        self.send_response(code)
        if ctype:
            self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if code == 204:
            # RFC 7230: 204 has no body and must not carry Content-Length.
            self.end_headers()
            return
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    @staticmethod
    def _cleanup(path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _read_body_limit(self, limit):
        """Consume a small request body; returns None ok, else an error code tuple."""
        if self.headers.get("Transfer-Encoding"):
            return (400, True)
        cl = self.headers.get("Content-Length")
        if cl is None:
            return None
        try:
            n = int(cl.strip())
        except (TypeError, ValueError):
            return (400, False)
        if n < 0:
            return (400, False)
        if n > limit:
            return (413, True)
        remaining = n
        while remaining > 0:
            chunk = self.rfile.read(min(CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
        if remaining == 0:
            self._body_consumed = True
        return None

    def _read_chunked(self, f):
        """Decode an HTTP/1.1 chunked request body into f; return bytes written.

        Raises _PutError on malformed framing or when MAX_PUT is exceeded.
        """
        total = 0
        hexdigits = b"0123456789abcdefABCDEF"
        while True:
            line = self.rfile.readline(1024)
            if not line.endswith(b"\n"):
                raise _PutError(400, True)
            size_str = line.split(b";", 1)[0].strip()
            if not size_str or any(c not in hexdigits for c in size_str):
                raise _PutError(400, True)
            size = int(size_str, 16)
            if size == 0:
                # Consume the optional trailer section up to the blank line.
                for _ in range(100):
                    tline = self.rfile.readline(8192)
                    if not tline or not tline.endswith(b"\n"):
                        raise _PutError(400, True)
                    if tline in (b"\r\n", b"\n"):
                        break
                else:
                    raise _PutError(400, True)
                return total
            if total + size > MAX_PUT:
                raise _PutError(413, True)
            remaining = size
            while remaining > 0:
                chunk = self.rfile.read(min(CHUNK, remaining))
                if not chunk:
                    raise _PutError(400, True)
                f.write(chunk)
                remaining -= len(chunk)
                total += len(chunk)
            if self.rfile.read(2) != b"\r\n":
                raise _PutError(400, True)

    # ---------- methods ----------
    @_safe
    def do_OPTIONS(self):
        if not self._auth():
            return self._deny()
        self._reply(200, extra={"DAV": "1", "Allow": "OPTIONS,GET,PUT,DELETE,PROPFIND,MKCOL"})

    @_safe
    @_quota_serialized
    def do_PUT(self):
        global _USAGE_TOTAL
        if not self._auth():
            return self._deny()
        p = self._path()
        if p is None:
            return self._error(403)
        raw_path = unquote(urlparse(self.path).path)
        if raw_path.endswith("/") or os.path.isdir(p):
            return self._error(405)
        te_tokens = [t.strip().lower() for t in self.headers.get("Transfer-Encoding", "").split(",") if t.strip()]
        is_chunked = "chunked" in te_tokens
        cl = self.headers.get("Content-Length")
        n = 0
        close_after = False
        if not is_chunked:
            if cl is not None:
                try:
                    n = int(cl.strip())
                except (TypeError, ValueError):
                    return self._error(400)
                if n < 0:
                    return self._error(400)
                if n > MAX_PUT:
                    return self._error(413, close=True)
            elif te_tokens:
                # Non-chunked Transfer-Encoding without a length: treat as an
                # empty body, but framing is unknown so don't reuse the socket.
                close_after = True
        parent = os.path.dirname(p)
        try:
            os.makedirs(parent, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            return self._error(409)
        except OSError:
            return self._error(500)
        if not os.path.isdir(parent):
            return self._error(409)
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            return self._error(500)
        if free < n + DISK_RESERVE:
            return self._error(507, close=True)
        tmp = os.path.join(parent, ".%s.part-%d-%s" % (os.path.basename(p), os.getpid(), secrets.token_hex(4)))
        try:
            with open(tmp, "wb") as f:
                if is_chunked:
                    total = self._read_chunked(f)
                    self._body_consumed = True
                else:
                    remaining = n
                    while remaining > 0:
                        chunk = self.rfile.read(min(CHUNK, remaining))
                        if not chunk:
                            break
                        f.write(chunk)
                        remaining -= len(chunk)
                    if remaining != 0:
                        raise ValueError("short body")
                    self._body_consumed = True
                    total = n
                f.flush()
            if QUOTA_MB > 0:
                quota = QUOTA_MB * 1024 * 1024
                try:
                    old = os.path.getsize(p) if os.path.isfile(p) else 0
                except OSError:
                    old = 0
                with _USAGE_LOCK:
                    fits = _USAGE_TOTAL - old + total <= quota
                if not fits:
                    # External cleanup can make the in-memory counter stale.
                    real = _store_usage(ROOT)
                    with _USAGE_LOCK:
                        _USAGE_TOTAL = real
                        fits = real - old + total <= quota
                    if not fits:
                        self._cleanup(tmp)
                        return self._error(507)
            with _USAGE_LOCK:
                try:
                    old = os.path.getsize(p) if os.path.isfile(p) else 0
                except OSError:
                    old = 0
                os.replace(tmp, p)
                _USAGE_TOTAL += total - old
        except _PutError as e:
            self._cleanup(tmp)
            if e.close:
                self.close_connection = True
            return self._error(e.code, close=e.close)
        except (ValueError, TimeoutError, ConnectionResetError, BrokenPipeError):
            self._cleanup(tmp)
            self.close_connection = True
            return self._error(400)
        except OSError as e:
            self._cleanup(tmp)
            if getattr(e, "errno", None) == 28:  # ENOSPC
                return self._error(507, close=True)
            return self._error(500)
        if close_after:
            self.close_connection = True
            return self._reply(201, extra={"Connection": "close"})
        return self._reply(201)

    @_safe
    def do_GET(self):
        if not self._auth():
            return self._deny()
        p = self._path()
        if p is None:
            return self._error(403)
        if not os.path.isfile(p):
            return self._error(404)
        try:
            f = open(p, "rb")
        except FileNotFoundError:
            return self._error(404)
        except OSError:
            return self._error(500)
        with f:
            size = os.fstat(f.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            shutil.copyfileobj(f, self.wfile, CHUNK)

    @_safe
    @_quota_serialized
    def do_DELETE(self):
        global _USAGE_TOTAL
        if not self._auth():
            return self._deny()
        p = self._path()
        if p is None:
            return self._error(403)
        if os.path.isfile(p):
            with _USAGE_LOCK:
                try:
                    old = os.path.getsize(p)
                except OSError:
                    old = 0
                try:
                    os.remove(p)
                except FileNotFoundError:
                    old = 0
                if old:
                    _USAGE_TOTAL = max(0, _USAGE_TOTAL - old)
        return self._reply(204)

    @_safe
    def do_MKCOL(self):
        if not self._auth():
            return self._deny()
        p = self._path()
        if p is None:
            return self._error(403)
        try:
            os.makedirs(p, exist_ok=True)
        except FileExistsError:
            return self._error(405)
        except NotADirectoryError:
            return self._error(409)
        return self._reply(201)

    @_safe
    def do_PROPFIND(self):
        if not self._auth():
            return self._deny()
        p = self._path()
        if p is None:
            return self._error(403)
        bad = self._read_body_limit(MAX_PROPFIND_BODY)
        if bad:
            return self._error(bad[0], close=bad[1])
        prefix = parse_qs(urlparse(self.path).query).get("prefix", [""])[0]
        items = []
        if os.path.isdir(p):
            try:
                names = sorted(os.listdir(p))
            except OSError:
                return self._error(500)
            for name in names:
                if _is_tmp(name):
                    continue
                if prefix and not name.startswith(prefix):
                    continue
                if not os.path.isfile(os.path.join(p, name)):
                    continue
                items.append("<D:response><D:href>/dav/%s</D:href></D:response>" % quote(name))
        elif os.path.exists(p):
            raw = unquote(urlparse(self.path).path)
            items.append("<D:response><D:href>%s</D:href></D:response>" % quote(raw))
        # missing directory/path: empty multistatus (first listing before any PUT)
        body = ('<?xml version="1.0" encoding="utf-8"?>'
                '<D:multistatus xmlns:D="DAV:">' + "".join(items) + "</D:multistatus>").encode()
        self._reply(207, body, "application/xml; charset=utf-8", {"Cache-Control": "no-store"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, *args, **kwargs):
        self._sem = threading.BoundedSemaphore(MAX_CONCURRENT)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._sem.acquire(timeout=QUEUE_TIMEOUT):
            try:
                request.sendall(b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 1\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()


if __name__ == "__main__":
    os.makedirs(ROOT, exist_ok=True)
    _usage_init(ROOT)
    srv = Server(("127.0.0.1", PORT), H)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
