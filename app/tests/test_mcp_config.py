"""MCP 配置与权限配置加载测试。"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from app.mcp.errors import MCPConfigError
from app.mcp.permissions import load_mcp_permissions
from app.mcp.schemas import PermissionLevel, TransportType
from app.mcp.server_registry import ServerRegistry, load_mcp_config


def _write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def test_default_server_config_loads_and_pins_verified_versions():
    config = load_mcp_config()
    assert set(config.servers) == {"filesystem", "excel"}
    fs = config.servers["filesystem"]
    excel = config.servers["excel"]
    assert fs.enabled and fs.transport == TransportType.STDIO
    assert fs.access_mode == "read_only"
    assert "npx" == fs.command
    assert "@modelcontextprotocol/server-filesystem@2.5.0" in fs.args
    assert "--read-only" in fs.args
    assert excel.enabled and excel.transport == TransportType.STDIO
    assert "uvx" == excel.command
    assert "excel-mcp-server==0.1.8" in excel.args
    assert excel.args[-1] == "stdio"

    registry = ServerRegistry(config, workspace_root=Path("/tmp/mcp-test-workspace"))
    resolved_fs = registry.get("filesystem")
    assert resolved_fs is not None
    assert str(registry.workspace_root) in resolved_fs.args
    assert "{workspace_root}" not in " ".join(resolved_fs.args)
    assert resolved_fs.cwd == str(registry.workspace_root)
    assert resolved_fs.env == {}


def test_default_permissions_matrix_is_default_deny_and_covers_real_tools():
    permissions = load_mcp_permissions()
    assert permissions.default_policy == "deny"
    assert permissions.limits.max_calls_per_task > 0

    fs_tools = permissions.servers["filesystem"].tools
    excel_tools = permissions.servers["excel"].tools
    assert len(fs_tools) == 18
    assert len(excel_tools) == 25
    assert "read_text_file" in fs_tools
    assert "create_workbook" in excel_tools
    assert fs_tools["read_text_file"].level == PermissionLevel.L1
    assert excel_tools["create_workbook"].level == PermissionLevel.L2
    assert str(excel_tools["create_workbook"].path_mode.value) == "create"
    assert excel_tools["write_data_to_excel"].level == PermissionLevel.L2
    assert str(excel_tools["write_data_to_excel"].path_mode.value) == "modify"
    assert excel_tools["delete_worksheet"].level == PermissionLevel.L3
    assert fs_tools["delete_file"].level == PermissionLevel.L3

    agents = permissions.agents
    assert "file_agent" in agents and "readonly_agent" in agents
    assert "excel.create_workbook" in agents["file_agent"].allowed_tools
    assert "excel.create_workbook" not in agents["readonly_agent"].allowed_tools
    assert "filesystem.write_file" not in agents["readonly_agent"].allowed_tools


@pytest.mark.parametrize(
    "yaml_text",
    [
        # stdio 缺少 command
        """
        version: 1
        servers:
          bad:
            transport: stdio
        """,
        # 未知 transport
        """
        version: 1
        servers:
          bad:
            transport: http
            command: npx
        """,
        # 超时必须大于 0
        """
        version: 1
        servers:
          bad:
            command: npx
            connect_timeout_seconds: 0
        """,
        # 非法 workspace_scope
        """
        version: 1
        servers:
          bad:
            command: npx
            workspace_scope: ["etc"]
        """,
        # 禁止覆盖的敏感环境变量
        """
        version: 1
        servers:
          bad:
            command: npx
            env:
              LD_PRELOAD: "/tmp/evil.so"
        """,
        # 并发限制非法
        """
        version: 1
        servers:
          bad:
            command: npx
            max_concurrency: 0
        """,
        # 重试次数禁止无限
        """
        version: 1
        servers:
          bad:
            command: npx
            retry_read_only_max: 99
        """,
        # key 与 name 不一致
        """
        version: 1
        servers:
          bad:
            name: other
            command: npx
        """,
        # workspace 子目录重复
        """
        version: 1
        workspace:
          input_dir: data
          output_dir: data
        servers: {}
        """,
    ],
)
def test_invalid_server_config_rejected(tmp_path: Path, yaml_text: str):
    path = _write(tmp_path, "bad.yaml", yaml_text)
    with pytest.raises(MCPConfigError):
        load_mcp_config(path)


def test_missing_server_config_rejected(tmp_path: Path):
    with pytest.raises(MCPConfigError):
        load_mcp_config(tmp_path / "not_exists.yaml")


def test_streamable_http_is_reserved_but_rejected_by_registry(tmp_path: Path):
    config = load_mcp_config(
        _write(
            tmp_path,
            "mcp_http_reserved_test.yaml",
            """
            version: 1
            servers:
              remote:
                transport: streamable_http
                url: "http://localhost:9999/mcp"
            """,
        )
    )
    assert config.servers["remote"].transport == TransportType.STREAMABLE_HTTP
    registry = ServerRegistry(config)
    with pytest.raises(MCPConfigError):
        registry.ensure_supported_transport("remote")


def test_unknown_placeholder_rejected(tmp_path: Path):
    path = _write(
        tmp_path,
        "bad_placeholder.yaml",
        """
        version: 1
        servers:
          bad:
            command: npx
            args: ["{secret_path}"]
        """,
    )
    config = load_mcp_config(path)
    with pytest.raises(MCPConfigError):
        ServerRegistry(config, workspace_root=tmp_path / "ws")


@pytest.mark.parametrize(
    "yaml_text",
    [
        # Agent 引用未定义工具
        """
        version: 1
        servers:
          filesystem:
            tools:
              read_text_file: {level: L1}
        agents:
          bad_agent:
            allowed_tools: ["filesystem.not_defined"]
        """,
        # default_policy 不允许改为 allow
        """
        version: 1
        default_policy: allow
        servers: {}
        """,
        # 工具名本身含点号（会破坏 server.tool 唯一标识）
        """
        version: 1
        servers:
          filesystem:
            tools:
              "bad.name": {level: L1}
        """,
    ],
)
def test_invalid_permissions_config_rejected(tmp_path: Path, yaml_text: str):
    path = _write(tmp_path, "bad_permissions.yaml", yaml_text)
    with pytest.raises(MCPConfigError):
        load_mcp_permissions(path)
