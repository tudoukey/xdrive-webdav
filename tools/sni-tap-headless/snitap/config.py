"""应用配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass

# 本地监听地址：绑定 IPv4 通配地址，一次覆盖全部本机 IPv4 地址（整段回环 + 全部网卡）。
# 只绑单个回环地址时，把应用指向 127.0.0.2 之类的地址会连不上；socket 又不支持按网段
# （如 127.0.0.0/24）绑定，通配是唯一能一次覆盖整段回环的写法。IPv4 通配不含 IPv6（收不到 ::1）。
# 代价：本程序能转发流量，绑通配后同网段其他主机也能把它当中继，需要时用防火墙限制来源；
# 只想本机可用则改回 "127.0.0.1"。
LISTEN_HOST = "127.0.0.1"

# UDP 需要额外绑定的回环别名地址（TCP 不需要）。
# 病因：通配 UDP socket 回包时内核按路由挑源地址——目标是 127.0.0.2 时源地址会被选成
# 127.0.0.1，而 QUIC 客户端是 connected UDP socket（按四元组过滤），会直接丢弃这种回包，
# 于是 h3 静默失效（TCP 不受影响：accepted socket 天然绑在 127.0.0.2 上）。
# 解法：在每个回环别名上再绑一个同端口 socket，回包走「收到包的那个 socket」，源地址即正确。
# 127.0.0.1 不在其中：通配 socket 回给它的源地址本来就对，多绑一个纯属浪费。
# 残留限制：127.1.x.x 这类跨第二段的回环地址覆盖不到（那需要 1600 万个 socket，不做）。
LOOPBACK_EXTRA_HOSTS: tuple[str, ...] = tuple(f"127.0.0.{i}" for i in range(2, 255))

DEFAULT_LISTEN_PORT = 1234
DEFAULT_TARGET_HOST = ""  # 必填，无默认第三方目标
DEFAULT_TARGET_PORT = 443

# ECH 掩护域名（ECHConfig.contents.public_name）。
# 真 ECH 握手的外层 SNI 必然是其中之一；GREASE ECH 的外层 SNI 则是真实域名。
# 可用环境变量 SNITAP_ECH_PUBLIC_NAMES 覆盖（逗号分隔，大小写不敏感）。
_ECH_PUBLIC_NAMES_ENV = "SNITAP_ECH_PUBLIC_NAMES"
_DEFAULT_ECH_PUBLIC_NAMES: tuple[str, ...] = ("cloudflare-ech.com",)


def _load_ech_public_names() -> tuple[str, ...]:
    """读取 ECH 掩护域名名单。

    环境变量 ``SNITAP_ECH_PUBLIC_NAMES`` 存在时按 ``,`` 切分、去首尾空白、
    转小写、丢弃空项（因此设成空串 / 全逗号等价于「名单为空 = 关闭判定」）；
    否则使用 Cloudflare 的默认掩护域名。

    Returns:
        小写化的掩护域名元组；可能为空元组（表示恒不命中）。
    """
    raw = os.environ.get(_ECH_PUBLIC_NAMES_ENV)
    if raw is None:
        return _DEFAULT_ECH_PUBLIC_NAMES
    names: list[str] = []
    for part in raw.split(","):
        name = part.strip().lower()
        if name:
            names.append(name)
    return tuple(names)


# import 时求值一次即可：名单是进程级常量，运行期不热更新（GUI 不提供入口）。
ECH_PUBLIC_NAMES: tuple[str, ...] = _load_ech_public_names()


def is_ech_public_name(sni: str | None) -> bool:
    """判断一个外层 SNI 是否为 ECH 掩护域名（public_name）。

    真 ECH 握手的 ``ClientHelloOuter`` 明文 SNI 是 ECHConfig 里的
    ``public_name``（Cloudflare 为 ``cloudflare-ech.com``）；GREASE ECH 的
    外层 SNI 则是用户正在访问的真实域名。这是被动观察下唯一可用的区分依据。

    匹配规则：``strip().lower()`` 后与 :data:`ECH_PUBLIC_NAMES` 做**精确匹配**，
    不做后缀 / 包含匹配（否则 ``evil-cloudflare-ech.com`` 会被误判为真 ECH）。

    本函数必须对任意输入返回 ``bool`` 且**绝不抛异常**——它位于嗅探路径上。

    Args:
        sni: 外层 ClientHello 的 SNI；``None`` / 空串 / 非字符串一律 False。

    Returns:
        命中掩护域名名单时为 ``True``，否则 ``False``（名单为空时恒 False）。
    """
    if not isinstance(sni, str):
        return False
    candidate = sni.strip().lower()
    if not candidate:
        return False
    return candidate in ECH_PUBLIC_NAMES


@dataclass(frozen=True)
class AppConfig:
    """一次转发会话的配置快照。"""

    listen_port: int = DEFAULT_LISTEN_PORT
    target_host: str = DEFAULT_TARGET_HOST
    target_port: int = DEFAULT_TARGET_PORT
