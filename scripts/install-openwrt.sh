#!/bin/sh
# 旁路由一键安装 Xray(XDRIVE 客户端)：LuCI 开关页 + procd 服务 + 透明代理绕过。
# 用法：在仓库根目录执行 sh scripts/install-openwrt.sh（幂等，可重复跑）。
set -e

# 定位仓库根目录（脚本在 scripts/ 下，或直接在根目录跑）
ROOT="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
[ -d "$ROOT/openwrt" ] || ROOT="$(pwd)"
SRC="$ROOT/openwrt"
[ -d "$SRC" ] || { echo "找不到 openwrt/ 目录，请在仓库根目录运行"; exit 1; }

# 1) 检测 xray 二进制
if [ -x /usr/bin/xray ]; then
	echo "xray: /usr/bin/xray"
elif command -v xray >/dev/null 2>&1; then
	echo "xray: $(command -v xray)（init 脚本写死 /usr/bin/xray，请确认路径一致）"
else
	echo "警告：没找到 xray 二进制。先装与服务端同版本的 xray（SACK breaking，两端必须同版），再重跑本脚本。"
fi

# 2) 装文件到对应路径
mkdir -p /www/cgi-bin /usr/share/luci/menu.d /usr/share/rpcd/acl.d \
	/www/luci-static/resources/view /etc/init.d
cp "$SRC/cgi-bin/xdrive" /www/cgi-bin/xdrive
cp "$SRC/menu.d/luci-app-xdrive.json" /usr/share/luci/menu.d/luci-app-xdrive.json
cp "$SRC/acl.d/luci-app-xdrive.json" /usr/share/rpcd/acl.d/luci-app-xdrive.json
cp "$SRC/view/xdrive.js" /www/luci-static/resources/view/xdrive.js
cp "$SRC/init.d/xdrive-client" /etc/init.d/xdrive-client
cp "$SRC/xdrive-bypass.sh" /etc/xdrive-bypass.sh
chmod +x /www/cgi-bin/xdrive /etc/init.d/xdrive-client /etc/xdrive-bypass.sh
echo "文件已安装：cgi/menu/acl/view/init/bypass"

# 3) 客户端配置：不存在才从占位模板拷贝，已存在不覆盖
if [ -f /etc/xdrive-client.json ]; then
	echo "保留已有 /etc/xdrive-client.json，不覆盖"
else
	cp "$SRC/client.json" /etc/xdrive-client.json
	echo "已生成 /etc/xdrive-client.json（占位模板）"
	echo "下一步：编辑它，把 YOUR_DOMAIN / YOUR_UUID / YOUR_ENCRYPTION_FROM_XRAY_VLESSENC / YOUR_WEBDAV_USER / YOUR_WEBDAV_PASS 换成服务端真实值"
fi
chmod 600 /etc/xdrive-client.json

# 4) 绕过规则持久化：挂 firewall include，防火墙重载/重启后自动补回
uci -q delete firewall.xdrive || true
uci set firewall.xdrive=include
uci set firewall.xdrive.path=/etc/xdrive-bypass.sh
uci set firewall.xdrive.reload=1
uci commit firewall
/etc/xdrive-bypass.sh
echo "绕过规则已挂 firewall include 并立即生效（fwmark 0x5844 lookup main）"

# 5) 服务开机自启；配置还是占位符时不启动，避免 respawn 空转
/etc/init.d/xdrive-client enable
rm -f /tmp/luci-*
if grep -q 'YOUR_' /etc/xdrive-client.json; then
	echo "配置仍是占位符，未启动服务。填好后执行：/etc/init.d/xdrive-client start"
else
	/etc/init.d/xdrive-client restart
	echo "服务已启动并设开机自启"
fi

echo ""
echo "完成。LuCI「服务」栏多一项「Xray」，点进去开关；或直接开 http://<旁路由地址>/cgi-bin/xdrive"
echo "出网测试：curl -x socks5h://127.0.0.1:10808 https://example.com"
echo "注意：开关页无密码，局域网内谁打开都能开关 Xray。"
