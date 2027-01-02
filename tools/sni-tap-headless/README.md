# SNI-Tap 无头版（验 ECH）

上游 [CMToolbox/SNI-Tap](https://github.com/CMToolbox/SNI-Tap)（MIT）核心 vendoring，
改动：监听只绑 127.0.0.1、默认目标清空必填、去掉 GUI 加 CLI。
审计：核心零外联（仅转发到指定目标）、无遥测、无凭据；QUIC 嗅探需 cryptography，缺失降级。

用法（VPS/旁路由 Python 3.10+）：
`python3 snitap_headless.py --target <入口IP> --port 1234`
客户端连 127.0.0.1:1234，看 `ech=CONFIRMED/grease?/no`。
注意：旁路由上用时把节点 server 临时指 127.0.0.1:1234 再测，测完改回；
不要绑通配地址对外转发。
