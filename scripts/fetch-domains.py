#!/usr/bin/env python3
"""Fetch candidate domains/IPs from public GitHub lists, probe, score, rank.

Sources (all public, maintained):
  - harys722/free-domains        free subdomain services list
  - lukemccrea/FreeSubdomains    free subdomain services list
  - LancelotRar/best-cf-domains  Cloudflare preferred domains (auto-updated)
  - LancelotRar/best-cf-ips      Cloudflare preferred IPs top50 (auto-updated)

Outputs:
  docs/candidates.txt   deduped candidate pool (host + source)
  docs/domains.md       ranked table, best first
  docs/best-domain.txt  alive hosts ranked, line 1 = default pick

Fetch failure of any source is skipped; if every source fails, previous
outputs are kept untouched and exit code stays 0.
Probing runs from the GitHub Actions runner (outside mainland China):
ranking is a liveness/latency reference, test from your own network.
"""
import concurrent.futures
import datetime
import ipaddress
import os
import re
import statistics
import subprocess
import sys
import urllib.request

BASE_SUFFIXES = ["pages.dev", "workers.dev", "github.io", "eu.org", "pp.ua", "js.org",
                 "dpdns.org", "qzz.io", "duckdns.org", "dedyn.io", "is-a.dev",
                 "de5.net", "us.ci", "kdns.fr"]  # Freenom dead, not listed
SOURCES = [
    # First source: BestCF preferred domains + per-ISP IPs, rebuilt every 12h
    ("BestCF-domain", "https://github.com/DustinWin/BestCF/releases/latest/download/bestcf-domain.txt", "host-port"),
    ("BestCF-cmcc", "https://github.com/DustinWin/BestCF/releases/latest/download/cmcc-ip.txt", "host-port"),
    ("BestCF-cucc", "https://github.com/DustinWin/BestCF/releases/latest/download/cucc-ip.txt", "host-port"),
    ("BestCF-ctcc", "https://github.com/DustinWin/BestCF/releases/latest/download/ctcc-ip.txt", "host-port"),
    ("free-domains", "https://raw.githubusercontent.com/harys722/free-domains/main/README.md", "md-table"),
    ("FreeSubdomains", "https://raw.githubusercontent.com/lukemccrea/FreeSubdomains/main/README.md", "md-table"),
    ("best-cf-domains", "https://raw.githubusercontent.com/LancelotRar/best-cf-domains/main/best-cf-domain.txt", "host-port"),
    ("best-cf-ips", "https://raw.githubusercontent.com/LancelotRar/best-cf-ips/main/best-cf-ip-scanned-top50.txt", "host-port"),
    ("yxip", "https://raw.githubusercontent.com/camel52zhang/yxip/main/ip.txt", "host-port"),
    # CF preferred data sites, direct fetch with fault tolerance
    ("wetest", "https://www.wetest.vip/page/cloudflare/cname.html", "any-host"),
    ("ipdb", "https://ipdb.030101.xyz/bestdomain/", "any-host"),
    ("uouin", "https://api.uouin.com/cloudflare.html", "any-host"),
]
MAX_PROBE = 160
TRIES = 2
HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
SKIP_HOSTS = {"github.com", "raw.githubusercontent.com", "img.shields.io", "www.w3.org"}


def valid_host(h):
    h = h.strip().lower().rstrip(".")
    if h in SKIP_HOSTS or "*" in h:
        return None
    try:
        ipaddress.ip_address(h)
        return h
    except ValueError:
        pass
    return h if HOST_RE.match(h) else None


def parse_md_table(text):
    hosts = []
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells:
            continue
        m = re.search(r"\[([^\]]+)\]", cells[0])
        name = (m.group(1) if m else cells[0]).strip().strip("`*")
        # take first token, drop annotations like "- Temporarily Unavailable"
        name = name.split()[0] if name.split() else ""
        h = valid_host(name)
        if h:
            hosts.append(h)
    return hosts


def parse_host_port(text):
    hosts = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        host = line.split("#")[0].split(":")[0].strip()
        h = valid_host(host)
        if h:
            hosts.append(h)
    return hosts


def parse_any_host(text):
    hosts = []
    for tok in re.findall(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text):
        h = valid_host(tok)
        if h and h.count(".") >= 1:
            hosts.append(h)
    return hosts[:80]


PARSERS = {"md-table": parse_md_table, "host-port": parse_host_port, "any-host": parse_any_host}


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "xdrive-webdav-domains"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def collect(mock=False):
    pool = {}  # host -> source
    for s in BASE_SUFFIXES:
        pool[s] = "builtin"
    ok_sources = 0
    for name, url, kind in SOURCES:
        try:
            text = MOCK_DATA.get(name, "mock.example.com:443\n") if mock else fetch(url)
            hosts = PARSERS[kind](text)
        except Exception as e:  # source down: skip, keep going
            print(f"WARN source {name} failed: {e}", file=sys.stderr)
            continue
        ok_sources += 1
        for h in hosts:
            pool.setdefault(h, name)
        print(f"source {name}: {len(hosts)} hosts")
    return pool, ok_sources


