"""MCP Tool Gateway：独立于大模型的工具安全控制层。

调用工具前依次执行：
1. Server 启用状态检查
2. 工具白名单检查
3. Agent 权限检查
4. Tool Schema 参数校验
5. 文件路径及归属检查
6. 文件大小、调用次数及资源限制检查
7. 权限等级检查（L1/L2/L3，L3 返回 APPROVAL_REQUIRED）
"""

from __future__ import annotations

import copy
import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for

from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.permissions import PermissionPolicy
from app.mcp.schemas import (
    ApprovalDecision,
    ApprovalRequest,
    PathMode,
    PermissionLevel,
    ServerConfig,
    ToolCallContext,
    ToolDefinition,
    ToolPolicy,
)
from app.mcp.server_registry import ServerRegistry
from app.mcp.tool_registry import ToolRegistry
from app.mcp.workspace import ResolvedPath, WorkspaceLayout

ApprovalHandler = Callable[
    [ApprovalRequest], ApprovalDecision | Awaitable[ApprovalDecision]
]


@dataclass
class TaskAccessState:
    """单个业务任务的写入归属、调用计数与交付状态。"""

    task_id: str
    created_files: set[str] = field(default_factory=set)
    finalized: bool = False
    call_count: int = 0
    written_bytes: int = 0


@dataclass
class PreparedToolCall:
    server: ServerConfig
    tool: ToolDefinition
    policy: ToolPolicy
    arguments: dict[str, Any]
    task_state: TaskAccessState
    write_targets: list[tuple[str, bool]] = field(default_factory=list)
    write_bytes: int = 0

    @property
    def is_write(self) -> bool:
        return self.policy.level != PermissionLevel.L1 or self.policy.path_mode in {
            PathMode.CREATE,
            PathMode.MODIFY,
        }


