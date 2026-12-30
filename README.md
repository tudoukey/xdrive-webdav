# xdrive-webdav

Xray **XDRIVE** 自建 WebDAV 存储后端方案：客户端与服务端永不直连，双方往共享 WebDAV 文件夹写小文件并轮询对方文件。服务端不开代理端口、不暴露 IP；存储层走 CDN，域名被封换域名续命。

## 原理

XDRIVE 是 Xray 的存储传输（见 [XTLS/Xray-core](https://github.com/XTLS/Xray-core)）。官方主打 Google Drive，template 后端可接任意 HTTP API。本方案用 template 接自建 WebDAV：

```
客户端 (旁路由/手机)                CDN                VPS
  Xray client ──HTTPS──► 域名轮换池 ──► Caddy ──► WebDAV (127.0.0.1)
                                                      ▲
  轮询 GET/PROPFIND                                   │ 本机轮询
                                                      │
                                                 Xray server ──► 目标网站
```

- 上行：客户端把数据切成小文件 PUT 进 WebDAV，服务端轮询取走转发。
- 下行：服务端把响应写成文件，客户端轮询取走。
- 两端只跟存储打交道，流量形态是普通 HTTPS 文件同步。

## 为什么自建 WebDAV

借存储的账算三笔：审查者手里服务商的筹码多重、封域名伤多少自己人、你够不够得着。

| 后端 | 死法 | 续命 |
|---|---|---|
| Google Drive | 大陆直连不了 | 无 |
| OneDrive | 账号被封（微软在中国筹码重）+ Azure 注册绑卡 | 换号 |
| 冷门网盘 (Koofr 等) | 域名被封，零附带伤害 | 换号 |
| **自建 WebDAV+CDN** | **域名被封** | **换域名，几分钟** |

自建版无第三方配额、无封号、无实名；域名轮换池（免费子域名 + 自有域名混搭）把封域名从死法降级成日常维护。代价：没有大站附带伤害护体，防的是被发现，不是封不起。

与官方范例区别：Google Drive 范例借大站、境外场景；Yandex WebDAV 范例是俄区路线。本方案是中国场景的自建形态，template 映射与 Yandex 范例同构（PROPFIND + namesRegex）。

## 实测数字（2026-12-29，1 核 1GB VPS）

- 同机客户端走 WebDAV HTTP：冷启动约 1.0–1.2s，热会话约 0.83s，下载 1MiB 约 1.0–1.3 MB/s。
- 经 CDN 暴露后：冷启动 1.48s，热会话 0.98s，下载约 1.03 MB/s；错密码负对照 401。
- 轮询压测 33.9 次/秒 PROPFIND，WebDAV 占单核 CPU 8%。
- 未核实：ECH 是否真生效（SNI 可能明文）、旁路由真实延迟。

## 适用场景

- 冷备保命：其他路全断时收发消息、刷图文、刷 AI。
- 低频小包：订阅拉取、配置同步。
- 不适合：视频（480p 以下勉强）、游戏、远程桌面。RTT 秒级，吞吐约 1 MB/s。

## 快速开始

服务端（VPS）：

```bash
sudo bash scripts/deploy.sh
```

脚本生成凭据、装 WebDAV + Xray 服务端 systemd 单元、备份只留最新一份。之后把域名指向 VPS 并套 CDN，Caddy 片段见 `caddy/`。

客户端：改 `config/client.json` 占位符（域名、账号密码、UUID、encryption），Xray 版本必须与服务端一致（SACK breaking）。

## 旁路由一键安装

OpenWrt 旁路由换设备一条命令装好整套（Xray 客户端 + LuCI 开关页 + 透明代理绕过）：

```sh
git clone https://github.com/tudoukey/xdrive-webdav && cd xdrive-webdav
sh scripts/install-openwrt.sh
```

脚本幂等可重复跑：检测 xray 二进制、装文件到对应路径、生成 `/etc/xdrive-client.json`（已存在不覆盖；新生成的是占位模板，要填 template host/凭据/UUID/encryption）、chmod 600、服务开机自启、挂 firewall include。装完 LuCI「服务」栏多一项「Xray」开关页（无密码，局域网内可开关），socks 在 10808。xray 版本必须与服务端一致。

绕过原理（与 OpenClash 等透明代理共存，不用互斥切换，也不依赖具体插件）：

- outbound `sockopt.mark=22628`（0x5844，自有标记）+ `domainStrategy: ForceIP`；
- `ip rule add fwmark 0x5844 lookup main priority 100`（v4+v6，持久化脚本 `/etc/xdrive-bypass.sh` 幂等、已存在不重复加）让带标记流量走主路由表，绕过 TUN/透明代理捕获；OpenWrt 22.03+ 的 `fw4` 不再自动执行旧 `fw3` 的 firewall include，改由 `/etc/init.d/xdrive-client` 启动时主动执行；`init.d` 自动探测 xray 路径（`/usr/bin/xray` → `/usr/local/bin/xray` → PATH）；
- DNS 漏点：只打 mark 不够，Go 解析器查域名不带标记，会被透明代理 DNS 劫持拿到假地址，带标记直连假地址就超时，表现为时通时不通。`ForceIP` 让 Xray 内部解析后以 IP 拨号，堵住这个漏点。冷启动首发可能超时，热连正常。
- OpenClash 旁挂：`openwrt/openclash-snippet.yaml` 是可粘贴进 OpenClash 的 `proxies` / `proxy-groups` 片段（`xDrive-冷备` socks5 `127.0.0.1:10808` + fallback 冷备组），socks 默认只监听 `127.0.0.1:10808`，给本机 OpenClash 旁挂最安全。

## Windows（v2rayN）

Windows 端只走 v2rayN 自定义配置导入，模板 `windows/client.json`（socks 入站 `127.0.0.1:10808`，VLESS+XDRIVE template 出站）。

导入步骤：

1. 先填占位符：把 `windows/client.json` 复制一份改名保存，替换全部 `YOUR_` 占位（`YOUR_DOMAIN` 域名、`YOUR_UUID`、`YOUR_ENCRYPTION_FROM_XRAY_VLESSENC` 用服务端 `xray vlessenc` 生成的 encryption、`YOUR_WEBDAV_USER`/`YOUR_WEBDAV_PASS` WebDAV 账号密码）。填好的文件含凭据，不要提交到任何仓库。
2. v2rayN 主界面「服务器」菜单 →「添加自定义配置」，备注随便填，核心选 Xray，浏览选中填好的 JSON 文件保存。
3. 选中该条目设为活动服务器。自定义配置完全按文件运行，v2rayN 的设置功能对它不生效；系统代理要手动指向 `127.0.0.1:10808`（socks），或在配置里改入站端口与 v2rayN 监听端口一致。

内核版本：XDRIVE 需新版 Xray 内核，且客户端与服务端版本必须一致（SACK breaking，服务端实测 26.12.22）。核对方法：v2rayN「检查更新」里看 Xray 内核版本并更新到与服务端一致；或在 v2rayN 目录下对内核可执行文件跑 `xray version`。

mark 说明：Windows 不支持 SO_MARK。实证 Xray-core 源码 `transport/internet/sockopt_windows.go`（HEAD cfae032，2026-12-27）出站 sockopt 处理里根本不读 `Mark` 字段，配置带 mark 也只是被静默忽略、不报错。旁路由那套 mark 绕过是 Linux 专用，Windows 模板已去掉 mark，只保留 `domainStrategy: ForceIP`。

## 自动化

GitHub Actions 全自动，成功静默、失败通知：

1. `upstream.yml`：定时抓 Xray-core 最新 release，下载二进制校验示例配置兼容性，更新兼容矩阵，有新版开 issue。
2. `domains.yml`：每日全自动抓取可用优选域名并优化排名。抓取源：DustinWin/BestCF（优选域名+移动/联通/电信 IP，12 小时更新，第一源）、harys722/free-domains（106 个免费子域名服务清单）、lukemccrea/FreeSubdomains（交叉验证）、LancelotRar/best-cf-domains 与 best-cf-ips、camel52zhang/yxip（备份源）、nurmantg/awesome-free-subdomains、Stackryze Domains，以及 CF 优选数据站 wetest.vip、ipdb.030101.xyz、api.uouin.com 直抓容错；后缀池固定含 dpdns.org、qzz.io、pp.ua、eu.org、duckdns.org、dedyn.io、is-a.dev、js.org、de5.net、us.ci、kdns.fr、devs.li、isroot.in（Freenom 已死不列）。逻辑在 `scripts/fetch-domains.py`：解析去重、格式校验、逐个测延迟+成功率+TLS 握手、评分排名优选置顶、死剔除慢降权，输出 `docs/candidates.txt` 候选池、`docs/domains.md` 排名表、`docs/best-domain.txt` 优选清单（第一名默认取用）。另加自动搜寻：每日用 GitHub Search API 搜 free domain / 优选域名 / cloudflare preferred 等关键词，发现新清单仓库经格式+存活校验后自动纳入候选源，死源自动剔除，全程无人值守。单源挂了跳过不报错，全源挂保留上次清单。探测在 Actions 境外跑，排名只作存活/延迟参考，自己网络实测为准。
3. `build.yml`：配置校验、脚本 lint、打包 tarball artifact（非 Release）。

## 目录

- `config/` 服务端/客户端 Xray JSON 模板（占位符）
- `scripts/` WebDAV 服务、部署、清 store
- `systemd/` 单元文件
- `caddy/` 反代 + no-store 片段
- `docs/` 兼容矩阵、域名清单
- `openwrt/` 旁路由整套：cgi 开关页、LuCI menu/acl/view、procd init、绕过脚本、客户端占位模板
- `windows/` v2rayN 自定义配置导入占位模板

## 域名轮换（被封时）

1. 从域名池取新域名（自有子域名或免费后缀注册，见 `docs/domains.md` 排名，本地实测可达为准）。
2. CDN 隧道/源站绑定新域名，Caddy 站点块换名 reload，WebDAV 与 Xray 服务端不动。
3. 客户端 `config/client.json` 模板 URL 域名同步替换，重启客户端。
4. 实测：无认证请求应 401、带认证 PUT/GET/DELETE 全通、客户端出网 200 后再弃旧域名。

未核实项：ECH 客户端是否启用（SNI 可能明文）、旁路由家宽真实延迟、免费后缀大陆直连（探测在境外）。
