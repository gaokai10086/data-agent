"""MCP Connector 测试公共辅助：构造临时配置、权限与模拟工具定义。"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.mcp.schemas import (
    LimitsConfig,
    MCPConfig,
    MCPPermissionsConfig,
    ServerConfig,
    TransportType,
)
from app.mcp.tool_registry import build_tool_definition

FAKE_SERVER_SCRIPT = Path(__file__).parent / "mcp_fixtures" / "fake_mcp_server.py"

FAKE_TOOL_SPECS: dict[str, tuple[dict[str, Any], list[str]]] = {
    "ping": (
        {"type": "object", "properties": {}},
        [],
    ),
    "echo": (
        {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        ["text"],
    ),
    "slow_write": (
        {
            "type": "object",
            "properties": {"duration": {"type": "number"}},
        },
        [],
    ),
    "slow_read": (
        {
            "type": "object",
            "properties": {"duration": {"type": "number"}},
        },
        [],
    ),
    "fail_tool": (
        {"type": "object", "properties": {}},
        [],
    ),
    "create_note": (
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        ["path"],
    ),
    "edit_note": (
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        ["path"],
    ),
    "read_note": (
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        ["path"],
    ),
    "delete_note": (
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        ["path"],
    ),
}


def make_server_config(
    name: str = "fake",
    *,
    log_file: Path | None = None,
    pid_file: Path | None = None,
    call_timeout: float = 5.0,
    connect_timeout: float = 10.0,
    max_concurrency: int = 2,
    max_connect_failures: int = 2,
    retry_read_only_max: int = 0,
    access_mode: str = "read_write",
    enabled: bool = True,
    mode: str = "normal",
    command: str | None = None,
    args: list[str] | None = None,
    env_extra: dict[str, str] | None = None,
) -> ServerConfig:
    env: dict[str, str] = {}
    if log_file is not None:
        env["FAKE_MCP_CALL_LOG"] = str(log_file)
    if pid_file is not None:
        env["FAKE_MCP_PID_FILE"] = str(pid_file)
    if env_extra:
        env.update(env_extra)
    if args is None:
        args = [str(FAKE_SERVER_SCRIPT), "--name", name, "--mode", mode]
    return ServerConfig(
        name=name,
        enabled=enabled,
        transport=TransportType.STDIO,
        command=command or sys.executable,
        args=args,
        env=env,
        connect_timeout_seconds=connect_timeout,
        call_timeout_seconds=call_timeout,
        max_concurrency=max_concurrency,
        workspace_scope=["input", "output", "temp"],
        access_mode=access_mode,
        max_connect_failures=max_connect_failures,
        retry_read_only_max=retry_read_only_max,
    )


def make_config(*servers: ServerConfig) -> MCPConfig:
    return MCPConfig(servers={server.name: server for server in servers})


def make_permissions(
    tools: dict[str, Any],
    agents: dict[str, list[str]],
    *,
    limits: LimitsConfig | None = None,
    server_name: str = "fake",
    extra_servers: dict[str, Any] | None = None,
) -> MCPPermissionsConfig:
    servers: dict[str, Any] = {server_name: {"tools": tools}}
    if extra_servers:
        servers.update(extra_servers)
    kwargs: dict[str, Any] = {
        "servers": servers,
        "agents": {
            agent_id: {"allowed_tools": allowed}
            for agent_id, allowed in agents.items()
        },
    }
    if limits is not None:
        kwargs["limits"] = limits
    return MCPPermissionsConfig(**kwargs)


def register_fake_tools(
    tool_registry: Any,
    server_name: str = "fake",
    specs: dict[str, tuple[dict[str, Any], list[str]]] | None = None,
) -> None:
    specs = specs or FAKE_TOOL_SPECS
    definitions = [
        build_tool_definition(
            server_name,
            SimpleNamespace(
                name=name,
                input_schema=schema,
                description=f"fake tool {name}",
                annotations=None,
            ),
        )
        for name, (schema, _) in specs.items()
    ]
    tool_registry.register_server_tools(server_name, definitions)
