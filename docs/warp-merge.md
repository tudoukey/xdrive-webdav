# WARP 合并说明（CMToolbox/Warp.yaml 有用部分）

把上游 WARP 订阅生成器里与本项目相关的三件东西搬进项目源头，其余剥离。
原则不变：WebDAV + CDN + 域名轮换是主线，WARP 只是出口/前置的补充；
全链路 fail-closed，节点全失效时不直连、不泄漏真实 IP。

## 合并了什么

1. **端点池**（`scripts/warp-endpoints.py`）
   - AmneziaWG / MASQUE(H3) / MASQUE_H2 三个协议块的公开端点池：
     CIDR 网段 + 端口组（AmneziaWG 15 个 IPv4 CIDR × 4 端口，
     MASQUE 4 个 IP × 7 端口，MASQUE_H2 2 个 CIDR × 7 端口，另含 IPv6 池）。
   - CIDR 内确定性选址：以 `--seed` 哈希在网段内选 1 个主机地址
     （排除 IPv4 网络/广播地址），同 seed 输出不变，换 seed 即轮换端点。
     上游是每次随机选；这里改确定性是为了可复现、可审计、可回滚。
   - 在线更新 + 回退：每次运行先拉上游公开的 `admin/ips.json`
     （3 秒超时），合法协议块按 key 覆盖内置同名块，缺失/非法块保留内置；
     只有旧键 `MASQUE` 时同时驱动 H2/H3（与上游兼容规则一致）。
     拉取或解析任何失败都回退内置池并在 stderr 告警，退出码仍为 0。
   - 纯标准库、无凭据：不读、不发、不打印任何密钥/Token，
     输出只是公开端点的 `host:port` 清单（stdout 或 `--out`）。
   - `--self-test` 离线验证回退、确定性与合并规则，不联网。

2. **dialer-proxy 两跳落地**（`config/client-warp.json`）
   - 基于 `config/client.json` 的客户端模板：XDRIVE 出站的
     `streamSettings.sockopt.dialerProxy` 指向新增的 `warp-out`
     WireGuard 出站，即 XDRIVE 的底层连接先经 WARP 隧道再到
     WebDAV/CDN（域名轮换占位 `YOUR_DOMAIN` 原样保留）。
   - WARP 凭据全是占位符：`YOUR_WARP_SECRET_KEY`、
     `YOUR_WARP_LOCAL_ADDRESS`（如 `172.16.0.2/32` 形态）、
     `YOUR_WARP_PEER_PUBLIC_KEY`、`YOUR_WARP_ENDPOINT`
     （`host:port`，从端点脚本输出里选）。
     `reserved` 默认 `[0,0,0]`，注册信息给了 reserved 三元组就替换。
   - 路由只加一条 `tcp,udp → xdrive-out`，另有 `blackhole` 兜底出站；
     没有任何 DIRECT 规则。WARP 或 XDRIVE 任一跳失效即断，
     不会降级直连（fail-closed）。
   - 未核实：XDRIVE template 的 HTTPS PUT/GET/PROPFIND 是否 honor
     `sockopt.dialerProxy`，需真机填占位后实测（看 WebDAV 侧来源 IP
     是否变为 WARP 出口）。在实测通过前，本模板是待验证形态；
     已验证的两跳是服务端那条（见下）。

3. **服务端 WARP 出口的端点轮换用法**（现网已配，本文只补轮换流程）
   - 现网形态：服务端 AI 域名 → `freedom(dialerProxy)` → WireGuard
     WARP 出站两跳，AI 流量以 WARP 出口落地。本项目不改这条链路，
     只给它的 peer endpoint 提供可轮换的候选池。
   - 轮换步骤（先备份、校验、再重启，任一步失败即回滚）：
     1. `python3 scripts/warp-endpoints.py --seed <日期或批次> --out /tmp/warp-endpoints.json`
        从 `protocols.AmneziaWG.endpoints` 选一个 `endpoint`
        （WireGuard 出站用 AmneziaWG 池；MASQUE 池是给 mihomo 的
        masque 出站用的，Xray WireGuard 出站不要混用）。
     2. 备份现网 `server.json`（只留最新一份跑通备份的规矩不变）。
     3. 只改 WireGuard 出站 `peers[0].endpoint` 为新端点，
        密钥、地址、reserved、路由一概不动。
     4. `xray run -test -config <server.json>` 校验通过后重启服务。
     5. 实测 AI 域名出口确为 WARP、非 AI 流量不受影响、断联不复现；
        不通就换同批清单下一个端点，或恢复备份重启。
   - 端点被封/超时时换 seed 重跑脚本即得新一批，不需要改代码。

## 没合并什么（及原因）

- **DIRECT / MATCH / 国内直连分流**：与本项目 fail-closed 冲突
  （漏网与节点全失效绝不直连泄漏真实 IP），全部剥离。
  本项目路由只有「进 XDRIVE」与 blackhole 两种结局。
  漏网之鱼为手动 select 且默认手动，节点全失效时 fail-closed，
  绝不直连兜底（流水线对这条声明与模板做 grep 断言，见下）。
