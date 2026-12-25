"""MCP Tool Gateway 安全校验单元测试（不启动真实 MCP Server）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.schemas import (
    ApprovalDecision,
    LimitsConfig,
    PathMode,
    PermissionLevel,
    ToolCallContext,
    ToolPolicy,
)
from app.mcp.tool_registry import build_tool_definition
from app.tests.mcp_test_helpers import (
    FAKE_TOOL_SPECS,
    make_config,
    make_permissions,
    make_server_config,
    register_fake_tools,
)

CTX_T1 = ToolCallContext(request_id="req-1", task_id="task-1", agent_id="file_agent")
CTX_RO = ToolCallContext(request_id="req-2", task_id="task-ro", agent_id="readonly_agent")


def _tools() -> dict[str, ToolPolicy]:
    return {
        "ping": ToolPolicy(level=PermissionLevel.L1),
        "echo": ToolPolicy(level=PermissionLevel.L1),
        "slow_read": ToolPolicy(level=PermissionLevel.L1),
        "slow_write": ToolPolicy(level=PermissionLevel.L2),
        "fail_tool": ToolPolicy(level=PermissionLevel.L1),
        "read_note": ToolPolicy(
            level=PermissionLevel.L1, path_mode=PathMode.READ, path_args=["path"]
        ),
        "create_note": ToolPolicy(
            level=PermissionLevel.L2, path_mode=PathMode.CREATE, path_args=["path"]
        ),
        "edit_note": ToolPolicy(
            level=PermissionLevel.L2, path_mode=PathMode.MODIFY, path_args=["path"]
        ),
        "delete_note": ToolPolicy(
            level=PermissionLevel.L3, path_mode=PathMode.NONE, path_args=["path"]
        ),
    }


def _all_tools(server: str = "fake") -> list[str]:
    return [f"{server}.{name}" for name in _tools()]


def _build_connector(
    tmp_path: Path,
    *,
    limits: LimitsConfig | None = None,
    approval_handler=None,
) -> MCPConnector:
    workspace = tmp_path / "workspace"
    (workspace / "input").mkdir(parents=True, exist_ok=True)
    (workspace / "output").mkdir(parents=True, exist_ok=True)
    (workspace / "temp").mkdir(parents=True, exist_ok=True)
    servers = [
        make_server_config("fake"),
        make_server_config("readonly_fake", access_mode="read_only"),
        make_server_config("disabled_fake", enabled=False),
    ]
    permissions = make_permissions(
        _tools(),
        {
            "file_agent": _all_tools() + ["readonly_fake.create_note"],
            "readonly_agent": [
                "fake.ping",
                "fake.echo",
                "fake.read_note",
                "fake.fail_tool",
                "fake.slow_read",
            ],
        },
        limits=limits,
        extra_servers={
            "readonly_fake": {
                "tools": {
                    "create_note": {
                        "level": "L2",
                        "path_mode": "create",
                        "path_args": ["path"],
                    }
                }
            }
        },
    )
    connector = MCPConnector(
        config=make_config(*servers),
        permissions=permissions,
        workspace_root=workspace,
        approval_handler=approval_handler,
    )
    asyncio.run(connector.initialize())
    register_fake_tools(connector.tool_registry, "fake")
    register_fake_tools(
        connector.tool_registry,
        "readonly_fake",
        specs={"create_note": FAKE_TOOL_SPECS["create_note"]},
    )
    return connector


def _error(connector: MCPConnector, ctx: ToolCallContext, server: str, tool: str, args: dict):
    async def run():
        with pytest.raises(MCPConnectorError) as exc_info:
            await connector.gateway.validate(ctx, server, tool, args)
        return exc_info.value

    return asyncio.run(run())


def _validate(connector: MCPConnector, ctx: ToolCallContext, server: str, tool: str, args: dict):
    return asyncio.run(connector.gateway.validate(ctx, server, tool, args))


def test_unregistered_tool_rejected(tmp_path: Path):
    connector = _build_connector(tmp_path)
    error = _error(connector, CTX_T1, "fake", "not_exists", {})
    assert error.category == ErrorCategory.TOOL_NOT_FOUND


def test_unregistered_and_disabled_server_rejected(tmp_path: Path):
    connector = _build_connector(tmp_path)
    assert _error(connector, CTX_T1, "unknown_server", "ping", {}).category == ErrorCategory.SERVER_UNAVAILABLE
    assert _error(connector, CTX_T1, "disabled_fake", "ping", {}).category == ErrorCategory.SERVER_UNAVAILABLE


def test_agent_permission_rejected(tmp_path: Path):
    connector = _build_connector(tmp_path)
    args = {"path": str(tmp_path / "workspace" / "output" / "a.txt"), "content": "x"}
    assert _error(connector, CTX_RO, "fake", "create_note", args).category == ErrorCategory.PERMISSION_DENIED
    unknown_ctx = ToolCallContext(request_id="req-u", task_id="task-u", agent_id="unknown_agent")
    assert _error(connector, unknown_ctx, "fake", "ping", {}).category == ErrorCategory.PERMISSION_DENIED


def test_unconfigured_tool_default_deny_and_cannot_be_enabled(tmp_path: Path):
    connector = _build_connector(tmp_path)
    connector.tool_registry.register_server_tools(
        "fake",
        [
            build_tool_definition(
                "fake",
                SimpleNamespace(
                    name=name,
                    input_schema=schema,
                    description="fake",
                    annotations=None,
                ),
            )
            for name, (schema, _) in FAKE_TOOL_SPECS.items()
        ]
        + [
            build_tool_definition(
                "fake",
                SimpleNamespace(
                    name="secret_tool",
                    input_schema={"type": "object", "properties": {}},
                    description="not in permissions",
                    annotations=None,
                ),
            )
        ],
    )
    tool = connector.tool_registry.get_tool("fake", "secret_tool")
    assert tool is not None and tool.enabled is False
    assert connector.enable_tool("fake.secret_tool") is False
    assert _error(connector, CTX_T1, "fake", "secret_tool", {}).category == ErrorCategory.PERMISSION_DENIED


def test_invalid_arguments_rejected_by_schema(tmp_path: Path):
    connector = _build_connector(tmp_path)
    assert _error(connector, CTX_T1, "fake", "echo", {}).category == ErrorCategory.INVALID_ARGUMENT
    assert _error(connector, CTX_T1, "fake", "echo", {"text": 123}).category == ErrorCategory.INVALID_ARGUMENT
    assert (
        _error(connector, CTX_T1, "fake", "create_note", {"path": "x"}).category
        == ErrorCategory.INVALID_ARGUMENT
    )


def test_path_out_of_scope_and_symlink_escape_rejected(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (workspace / "output" / "link.txt").symlink_to(outside)

    for raw in [
        "/etc/passwd",
        str(outside),
        "../../etc/passwd",
        str(workspace / "output" / "link.txt"),
        str(workspace / "output" / ".env"),
        str(workspace / "output" / "private.key"),
    ]:
        error = _error(
            connector,
            CTX_T1,
            "fake",
            "create_note",
            {"path": raw, "content": "x"},
        )
        assert error.category == ErrorCategory.PATH_OUT_OF_SCOPE, raw


def test_input_files_are_immutable(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"
    original = workspace / "input" / "raw.txt"
    original.write_text("original", encoding="utf-8")
    assert (
        _error(connector, CTX_T1, "fake", "create_note", {"path": str(original), "content": "hack"}).category
        == ErrorCategory.PERMISSION_DENIED
    )
    assert (
        _error(connector, CTX_T1, "fake", "edit_note", {"path": str(original), "content": "hack"}).category
        == ErrorCategory.PERMISSION_DENIED
    )
    assert original.read_text(encoding="utf-8") == "original"


def test_existing_output_deliverable_requires_approval(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"
    existing = workspace / "output" / "deliverable.txt"
    existing.write_text("delivered", encoding="utf-8")
    assert (
        _error(connector, CTX_T1, "fake", "create_note", {"path": str(existing), "content": "x"}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )
    assert (
        _error(connector, CTX_T1, "fake", "edit_note", {"path": str(existing), "content": "x"}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )
    # 只读访问已有交付文件是允许的
    prepared = _validate(connector, CTX_T1, "fake", "read_note", {"path": str(existing)})
    assert prepared.arguments["path"] == str(existing.resolve())


def test_l2_create_then_edit_same_task_and_cross_task_isolation(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"
    target = workspace / "output" / "new_note.txt"

    prepared = _validate(
        connector, CTX_T1, "fake", "create_note", {"path": "output/new_note.txt", "content": "v1"}
    )
    assert prepared.arguments["path"] == str(target.resolve())
    # 模拟 Server 写入成功
    target.write_text("v1", encoding="utf-8")
    connector.gateway.record_success(prepared, success=True)

    # 同一任务允许继续编辑自己新建的文件
    edit_prepared = _validate(
        connector, CTX_T1, "fake", "edit_note", {"path": str(target), "content": "v2"}
    )
    assert edit_prepared.arguments["path"] == str(target.resolve())

    # 另一个任务不能直接编辑该交付文件
    ctx_t2 = ToolCallContext(request_id="req-3", task_id="task-2", agent_id="file_agent")
    assert (
        _error(connector, ctx_t2, "fake", "edit_note", {"path": str(target), "content": "v3"}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )

    # 当前任务交付结束后，未经审批不得再修改
    connector.gateway.finalize_task("task-1")
    assert (
        _error(connector, CTX_T1, "fake", "edit_note", {"path": str(target), "content": "v3"}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )
    assert (
        _error(
            connector,
            CTX_T1,
            "fake",
            "create_note",
            {"path": "output/another.txt", "content": "x"},
        ).category
        == ErrorCategory.APPROVAL_REQUIRED
    )


def test_l3_requires_approval_and_reserved_hook(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"
    target = workspace / "output" / "deliverable.txt"
    target.write_text("delivered", encoding="utf-8")
    assert (
        _error(connector, CTX_T1, "fake", "delete_note", {"path": str(target)}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )

    async def approve(_request):
        return ApprovalDecision.APPROVED

    approved_connector = _build_connector(tmp_path, approval_handler=approve)
    prepared = _validate(
        approved_connector, CTX_T1, "fake", "delete_note", {"path": str(target)}
    )
    assert prepared.policy.level == PermissionLevel.L3

    async def deny(_request):
        return ApprovalDecision.DENIED

    denied_connector = _build_connector(tmp_path, approval_handler=deny)
    assert (
        _error(denied_connector, CTX_T1, "fake", "delete_note", {"path": str(target)}).category
        == ErrorCategory.APPROVAL_REQUIRED
    )


def test_readonly_server_blocks_write(tmp_path: Path):
    connector = _build_connector(tmp_path)
    target = tmp_path / "workspace" / "output" / "ro.txt"
    error = _error(
        connector, CTX_T1, "readonly_fake", "create_note", {"path": str(target), "content": "x"}
    )
    assert error.category == ErrorCategory.PERMISSION_DENIED


def test_resource_limits(tmp_path: Path):
    connector = _build_connector(
        tmp_path,
        limits=LimitsConfig(max_calls_per_task=2, max_file_size_bytes=5, max_write_file_size_bytes=10),
    )
    assert _validate(connector, CTX_T1, "fake", "ping", {}).policy.level == PermissionLevel.L1
    assert _validate(connector, CTX_T1, "fake", "ping", {}).policy.level == PermissionLevel.L1
    assert _error(connector, CTX_T1, "fake", "ping", {}).category == ErrorCategory.PERMISSION_DENIED

    big = tmp_path / "workspace" / "input" / "big.txt"
    big.write_text("0123456789", encoding="utf-8")
    ctx_read = ToolCallContext(request_id="req-r", task_id="task-read", agent_id="readonly_agent")
    assert _error(connector, ctx_read, "fake", "read_note", {"path": str(big)}).category == ErrorCategory.PERMISSION_DENIED

    target = tmp_path / "workspace" / "output" / "too_big.txt"
    ctx_write = ToolCallContext(request_id="req-w", task_id="task-write", agent_id="file_agent")
    assert (
        _error(
            connector,
            ctx_write,
            "fake",
            "create_note",
            {"path": str(target), "content": "x" * 100},
        ).category
        == ErrorCategory.PERMISSION_DENIED
    )


def test_tool_disable_and_enable(tmp_path: Path):
    connector = _build_connector(tmp_path)
    assert connector.disable_tool("fake.echo") is True
    assert _error(connector, CTX_T1, "fake", "echo", {"text": "hi"}).category == ErrorCategory.PERMISSION_DENIED
    assert connector.enable_tool("fake.echo") is True
    assert _validate(connector, CTX_T1, "fake", "echo", {"text": "hi"}).arguments == {"text": "hi"}


def test_schema_change_is_detected_and_revalidated(tmp_path: Path):
    connector = _build_connector(tmp_path)
    changed_spec = {
        "type": "object",
        "properties": {"text": {"type": "integer"}},
        "required": ["text"],
    }
    result = connector.tool_registry.register_server_tools(
        "fake",
        [
            build_tool_definition(
                "fake",
                SimpleNamespace(
                    name="echo",
                    input_schema=changed_spec,
                    description="changed",
                    annotations=None,
                ),
            )
        ],
    )
    assert "fake.echo" in result.schema_changed
    assert _error(connector, CTX_T1, "fake", "echo", {"text": "hi"}).category == ErrorCategory.INVALID_ARGUMENT
    assert _validate(connector, CTX_T1, "fake", "echo", {"text": 42}).arguments == {"text": 42}


def test_temp_dir_is_task_isolated(tmp_path: Path):
    connector = _build_connector(tmp_path)
    workspace = tmp_path / "workspace"

    prepared = _validate(
        connector, CTX_T1, "fake", "create_note", {"path": "temp/task-1/scratch.txt", "content": "x"}
    )
    assert prepared.arguments["path"] == str(
        (workspace / "temp" / "task-1" / "scratch.txt").resolve()
    )

    ctx_t2 = ToolCallContext(request_id="req-t2", task_id="task-2", agent_id="file_agent")
    # 其他任务不得写入、读取或修改 task-1 的临时目录
    assert (
        _error(
            connector,
            ctx_t2,
            "fake",
            "create_note",
            {"path": "temp/task-1/scratch.txt", "content": "y"},
        ).category
        == ErrorCategory.PATH_OUT_OF_SCOPE
    )
    assert (
        _error(
            connector,
            ctx_t2,
            "fake",
            "read_note",
            {"path": "temp/task-1/scratch.txt"},
        ).category
        == ErrorCategory.PATH_OUT_OF_SCOPE
    )
    # task-1 也不能访问 task-2 的临时目录
    assert (
        _error(
            connector,
            CTX_T1,
            "fake",
            "create_note",
            {"path": "temp/task-2/other.txt", "content": "x"},
        ).category
        == ErrorCategory.PATH_OUT_OF_SCOPE
    )


def test_resource_limits_cumulative_write_and_argument_size(tmp_path: Path):
    connector = _build_connector(
        tmp_path,
        limits=LimitsConfig(
            max_calls_per_task=100,
            max_write_file_size_bytes=1024,
            max_total_written_bytes_per_task=80,
            max_tool_arguments_bytes=120,
        ),
    )
    target = tmp_path / "workspace" / "output" / "cumulative.txt"
    args = {"path": "output/cumulative.txt", "content": "0123456789"}
    first = _validate(connector, CTX_T1, "fake", "create_note", args)
    target.write_text("0123456789", encoding="utf-8")
    connector.gateway.record_success(first, success=True)

    # 累计写入量超过单任务上限：第二次写入被拒绝
    assert (
        _error(
            connector,
            CTX_T1,
            "fake",
            "create_note",
            {"path": "output/cumulative2.txt", "content": "0123456789"},
        ).category
        == ErrorCategory.PERMISSION_DENIED
    )
    # 单个参数体积超过限制
    assert (
        _error(
            connector,
            CTX_T1,
            "fake",
            "echo",
            {"text": "x" * 200},
        ).category
        == ErrorCategory.PERMISSION_DENIED
    )
