#!/usr/bin/env python3
"""Validate upstream WARP pools and merge them into the repo endpoint list.

Pipeline use (.github/workflows/warp-upstream.yml): the workflow downloads
CMToolbox/Warp.yaml's public admin/ips.json, this script validates it
strictly (protocol blocks, CIDR entries, per-protocol port whitelist),
expands it with scripts/warp-endpoints.py, then merges the generated
endpoints into the existing docs/warp-endpoints.json:

- existing entries come first and win every conflict (user rules first);
- upstream entries are appended only when new;
- duplicates are dropped by fingerprint = protocol + server(host) + port +
  key parameters (any extra entry fields, e.g. reserved/mtu; `endpoint` is
  derived from host:port and `source_entry` is provenance, so neither is a
  key parameter -- the same endpoint arriving via a different CIDR is a
  duplicate and the existing provenance is kept).

Any validation failure exits non-zero before anything is written, so the
workflow fails and publishes nothing. The output file carries no timestamp
or run-varying stats, so an unchanged upstream yields a byte-identical
file and the workflow makes no commit. Pure standard library, no secrets.

Usage:
  python3 scripts/merge-warp-endpoints.py \
      --upstream /tmp/ips.json \
      --existing docs/warp-endpoints.json \
      --out docs/warp-endpoints.json \
      --summary "$GITHUB_STEP_SUMMARY"
  python3 scripts/merge-warp-endpoints.py --self-test   # offline tests
"""
import argparse
import importlib.util
import ipaddress
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOCOLS = ("AmneziaWG", "MASQUE", "MASQUE_H2")
# Port whitelist per protocol, mirroring the builtin pools. An upstream
# port outside this list fails validation (fail-closed: nothing is
# published) until a human reviews and extends the whitelist.
PORT_WHITELIST = {
    "AmneziaWG": {2408, 500, 1701, 4500},
    "MASQUE": {443, 500, 1701, 4500, 4443, 8443, 8095},
    "MASQUE_H2": {443, 500, 1701, 4500, 4443, 8443, 8095},
}
HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
MAX_ENTRIES_PER_BLOCK = 128
MAX_PORTS_PER_BLOCK = 16
MAX_ENDPOINTS = 4096


class ValidationError(ValueError):
    pass


