"""MCP Tool Registry：动态工具发现结果、Schema 缓存与启停管理。

工具注册不等于授权：注册表保存真实工具定义，但工具是否可调用还需要
权限白名单与 Agent 授权的双重校验，未配置权限的工具默认禁止调用。
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from app.mcp.permissions import PermissionPolicy
from app.mcp.schemas import DiscoveryResult, ToolDefinition


def _canonical_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    if not schema:
        return {"type": "object"}
    return schema


def compute_schema_hash(input_schema: dict[str, Any] | None) -> str:
    canonical = json.dumps(
        _canonical_schema(input_schema),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_tool_definition(server_name: str, sdk_tool: Any, *, discovered_at: float | None = None) -> ToolDefinition:
    """把 MCP SDK 返回的 Tool 定义转换为内部稳定结构（兼容 1.x/2.x 字段命名）。"""
    name = str(getattr(sdk_tool, "name", "")).strip()
    input_schema = _canonical_schema(
        getattr(sdk_tool, "input_schema", None)
        or getattr(sdk_tool, "inputSchema", None)
    )
    output_schema = getattr(sdk_tool, "output_schema", None) or getattr(
        sdk_tool, "outputSchema", None
    )
    annotations_obj = getattr(sdk_tool, "annotations", None)
    if annotations_obj is None:
        annotations: dict[str, Any] = {}
    elif hasattr(annotations_obj, "model_dump"):
        annotations = annotations_obj.model_dump(mode="json", exclude_none=True)
    elif isinstance(annotations_obj, dict):
        annotations = dict(annotations_obj)
    else:
        annotations = {}
    return ToolDefinition(
        id=f"{server_name}.{name}",
        server_name=server_name,
        name=name,
        title=getattr(sdk_tool, "title", None),
        description=str(getattr(sdk_tool, "description", "") or ""),
        input_schema=input_schema,
        output_schema=output_schema if isinstance(output_schema, dict) else None,
        annotations=annotations,
        schema_hash=compute_schema_hash(input_schema),
        enabled=False,
        discovered_at=discovered_at or time.time(),
    )


class ToolRegistry:
    def __init__(self, permission_policy: PermissionPolicy) -> None:
        self._permissions = permission_policy
        self._tools: dict[str, ToolDefinition] = {}
        self._runtime_disabled: set[str] = set()
        self._discovered_servers: set[str] = set()

    def _is_policy_enabled(self, tool_id: str) -> bool:
        policy = self._permissions.get_tool_policy(tool_id)
        return policy is not None and policy.enabled

    def _refresh_enabled_flag(self, tool: ToolDefinition) -> None:
        tool.enabled = (
            self._is_policy_enabled(tool.id) and tool.id not in self._runtime_disabled
        )

    def register_server_tools(
        self, server_name: str, tools: list[ToolDefinition]
    ) -> DiscoveryResult:
        now = time.time()
        deduped: dict[str, ToolDefinition] = {}
        for tool in tools:
            tool.server_name = server_name
            tool.id = f"{server_name}.{tool.name}"
            tool.discovered_at = now
            self._refresh_enabled_flag(tool)
            deduped[tool.id] = tool

        existing_ids = {
            tool_id for tool_id, tool in self._tools.items() if tool.server_name == server_name
        }
        new_ids = set(deduped)

        added = sorted(new_ids - existing_ids)
        removed = sorted(existing_ids - new_ids)
        schema_changed: list[str] = []
        unchanged: list[str] = []

        for tool_id in sorted(new_ids & existing_ids):
            old = self._tools[tool_id]
            new = deduped[tool_id]
            if old.schema_hash != new.schema_hash:
                schema_changed.append(tool_id)
            else:
                unchanged.append(tool_id)

        for tool_id in removed:
            self._tools.pop(tool_id, None)
            self._runtime_disabled.discard(tool_id)

        for tool_id, tool in deduped.items():
            self._tools[tool_id] = tool

        self._discovered_servers.add(server_name)
        return DiscoveryResult(
            server_name=server_name,
            added=added,
            removed=removed,
            schema_changed=schema_changed,
            unchanged=unchanged,
            tools=[deduped[key] for key in sorted(deduped)],
        )

    def is_discovered(self, server_name: str) -> bool:
        return server_name in self._discovered_servers

    def clear_server(self, server_name: str) -> None:
        for tool_id in [tid for tid, tool in self._tools.items() if tool.server_name == server_name]:
            self._tools.pop(tool_id, None)
        self._discovered_servers.discard(server_name)

    def get_tool(self, server_name: str, tool_name: str) -> ToolDefinition | None:
        return self._tools.get(f"{server_name}.{tool_name}")

    def get_tool_by_id(self, tool_id: str) -> ToolDefinition | None:
        return self._tools.get(tool_id)

    def list_server_tools(
        self, server_name: str, *, include_disabled: bool = False
    ) -> list[ToolDefinition]:
        tools = [tool for tool in self._tools.values() if tool.server_name == server_name]
        if not include_disabled:
            tools = [tool for tool in tools if tool.enabled]
        return sorted(tools, key=lambda item: item.id)

    def list_agent_tools(self, agent_id: str) -> list[ToolDefinition]:
        authorized: list[ToolDefinition] = []
        for tool_id in self._permissions.get_agent_allowed_tool_ids(agent_id):
            tool = self._tools.get(tool_id)
            if tool is not None and tool.enabled:
                authorized.append(tool)
        return authorized

    def disable_tool(self, tool_id: str) -> bool:
        tool = self._tools.get(tool_id)
        if tool is None:
            return False
        self._runtime_disabled.add(tool_id)
        tool.enabled = False
        return True

    def enable_tool(self, tool_id: str) -> bool:
        tool = self._tools.get(tool_id)
        if tool is None:
            return False
        if not self._is_policy_enabled(tool_id):
            # 未配置权限白名单的工具不允许被启用
            return False
        self._runtime_disabled.discard(tool_id)
        tool.enabled = True
        return True

    def all_tools(self) -> list[ToolDefinition]:
        return sorted(self._tools.values(), key=lambda item: item.id)
