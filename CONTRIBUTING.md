# Contributing

- Keep example configs placeholder-only; never commit filled configs,
  credentials, private domains, VPS addresses, UUIDs, or encryption material.
- Prefer Xray-core main for compatibility work and record version/commit.
- Run before opening a PR:

```bash
python3 scripts/check-configs.py
python3 scripts/test-webdav.py
bash -n scripts/deploy.sh scripts/clean-store.sh scripts/rollback.sh
```

- Deployment-affecting changes must describe backup, health-check, and
  rollback behavior.
