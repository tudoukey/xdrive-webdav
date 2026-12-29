#!/usr/bin/env python3
"""Self-test for scripts/webdav.py: starts the server on a random port with a temp root."""
import base64
import http.client
import os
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
               WEBDAV_PORT=str(port), WEBDAV_QUOTA_MB="4")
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
        check("OPTIONS 200 + DAV", req(port, "OPTIONS", "/dav/", auth=False)[0] == 200)

        # 2. first PROPFIND of missing directory -> 207 empty multistatus
        st, hs, body = req(port, "PROPFIND", "/dav/xdrive-store/", body=b"<propfind/>",
                           headers={"Depth": "1", "Content-Type": "application/xml"})
        check("PROPFIND missing dir -> 207", st == 207, (st, body))
        check("PROPFIND missing dir -> empty multistatus",
              b"<D:multistatus" in body and b"<D:response>" not in body, body)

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
        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/nocl.txt")
        check("PUT missing Content-Length -> 411", st == 411, st)
        check("missing CL did not write file", not os.path.exists(os.path.join(root, "xdrive-store", "nocl.txt")))
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/bad.txt", headers={"Content-Length": "abc"})
        check("PUT non-numeric Content-Length -> 400", st == 400, st)
        st, _, _ = raw(port, "PUT", "/dav/xdrive-store/bad.txt", headers={"Content-Length": "-5"})
        check("PUT negative Content-Length -> 400", st == 400, st)
        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/big.bin", headers={"Content-Length": str(16 * 1024 * 1024 + 1)})
        check("PUT > 16MB -> 413", st == 413, st)
        check("413 has Connection: close", hs.get("connection", "").lower() == "close", hs)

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
        check("PROPFIND lists subdir", "/dav/sub<" in text, text)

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
        st, hs, _ = raw(port, "PUT", "/dav/xdrive-store/q2.bin", headers={"Content-Length": str(3 * 1024 * 1024)})
        check("PUT over quota -> 507", st == 507, st)
        os.remove(os.path.join(root, "xdrive-store", "q1.bin"))

        # 13. Large GET streamed intact
        blob = os.urandom(2 * 1024 * 1024)
        check("PUT 2MB -> 201", req(port, "PUT", "/dav/xdrive-store/big2.bin", body=blob)[0] == 201)
        st, hs, body = req(port, "GET", "/dav/xdrive-store/big2.bin")
        check("GET 2MB streamed intact", st == 200 and body == blob and hs.get("content-length") == str(len(blob)), (st, len(body)))

        # 14. Unknown method doesn't crash the server
        st, _, _ = req(port, "PROPPATCH", "/dav/x", body=b"<x/>")
        check("unsupported method -> 501", st == 501, st)
        check("server still alive", req(port, "GET", "/dav/xdrive-store/big2.bin")[0] == 200)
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
