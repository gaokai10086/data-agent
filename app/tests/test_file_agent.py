"""File Agent V1.0 单元测试：Fake LLM + Stub Connector，覆盖 Graph 循环、权限、预算与异常。"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent.file_agent import FileAgent, FileAgentBudget
from app.agent.file_agent.graph import file_agent_graph
from app.agent.file_agent.state import FileAgentRuntimeHandle
from app.agent.file_agent.tools import (
    DECLARE_CONTRACT_ALIAS,
    GROUP_SUM_CSV_ALIAS,
    group_sum_csv,
)
from app.mcp.errors import ErrorCategory
from app.mcp.gateway import TaskAccessState
from app.mcp.schemas import LimitsConfig, ToolCallContext, ToolCallError, ToolCallResult
from app.mcp.tool_registry import build_tool_definition
from app.mcp.workspace import WorkspaceLayout

_TOOL_SCHEMAS: dict[str, tuple[str, dict[str, Any]]] = {
    "filesystem.read_text_file": (
        "filesystem",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "head": {"type": "integer"}},
            "required": ["path"],
        },
    ),
    "filesystem.list_directory": (
        "filesystem",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    ),
    "filesystem.get_file_info": (
        "filesystem",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    ),
    "excel.get_workbook_metadata": (
        "excel",
        {"type": "object", "properties": {"filepath": {"type": "string"}}, "required": ["filepath"]},
    ),
    "excel.read_data_from_excel": (
        "excel",
        {
            "type": "object",
            "properties": {
                "filepath": {"type": "string"},
                "sheet_name": {"type": "string"},
                "start_cell": {"type": "string"},
                "end_cell": {"type": "string"},
            },
            "required": ["filepath", "sheet_name"],
        },
    ),
    "excel.create_workbook": (
        "excel",
        {"type": "object", "properties": {"filepath": {"type": "string"}}, "required": ["filepath"]},
    ),
    "excel.create_worksheet": (
        "excel",
        {
            "type": "object",
            "properties": {"filepath": {"type": "string"}, "sheet_name": {"type": "string"}},
            "required": ["filepath", "sheet_name"],
        },
    ),
    "excel.write_data_to_excel": (
        "excel",
        {
            "type": "object",
            "properties": {
                "filepath": {"type": "string"},
                "sheet_name": {"type": "string"},
                "data": {"type": "array", "items": {"type": "array"}},
            },
            "required": ["filepath", "sheet_name", "data"],
        },
    ),
    "excel.delete_worksheet": (
        "excel",
        {
            "type": "object",
            "properties": {"filepath": {"type": "string"}, "sheet_name": {"type": "string"}},
            "required": ["filepath", "sheet_name"],
        },
    ),
}


def _definitions():
    return [
        build_tool_definition(
            server,
            SimpleNamespace(
                name=tool_id.split(".", 1)[1],
                input_schema=schema,
                description=f"tool {tool_id}",
                annotations=None,
            ),
        )
        for tool_id, (server, schema) in _TOOL_SCHEMAS.items()
    ]


class ScriptedLLM:
    """可控 Fake LLM：按脚本返回 AIMessage，并记录 bind_tools 与消息历史。"""

    def __init__(self, script: list[Any] | None = None, *, error: BaseException | None = None):
        self.script = list(script or [])
        self.error = error
        self.calls = 0
        self.bound_tools: list[dict[str, Any]] = []
        self.bound_history: list[list[str]] = []
        self.seen_messages: list[list[Any]] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        self.bound_history.append([item["function"]["name"] for item in tools])
        return self

    async def ainvoke(self, messages):
        self.seen_messages.append(list(messages))
        if self.error is not None:
            raise self.error
        index = min(self.calls, len(self.script) - 1)
        self.calls += 1
        item = self.script[index]
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, AIMessage):
            return item
        return AIMessage(content=str(item))


class StubConnector:
    """最小 Connector 替身：真实 WorkspaceLayout + 可配置 call_tool 行为。"""

    def __init__(self, workspace_root: Path, *, call_handler=None):
        self.workspace = WorkspaceLayout(workspace_root)
        self.workspace.ensure_layout()
        (self.workspace.input_dir).mkdir(parents=True, exist_ok=True)
        (self.workspace.output_dir).mkdir(parents=True, exist_ok=True)
        (self.workspace.temp_dir).mkdir(parents=True, exist_ok=True)
        self.permission_policy = SimpleNamespace(limits=LimitsConfig())
        self._states: dict[str, TaskAccessState] = {}
        self._workbooks: dict[str, dict[str, dict[int, dict[int, Any]]]] = {}
        self.calls: list[dict[str, Any]] = []
        self.released: list[str] = []
        self.call_handler = call_handler
        self.gateway = SimpleNamespace(
            get_task_state=self._task_state, finalize_task=self._finalize
        )
        self._definitions = _definitions()

    def _task_state(self, task_id: str) -> TaskAccessState:
        if task_id not in self._states:
            self._states[task_id] = TaskAccessState(task_id=task_id)
        return self._states[task_id]

    def _finalize(self, task_id: str) -> None:
        self._task_state(task_id).finalized = True

    async def get_agent_tools(self, agent_id: str):
        assert agent_id == "file_agent"
        return list(self._definitions)

    def _resolve_workspace_path(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            path = self.workspace.root / path
        return path.resolve()

    def _success(self, server: str, tool: str, data: dict[str, Any], context: ToolCallContext):
        return ToolCallResult(
            success=True,
            server_name=server,
            tool_name=tool,
            data=data,
            duration_ms=1.0,
            request_id=context.request_id,
            task_id=context.task_id,
            agent_id=context.agent_id,
        )

    def _failure(
        self,
        server: str,
        tool: str,
        category: ErrorCategory,
        message: str,
        context: ToolCallContext,
        retryable: bool = False,
    ):
        return ToolCallResult(
            success=False,
            server_name=server,
            tool_name=tool,
            data=None,
            error=ToolCallError(category=category, message=message, retryable=retryable),
            duration_ms=1.0,
            request_id=context.request_id,
            task_id=context.task_id,
            agent_id=context.agent_id,
        )

    async def call_tool(self, server_name, tool_name, arguments, context):
        self.calls.append(
            {
                "server_name": server_name,
                "tool_name": tool_name,
                "arguments": arguments,
                "context": context,
            }
        )
        if self.call_handler is not None:
            outcome = self.call_handler(server_name, tool_name, arguments, context)
            if asyncio.iscoroutine(outcome):
                outcome = await outcome
            if outcome is not None:
                return outcome
        if tool_name == "read_text_file":
            target = self._resolve_workspace_path(arguments["path"])
            return self._success(
                server_name, tool_name, {"text": target.read_text(encoding="utf-8")}, context
            )
        if tool_name == "create_workbook":
            target = self._resolve_workspace_path(arguments["filepath"])
            if target.exists():
                return self._failure(
                    server_name,
                    tool_name,
                    ErrorCategory.APPROVAL_REQUIRED,
                    "目标交付文件已存在，覆盖需要审批",
                    context,
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"stub-xlsx")
            self._task_state(context.task_id).created_files.add(str(target))
            self._workbooks[str(target)] = {"Sheet1": {}}
            return self._success(server_name, tool_name, {"text": "created"}, context)
        if tool_name == "create_worksheet":
            target = self._resolve_workspace_path(arguments["filepath"])
            workbook = self._workbooks.setdefault(str(target), {"Sheet1": {}})
            workbook.setdefault(arguments["sheet_name"], {})
            return self._success(server_name, tool_name, {"text": "ok"}, context)
        if tool_name == "write_data_to_excel":
            target = self._resolve_workspace_path(arguments["filepath"])
            workbook = self._workbooks.setdefault(str(target), {"Sheet1": {}})
            cells = workbook.setdefault(arguments.get("sheet_name", "Sheet1"), {})
            for row_index, row in enumerate(arguments.get("data", []), start=1):
                for col_index, value in enumerate(row, start=1):
                    cells.setdefault(row_index, {})[col_index] = value
            return self._success(server_name, tool_name, {"text": "ok"}, context)
        if tool_name == "get_workbook_metadata":
            target = self._resolve_workspace_path(arguments["filepath"])
            workbook = self._workbooks.get(str(target))
            if workbook is not None:
                sheets = list(workbook.keys())
                return self._success(
                    server_name,
                    tool_name,
                    {"text": repr({"sheets": sheets})},
                    context,
                )
            return self._success(server_name, tool_name, {"text": "ok"}, context)
        if tool_name == "read_data_from_excel":
            target = self._resolve_workspace_path(arguments["filepath"])
            workbook = self._workbooks.get(str(target), {})
            sheet = workbook.get(arguments.get("sheet_name", "Sheet1"), {})
            cells = [
                {"row": row_no, "column": col_no, "value": value}
                for row_no in sorted(sheet)
                for col_no, value in sorted(sheet[row_no].items())
            ]
            return self._success(
                server_name,
                tool_name,
                {"text": json.dumps({"cells": cells}, ensure_ascii=False)},
                context,
            )
        if tool_name in {"get_file_info", "list_directory"}:
            return self._success(server_name, tool_name, {"text": "ok"}, context)
        return self._failure(
            server_name, tool_name, ErrorCategory.TOOL_NOT_FOUND, "not found", context
        )

    @asynccontextmanager
    async def task_scope(self, task_id: str):
        try:
            yield self
        finally:
            self._finalize(task_id)
            self.released.append(task_id)


def _tool_call(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def _setup(tmp_path: Path, *, call_handler=None):
    stub = StubConnector(tmp_path / "workspace", call_handler=call_handler)
    (stub.workspace.input_dir / "data.txt").write_text("原始内容", encoding="utf-8")
    return stub



def _invoke_graph_direct(
    stub,
    llm,
    budget: FileAgentBudget,
    query: str,
    task_id: str,
    delivery_contract: dict[str, Any] | None = None,
):
    trusted = ToolCallContext(
        request_id=f"req-{task_id}", task_id=task_id, agent_id="file_agent"
    )
    context = {
        "connector": stub,
        "llm": llm,
        "trusted_context": trusted,
        "runtime_handle": FileAgentRuntimeHandle(),
        "budget": budget,
    }
    initial = {
        "user_query": query,
        "messages": [],
        "request_id": trusted.request_id,
        "task_id": task_id,
        "agent_id": "file_agent",
        "input_files": [],
        "output_files": [],
        "tool_call_count": 0,
        "model_call_count": 0,
        "task_status": "running",
        "errors": [],
        "pending_approval": None,
        "final_result": None,
        "delivery_contract": delivery_contract,
        "execution_evidence": {},
    }

    async def run():
        async with stub.task_scope(task_id):
            return await file_agent_graph.ainvoke(
                initial, context=context, config={"recursion_limit": budget.max_graph_steps}
            )

    return asyncio.run(run())


def test_multi_step_tool_loop_and_finalize(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "filesystem__read_text_file", {"path": "input/data.txt"}, "call-1"
                    )
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/report.xlsx"},
                        "call-2",
                    )
                ],
            ),
            AIMessage(content="已完成，文件 output/report.xlsx 已生成。"),
        ]
    )
    agent = FileAgent(stub, llm=llm)

    result = asyncio.run(
        agent.run(
            "读取 input/data.txt 并生成报表",
            input_files=["input/data.txt"],
            task_id="task-unit-1",
            request_id="req-unit-1",
            delivery_contract={
                "delivery_type": "text_and_file",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/report.xlsx"],
            },
        )
    )

    assert result["status"] == "completed"
    assert result["tool_call_count"] == 2
    assert result["model_call_count"] == 3
    assert result["assistant_message"].endswith("output/report.xlsx 已生成。")
    assert result["errors"] == []
    assert len(result["output_files"]) == 1
    output = result["output_files"][0]
    assert output["relative_path"] == "output/report.xlsx"
    assert output["zone"] == "output"
    assert Path(output["path"]).is_file()
    assert output["size_bytes"] > 0
    assert result["pending_approval"] is None

    # 工具绑定只包含 8 个业务白名单 MCP 工具 + 本地确定性工具
    bound_names = {item["function"]["name"] for item in llm.bound_tools}
    assert "filesystem__read_text_file" in bound_names
    assert "excel__create_workbook" in bound_names
    assert GROUP_SUM_CSV_ALIAS in bound_names
    assert len(bound_names) == 9
    assert "excel__delete_worksheet" not in bound_names
    assert "filesystem__write_file" not in bound_names

    # 消息协议完整性：第二次模型调用可见第一条 ToolMessage，第三次可见两条
    assert isinstance(llm.seen_messages[0][0], SystemMessage)
    first_user = llm.seen_messages[0][1]
    assert isinstance(first_user, HumanMessage)
    assert "交付契约（业务层已提供" in first_user.content
    assert "text_and_file" in first_user.content
    assert "output/report.xlsx" in first_user.content
    third_messages = llm.seen_messages[2]
    tool_messages = [m for m in third_messages if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_messages] == ["call-1", "call-2"]
    assert all(m.status == "success" for m in tool_messages)
    assert json.loads(tool_messages[0].content)["data"]["text"] == "原始内容"

    # 可信上下文：调用使用业务层注入的 request_id / task_id / agent_id
    assert len(stub.calls) == 2
    for call in stub.calls:
        assert call["context"].request_id == "req-unit-1"
        assert call["context"].task_id == "task-unit-1"
        assert call["context"].agent_id == "file_agent"
    assert stub.released == ["task-unit-1"]
    assert (stub.workspace.input_dir / "data.txt").read_text(encoding="utf-8") == "原始内容"
    assert stub._task_state("task-unit-1").finalized is True


def test_unauthorized_tool_call_is_blocked_and_reported(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__delete_worksheet",
                        {"filepath": "output/report.xlsx", "sheet_name": "Sheet1"},
                        "call-delete",
                    )
                ],
            ),
            AIMessage(content="该操作需要人工审批，未执行。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "删除 Sheet1",
            task_id="task-denied",
            delivery_contract={"delivery_type": "text_only"},
        )
    )

    assert result["status"] == "failed"
    assert stub.calls == []
    assert result["errors"][0]["category"] == "PERMISSION_DENIED"
    tool_message = [m for m in llm.seen_messages[1] if isinstance(m, ToolMessage)][0]
    assert tool_message.tool_call_id == "call-delete"
    assert tool_message.status == "error"
    assert json.loads(tool_message.content)["error"]["category"] == "PERMISSION_DENIED"
    assert not (stub.workspace.output_dir / "report.xlsx").exists()


def test_invalid_arguments_return_error_tool_message(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[_tool_call("excel__create_workbook", {}, "call-invalid")],
            ),
            AIMessage(content="参数不完整，未生成文件。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "创建报表",
            task_id="task-invalid",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "failed"
    assert result["errors"][0]["category"] == "INVALID_ARGUMENT"
    assert stub.calls == []
    tool_message = [m for m in llm.seen_messages[1] if isinstance(m, ToolMessage)][0]
    assert tool_message.tool_call_id == "call-invalid"
    assert json.loads(tool_message.content)["error"]["category"] == "INVALID_ARGUMENT"


def test_tool_execution_failure_is_preserved_without_adapter_retry(tmp_path: Path):
    def handler(server, tool, args, ctx):
        return ToolCallResult(
            success=False,
            server_name=server,
            tool_name=tool,
            data=None,
            error=ToolCallError(
                category=ErrorCategory.TOOL_EXECUTION_ERROR,
                message="模拟工具失败",
                retryable=False,
            ),
            duration_ms=2.0,
            request_id=ctx.request_id,
            task_id=ctx.task_id,
            agent_id=ctx.agent_id,
        )

    stub = _setup(tmp_path, call_handler=handler)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "filesystem__read_text_file", {"path": "input/data.txt"}, "call-fail"
                    )
                ],
            ),
            AIMessage(content="读取失败，无法继续。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "读取文件",
            task_id="task-tool-fail",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "failed"
    assert result["errors"][0]["category"] == "TOOL_EXECUTION_ERROR"
    assert len(stub.calls) == 1  # 非超时写入/工具失败不自动重试
    tool_message = [m for m in llm.seen_messages[1] if isinstance(m, ToolMessage)][0]
    assert tool_message.status == "error"
    assert json.loads(tool_message.content)["error"]["message"] == "模拟工具失败"


def test_high_risk_approval_required_stops_batch_and_skips_remaining(tmp_path: Path):
    def handler(server, tool, args, ctx):
        if tool == "write_data_to_excel":
            return ToolCallResult(
                success=False,
                server_name=server,
                tool_name=tool,
                data=None,
                error=ToolCallError(
                    category=ErrorCategory.APPROVAL_REQUIRED,
                    message="任务已交付结束，修改交付文件需要审批",
                    retryable=False,
                ),
                duration_ms=1.0,
                request_id=ctx.request_id,
                task_id=ctx.task_id,
                agent_id=ctx.agent_id,
            )
        return None

    stub = _setup(tmp_path, call_handler=handler)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": "output/report.xlsx",
                            "sheet_name": "Sheet1",
                            "data": [["篡改", 1]],
                        },
                        "call-approval",
                    ),
                    _tool_call(
                        "excel__read_data_from_excel",
                        {"filepath": "output/report.xlsx", "sheet_name": "Sheet1"},
                        "call-after-approval",
                    ),
                ],
            ),
            AIMessage(content="不应该再次调用模型"),
        ]
    )
    graph_state = _invoke_graph_direct(
        stub,
        llm,
        FileAgentBudget(),
        "修改交付文件",
        "task-approval",
        delivery_contract={
            "delivery_type": "file_only",
            "required_file_formats": ["xlsx"],
            "expected_filenames": ["output/report.xlsx"],
        },
    )
    result = graph_state["final_result"]

    assert result["status"] == "needs_approval"
    assert llm.calls == 1  # 审批阻断后不再继续调用模型
    assert len(stub.calls) == 1  # 同一批后续工具调用未执行
    assert result["pending_approval"]["tool"] == "excel__write_data_to_excel"
    assert result["pending_approval"]["tool_call_id"] == "call-approval"
    assert result["errors"][0]["category"] == "APPROVAL_REQUIRED"
    tool_messages = {
        m.tool_call_id: m for m in graph_state["messages"] if isinstance(m, ToolMessage)
    }
    assert set(tool_messages) == {"call-approval", "call-after-approval"}
    assert tool_messages["call-approval"].status == "error"
    assert tool_messages["call-after-approval"].status == "error"
    assert (
        json.loads(tool_messages["call-after-approval"].content)["error"]["category"]
        == "APPROVAL_REQUIRED"
    )


def test_model_call_budget_exhausted(tmp_path: Path):
    stub = _setup(tmp_path)
    call = _tool_call("filesystem__get_file_info", {"path": "input/data.txt"}, "call-x")
    llm = ScriptedLLM(
        [AIMessage(content="", tool_calls=[call]), AIMessage(content="", tool_calls=[call])]
    )
    budget = FileAgentBudget(max_model_calls=2, max_tool_calls=10, max_graph_steps=30)
    result = asyncio.run(
        FileAgent(stub, llm=llm, budget=budget).run(
            "一直读取",
            task_id="task-model-budget",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "budget_exhausted"
    assert result["model_call_count"] == 2
    assert result["tool_call_count"] == 2
    assert llm.calls == 2
    assert len(stub.calls) == 2
    assert any(e["category"] == "MODEL_CALL_BUDGET_EXCEEDED" for e in result["errors"])


def test_default_budget_supports_longer_realistic_loop(tmp_path: Path):
    default_budget = FileAgentBudget()
    assert default_budget.max_model_calls == 12
    assert default_budget.max_tool_calls == 30
    assert default_budget.max_graph_steps == 40
    assert default_budget.task_timeout_seconds == 180.0

    stub = _setup(tmp_path)
    call = _tool_call("filesystem__get_file_info", {"path": "input/data.txt"}, "call-loop-ok")
    script = [AIMessage(content="", tool_calls=[call]) for _ in range(9)]
    script.append(AIMessage(content="长流程完成。"))
    llm = ScriptedLLM(script)
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "多步读取后总结",
            task_id="task-default-budget",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    # 旧默认 8 次预算会在第 9 次 call_model 处耗尽；调整后 10 次模型调用可正常完成。
    assert result["status"] == "completed"
    assert result["model_call_count"] == 10
    assert result["tool_call_count"] == 9
    assert result["errors"] == []


def test_tool_call_budget_exhausted_preserves_all_tool_call_ids(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call("filesystem__get_file_info", {"path": "input/data.txt"}, "call-a"),
                    _tool_call("filesystem__get_file_info", {"path": "input/data.txt"}, "call-b"),
                ],
            )
        ]
    )
    budget = FileAgentBudget(max_model_calls=5, max_tool_calls=1, max_graph_steps=30)
    graph_state = _invoke_graph_direct(
        stub,
        llm,
        budget,
        "批量读取",
        "task-tool-budget",
        delivery_contract={"delivery_type": "text_only"},
    )
    result = graph_state["final_result"]
    assert result["status"] == "budget_exhausted"
    assert result["tool_call_count"] == 1
    assert len(stub.calls) == 1
    tool_messages = [m for m in graph_state["messages"] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_messages] == ["call-a", "call-b"]
    assert tool_messages[0].status == "success"
    assert tool_messages[1].status == "error"
    assert (
        json.loads(tool_messages[1].content)["error"]["category"]
        == "TOOL_CALL_BUDGET_EXCEEDED"
    )
    assert any(e["category"] == "TOOL_CALL_BUDGET_EXCEEDED" for e in result["errors"])


def test_graph_step_limit_returns_budget_exhausted(tmp_path: Path):
    stub = _setup(tmp_path)
    call = _tool_call("filesystem__get_file_info", {"path": "input/data.txt"}, "call-loop")
    llm = ScriptedLLM([AIMessage(content="", tool_calls=[call])])
    budget = FileAgentBudget(
        max_model_calls=50, max_tool_calls=50, max_graph_steps=5, task_timeout_seconds=30
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm, budget=budget).run("循环读取", task_id="task-step-limit")
    )
    assert result["status"] == "budget_exhausted"
    assert any(e["category"] == "GRAPH_STEP_LIMIT" for e in result["errors"])
    assert stub.released == ["task-step-limit"]


def test_model_error_returns_failed_and_releases_resources(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(error=RuntimeError("模拟模型异常"))
    result = asyncio.run(FileAgent(stub, llm=llm).run("读取文件", task_id="task-model-err"))
    assert result["status"] == "failed"
    assert result["model_call_count"] == 1
    assert result["errors"][0]["category"] == "TOOL_EXECUTION_ERROR"
    assert stub.released == ["task-model-err"]


def test_cancellation_releases_task_scope(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(FileAgent(stub, llm=llm).run("读取文件", task_id="task-cancel"))
    assert stub.released == ["task-cancel"]


def test_invalid_input_files_rejected_before_model_call(tmp_path: Path):
    stub = _setup(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    llm = ScriptedLLM([AIMessage(content="不会调用")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "读取文件", input_files=["../outside.txt"], task_id="task-outside"
        )
    )
    assert result["status"] == "failed"
    assert result["errors"][0]["category"] == "PATH_OUT_OF_SCOPE"
    assert llm.calls == 0
    assert stub.calls == []

    llm2 = ScriptedLLM([AIMessage(content="不会调用")])
    result2 = asyncio.run(
        FileAgent(stub, llm=llm2).run(
            "读取文件", input_files=["input/missing.csv"], task_id="task-missing"
        )
    )
    assert result2["status"] == "failed"
    assert result2["errors"][0]["category"] == "INVALID_ARGUMENT"
    assert llm2.calls == 0


def test_prepare_context_rejects_mismatched_trusted_context(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="不会调用")])
    trusted = ToolCallContext(request_id="req-x", task_id="other-task", agent_id="file_agent")
    context = {
        "connector": stub,
        "llm": llm,
        "trusted_context": trusted,
        "runtime_handle": FileAgentRuntimeHandle(),
        "budget": FileAgentBudget(),
    }
    state = {
        "user_query": "读取",
        "messages": [],
        "request_id": "req-x",
        "task_id": "forged-task",
        "agent_id": "file_agent",
        "input_files": [],
    }
    result = asyncio.run(file_agent_graph.ainvoke(state, context=context))
    final_result = result["final_result"]
    assert final_result["status"] == "failed"
    assert final_result["errors"][0]["category"] == "PERMISSION_DENIED"
    assert llm.calls == 0


def test_finalize_rejects_unverified_output_claim(tmp_path: Path):
    # V1.1：原先基于文本正则的 OUTPUT_NOT_VERIFIED 已由结构化契约 + Gateway 归属校验替代。
    # file_only 契约要求 xlsx，但模型未调用任何工具、未生成任务归属文件，必须确定性失败。
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="已生成 output/fake_report.xlsx，请查收。")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "生成报表",
            task_id="task-fake-output",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/fake_report.xlsx"],
            },
        )
    )
    assert result["status"] == "failed"
    assert result["output_files"] == []
    assert result["delivery_contract"]["delivery_type"] == "file_only"
    assert result["execution_evidence"]["delivery_contract"]["delivery_type"] == "file_only"
    assert any(
        e["category"] == "OUTPUT_FILE_MISSING" and e["status"] == "terminal"
        for e in result["errors"]
    )


def test_missing_output_file_before_finalize_marks_failed(tmp_path: Path):
    def handler(server, tool, args, ctx):
        if tool == "create_workbook":
            target = Path(stub.workspace.root / args["filepath"]).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"temporary")
            stub._task_state(ctx.task_id).created_files.add(str(target))
            target.unlink()  # 模拟生成后文件丢失
            return stub._success(server, tool, {"text": "created"}, ctx)
        return None

    stub = _setup(tmp_path, call_handler=handler)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/lost.xlsx"},
                        "call-lost",
                    )
                ],
            ),
            AIMessage(content="完成"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "生成报表",
            task_id="task-lost-output",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
            },
        )
    )
    assert result["status"] == "failed"
    assert result["output_files"] == []
    assert any(e["category"] == "OUTPUT_FILE_MISSING" for e in result["errors"])


def test_local_deterministic_group_sum_csv_business_data(tmp_path: Path):
    stub = _setup(tmp_path)
    (stub.workspace.input_dir / "sales.csv").write_text(
        "地区,销售额\n华东,1200\n华南,800\n华东,300\n华北,1500\n", encoding="utf-8"
    )
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        GROUP_SUM_CSV_ALIAS,
                        {
                            "path": "input/sales.csv",
                            "group_by": "地区",
                            "value_column": "销售额",
                        },
                        "call-sum",
                    )
                ],
            ),
            AIMessage(content="汇总完成：华东 1500，华南 800，华北 1500，总销售额 3800。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "按地区汇总销售额",
            task_id="task-csv-sum",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "completed"
    assert result["tool_call_count"] == 1
    tool_message = [m for m in llm.seen_messages[1] if isinstance(m, ToolMessage)][0]
    payload = json.loads(tool_message.content)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["groups"] == [
        {"地区": "华东", "销售额": 1500, "row_count": 2},
        {"地区": "华南", "销售额": 800, "row_count": 1},
        {"地区": "华北", "销售额": 1500, "row_count": 1},
    ]
    assert data["total"] == 3800
    assert data["row_count"] == 4
    assert stub.calls == []  # 本地工具不经过 MCP Connector


def test_group_sum_csv_validation_and_path_safety(tmp_path: Path):
    stub = _setup(tmp_path)
    (stub.workspace.input_dir / "sales.csv").write_text(
        "地区,销售额\n华东,1200\n", encoding="utf-8"
    )
    ctx = ToolCallContext(request_id="r", task_id="t", agent_id="file_agent")
    with pytest.raises(Exception) as missing_col:
        group_sum_csv(
            stub,
            {"path": "input/sales.csv", "group_by": "区域", "value_column": "销售额"},
            ctx,
        )
    assert "缺少列" in str(missing_col.value)

    (stub.workspace.input_dir / "bad.csv").write_text(
        "地区,销售额\n华东,abc\n", encoding="utf-8"
    )
    with pytest.raises(ValueError) as bad_number:
        group_sum_csv(
            stub,
            {"path": "input/bad.csv", "group_by": "地区", "value_column": "销售额"},
            ctx,
        )
    assert "不是合法数字" in str(bad_number.value)

    with pytest.raises(Exception) as traversal:
        group_sum_csv(
            stub,
            {"path": "../outside.csv", "group_by": "地区", "value_column": "销售额"},
            ctx,
        )
    assert "工作区" in str(traversal.value) or "越出" in str(traversal.value)


# ===================== V1.1 交付校验与错误恢复定向用例（CASE-01 ~ CASE-11） =====================


def test_case_01_text_only_answer_mentions_example_file_path_completes(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "filesystem__read_text_file", {"path": "input/data.txt"}, "call-read"
                    )
                ],
            ),
            AIMessage(
                content=(
                    "根据文件内容整理结论如下。如需留存可参考 "
                    "output/sales_summary.xlsx 的示例结构；本次未生成 Excel 交付文件。"
                )
            ),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "总结文件内容，不要生成文件",
            task_id="case-01",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "completed"
    assert result["output_files"] == []
    assert result["errors"] == []
    assert result["execution_evidence"]["delivery_contract"]["delivery_type"] == "text_only"
    assert result["execution_evidence"]["task_status"] == "completed"
    assert not (stub.workspace.output_dir / "sales_summary.xlsx").exists()


def test_case_02_text_only_explicitly_no_file_completes(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="仅提供文本结论，本次不生成任何文件，也不创建 Excel。")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "给出文本结论",
            task_id="case-02",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "completed"
    assert result["output_files"] == []
    assert result["errors"] == []
    assert stub.calls == []


def test_case_03_file_only_missing_required_file_fails(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="已完成文件交付，请查收 output/sales_report.xlsx。")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "生成销售报表",
            task_id="case-03",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/sales_report.xlsx"],
            },
        )
    )
    assert result["status"] == "failed"
    assert result["output_files"] == []
    assert any(
        e["category"] == "OUTPUT_FILE_MISSING" and e["status"] == "terminal"
        for e in result["errors"]
    )
    assert result["execution_evidence"]["generated_files"] == []


def test_case_04_file_exists_but_not_owned_by_current_task_fails(tmp_path: Path):
    stub = _setup(tmp_path)
    existing = stub.workspace.output_dir / "report.xlsx"
    existing.write_bytes(b"pre-existing-other-task")
    llm = ScriptedLLM([AIMessage(content="已生成 output/report.xlsx。")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "生成报表",
            task_id="case-04",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/report.xlsx"],
            },
        )
    )
    assert result["status"] == "failed"
    assert result["output_files"] == []
    assert result["execution_evidence"]["generated_files"] == []
    assert any(
        e["category"] == "OUTPUT_NOT_OWNED" and e["status"] == "terminal"
        for e in result["errors"]
    )
    assert existing.read_bytes() == b"pre-existing-other-task"


def _sales_csv(stub) -> None:
    (stub.workspace.input_dir / "sales.csv").write_text(
        "地区,销售额\n华东,1200\n华南,800\n华东,300\n华北,1500\n", encoding="utf-8"
    )


def _sales_workbook_contract() -> dict[str, Any]:
    return {
        "delivery_type": "text_and_file",
        "required_file_formats": ["xlsx"],
        "expected_filenames": ["output/sales_report.xlsx"],
        "required_sheets": ["Sheet1", "汇总数据"],
        "required_content": {
            "kind": "csv_group_sum",
            "source_path": "input/sales.csv",
            "group_by": "地区",
            "value_column": "销售额",
            "require_total": True,
        },
        "require_readback_verification": True,
    }


def test_case_05_generated_file_passes_required_validation_completes(tmp_path: Path):
    stub = _setup(tmp_path)
    _sales_csv(stub)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/sales_report.xlsx"},
                        "call-create",
                    ),
                    _tool_call(
                        "excel__create_worksheet",
                        {"filepath": "output/sales_report.xlsx", "sheet_name": "汇总数据"},
                        "call-sheet",
                    ),
                    _tool_call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": "output/sales_report.xlsx",
                            "sheet_name": "汇总数据",
                            "data": [
                                ["地区", "销售额"],
                                ["华东", 1500],
                                ["华南", 800],
                                ["华北", 1500],
                                ["合计", 3800],
                            ],
                        },
                        "call-write",
                    ),
                ],
            ),
            AIMessage(content="已生成 output/sales_report.xlsx，包含原始数据与汇总数据。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "按地区汇总销售额并生成 Excel 报表",
            task_id="case-05",
            delivery_contract=_sales_workbook_contract(),
        )
    )
    assert result["status"] == "completed"
    assert result["errors"] == []
    assert len(result["output_files"]) == 1
    assert result["output_files"][0]["relative_path"] == "output/sales_report.xlsx"
    evidence = result["execution_evidence"]
    assert evidence["generated_files"][0]["exists"] is True
    assert evidence["generated_files"][0]["owned_by_current_task"] is True
    assert evidence["generated_files"][0]["format"] == "xlsx"
    assert evidence["readback_verification"]["verified"] is True
    content = evidence["content_verification"]
    assert content["verified"] is True
    assert content["deterministic"]["total"] == 3800
    assert len(content["matched_groups"]) == 3
    assert content["total_matched"] is True
    assert content["mismatches"] == []


def test_case_06_file_content_differs_from_deterministic_result_fails(tmp_path: Path):
    stub = _setup(tmp_path)
    _sales_csv(stub)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/sales_report.xlsx"},
                        "call-create",
                    ),
                    _tool_call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": "output/sales_report.xlsx",
                            "sheet_name": "Sheet1",
                            "data": [
                                ["地区", "销售额"],
                                ["华东", 900],
                                ["华南", 800],
                                ["华北", 1500],
                                ["合计", 3800],
                            ],
                        },
                        "call-write",
                    ),
                    _tool_call(
                        "excel__create_worksheet",
                        {"filepath": "output/sales_report.xlsx", "sheet_name": "汇总数据"},
                        "call-sheet",
                    ),
                    _tool_call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": "output/sales_report.xlsx",
                            "sheet_name": "汇总数据",
                            "data": [["地区", "销售额"], ["华东", 900]],
                        },
                        "call-write-summary",
                    ),
                ],
            ),
            AIMessage(content="已生成 output/sales_report.xlsx。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "按地区汇总销售额并生成 Excel 报表",
            task_id="case-06",
            delivery_contract=_sales_workbook_contract(),
        )
    )
    assert result["status"] == "failed"
    assert len(result["output_files"]) == 1
    assert any(
        e["category"] == "CONTENT_MISMATCH" and e["status"] == "terminal"
        for e in result["errors"]
    )
    content = result["execution_evidence"]["content_verification"]
    assert content["verified"] is False
    assert any(item.get("地区") == "华东" for item in content["mismatches"])


def test_case_07_argument_error_then_corrected_retains_resolved_history(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook", {}, "call-bad-args"
                    )
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/report.xlsx"},
                        "call-corrected",
                    )
                ],
            ),
            AIMessage(content="已修正参数并生成 output/report.xlsx。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "生成报表",
            task_id="case-07",
            delivery_contract={
                "delivery_type": "text_and_file",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/report.xlsx"],
            },
        )
    )
    assert result["status"] == "completed"
    original = [e for e in result["errors"] if e["category"] == "INVALID_ARGUMENT"]
    assert len(original) == 1
    assert original[0]["status"] == "resolved"
    assert original[0]["tool_call_id"] == "call-bad-args"
    assert original[0]["resolved_by"] == "call-corrected"
    assert "纠正/替代关系" in original[0]["resolution_reason"]
    recovery = result["execution_evidence"]["error_recovery"]
    assert recovery["unresolved"] == []
    assert [item["category"] for item in recovery["resolved"]] == ["INVALID_ARGUMENT"]
    assert any(
        item["tool_call_id"] == "call-corrected"
        for item in result["execution_evidence"]["successful_tools"]
    )


def test_case_08_unrelated_tool_success_does_not_resolve_original_error(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call("excel__create_workbook", {}, "call-bad-args")
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "filesystem__get_file_info",
                        {"path": "input/data.txt"},
                        "call-unrelated",
                    )
                ],
            ),
            AIMessage(content="处理完成。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "读取信息",
            task_id="case-08",
            delivery_contract={"delivery_type": "text_only"},
        )
    )
    assert result["status"] == "failed"
    errors = [e for e in result["errors"] if e["category"] == "INVALID_ARGUMENT"]
    assert len(errors) == 1
    assert errors[0]["status"] == "unresolved"
    assert "resolved_by" not in errors[0]
    recovery = result["execution_evidence"]["error_recovery"]
    assert recovery["resolved"] == []
    assert [item["category"] for item in recovery["unresolved"]] == ["INVALID_ARGUMENT"]
    assert any(
        item["tool_call_id"] == "call-unrelated"
        for item in result["execution_evidence"]["successful_tools"]
    )


def test_case_09_high_risk_approval_keeps_needs_approval(tmp_path: Path):
    stub = _setup(tmp_path)
    existing = stub.workspace.output_dir / "existing.xlsx"
    existing.write_bytes(b"locked")
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/existing.xlsx"},
                        "call-approval",
                    )
                ],
            ),
            AIMessage(content="不应再次调用模型"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "覆盖生成报表",
            task_id="case-09",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/existing.xlsx"],
            },
        )
    )
    assert result["status"] == "needs_approval"
    assert result["pending_approval"]["tool"] == "excel__create_workbook"
    assert result["pending_approval"]["tool_call_id"] == "call-approval"
    assert result["errors"][0]["category"] == "APPROVAL_REQUIRED"
    assert result["errors"][0]["status"] == "terminal"
    assert result["output_files"] == []
    assert llm.calls == 1
    assert existing.read_bytes() == b"locked"


def test_case_10_model_budget_exhausted_with_partial_file_preserves_status(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "excel__create_workbook",
                        {"filepath": "output/partial.xlsx"},
                        "call-partial",
                    )
                ],
            ),
            AIMessage(content="不会再次调用模型"),
        ]
    )
    budget = FileAgentBudget(max_model_calls=1, max_tool_calls=10, max_graph_steps=30)
    result = asyncio.run(
        FileAgent(stub, llm=llm, budget=budget).run(
            "生成报表",
            task_id="case-10",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/partial.xlsx"],
            },
        )
    )
    assert result["status"] == "budget_exhausted"
    assert result["status"] != "completed"
    assert llm.calls == 1
    assert len(result["output_files"]) == 1
    assert result["output_files"][0]["relative_path"] == "output/partial.xlsx"
    assert result["execution_evidence"]["generated_files"][0]["exists"] is True
    assert any(
        e["category"] == "MODEL_CALL_BUDGET_EXCEEDED" and e["status"] == "terminal"
        for e in result["errors"]
    )
    assert result["execution_evidence"]["task_status"] == "budget_exhausted"


def test_case_11_invalid_trusted_contract_rejected_before_model_call(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="不应调用模型")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run(
            "读取文件",
            task_id="case-11-invalid-trusted",
            delivery_contract={
                "delivery_type": "text_only",
                "required_file_formats": ["xlsx"],
            },
        )
    )
    assert result["status"] == "failed"
    assert llm.calls == 0
    assert stub.calls == []
    assert result["errors"][0]["category"] == "INVALID_DELIVERY_CONTRACT"
    assert result["errors"][0]["status"] == "terminal"
    assert result["output_files"] == []


def test_case_11_missing_contract_without_declaration_fails_explicitly(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM([AIMessage(content="直接给出文本答案。")])
    result = asyncio.run(
        FileAgent(stub, llm=llm).run("总结内容", task_id="case-11-missing-contract")
    )
    assert result["status"] == "failed"
    assert result["delivery_contract"] is None
    assert any(
        e["category"] == "DELIVERY_CONTRACT_MISSING" and e["status"] == "terminal"
        for e in result["errors"]
    )
    assert result["execution_evidence"]["delivery_contract"] is None


def test_case_11_missing_contract_bounded_correction_and_resolution(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "filesystem__read_text_file",
                        {"path": "input/data.txt"},
                        "call-blocked",
                    )
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        DECLARE_CONTRACT_ALIAS,
                        {"delivery_type": "file_only", "required_file_formats": ["pdf"]},
                        "call-invalid-declare",
                    ),
                    _tool_call(
                        "filesystem__read_text_file",
                        {"path": "input/data.txt"},
                        "call-skipped",
                    ),
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        DECLARE_CONTRACT_ALIAS,
                        {"delivery_type": "text_only"},
                        "call-valid-declare",
                    )
                ],
            ),
            AIMessage(content="已完成文本总结。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run("总结内容", task_id="case-11-correction")
    )
    assert result["status"] == "completed"
    assert stub.calls == []  # 契约通过校验前业务工具从未触达 Connector
    assert result["delivery_contract"]["delivery_type"] == "text_only"
    assert result["tool_call_count"] == 3
    categories = {e["category"]: e for e in result["errors"]}
    assert categories["DELIVERY_CONTRACT_REQUIRED"]["status"] == "resolved"
    assert categories["DELIVERY_CONTRACT_REQUIRED"]["resolved_by"] == "call-valid-declare"
    assert categories["INVALID_ARGUMENT"]["status"] == "resolved"
    assert categories["INVALID_ARGUMENT"]["resolved_by"] == "call-valid-declare"
    recovery = result["execution_evidence"]["error_recovery"]
    assert recovery["unresolved"] == []
    assert recovery["terminal"] == []
    assert len(recovery["resolved"]) == 2
    tool_messages = {
        m.tool_call_id: m
        for m in llm.seen_messages[-1]
        if isinstance(m, ToolMessage)
    }
    assert tool_messages["call-blocked"].status == "error"
    assert (
        json.loads(tool_messages["call-blocked"].content)["error"]["category"]
        == "DELIVERY_CONTRACT_REQUIRED"
    )
    assert tool_messages["call-skipped"].status == "error"
    assert (
        json.loads(tool_messages["call-skipped"].content)["error"]["category"]
        == "DELIVERY_CONTRACT_REQUIRED"
    )


def test_case_11_contract_declared_same_turn_before_business_tools(tmp_path: Path):
    stub = _setup(tmp_path)
    llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        DECLARE_CONTRACT_ALIAS,
                        {"delivery_type": "text_only"},
                        "call-declare",
                    ),
                    _tool_call(
                        "filesystem__read_text_file",
                        {"path": "input/data.txt"},
                        "call-read",
                    ),
                ],
            ),
            AIMessage(content="文件内容为原始内容。"),
        ]
    )
    result = asyncio.run(
        FileAgent(stub, llm=llm).run("读取并总结", task_id="case-11-same-turn")
    )
    assert result["status"] == "completed"
    assert result["errors"] == []
    assert result["tool_call_count"] == 2
    assert len(stub.calls) == 1
    assert stub.calls[0]["tool_name"] == "read_text_file"
    successful = [
        item["alias"]
        for item in result["execution_evidence"]["successful_tools"]
    ]
    assert successful == [DECLARE_CONTRACT_ALIAS, "filesystem__read_text_file"]

