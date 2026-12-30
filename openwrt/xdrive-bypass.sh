#!/bin/sh
# Xray(XDRIVE) 流量绕过透明代理：自有 fwmark 走主路由表，不依赖具体插件。
#
# 重要：OpenWrt 22.03+ 默认防火墙是 fw4，它不再自动执行旧 fw3 的 shell include
# （uci 的 firewall.xdrive=include 在 fw4 下不会随防火墙 reload 运行）。
# 取而代之，/etc/init.d/xdrive-client 的 start_service() 会在启动前主动调用本脚本，
# 因此开机 / 重启 xdrive-client 时规则依然会生效。
#
# 幂等 + 精简 busybox 兼容：先查 ip rule 是否已存在，不存在才添加；所有命令容错，
# 重复执行、无 ip 命令或无 IPv6 rule 支持时也始终 exit 0。

MARK=0x5844
PRIORITY=100

command -v ip >/dev/null 2>&1 || exit 0

# IPv4 规则
if ! ip rule show 2>/dev/null | grep -q "fwmark $MARK"; then
	ip rule add fwmark "$MARK" lookup main priority "$PRIORITY" 2>/dev/null || true
fi

# IPv6 规则（部分精简固件无 ip -6 rule 支持，失败不影响 IPv4 与退出码）
if ! ip -6 rule show 2>/dev/null | grep -q "fwmark $MARK"; then
	ip -6 rule add fwmark "$MARK" lookup main priority "$PRIORITY" 2>/dev/null || true
fi

exit 0
