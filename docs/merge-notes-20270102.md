# 合并经验（2027-01-02，脱敏）

## 结论：与 xDrive 同仓
SNI-Tap 无头版、模板套用与部署经验同属抗封锁工具链，与 xdrive-webdav
同仓维护成本最低；SNI-Tap 直接验证本项目静态 ECH 是否真生效。
独立仓库会碎片化，故合并进 `tools/sni-tap-headless/`（上游 MIT，保留 LICENSE）。

## 已合并
- CMToolbox/WARP.yaml：仅端点池 + AmneziaWG/MASQUE 参数，Worker 本体不合
  （注册经第三方代理、admin 反代上游）。
- CMToolbox/SNI-Tap：无头版只绑 127.0.0.1、目标必填、去 GUI 加 CLI，
  核心零外联。验 ECH 外层 SNI 是否为掩护域名。
- Aethersailor 模板：分流规则/策略组结构套用到自建节点，保留 DNS 分流、
  fail-closed、漏网手动默认、全内联不用 proxy-providers 壳子、不用 fake-ip。
- r 佬 Xray 主分支与 Release 同版对齐；db/S3 后端不合（直连数据库端口
  破坏 CDN 隐藏）。

## 部署经验要点
- 优选 IP 必须逐个经用户侧验证才能进轮换，VPS 侧通不证明用户侧通。
- 静态 ECH 写死配置绕开被封的 DoH 引导；外层 SNI 固定值是特征，
  多路径 fallback 不能撤。
- 自建不借机场：链式借道让机场同时关联入口与落地，防关联失效。
- workers.dev 入口国内 DNS 污染+SNI 重置封锁，不可用。
- 家宽池本地补丁：自动监听 + OpenVPN 超时参数，其余与上游一致。
- 任何改动先备份，实测后每对象只留最新一份跑通备份。
