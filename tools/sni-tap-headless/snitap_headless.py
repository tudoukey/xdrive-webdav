#!/usr/bin/env python3
"""SNI-Tap 无头版：本地转发 + TLS/QUIC 嗅探，验 ECH 是否真生效。

上游：CMToolbox/SNI-Tap (MIT, 见 LICENSE)，核心模块原样 vendoring，
仅改两处：监听只绑 127.0.0.1、默认目标清空（必填）。
用法：python3 snitap_headless.py --target <入口IP或域名> [--port 1234] [--target-port 443] [--seconds N]
然后让客户端连 127.0.0.1:<port>（如 curl --connect-to 或节点 server 改指本地），
看输出：ech=CONFIRMED 表示外层 SNI=掩护域名且带 ECH 扩展（真 ECH 发起）；
ech=grease? 表示只有扩展、外层是真实域名（GREASE/未生效）；ech=no 明文 SNI。
QUIC 嗅探需 cryptography，缺失自动降级只报传输层。
"""
import argparse, queue, sys, time
from snitap.config import AppConfig
from snitap.events import StackEvent, StateEvent, NoticeEvent
from snitap.worker import Worker

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, help="转发目标入口 IP/域名")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--target-port", type=int, default=443)
    ap.add_argument("--seconds", type=float, default=0, help="运行秒数，0=直到 Ctrl-C")
    a = ap.parse_args()
    w = Worker()
    w.start(AppConfig(listen_port=a.port, target_host=a.target, target_port=a.target_port))
    deadline = time.time() + a.seconds if a.seconds else None
    try:
        while deadline is None or time.time() < deadline:
            try:
                ev = w.events.get(timeout=0.5)
            except queue.Empty:
                continue
            if isinstance(ev, StackEvent):
                s = ev.stack
                ech = "CONFIRMED" if s.ech else ("grease?" if s.ech_ext else "no")
                print(f"{ev.ts} sni={s.sni} transport={s.transport} tls={s.tls_version} alpn={s.alpn} ech={ech}", flush=True)
            elif isinstance(ev, (StateEvent, NoticeEvent)):
                print(f"[{ev.__class__.__name__}] {getattr(ev,'state','')} {ev.message}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        w.stop()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
