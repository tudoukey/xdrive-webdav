#!/usr/bin/env python3
"""Self-test for scripts/webdav.py: starts the server on a random port with a temp root."""
import base64
from concurrent.futures import ThreadPoolExecutor
import http.client
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "webdav.py")
USER, PASS = "u", "p"
AUTH = base64.b64encode((USER + ":" + PASS).encode()).decode()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def raw(port, method, path, headers=None, body=b"", half_close=False, auth=True):
    req = "%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n" % (method, path)
    hs = dict(headers or {})
    if auth:
        hs.setdefault("Authorization", "Basic " + AUTH)
    for k, v in hs.items():
        req += "%s: %s\r\n" % (k, v)
    req += "\r\n"
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(req.encode("utf-8") + body)
    if half_close:
        s.shutdown(socket.SHUT_WR)
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    head, _, rest = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    hdrs = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, rest


def read_response(sock, carry=b""):
    """Read one HTTP response from an open socket; returns (status, headers, body, leftover)."""
    buf = carry
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise EOFError("connection closed")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    hdrs = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    n = int(hdrs.get("content-length", "0"))
    while len(rest) < n:
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
    return status, hdrs, rest[:n], rest[n:]


def req(port, method, path, body=None, headers=None, auth=True):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = dict(headers or {})
    if auth:
        h["Authorization"] = "Basic " + AUTH
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    st = r.status
    hs = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    return st, hs, data


FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + str(detail)) if (detail and not cond) else ""))
    if not cond:
        FAILS.append(name)


