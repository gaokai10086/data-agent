"""Excel MCP（haris-musa/excel-mcp-server 0.1.8）集成测试。

使用独立临时工作区，不修改真实业务数据与用户文件。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory
from app.mcp.permissions import load_mcp_permissions
from app.mcp.schemas import ToolCallContext
from app.mcp.server_registry import load_mcp_config

pytestmark = pytest.mark.skipif(
    shutil.which("uvx") is None, reason="需要 uvx 才能运行 excel-mcp-server"
)

EXPECTED_EXCEL_TOOLS = {
    "apply_formula",
    "validate_formula_syntax",
    "format_range",
    "read_data_from_excel",
    "write_data_to_excel",
    "create_workbook",
    "create_worksheet",
    "create_chart",
    "create_pivot_table",
    "create_table",
    "copy_worksheet",
    "delete_worksheet",
    "rename_worksheet",
    "get_workbook_metadata",
    "merge_cells",
    "unmerge_cells",
    "get_merged_cells",
    "copy_range",
    "delete_range",
    "validate_excel_range",
    "get_data_validation_info",
    "insert_rows",
    "insert_columns",
    "delete_sheet_rows",
    "delete_sheet_columns",
}


def _ctx(task_id: str, agent_id: str = "file_agent") -> ToolCallContext:
    return ToolCallContext(request_id=f"req-{task_id}", task_id=task_id, agent_id=agent_id)


def _cell_map(read_json_text: str) -> dict[str, object]:
    payload = json.loads(read_json_text)
    return {cell["address"]: cell["value"] for cell in payload["cells"]}


def test_excel_mcp_create_write_read_and_security(tmp_path: Path):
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
        report_path = workspace / "output" / "销售报告.xlsx"

        # 1. Tool Schema 发现
        discovery = await connector.discover_tools("excel")
        tools = {tool.name: tool for tool in discovery.tools}
        assert set(tools) == EXPECTED_EXCEL_TOOLS
        assert len(tools) == 25
        assert tools["create_workbook"].input_schema["required"] == ["filepath"]
        assert set(tools["write_data_to_excel"].input_schema["required"]) == {
            "filepath",
            "sheet_name",
            "data",
        }
        assert "filepath" in tools["write_data_to_excel"].input_schema["properties"]
        assert all(tool.schema_hash for tool in tools.values())

        async with connector.task_scope("excel-task-1"):
            ctx = _ctx("excel-task-1")

            # 2. 新建工作簿 + 写入表头及模拟业务数据
            created = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report_path)}, ctx
            )
            assert created.success is True, created.error
            assert report_path.is_file()

            rows = [
                ["地区", "销售额", "订单数"],
                ["华东", 1200, 12],
                ["华南", 800, 8],
                ["华北", 1500, 15],
            ]
            written = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {"filepath": str(report_path), "sheet_name": "Sheet1", "data": rows},
                ctx,
            )
            assert written.success is True, written.error

            # 报告生成期间允许对当前任务新建的工作簿多次写入
            ws_created = await connector.call_tool(
                "excel",
                "create_worksheet",
                {"filepath": str(report_path), "sheet_name": "Summary"},
                ctx,
            )
            assert ws_created.success is True, ws_created.error
            summary_written = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Summary",
                    "data": [["指标", "值"], ["总销售额", 3500]],
                },
                ctx,
            )
            assert summary_written.success is True, summary_written.error

            # 3. 读取指定单元格区域并核对数据正确性
            read_back = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Sheet1",
                    "start_cell": "A1",
                    "end_cell": "C4",
                },
                ctx,
            )
            assert read_back.success is True, read_back.error
            cells = _cell_map(read_back.data["text"])
            assert cells["A1"] == "地区"
            assert cells["B1"] == "销售额"
            assert cells["C1"] == "订单数"
            assert cells["A2"] == "华东" and cells["B2"] == 1200 and cells["C2"] == 12
            assert cells["A3"] == "华南" and cells["B3"] == 800
            assert cells["A4"] == "华北" and cells["B4"] == 1500 and cells["C4"] == 15

            read_summary = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Summary",
                    "start_cell": "A1",
                    "end_cell": "B2",
                },
                ctx,
            )
            assert read_summary.success is True
            summary_cells = _cell_map(read_summary.data["text"])
            assert summary_cells["A2"] == "总销售额" and summary_cells["B2"] == 3500

            metadata = await connector.call_tool(
                "excel", "get_workbook_metadata", {"filepath": str(report_path)}, ctx
            )
            assert metadata.success is True
            assert "Sheet1" in metadata.data["text"] and "Summary" in metadata.data["text"]

            # 4. 阻止覆盖已有交付文件（当前任务已生成的报告也不允许未审批重建覆盖）
            overwrite = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report_path)}, ctx
            )
            assert overwrite.success is False
            assert overwrite.error.category == ErrorCategory.APPROVAL_REQUIRED

            # 5. 阻止覆盖原始输入文件
            original = workspace / "input" / "原始报表.xlsx"
            shutil.copy2(report_path, original)
            overwrite_input = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(original)}, ctx
            )
            assert overwrite_input.success is False
            assert overwrite_input.error.category == ErrorCategory.PERMISSION_DENIED
            write_input = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {
                    "filepath": str(original),
                    "sheet_name": "Sheet1",
                    "data": [["篡改", 1]],
                },
                ctx,
            )
            assert write_input.success is False
            assert write_input.error.category == ErrorCategory.PERMISSION_DENIED

            # 原始输入文件可被只读读取
            read_original = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(original),
                    "sheet_name": "Sheet1",
                    "start_cell": "A1",
                    "end_cell": "B2",
                },
                ctx,
            )
            assert read_original.success is True
            assert _cell_map(read_original.data["text"])["A2"] == "华东"

            # 6. 越权路径拦截
            outside = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(tmp_path / "evil.xlsx")}, ctx
            )
            assert outside.success is False
            assert outside.error.category == ErrorCategory.PATH_OUT_OF_SCOPE

            # 7. 高风险操作（L3）返回 APPROVAL_REQUIRED 且不执行
            delete_attempt = await connector.call_tool(
                "excel",
                "delete_worksheet",
                {"filepath": str(report_path), "sheet_name": "Sheet1"},
                ctx,
            )
            assert delete_attempt.success is False
            assert delete_attempt.error.category == ErrorCategory.APPROVAL_REQUIRED
            metadata_after = await connector.call_tool(
                "excel", "get_workbook_metadata", {"filepath": str(report_path)}, ctx
            )
            assert metadata_after.success is True
            assert "Sheet1" in metadata_after.data["text"]

            # 8. 未授权 Agent 拒绝调用
            unauthorized = await connector.call_tool(
                "excel",
                "create_workbook",
                {"filepath": str(workspace / "output" / "ro.xlsx")},
                _ctx("excel-task-1", agent_id="readonly_agent"),
            )
            assert unauthorized.success is False
            assert unauthorized.error.category == ErrorCategory.PERMISSION_DENIED

        # 9. 交付结束后，其他任务不得未经审批修改已有交付文件
        async with connector.task_scope("excel-task-2"):
            ctx2 = _ctx("excel-task-2")
            edit_delivered = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Sheet1",
                    "data": [["后改", 1]],
                },
                ctx2,
            )
            assert edit_delivered.success is False
            assert edit_delivered.error.category == ErrorCategory.APPROVAL_REQUIRED

            recreate = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report_path)}, ctx2
            )
            assert recreate.success is False
            assert recreate.error.category == ErrorCategory.APPROVAL_REQUIRED

            read_only = await connector.call_tool(
                "excel",
                "get_workbook_metadata",
                {"filepath": str(report_path)},
                ctx2,
            )
            assert read_only.success is True

        status = connector.get_server_status("excel")
        assert status.active_connections == 0
        assert status.state.value in {"disconnected", "closed"}
        await connector.close()

    asyncio.run(scenario())