def probe(host):
    totals, tls, ok = [], [], 0
    is_ip = False
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        pass
    for _ in range(TRIES):
        cmd = ["curl", "-sS", "-o", "/dev/null", "-m", "8",
               "-w", "%{http_code} %{time_total} %{time_appconnect}"]
        if is_ip:
            cmd.append("-k")  # cert won't match bare IP; liveness only
        cmd.append(f"https://{host}/")
        r = subprocess.run(cmd, capture_output=True, text=True)
        parts = r.stdout.split()
        if r.returncode == 0 and len(parts) == 3 and parts[0] != "000":
            ok += 1
            totals.append(float(parts[1]) * 1000)
            tls.append(float(parts[2]) * 1000)
    if ok == 0:
        return host, 0.0, None, None
    return host, ok / TRIES, statistics.mean(totals), statistics.mean(tls)


def mock_probe(host):
    seed = sum(host.encode()) % 500
    if "dead" in host:
        return host, 0.0, None, None
    return host, 1.0, 50.0 + seed, 20.0 + seed / 2


MOCK_DATA = {
    "free-domains": "| Domain | About |\n|---|---|\n| [is-a.dev](https://is-a.dev) | x |\n| [eu.org](https://eu.org) | x |\n| [dead.example.com](https://dead.example.com) | x |\n",
    "FreeSubdomains": "| Name | Requirements |\n|---|---|\n| [cluster.ws](https://cluster.ws) | x |\n| [is-a.dev](https://is-a.dev) | dup |\n",
    "best-cf-domains": "shopify.com:443#优选 | shopify.com\nbad_host!:443\ncloudflare.dev:443#优选\n",
    "best-cf-ips": "# 50 best\n104.18.40.132:443#SG\n999.999.1.1:443#bad\n",
}


def main():
    mock = "--mock" in sys.argv
    pool, ok_sources = collect(mock)
    if ok_sources == 0 and not mock:
        print("all sources failed; keeping previous outputs")
        return 0
    hosts = list(pool)[:MAX_PROBE]
    probe_fn = mock_probe if mock else probe
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(probe_fn, hosts))
    rows = []
    for host, rate, avg_ms, tls_ms in results:
        score = rate * 100 - (avg_ms / 20 if avg_ms else 100)
        rows.append((host, pool[host], rate, avg_ms, tls_ms, score))
    rows.sort(key=lambda x: x[5], reverse=True)
    alive = [r for r in rows if r[2] > 0]
    today = datetime.date.today().isoformat()
    os.makedirs("docs", exist_ok=True)
    with open("docs/candidates.txt", "w") as f:
        f.write(f"# candidate pool {today}, {len(pool)} hosts, sources: "
                + ", ".join(n for n, _, _ in SOURCES) + ", builtin\n")
        for h in sorted(pool):
            f.write(f"{h}\t{pool[h]}\n")
    with open("docs/domains.md", "w") as f:
        f.write("# Preferred domain ranking (auto-fetched, auto-optimized)\n\n")
        f.write("Auto-updated daily by domains.yml: candidates fetched from public "
                "GitHub lists (BestCF, free-domains, FreeSubdomains, best-cf-domains, "
                "best-cf-ips, yxip) and CF data sites (wetest, ipdb, uouin) plus builtin suffixes, deduped, probed for latency + "
                "success rate + TLS handshake, scored and ranked best first. Dead "
                "hosts are dropped from the recommended list, slow ones down-weighted. "
                "Probing runs outside mainland China; suffix/host alive != reachable "
                "from your network, test locally before use.\n\n")
        f.write(f"Best: **{alive[0][0]}**\n\n" if alive else "Best: none alive\n\n")
        f.write("| rank | host | source | success | avg latency | avg TLS | score | checked |\n")
        f.write("|---|---|---|---|---|---|---|---|\n")
        for i, (host, src, rate, avg_ms, tls_ms, score) in enumerate(rows, 1):
            lat = f"{avg_ms:.0f} ms" if avg_ms else "-"
            tls = f"{tls_ms:.0f} ms" if tls_ms else "-"
            f.write(f"| {i} | {host} | {src} | {rate:.0%} | {lat} | {tls} | {score:.1f} | {today} |\n")
    with open("docs/best-domain.txt", "w") as f:
        for host, *_ in alive:
            f.write(host + "\n")
    print(f"pool={len(pool)} probed={len(hosts)} alive={len(alive)} "
          f"best={alive[0][0] if alive else 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
