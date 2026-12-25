"""跨 MCP Server 协同集成测试：同一 Connector 调度 Filesystem MCP 与 Excel MCP。

流程：Filesystem 读取模拟销售 CSV → Python 确定性汇总 → Excel 新建工作簿并写入
原始数据与汇总结果 → Excel 回读精确断言 → 安全拦截与资源释放验证。
不引入大模型、LangGraph 或 File Agent；使用独立临时工作区。
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory
from app.mcp.permissions import load_mcp_permissions
from app.mcp.schemas import ToolCallContext
from app.mcp.server_registry import load_mcp_config

pytestmark = pytest.mark.skipif(
    shutil.which("npx") is None or shutil.which("uvx") is None,
    reason="需要 npx 与 uvx 才能运行真实 Filesystem / Excel MCP Server",
)


def _ctx(task_id: str) -> ToolCallContext:
    return ToolCallContext(
        request_id=f"req-{task_id}", task_id=task_id, agent_id="file_agent"
    )


def _cell_map(read_json_text: str) -> dict[str, object]:
    payload = json.loads(read_json_text)
    return {cell["address"]: cell["value"] for cell in payload["cells"]}


def test_cross_server_filesystem_to_excel_pipeline(tmp_path: Path):
    async def scenario():
        workspace = tmp_path / "workspace"
        connector = MCPConnector(
            config=load_mcp_config(),
            permissions=load_mcp_permissions(),
            workspace_root=workspace,
        )
        await connector.initialize()
        input_dir = workspace / "input"
        output_dir = workspace / "output"
        input_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        csv_content = (
            "日期,地区,销售额\n"
            "2026-12-01,华东,1200\n"
            "2026-12-01,华南,800\n"
            "2026-12-02,华东,300\n"
            "2026-12-02,华北,1500\n"
        )
        sales_file = input_dir / "sales.csv"
        sales_file.write_text(csv_content, encoding="utf-8")

        outside = tmp_path / "outside_secret.txt"
        outside.write_text("TOP SECRET", encoding="utf-8")
        escape_link = output_dir / "escape_link.txt"
        escape_link.symlink_to(outside)

        report_path = output_dir / "sales_report.xlsx"
        task_id = "cross-task-1"

        async with connector.task_scope(task_id):
            ctx = _ctx(task_id)

            # 1. Filesystem MCP 读取原始 CSV
            read_result = await connector.call_tool(
                "filesystem", "read_text_file", {"path": str(sales_file)}, ctx
            )
            assert read_result.success is True, read_result.error
            assert read_result.data["text"] == csv_content

            # 2. Python 确定性解析与汇总
            reader = csv.DictReader(io.StringIO(read_result.data["text"]))
            raw_rows = [["日期", "地区", "销售额"]]
            by_region: dict[str, int] = defaultdict(int)
            for row in reader:
                amount = int(row["销售额"])
                raw_rows.append([row["日期"], row["地区"], amount])
                by_region[row["地区"]] += amount
            summary_rows = [["地区", "销售额合计"]] + [
                [region, by_region[region]] for region in sorted(by_region)
            ]
            assert by_region == {"华东": 1500, "华南": 800, "华北": 1500}

            # 3. Excel MCP 新建工作簿并写入原始数据
            created = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report_path)}, ctx
            )
            assert created.success is True, created.error
            assert report_path.is_file()

            written_raw = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {"filepath": str(report_path), "sheet_name": "Sheet1", "data": raw_rows},
                ctx,
            )
            assert written_raw.success is True, written_raw.error

            # 4. 同一 Connector、同一任务内切换至 Excel MCP 创建汇总工作表并写入
            sheet = await connector.call_tool(
                "excel",
                "create_worksheet",
                {"filepath": str(report_path), "sheet_name": "Summary"},
                ctx,
            )
            assert sheet.success is True, sheet.error
            written_summary = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Summary",
                    "data": summary_rows,
                },
                ctx,
            )
            assert written_summary.success is True, written_summary.error

            # 5. Excel MCP 回读并精确断言
            read_raw = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Sheet1",
                    "start_cell": "A1",
                    "end_cell": "C5",
                },
                ctx,
            )
            assert read_raw.success is True, read_raw.error
            raw_cells = _cell_map(read_raw.data["text"])
            assert [raw_cells[f"{col}1"] for col in "ABC"] == ["日期", "地区", "销售额"]
            assert raw_cells["B2"] == "华东" and raw_cells["C2"] == 1200
            assert raw_cells["B5"] == "华北" and raw_cells["C5"] == 1500

            read_summary = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(report_path),
                    "sheet_name": "Summary",
                    "start_cell": "A1",
                    "end_cell": "B4",
                },
                ctx,
            )
            assert read_summary.success is True, read_summary.error
            summary_cells = _cell_map(read_summary.data["text"])
            assert summary_cells["A1"] == "地区" and summary_cells["B1"] == "销售额合计"
            replay = {
                summary_cells["A2"]: summary_cells["B2"],
                summary_cells["A3"]: summary_cells["B3"],
                summary_cells["A4"]: summary_cells["B4"],
            }
            assert replay == {"华东": 1500, "华北": 1500, "华南": 800}

            # 6. 原始文件保持不变
            assert sales_file.read_text(encoding="utf-8") == csv_content

            # 7. 工作区外访问与覆盖操作被拦截
            for bad_path in (str(outside), str(escape_link), "/etc/passwd"):
                denied = await connector.call_tool(
                    "filesystem", "read_text_file", {"path": bad_path}, ctx
                )
                assert denied.success is False
                assert denied.error.category == ErrorCategory.PATH_OUT_OF_SCOPE
            overwrite = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report_path)}, ctx
            )
            assert overwrite.success is False
            assert overwrite.error.category == ErrorCategory.APPROVAL_REQUIRED
            input_overwrite = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(sales_file)}, ctx
            )
            assert input_overwrite.success is False
            assert input_overwrite.error.category == ErrorCategory.PERMISSION_DENIED
            assert sales_file.read_text(encoding="utf-8") == csv_content
            assert report_path.is_file()

        # 8. 任务结束后再次执行受限写入需要审批，且交付文件不被修改
        after_write = await connector.call_tool(
            "excel",
            "write_data_to_excel",
            {
                "filepath": str(report_path),
                "sheet_name": "Summary",
                "data": [["篡改", 1]],
            },
            _ctx(task_id),
        )
        assert after_write.success is False
        assert after_write.error.category == ErrorCategory.APPROVAL_REQUIRED

        # 9. 任务结束后两个 Server 的连接资源均已释放
        for server_name in ("filesystem", "excel"):
            status = connector.get_server_status(server_name)
            assert status.active_connections == 0, server_name
            assert status.state.value in {"disconnected", "closed"}, server_name

        await connector.close()

    asyncio.run(scenario())
