"""MCP Server 配置加载与注册表（配置驱动、默认拒绝）。"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.mcp.errors import MCPConfigError
from app.mcp.schemas import MCPConfig, ServerConfig, TransportType

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MCP_SERVERS_CONFIG = PROJECT_ROOT / "conf" / "mcp_servers.yaml"

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ALLOWED_PLACEHOLDERS = {"project_root", "workspace_root"}


def _load_yaml_mapping(path: Path) -> dict:
    if not path.is_file():
        raise MCPConfigError(f"MCP 配置文件不存在: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise MCPConfigError(f"MCP 配置文件解析失败 ({path}): {exc}") from exc
    if raw is None:
        raise MCPConfigError(f"MCP 配置文件为空: {path}")
    if not isinstance(raw, dict):
        raise MCPConfigError(f"MCP 配置文件格式错误 ({path}): 顶层必须是映射")
    return raw


def _validate_placeholders(value: str, field_name: str) -> None:
    for match in _PLACEHOLDER_RE.finditer(value):
        name = match.group(1)
        if name not in _ALLOWED_PLACEHOLDERS:
            raise MCPConfigError(
                f"MCP 配置字段 {field_name} 使用了未知占位符 {{{name}}}，"
                f"仅支持 {sorted(_ALLOWED_PLACEHOLDERS)}"
            )


def load_mcp_config(config_path: Path | None = None) -> MCPConfig:
    """加载并校验 conf/mcp_servers.yaml。配置错误必须显式失败，禁止静默降级。"""
    path = Path(config_path) if config_path is not None else DEFAULT_MCP_SERVERS_CONFIG
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    raw = _load_yaml_mapping(path)
    try:
        config = MCPConfig.model_validate(raw)
    except ValidationError as exc:
        raise MCPConfigError(f"MCP Server 配置校验失败 ({path}):\n{exc}") from exc
    return config


class ServerRegistry:
    """保存已校验的 Server 配置，并统一解析可信路径占位符。"""

    def __init__(
        self,
        config: MCPConfig,
        *,
        project_root: Path | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        self._config = config
        self._project_root = (project_root or PROJECT_ROOT).resolve()

        if workspace_root is not None:
            root = Path(workspace_root).expanduser().resolve()
        else:
            configured = Path(config.workspace.root).expanduser()
            root = configured if configured.is_absolute() else self._project_root / configured
            root = root.resolve()
        self._workspace_root = root

        self._servers: dict[str, ServerConfig] = {}
        for name, server in config.servers.items():
            self._servers[name] = self._resolve_server(server)

    @property
    def config(self) -> MCPConfig:
        return self._config

    @property
    def project_root(self) -> Path:
        return self._project_root

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    def _substitute(self, value: str, field_name: str) -> str:
        _validate_placeholders(value, field_name)
        return value.replace("{project_root}", str(self._project_root)).replace(
            "{workspace_root}", str(self._workspace_root)
        )

    def _resolve_server(self, server: ServerConfig) -> ServerConfig:
        resolved_args = [
            self._substitute(arg, f"servers.{server.name}.args") for arg in server.args
        ]
        resolved_env = {
            key: self._substitute(val, f"servers.{server.name}.env.{key}")
            for key, val in server.env.items()
        }
        resolved_cwd = (
            self._substitute(server.cwd, f"servers.{server.name}.cwd")
            if server.cwd is not None
            else None
        )
        command = self._substitute(server.command, f"servers.{server.name}.command")
        return server.model_copy(
            update={
                "command": command,
                "args": resolved_args,
                "env": resolved_env,
                "cwd": resolved_cwd,
            }
        )

    def list_servers(self, *, include_disabled: bool = True) -> list[ServerConfig]:
        servers = list(self._servers.values())
        if not include_disabled:
            servers = [item for item in servers if item.enabled]
        return servers

    def get(self, server_name: str) -> ServerConfig | None:
        return self._servers.get(server_name)

    def get_enabled(self, server_name: str) -> ServerConfig | None:
        server = self._servers.get(server_name)
        if server is None or not server.enabled:
            return None
        return server

    def is_enabled(self, server_name: str) -> bool:
        return self.get_enabled(server_name) is not None

    def command_preview(self, server_name: str) -> str:
        """只返回可安全记录的命令名与版本参数，不输出环境变量值。"""
        server = self._servers[server_name]
        return " ".join([server.command, *server.args[:3]])

    def ensure_supported_transport(self, server_name: str) -> ServerConfig:
        server = self._servers.get(server_name)
        if server is None:
            raise MCPConfigError(f"未注册的 MCP Server: {server_name}")
        if server.transport != TransportType.STDIO:
            raise MCPConfigError(
                f"Server {server_name} 使用 transport={server.transport.value}；"
                "V1.0 仅实现 stdio，Streamable HTTP 仅预留配置与扩展位"
            )
        return server
