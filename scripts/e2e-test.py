#!/usr/bin/env python3
"""End-to-end test: SOCKS -> Xray client -> WebDAV -> Xray server -> HTTP target.

All credentials and ports are generated locally for this run. The example
templates are transformed in memory; no filled config is written to the repo.
"""

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(port, process, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"process exited early with code {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"port {port} did not open within {timeout}s")


def vlessenc(xray):
    output = subprocess.check_output([xray, "vlessenc"], text=True)
    encryption = re.search(r'"encryption"\s*:\s*"([^"]+)"', output)
    decryption = re.search(r'"decryption"\s*:\s*"([^"]+)"', output)
    if not encryption or not decryption:
        raise RuntimeError("could not parse xray vlessenc output")
    return encryption.group(1), decryption.group(1)


def replace_template_urls(node, webdav_port):
    if isinstance(node, dict):
        return {key: replace_template_urls(value, webdav_port) for key, value in node.items()}
    if isinstance(node, list):
        return [replace_template_urls(value, webdav_port) for value in node]
    if isinstance(node, str):
        return node.replace("https://YOUR_DOMAIN", f"http://127.0.0.1:{webdav_port}")
    return node


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--xray", required=True, help="path to an Xray binary")
    parser.add_argument("--bytes", type=int, default=0, help="response payload size for a simple throughput check")
    args = parser.parse_args()
    xray = str(Path(args.xray).resolve())

    webdav_port, target_port, server_port, socks_port = (free_port() for _ in range(4))
    user = "e2e-user"
    password = secrets.token_urlsafe(24)
    user_id = str(uuid.uuid4())
    encryption, decryption = vlessenc(xray)
    token = secrets.token_hex(16)

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (token + "x" * max(0, args.bytes - len(token))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", target_port), TargetHandler)
    threading.Thread(target=target.serve_forever, daemon=True).start()

    processes = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        store = tmp_path / "store"
        store.mkdir()
        env = {
            **os.environ,
            "WEBDAV_ROOT": str(store),
            "WEBDAV_USER": user,
            "WEBDAV_PASS": password,
            "WEBDAV_PORT": str(webdav_port),
        }
        webdav = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/webdav.py")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        processes.append(webdav)
        wait_port(webdav_port, webdav)

        server = json.loads((ROOT / "config/server.json").read_text(encoding="utf-8"))
        server["log"] = {"loglevel": "debug"}
        server = replace_template_urls(server, webdav_port)
        inbound = server["inbounds"][0]
        inbound["listen"] = "127.0.0.1"
        inbound["port"] = server_port
        inbound["settings"]["clients"][0]["id"] = user_id
        inbound["settings"]["decryption"] = decryption
        inbound["streamSettings"]["xdriveSettings"]["secrets"] = [user, password]
        # Test-only: the HTTP target is on loopback, which freedom blocks by
        # default. Production templates keep that protection.
        server["outbounds"][0]["settings"] = {"firewall": [{"action": "allow"}]}

        client = json.loads((ROOT / "config/client.json").read_text(encoding="utf-8"))
        client["log"] = {"loglevel": "debug"}
        client = replace_template_urls(client, webdav_port)
        client["inbounds"][0]["listen"] = "127.0.0.1"
        client["inbounds"][0]["port"] = socks_port
        outbound = client["outbounds"][0]
        outbound["settings"].update(
            {"address": "127.0.0.1", "port": server_port, "id": user_id, "encryption": encryption}
        )
        outbound["streamSettings"]["xdriveSettings"]["secrets"] = [user, password]

        server_path = tmp_path / "server.json"
        client_path = tmp_path / "client.json"
        server_path.write_text(json.dumps(server), encoding="utf-8")
        client_path.write_text(json.dumps(client), encoding="utf-8")

        for config in (server_path, client_path):
            subprocess.run([xray, "run", "-test", "-config", str(config)], check=True)

        xray_server = subprocess.Popen(
            [xray, "run", "-config", str(server_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        processes.append(xray_server)
        # XDRIVE is a storage transport: the server polls WebDAV and does not
        # open a TCP listener on the VLESS inbound port.
        time.sleep(1)
        if xray_server.poll() is not None:
            output, _ = xray_server.communicate(timeout=5)
            raise RuntimeError(f"Xray server exited early:\n{output}")

        xray_client = subprocess.Popen(
            [xray, "run", "-config", str(client_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        processes.append(xray_client)
        wait_port(socks_port, xray_client)

        try:
            started = time.monotonic()
            result = subprocess.run(
                [
                    "curl",
                    "-fsS",
                    "--max-time",
                    "60",
                    "--socks5-hostname",
                    f"127.0.0.1:{socks_port}",
                    f"http://127.0.0.1:{target_port}/",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            elapsed = time.monotonic() - started
            expected = token + "x" * max(0, args.bytes - len(token))
            if result.stdout.strip() != expected:
                raise RuntimeError("unexpected response body through XDRIVE")
            print("end-to-end XDRIVE test passed")
            if args.bytes:
                print(f"payload={len(expected)} bytes elapsed={elapsed:.2f}s throughput={len(expected) / elapsed / 1024:.1f} KiB/s")
        except Exception:
            print("store files:", sorted(str(path.relative_to(store)) for path in store.rglob("*") if path.is_file()))
            for name, process in (("webdav", webdav), ("xray-server", xray_server), ("xray-client", xray_client)):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                output = process.stdout.read() if process.stdout else ""
                print(f"--- {name} log tail ---")
                print("\n".join(output.splitlines()[-80:]))
            raise
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
            target.shutdown()


if __name__ == "__main__":
    main()
