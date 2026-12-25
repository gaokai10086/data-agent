"""MCP Connector 运行时单元测试：使用真实 MCP SDK + 测试用假 MCP Server。"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.schemas import (
    LimitsConfig,
    PathMode,
    PermissionLevel,
    ToolCallContext,
    ToolPolicy,
)
from app.tests.mcp_test_helpers import (
    FAKE_TOOL_SPECS,
    make_config,
    make_permissions,
    make_server_config,
)


def _fake_tool_policies() -> dict[str, ToolPolicy]:
    return {
        "ping": ToolPolicy(level=PermissionLevel.L1),
        "echo": ToolPolicy(level=PermissionLevel.L1),
        "slow_write": ToolPolicy(level=PermissionLevel.L2),
        "slow_read": ToolPolicy(level=PermissionLevel.L1),
        "fail_tool": ToolPolicy(level=PermissionLevel.L1),
        "create_note": ToolPolicy(
            level=PermissionLevel.L2, path_mode=PathMode.CREATE, path_args=["path"]
        ),
    }


def _build(
    tmp_path: Path,
    *,
    server=None,
    extra_servers=None,
    limits: LimitsConfig | None = None,
) -> MCPConnector:
    workspace = tmp_path / "workspace"
    (workspace / "input").mkdir(parents=True, exist_ok=True)
    (workspace / "output").mkdir(parents=True, exist_ok=True)
    (workspace / "temp").mkdir(parents=True, exist_ok=True)
    server = server or make_server_config("fake")
    servers = [server]
    if extra_servers:
        servers.extend(extra_servers)
    tools = _fake_tool_policies()
    fake_tool_ids = [f"fake.{name}" for name in tools]
    permissions = make_permissions(
        tools,
        {
            "file_agent": fake_tool_ids,
            "readonly_agent": [
                "fake.ping",
                "fake.echo",
                "fake.slow_read",
                "fake.fail_tool",
            ],
        },
        limits=limits,
    )
    return MCPConnector(
        config=make_config(*servers),
        permissions=permissions,
        workspace_root=workspace,
    )


def _ctx(task_id: str = "task-1", agent_id: str = "file_agent", request_id: str = "req-1") -> ToolCallContext:
    return ToolCallContext(request_id=request_id, task_id=task_id, agent_id=agent_id)


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


async def _wait_pids_dead(pids: list[int], timeout: float = 8.0) -> list[int]:
    deadline = time.time() + timeout
    remaining = list(pids)
    while time.time() < deadline:
        alive = []
        for pid in remaining:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except ProcessLookupError:
                continue
            except PermissionError:
                alive.append(pid)
        remaining = alive
        if not remaining:
            return []
        await asyncio.sleep(0.1)
    return remaining


def test_discover_and_call_text_tool_with_task_scope_release(tmp_path: Path):
    async def scenario():
        pid_file = tmp_path / "pids.txt"
        connector = _build(tmp_path, server=make_server_config("fake", pid_file=pid_file))
        await connector.initialize()
        discovery = await connector.discover_tools("fake")
        assert discovery.server_name == "fake"
        expected_names = {
            "ping",
            "echo",
            "slow_write",
            "slow_read",
            "fail_tool",
            "create_note",
        }
        assert len(discovery.tools) == len(expected_names)
        assert set(discovery.added) == {f"fake.{name}" for name in expected_names}

        async with connector.task_scope("task-1"):
            result = await connector.call_tool(
                "fake", "echo", {"text": "hello mcp"}, _ctx("task-1")
            )
            assert result.success is True
            assert result.error is None
            assert result.server_name == "fake"
            assert result.tool_name == "echo"
            assert result.tool_id == "fake.echo"
            assert result.request_id == "req-1"
            assert result.data is not None and result.data["text"] == "hello mcp"
            assert result.duration_ms >= 0
            status = connector.get_server_status("fake")
            assert status.state.value == "connected"
            assert status.active_connections == 1

        status = connector.get_server_status("fake")
        assert status.active_connections == 0
        assert status.state.value in {"disconnected", "closed"}

        # 所有启动过的子进程（发现连接 + 任务连接）都应已退出
        pids = [int(line) for line in _read_lines(pid_file)]
        assert pids, "fake server 应记录进程号"
        assert await _wait_pids_dead(pids) == []

        await connector.close()

    asyncio.run(scenario())


def test_tool_execution_error_is_not_wrapped_as_success(tmp_path: Path):
    async def scenario():
        connector = _build(tmp_path)
        await connector.initialize()
        result = await connector.call_tool("fake", "fail_tool", {}, _ctx())
        assert result.success is False
        assert result.data is None
        assert result.error is not None
        assert result.error.category == ErrorCategory.TOOL_EXECUTION_ERROR
        await connector.close()

    asyncio.run(scenario())


def test_write_timeout_is_not_retried_and_returns_tool_timeout(tmp_path: Path):
    call_log = tmp_path / "calls.log"

    async def scenario():
        server = make_server_config(
            "fake",
            call_timeout=0.5,
            retry_read_only_max=2,
            max_connect_failures=2,
            log_file=call_log,
        )
        connector = _build(tmp_path, server=server)
        await connector.initialize()
        start = time.perf_counter()
        result = await connector.call_tool(
            "fake", "slow_write", {"duration": 3.0}, _ctx()
        )
        elapsed = time.perf_counter() - start
        assert result.success is False
        assert result.error is not None
        assert result.error.category == ErrorCategory.TOOL_TIMEOUT
        assert result.error.retryable is False
        assert elapsed < 2.5
        # 写入操作超时后禁止盲目重试：仅执行一次
        assert _read_lines(call_log) == ["slow_write:3.0"]
        await connector.close()

    asyncio.run(scenario())


def test_read_timeout_is_retried_limited_times(tmp_path: Path):
    call_log = tmp_path / "calls.log"

    async def scenario():
        server = make_server_config(
            "fake",
            call_timeout=0.5,
            retry_read_only_max=1,
            max_connect_failures=2,
            log_file=call_log,
        )
        connector = _build(tmp_path, server=server)
        await connector.initialize()
        result = await connector.call_tool(
            "fake", "slow_read", {"duration": 3.0}, _ctx("task-r", "readonly_agent")
        )
        assert result.success is False
        assert result.error is not None
        assert result.error.category == ErrorCategory.TOOL_TIMEOUT
        assert result.error.retryable is True
        # 只读幂等操作最多重试 1 次：总执行 2 次，绝无无限重试
        assert _read_lines(call_log) == ["slow_read:3.0", "slow_read:3.0"]
        await connector.close()

    asyncio.run(scenario())


def test_server_unavailable_circuit_breaker_and_fault_isolation(tmp_path: Path):
    async def scenario():
        good = make_server_config("fake")
        broken = make_server_config(
            "broken",
            command=str(tmp_path / "nonexistent-mcp-binary"),
            args=[],
            max_connect_failures=2,
        )
        connector = _build(tmp_path, server=good, extra_servers=[broken])
        await connector.initialize()

        async with connector.task_scope("task-good"):
            ok = await connector.call_tool("fake", "ping", {}, _ctx("task-good"))
            assert ok.success is True and ok.data["text"] == "pong"

            failed = await connector.call_tool("broken", "ping", {}, _ctx("task-good"))
            assert failed.success is False
            assert failed.error is not None
            assert failed.error.category == ErrorCategory.SERVER_UNAVAILABLE
            broken_status = connector.get_server_status("broken")
            assert broken_status.state.value == "failed"
            assert broken_status.connect_failures == 1
            assert broken_status.circuit_open is False

            # 单个 Server 故障不影响其他 Server
            ok_again = await connector.call_tool("fake", "ping", {}, _ctx("task-good"))
            assert ok_again.success is True and ok_again.data["text"] == "pong"

            failed_again = await connector.call_tool("broken", "ping", {}, _ctx("task-good"))
            assert failed_again.success is False
            broken_status = connector.get_server_status("broken")
            assert broken_status.connect_failures == 2
            assert broken_status.circuit_open is True

            # 熔断后不再启动子进程，直接拒绝
            third = await connector.call_tool("broken", "ping", {}, _ctx("task-good"))
            assert third.success is False
            assert third.error.category == ErrorCategory.SERVER_UNAVAILABLE
            assert "熔断" in third.error.message

        await connector.reset_server("broken")
        reset_status = connector.get_server_status("broken")
        assert reset_status.circuit_open is False
        assert reset_status.connect_failures == 0
        await connector.close()

    asyncio.run(scenario())


def test_connection_timeout_is_reported_and_process_released(tmp_path: Path):
    pid_file = tmp_path / "hang_pids.txt"

    async def scenario():
        hang = make_server_config(
            "hang",
            mode="hang_start",
            connect_timeout=0.5,
            call_timeout=1.0,
            max_connect_failures=1,
            pid_file=pid_file,
        )
        connector = MCPConnector(
            config=make_config(hang),
            permissions=make_permissions({}, {"file_agent": []}),
            workspace_root=tmp_path / "workspace",
        )
        await connector.initialize()
        with pytest.raises(MCPConnectorError) as exc_info:
            await connector.discover_tools("hang")
        assert exc_info.value.category == ErrorCategory.CONNECTION_TIMEOUT

        status = connector.get_server_status("hang")
        assert status.state.value == "failed"
        assert status.active_connections == 0
        assert status.last_error_category == "CONNECTION_TIMEOUT"
        pids = [int(line) for line in _read_lines(pid_file)]
        assert pids
        assert await _wait_pids_dead(pids) == []
        await connector.close()

    asyncio.run(scenario())


def test_parse_tool_result_handles_text_structured_and_resources():
    from mcp import types

    fields = types.CallToolResult.model_fields
    structured_key = "structuredContent" if "structuredContent" in fields else "structured_content"
    error_key = "isError" if "isError" in fields else "is_error"
    resource_fields = types.TextResourceContents.model_fields
    mime_key = "mimeType" if "mimeType" in resource_fields else "mime_type"

    result = types.CallToolResult(
        content=[
            types.TextContent(type="text", text="hello"),
            types.TextContent(type="text", text="world"),
            types.EmbeddedResource(
                type="resource",
                resource=types.TextResourceContents(
                    uri="file:///tmp/a.txt", **{mime_key: "text/plain"}, text="file-body"
                ),
            ),
            types.EmbeddedResource(
                type="resource",
                resource=types.BlobResourceContents(
                    uri="file:///tmp/b.bin",
                    **{mime_key: "application/octet-stream"},
                    blob="YWJj",
                ),
            ),
            types.ResourceLink(
                type="resource_link",
                uri="file:///tmp/c.txt",
                name="c.txt",
                **{mime_key: "text/plain"},
            ),
        ],
        **{
            structured_key: {"metric": 1, "values": [1, 2]},
            error_key: False,
        },
    )
    data = MCPConnector._parse_tool_result(result)
    assert data["text"] == "hello\nworld"
    assert data["structured"] == {"metric": 1, "values": [1, 2]}
    assert len(data["resources"]) == 3
    assert data["resources"][0] == {
        "uri": "file:///tmp/a.txt",
        "mime_type": "text/plain",
        "text": "file-body",
    }
    assert data["resources"][1]["blob_size"] == 4
    assert data["resources"][2]["uri"] == "file:///tmp/c.txt"
    assert [item["type"] for item in data["content"]] == [
        "text",
        "text",
        "resource",
        "resource",
        "resource_link",
    ]


def test_cross_event_loop_session_use_rejected(tmp_path: Path):
    connector = _build(tmp_path)
    asyncio.run(connector.initialize())

    async def second_loop_call():
        return await connector.call_tool("fake", "ping", {}, _ctx())

    result = asyncio.run(second_loop_call())
    assert result.success is False
    assert result.error is not None
    assert result.error.category == ErrorCategory.SERVER_UNAVAILABLE
    assert "事件循环" in result.error.message


def test_connection_reused_within_task_and_isolated_across_tasks(tmp_path: Path):
    async def scenario():
        connector = _build(tmp_path)
        await connector.initialize()
        async with connector.task_scope("task-1"):
            first = await connector.call_tool("fake", "ping", {}, _ctx("task-1"))
            second = await connector.call_tool("fake", "echo", {"text": "again"}, _ctx("task-1"))
            assert first.success is True and second.success is True
            assert connector.get_server_status("fake").active_connections == 1

            other = await connector.call_tool("fake", "ping", {}, _ctx("task-2"))
            assert other.success is True
            assert connector.get_server_status("fake").active_connections == 2

            await connector.release_task("task-1")
            assert connector.get_server_status("fake").active_connections == 1
            await connector.release_task("task-2")
            assert connector.get_server_status("fake").active_connections == 0
        await connector.close()

    asyncio.run(scenario())


def test_server_concurrency_limit_serializes_calls(tmp_path: Path):
    async def scenario():
        server = make_server_config(
            "fake", max_concurrency=1, call_timeout=3.0, retry_read_only_max=0
        )
        connector = _build(tmp_path, server=server)
        await connector.initialize()
        start = time.perf_counter()
        results = await asyncio.gather(
            connector.call_tool("fake", "slow_read", {"duration": 0.5}, _ctx("task-c")),
            connector.call_tool("fake", "slow_read", {"duration": 0.5}, _ctx("task-c")),
        )
        elapsed = time.perf_counter() - start
        assert all(result.success for result in results)
        # max_concurrency=1 时两次 0.5s 调用只能串行执行
        assert elapsed >= 0.9
        await connector.close()

    asyncio.run(scenario())


def test_task_scope_releases_connection_on_exception(tmp_path: Path):
    async def scenario():
        connector = _build(tmp_path)
        await connector.initialize()
        with pytest.raises(RuntimeError, match="task failed"):
            async with connector.task_scope("task-err"):
                ok = await connector.call_tool("fake", "ping", {}, _ctx("task-err"))
                assert ok.success is True
                assert connector.get_server_status("fake").active_connections == 1
                raise RuntimeError("task failed")
        assert connector.get_server_status("fake").active_connections == 0
        await connector.close()

    asyncio.run(scenario())
