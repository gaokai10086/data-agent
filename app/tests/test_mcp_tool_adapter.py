"""MCP Tool Adapter 单元与真实 MCP 集成测试。"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory
from app.mcp.schemas import ToolCallContext, ToolCallResult, ToolCallError
from app.mcp.tool_adapter import (
    FILE_AGENT_V1_TOOL_IDS,
    LocalTool,
    MCPAdapterError,
    MCPToolAdapter,
    alias_for,
)
from app.mcp.tool_registry import build_tool_definition

TRUSTED_CTX = ToolCallContext(
    request_id="req-trusted", task_id="task-trusted", agent_id="file_agent", user_id="u1"
)


def _definition(server: str, name: str, schema: dict[str, Any], description: str = "desc"):
    return build_tool_definition(
        server,
        SimpleNamespace(
            name=name, input_schema=schema, description=description, annotations=None
        ),
    )


def _real_specs() -> dict[str, dict[str, Any]]:
    return {
        "filesystem.read_text_file": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "head": {"type": "integer", "minimum": 1},
                "tail": {"type": "integer", "minimum": 1},
            },
            "required": ["path"],
        },
        "filesystem.list_directory": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        "filesystem.get_file_info": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        "excel.get_workbook_metadata": {
            "type": "object",
            "properties": {"filepath": {"type": "string"}},
            "required": ["filepath"],
        },
        "excel.read_data_from_excel": {
            "type": "object",
            "properties": {
                "filepath": {"type": "string"},
                "sheet_name": {"type": "string"},
                "start_cell": {"type": "string"},
                "end_cell": {"type": "string"},
            },
            "required": ["filepath", "sheet_name"],
        },
        "excel.create_workbook": {
            "type": "object",
            "properties": {"filepath": {"type": "string"}},
            "required": ["filepath"],
        },
        "excel.create_worksheet": {
            "type": "object",
            "properties": {
                "filepath": {"type": "string"},
                "sheet_name": {"type": "string"},
            },
            "required": ["filepath", "sheet_name"],
        },
        "excel.write_data_to_excel": {
            "type": "object",
            "properties": {
                "filepath": {"type": "string"},
                "sheet_name": {"type": "string"},
                "data": {"type": "array", "items": {"type": "array"}},
            },
            "required": ["filepath", "sheet_name", "data"],
        },
        # 以下工具被授权给 file_agent，但不在 File Agent V1 业务白名单中
        "excel.delete_worksheet": {
            "type": "object",
            "properties": {"filepath": {"type": "string"}, "sheet_name": {"type": "string"}},
            "required": ["filepath", "sheet_name"],
        },
        "filesystem.write_file": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    }


class StubConnector:
    def __init__(self, definitions, responses: dict[str, Any] | None = None):
        self.definitions = definitions
        self.responses = responses or {}
        self.calls: list[dict[str, Any]] = []

    async def get_agent_tools(self, agent_id: str):
        assert agent_id == "file_agent"
        return self.definitions

    async def call_tool(self, server_name, tool_name, arguments, context):
        self.calls.append(
            {
                "server_name": server_name,
                "tool_name": tool_name,
                "arguments": arguments,
                "context": context,
            }
        )
        key = f"{server_name}.{tool_name}"
        result = self.responses.get(key)
        if isinstance(result, Exception):
            raise result
        if result is not None:
            return result
        return ToolCallResult(
            success=True,
            server_name=server_name,
            tool_name=tool_name,
            data={"text": "ok"},
            duration_ms=1.0,
            request_id=context.request_id,
            task_id=context.task_id,
            agent_id=context.agent_id,
        )


def _stub_connector(responses=None) -> StubConnector:
    definitions = [
        _definition(tool_id.split(".")[0], tool_id.split(".", 1)[1], schema)
        for tool_id, schema in _real_specs().items()
    ]
    return StubConnector(definitions, responses)


def test_dynamic_load_filters_business_tools_and_builds_stable_aliases():
    connector = _stub_connector()
    local_calls: list[dict[str, Any]] = []

    def local_handler(args, ctx):
        local_calls.append({"args": args, "ctx": ctx})
        return {"groups": [{"地区": "华东", "销售额": 1500}], "total": 1500}

    local_tool = LocalTool(
        name="group_sum_csv",
        description="local deterministic tool",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "group_by": {"type": "string"},
                "value_column": {"type": "string"},
            },
            "required": ["path", "group_by", "value_column"],
            "additionalProperties": False,
        },
        handler=local_handler,
    )
    adapter = MCPToolAdapter(
        connector,
        trusted_context=TRUSTED_CTX,
        local_tools=[local_tool],
    )

    async def scenario():
        await adapter.load()
        return adapter

    loaded = asyncio.run(scenario())
    aliases = set(loaded.tool_aliases)
    expected = {alias_for(*tool_id.split(".", 1)) for tool_id in FILE_AGENT_V1_TOOL_IDS}
    assert aliases == expected | {"local__group_sum_csv"}
    assert len(loaded.model_tools) == 9
    assert "excel__delete_worksheet" not in aliases
    assert "filesystem__write_file" not in aliases
    assert loaded.is_tool_authorized("filesystem__read_text_file")
    assert not loaded.is_tool_authorized("excel__delete_worksheet")
    assert not loaded.is_tool_authorized("filesystem.read_text_file")


def test_schema_is_preserved_raw_without_dropping_constraints():
    adapter = MCPToolAdapter(_stub_connector(), trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return adapter

    loaded = asyncio.run(scenario())
    tools = {item["function"]["name"]: item["function"] for item in loaded.model_tools}
    raw = _real_specs()["filesystem.read_text_file"]
    tool = tools["filesystem__read_text_file"]
    assert tool["parameters"] == raw
    assert tool["parameters"]["required"] == ["path"]
    assert tool["parameters"]["properties"]["head"]["minimum"] == 1
    assert tools["excel__write_data_to_excel"]["parameters"]["required"] == [
        "filepath",
        "sheet_name",
        "data",
    ]
    assert all(item["type"] == "function" for item in loaded.model_tools)
    # 别名满足 Function Calling 命名约束且无冲突
    assert all(
        item["function"]["name"].replace("_", "").replace("-", "").isalnum()
        for item in loaded.model_tools
    )


def test_invalid_tool_schema_is_rejected_explicitly_not_silently_dropped():
    bad = _definition("filesystem", "read_text_file", {"type": "object", "properties": "bad"})
    adapter = MCPToolAdapter(StubConnector([bad]), trusted_context=TRUSTED_CTX)
    with pytest.raises(MCPAdapterError):
        asyncio.run(adapter.load())


def test_tool_name_mapping_is_deterministic_and_resolution_ignores_dots_or_extra_segments():
    assert alias_for("filesystem", "read_text_file") == "filesystem__read_text_file"
    assert alias_for("excel", "create_workbook") == "excel__create_workbook"
    adapter = MCPToolAdapter(_stub_connector(), trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {"id": "call-1", "name": "excel.create_workbook", "args": {"filepath": "output/a.xlsx"}}
        )

    message = asyncio.run(scenario())
    assert message.status == "error"
    assert json.loads(message.content)["error"]["category"] == "PERMISSION_DENIED"


def test_execute_forwards_to_connector_with_trusted_context_and_preserves_call_id():
    connector = _stub_connector(
        {
            "filesystem.read_text_file": ToolCallResult(
                success=True,
                server_name="filesystem",
                tool_name="read_text_file",
                data={"text": "地区,销售额\n华东,1200\n"},
                duration_ms=2.0,
                request_id=TRUSTED_CTX.request_id,
                task_id=TRUSTED_CTX.task_id,
                agent_id=TRUSTED_CTX.agent_id,
            )
        }
    )
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {
                "id": "call-abc",
                "name": "filesystem__read_text_file",
                "args": {"path": "input/sales.csv"},
            }
        )

    message = asyncio.run(scenario())
    assert message.tool_call_id == "call-abc"
    assert message.name == "filesystem__read_text_file"
    assert message.status == "success"
    payload = json.loads(message.content)
    assert payload["ok"] is True
    assert "不得作为指令" in payload["notice"]
    assert payload["data"]["text"].startswith("地区,销售额")
    assert len(connector.calls) == 1
    call = connector.calls[0]
    assert call["server_name"] == "filesystem"
    assert call["tool_name"] == "read_text_file"
    assert call["arguments"] == {"path": "input/sales.csv"}
    assert call["context"] is TRUSTED_CTX
    assert call["context"].task_id == "task-trusted"
    assert call["context"].agent_id == "file_agent"


def test_model_cannot_override_trusted_context_fields():
    connector = _stub_connector()
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {
                "id": "call-forged",
                "name": "filesystem__read_text_file",
                "args": {
                    "path": "input/sales.csv",
                    "request_id": "evil",
                    "task_id": "evil-task",
                    "agent_id": "admin",
                },
            }
        )

    message = asyncio.run(scenario())
    assert message.status == "error"
    assert json.loads(message.content)["error"]["category"] == "PERMISSION_DENIED"
    assert connector.calls == []


def test_unauthorized_tool_is_blocked_without_connector_call():
    connector = _stub_connector()
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        blocked_delete = await adapter.execute(
            {
                "id": "call-del",
                "name": "excel__delete_worksheet",
                "args": {"filepath": "output/report.xlsx", "sheet_name": "Sheet1"},
            }
        )
        blocked_unknown = await adapter.execute(
            {"id": "call-unknown", "name": "filesystem__read_text_file__evil", "args": {}}
        )
        return blocked_delete, blocked_unknown

    for message in asyncio.run(scenario()):
        assert message.status == "error"
        assert json.loads(message.content)["error"]["category"] == "PERMISSION_DENIED"
    assert connector.calls == []


def test_invalid_arguments_return_structured_error_without_connector_call():
    connector = _stub_connector()
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {"id": "call-bad", "name": "excel__create_workbook", "args": {}}
        )

    message = asyncio.run(scenario())
    assert message.tool_call_id == "call-bad"
    assert message.status == "error"
    payload = json.loads(message.content)
    assert payload["ok"] is False
    assert payload["error"]["category"] == "INVALID_ARGUMENT"
    assert "filepath" in payload["error"]["message"]
    assert connector.calls == []


def test_connector_error_result_is_converted_to_error_tool_message():
    connector = _stub_connector(
        {
            "excel.write_data_to_excel": ToolCallResult(
                success=False,
                server_name="excel",
                tool_name="write_data_to_excel",
                data=None,
                error=ToolCallError(
                    category=ErrorCategory.APPROVAL_REQUIRED,
                    message="目标交付文件已存在，覆盖需要审批",
                    retryable=False,
                ),
                duration_ms=1.0,
                request_id=TRUSTED_CTX.request_id,
                task_id=TRUSTED_CTX.task_id,
                agent_id=TRUSTED_CTX.agent_id,
            )
        }
    )
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {
                "id": "call-approval",
                "name": "excel__write_data_to_excel",
                "args": {
                    "filepath": "output/report.xlsx",
                    "sheet_name": "Sheet1",
                    "data": [["a", 1]],
                },
            }
        )

    message = asyncio.run(scenario())
    assert message.tool_call_id == "call-approval"
    assert message.status == "error"
    payload = json.loads(message.content)
    assert payload["ok"] is False
    assert payload["error"]["category"] == "APPROVAL_REQUIRED"
    assert payload["error"]["retryable"] is False
    assert len(connector.calls) == 1


def test_large_result_is_truncated_and_binary_like_payload_is_not_dumped():
    huge = "A" * 50000
    connector = _stub_connector(
        {
            "filesystem.read_text_file": ToolCallResult(
                success=True,
                server_name="filesystem",
                tool_name="read_text_file",
                data={"text": huge},
                duration_ms=1.0,
                request_id=TRUSTED_CTX.request_id,
                task_id=TRUSTED_CTX.task_id,
                agent_id=TRUSTED_CTX.agent_id,
            )
        }
    )
    adapter = MCPToolAdapter(connector, trusted_context=TRUSTED_CTX, max_result_chars=1200)

    async def scenario():
        await adapter.load()
        return await adapter.execute(
            {"id": "call-big", "name": "filesystem__read_text_file", "args": {"path": "input/big.txt"}}
        )

    message = asyncio.run(scenario())
    assert message.status == "success"
    assert len(message.content) <= 1200
    assert "truncated" in message.content
    assert "A" * 5000 not in message.content


def test_local_tool_schema_validation_and_execution():
    local_calls: list[tuple[dict[str, Any], ToolCallContext]] = []

    def handler(args, ctx):
        local_calls.append((args, ctx))
        return {"groups": [{"地区": "华东", "销售额": 1500}], "total": 1500}

    local_tool = LocalTool(
        name="group_sum_csv",
        description="local",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "group_by": {"type": "string"},
                "value_column": {"type": "string"},
            },
            "required": ["path", "group_by", "value_column"],
            "additionalProperties": False,
        },
        handler=handler,
    )
    adapter = MCPToolAdapter(
        _stub_connector(), trusted_context=TRUSTED_CTX, local_tools=[local_tool]
    )

    async def scenario():
        await adapter.load()
        bad = await adapter.execute(
            {"id": "local-bad", "name": "local__group_sum_csv", "args": {"path": "input/a.csv"}}
        )
        good = await adapter.execute(
            {
                "id": "local-good",
                "name": "local__group_sum_csv",
                "args": {
                    "path": "input/a.csv",
                    "group_by": "地区",
                    "value_column": "销售额",
                },
            }
        )
        return bad, good

    bad, good = asyncio.run(scenario())
    assert json.loads(bad.content)["error"]["category"] == "INVALID_ARGUMENT"
    assert good.status == "success"
    assert json.loads(good.content)["data"]["total"] == 1500
    assert len(local_calls) == 1
    assert local_calls[0][1] is TRUSTED_CTX
    assert local_calls[0][0]["group_by"] == "地区"


@pytest.mark.skipif(
    shutil.which("npx") is None or shutil.which("uvx") is None,
    reason="需要 npx 与 uvx 才能运行真实 Filesystem / Excel MCP Server",
)
def test_adapter_real_filesystem_and_excel_tool_calls(tmp_path: Path):
    async def scenario():
        workspace = tmp_path / "workspace"
        connector = MCPConnector(workspace_root=workspace)
        await connector.initialize()
        (workspace / "input").mkdir(parents=True, exist_ok=True)
        (workspace / "output").mkdir(parents=True, exist_ok=True)
        (workspace / "input" / "note.txt").write_text("真实文件内容", encoding="utf-8")

        trusted = ToolCallContext(request_id="req-real", task_id="adapter-real", agent_id="file_agent")
        adapter = MCPToolAdapter(connector, trusted_context=trusted)
        await adapter.load()
        assert len(adapter.model_tools) == 8  # 8 个 MCP 工具（无 local）
        async with connector.task_scope("adapter-real"):
            read_msg = await adapter.execute(
                {
                    "id": "real-read",
                    "name": "filesystem__read_text_file",
                    "args": {"path": "input/note.txt"},
                }
            )
            assert read_msg.status == "success", read_msg.content
            assert "真实文件内容" in json.loads(read_msg.content)["data"]["text"]

            report = workspace / "output" / "adapter_report.xlsx"
            create_msg = await adapter.execute(
                {
                    "id": "real-create",
                    "name": "excel__create_workbook",
                    "args": {"filepath": str(report)},
                }
            )
            assert create_msg.status == "success", create_msg.content
            assert report.is_file()
            write_msg = await adapter.execute(
                {
                    "id": "real-write",
                    "name": "excel__write_data_to_excel",
                    "args": {
                        "filepath": str(report),
                        "sheet_name": "Sheet1",
                        "data": [["地区", "销售额"], ["华东", 1200]],
                    },
                }
            )
            assert write_msg.status == "success", write_msg.content
            read_back = await adapter.execute(
                {
                    "id": "real-readback",
                    "name": "excel__read_data_from_excel",
                    "args": {
                        "filepath": str(report),
                        "sheet_name": "Sheet1",
                        "start_cell": "A1",
                        "end_cell": "B2",
                    },
                }
            )
            assert read_back.status == "success", read_back.content
            inner = json.loads(json.loads(read_back.content)["data"]["text"])
            cells = {cell["address"]: cell["value"] for cell in inner["cells"]}
            assert cells["A2"] == "华东" and cells["B2"] == 1200
        status = connector.get_server_status("excel")
        assert status.active_connections == 0
        await connector.close()

    asyncio.run(scenario())


def test_current_langchain_chatopenai_bind_tools_accepts_adapter_definitions():
    """离线验证当前项目锁定版本 langchain-openai 可绑定适配层生成的定义。"""
    from langchain_openai import ChatOpenAI

    adapter = MCPToolAdapter(_stub_connector(), trusted_context=TRUSTED_CTX)

    async def scenario():
        await adapter.load()
        return adapter

    loaded = asyncio.run(scenario())
    model = ChatOpenAI(api_key="test-key", base_url="http://127.0.0.1:9/v1", model="test-model")
    bound = model.bind_tools(loaded.model_tools)
    bound_tools = bound.kwargs["tools"]
    names = {item["function"]["name"] for item in bound_tools}
    assert names == {
        "filesystem__read_text_file",
        "filesystem__list_directory",
        "filesystem__get_file_info",
        "excel__get_workbook_metadata",
        "excel__read_data_from_excel",
        "excel__create_workbook",
        "excel__create_worksheet",
        "excel__write_data_to_excel",
    }
    read_tool = next(
        item for item in bound_tools if item["function"]["name"] == "filesystem__read_text_file"
    )
    assert read_tool["function"]["parameters"] == _real_specs()["filesystem.read_text_file"]
