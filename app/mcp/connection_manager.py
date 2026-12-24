"""MCP Connection Manager：子进程会话的按需建立、任务内复用与生命周期管理。

设计要点：
- 每个 (task_id, server_name) 连接由一个独立 owner task 持有 MCP Client 上下文；
  anyio/stdio 的 cancel scope 必须在创建它的同一异步任务中退出，
  owner task 模式同时避免跨不兼容异步任务错误共享 Session。
- 按需连接；同一任务复用；任务结束由 release_scope 释放子进程。
- 每个 Server 独立状态与熔断，单个 Server 故障不影响其他 Server。
- 禁止无限重连：连接失败累计达到 max_connect_failures 后熔断，需显式 reset。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.logging_utils import logger
from app.mcp.schemas import ServerConfig, ServerState, ServerStatus
from app.mcp.server_registry import ServerRegistry

_STOP = object()
_CONNECT_FAILURE_DETAIL = "MCP Server 不可用或启动失败"
_MAX_TOOL_LIST_PAGES = 20
_CLOSE_TIMEOUT_SECONDS = 8.0


def _is_mcp_protocol_error(exc: BaseException) -> bool:
    """兼容 MCP SDK 1.x (McpError) 与 2.x (MCPError)。"""
    try:
        from mcp.shared import exceptions as mcp_exceptions
    except Exception:  # pragma: no cover
        return False
    error_types = tuple(
        getattr(mcp_exceptions, name)
        for name in ("MCPError", "McpError")
        if hasattr(mcp_exceptions, name)
    )
    return isinstance(exc, error_types) if error_types else False


@dataclass
class _Request:
    op: str
    payload: dict[str, Any]
    future: asyncio.Future[Any]


@dataclass
class _Connection:
    key: tuple[str, str]
    server_name: str
    task_id: str
    queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    request_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    state: ServerState = ServerState.CONNECTING
    connect_error: MCPConnectorError | None = None
    owner_task: asyncio.Task[Any] | None = None
    connected_at: float | None = None


@dataclass
class _ServerRuntime:
    state: ServerState = ServerState.DISCONNECTED
    consecutive_connect_failures: int = 0
    circuit_open: bool = False
    connected_at: float | None = None
    last_error_category: ErrorCategory | None = None
    last_error: str | None = None


class MCPConnectionManager:
    def __init__(self, registry: ServerRegistry) -> None:
        self._registry = registry
        self._connections: dict[tuple[str, str], _Connection] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._runtimes: dict[str, _ServerRuntime] = {
            server.name: (
                _ServerRuntime(state=ServerState.DISABLED)
                if not server.enabled
                else _ServerRuntime()
            )
            for server in registry.list_servers()
        }
        self._connect_lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    # ----------------------------- loop / lifecycle -----------------------------

    def bind_loop(self) -> None:
        """绑定连接器所在事件循环；之后拒绝跨事件循环共享 Session。"""
        current = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = current
            self._connect_lock = asyncio.Lock()
        elif self._loop is not current:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE,
                "MCP Connector 禁止跨事件循环共享 Session",
            )
        self._closed = False

    def _check_loop(self) -> None:
        current = asyncio.get_running_loop()
        if self._loop is None:
            self.bind_loop()
            return
        if self._loop is not current:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE,
                "MCP Connector 禁止跨事件循环共享 Session",
            )

    def _get_semaphore(self, server: ServerConfig) -> asyncio.Semaphore:
        sem = self._semaphores.get(server.name)
        if sem is None:
            sem = asyncio.Semaphore(server.max_concurrency)
            self._semaphores[server.name] = sem
        return sem

    # ----------------------------- public API -----------------------------

    async def list_tools(self, server_name: str, *, task_id: str) -> list[Any]:
        return await self._request(server_name, task_id, "list_tools", {})

    async def call_tool(
        self,
        server_name: str,
        *,
        task_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Any:
        return await self._request(
            server_name,
            task_id,
            "call_tool",
            {"name": tool_name, "arguments": arguments},
        )

    async def release_scope(self, scope_key: str) -> int:
        """释放某个任务作用域持有的全部连接，返回释放数量。"""
        self._check_loop()
        if self._connect_lock is None:
            return 0
        async with self._connect_lock:
            keys = [key for key in self._connections if key[0] == scope_key]
            connections = [self._connections.pop(key) for key in keys]
        for conn in connections:
            await self._close_connection(conn)
        return len(connections)

    async def reset_server(self, server_name: str) -> None:
        self._check_loop()
        if self._registry.get(server_name) is None:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"未注册的 MCP Server: {server_name}"
            )
        if self._connect_lock is None:
            return
        async with self._connect_lock:
            keys = [key for key in self._connections if key[1] == server_name]
            connections = [self._connections.pop(key) for key in keys]
            runtime = self._runtimes[server_name]
            runtime.circuit_open = False
            runtime.consecutive_connect_failures = 0
            runtime.last_error = None
            runtime.last_error_category = None
            if self._registry.is_enabled(server_name):
                runtime.state = ServerState.DISCONNECTED
        for conn in connections:
            await self._close_connection(conn)

    async def close_all(self) -> None:
        if self._connect_lock is None:
            self._closed = True
            self._connections.clear()
            return
        self._closed = True
        async with self._connect_lock:
            connections = list(self._connections.values())
            self._connections.clear()
        if connections:
            await asyncio.gather(
                *(self._close_connection(conn) for conn in connections),
                return_exceptions=True,
            )
        for runtime in self._runtimes.values():
            if runtime.state not in {ServerState.DISABLED}:
                runtime.state = ServerState.CLOSED

    # ----------------------------- status -----------------------------

    def _active_connections(self, server_name: str) -> list[_Connection]:
        return [
            conn
            for conn in self._connections.values()
            if conn.server_name == server_name
            and conn.state in {ServerState.CONNECTED, ServerState.CONNECTING}
            and conn.owner_task is not None
            and not conn.owner_task.done()
        ]

    def _effective_state(self, server_name: str) -> ServerState:
        server = self._registry.get(server_name)
        runtime = self._runtimes.get(server_name, _ServerRuntime())
        if server is None or not server.enabled:
            return ServerState.DISABLED
        if self._closed:
            return ServerState.CLOSED
        active = self._active_connections(server_name)
        if any(conn.state == ServerState.CONNECTED for conn in active):
            return ServerState.CONNECTED
        if any(conn.state == ServerState.CONNECTING for conn in active):
            return ServerState.CONNECTING
        if runtime.circuit_open:
            return ServerState.FAILED
        return runtime.state

    def get_status(self, server_name: str | None = None) -> ServerStatus | None:
        if server_name is not None:
            server = self._registry.get(server_name)
            if server is None:
                return None
            return self._build_status(server)
        return None

    def get_all_statuses(self) -> dict[str, ServerStatus]:
        return {
            server.name: self._build_status(server)
            for server in self._registry.list_servers()
        }

    def _build_status(self, server: ServerConfig) -> ServerStatus:
        runtime = self._runtimes.get(server.name, _ServerRuntime())
        return ServerStatus(
            name=server.name,
            enabled=server.enabled,
            state=self._effective_state(server.name),
            transport=server.transport,
            access_mode=server.access_mode,
            active_connections=len(self._active_connections(server.name)),
            connect_failures=runtime.consecutive_connect_failures,
            circuit_open=runtime.circuit_open,
            connected_at=runtime.connected_at,
            last_error_category=(
                runtime.last_error_category.value if runtime.last_error_category else None
            ),
            last_error=runtime.last_error,
        )

    # ----------------------------- request path -----------------------------

    async def _request(
        self,
        server_name: str,
        task_id: str,
        op: str,
        payload: dict[str, Any],
    ) -> Any:
        self._check_loop()
        if self._closed:
            raise MCPConnectorError(ErrorCategory.SERVER_UNAVAILABLE, "MCP Connector 已关闭")
        server = self._registry.get_enabled(server_name)
        if server is None:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE,
                f"MCP Server {server_name} 不存在或已禁用",
            )
        runtime = self._runtimes[server.name]
        if runtime.circuit_open:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE,
                f"MCP Server {server_name} 已熔断（连续连接失败），需显式重置",
            )

        sem = self._get_semaphore(server)
        try:
            await asyncio.wait_for(sem.acquire(), timeout=server.call_timeout_seconds)
        except TimeoutError as exc:
            raise MCPConnectorError(
                ErrorCategory.TOOL_TIMEOUT, "等待 MCP Server 并发槽位超时"
            ) from exc
        try:
            conn = await self._ensure_connection(server, task_id)
            async with conn.request_lock:
                if (
                    conn.state != ServerState.CONNECTED
                    or conn.owner_task is None
                    or conn.owner_task.done()
                ):
                    raise MCPConnectorError(
                        ErrorCategory.SERVER_UNAVAILABLE,
                        f"MCP Server {server_name} 连接已断开",
                    )
                loop = asyncio.get_running_loop()
                future: asyncio.Future[Any] = loop.create_future()
                conn.queue.put_nowait(_Request(op=op, payload=payload, future=future))
                try:
                    return await asyncio.wait_for(
                        future, timeout=server.call_timeout_seconds + 2.0
                    )
                except TimeoutError as exc:
                    # owner 未按预期超时退出：强制关闭连接，禁止未知状态下重试
                    if not future.done():
                        future.cancel()
                    await self._force_close(conn)
                    raise MCPConnectorError(
                        ErrorCategory.TOOL_TIMEOUT,
                        f"MCP Tool 调用超时({server.call_timeout_seconds}s)",
                    ) from exc
        finally:
            sem.release()

    async def _ensure_connection(
        self, server: ServerConfig, task_id: str
    ) -> _Connection:
        key = (task_id, server.name)
        existing = self._connections.get(key)
        if (
            existing is not None
            and existing.state == ServerState.CONNECTED
            and existing.owner_task is not None
            and not existing.owner_task.done()
        ):
            return existing

        assert self._connect_lock is not None
        async with self._connect_lock:
            existing = self._connections.get(key)
            if (
                existing is not None
                and existing.state == ServerState.CONNECTED
                and existing.owner_task is not None
                and not existing.owner_task.done()
            ):
                return existing
            if existing is not None:
                self._connections.pop(key, None)
                await self._close_connection(existing)

            runtime = self._runtimes[server.name]
            if runtime.circuit_open:
                raise MCPConnectorError(
                    ErrorCategory.SERVER_UNAVAILABLE,
                    f"MCP Server {server.name} 已熔断（连续连接失败），需显式重置",
                )

            conn = _Connection(key=key, server_name=server.name, task_id=task_id)
            self._connections[key] = conn
            runtime.state = ServerState.CONNECTING
            conn.owner_task = asyncio.create_task(
                self._owner_loop(conn, server),
                name=f"mcp-{server.name}-{task_id}",
            )

        try:
            await asyncio.wait_for(
                conn.ready.wait(), timeout=server.connect_timeout_seconds + 5.0
            )
        except TimeoutError as exc:
            if self._connections.get(key) is conn:
                self._connections.pop(key, None)
            await self._force_close(conn)
            raise MCPConnectorError(
                ErrorCategory.CONNECTION_TIMEOUT,
                f"连接 MCP Server {server.name} 超时({server.connect_timeout_seconds}s)",
            ) from exc

        if conn.state != ServerState.CONNECTED or conn.connect_error is not None:
            error = conn.connect_error or MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, _CONNECT_FAILURE_DETAIL
            )
            if self._connections.get(key) is conn:
                self._connections.pop(key, None)
            raise error
        return conn

    # ----------------------------- owner task -----------------------------

    def _record_connect_failure(
        self, server: ServerConfig, conn: _Connection, error: MCPConnectorError
    ) -> None:
        runtime = self._runtimes[server.name]
        runtime.consecutive_connect_failures += 1
        runtime.last_error_category = error.category
        runtime.last_error = error.message
        if runtime.consecutive_connect_failures >= server.max_connect_failures:
            runtime.circuit_open = True
        runtime.state = ServerState.FAILED
        conn.connect_error = error
        conn.state = ServerState.FAILED
        conn.ready.set()
        logger.warning(
            "mcp_server_connect_failed server={} category={} failures={} circuit_open={}",
            server.name,
            error.category.value,
            runtime.consecutive_connect_failures,
            runtime.circuit_open,
        )

    def _record_connect_success(self, server: ServerConfig, conn: _Connection) -> None:
        runtime = self._runtimes[server.name]
        now = time.time()
        runtime.consecutive_connect_failures = 0
        runtime.circuit_open = False
        runtime.connected_at = now
        runtime.last_error = None
        runtime.last_error_category = None
        runtime.state = ServerState.CONNECTED
        conn.state = ServerState.CONNECTED
        conn.connected_at = now
        conn.ready.set()
        logger.info("mcp_server_connected server={} task_id={}", server.name, conn.task_id)

    def _refresh_runtime_after_disconnect(self, server_name: str) -> None:
        runtime = self._runtimes.get(server_name)
        if runtime is None or runtime.state == ServerState.DISABLED:
            return
        active = self._active_connections(server_name)
        if any(conn.state == ServerState.CONNECTED for conn in active):
            runtime.state = ServerState.CONNECTED
        elif runtime.circuit_open:
            runtime.state = ServerState.FAILED
        elif conn_state_connecting(active):
            runtime.state = ServerState.CONNECTING
        elif runtime.state != ServerState.FAILED:
            runtime.state = ServerState.DISCONNECTED

    async def _owner_loop(self, conn: _Connection, server: ServerConfig) -> None:
        session: ClientSession | None = None
        exit_stack = AsyncExitStack()
        try:
            params = StdioServerParameters(
                command=server.command,
                args=list(server.args),
                env=dict(server.env) if server.env else None,
                cwd=server.cwd,
            )
            try:
                async with asyncio.timeout(server.connect_timeout_seconds):
                    read_stream, write_stream = await exit_stack.enter_async_context(
                        stdio_client(params)
                    )
                    session = await exit_stack.enter_async_context(
                        ClientSession(read_stream, write_stream)
                    )
                    await session.initialize()
            except TimeoutError:
                self._record_connect_failure(
                    server,
                    conn,
                    MCPConnectorError(
                        ErrorCategory.CONNECTION_TIMEOUT,
                        f"连接 MCP Server {server.name} 超时({server.connect_timeout_seconds}s)",
                    ),
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 子进程启动/握手失败统一归类
                self._record_connect_failure(
                    server,
                    conn,
                    MCPConnectorError(
                        ErrorCategory.SERVER_UNAVAILABLE,
                        f"MCP Server {server.name} 启动或初始化失败: {type(exc).__name__}",
                    ),
                )
                return

            self._record_connect_success(server, conn)

            while True:
                item = await conn.queue.get()
                if item is _STOP:
                    break
                req: _Request = item
                if req.future.done():
                    continue
                try:
                    result = await self._execute_request(session, server, req)
                except MCPConnectorError as exc:
                    if exc.category in {
                        ErrorCategory.TOOL_TIMEOUT,
                        ErrorCategory.SERVER_UNAVAILABLE,
                    }:
                        # 先置为不可用，避免上层重试在 owner 清理完成前复用已损坏连接
                        conn.state = ServerState.DISCONNECTED
                    if not req.future.done():
                        req.future.set_exception(exc)
                    if exc.category in {
                        ErrorCategory.TOOL_TIMEOUT,
                        ErrorCategory.SERVER_UNAVAILABLE,
                    }:
                        logger.warning(
                            "mcp_connection_poisoned server={} category={}",
                            server.name,
                            exc.category.value,
                        )
                        break
                except asyncio.CancelledError:
                    conn.state = ServerState.DISCONNECTED
                    if not req.future.done():
                        req.future.set_exception(
                            MCPConnectorError(
                                ErrorCategory.SERVER_UNAVAILABLE,
                                f"MCP Server {server.name} 连接已取消",
                            )
                        )
                    raise
                except Exception as exc:  # noqa: BLE001 - 协议/传输异常会破坏会话
                    conn.state = ServerState.DISCONNECTED
                    if not req.future.done():
                        req.future.set_exception(
                            MCPConnectorError(
                                ErrorCategory.SERVER_UNAVAILABLE,
                                f"MCP Server {server.name} 连接异常: {type(exc).__name__}",
                            )
                        )
                    logger.warning(
                        "mcp_connection_broken server={} error_type={}",
                        server.name,
                        type(exc).__name__,
                    )
                    break
                else:
                    if not req.future.done():
                        req.future.set_result(result)
        finally:
            try:
                # 必须在创建 stdio/ClientSession 的同一 owner task 中退出 anyio
                # cancel scope，因此使用 asyncio.timeout（不创建新任务）。
                async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                    await exit_stack.aclose()
            except BaseException as exc:  # noqa: BLE001 - 必须完成子进程回收
                logger.warning(
                    "mcp_session_close_warning server={} error_type={}",
                    server.name,
                    type(exc).__name__,
                )
            conn.state = ServerState.CLOSED if self._closed else ServerState.DISCONNECTED
            conn.ready.set()
            self._fail_pending_requests(conn)
            self._refresh_runtime_after_disconnect(server.name)
            logger.info("mcp_server_disconnected server={} task_id={}", server.name, conn.task_id)

    def _fail_pending_requests(self, conn: _Connection) -> None:
        while True:
            try:
                item = conn.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if item is _STOP:
                continue
            req: _Request = item
            if not req.future.done():
                req.future.set_exception(
                    MCPConnectorError(
                        ErrorCategory.SERVER_UNAVAILABLE,
                        f"MCP Server {conn.server_name} 连接已关闭",
                    )
                )

    async def _execute_request(
        self, session: ClientSession, server: ServerConfig, req: _Request
    ) -> Any:
        try:
            async with asyncio.timeout(server.call_timeout_seconds):
                if req.op == "list_tools":
                    return await self._list_all_tools(session)
                if req.op == "call_tool":
                    return await session.call_tool(
                        req.payload["name"], req.payload["arguments"]
                    )
                raise MCPConnectorError(
                    ErrorCategory.INVALID_ARGUMENT, f"未知 MCP 操作: {req.op}"
                )
        except TimeoutError as exc:
            raise MCPConnectorError(
                ErrorCategory.TOOL_TIMEOUT,
                f"MCP Server {server.name} 调用超时({server.call_timeout_seconds}s)",
            ) from exc
        except MCPConnectorError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 区分协议错误与连接损坏
            if _is_mcp_protocol_error(exc):
                raise MCPConnectorError(
                    ErrorCategory.TOOL_EXECUTION_ERROR,
                    f"MCP 协议错误: {type(exc).__name__}",
                ) from exc
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE,
                f"MCP Server {server.name} 连接异常: {type(exc).__name__}",
            ) from exc

    async def _list_all_tools(self, session: ClientSession) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        for _ in range(_MAX_TOOL_LIST_PAGES):
            page = await session.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.nextCursor
            if not cursor:
                return tools
        raise MCPConnectorError(
            ErrorCategory.TOOL_EXECUTION_ERROR, "tools/list 分页数量超过上限"
        )

    # ----------------------------- connection close -----------------------------

    async def _close_connection(self, conn: _Connection) -> None:
        owner = conn.owner_task
        if owner is None:
            return
        if not owner.done():
            if conn.state == ServerState.CONNECTED:
                conn.queue.put_nowait(_STOP)
            try:
                await asyncio.wait_for(asyncio.shield(owner), timeout=_CLOSE_TIMEOUT_SECONDS)
            except (TimeoutError, asyncio.CancelledError):
                owner.cancel()
                with contextlib.suppress(BaseException):
                    await owner
            except BaseException:  # noqa: BLE001 - owner 内部异常已记录
                pass
        with contextlib.suppress(BaseException):
            await owner

    async def _force_close(self, conn: _Connection) -> None:
        owner = conn.owner_task
        if owner is None:
            return
        if not owner.done():
            owner.cancel()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(owner, timeout=_CLOSE_TIMEOUT_SECONDS)
        with contextlib.suppress(BaseException):
            await owner


def conn_state_connecting(connections: list[_Connection]) -> bool:
    return any(conn.state == ServerState.CONNECTING for conn in connections)
