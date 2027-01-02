"""UDP 转发引擎：每个客户端地址一条上游 socket，回程按地址映射表路由。

v2 起每个会话挂一个 :class:`QuicFlow`（QUIC Initial 双向嗅探）。
零干扰原则：**先 ``sendto`` 后 ``_inspect``**——嗅探是纯内存旁路，
任何异常都吞在内部，绝不影响转发字节与时机。

多绑（回环别名）：除了通配 ``0.0.0.0`` 的监听 socket，还在每个回环别名
（:data:`config.LOOPBACK_EXTRA_HOSTS`）上绑一个同端口 socket。原因是回包源地址：
通配 socket 回给 ``127.0.0.2`` 的包源地址会被内核选成 ``127.0.0.1``，connected
UDP 客户端（QUIC 的典型用法）按四元组过滤会直接丢弃；而具体地址 socket 回包时
源地址就是它自己的地址。因此**每个会话要记住收到首包的那个 transport**，
回程走它。绑定顺序必须先通配、后具体：反向顺序下 Windows 偶发把具体地址的包
投给通配 socket（不可复现，别赌）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import time
from collections.abc import Callable

from .config import LISTEN_HOST, LOOPBACK_EXTRA_HOSTS, AppConfig
from .flow import QuicFlow
from .protocol import ProtocolStack

log = logging.getLogger(__name__)

SESSION_IDLE_SECONDS = 60.0
CLEANUP_INTERVAL = 30.0
# 线索限频间隔：debug 级也限频，避免排查时被同一地址刷屏。
MISSING_ALIAS_TRACE_INTERVAL = 60.0


class _UpstreamProtocol(asyncio.DatagramProtocol):
    """单客户端专用的上游 socket：收到回包后按客户端地址回送。"""

    def __init__(self, owner: "UdpForwarder", client_addr: tuple[str, int]) -> None:
        self._owner = owner
        self._client_addr = client_addr

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._owner.route_back(self._client_addr, data)

    def error_received(self, exc: Exception) -> None:
        log.debug("UDP 上游错误: %s", exc)


class _LoopbackSocketProtocol(asyncio.DatagramProtocol):
    """绑在某个回环别名上的监听 socket：把「自己这个 transport」一并交给 owner。

    owner 需要它来保证回包源地址 = 客户端的目标地址；用错 transport 就会退回
    ``127.0.0.1`` 源地址，connected 客户端随即丢弃回包。
    """

    def __init__(self, owner: "UdpForwarder", bind_ip: str) -> None:
        self._owner = owner
        self.bind_ip = bind_ip
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._owner.datagram_received(data, addr, reply=self.transport)

    def error_received(self, exc: Exception) -> None:
        log.debug("UDP 回环监听 %s 错误: %s", self.bind_ip, exc)


class UdpForwarder(asyncio.DatagramProtocol):
    """本地 UDP 监听 + 客户端地址到上游 socket 的映射表 + QUIC 会话嗅探。"""

    def __init__(
        self,
        config: AppConfig,
        on_stack: Callable[[ProtocolStack], None],
        on_session_change: Callable[[int], None],
        on_error: Callable[[str], None],
    ) -> None:
        self._config = config
        self._on_stack = on_stack
        self._on_session_change = on_session_change
        self._on_error = on_error
        self._transport: asyncio.DatagramTransport | None = None
        # 回环别名上的额外监听 socket：地址 -> transport（回包源地址靠它们纠正）
        self._extra: dict[str, asyncio.DatagramTransport] = {}
        self._sessions: dict[tuple[str, int], dict] = {}
        self._session_tasks: set[asyncio.Task[None]] = set()
        self._cleanup_task: asyncio.Task[None] | None = None
        self._target_ip: str = ""
        self._missing_alias_traced_at: float = 0.0

    @property
    def local_port(self) -> int:
        if self._transport is None:
            return 0
        return self._transport.get_extra_info("sockname")[1]

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(
            self._config.target_host,
            self._config.target_port,
            type=socket.SOCK_DGRAM,
            family=socket.AF_INET,
        )
        if not infos:
            raise RuntimeError(f"无法解析目标 {self._config.target_host}")
        self._target_ip = infos[0][4][0]

        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: self,
            local_addr=(LISTEN_HOST, self._config.listen_port),
        )
        # 顺序关键：必须先把通配 socket 绑好，再绑具体回环地址（反向顺序下 Windows
        # 偶发把具体地址的数据报投给通配 socket，见模块 docstring）。
        await self._bind_loopback_extras(loop)
        self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def _bind_loopback_extras(self, loop: asyncio.AbstractEventLoop) -> None:
        """在 :data:`LOOPBACK_EXTRA_HOSTS` 的每个回环地址上绑一个同端口 socket。

        并发创建（253 次串行 ``await`` 会把启动拖到肉眼可见）。个别地址绑定失败
        （被别的进程占用等）不致命——通配 socket 仍在，只是这些地址的 QUIC 回包
        源地址会退回 127.0.0.1 而失效，故汇总上报一次，不逐条刷屏。
        """
        if not LOOPBACK_EXTRA_HOSTS or self._transport is None:
            return
        port = self.local_port
        outcomes = await asyncio.gather(
            *(self._bind_extra(loop, host, port) for host in LOOPBACK_EXTRA_HOSTS)
        )
        failures = [
            (host, why)
            for host, why in zip(LOOPBACK_EXTRA_HOSTS, outcomes, strict=True)
            if why is not None
        ]
        if failures:
            sample = "、".join(host for host, _ in failures[:3])
            suffix = " 等" if len(failures) > 3 else ""
            self._on_error_safe(
                f"{len(failures)} 个回环地址绑定失败（{sample}{suffix}），"
                f"这些地址的 UDP/QUIC 回包源地址将不匹配、h3 会退回 TCP：{failures[0][1]}"
            )

    async def _bind_extra(
        self,
        loop: asyncio.AbstractEventLoop,
        host: str,
        port: int,
    ) -> str | None:
        """绑一个回环别名 socket；成功返回 ``None``，失败返回原因（不抛异常）。"""
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _LoopbackSocketProtocol(self, host),
                local_addr=(host, port),
            )
        except Exception as exc:  # 绑定失败不能拖垮整个转发器
            log.debug("回环地址 %s:%s 绑定失败: %s", host, port, exc)
            return str(exc)
        self._extra[host] = transport
        return None

    async def stop(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._cleanup_task
            self._cleanup_task = None

        for task in list(self._session_tasks):
            task.cancel()
        if self._session_tasks:
            await asyncio.gather(*self._session_tasks, return_exceptions=True)
        self._session_tasks.clear()

        for session in self._sessions.values():
            flow: QuicFlow | None = session.get("flow")
            if flow is not None:
                flow.close()  # 兜底合并 / 释放兜底定时器
            transport = session.get("transport")
            if transport is not None:
                with contextlib.suppress(Exception):
                    transport.close()
        self._sessions.clear()

        # 回环别名 socket 一并关闭。这里不加任何 await，保持 stop() 既有的
        # 「先取消任务、再 wait」顺序不变（该顺序是防 teardown 死锁的关键）。
        for transport in self._extra.values():
            with contextlib.suppress(Exception):
                transport.close()
        self._extra.clear()

        if self._transport is not None:
            with contextlib.suppress(Exception):
                self._transport.close()
            self._transport = None
        # asyncio 的传输要到下一次事件循环迭代才真正 close() 底层 socket：close() 只是把
        # _call_connection_lost 排进 call_soon，真正的 sock.close() 在那一拍里执行。让出两拍，
        # 保证 stop() 返回时端口已释放——否则「停止后立刻在同一端口重新监听」会撞
        # WinError 10048（回环别名的 253 个 socket 让这个竞争从偶发变成必现）。
        # 这不是新增等待依赖：只让出调度，不等待任何 handler。
        # 两拍而非一拍：本机默认循环是 Proactor（IocpProactor），不是 selector，close 回调与
        # 「恢复本协程」的排队顺序依赖实现细节，多让一拍覆盖不同实现的差异（成本约 0）。
        for _ in range(2):
            await asyncio.sleep(0)
        self._safe_session_change()

    # -------------------------------------------------------------- 数据路径

    def datagram_received(
        self,
        data: bytes,
        addr: tuple[str, int],
        reply: asyncio.DatagramTransport | None = None,
    ) -> None:
        """客户端数据报入口。

        Args:
            data: 报文内容。
            addr: 客户端地址。
            reply: 收到本报文的监听 transport（回包源地址靠它纠正）。通配 socket
                自己作 protocol 时 asyncio 只传两个参数，``None`` 即表示「来自通配」。
        """
        if self._transport is None:  # 已 stop：不再登记新会话，避免 socket 泄漏
            return
        if reply is None:  # 来自通配 socket：留一条 debug 线索（判据不可靠，见函数 docstring）
            self._trace_missing_alias(addr)

        session = self._sessions.get(addr)
        if session is not None:
            session["last_seen"] = time.monotonic()
            if reply is not None:
                # 自愈：会话可能建在启动窗口内（通配已绑、别名还没绑完），也可能建在
                # 别名绑定失败期间。之后包从别名 socket 进来就改用它回包，否则该 4 元组
                # 会永久钉在通配 socket 上，回包源地址恒为 127.0.0.1、connected 客户端
                # 全丢，且要等会话空闲超时才会恢复。最多只损失窗口内的那一次回包。
                session["reply"] = reply
            transport = session.get("transport")
            if transport is not None and not transport.is_closing():
                transport.sendto(data)  # 先转发
                self._inspect(session, data)  # 后嗅探（零干扰）
            else:
                session["pending"].append(data)
                self._inspect(session, data)
            return

        # 新客户端：先登记并缓存首包，上游 socket 建好后补发。
        session = {
            "transport": None,
            # 记下首包落在哪个监听 socket 上：回程必须用它，源地址才等于客户端的目标地址
            "reply": reply if reply is not None else self._transport,
            "last_seen": time.monotonic(),
            "pending": [data],
            "flow": QuicFlow(self._on_stack),
        }
        self._sessions[addr] = session
        # FIX-7：首包**必须**也喂给嗅探。客户端首个 UDP 数据报就是承载
        # ClientHello 的 Initial（CRYPTO offset 0），漏掉它整条会话永远解不出
        # SNI（后续 Initial 的 CRYPTO 片段只有 offset>0，无法拼出 hello）。
        # 此处虽与「先转发后嗅探」的书写顺序相反，但上游 socket 尚未建好、
        # 转发必然延后，嗅探依旧是纯内存旁路，不改变转发字节与时序。
        self._inspect(session, data)
        self._safe_session_change()
        task = asyncio.ensure_future(self._open_session(addr))
        self._session_tasks.add(task)
        task.add_done_callback(self._session_tasks.discard)

    def route_back(self, client_addr: tuple[str, int], data: bytes) -> None:
        session = self._sessions.get(client_addr)
        if session is not None:
            session["last_seen"] = time.monotonic()
        transport = self._reply_transport(session)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.sendto(data, client_addr)  # 先转发
        if session is not None:
            flow: QuicFlow | None = session.get("flow")
            if flow is not None:
                try:
                    flow.feed_server(data)  # 后嗅探（零干扰）
                except Exception:
                    log.debug("QUIC 回程嗅探异常（忽略）", exc_info=True)

    def _reply_transport(self, session: dict | None) -> asyncio.DatagramTransport | None:
        """选回包的 socket：优先「收到该客户端首包的那个」，否则退回通配。

        用通配 socket 回给 127.0.0.x(x≠1) 时，内核会把源地址改成 127.0.0.1，
        connected 客户端按四元组过滤后直接丢弃——这正是多绑要解决的问题。
        """
        if session is not None:
            transport = session.get("reply")
            if transport is not None and not transport.is_closing():
                return transport
        transport = self._transport
        if transport is not None and not transport.is_closing():
            return transport
        return None

    def _trace_missing_alias(self, addr: tuple[str, int]) -> None:
        """排查线索（``debug`` 级，**不可作为可信结论**）：该回环地址没有专用监听 socket。

        ⚠️ 判据的先天缺陷：本函数只能拿到客户端**源**地址，而「这个包本该发往哪里」需要
        数据报的真实目的地址——没有 pktinfo 拿不到，源地址也推不出目的地址。据此曾报出
        过假警（客户端绑 ``127.0.0.5`` 正常连 ``127.0.0.1``，回包源地址完全正确）。因此
        这里只按 ``debug`` 留痕，不升级为任何用户可见的提示。

        保留的仅是一个**确定成立**的事实：该地址不在 :data:`config.LOOPBACK_EXTRA_HOSTS`
        内或绑定失败，所以「发往它的连接，回包源地址会被改成 127.0.0.1」是必然结论。

        注意：「别名绑定失败」的权威提示来自 :meth:`_bind_loopback_extras` 汇总上报的
        ``on_error``（启动时一条，含失败地址示例）；本函数只是给排查多留一条痕迹，
        不承担告警职责，也不是发现绑定问题的途径。

        异常绝不外抛：本函数被 ``datagram_received`` 在**转发之前**调用，位于转发主路径上，
        任何内部错误都必须吞掉（与 :meth:`_inspect` 同规格）。否则一个诊断分支的笔误
        （未定义名、类型错误……）就会让数据报被丢弃、会话表为空、客户端收不到回包——
        而那与「嗅探是纯内存旁路，绝不影响转发」的红线相悖，且这类错误在功能测试里
        不容易暴露。
        """
        try:
            host = addr[0]
            if host == "127.0.0.1" or not host.startswith("127."):
                return
            if host in self._extra:  # 有专用 socket：包落在通配说明目标本来就是通配地址
                return
            now = time.monotonic()
            if now - self._missing_alias_traced_at < MISSING_ALIAS_TRACE_INTERVAL:
                return
            self._missing_alias_traced_at = now
            log.debug(
                "回环地址 %s 没有专用监听 socket（未在 LOOPBACK_EXTRA_HOSTS 内或绑定失败）；"
                "若客户端确实把包发给该地址，回包源地址会被内核改成 127.0.0.1 并被 connected 客户端丢弃",
                host,
            )
        except Exception:
            log.debug("UDP 回环别名诊断异常（忽略，继续转发）", exc_info=True)

    async def _open_session(self, addr: tuple[str, int]) -> None:
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _UpstreamProtocol(self, addr),
                remote_addr=(self._target_ip, self._config.target_port),
            )
        except Exception as exc:
            session = self._sessions.pop(addr, None)
            if session is not None:
                flow: QuicFlow | None = session.get("flow")
                if flow is not None:
                    flow.close()
                self._safe_session_change()
            self._on_error_safe(f"UDP 上游创建失败：{exc}")
            return

        session = self._sessions.get(addr)
        if session is None:  # 建立期间会话被清理或已停止
            with contextlib.suppress(Exception):
                transport.close()
            return

        session["transport"] = transport
        for chunk in session["pending"]:
            with contextlib.suppress(Exception):
                transport.sendto(chunk)
        session["pending"].clear()

    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(CLEANUP_INTERVAL)
            now = time.monotonic()
            stale = [
                addr
                for addr, session in self._sessions.items()
                if now - session["last_seen"] > SESSION_IDLE_SECONDS
            ]
            for addr in stale:
                session = self._sessions.pop(addr, None)
                if session is not None:
                    flow: QuicFlow | None = session.get("flow")
                    if flow is not None:
                        flow.close()
                    if session.get("transport") is not None:
                        with contextlib.suppress(Exception):
                            session["transport"].close()
            if stale:
                self._safe_session_change()

    # ------------------------------------------------------------- 嗅探与回调

    def _inspect(self, session: dict, data: bytes) -> None:
        """把客户端方向报文喂给会话的 QuicFlow；异常绝不外抛。"""
        flow: QuicFlow | None = session.get("flow")
        if flow is None:
            return
        try:
            flow.feed_client(data)
        except Exception:
            log.debug("QUIC 嗅探异常（忽略，继续转发）", exc_info=True)

    def _safe_session_change(self) -> None:
        try:
            self._on_session_change(len(self._sessions))
        except Exception:
            log.debug("UDP 会话数回调异常", exc_info=True)

    def _on_error_safe(self, message: str) -> None:
        log.debug(message)
        try:
            self._on_error(message)
        except Exception:
            log.debug("错误回调异常", exc_info=True)
