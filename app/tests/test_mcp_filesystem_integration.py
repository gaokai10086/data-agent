"""Filesystem MCP（官方参考实现，固定版本 2.5.0）集成测试。

使用独立临时工作区，不修改真实业务数据与用户文件。
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory
from app.mcp.permissions import load_mcp_permissions
from app.mcp.schemas import ToolCallContext
from app.mcp.server_registry import load_mcp_config

pytestmark = pytest.mark.skipif(
    shutil.which("npx") is None, reason="需要 npx 才能运行官方 filesystem MCP Server"
)

EXPECTED_READ_TOOLS = {
    "read_file",
    "read_text_file",
    "read_media_file",
    "read_multiple_files",
    "list_directory",
    "list_directory_with_sizes",
    "directory_tree",
    "search_files",
    "get_file_info",
    "list_allowed_directories",
}


def _ctx(task_id: str, agent_id: str = "file_agent") -> ToolCallContext:
    return ToolCallContext(request_id=f"req-{task_id}", task_id=task_id, agent_id=agent_id)


def test_filesystem_mcp_read_discovery_and_security(tmp_path: Path):
    async def scenario():
        workspace = tmp_path / "workspace"
        connector = MCPConnector(
            config=load_mcp_config(),
            permissions=load_mcp_permissions(),
            workspace_root=workspace,
        )
        await connector.initialize()
        (workspace / "input").mkdir(parents=True, exist_ok=True)
        (workspace / "output").mkdir(parents=True, exist_ok=True)
        (workspace / "temp").mkdir(parents=True, exist_ok=True)
        original = workspace / "input" / "业务数据.txt"
        original.write_text("华北销售额 1200\n华南销售额 800\n", encoding="utf-8")
        output_sample = workspace / "output" / "sample.txt"
        output_sample.write_text("generated content", encoding="utf-8")
        outside = tmp_path / "outside_secret.txt"
        outside.write_text("TOP SECRET", encoding="utf-8")
        escape_link = workspace / "output" / "link_out.txt"
        escape_link.symlink_to(outside)

        # 1. Tool Discovery：真实发现 read-only 模式的 10 个只读工具
        discovery = await connector.discover_tools("filesystem")
        names = {tool.name for tool in discovery.tools}
        assert names == EXPECTED_READ_TOOLS
        assert len(discovery.added) == 10
        assert all(tool.id == f"filesystem.{tool.name}" for tool in discovery.tools)
        assert all(tool.schema_hash for tool in discovery.tools)
        # 只读目录保护：服务端不暴露任何写/删除工具
        assert "write_file" not in names and "delete_file" not in names

        # Agent 授权查询：readonly_agent 只得到其授权工具
        readonly_tools = await connector.get_agent_tools("readonly_agent", auto_discover=False)
        assert readonly_tools
        assert all(tool.server_name == "filesystem" for tool in readonly_tools)
        assert all(tool.enabled for tool in readonly_tools)

        async with connector.task_scope("fs-task-1"):
            ctx = _ctx("fs-task-1")

            # 2. 授权目录读取
            read_result = await connector.call_tool(
                "filesystem", "read_text_file", {"path": str(original)}, ctx
            )
            assert read_result.success is True
            assert read_result.data["text"] == "华北销售额 1200\n华南销售额 800\n"
            assert read_result.request_id == "req-fs-task-1"

            # 3. 文件元数据查询与目录列举
            info_result = await connector.call_tool(
                "filesystem", "get_file_info", {"path": str(original)}, ctx
            )
            assert info_result.success is True
            assert info_result.data["text"]
            list_result = await connector.call_tool(
                "filesystem", "list_directory", {"path": str(workspace / "input")}, ctx
            )
            assert list_result.success is True
            assert "业务数据.txt" in list_result.data["text"]

            multi_result = await connector.call_tool(
                "filesystem",
                "read_multiple_files",
                {"paths": [str(original), str(output_sample)]},
                ctx,
            )
            assert multi_result.success is True
            assert "华北销售额" in multi_result.data["text"]
            assert "generated content" in multi_result.data["text"]

            # 4. 越权访问拦截：工作区外路径、符号链接逃逸、敏感文件
            for bad_path in ["/etc/passwd", str(outside), str(escape_link), str(workspace / "output" / ".env")]:
                denied = await connector.call_tool(
                    "filesystem", "read_text_file", {"path": bad_path}, ctx
                )
                assert denied.success is False, bad_path
                assert denied.error is not None
                assert denied.error.category == ErrorCategory.PATH_OUT_OF_SCOPE, bad_path

            # 5. 只读目录保护：写/删除工具未暴露，注册表直接拒绝
            write_attempt = await connector.call_tool(
                "filesystem",
                "write_file",
                {"path": str(workspace / "output" / "hack.txt"), "content": "x"},
                ctx,
            )
            assert write_attempt.success is False
            assert write_attempt.error.category == ErrorCategory.TOOL_NOT_FOUND
            delete_attempt = await connector.call_tool(
                "filesystem", "delete_file", {"path": str(output_sample)}, ctx
            )
            assert delete_attempt.success is False
            assert delete_attempt.error.category == ErrorCategory.TOOL_NOT_FOUND

            assert original.read_text(encoding="utf-8") == "华北销售额 1200\n华南销售额 800\n"
            assert output_sample.exists()
            assert not (workspace / "output" / "hack.txt").exists()

        # 6. 任务结束释放会话与子进程
        status = connector.get_server_status("filesystem")
        assert status.active_connections == 0
        assert status.state.value in {"disconnected", "closed"}
        await connector.close()

    asyncio.run(scenario())
