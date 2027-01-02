# Xray-core compatibility

The upstream workflow prioritises the Xray-core **main** branch. It builds
main from source, strictly validates every example config, and runs a local
WebDAV end-to-end test before recording the main row.

| Source | Xray-core | Commit | Config + E2E | Date |
|---|---|---|---|---|
| release | v26.12.22 | cb0b20e | passed | 2026-12-30 |

PROPFIND responses keep the lowercase `d:` DAV prefix so existing XDRIVE
clients whose `namesRegex` only matches `<d:href>` continue to work; new
templates accept both cases with `[Dd]`.
| main | v26.12.31 | b1ed35bdafa1 | passed | 2027-01-02 |
