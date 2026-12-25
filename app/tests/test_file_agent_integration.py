"""File Agent V1.0 真实 MCP 集成测试：真实 Filesystem / Excel MCP + 模拟模型决策。

使用独立临时工作区，不修改真实用户文件；不调用任何大模型 API。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.agent.file_agent import FileAgent
from app.agent.file_agent.tools import GROUP_SUM_CSV_ALIAS
from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory
from app.mcp.schemas import ToolCallContext

pytestmark = pytest.mark.skipif(
    shutil.which("npx") is None or shutil.which("uvx") is None,
    reason="需要 npx 与 uvx 才能运行真实 Filesystem / Excel MCP Server",
)

SALES_CSV = "地区,销售额\n华东,1200\n华南,800\n华东,300\n华北,1500\n"


class ScriptedLLM:
    """确定性模拟模型决策，不进行任何网络或付费调用。"""

    def __init__(self, script: list[AIMessage]):
        self.script = script
        self.calls = 0
        self.bound_tools: list[dict[str, Any]] = []
        self.seen_messages: list[list[Any]] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        return self

    async def ainvoke(self, messages):
        self.seen_messages.append(list(messages))
        index = min(self.calls, len(self.script) - 1)
        self.calls += 1
        return self.script[index]


def _call(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def _cell_map(tool_message: ToolMessage) -> dict[str, object]:
    payload = json.loads(tool_message.content)
    assert payload["ok"] is True
    inner = json.loads(payload["data"]["text"])
    return {cell["address"]: cell["value"] for cell in inner["cells"]}


def _message_by_id(messages: list[Any], call_id: str) -> ToolMessage:
    for message in messages:
        if isinstance(message, ToolMessage) and message.tool_call_id == call_id:
            return message
    raise AssertionError(f"未找到 tool_call_id={call_id} 的 ToolMessage")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_file_agent_real_mcp_sales_report_pipeline(tmp_path: Path):
    async def scenario():
        workspace = tmp_path / "workspace"
        connector = MCPConnector(workspace_root=workspace)
        await connector.initialize()
        (workspace / "input").mkdir(parents=True, exist_ok=True)
        (workspace / "output").mkdir(parents=True, exist_ok=True)
        sales_path = workspace / "input" / "sales.csv"
        sales_path.write_text(SALES_CSV, encoding="utf-8")

        raw_rows = [
            ["地区", "销售额"],
            ["华东", 1200],
            ["华南", 800],
            ["华东", 300],
            ["华北", 1500],
        ]
        summary_rows = [
            ["地区", "销售额"],
            ["华东", 1500],
            ["华南", 800],
            ["华北", 1500],
        ]
        report_rel = "output/sales_report.xlsx"
        report_abs = workspace / report_rel
        script = [
            # 1. Filesystem MCP 读取 CSV
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "filesystem__read_text_file",
                        {"path": "input/sales.csv"},
                        "read-csv",
                    )
                ],
            ),
            # 2. 本地确定性分组汇总
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        GROUP_SUM_CSV_ALIAS,
                        {
                            "path": "input/sales.csv",
                            "group_by": "地区",
                            "value_column": "销售额",
                        },
                        "sum-csv",
                    )
                ],
            ),
            # 3. Excel MCP 创建工作簿
            AIMessage(
                content="",
                tool_calls=[
                    _call("excel__create_workbook", {"filepath": report_rel}, "create-wb")
                ],
            ),
            # 4. 同一批多个工具调用：写入原始数据 + 创建汇总工作表（串行执行）
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": report_rel,
                            "sheet_name": "Sheet1",
                            "data": raw_rows,
                        },
                        "write-raw",
                    ),
                    _call(
                        "excel__create_worksheet",
                        {"filepath": report_rel, "sheet_name": "Summary"},
                        "create-summary",
                    ),
                ],
            ),
            # 5. 写入汇总结果
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "excel__write_data_to_excel",
                        {
                            "filepath": report_rel,
                            "sheet_name": "Summary",
                            "data": summary_rows,
                        },
                        "write-summary",
                    )
                ],
            ),
            # 6. 回读两个工作表核对
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "excel__read_data_from_excel",
                        {
                            "filepath": report_rel,
                            "sheet_name": "Summary",
                            "start_cell": "A1",
                            "end_cell": "B4",
                        },
                        "read-summary",
                    ),
                    _call(
                        "excel__read_data_from_excel",
                        {
                            "filepath": report_rel,
                            "sheet_name": "Sheet1",
                            "start_cell": "A1",
                            "end_cell": "B5",
                        },
                        "read-raw",
                    ),
                ],
            ),
            AIMessage(
                content=(
                    "已完成销售数据汇总并生成报表 output/sales_report.xlsx："
                    "华东 1500，华南 800，华北 1500，总销售额 3800。"
                )
            ),
        ]
        llm = ScriptedLLM(script)
        task_id = "file-agent-integration-1"
        request_id = "req-file-agent-integration-1"

        result = await FileAgent(connector, llm=llm).run(
            "帮我按照地区汇总这份销售数据，并生成一份包含原始数据和汇总数据的 Excel 报表。",
            input_files=["input/sales.csv"],
            task_id=task_id,
            request_id=request_id,
            delivery_contract={
                "delivery_type": "text_and_file",
                "required_file_formats": ["xlsx"],
                "expected_filenames": ["output/sales_report.xlsx"],
                "required_sheets": ["Sheet1", "Summary"],
                "required_content": {
                    "kind": "csv_group_sum",
                    "source_path": "input/sales.csv",
                    "group_by": "地区",
                    "value_column": "销售额",
                    "require_total": False,
                },
                "require_readback_verification": True,
            },
        )

        # 1. 任务状态与交付文件
        assert result["status"] == "completed", result["errors"]
        assert result["errors"] == []
        assert result["request_id"] == request_id
        assert result["task_id"] == task_id
        assert result["agent_id"] == "file_agent"
        assert result["model_call_count"] == len(script)
        assert result["tool_call_count"] == 8
        assert result["assistant_message"].startswith("已完成销售数据汇总")
        assert len(result["output_files"]) == 1
        output = result["output_files"][0]
        assert output["relative_path"] == report_rel
        assert output["zone"] == "output"
        assert Path(output["path"]) == report_abs.resolve()
        assert report_abs.is_file() and report_abs.stat().st_size > 0

        # 2. 模型只绑定 8 个白名单 MCP 工具 + 本地确定性工具
        bound = [item["function"]["name"] for item in llm.bound_tools]
        assert len(bound) == 9
        assert "filesystem__read_text_file" in bound
        assert "excel__create_workbook" in bound
        assert "excel__write_data_to_excel" in bound
        assert GROUP_SUM_CSV_ALIAS in bound
        assert "excel__delete_worksheet" not in bound
        assert "filesystem__write_file" not in bound

        # 3. 工具消息协议与关键中间结果
        final_messages = llm.seen_messages[-1]
        tool_ids = [m.tool_call_id for m in final_messages if isinstance(m, ToolMessage)]
        assert tool_ids == [
            "read-csv",
            "sum-csv",
            "create-wb",
            "write-raw",
            "create-summary",
            "write-summary",
            "read-summary",
            "read-raw",
        ]
        assert all(m.status == "success" for m in final_messages if isinstance(m, ToolMessage))
        read_csv_message = _message_by_id(final_messages, "read-csv")
        assert json.loads(read_csv_message.content)["data"]["text"] == SALES_CSV
        sum_message = _message_by_id(final_messages, "sum-csv")
        sum_data = json.loads(sum_message.content)["data"]
        assert sum_data["groups"] == [
            {"地区": "华东", "销售额": 1500, "row_count": 2},
            {"地区": "华南", "销售额": 800, "row_count": 1},
            {"地区": "华北", "销售额": 1500, "row_count": 1},
        ]
        assert sum_data["total"] == 3800

        summary_cells = _cell_map(_message_by_id(final_messages, "read-summary"))
        assert [summary_cells[f"{c}1"] for c in "AB"] == ["地区", "销售额"]
        assert summary_cells["A2"] == "华东" and summary_cells["B2"] == 1500
        assert summary_cells["A3"] == "华南" and summary_cells["B3"] == 800
        assert summary_cells["A4"] == "华北" and summary_cells["B4"] == 1500
        raw_cells = _cell_map(_message_by_id(final_messages, "read-raw"))
        assert raw_cells["A1"] == "地区" and raw_cells["B1"] == "销售额"
        assert raw_cells["A2"] == "华东" and raw_cells["B2"] == 1200
        assert raw_cells["A3"] == "华南" and raw_cells["B3"] == 800
        assert raw_cells["A4"] == "华东" and raw_cells["B4"] == 300
        assert raw_cells["A5"] == "华北" and raw_cells["B5"] == 1500

        # 4. 原始文件内容未变化；任务结束连接释放
        assert sales_path.read_text(encoding="utf-8") == SALES_CSV
        for server_name in ("filesystem", "excel"):
            status = connector.get_server_status(server_name)
            assert status.active_connections == 0, server_name
            assert status.state.value in {"disconnected", "closed"}, server_name

        # 5. 使用新的只读任务从真实 Excel 文件独立回读，确认落盘内容精确一致
        verifier_ctx = ToolCallContext(
            request_id="req-verify", task_id="verify-readback", agent_id="file_agent"
        )
        async with connector.task_scope("verify-readback"):
            metadata = await connector.call_tool(
                "excel", "get_workbook_metadata", {"filepath": report_rel}, verifier_ctx
            )
            assert metadata.success is True, metadata.error
            assert "Sheet1" in metadata.data["text"] and "Summary" in metadata.data["text"]
            for sheet, cell_range in (("Summary", "A1:B4"), ("Sheet1", "A1:B5")):
                start_cell, end_cell = cell_range.split(":")
                readback = await connector.call_tool(
                    "excel",
                    "read_data_from_excel",
                    {
                        "filepath": report_rel,
                        "sheet_name": sheet,
                        "start_cell": start_cell,
                        "end_cell": end_cell,
                    },
                    verifier_ctx,
                )
                assert readback.success is True, readback.error
                cells = {
                    cell["address"]: cell["value"]
                    for cell in json.loads(readback.data["text"])["cells"]
                }
                if sheet == "Summary":
                    assert cells["B2"] == 1500 and cells["B3"] == 800 and cells["B4"] == 1500
                else:
                    assert cells["B2"] == 1200 and cells["B4"] == 300 and cells["B5"] == 1500
        for server_name in ("filesystem", "excel"):
            assert connector.get_server_status(server_name).active_connections == 0

        # 6. 任务结束后再次写入交付文件需审批，文件内容保持不变
        before_hash = _sha256(report_abs)
        delivered_ctx = ToolCallContext(
            request_id="req-after", task_id=task_id, agent_id="file_agent"
        )
        after = await connector.call_tool(
            "excel",
            "write_data_to_excel",
            {
                "filepath": report_rel,
                "sheet_name": "Summary",
                "data": [["篡改", 1]],
            },
            delivered_ctx,
        )
        assert after.success is False
        assert after.error.category == ErrorCategory.APPROVAL_REQUIRED
        assert _sha256(report_abs) == before_hash
        assert sales_path.read_text(encoding="utf-8") == SALES_CSV

        await connector.close()

    asyncio.run(scenario())


def test_file_agent_real_mcp_overwrite_is_blocked_for_approval(tmp_path: Path):
    async def scenario():
        workspace = tmp_path / "workspace"
        connector = MCPConnector(workspace_root=workspace)
        await connector.initialize()
        (workspace / "input").mkdir(parents=True, exist_ok=True)
        (workspace / "output").mkdir(parents=True, exist_ok=True)
        existing_rel = "output/existing_deliverable.xlsx"
        existing_abs = workspace / existing_rel

        # 先由另一个任务生成已有交付文件
        prep_ctx = ToolCallContext(
            request_id="req-prep", task_id="prep-task", agent_id="file_agent"
        )
        async with connector.task_scope("prep-task"):
            created = await connector.call_tool(
                "excel", "create_workbook", {"filepath": existing_rel}, prep_ctx
            )
            assert created.success is True, created.error
        before_hash = _sha256(existing_abs)

        llm = ScriptedLLM(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        _call(
                            "excel__create_workbook",
                            {"filepath": existing_rel},
                            "overwrite-existing",
                        )
                    ],
                ),
                AIMessage(content="不应继续调用模型"),
            ]
        )
        result = await FileAgent(connector, llm=llm).run(
            "重新生成报表并覆盖已有文件",
            task_id="task-overwrite",
            request_id="req-overwrite",
            delivery_contract={
                "delivery_type": "file_only",
                "required_file_formats": ["xlsx"],
                "expected_filenames": [existing_rel],
            },
        )
        assert result["status"] == "needs_approval"
        assert result["model_call_count"] == 1
        assert llm.calls == 1
        assert result["pending_approval"]["tool"] == "excel__create_workbook"
        assert result["pending_approval"]["tool_call_id"] == "overwrite-existing"
        assert result["errors"][0]["category"] == "APPROVAL_REQUIRED"
        assert _sha256(existing_abs) == before_hash
        for server_name in ("filesystem", "excel"):
            assert connector.get_server_status(server_name).active_connections == 0
        await connector.close()

    asyncio.run(scenario())
