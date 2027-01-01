#!/usr/bin/env python3
"""List Cloudflare WARP endpoints (AmneziaWG / MASQUE pools), online or builtin.

Merged from CMToolbox/Warp.yaml's endpoint-pool idea only: fetch its public
admin/ips.json with a short timeout, fall back to the builtin pools below on
any failure. No credentials are read, sent, or printed; the output is just
public endpoint host:port pairs for feeding a WireGuard peer `endpoint`
(see docs/warp-merge.md).

Selection is deterministic: for a CIDR entry, one host address inside the
range is picked by hashing (seed, protocol, cidr), so the same --seed always
yields the same list and rotating the seed rotates the endpoints. Plain IPs
and hostnames pass through unchanged. IPv6 pools (the `ipv6s` field) are
expanded the same way and appended.

Usage:
  python3 scripts/warp-endpoints.py                 # online, fallback builtin
  python3 scripts/warp-endpoints.py --offline       # builtin only
  python3 scripts/warp-endpoints.py --seed 2027-01  # rotate selection
  python3 scripts/warp-endpoints.py --out /tmp/warp-endpoints.json
  python3 scripts/warp-endpoints.py --self-test     # offline fallback test
"""
import argparse
import hashlib
import ipaddress
import json
import re
import sys
import urllib.request
from pathlib import Path

IPS_URL = "https://raw.githubusercontent.com/CMToolbox/Warp.yaml/refs/heads/main/admin/ips.json"
TIMEOUT_SECONDS = 3
HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")

# Builtin pools, mirroring upstream's defaults (public Cloudflare WARP ranges).
# AmneziaWG: 15 CIDRs x 4 ports = 60; MASQUE (H3): 4 IPs x 7 ports = 28;
# MASQUE_H2: 2 CIDRs x 7 ports = 14. Total 102 IPv4 endpoints.
BUILTIN = {
    "AmneziaWG": {
        "ips": [
            "8.6.112.0/24", "8.34.70.0/24", "8.34.146.0/24", "8.35.211.0/24",
            "8.39.125.0/24", "8.39.204.0/24", "8.39.214.0/24", "8.47.69.0/24",
            "162.159.192.0/24", "162.159.193.0/24", "162.159.195.0/24",
            "188.114.96.0/24", "188.114.97.0/24", "188.114.98.0/24",
            "188.114.99.0/24",
        ],
        "ipv6s": ["2606:4700:d0::/48", "2606:4700:d1::/48"],
        "ports": [2408, 500, 1701, 4500],
    },
    "MASQUE": {
        "ips": ["162.159.198.1", "162.159.198.2", "162.159.199.1", "162.159.199.2"],
        "ipv6s": [
            "2606:4700:103::1", "2606:4700:103::2",
            "2606:4700:104::1", "2606:4700:104::2",
        ],
        "ports": [443, 500, 1701, 4500, 4443, 8443, 8095],
    },
    "MASQUE_H2": {
        "ips": ["162.159.198.0/24", "162.159.199.0/24"],
        "ipv6s": ["2606:4700:103::/48", "2606:4700:104::/48"],
        "ports": [443, 500, 1701, 4500, 4443, 8443, 8095],
    },
}
PROTOCOLS = tuple(BUILTIN)


def valid_block(block):
    """A protocol block is usable only if every entry parses; else reject it."""
    if not isinstance(block, dict):
        return False
    ips, ports = block.get("ips"), block.get("ports")
    if not isinstance(ips, list) or not ips or not isinstance(ports, list) or not ports:
        return False
    if any(not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 65535 for p in ports):
        return False
    entries = list(ips) + list(block.get("ipv6s") or [])
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            return False
        entry = entry.strip()
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError:
            if not HOST_RE.match(entry.lower()):
                return False
    return True


def merge_remote(remote):
    """Valid remote blocks override builtin per protocol; invalid/missing keep
    builtin. A remote file with only the legacy MASQUE block (no MASQUE_H2)
    drives both MASQUE variants, matching upstream's compatibility rule."""
    if not isinstance(remote, dict):
        raise ValueError("ips.json root is not an object")
    merged = {name: dict(block) for name, block in BUILTIN.items()}
    used = []
    for name in PROTOCOLS:
        if valid_block(remote.get(name)):
            merged[name] = remote[name]
            used.append(name)
    if "MASQUE_H2" not in used and valid_block(remote.get("MASQUE")):
        merged["MASQUE_H2"] = remote["MASQUE"]
        used.append("MASQUE_H2(=MASQUE)")
    if not used:
        raise ValueError("ips.json has no valid protocol block")
    return merged, used


