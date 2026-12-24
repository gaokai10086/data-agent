"""MCP Connector：面向业务 Agent 的统一异步接口。

调用架构：
    Agent -> MCP Connector -> Tool Gateway -> Connection Manager -> MCP Python SDK -> MCP Server
"""

from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from app.mcp.connection_manager import MCPConnectionManager
from app.mcp.errors import ErrorCategory, MCPConfigError, MCPConnectorError
from app.mcp.gateway import ApprovalHandler, PreparedToolCall, ToolGateway
from app.mcp.logging_utils import logger
from app.mcp.permissions import PermissionPolicy, load_mcp_permissions
from app.mcp.schemas import (
    DiscoveryResult,
    MCPConfig,
    MCPPermissionsConfig,
    ServerConfig,
    ServerStatus,
    ToolCallContext,
    ToolCallError,
    ToolCallResult,
    ToolDefinition,
)
from app.mcp.server_registry import (
    ServerRegistry,
    load_mcp_config,
)
from app.mcp.tool_registry import ToolRegistry, build_tool_definition
from app.mcp.workspace import WorkspaceLayout

_RETRYABLE_READ_CATEGORIES = {
    ErrorCategory.SERVER_UNAVAILABLE,
    ErrorCategory.CONNECTION_TIMEOUT,
    ErrorCategory.TOOL_TIMEOUT,
}


