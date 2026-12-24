"""MCP 工具权限配置加载与查询（默认拒绝）。"""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from app.mcp.errors import MCPConfigError
from app.mcp.schemas import (
    AgentPolicy,
    LimitsConfig,
    MCPPermissionsConfig,
    PermissionLevel,
    ToolPolicy,
)
from app.mcp.server_registry import PROJECT_ROOT, _load_yaml_mapping

DEFAULT_MCP_PERMISSIONS_CONFIG = PROJECT_ROOT / "conf" / "mcp_permissions.yaml"


def load_mcp_permissions(config_path: Path | None = None) -> MCPPermissionsConfig:
    path = (
        Path(config_path) if config_path is not None else DEFAULT_MCP_PERMISSIONS_CONFIG
    )
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    raw = _load_yaml_mapping(path)
    try:
        return MCPPermissionsConfig.model_validate(raw)
    except ValidationError as exc:
        raise MCPConfigError(f"MCP 权限配置校验失败 ({path}):\n{exc}") from exc


class PermissionPolicy:
    """提供工具白名单、Agent 授权查询；未配置的工具/Agent 一律拒绝。"""

    def __init__(self, config: MCPPermissionsConfig) -> None:
        self._config = config

    @property
    def config(self) -> MCPPermissionsConfig:
        return self._config

    @property
    def limits(self) -> LimitsConfig:
        return self._config.limits

    def get_tool_policy(self, tool_id: str) -> ToolPolicy | None:
        server_name, sep, tool_name = tool_id.partition(".")
        if not sep or not server_name or not tool_name:
            return None
        server_policy = self._config.servers.get(server_name)
        if server_policy is None:
            return None
        return server_policy.tools.get(tool_name)

    def is_tool_in_whitelist(self, tool_id: str) -> bool:
        policy = self.get_tool_policy(tool_id)
        return policy is not None and policy.enabled

    def get_agent_policy(self, agent_id: str) -> AgentPolicy | None:
        return self._config.agents.get(agent_id)

    def is_agent_known(self, agent_id: str) -> bool:
        return agent_id in self._config.agents

    def is_agent_allowed(self, agent_id: str, tool_id: str) -> bool:
        agent = self._config.agents.get(agent_id)
        if agent is None:
            return False
        return tool_id in agent.allowed_tools

    def get_agent_allowed_tool_ids(self, agent_id: str) -> list[str]:
        agent = self._config.agents.get(agent_id)
        if agent is None:
            return []
        return [tool_id for tool_id in agent.allowed_tools if self.is_tool_in_whitelist(tool_id)]

    def configured_tool_ids(self) -> set[str]:
        result: set[str] = set()
        for server_name, server_policy in self._config.servers.items():
            for tool_name in server_policy.tools:
                result.add(f"{server_name}.{tool_name}")
        return result

    def required_level(self, tool_id: str) -> PermissionLevel | None:
        policy = self.get_tool_policy(tool_id)
        return policy.level if policy else None
