"""MCP Connector 配置契约与统一数据结构。"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.mcp.errors import ErrorCategory


# ----------------------------- Server 配置 -----------------------------


class TransportType(str, Enum):
    STDIO = "stdio"
    STREAMABLE_HTTP = "streamable_http"


ACCESS_MODES = ("read_only", "read_write")
WORKSPACE_SCOPES = ("input", "output", "temp")

# 受控环境变量禁止覆盖的敏感键（防止配置层被滥用为注入入口）。
FORBIDDEN_ENV_KEYS = {
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "NODE_OPTIONS",
    "BASH_ENV",
    "ENV",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
}
FORBIDDEN_ENV_PREFIXES = ("DYLD_",)


class ServerConfig(BaseModel):
    """单个 MCP Server 的可信服务端配置。"""

    name: str
    enabled: bool = True
    transport: TransportType = TransportType.STDIO

    # stdio 启动参数（可信服务端配置，禁止模型/普通用户修改）
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None

    # 预留 Streamable HTTP 扩展字段，V1.0 不实现 HTTP 连接。
    url: str | None = None

    connect_timeout_seconds: float = 30.0
    call_timeout_seconds: float = 30.0
    max_concurrency: int = 4
    workspace_scope: list[str] = Field(default_factory=lambda: ["input", "output", "temp"])
    access_mode: Literal["read_only", "read_write"] = "read_write"
    max_connect_failures: int = 2
    retry_read_only_max: int = 1

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("server.name 不能为空")
        import re

        if not re.fullmatch(r"[a-z][a-z0-9_]*", value):
            raise ValueError(
                "server.name 只能由小写字母、数字和下划线组成，且必须以字母开头"
            )
        if "." in value:
            raise ValueError("server.name 不能包含点号，点号作为工具标识分隔符保留")
        return value

    @field_validator("command")
    @classmethod
    def _validate_command(cls, value: str) -> str:
        value = value.strip()
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError("server.command 不得包含空字节或换行")
        return value

    @field_validator("args")
    @classmethod
    def _validate_args(cls, value: list[str]) -> list[str]:
        for item in value:
            if "\x00" in item:
                raise ValueError("server.args 不得包含空字节")
        return value

    @field_validator("env")
    @classmethod
    def _validate_env(cls, value: dict[str, str]) -> dict[str, str]:
        import re

        for key, val in value.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError(f"非法环境变量名: {key}")
            if key.upper() in FORBIDDEN_ENV_KEYS or key.upper().startswith(
                FORBIDDEN_ENV_PREFIXES
            ):
                raise ValueError(f"环境变量 {key} 属于禁止覆盖的敏感键")
            if "\x00" in val or "\n" in val or "\r" in val:
                raise ValueError(f"环境变量 {key} 的值不得包含空字节或换行")
        return value

    @field_validator("connect_timeout_seconds", "call_timeout_seconds")
    @classmethod
    def _validate_positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("超时时间必须大于 0")
        return value

    @field_validator("max_concurrency", "max_connect_failures")
    @classmethod
    def _validate_positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("并发限制与失败阈值必须不小于 1")
        return value

    @field_validator("retry_read_only_max")
    @classmethod
    def _validate_retry(cls, value: int) -> int:
        if value < 0 or value > 3:
            raise ValueError("只读重试次数必须在 0~3 之间，禁止无限重试")
        return value

    @field_validator("workspace_scope")
    @classmethod
    def _validate_scope(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("workspace_scope 不能为空")
        invalid = [item for item in value if item not in WORKSPACE_SCOPES]
        if invalid:
            raise ValueError(
                f"workspace_scope 仅支持 {list(WORKSPACE_SCOPES)}，非法值: {invalid}"
            )
        # 去重并保持顺序
        return list(dict.fromkeys(value))

    @field_validator("cwd")
    @classmethod
    def _validate_cwd(cls, value: str | None) -> str | None:
        if value is not None and ("\x00" in value or "\n" in value):
            raise ValueError("server.cwd 非法")
        return value

    @model_validator(mode="after")
    def _validate_transport(self) -> "ServerConfig":
        if self.transport == TransportType.STDIO:
            if not self.command:
                raise ValueError("stdio Server 必须配置 command")
        else:
            # 预留扩展：配置校验允许显式声明，但连接器 V1.0 会拒绝启动。
            if not self.url:
                raise ValueError("streamable_http Server 必须配置 url")
        return self


class WorkspaceConfig(BaseModel):
    """文件工作区目录结构配置。"""

    root: str = "workspace"
    input_dir: str = "input"
    output_dir: str = "output"
    temp_dir: str = "temp"

    @field_validator("root", "input_dir", "output_dir", "temp_dir")
    @classmethod
    def _validate_relative_name(cls, value: str, info) -> str:
        value = value.strip()
        if not value:
            raise ValueError(f"workspace.{info.field_name} 不能为空")
        if "\x00" in value:
            raise ValueError(f"workspace.{info.field_name} 非法")
        path = value.replace("\\", "/")
        if ".." in path.split("/"):
            raise ValueError(f"workspace.{info.field_name} 不得包含路径穿越")
        return value

    @model_validator(mode="after")
    def _validate_unique_dirs(self) -> "WorkspaceConfig":
        names = [self.input_dir, self.output_dir, self.temp_dir]
        if len(set(names)) != len(names):
            raise ValueError("input_dir/output_dir/temp_dir 不得相同")
        return self


class MCPConfig(BaseModel):
    version: int = 1
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    servers: dict[str, ServerConfig] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _inject_server_names(cls, data: Any) -> Any:
        if isinstance(data, dict):
            servers = data.get("servers")
            if isinstance(servers, dict):
                normalized = {}
                for key, value in servers.items():
                    if isinstance(value, dict) and not value.get("name"):
                        value = {**value, "name": key}
                    normalized[key] = value
                data = {**data, "servers": normalized}
        return data

    @model_validator(mode="after")
    def _validate_servers(self) -> "MCPConfig":
        for key, server in self.servers.items():
            if key != server.name:
                raise ValueError(
                    f"servers 键名 {key!r} 必须与 server.name {server.name!r} 一致"
                )
        return self


# ----------------------------- 权限配置 -----------------------------


class PermissionLevel(str, Enum):
    """L1 只读 / L2 受限写入 / L3 高风险操作。"""

    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class PathMode(str, Enum):
    """路径参数的安全语义。"""

    NONE = "none"  # 仅做工作区范围校验
    READ = "read"  # 只读访问
    CREATE = "create"  # 创建新文件，禁止覆盖已有交付文件
    MODIFY = "modify"  # 仅修改当前任务创建的文件


class LimitsConfig(BaseModel):
    max_calls_per_task: int = 200
    max_file_size_bytes: int = 50 * 1024 * 1024
    max_write_file_size_bytes: int = 100 * 1024 * 1024
    max_total_written_bytes_per_task: int = 200 * 1024 * 1024
    max_tool_arguments_bytes: int = 1 * 1024 * 1024
    max_paths_per_call: int = 32

    @field_validator(
        "max_calls_per_task",
        "max_file_size_bytes",
        "max_write_file_size_bytes",
        "max_total_written_bytes_per_task",
        "max_tool_arguments_bytes",
        "max_paths_per_call",
    )
    @classmethod
    def _validate_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("资源限制必须大于 0")
        return value


class ToolPolicy(BaseModel):
    """单个工具的白名单与权限策略。未配置的工具默认禁止调用。"""

    enabled: bool = True
    level: PermissionLevel = PermissionLevel.L1
    path_mode: PathMode = PathMode.NONE
    path_args: list[str] = Field(default_factory=list)
    idempotent: bool | None = None

    @field_validator("path_args")
    @classmethod
    def _validate_path_args(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @property
    def is_idempotent(self) -> bool:
        if self.idempotent is not None:
            return self.idempotent
        return self.level == PermissionLevel.L1


class ServerToolPolicies(BaseModel):
    tools: dict[str, ToolPolicy] = Field(default_factory=dict)


class AgentPolicy(BaseModel):
    description: str = ""
    allowed_tools: list[str] = Field(default_factory=list)


class MCPPermissionsConfig(BaseModel):
    version: int = 1
    default_policy: Literal["deny"] = "deny"
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    servers: dict[str, ServerToolPolicies] = Field(default_factory=dict)
    agents: dict[str, AgentPolicy] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_tool_references(self) -> "MCPPermissionsConfig":
        known: set[str] = set()
        for server_name, server_policy in self.servers.items():
            for tool_name in server_policy.tools:
                if not tool_name or "." in tool_name:
                    raise ValueError(
                        f"工具名 {tool_name!r} 非法：工具名本身不得包含点号"
                    )
                known.add(f"{server_name}.{tool_name}")

        for agent_id, agent in self.agents.items():
            if not agent_id.strip():
                raise ValueError("agent 标识不能为空")
            for tool_id in agent.allowed_tools:
                if tool_id not in known:
                    raise ValueError(
                        f"Agent {agent_id} 引用了未在 servers.*.tools 中定义的工具: {tool_id}"
                    )
        return self


# ----------------------------- 运行时数据结构 -----------------------------


class ServerState(str, Enum):
    DISABLED = "disabled"
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    FAILED = "failed"
    CLOSED = "closed"


class ToolCallContext(BaseModel):
    """可信调用上下文（由业务层注入，不允许模型伪造）。"""

    request_id: str
    task_id: str
    agent_id: str
    user_id: str | None = None

    @field_validator("request_id", "task_id", "agent_id")
    @classmethod
    def _require_text(cls, value: str, info) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError(f"context.{info.field_name} 不能为空")
        if len(value) > 256:
            raise ValueError(f"context.{info.field_name} 过长")
        return value


class ToolCallError(BaseModel):
    category: ErrorCategory
    message: str
    retryable: bool = False


class ToolCallResult(BaseModel):
    success: bool
    server_name: str
    tool_name: str
    data: dict[str, Any] | None = None
    error: ToolCallError | None = None
    duration_ms: float
    request_id: str
    tool_id: str | None = None
    task_id: str | None = None
    agent_id: str | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> "ToolCallResult":
        if self.success and self.error is not None:
            raise ValueError("success=True 时不能同时返回 error")
        if not self.success and self.error is None:
            raise ValueError("success=False 时必须返回 error")
        return self


class ToolDefinition(BaseModel):
    """从 MCP Server 动态发现的真实工具定义。"""

    id: str
    server_name: str
    name: str
    title: str | None = None
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] = Field(default_factory=dict)
    schema_hash: str
    enabled: bool = False
    discovered_at: float


class DiscoveryResult(BaseModel):
    server_name: str
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    schema_changed: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    tools: list[ToolDefinition] = Field(default_factory=list)


class ServerStatus(BaseModel):
    name: str
    enabled: bool
    state: ServerState
    transport: TransportType
    access_mode: str
    active_connections: int = 0
    connect_failures: int = 0
    circuit_open: bool = False
    connected_at: float | None = None
    last_error_category: str | None = None
    last_error: str | None = None
    discovered_tool_count: int = 0
    enabled_tool_count: int = 0


class ApprovalDecision(str, Enum):
    APPROVED = "approved"
    DENIED = "denied"
    REQUIRES_APPROVAL = "requires_approval"


class ApprovalRequest(BaseModel):
    """预留 LangGraph Human-in-the-loop 审批扩展接口的请求结构。"""

    context: ToolCallContext
    server_name: str
    tool_name: str
    tool_id: str
    permission_level: PermissionLevel
    arguments: dict[str, Any]
    reason: str