def main():
    root = tempfile.mkdtemp(prefix="webdav-test-")
    outside = tempfile.mkdtemp(prefix="webdav-outside-")
    port = free_port()
    env = dict(os.environ, WEBDAV_ROOT=root, WEBDAV_USER=USER, WEBDAV_PASS=PASS,
               WEBDAV_PORT=str(port), WEBDAV_QUOTA_MB="4", WEBDAV_AUTH_FAIL_LIMIT="5")
    proc = subprocess.Popen([sys.executable, SERVER], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        ok = False
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                ok = True
                break
            except OSError:
                time.sleep(0.05)
        if not ok:
            raise SystemExit("server did not start")

        # 1. auth
        check("no auth -> 401", req(port, "GET", "/dav/x", auth=False)[0] == 401)
        check("bad auth -> 401", req(port, "GET", "/dav/x", headers={"Authorization": "Basic eHg6eHg="}, auth=False)[0] == 401)
        check("OPTIONS no auth -> 401", req(port, "OPTIONS", "/dav/", auth=False)[0] == 401)
        st, hs, body = req(port, "OPTIONS", "/dav/")
        check("OPTIONS auth -> 200 + DAV", st == 200 and hs.get("dav") == "1", (st, hs))

        # 2. first PROPFIND of missing directory -> 207 empty multistatus
        st, hs, body = req(port, "PROPFIND", "/dav/xdrive-store/", body=b"<propfind/>",
                           headers={"Depth": "1", "Content-Type": "application/xml"})
        check("PROPFIND missing dir -> 207", st == 207, (st, body))
        check("PROPFIND missing dir -> empty multistatus",
              b"<d:multistatus" in body and b"<d:response>" not in body, body)

        # 3. PUT / GET / overwrite
        check("PUT new file -> 201", req(port, "PUT", "/dav/xdrive-store/a.txt", body=b"hello")[0] == 201)
        st, hs, body = req(port, "GET", "/dav/xdrive-store/a.txt")
        check("GET returns body", st == 200 and body == b"hello", (st, body))
        check("GET headers", hs.get("content-length") == "5" and hs.get("cache-control") == "no-store", hs)
        check("PUT overwrite -> 201", req(port, "PUT", "/dav/xdrive-store/a.txt", body=b"world!")[0] == 201)
        check("GET overwritten body", req(port, "GET", "/dav/xdrive-store/a.txt")[2] == b"world!")
        check("PUT nested dirs -> 201", req(port, "PUT", "/dav/xdrive-store/sub/dir/b.bin", body=b"xyz")[0] == 201)
        check("GET nested body", req(port, "GET", "/dav/xdrive-store/sub/dir/b.bin")[2] == b"xyz")
        check("GET www-authenticate on 401", "www-authenticate" in req(port, "GET", "/dav/x", auth=False)[1])

        # 4. Content-Length handling
        st, hs, body = raw(port, "PUT", "/dav/xdrive-store/nocl.txt")
        check("PUT missing Content-Length -> 201", st == 201, st)
        check("missing CL creates empty file",
              os.path.isfile(os.path.join(root, "xdrive-store", "nocl.txt"))
              and os.path.getsize(os.path.join(root, "xdrive-store", "nocl.txt")) == 0)
        st, _, body = req(port, "GET", "/dav/xdrive-store/nocl.txt")
        check("missing CL GET empty body", st == 200 and body == b"", (st, body))
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/bad.txt", headers={"Content-Length": "abc"})
        check("PUT non-numeric Content-Length -> 400", st == 400, st)
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/bad.txt", headers={"Content-Length": "-5"})
        check("PUT negative Content-Length -> 400", st == 400, st)
        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/big.bin", headers={"Content-Length": str(16 * 1024 * 1024 + 1)})
        check("PUT > 16MB -> 413", st == 413, st)
        check("413 has Connection: close", hs.get("connection", "").lower() == "close", hs)

        # 4b. Transfer-Encoding: chunked
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_empty.txt",
                       headers={"Transfer-Encoding": "chunked"}, body=b"0\r\n\r\n")
        check("chunked empty PUT -> 201", st == 201, st)
        st, _, body = req(port, "GET", "/dav/xdrive-store/chunk_empty.txt")
        check("chunked empty GET empty body", st == 200 and body == b"", (st, body))

        single = b"Hello, chunked!"
        chunked_body = ("%x\r\n" % len(single)).encode() + single + b"\r\n0\r\n\r\n"
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_single.txt",
                       headers={"Transfer-Encoding": "chunked"}, body=chunked_body)
        check("chunked single-chunk PUT -> 201", st == 201, st)
        st, _, body = req(port, "GET", "/dav/xdrive-store/chunk_single.txt")
        check("chunked single-chunk GET matches", st == 200 and body == single, (st, body))

        payload = b"chunk-one-" + b"x" * 5000 + b"-chunk-two-" + b"y" * 3000
        parts = [payload[:6], payload[6:4100], payload[4100:]]
        multi = b"".join(("%x;ext=1\r\n" % len(part)).encode() + part + b"\r\n" for part in parts)
        multi += b"0\r\nX-Trailer: yes\r\n\r\n"
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_multi.bin",
                       headers={"Transfer-Encoding": "Chunked"}, body=multi)
        check("chunked multi-chunk PUT (mixed-case TE, ext, trailer) -> 201", st == 201, st)
        st, _, body = req(port, "GET", "/dav/xdrive-store/chunk_multi.bin")
        check("chunked multi-chunk GET byte-identical", st == 200 and body == payload, (st, len(body)))

        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_big.bin",
                        headers={"Transfer-Encoding": "chunked"},
                        body=("%x\r\n" % (16 * 1024 * 1024 + 1)).encode())
        check("chunked over single-file limit -> 413", st == 413, st)
        check("chunked 413 has Connection: close", hs.get("connection", "").lower() == "close", hs)
        check("chunked 413 left no file", not os.path.exists(os.path.join(root, "xdrive-store", "chunk_big.bin")))
        leftovers = [n for n in os.listdir(os.path.join(root, "xdrive-store")) if ".part-" in n]
        check("chunked 413 left no temp", not leftovers, leftovers)

        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_bad.txt",
                        headers={"Transfer-Encoding": "chunked"}, body=b"zz\r\nabc\r\n0\r\n\r\n")
        check("chunked bad size -> 400", st == 400, st)
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/chunk_bad2.txt",
                       headers={"Transfer-Encoding": "chunked"}, body=b"3\r\nabcX\r\n0\r\n\r\n")
        check("chunked missing CRLF -> 400", st == 400, st)
        leftovers = [n for n in os.listdir(os.path.join(root, "xdrive-store")) if ".part-" in n]
        check("chunked bad frames left no temp or target",
              not leftovers and not os.path.exists(os.path.join(root, "xdrive-store", "chunk_bad.txt"))
              and not os.path.exists(os.path.join(root, "xdrive-store", "chunk_bad2.txt")), leftovers)

        # 5. short body -> 400, no file, no temp leftovers
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/short.txt", headers={"Content-Length": "100"},
                       body=b"abc", half_close=True)
        check("PUT short body -> 400", st == 400, st)
        check("short body left no target", not os.path.exists(os.path.join(root, "xdrive-store", "short.txt")))
        leftovers = [n for n in os.listdir(os.path.join(root, "xdrive-store")) if ".part-" in n]
        check("short body left no temp", not leftovers, leftovers)

        # 6. PUT to directory / blocked parent
        check("PUT to dir -> 405", req(port, "PUT", "/dav/xdrive-store", body=b"x")[0] == 405)
        check("PUT to dir/ -> 405", req(port, "PUT", "/dav/xdrive-store/", body=b"x")[0] == 405)
        check("PUT under a file -> 409", req(port, "PUT", "/dav/xdrive-store/a.txt/child", body=b"x")[0] == 409)

        # 7. PROPFIND filters temp files
        d = os.path.join(root, "xdrive-store")
        open(os.path.join(d, ".a.txt.part-123-abcd"), "wb").write(b"t")
        open(os.path.join(d, ".part-leftover"), "wb").write(b"t")
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/", body=b"<propfind/>")
        text = body.decode("utf-8", "replace")
        check("PROPFIND 207 lists a.txt", st == 207 and "/dav/a.txt<" in text, text)
        check("PROPFIND hides .part- temp files", ".part-" not in text, text)
        check("PROPFIND skips subdirs", "/dav/sub<" not in text, text)

        # 8. PROPFIND body limits
        st, _, _ = raw(port, "PROPFIND", "/dav/xdrive-store/", headers={"Content-Length": str(64 * 1024 + 1)})
        check("PROPFIND body > 64KiB -> 413", st == 413, st)
        st, _, _ = raw(port, "PROPFIND", "/dav/xdrive-store/", headers={"Content-Length": "nope"})
        check("PROPFIND non-numeric body -> 400", st == 400, st)
        st, _, _ = raw(port, "PROPFIND", "/dav/xdrive-store/", headers={"Content-Length": "-1"})
        check("PROPFIND negative body -> 400", st == 400, st)

        # 9. traversal / symlink escape -> 403
        open(os.path.join(root, "secret.txt"), "wb").write(b"top")
        open(os.path.join(outside, "out.txt"), "wb").write(b"out")
        for path in ["/dav/../secret.txt", "/dav/%2e%2e/secret.txt", "/dav/xdrive-store/../../secret.txt",
                     "/dav/..%2fsecret.txt"]:
            st, _, _ = req(port, "GET", path)
            check("traversal GET 403 " + path, st == 403, st)
        st, _, _ = req(port, "PUT", "/dav/../evil.txt", body=b"x")
        check("traversal PUT 403", st == 403 and not os.path.exists(os.path.join(root, "..", "evil.txt")), st)
        st, _, _ = req(port, "PROPFIND", "/dav/..")
        check("traversal PROPFIND 403", st == 403, st)
        os.symlink(outside, os.path.join(root, "xdrive-store", "link"))
        st, _, _ = req(port, "GET", "/dav/xdrive-store/link/out.txt")
        check("symlink escape GET 403", st == 403, st)
        st, _, _ = req(port, "PUT", "/dav/xdrive-store/link/new.txt", body=b"x")
        check("symlink escape PUT 403", st == 403 and not os.path.exists(os.path.join(outside, "new.txt")), st)
        os.remove(os.path.join(root, "xdrive-store", "link"))

        # 10. /dav prefix boundary: /davfoo must not be treated as /dav
        os.makedirs(os.path.join(root, "foo"))
        open(os.path.join(root, "foo", "x"), "wb").write(b"foo")
        os.makedirs(os.path.join(root, "davfoo"))
        open(os.path.join(root, "davfoo", "x"), "wb").write(b"davfoo")
        st, _, body = req(port, "GET", "/davfoo/x")
        check("/davfoo/x stays /davfoo/x", st == 200 and body == b"davfoo", (st, body))

        # 11. MKCOL / DELETE / 404s
        check("MKCOL new -> 201", req(port, "MKCOL", "/dav/xdrive-store/newdir")[0] == 201)
        check("MKCOL existing file -> 405", req(port, "MKCOL", "/dav/xdrive-store/a.txt")[0] == 405)
        check("DELETE file -> 204", req(port, "DELETE", "/dav/xdrive-store/a.txt")[0] == 204)
        check("GET deleted -> 404", req(port, "GET", "/dav/xdrive-store/a.txt")[0] == 404)
        check("DELETE missing -> 204", req(port, "DELETE", "/dav/xdrive-store/missing")[0] == 204)
        check("GET dir -> 404", req(port, "GET", "/dav/xdrive-store/")[0] == 404)

        # 12. 507 quota: QUOTA_MB=4; a 3MB PUT fits, a second 3MB file exceeds the quota
        payload = b"q" * (3 * 1024 * 1024)
        check("PUT 3MB within quota -> 201", req(port, "PUT", "/dav/xdrive-store/q1.bin", body=payload)[0] == 201)
        st, hs, _ = req(port, "PUT", "/dav/xdrive-store/q2.bin", body=payload)
        check("PUT over quota -> 507", st == 507, st)
        check("DELETE q1 frees quota", req(port, "DELETE", "/dav/xdrive-store/q1.bin")[0] == 204)

        # 12b. Concurrent PUTs must reserve quota atomically across the full write.
        race_payload = b"r" * (3 * 1024 * 1024)
        with ThreadPoolExecutor(max_workers=2) as pool:
            race_statuses = list(pool.map(
                lambda name: req(port, "PUT", "/dav/xdrive-store/" + name, body=race_payload)[0],
                ("race_a.bin", "race_b.bin")))
        check("concurrent 3MB PUTs: exactly one fits 4MB quota",
              sorted(race_statuses) == [201, 507], race_statuses)
        used = sum(os.path.getsize(os.path.join(root, "xdrive-store", name))
                   for name in ("race_a.bin", "race_b.bin")
                   if os.path.isfile(os.path.join(root, "xdrive-store", name)))
        check("concurrent PUTs never exceed quota", used <= 4 * 1024 * 1024, used)
        for name in ("race_a.bin", "race_b.bin"):
            req(port, "DELETE", "/dav/xdrive-store/" + name)

        # 13. Large GET streamed intact
        blob = os.urandom(2 * 1024 * 1024)
        check("PUT 2MB -> 201", req(port, "PUT", "/dav/xdrive-store/big2.bin", body=blob)[0] == 201)
        st, hs, body = req(port, "GET", "/dav/xdrive-store/big2.bin")
        check("GET 2MB streamed intact", st == 200 and body == blob and hs.get("content-length") == str(len(blob)), (st, len(body)))

        # 14. Unknown method doesn't crash the server
        st, _, _ = req(port, "PROPPATCH", "/dav/x", body=b"<x/>")
        check("unsupported method -> 501", st == 501, st)
        check("server still alive", req(port, "GET", "/dav/xdrive-store/big2.bin")[0] == 200)
        statuses = [req(port, "GET", "/dav/x", headers={"Authorization": "Basic eHg6eHg="}, auth=False)[0] for _ in range(8)]
        check("repeated bad auth -> 429", 429 in statuses, statuses)
        check("good auth still works after rate limit", req(port, "GET", "/dav/xdrive-store/big2.bin")[0] == 200)

        # 15. O(1) quota counter: overwrite adjusts by delta, DELETE frees quota
        mb = 1024 * 1024
        check("PUT 2MB over quota (2MB already used) -> 507",
              req(port, "PUT", "/dav/xdrive-store/q4.bin", body=b"z" * (2 * mb))[0] == 507)
        check("DELETE big2 -> 204", req(port, "DELETE", "/dav/xdrive-store/big2.bin")[0] == 204)
        check("PUT 3MB within quota -> 201", req(port, "PUT", "/dav/xdrive-store/q3.bin", body=b"a" * (3 * mb))[0] == 201)
        check("PUT 2MB alongside 3MB -> 507",
              req(port, "PUT", "/dav/xdrive-store/q4.bin", body=b"z" * (2 * mb))[0] == 507)
        check("overwrite same 3MB file -> 201 (delta accounting)",
              req(port, "PUT", "/dav/xdrive-store/q3.bin", body=b"c" * (3 * mb))[0] == 201)
        st, _, body = req(port, "GET", "/dav/xdrive-store/q3.bin")
        check("overwritten q3 content", st == 200 and len(body) == 3 * mb and body[:1] == b"c", (st, len(body)))
        check("DELETE q3 -> 204", req(port, "DELETE", "/dav/xdrive-store/q3.bin")[0] == 204)
        check("PUT 3MB after DELETE -> 201 (quota restored)",
              req(port, "PUT", "/dav/xdrive-store/q3.bin", body=b"d" * (3 * mb))[0] == 201)
        check("PUT 1.5MB while 3MB used -> 507",
              req(port, "PUT", "/dav/xdrive-store/q5.bin", body=b"z" * (1536 * 1024))[0] == 507)
        check("DELETE q3 (second) -> 204", req(port, "DELETE", "/dav/xdrive-store/q3.bin")[0] == 204)
        check("PUT 3.5MB after DELETE -> 201",
              req(port, "PUT", "/dav/xdrive-store/q6.bin", body=b"f" * int(3.5 * mb))[0] == 201)
        check("DELETE q6 -> 204", req(port, "DELETE", "/dav/xdrive-store/q6.bin")[0] == 204)

        # 16. PROPFIND ?prefix= filtering
        check("PUT pref_a_1", req(port, "PUT", "/dav/xdrive-store/pref_a_1.txt", body=b"1")[0] == 201)
        check("PUT pref_a_2", req(port, "PUT", "/dav/xdrive-store/pref_a_2.txt", body=b"2")[0] == 201)
        check("PUT pref_b_1", req(port, "PUT", "/dav/xdrive-store/pref_b_1.txt", body=b"3")[0] == 201)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/?prefix=pref_a_", body=b"<propfind/>",
                          headers={"Depth": "1"})
        text = body.decode("utf-8", "replace")
        check("prefix match -> only matching files",
              st == 207 and "/dav/pref_a_1.txt<" in text and "/dav/pref_a_2.txt<" in text
              and "/dav/pref_b_1.txt<" not in text and "/dav/b.bin<" not in text, text)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/?prefix=nomatch_", body=b"<propfind/>",
                          headers={"Depth": "1"})
        check("prefix no match -> 207 empty multistatus",
              st == 207 and b"<d:multistatus" in body and b"<d:response>" not in body, body)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/?prefix=", body=b"<propfind/>",
                          headers={"Depth": "1"})
        text = body.decode("utf-8", "replace")
        check("empty prefix lists all files", "/dav/pref_a_1.txt<" in text and "/dav/pref_b_1.txt<" in text, text)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/", body=b"<propfind/>", headers={"Depth": "1"})
        text = body.decode("utf-8", "replace")
        check("no prefix lists all files", "/dav/pref_a_1.txt<" in text and "/dav/pref_b_1.txt<" in text
              and "/dav/sub<" not in text and ".part-" not in text, text)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/?prefix=pref_", body=b"<propfind/>",
                          headers={"Depth": "1"})
        text = body.decode("utf-8", "replace")
        check("prefix pref_ matches 3 files", text.count("<d:response>") == 3, text)
        legacy_names = re.findall(r"<d:href>[^<]*/([^/<]+)</d:href>", text)
        check("legacy lowercase namesRegex still parses PROPFIND", legacy_names == ["pref_a_1.txt", "pref_a_2.txt", "pref_b_1.txt"], legacy_names)
        st, _, body = req(port, "PROPFIND", "/dav/xdrive-store/?prefix=sub", body=b"<propfind/>",
                          headers={"Depth": "1"})
        text = body.decode("utf-8", "replace")
        check("prefix excludes directories", st == 207 and "/dav/sub<" not in text, text)

        # 17. HTTP/1.1 Keep-Alive: several requests over one TCP connection
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        try:
            s.sendall(("PUT /dav/xdrive-store/ka.txt HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       "Authorization: Basic %s\r\nContent-Length: 3\r\n\r\nabc" % AUTH).encode())
            st1, h1, b1, extra = read_response(s)
            check("Keep-Alive 1st PUT -> 201", st1 == 201 and b1 == b"" and extra == b"", (st1, b1, extra))
            check("Keep-Alive 1st stays open", h1.get("connection", "").lower() != "close", h1)
            s.sendall(("DELETE /dav/xdrive-store/ka.txt HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       "Authorization: Basic %s\r\nContent-Length: 0\r\n\r\n" % AUTH).encode())
            st2, h2, b2, extra = read_response(s)
            check("Keep-Alive 2nd DELETE -> 204 no body", st2 == 204 and b2 == b"" and extra == b"", (st2, b2, extra))
            check("Keep-Alive 204 has no Content-Length", "content-length" not in h2, h2)
            s.sendall(("PROPFIND /dav/xdrive-store/ HTTP/1.1\r\nHost: 127.0.0.1\r\nDepth: 1\r\n"
                       "Authorization: Basic %s\r\nContent-Length: 0\r\n\r\n" % AUTH).encode())
            st3, h3, b3, extra = read_response(s)
            check("Keep-Alive 3rd PROPFIND -> 207", st3 == 207 and b"<d:multistatus" in b3, (st3, b3[:80]))
            s.sendall(("OPTIONS /dav/ HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Basic %s\r\n"
                       "Connection: close\r\n\r\n" % AUTH).encode())
            st4, h4, b4, extra = read_response(s)
            check("Keep-Alive 4th OPTIONS -> 200", st4 == 200, (st4, h4))
            s.settimeout(5)
            check("Connection: close closes socket", s.recv(1) == b"")
        finally:
            s.close()

        # 18. Error path with unread request body closes connection
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        try:
            s.sendall(("PUT /dav/xdrive-store/zb.txt HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       "Authorization: Basic %s\r\nContent-Length: 0\r\n\r\n" % AUTH).encode())
            check("Keep-Alive setup PUT zb -> 201", read_response(s)[0] == 201)
            s.sendall(("PUT /dav/xdrive-store/zb.txt HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       "Content-Length: 3\r\n\r\nabc").encode())
            st2, h2, _, _ = read_response(s)
            check("unread body error -> 401 + Connection: close",
                  st2 == 401 and h2.get("connection", "").lower() == "close", (st2, h2))
            s.settimeout(5)
            check("401 with pending body closes socket", s.recv(1) == b"")
        finally:
            s.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        err = proc.stderr.read().decode("utf-8", "replace")
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(outside, ignore_errors=True)
        if err.strip():
            print("server stderr (should be quiet):", err.strip()[:500])
            FAILS.append("server wrote to stderr")
    if FAILS:
        print("FAILED: %d checks: %s" % (len(FAILS), ", ".join(FAILS)))
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
