#!/usr/bin/env python3
"""Excel MCP 独立测试脚本（使用真实 MCP Server + 独立临时工作区）。

运行：
    python app/tests/mcp_scripts/excel_mcp_smoke.py
"""

from __future__ import annotations

import asyncio
import json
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
    workspace = Path(tempfile.mkdtemp(prefix="mcp_excel_smoke_"))
    try:
        for name in ("input", "output", "temp"):
            (workspace / name).mkdir(parents=True)
        report = workspace / "output" / "smoke_report.xlsx"
        connector = MCPConnector(
            config=load_mcp_config(),
            permissions=load_mcp_permissions(),
            workspace_root=workspace,
        )
        await connector.initialize()
        discovery = await connector.discover_tools("excel")
        print(f"[excel] discovered {len(discovery.tools)} tools:")
        for tool in discovery.tools:
            print(f"  - {tool.id}")

        ctx = ToolCallContext(
            request_id="excel-smoke-1", task_id="excel-smoke-task", agent_id="file_agent"
        )
        async with connector.task_scope("excel-smoke-task"):
            created = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report)}, ctx
            )
            assert created.success, created.error

            rows = [["地区", "销售额"], ["华东", 1200], ["华南", 800]]
            written = await connector.call_tool(
                "excel",
                "write_data_to_excel",
                {"filepath": str(report), "sheet_name": "Sheet1", "data": rows},
                ctx,
            )
            assert written.success, written.error

            read = await connector.call_tool(
                "excel",
                "read_data_from_excel",
                {
                    "filepath": str(report),
                    "sheet_name": "Sheet1",
                    "start_cell": "A1",
                    "end_cell": "B3",
                },
                ctx,
            )
            assert read.success, read.error
            cells = {c["address"]: c["value"] for c in json.loads(read.data["text"])["cells"]}
            assert cells["A1"] == "地区" and cells["B2"] == 1200 and cells["A3"] == "华南"

            overwrite = await connector.call_tool(
                "excel", "create_workbook", {"filepath": str(report)}, ctx
            )
            assert not overwrite.success and overwrite.error.category == ErrorCategory.APPROVAL_REQUIRED

            delete_attempt = await connector.call_tool(
                "excel",
                "delete_worksheet",
                {"filepath": str(report), "sheet_name": "Sheet1"},
                ctx,
            )
            assert not delete_attempt.success and delete_attempt.error.category == ErrorCategory.APPROVAL_REQUIRED

        status = connector.get_server_status("excel")
        assert status.active_connections == 0
        await connector.close()
        print("[excel] PASS: 连接、Schema 发现、新建、写入、读取核对、覆盖保护、L3 审批、资源释放均通过")
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def main() -> int:
    try:
        asyncio.run(run())
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[excel] FAIL: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