class ToolGateway:
    def __init__(
        self,
        *,
        server_registry: ServerRegistry,
        permission_policy: PermissionPolicy,
        workspace: WorkspaceLayout,
        tool_registry: ToolRegistry,
        approval_handler: ApprovalHandler | None = None,
    ) -> None:
        self._servers = server_registry
        self._permissions = permission_policy
        self._workspace = workspace
        self._tools = tool_registry
        self._approval_handler = approval_handler
        self._task_states: dict[str, TaskAccessState] = {}

    @property
    def limits(self):
        return self._permissions.limits

    def get_task_state(self, task_id: str) -> TaskAccessState:
        state = self._task_states.get(task_id)
        if state is None:
            state = TaskAccessState(task_id=task_id)
            self._task_states[task_id] = state
        return state

    def finalize_task(self, task_id: str) -> None:
        state = self.get_task_state(task_id)
        state.finalized = True

    # ----------------------------- validation -----------------------------

    async def validate(
        self,
        context: ToolCallContext,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> PreparedToolCall:
        tool_id = f"{server_name}.{tool_name}"

        # 1. Server 启用状态检查
        server = self._servers.get(server_name)
        if server is None:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"未注册的 MCP Server: {server_name}"
            )
        if not server.enabled:
            raise MCPConnectorError(
                ErrorCategory.SERVER_UNAVAILABLE, f"MCP Server 已禁用: {server_name}"
            )

        # 2. 工具白名单检查（注册不等于授权，未配置权限默认禁止）
        tool = self._tools.get_tool(server_name, tool_name)
        if tool is None:
            raise MCPConnectorError(
                ErrorCategory.TOOL_NOT_FOUND, f"未注册的 MCP Tool: {tool_id}"
            )
        policy = self._permissions.get_tool_policy(tool_id)
        if policy is None or not policy.enabled or not tool.enabled:
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED,
                f"工具 {tool_id} 未启用或未配置权限（默认拒绝）",
            )

        # 3. Agent 权限检查
        if not self._permissions.is_agent_allowed(context.agent_id, tool_id):
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED,
                f"Agent {context.agent_id} 未被授权调用工具 {tool_id}",
            )

        # 4. Tool Schema 参数校验
        if not isinstance(arguments, dict):
            raise MCPConnectorError(
                ErrorCategory.INVALID_ARGUMENT, "工具参数必须是 JSON 对象"
            )
        try:
            args_json = json.dumps(
                arguments, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            )
        except (TypeError, ValueError) as exc:
            raise MCPConnectorError(
                ErrorCategory.INVALID_ARGUMENT, f"工具参数无法序列化为 JSON: {exc}"
            ) from exc
        args_bytes = len(args_json.encode("utf-8"))
        if args_bytes > self.limits.max_tool_arguments_bytes:
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED, "工具参数体积超过限制"
            )
        self._validate_schema(tool, arguments)

        # 5. 文件路径及归属检查（先完成全部路径校验与重写）
        normalized_args, resolved_paths = self._validate_paths(
            context=context,
            server=server,
            policy=policy,
            arguments=arguments,
        )

        # 6. 文件大小、调用次数及资源限制检查
        state = self.get_task_state(context.task_id)
        if state.finalized and policy.level != PermissionLevel.L1:
            raise MCPConnectorError(
                ErrorCategory.APPROVAL_REQUIRED,
                "任务已交付结束，修改交付文件需要审批",
            )
        self._check_resource_limits(
            state=state,
            policy=policy,
            resolved_paths=resolved_paths,
            normalized_args=normalized_args,
            args_bytes=args_bytes,
        )

        # 7. 权限等级检查
        if server.access_mode == "read_only" and policy.level != PermissionLevel.L1:
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED,
                f"Server {server_name} 为只读模式，禁止写操作",
            )

        if policy.level == PermissionLevel.L3:
            approved = await self._request_l3_approval(
                context=context,
                server=server,
                tool=tool,
                policy=policy,
                arguments=normalized_args,
            )
            if not approved:
                raise MCPConnectorError(
                    ErrorCategory.APPROVAL_REQUIRED,
                    f"高风险操作 {tool_id} 需要人工审批，V1.0 不自动执行",
                )

        if state.call_count >= self.limits.max_calls_per_task:
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED, "超过单任务工具调用次数限制"
            )
        state.call_count += 1

        write_targets: list[tuple[str, bool]] = []
        write_bytes = 0
        if policy.path_mode in {PathMode.CREATE, PathMode.MODIFY}:
            write_targets = [
                (str(item.resolved), item.existed) for item in resolved_paths
            ]
            write_bytes = args_bytes
        elif policy.level != PermissionLevel.L1:
            write_bytes = args_bytes

        return PreparedToolCall(
            server=server,
            tool=tool,
            policy=policy,
            arguments=normalized_args,
            task_state=state,
            write_targets=write_targets,
            write_bytes=write_bytes,
        )

    def _validate_schema(self, tool: ToolDefinition, arguments: dict[str, Any]) -> None:
        schema = tool.input_schema or {"type": "object"}
        try:
            validator_cls = validator_for(schema, default=Draft202012Validator)
            validator_cls.check_schema(schema)
            validator = validator_cls(schema)
        except SchemaError as exc:
            raise MCPConnectorError(
                ErrorCategory.TOOL_EXECUTION_ERROR,
                f"工具 {tool.id} 的输入 Schema 非法: {exc.message}",
            ) from exc
        errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
        if errors:
            first = errors[0]
            location = ".".join(str(part) for part in first.path) or "$"
            raise MCPConnectorError(
                ErrorCategory.INVALID_ARGUMENT,
                f"工具参数校验失败 ({location}): {first.message}",
            )

    def _validate_paths(
        self,
        *,
        context: ToolCallContext,
        server: ServerConfig,
        policy: ToolPolicy,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any], list[ResolvedPath]]:
        normalized = copy.deepcopy(arguments)
        if not policy.path_args:
            return normalized, []

        resolved_items: list[ResolvedPath] = []
        total_paths = 0
        for arg_name in policy.path_args:
            if arg_name not in normalized:
                continue
            value = normalized[arg_name]
            if isinstance(value, list):
                raw_values = value
            else:
                raw_values = [value]
            total_paths += len(raw_values)
            if total_paths > self.limits.max_paths_per_call:
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED, "单次调用路径数量超过限制"
                )
            resolved_list: list[str] = []
            for raw_path in raw_values:
                if not isinstance(raw_path, str):
                    raise MCPConnectorError(
                        ErrorCategory.INVALID_ARGUMENT,
                        f"路径参数 {arg_name} 必须为字符串",
                    )
                resolved = self._workspace.resolve_path(
                    raw_path,
                    scope_names=server.workspace_scope,
                    task_id=context.task_id,
                )
                self._check_path_mode(
                    resolved=resolved,
                    policy=policy,
                    task_state=self.get_task_state(context.task_id),
                )
                resolved_list.append(str(resolved.resolved))
                resolved_items.append(resolved)
            normalized[arg_name] = resolved_list if isinstance(value, list) else resolved_list[0]
        return normalized, resolved_items

    def _check_path_mode(
        self,
        *,
        resolved: ResolvedPath,
        policy: ToolPolicy,
        task_state: TaskAccessState,
    ) -> None:
        mode = policy.path_mode
        if mode == PathMode.NONE:
            return

        if mode == PathMode.READ:
            if resolved.is_file and resolved.existed:
                size = resolved.resolved.stat().st_size
                if size > self.limits.max_file_size_bytes:
                    raise MCPConnectorError(
                        ErrorCategory.PERMISSION_DENIED,
                        "读取文件超过大小限制",
                    )
            return

        if mode == PathMode.CREATE:
            if resolved.zone == "input":
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED,
                    "原始输入文件不可被修改或覆盖",
                )
            if resolved.is_symlink:
                raise MCPConnectorError(
                    ErrorCategory.PATH_OUT_OF_SCOPE, "禁止通过符号链接创建或写入文件"
                )
            if resolved.zone == "output" and resolved.existed:
                raise MCPConnectorError(
                    ErrorCategory.APPROVAL_REQUIRED,
                    "目标交付文件已存在，覆盖已有交付文件需要审批",
                )
            if resolved.existed and not resolved.is_file:
                raise MCPConnectorError(
                    ErrorCategory.INVALID_ARGUMENT, "写入目标路径不是普通文件"
                )
            if resolved.zone == "temp":
                self._workspace.ensure_task_temp(task_state.task_id)
            return

        if mode == PathMode.MODIFY:
            if resolved.zone == "input":
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED, "原始输入文件为只读，禁止修改"
                )
            if resolved.is_symlink:
                raise MCPConnectorError(
                    ErrorCategory.PATH_OUT_OF_SCOPE, "禁止通过符号链接修改文件"
                )
            if not resolved.existed:
                raise MCPConnectorError(
                    ErrorCategory.INVALID_ARGUMENT,
                    "目标文件不存在；请先创建该文件再写入",
                )
            if not resolved.is_file:
                raise MCPConnectorError(
                    ErrorCategory.INVALID_ARGUMENT, "写入目标路径不是普通文件"
                )
            if resolved.zone == "output":
                if task_state.finalized:
                    raise MCPConnectorError(
                        ErrorCategory.APPROVAL_REQUIRED,
                        "任务交付结束后修改交付文件需要审批",
                    )
                if str(resolved.resolved) not in task_state.created_files:
                    raise MCPConnectorError(
                        ErrorCategory.APPROVAL_REQUIRED,
                        "禁止直接覆盖已有交付文件，修改需要审批",
                    )
            elif resolved.zone == "temp":
                self._workspace.ensure_task_temp(task_state.task_id)
            return

    def _check_resource_limits(
        self,
        *,
        state: TaskAccessState,
        policy: ToolPolicy,
        resolved_paths: list[ResolvedPath],
        normalized_args: dict[str, Any],
        args_bytes: int,
    ) -> None:
        if state.call_count >= self.limits.max_calls_per_task:
            raise MCPConnectorError(
                ErrorCategory.PERMISSION_DENIED, "超过单任务工具调用次数限制"
            )
        if policy.path_mode == PathMode.READ:
            total_size = 0
            for item in resolved_paths:
                if item.existed and item.is_file:
                    total_size += item.resolved.stat().st_size
            if total_size > self.limits.max_file_size_bytes:
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED, "本次读取文件总大小超过限制"
                )
        if policy.level != PermissionLevel.L1:
            if args_bytes > self.limits.max_write_file_size_bytes:
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED, "写入数据体积超过单文件限制"
                )
            if state.written_bytes + args_bytes > self.limits.max_total_written_bytes_per_task:
                raise MCPConnectorError(
                    ErrorCategory.PERMISSION_DENIED, "超过单任务累计写入数据量限制"
                )

    async def _request_l3_approval(
        self,
        *,
        context: ToolCallContext,
        server: ServerConfig,
        tool: ToolDefinition,
        policy: ToolPolicy,
        arguments: dict[str, Any],
    ) -> bool:
        if self._approval_handler is None:
            return False
        request = ApprovalRequest(
            context=context,
            server_name=server.name,
            tool_name=tool.name,
            tool_id=tool.id,
            permission_level=policy.level,
            arguments=arguments,
            reason="L3 高风险操作",
        )
        try:
            decision = self._approval_handler(request)
            if inspect.isawaitable(decision):
                decision = await decision
        except Exception:  # noqa: BLE001 - 审批扩展异常一律视为未批准
            return False
        return decision == ApprovalDecision.APPROVED

    # ----------------------------- post execution -----------------------------

    def record_success(self, prepared: PreparedToolCall, *, success: bool) -> None:
        if not success:
            return
        state = prepared.task_state
        if prepared.is_write:
            state.written_bytes += prepared.write_bytes
            for path_str, existed_before in prepared.write_targets:
                if existed_before:
                    continue
                if Path(path_str).exists():
                    state.created_files.add(path_str)
