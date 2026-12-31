# Security

- Never commit filled configs, credentials, UUIDs, encryption/decryption
  values, private domains, or VPS addresses.
- Keep example configs placeholder-only; CI rejects real-looking UUIDs and
  stale XDRIVE/multiplex fields.
- Run WebDAV and Xray as the dedicated unprivileged `xdrive` user.
- Keep the WebDAV backend bound to loopback behind Caddy/CDN, with caching
  disabled for `/dav/*` and Authorization headers excluded from logs.
- Rotate WebDAV credentials and VLESS encryption material if a filled config
  is exposed.

Report vulnerabilities privately to the repository owner instead of opening
a public issue with exploit details or credentials.
