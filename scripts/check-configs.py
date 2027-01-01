#!/usr/bin/env python3
"""Strictly validate the example Xray configs.

Xray itself ignores some unknown JSON fields. This check catches stale field
names (for example the old multiplex.maxConcurrency) before they silently
stop taking effect. With --xray, placeholders are filled with throwaway
values and every template is also passed to `xray run -test`.
"""

import argparse
import base64
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = [
    ROOT / "config/client.json",
    ROOT / "config/client-warp.json",
    ROOT / "config/server.json",
    ROOT / "windows/client.json",
]
MULTIPLEX_KEYS = {
    "maxInnerConns",
    "xudpMaxInnerConns",
    "xudpProxyUDP443",
    "maxReuseTimes",
    "xudpMaxReuseTimes",
}
XDRIVE_KEYS = {
    "endpoint",
    "service",
    "secrets",
    "segmentBytes",
    "flushIntervalMs",
    "pollIntervalMs",
    "maxPollIntervalMs",
    "sessionTtlSeconds",
    "concurrency",
    "eagerWindowMs",
    "holeTimeoutMs",
    "template",
    "s3",
    "xmux",
    "db",
}
TEMPLATE_KEYS = {"flatten", "auth", "put", "get", "delete", "list", "retry"}
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)


def fail(message):
    raise SystemExit(f"check-configs: {message}")


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def validate(path):
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"{path.relative_to(ROOT)} is not valid JSON: {exc}")

    if "remoteFolder" in text:
        fail(f"{path.relative_to(ROOT)} still uses remoteFolder; use endpoint")
    if UUID_RE.search(text):
        fail(f"{path.relative_to(ROOT)} contains a real-looking UUID; keep YOUR_UUID placeholder")
    if '"encryption": "none"' in text or '"decryption": "none"' in text:
        fail(f"{path.relative_to(ROOT)} must not disable VLESS encryption")

    found_xdrive = False
    for node in walk(data):
        multiplex = node.get("multiplex")
        if isinstance(multiplex, dict):
            unknown = set(multiplex) - MULTIPLEX_KEYS
            if unknown:
                fail(f"{path.relative_to(ROOT)} has unknown multiplex keys: {sorted(unknown)}")
            if multiplex.get("maxInnerConns", 0) <= 0:
                fail(f"{path.relative_to(ROOT)} multiplex.maxInnerConns must be positive")

        xdrive = node.get("xdriveSettings")
        if isinstance(xdrive, dict):
            found_xdrive = True
            unknown = set(xdrive) - XDRIVE_KEYS
            if unknown:
                fail(f"{path.relative_to(ROOT)} has unknown xdriveSettings keys: {sorted(unknown)}")
            for key, low, high in (
                ("segmentBytes", 1024, 16 * 1024 * 1024),
                ("flushIntervalMs", 1, 10000),
                ("pollIntervalMs", 1, 10000),
                ("maxPollIntervalMs", 1, 60000),
                ("sessionTtlSeconds", 10, 86400),
                ("concurrency", 1, 256),
                ("eagerWindowMs", 0, 60000),
                ("holeTimeoutMs", 1000, 600000),
            ):
                if key in xdrive and not (isinstance(xdrive[key], int) and low <= xdrive[key] <= high):
                    fail(f"{path.relative_to(ROOT)} xdriveSettings.{key} out of range {low}..{high}")
            if xdrive.get("endpoint") != "xdrive-store":
                fail(f"{path.relative_to(ROOT)} xdriveSettings.endpoint must be xdrive-store")
            if xdrive.get("service") != "template":
                fail(f"{path.relative_to(ROOT)} xdriveSettings.service must be template")
            if xdrive.get("secrets") != ["YOUR_WEBDAV_USER", "YOUR_WEBDAV_PASS"]:
                fail(f"{path.relative_to(ROOT)} must keep WebDAV credential placeholders")
            template = xdrive.get("template")
            if not isinstance(template, dict):
                fail(f"{path.relative_to(ROOT)} xdriveSettings.template is missing")
            unknown = set(template) - TEMPLATE_KEYS
            if unknown:
                fail(f"{path.relative_to(ROOT)} has unknown template keys: {sorted(unknown)}")
            for operation in ("put", "get", "delete", "list"):
                if operation not in template:
                    fail(f"{path.relative_to(ROOT)} template.{operation} is missing")
            names_regex = template["list"].get("namesRegex", "")
            if "[Dd]" not in names_regex:
                fail(f"{path.relative_to(ROOT)} namesRegex must accept upper/lowercase DAV prefixes")

    if not found_xdrive:
        fail(f"{path.relative_to(ROOT)} has no xdriveSettings")
    return text


def vlessenc(xray):
    output = subprocess.check_output([xray, "vlessenc"], text=True)
    encryption = re.search(r'"encryption"\s*:\s*"([^"]+)"', output)
    decryption = re.search(r'"decryption"\s*:\s*"([^"]+)"', output)
    if not encryption or not decryption:
        fail("could not parse xray vlessenc output")
    return encryption.group(1), decryption.group(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--xray", help="path to an Xray binary for `run -test` validation")
    args = parser.parse_args()

    texts = {path: validate(path) for path in CONFIGS}
    print("strict config checks passed")

    if not args.xray:
        return
    encryption, decryption = vlessenc(args.xray)
    replacements = {
        "YOUR_DOMAIN": "example.com",
        "YOUR_WEBDAV_USER": "u",
        "YOUR_WEBDAV_PASS": "p",
        "YOUR_UUID": "00000000-0000-4000-8000-000000000000",
        "YOUR_ENCRYPTION_FROM_XRAY_VLESSENC": encryption,
        "YOUR_DECRYPTION_FROM_XRAY_VLESSENC": decryption,
        # Throwaway WireGuard values so client-warp.json can be xray-tested.
        "YOUR_WARP_SECRET_KEY": base64.b64encode(bytes(range(32))).decode(),
        "YOUR_WARP_PEER_PUBLIC_KEY": base64.b64encode(bytes(range(32, 64))).decode(),
        "YOUR_WARP_LOCAL_ADDRESS": "172.16.0.2/32",
        "YOUR_WARP_ENDPOINT": "127.0.0.1:2408",
    }
    with tempfile.TemporaryDirectory() as tmp:
        for path, text in texts.items():
            for old, new in replacements.items():
                text = text.replace(old, new)
            if "YOUR_" in text:
                fail(f"{path.relative_to(ROOT)} still has an unfilled placeholder")
            check_path = Path(tmp) / f"{path.parent.name}-{path.name}"
            check_path.write_text(text, encoding="utf-8")
            subprocess.run([args.xray, "run", "-test", "-config", str(check_path)], check=True)
            print(f"xray run -test passed: {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