- **订阅生成器本体（Worker / KV / 注册 API / 管理后台）**：
  那是把 WARP 凭证注册、存 KV、生成 mihomo YAML/小火箭订阅的
  Cloudflare Worker 部署形态。本项目是 Xray JSON 模板 + 自建
  WebDAV，不需要订阅生成层；且 Worker 部署需要 Cloudflare 账号授权，
  当前小号未授权（见下卡点），搬进来也跑不起来。
- **MASQUE 出站本身**：mihomo 的 `masque`（H2 TCP / H3 QUIC）出站
  Xray 没有对应实现，无法进 Xray JSON 模板。只保留其端点池数据
  （脚本照常输出，供将来 mihomo 侧或旁路由使用），不假装已落地。
- **AmneziaWG 混淆参数**（`amnezia-wg-option` 的 jc/jmin/jmax 等）：
  同样是 mihomo 侧字段，Xray WireGuard 出站不认。端点池与端口
  通用，混淆层不搬；真需要抗封混淆时在 mihomo 侧单独做。
- **随机 SNI、IPv6 按请求来源追加、落地节点池（OpenRung/VPN Gate 等）**：
  与 WebDAV 存储传输无关，不搬。IPv6 端点池本身保留在脚本输出里。

## 与 WebDAV + CDN + 域名轮换的结合点

- **域名轮换管「够得着存储」**：`YOUR_DOMAIN` 池被封换域名，
  WebDAV 与 Xray 服务端不动；WARP 不参与这一层。
- **WARP 管「从哪出去 / 从哪进来」**：服务端 AI 出口走 WARP
  （已落地）；客户端模板可选让 XDRIVE 底层连接先过 WARP，
  使 CDN/WebDAV 侧看到的是 WARP 出口而非客户端真实 IP（待实测）。
- **端点轮换与域名轮换同构**：都是「候选池 + 确定性/排名选一个 +
  失效换下一个 + 备份回滚」。域名侧是 `scripts/fetch-domains.py`，
  WARP 侧是 `scripts/warp-endpoints.py`，互不依赖、各自回退
  （域名全源挂保留上次清单；WARP 拉取失败回退内置池）。
- 两层都不引入直连兜底：域名全死或 WARP 全死时链路断开，
  不降级、不泄漏。

## 全自动流水线（GitHub Actions）

`.github/workflows/warp-upstream.yml` 每日（UTC）+ 手动触发全自动运行，
无需人工拉取或合并：

1. 拉上游 `CMToolbox/Warp.yaml` 的 `admin/ips.json`（raw，超时+重试）。
2. 严格校验结构：协议块齐全（`MASQUE_H2` 可缺省，由 `MASQUE` 驱动）、
   池条目须为公网 IP/CIDR、端口须在各协议白名单内；任一不合规即
   job 失败、什么都不发布（失败不发布）。
3. 用 `scripts/warp-endpoints.py` 的确定性选址展开端点，再由
   `scripts/merge-warp-endpoints.py` 与仓库现有清单
   `docs/warp-endpoints.json` 合并去重：指纹为
   协议+server+port+关键参数，现有条目优先（冲突保留现有），
   上游新增追加；输入/输出/删除重复数写入日志与 Step Summary。
4. 校验合并结果 JSON 合法、`config/client-warp.json` 占位符齐全、
   fail-closed/漏网默认手动声明在位，且模板与清单中不得出现
   DIRECT 兜底；任一失败 job 失败、不提交。
5. 清单有变化才由 `github-actions[bot]` 自动 commit+push（只提交
   `docs/warp-endpoints.json`），无变化不提交。权限最小化：仅
   `contents: write` 用于自动提交，无任何秘密，只用
   `actions/checkout` 一个官方 action。

清单是累积合并的：上游下线的端点不会被自动删除（现有优先），
需要人工清理时直接编辑 `docs/warp-endpoints.json` 即可，
下次流水线会保留人工结果并只追加上游新增。

## 卡点

- **Cloudflare 小号未授权**：MASQUE 凭证注册、Worker 部署、
  KV 存凭证这条上游完整形态需要 Cloudflare 账号授权，当前未授权，
  故只合并端点池与两跳结构，不部署 Worker、不注册新凭证。
  现有 WARP 凭证（服务端现网在用的）不受影响。
- **客户端两跳待真机实测**：`client-warp.json` 填真实占位后，
  需验证 template HTTPS 是否真走 `dialerProxy`、延迟是否可接受
  （XDRIVE 本就是秒级 RTT，再叠一跳只适合冷备/低频小包）。
- **MASQUE 落地需 mihomo 侧**：若将来要在旁路由用 MASQUE H2/H3，
  用脚本输出的 MASQUE/MASQUE_H2 端点池在 mihomo 配置里建出站，
  并同样剥离 DIRECT/MATCH、保持 fail-closed。
