#!/bin/sh
# Xray(XDRIVE) 流量绕过透明代理：自有 fwmark 走主路由表，不依赖具体插件。
ip rule add fwmark 0x5844 lookup main priority 100 2>/dev/null
ip -6 rule add fwmark 0x5844 lookup main priority 100 2>/dev/null
