# Configuration guide

Example configs are placeholder-only. Replace every `YOUR_` value in a local
copy; never commit the filled file.

| Placeholder | Meaning |
|---|---|
| `YOUR_DOMAIN` | Public domain routed through CDN/Caddy to WebDAV |
| `YOUR_UUID` | VLESS user UUID, identical on client and server |
| `YOUR_ENCRYPTION_FROM_XRAY_VLESSENC` | Client encryption from `xray vlessenc` |
| `YOUR_DECRYPTION_FROM_XRAY_VLESSENC` | Server decryption from the same `xray vlessenc` output |
| `YOUR_WEBDAV_USER` / `YOUR_WEBDAV_PASS` | WebDAV Basic-auth credentials |

Key fields:

- `endpoint`: shared XDRIVE store name. Client and server must match.
- `service: "template"`: use the HTTP template backend for WebDAV.
- `maxInnerConns` / `xudpMaxInnerConns`: current multiplex concurrency fields.
  Do not use removed `enabled` or `maxConcurrency` fields.
- `namesRegex`: extracts file names from PROPFIND responses and accepts both
  upper/lowercase DAV namespace prefixes.

Validate templates before deployment:

```bash
python3 scripts/check-configs.py --xray ./xray
python3 scripts/e2e-test.py --xray ./xray
python3 scripts/e2e-test.py --xray ./xray --bytes 1048576
```
