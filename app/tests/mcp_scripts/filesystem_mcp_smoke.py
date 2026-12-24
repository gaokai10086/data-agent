#!/usr/bin/env python3
"""Filesystem MCP 独立测试脚本（使用真实 MCP Server + 独立临时工作区）。

运行：
    python app/tests/mcp_scripts/filesystem_mcp_smoke.py
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.mcp import MCPConnector, ToolCallContext  # noqa: E402
from app.mcp.errors import ErrorCategory  # noqa: E402
from app.mcp.permissions import load_mcp_permissions  # noqa: E402
from app.mcp.server_registry import load_mcp_config  # noqa: E402


async def run() -> None:
    workspace = Path(tempfile.mkdtemp(prefix="mcp_filesystem_smoke_"))
    try:
        (workspace / "input").mkdir(parents=True)
        (workspace / "output").mkdir(parents=True)
        (workspace / "temp").mkdir(parents=True)
        source = workspace / "input" / "sample.txt"
        source.write_text("hello filesystem mcp\n", encoding="utf-8")

        connector = MCPConnector(
            config=load_mcp_config(),
            permissions=load_mcp_permissions(),
            workspace_root=workspace,
        )
        await connector.initialize()
        discovery = await connector.discover_tools("filesystem")
        print(f"[filesystem] discovered {len(discovery.tools)} tools:")
        for tool in discovery.tools:
            print(f"  - {tool.id}")

        ctx = ToolCallContext(
            request_id="filesystem-smoke-1", task_id="filesystem-smoke-task", agent_id="file_agent"
        )
        async with connector.task_scope("filesystem-smoke-task"):
            read = await connector.call_tool(
                "filesystem", "read_text_file", {"path": str(source)}, ctx
            )
            assert read.success and read.data["text"] == "hello filesystem mcp\n", read.error

            info = await connector.call_tool(
                "filesystem", "get_file_info", {"path": str(source)}, ctx
            )
            assert info.success, info.error

            denied = await connector.call_tool(
                "filesystem", "read_text_file", {"path": "/etc/passwd"}, ctx
            )
            assert not denied.success and denied.error.category == ErrorCategory.PATH_OUT_OF_SCOPE

            write_attempt = await connector.call_tool(
                "filesystem",
                "write_file",
                {"path": str(workspace / "output" / "hack.txt"), "content": "x"},
                ctx,
            )
            assert not write_attempt.success and write_attempt.error.category == ErrorCategory.TOOL_NOT_FOUND
            assert not (workspace / "output" / "hack.txt").exists()

        status = connector.get_server_status("filesystem")
        assert status.active_connections == 0
        await connector.close()
        print("[filesystem] PASS: 连接、发现、读取、元数据、越权拦截、只读保护、资源释放均通过")
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def main() -> int:
    try:
        asyncio.run(run())
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[filesystem] FAIL: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
