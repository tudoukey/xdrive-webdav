# XDRIVE tuning notes

Templates intentionally keep most XDRIVE parameters at upstream defaults.
Only `eagerWindowMs=2000` and `sessionTtlSeconds=300` are explicit, matching
current defaults, so upstream improvements are not frozen accidentally.

When tuning, change one parameter at a time and record Xray version/commit,
RTT, throughput, WebDAV request count, and failure rate.

| Parameter | Current/default | Test range | Main trade-off |
|---|---:|---:|---|
| `maxInnerConns` | 8 | 8 / 32 / 128 | More streams vs polling and store pressure |
| `segmentBytes` | 512 KiB | 128 KiB / 512 KiB / 1 MiB | Latency vs request count |
| `flushIntervalMs` | 20 ms | 10 / 20 / 50 ms | Small-packet latency vs PUT count |
| `pollIntervalMs` | 50 ms | 25 / 50 / 100 ms | Responsiveness vs PROPFIND load |
| `maxPollIntervalMs` | 500 ms | 250 / 500 / 1000 ms | Idle load vs cold-start delay |
| `concurrency` | 8 | 4 / 8 / 16 | Parallel transfer vs WebDAV contention |
| `holeTimeoutMs` | 30000 ms | 10000 / 30000 / 60000 ms | Recovery speed vs false resets |

Do not raise concurrency and inner connections together without watching
WebDAV 429/507 responses, CPU, memory, and store growth on the VPS.