def load_warp_endpoints():
    spec = importlib.util.spec_from_file_location(
        "warp_endpoints", ROOT / "scripts" / "warp-endpoints.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_public_network(entry, where):
    try:
        network = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        raise ValidationError(f"{where}: not an IP/CIDR entry: {entry!r}")
    # Reject absurdly broad pools and non-public ranges; WARP endpoints
    # are public Cloudflare addresses.
    min_prefix = 16 if network.version == 4 else 32
    if network.prefixlen < min_prefix:
        raise ValidationError(f"{where}: CIDR too broad: {entry!r}")
    for addr in (network.network_address, network.broadcast_address):
        if (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_multicast or addr.is_reserved or addr.is_unspecified):
            raise ValidationError(f"{where}: non-public address in {entry!r}")
    return network


def validate_upstream(data):
    """Strict structural check of ips.json; returns the validated dict."""
    if not isinstance(data, dict) or not data:
        raise ValidationError("upstream ips.json root is not a non-empty object")
    unknown = set(data) - set(PROTOCOLS)
    if unknown:
        raise ValidationError(f"upstream has unknown protocol blocks: {sorted(unknown)}")
    # MASQUE_H2 may be absent (legacy upstream: MASQUE drives both);
    # AmneziaWG and MASQUE must be present and valid, no silent fallback.
    for name in ("AmneziaWG", "MASQUE"):
        if name not in data:
            raise ValidationError(f"upstream is missing required block {name}")
    for name, block in data.items():
        where = f"upstream.{name}"
        if not isinstance(block, dict):
            raise ValidationError(f"{where}: block is not an object")
        unknown_keys = set(block) - {"ips", "ipv6s", "ports"}
        if unknown_keys:
            raise ValidationError(f"{where}: unknown keys {sorted(unknown_keys)}")
        ips, ports = block.get("ips"), block.get("ports")
        ipv6s = block.get("ipv6s") or []
        if not isinstance(ips, list) or not ips or len(ips) > MAX_ENTRIES_PER_BLOCK:
            raise ValidationError(f"{where}.ips: must be a list of 1..{MAX_ENTRIES_PER_BLOCK}")
        if not isinstance(ipv6s, list) or len(ipv6s) > MAX_ENTRIES_PER_BLOCK:
            raise ValidationError(f"{where}.ipv6s: must be a list of at most {MAX_ENTRIES_PER_BLOCK}")
        if not isinstance(ports, list) or not ports or len(ports) > MAX_PORTS_PER_BLOCK:
            raise ValidationError(f"{where}.ports: must be a list of 1..{MAX_PORTS_PER_BLOCK}")
        if len(set(ports)) != len(ports):
            raise ValidationError(f"{where}.ports: duplicate ports")
        for port in ports:
            if not isinstance(port, int) or isinstance(port, bool):
                raise ValidationError(f"{where}.ports: non-integer port {port!r}")
            if port not in PORT_WHITELIST[name]:
                raise ValidationError(
                    f"{where}.ports: port {port} not in whitelist "
                    f"{sorted(PORT_WHITELIST[name])}")
        for entry in list(ips) + list(ipv6s):
            if not isinstance(entry, str) or not entry.strip():
                raise ValidationError(f"{where}: non-string pool entry {entry!r}")
            check_public_network(entry.strip(), where)
    return data


def format_endpoint(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def validate_entry(name, entry, where):
    if not isinstance(entry, dict):
        raise ValidationError(f"{where}: endpoint entry is not an object")
    host, port = entry.get("host"), entry.get("port")
    if not isinstance(host, str) or not host.strip():
        raise ValidationError(f"{where}: missing host")
    host = host.strip().lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not HOST_RE.match(host):
            raise ValidationError(f"{where}: host is not an IP or hostname: {host!r}")
    if not isinstance(port, int) or isinstance(port, bool):
        raise ValidationError(f"{where}: non-integer port {port!r}")
    if port not in PORT_WHITELIST[name]:
        raise ValidationError(f"{where}: port {port} not in {name} whitelist")
    if entry.get("endpoint") != format_endpoint(host, port):
        raise ValidationError(f"{where}: endpoint does not match host:port")
    if "source_entry" in entry and not isinstance(entry["source_entry"], str):
        raise ValidationError(f"{where}: source_entry is not a string")


def validate_endpoint_doc(doc, where):
    """Validate a docs/warp-endpoints.json-shaped document; return protocols."""
    if not isinstance(doc, dict) or not isinstance(doc.get("protocols"), dict):
        raise ValidationError(f"{where}: missing protocols object")
    unknown = set(doc["protocols"]) - set(PROTOCOLS)
    if unknown:
        raise ValidationError(f"{where}: unknown protocols {sorted(unknown)}")
    total = 0
    for name, block in doc["protocols"].items():
        if not isinstance(block, dict) or not isinstance(block.get("endpoints"), list):
            raise ValidationError(f"{where}.{name}: missing endpoints list")
        endpoints = block["endpoints"]
        if "count" in block and block["count"] != len(endpoints):
            raise ValidationError(f"{where}.{name}: count does not match endpoints")
        for i, entry in enumerate(endpoints):
            validate_entry(name, entry, f"{where}.{name}[{i}]")
        total += len(endpoints)
    if total > MAX_ENDPOINTS:
        raise ValidationError(f"{where}: too many endpoints ({total})")
    if "total" in doc and doc["total"] != total:
        raise ValidationError(f"{where}: total does not match endpoints")
    return doc["protocols"]


def fingerprint(name, entry):
    """protocol + server + port + key parameters (extra fields)."""
    extras = tuple(sorted(
        (key, json.dumps(value, ensure_ascii=False, sort_keys=True))
        for key, value in entry.items()
        if key not in ("host", "port", "endpoint", "source_entry")))
    return (name, entry["host"].strip().lower(), entry["port"], extras)


def merge_protocols(existing, upstream):
    """Existing first (wins conflicts), upstream new appended, deduped.

    Returns (merged_protocols, stats). Inputs are protocol -> endpoints
    list mappings; missing protocols are treated as empty.
    """
    merged, seen = {}, set()
    stats = {"existing_input": 0, "upstream_input": 0, "upstream_new": 0}
    for name in PROTOCOLS:
        kept = []
        for origin, entries in (("existing", existing.get(name, [])),
                                ("upstream", upstream.get(name, []))):
            for entry in entries:
                stats[f"{origin}_input"] += 1
                fp = fingerprint(name, entry)
                if fp in seen:
                    continue
                seen.add(fp)
                kept.append(entry)
                if origin == "upstream":
                    stats["upstream_new"] += 1
        merged[name] = kept
    stats["input"] = stats["existing_input"] + stats["upstream_input"]
    stats["output"] = sum(len(v) for v in merged.values())
    stats["duplicates_removed"] = stats["input"] - stats["output"]
    return merged, stats


def build_output(merged, seed):
    protocols = {name: {"count": len(merged[name]), "endpoints": merged[name]}
                 for name in PROTOCOLS}
    return {
        "source": "merged-upstream",
        "note": "existing entries take priority; upstream additions appended "
                "after fingerprint dedupe (protocol+host+port+key parameters)",
        "seed": seed,
        "total": sum(p["count"] for p in protocols.values()),
        "protocols": protocols,
    }


def stats_lines(stats):
    return [
        f"existing_input={stats['existing_input']}",
        f"upstream_input={stats['upstream_input']}",
        f"input={stats['input']}",
        f"output={stats['output']}",
        f"duplicates_removed={stats['duplicates_removed']}",
        f"upstream_new={stats['upstream_new']}",
    ]


def write_summary(path, stats):
    rows = "\n".join(
        f"| {key} | {stats[key]} |"
        for key in ("existing_input", "upstream_input", "input", "output",
                    "duplicates_removed", "upstream_new"))
    text = ("## WARP endpoint merge\n\n"
            "| metric | count |\n| --- | ---: |\n" + rows + "\n\n"
            "Existing entries win conflicts; upstream additions are "
            "appended after fingerprint dedupe "
            "(protocol+host+port+key parameters).\n")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def atomic_write_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def run_merge(upstream_path, existing_path, out_path, seed, summary_path):
    with open(upstream_path, encoding="utf-8") as fh:
        upstream_raw = json.load(fh)
    validate_upstream(upstream_raw)

    warp = load_warp_endpoints()
    pools, _used = warp.merge_remote(upstream_raw)
    expanded = warp.expand(pools, seed)
    upstream = {name: expanded[name]["endpoints"] for name in PROTOCOLS}
    for name in PROTOCOLS:
        for i, entry in enumerate(upstream[name]):
            validate_entry(name, entry, f"generated.{name}[{i}]")

    existing = {}
    if existing_path and Path(existing_path).exists():
        with open(existing_path, encoding="utf-8") as fh:
            existing_doc = json.load(fh)
        blocks = validate_endpoint_doc(existing_doc, "existing")
        existing = {name: blocks.get(name, {}).get("endpoints", [])
                    for name in PROTOCOLS}

    merged, stats = merge_protocols(existing, upstream)
    if stats["output"] == 0:
        raise ValidationError("merged endpoint list is empty; refusing to publish")
    doc = build_output(merged, seed)
    validate_endpoint_doc(doc, "merged")  # final gate before writing
    fps = [fingerprint(name, e) for name in PROTOCOLS for e in merged[name]]
    if len(set(fps)) != len(fps):
        raise ValidationError("merged list still contains duplicate fingerprints")

    atomic_write_json(out_path, doc)
    print("warp merge counts: " + " ".join(stats_lines(stats)))
    if summary_path:
        write_summary(summary_path, stats)
    return stats


def ep(host, port, source, **extra):
    entry = {"host": host, "port": port,
             "endpoint": format_endpoint(host, port), "source_entry": source}
    entry.update(extra)
    return entry


def self_test():
    # Merge/dedupe: existing wins conflicts, upstream new appended,
    # duplicates within upstream dropped, key parameters distinguish.
    existing = {"AmneziaWG": [
        ep("192.0.2.1", 2408, "192.0.2.0/24"),
        ep("192.0.2.2", 500, "192.0.2.0/24", reserved=[0, 0, 0]),
    ]}
    upstream = {"AmneziaWG": [
        ep("192.0.2.1", 2408, "other-cidr"),          # conflict: existing wins
        ep("192.0.2.2", 500, "192.0.2.0/24", reserved=[0, 0, 0]),  # exact dup
        ep("192.0.2.2", 500, "192.0.2.0/24", reserved=[1, 2, 3]),  # new params
        ep("192.0.2.3", 1701, "192.0.2.0/24"),        # new
        ep("192.0.2.3", 1701, "192.0.2.0/24"),        # dup within upstream
    ], "MASQUE": [ep("198.51.100.1", 443, "198.51.100.1")]}
    merged, stats = merge_protocols(existing, upstream)
    assert stats == {"existing_input": 2, "upstream_input": 6, "input": 8,
                     "output": 5, "duplicates_removed": 3, "upstream_new": 3}, stats
    kept = merged["AmneziaWG"]
    assert kept[0]["source_entry"] == "192.0.2.0/24", "existing provenance must win"
    assert [e["host"] for e in kept] == ["192.0.2.1", "192.0.2.2", "192.0.2.2", "192.0.2.3"]
    assert kept[2]["reserved"] == [1, 2, 3]
    # Idempotence: merging the result with the same upstream adds nothing.
    again, stats2 = merge_protocols(merged, upstream)
    assert again == merged and stats2["upstream_new"] == 0, stats2
    assert stats2["duplicates_removed"] == stats2["upstream_input"], stats2

    # Upstream validation: whitelist, CIDR, structure, fail-closed.
    warp = load_warp_endpoints()
    validate_upstream(warp.BUILTIN)
    legacy = {k: v for k, v in warp.BUILTIN.items() if k != "MASQUE_H2"}
    validate_upstream(legacy)  # H2 optional, driven by MASQUE
    bad_cases = [
        {"AmneziaWG": {"ips": ["8.6.112.0/24"], "ports": [53]},
         "MASQUE": warp.BUILTIN["MASQUE"]},                       # port not whitelisted
        {"AmneziaWG": {"ips": ["not-a-cidr"], "ports": [2408]},
         "MASQUE": warp.BUILTIN["MASQUE"]},                       # bad CIDR
        {"AmneziaWG": {"ips": ["10.0.0.0/24"], "ports": [2408]},
         "MASQUE": warp.BUILTIN["MASQUE"]},                       # private range
        {"AmneziaWG": {"ips": ["0.0.0.0/0"], "ports": [2408]},
         "MASQUE": warp.BUILTIN["MASQUE"]},                       # too broad
        {"MASQUE": warp.BUILTIN["MASQUE"]},                       # missing block
        {**warp.BUILTIN, "BOGUS": {"ips": ["8.6.112.0/24"], "ports": [443]}},
        {"AmneziaWG": {"ips": ["8.6.112.0/24"], "ports": [2408, 2408]},
         "MASQUE": warp.BUILTIN["MASQUE"]},                       # duplicate ports
    ]
    for bad in bad_cases:
        try:
            validate_upstream(bad)
        except ValidationError:
            continue
        raise AssertionError(f"invalid upstream accepted: {bad!r}")

    # End-to-end offline: builtin pools as upstream, merged twice.
    with tempfile.TemporaryDirectory() as tmp:
        upstream_path = Path(tmp) / "ips.json"
        upstream_path.write_text(json.dumps(warp.BUILTIN), encoding="utf-8")
        out_path = Path(tmp) / "warp-endpoints.json"
        first = run_merge(upstream_path, out_path, out_path, "default", None)
        assert first["existing_input"] == 0 and first["output"] == 152, first
        before = out_path.read_bytes()
        second = run_merge(upstream_path, out_path, out_path, "default", None)
        assert second["upstream_new"] == 0 and second["output"] == 152, second
        assert second["duplicates_removed"] == 152, second
        assert out_path.read_bytes() == before, "unchanged upstream must be byte-identical"
    print("merge-warp-endpoints self-test passed: dedupe counts, existing "
          "priority, upstream validation, idempotent output")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--upstream", help="path to downloaded upstream ips.json")
    parser.add_argument("--existing", default=str(ROOT / "docs" / "warp-endpoints.json"),
                        help="existing endpoint list to merge into")
    parser.add_argument("--out", default=str(ROOT / "docs" / "warp-endpoints.json"),
                        help="merged endpoint list to write")
    parser.add_argument("--seed", default="default",
                        help="deterministic selection seed (must stay stable "
                             "across runs or every run looks like a change)")
    parser.add_argument("--summary", help="append counts to this file "
                                          "(e.g. $GITHUB_STEP_SUMMARY)")
    parser.add_argument("--self-test", action="store_true",
                        help="run offline tests and exit")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if not args.upstream:
        parser.error("--upstream is required unless --self-test")
    try:
        run_merge(args.upstream, args.existing, args.out, args.seed, args.summary)
    except (ValidationError, ValueError, OSError) as exc:
        print(f"merge-warp-endpoints: FAILED, nothing published: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
