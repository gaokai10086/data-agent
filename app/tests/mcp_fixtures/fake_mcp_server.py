"""MCP Connector 测试用最小 MCP Server（基于官方 MCP Python SDK）。

仅用于单元/集成测试模拟：正常工具、慢调用、执行失败、连接挂起与进程号记录。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path


def _append_line(env_key: str, line: str) -> None:
    path = os.environ.get(env_key)
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="fake")
    parser.add_argument("--mode", default="normal")
    args = parser.parse_args()

    _append_line("FAKE_MCP_PID_FILE", str(os.getpid()))

    if args.mode == "hang_start":
        # 模拟连接/握手阶段挂起
        time.sleep(120)
        return

    try:
        from mcp.server.mcpserver import MCPServer

        server = MCPServer(args.name, version="1.0.0")
    except ImportError:  # MCP SDK 1.x
        from mcp.server.fastmcp import FastMCP

        server = FastMCP(args.name)

    @server.tool(name="ping", description="返回 pong，用于连通性验证", structured_output=False)
    def ping() -> str:
        return "pong"

    @server.tool(name="echo", description="回显文本", structured_output=False)
    def echo(text: str) -> str:
        return text

    @server.tool(
        name="slow_write",
        description="模拟慢写入操作（用于超时与禁止盲目重试测试）",
        structured_output=False,
    )
    async def slow_write(duration: float = 2.0) -> str:
        _append_line("FAKE_MCP_CALL_LOG", f"slow_write:{duration}")
        await asyncio.sleep(duration)
        return "slow-write-done"

    @server.tool(
        name="slow_read",
        description="模拟慢只读操作（用于只读有限重试测试）",
        structured_output=False,
    )
    async def slow_read(duration: float = 2.0) -> str:
        _append_line("FAKE_MCP_CALL_LOG", f"slow_read:{duration}")
        await asyncio.sleep(duration)
        return "slow-read-done"

    @server.tool(name="fail_tool", description="模拟工具执行错误", structured_output=False)
    def fail_tool() -> str:
        raise RuntimeError("simulated tool failure")

    @server.tool(
        name="create_note",
        description="在给定路径写入文本（用于路径安全测试）",
        structured_output=False,
    )
    def create_note(path: str, content: str) -> str:
        target = Path(path)
        target.write_text(content, encoding="utf-8")
        return f"written:{target}"

    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
    sys.exit(0)