def fetch_remote(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "xdrive-webdav/warp-endpoints"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def pick_host(seed, protocol, entry):
    """Deterministically pick one host from a CIDR; pass IPs/hostnames through."""
    try:
        network = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return entry.lower()  # hostname, e.g. engage.cloudflareclient.com
    if network.num_addresses == 1:
        return str(network.network_address)
    digest = hashlib.sha256(f"{seed}|{protocol}|{entry}".encode()).digest()
    pick = int.from_bytes(digest[:8], "big")
    if network.version == 4 and network.num_addresses > 2:
        # Exclude network (.0) and broadcast (.255) addresses.
        offset = 1 + pick % (network.num_addresses - 2)
    else:
        # IPv6 ranges are huge; stay in the first 2**32 addresses of the block.
        offset = pick % min(network.num_addresses, 2**32)
    return str(network.network_address + offset)


def expand(pools, seed):
    protocols = {}
    for name in PROTOCOLS:
        block = pools[name]
        entries = [str(e).strip() for e in block["ips"]]
        entries += [str(e).strip() for e in block.get("ipv6s") or []]
        endpoints = []
        for entry in entries:
            host = pick_host(seed, name, entry)
            for port in block["ports"]:
                shown = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                endpoints.append({"host": host, "port": port, "endpoint": shown, "source_entry": entry})
        protocols[name] = {"count": len(endpoints), "endpoints": endpoints}
    return protocols


def build(seed, offline, url, timeout):
    source, note = "builtin", "offline requested"
    pools = {name: dict(block) for name, block in BUILTIN.items()}
    if not offline:
        try:
            pools, used = merge_remote(fetch_remote(url, timeout))
            source, note = "online", f"remote blocks used: {', '.join(used)}"
        except Exception as exc:  # any fetch/parse failure falls back, never fatal
            source, note = "builtin-fallback", f"online fetch failed ({type(exc).__name__}: {exc}); builtin pools used"
    protocols = expand(pools, seed)
    return {
        "source": source,
        "note": note,
        "seed": seed,
        "total": sum(p["count"] for p in protocols.values()),
        "protocols": protocols,
    }


def self_test():
    result = build(seed="self-test", offline=True, url=IPS_URL, timeout=TIMEOUT_SECONDS)
    assert result["source"] == "builtin", result["source"]
    counts = {name: p["count"] for name, p in result["protocols"].items()}
    # IPv4 + IPv6: AmneziaWG (15+2)x4=68, MASQUE (4+4)x7=56, MASQUE_H2 (2+2)x7=28.
    assert counts == {"AmneziaWG": 68, "MASQUE": 56, "MASQUE_H2": 28}, counts
    again = build(seed="self-test", offline=True, url=IPS_URL, timeout=TIMEOUT_SECONDS)
    assert result == again, "same seed must give identical output"
    rotated = build(seed="other-seed", offline=True, url=IPS_URL, timeout=TIMEOUT_SECONDS)
    assert rotated != result, "different seed should rotate CIDR picks"
    for protocol in result["protocols"].values():
        for item in protocol["endpoints"]:
            assert 1 <= item["port"] <= 65535
            host = item["host"]
            if "/" not in item["source_entry"]:
                continue
            network = ipaddress.ip_network(item["source_entry"], strict=False)
            assert ipaddress.ip_address(host) in network, (host, item["source_entry"])
            if network.version == 4:
                assert host not in (str(network.network_address), str(network.broadcast_address))
    # Remote-merge rules, exercised offline with synthetic data.
    merged, used = merge_remote({"MASQUE": BUILTIN["MASQUE"]})
    assert merged["MASQUE_H2"] is merged["MASQUE"] and "MASQUE_H2(=MASQUE)" in used
    merged, _ = merge_remote({
        "AmneziaWG": {"ips": ["not a host!!"], "ports": [2408]},
        "MASQUE": BUILTIN["MASQUE"],
    })
    assert merged["AmneziaWG"]["ips"] == BUILTIN["AmneziaWG"]["ips"], "invalid block must keep builtin"
    try:
        merge_remote({"AmneziaWG": {"ips": ["not a host!!"], "ports": [2408]}})
    except ValueError:
        pass
    else:
        raise AssertionError("no valid block at all must raise so caller falls back to builtin")
    print("warp-endpoints self-test passed: builtin fallback, deterministic seed, merge rules")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", default="default", help="deterministic selection seed; change to rotate endpoints")
    parser.add_argument("--offline", action="store_true", help="skip the online fetch, use builtin pools")
    parser.add_argument("--url", default=IPS_URL, help="ips.json URL (default: CMToolbox/Warp.yaml)")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS, help="fetch timeout seconds (default 3)")
    parser.add_argument("--out", help="write JSON to this path instead of stdout")
    parser.add_argument("--self-test", action="store_true", help="run offline fallback tests and exit")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    result = build(seed=args.seed, offline=args.offline, url=args.url, timeout=args.timeout)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {result['total']} endpoints (source={result['source']}) to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    if result["source"] == "builtin-fallback":
        print(f"warning: {result['note']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