class MCPConnector:
    def __init__(
        self,
        *,
        config_path: Path | str | None = None,
        permissions_path: Path | str | None = None,
        config: MCPConfig | None = None,
        permissions: MCPPermissionsConfig | None = None,
        project_root: Path | None = None,
        workspace_root: Path | None = None,
        approval_handler: ApprovalHandler | None = None,
    ) -> None:
        self._config = config or load_mcp_config(
            Path(config_path) if config_path is not None else None
        )
        self._permissions_config = permissions or load_mcp_permissions(
            Path(permissions_path) if permissions_path is not None else None
        )
        self._server_registry = ServerRegistry(
            self._config,
            project_root=project_root,
            workspace_root=workspace_root,
        )
        self._permission_policy = PermissionPolicy(self._permissions_config)
        self._workspace = WorkspaceLayout(
            self._server_registry.workspace_root, self._config.workspace
        )
        self._tool_registry = ToolRegistry(self._permission_policy)
        self._gateway = ToolGateway(
            server_registry=self._server_registry,
            permission_policy=self._permission_policy,
            workspace=self._workspace,
            tool_registry=self._tool_registry,
            approval_handler=approval_handler,
        )
        self._connection_manager = MCPConnectionManager(self._server_registry)
        self._initialized = False
        self._closed = False

    # ----------------------------- properties -----------------------------

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def server_registry(self) -> ServerRegistry:
        return self._server_registry

    @property
    def tool_registry(self) -> ToolRegistry:
        return self._tool_registry

    @property
    def gateway(self) -> ToolGateway:
        return self._gateway

    @property
    def permission_policy(self) -> PermissionPolicy:
        return self._permission_policy

    @property
    def workspace(self) -> WorkspaceLayout:
        return self._workspace

    # ----------------------------- lifecycle -----------------------------

    async def initialize(self, *, discover_tools: bool = False) -> "MCPConnector":
        """初始化连接器：绑定事件循环、准备文件工作区；按需发现工具。"""
        self._connection_manager.bind_loop()
        self._workspace.ensure_layout()
        self._initialized = True
        self._closed = False
        if discover_tools:
            await self.discover_tools()
        return self

    async def close(self) -> None:
        """释放全部 MCP 会话与子进程资源。可重复调用。"""
        await self._connection_manager.close_all()
        self._initialized = False
        self._closed = True

    async def __aenter__(self) -> "MCPConnector":
        await self.initialize()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    @asynccontextmanager
    async def task_scope(self, task_id: str) -> AsyncIterator["MCPConnector"]:
        """业务任务作用域：退出时释放该任务的全部 MCP 连接并标记任务已交付。"""
        await self.initialize()
        try:
            yield self
        finally:
            await self.release_task(task_id)

    async def release_task(self, task_id: str) -> None:
        """任务结束：释放会话与子进程，并冻结任务写入归属。"""
        self._gateway.finalize_task(task_id)
        await self._connection_manager.release_scope(task_id)

    # ----------------------------- registry queries -----------------------------

    def get_registered_servers(self, *, include_disabled: bool = True) -> list[ServerConfig]:
        return self._server_registry.list_servers(include_disabled=include_disabled)

    async def get_server_tools(
        self,
        server_name: str,
        *,
        refresh: bool = False,
        auto_discover: bool = True,
    ) -> list[ToolDefinition]:
        await self._ensure_initialized()
        server = self._server_registry.get(server_name)
        if server is None:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"未注册的 MCP Server: {server_name}"
            )
        if not server.enabled:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"MCP Server 已禁用: {server_name}"
            )
        if refresh or not self._tool_registry.is_discovered(server_name):
            if auto_discover:
                await self._discover_one(server_name)
        return self._tool_registry.list_server_tools(server_name, include_disabled=False)

    async def get_agent_tools(
        self, agent_id: str, *, auto_discover: bool = True
    ) -> list[ToolDefinition]:
        """返回指定 Agent 已授权且已启用的工具（注册不等于授权）。"""
        await self._ensure_initialized()
        if auto_discover:
            for server in self._server_registry.list_servers(include_disabled=False):
                if not self._tool_registry.is_discovered(server.name):
                    try:
                        await self._discover_one(server.name)
                    except (MCPConnectorError, MCPConfigError) as exc:
                        logger.warning(
                            "mcp_auto_discover_failed server={} error_type={}",
                            server.name,
                            type(exc).__name__,
                        )
        return self._tool_registry.list_agent_tools(agent_id)

    async def discover_tools(
        self, server_name: str | None = None
    ) -> DiscoveryResult | dict[str, DiscoveryResult]:
        """连接 MCP Server 并动态获取其真实工具定义。

        - 指定 server_name：返回该 Server 的 DiscoveryResult，失败抛出 MCPConnectorError。
        - 未指定：逐个发现启用的 Server，单个 Server 故障不影响其他 Server，返回成功结果映射。
        """
        await self._ensure_initialized()
        if server_name is not None:
            return await self._discover_one(server_name)
        results: dict[str, DiscoveryResult] = {}
        for server in self._server_registry.list_servers(include_disabled=False):
            try:
                results[server.name] = await self._discover_one(server.name)
            except (MCPConnectorError, MCPConfigError) as exc:
                logger.warning(
                    "mcp_discover_server_failed server={} error_type={}",
                    server.name,
                    type(exc).__name__,
                )
        return results

    def disable_tool(self, tool_id: str) -> bool:
        return self._tool_registry.disable_tool(tool_id)

    def enable_tool(self, tool_id: str) -> bool:
        return self._tool_registry.enable_tool(tool_id)

    async def reset_server(self, server_name: str) -> None:
        await self._ensure_initialized()
        await self._connection_manager.reset_server(server_name)

    def get_server_status(
        self, server_name: str | None = None
    ) -> ServerStatus | dict[str, ServerStatus] | None:
        if server_name is not None:
            status = self._connection_manager.get_status(server_name)
            if status is None:
                return None
            return self._with_tool_counts(status)
        return {
            name: self._with_tool_counts(status)
            for name, status in self._connection_manager.get_all_statuses().items()
        }

    # ----------------------------- call tool -----------------------------

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        context: ToolCallContext | dict[str, Any],
    ) -> ToolCallResult:
        started = time.perf_counter()
        request_id = ""
        task_id: str | None = None
        agent_id: str | None = None
        error_category: str = ""

        def elapsed_ms() -> float:
            return round((time.perf_counter() - started) * 1000, 3)

        def failure(category: ErrorCategory, message: str, *, retryable: bool = False) -> ToolCallResult:
            nonlocal error_category
            error_category = category.value
            result = ToolCallResult(
                success=False,
                server_name=server_name,
                tool_name=tool_name,
                tool_id=f"{server_name}.{tool_name}",
                data=None,
                error=ToolCallError(
                    category=category, message=message, retryable=retryable
                ),
                duration_ms=elapsed_ms(),
                request_id=request_id,
                task_id=task_id,
                agent_id=agent_id,
            )
            self._log_call(
                request_id, task_id, agent_id, server_name, tool_name, False, result.duration_ms, error_category
            )
            return result

        # 上下文校验
        try:
            if isinstance(context, dict):
                request_id = str(context.get("request_id", "") or "")
                task_id = context.get("task_id")
                agent_id = context.get("agent_id")
                ctx = ToolCallContext.model_validate(context)
            elif isinstance(context, ToolCallContext):
                ctx = context
                request_id = ctx.request_id
                task_id = ctx.task_id
                agent_id = ctx.agent_id
            else:
                return failure(ErrorCategory.INVALID_ARGUMENT, "缺少可信调用上下文")
        except Exception as exc:  # noqa: BLE001 - pydantic 校验失败统一返回错误
            return failure(
                ErrorCategory.INVALID_ARGUMENT, f"可信调用上下文非法: {exc}"
            )
        request_id, task_id, agent_id = ctx.request_id, ctx.task_id, ctx.agent_id

        if not isinstance(arguments, dict):
            return failure(ErrorCategory.INVALID_ARGUMENT, "工具参数必须是 JSON 对象")

        # 确保已初始化并可发现工具（首次调用时自动连接发现）
        try:
            await self._ensure_initialized()
            server = self._server_registry.get(server_name)
            if (
                server is not None
                and server.enabled
                and not self._tool_registry.is_discovered(server_name)
            ):
                await self._discover_one(server_name)
        except MCPConfigError as exc:
            return failure(ErrorCategory.SERVER_UNAVAILABLE, str(exc))
        except MCPConnectorError as exc:
            return failure(exc.category, exc.message)

        # Tool Gateway 安全校验
        try:
            prepared = await self._gateway.validate(
                ctx, server_name, tool_name, arguments
            )
        except MCPConnectorError as exc:
            return failure(exc.category, exc.message)
        except Exception as exc:  # noqa: BLE001
            return failure(
                ErrorCategory.TOOL_EXECUTION_ERROR,
                f"Tool Gateway 校验异常: {type(exc).__name__}",
            )

        # 执行调用：仅对明确安全且幂等的只读操作做有限重试
        max_attempts = 1
        if (
            prepared.policy.level.value == "L1"
            and prepared.policy.is_idempotent
            and prepared.server.retry_read_only_max > 0
        ):
            max_attempts += min(prepared.server.retry_read_only_max, 2)

        last_exc: MCPConnectorError | None = None
        sdk_result: Any = None
        for attempt in range(1, max_attempts + 1):
            try:
                sdk_result = await self._connection_manager.call_tool(
                    server_name,
                    task_id=ctx.task_id,
                    tool_name=tool_name,
                    arguments=prepared.arguments,
                )
                last_exc = None
                break
            except MCPConnectorError as exc:
                last_exc = exc
                if (
                    attempt < max_attempts
                    and exc.category in _RETRYABLE_READ_CATEGORIES
                ):
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = MCPConnectorError(
                    ErrorCategory.TOOL_EXECUTION_ERROR,
                    f"工具执行异常: {type(exc).__name__}",
                )
                break

        if last_exc is not None:
            retryable = (
                last_exc.category in _RETRYABLE_READ_CATEGORIES
                and prepared.policy.level.value == "L1"
            )
            self._gateway.record_success(prepared, success=False)
            return failure(last_exc.category, last_exc.message, retryable=retryable)

        if self._is_error_result(sdk_result):
            message = self._extract_error_text(sdk_result) or "MCP Tool 返回执行错误"
            self._gateway.record_success(prepared, success=False)
            return failure(ErrorCategory.TOOL_EXECUTION_ERROR, message[:500])

        try:
            data = self._parse_tool_result(sdk_result)
            self._gateway.record_success(prepared, success=True)
        except Exception as exc:  # noqa: BLE001
            self._gateway.record_success(prepared, success=False)
            return failure(
                ErrorCategory.TOOL_EXECUTION_ERROR,
                f"解析工具返回结果失败: {type(exc).__name__}",
            )

        duration = elapsed_ms()
        error_category = ""
        self._log_call(
            request_id, task_id, agent_id, server_name, tool_name, True, duration, ""
        )
        return ToolCallResult(
            success=True,
            server_name=server_name,
            tool_name=tool_name,
            tool_id=f"{server_name}.{tool_name}",
            data=data,
            error=None,
            duration_ms=duration,
            request_id=request_id,
            task_id=task_id,
            agent_id=agent_id,
        )

    # ----------------------------- internals -----------------------------

    async def _ensure_initialized(self) -> None:
        if not self._initialized or self._closed:
            await self.initialize()

    async def _discover_one(self, server_name: str) -> DiscoveryResult:
        server = self._server_registry.get(server_name)
        if server is None:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"未注册的 MCP Server: {server_name}"
            )
        if not server.enabled:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"MCP Server 已禁用: {server_name}"
            )
        try:
            self._server_registry.ensure_supported_transport(server_name)
        except MCPConfigError as exc:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, str(exc)
            ) from exc

        scope_id = f"__discovery__:{uuid.uuid4().hex}"
        try:
            sdk_tools = await self._connection_manager.list_tools(
                server_name, task_id=scope_id
            )
        finally:
            await self._connection_manager.release_scope(scope_id)

        definitions = [
            build_tool_definition(server_name, sdk_tool) for sdk_tool in sdk_tools
        ]
        result = self._tool_registry.register_server_tools(server_name, definitions)
        if result.schema_changed:
            logger.warning(
                "mcp_tool_schema_changed server={} tools={}",
                server_name,
                result.schema_changed,
            )
        logger.info(
            "mcp_tools_discovered server={} total={} added={} removed={} schema_changed={}",
            server_name,
            len(result.tools),
            len(result.added),
            len(result.removed),
            len(result.schema_changed),
        )
        return result

    def _with_tool_counts(self, status: ServerStatus) -> ServerStatus:
        all_tools = self._tool_registry.list_server_tools(
            status.name, include_disabled=True
        )
        enabled_tools = [tool for tool in all_tools if tool.enabled]
        return status.model_copy(
            update={
                "discovered_tool_count": len(all_tools),
                "enabled_tool_count": len(enabled_tools),
            }
        )

    @staticmethod
    def _is_error_result(sdk_result: Any) -> bool:
        value = getattr(sdk_result, "is_error", None)
        if value is None:
            value = getattr(sdk_result, "isError", False)
        return bool(value)

    @staticmethod
    def _structured_content(sdk_result: Any) -> Any:
        value = getattr(sdk_result, "structured_content", None)
        if value is None:
            value = getattr(sdk_result, "structuredContent", None)
        return value

    @classmethod
    def _extract_error_text(cls, sdk_result: Any) -> str:
        texts: list[str] = []
        for block in getattr(sdk_result, "content", []) or []:
            if getattr(block, "type", None) == "text":
                text = getattr(block, "text", "")
                if text:
                    texts.append(str(text))
        if texts:
            return "\n".join(texts)
        structured = cls._structured_content(sdk_result)
        if structured is not None:
            return str(structured)
        return ""

    @staticmethod
    def _parse_tool_result(sdk_result: Any) -> dict[str, Any]:
        """正确处理 MCP 文本、结构化内容、资源与资源链接。"""
        content = getattr(sdk_result, "content", None) or []
        normalized: list[dict[str, Any]] = []
        texts: list[str] = []
        resources: list[dict[str, Any]] = []

        for block in content:
            if hasattr(block, "model_dump"):
                raw = block.model_dump(mode="json", exclude_none=True)
            elif isinstance(block, dict):
                raw = dict(block)
            else:
                raw = {"type": type(block).__name__, "value": str(block)}
            block_type = raw.get("type")
            if block_type == "text":
                text = str(raw.get("text", ""))
                normalized.append({"type": "text", "text": text})
                texts.append(text)
            elif block_type == "image":
                data = raw.get("data") or ""
                normalized.append(
                    {
                        "type": "image",
                        "mime_type": raw.get("mime_type") or raw.get("mimeType"),
                        "data_bytes": len(data),
                    }
                )
            elif block_type == "resource":
                resource = raw.get("resource") or {}
                uri = resource.get("uri")
                mime_type = resource.get("mime_type") or resource.get("mimeType")
                if "text" in resource:
                    item = {
                        "uri": uri,
                        "mime_type": mime_type,
                        "text": str(resource.get("text", "")),
                    }
                    resources.append(item)
                    normalized.append({"type": "resource", **item})
                else:
                    blob = resource.get("blob") or ""
                    item = {
                        "uri": uri,
                        "mime_type": mime_type,
                        "blob_size": len(blob),
                    }
                    resources.append(item)
                    normalized.append({"type": "resource", **item})
            elif block_type == "resource_link":
                item = {
                    "uri": raw.get("uri"),
                    "name": raw.get("name"),
                    "mime_type": raw.get("mime_type") or raw.get("mimeType"),
                    "description": raw.get("description"),
                }
                resources.append(item)
                normalized.append({"type": "resource_link", **item})
            else:
                normalized.append(raw)

        data: dict[str, Any] = {"content": normalized}
        if texts:
            data["text"] = "\n".join(texts)
        structured = MCPConnector._structured_content(sdk_result)
        if structured is not None:
            data["structured"] = structured
        if resources:
            data["resources"] = resources
        return data

    @staticmethod
    def _log_call(
        request_id: str,
        task_id: str | None,
        agent_id: str | None,
        server_name: str,
        tool_name: str,
        success: bool,
        duration_ms: float,
        error_category: str,
    ) -> None:
        # 仅记录调用元数据与错误类别，禁止输出参数、文件内容与业务数据。
        logger.info(
            "mcp_tool_call request_id={} task_id={} agent_id={} server={} tool={} status={} duration_ms={} error_category={}",
            request_id,
            task_id or "",
            agent_id or "",
            server_name,
            tool_name,
            "success" if success else "failed",
            duration_ms,
            error_category,
        )
