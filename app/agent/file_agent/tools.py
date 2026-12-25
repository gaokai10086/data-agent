"""File Agent V1.0 本地确定性工具与 MCP 工具范围定义。

V1.0 仅提供 CSV 分组求和这一最小确定性数据处理能力：
- 使用 Python 标准库 csv + Decimal，不依赖大模型做数值计算；
- 与 MCP 工具一样经过适配层授权、参数 Schema 校验和任务调用预算约束；
- 不实现任意 Python 代码执行，不引入 exec/eval。
"""

from __future__ import annotations

import csv
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.agent.file_agent.delivery import (
    DELIVERY_CONTRACT_SCHEMA,
    validate_delivery_contract,
)
from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.schemas import ToolCallContext
from app.mcp.tool_adapter import LocalTool

GROUP_SUM_CSV_TOOL_NAME = "group_sum_csv"
GROUP_SUM_CSV_ALIAS = f"local__{GROUP_SUM_CSV_TOOL_NAME}"
DECLARE_CONTRACT_TOOL_NAME = "declare_delivery_contract"
DECLARE_CONTRACT_ALIAS = f"local__{DECLARE_CONTRACT_TOOL_NAME}"
DECLARE_CONTRACT_DESCRIPTION = (
    "声明当前任务的交付契约（delivery_type: text_only / file_only / text_and_file）。"
    "当业务层未提供可信交付契约时，必须在执行任何业务工具前先调用本工具完成声明；"
    "file_only/text_and_file 必须声明 required_file_formats（当前支持 xlsx），"
    "用户明确指定文件名时填写 expected_filenames，要求核对内容时填写 required_content。"
)

GROUP_SUM_CSV_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "工作区内 CSV 文件的相对路径，例如 input/sales.csv",
        },
        "group_by": {
            "type": "string",
            "description": "用于分组的 CSV 列名，例如 地区",
        },
        "value_column": {
            "type": "string",
            "description": "需要求和的数值列名，例如 销售额",
        },
    },
    "required": ["path", "group_by", "value_column"],
    "additionalProperties": False,
}

GROUP_SUM_CSV_DESCRIPTION = (
    "确定性读取工作区内的 CSV 文件（UTF-8，首行为表头），按 group_by 列分组并对 "
    "value_column 数值列求和，返回每组合计、总合计与行数。适用于销售数据等精确汇总；"
    "禁止用模型心算替代此工具。仅支持 CSV，不支持 Excel 二进制文件。"
)


def _number_to_json(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def group_sum_csv(
    connector: Any,
    arguments: dict[str, Any],
    context: ToolCallContext,
) -> dict[str, Any]:
    """CSV 分组求和（确定性实现）。"""
    raw_path = arguments["path"]
    group_by = arguments["group_by"]
    value_column = arguments["value_column"]

    try:
        resolved = connector.workspace.resolve_path(
            raw_path,
            scope_names=["input", "output", "temp"],
            task_id=context.task_id,
        )
    except MCPConnectorError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法解析 CSV 路径: {type(exc).__name__}") from exc

    if not resolved.existed or not resolved.is_file:
        raise MCPConnectorError(
            ErrorCategory.INVALID_ARGUMENT, f"CSV 文件不存在或不是普通文件: {raw_path}"
        )
    limits = connector.permission_policy.limits
    if resolved.resolved.stat().st_size > limits.max_file_size_bytes:
        raise MCPConnectorError(ErrorCategory.PERMISSION_DENIED, "CSV 文件超过读取大小限制")

    totals: "OrderedDict[str, Decimal]" = OrderedDict()
    counts: "OrderedDict[str, int]" = OrderedDict()
    total = Decimal("0")
    row_count = 0
    try:
        with resolved.resolved.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            missing = [
                name for name in (group_by, value_column) if name not in fieldnames
            ]
            if missing:
                raise ValueError(
                    f"CSV 缺少列: {', '.join(missing)}；实际列: {', '.join(fieldnames)}"
                )
            for line_no, row in enumerate(reader, start=2):
                key_raw = row.get(group_by)
                value_raw = row.get(value_column)
                if key_raw is None or str(key_raw).strip() == "":
                    raise ValueError(f"第 {line_no} 行分组列 {group_by} 为空")
                if value_raw is None or str(value_raw).strip() == "":
                    raise ValueError(f"第 {line_no} 行数值列 {value_column} 为空")
                key = str(key_raw).strip()
                try:
                    amount = Decimal(str(value_raw).strip().replace(",", ""))
                except InvalidOperation as exc:
                    raise ValueError(
                        f"第 {line_no} 行数值列 {value_column} 不是合法数字: {value_raw!r}"
                    ) from exc
                if not amount.is_finite():
                    raise ValueError(f"第 {line_no} 行数值列 {value_column} 不是有限数字")
                totals[key] = totals.get(key, Decimal("0")) + amount
                counts[key] = counts.get(key, 0) + 1
                total += amount
                row_count += 1
    except UnicodeDecodeError as exc:
        raise ValueError("CSV 文件必须为 UTF-8 编码") from exc
    except csv.Error as exc:
        raise ValueError(f"CSV 解析失败: {exc}") from exc

    if row_count == 0:
        raise ValueError("CSV 没有数据行")

    groups = [
        {
            group_by: key,
            value_column: _number_to_json(amount),
            "row_count": counts[key],
        }
        for key, amount in totals.items()
    ]
    return {
        "path": f"input/{resolved.relative}"
        if resolved.zone == "input"
        else f"{resolved.zone}/{resolved.relative}",
        "group_by": group_by,
        "value_column": value_column,
        "row_count": row_count,
        "group_count": len(groups),
        "groups": groups,
        "total": _number_to_json(total),
    }


def build_file_agent_local_tools(
    connector: Any, *, allow_contract_declaration: bool = True
) -> list[LocalTool]:
    """构造 File Agent 授权的本地确定性工具列表。"""

    async def _handler(arguments: dict[str, Any], context: ToolCallContext) -> dict[str, Any]:
        return group_sum_csv(connector, arguments, context)

    async def _declare_handler(
        arguments: dict[str, Any], context: ToolCallContext
    ) -> dict[str, Any]:
        # Schema 已由适配层校验，这里再做契约语义校验与规范化。
        return validate_delivery_contract(arguments)

    tools = [
        LocalTool(
            name=GROUP_SUM_CSV_TOOL_NAME,
            description=GROUP_SUM_CSV_DESCRIPTION,
            parameters=GROUP_SUM_CSV_SCHEMA,
            handler=_handler,
            allowed_agents=("file_agent",),
        )
    ]
    if allow_contract_declaration:
        tools.append(
            LocalTool(
                name=DECLARE_CONTRACT_TOOL_NAME,
                description=DECLARE_CONTRACT_DESCRIPTION,
                parameters=DELIVERY_CONTRACT_SCHEMA,
                handler=_declare_handler,
                allowed_agents=("file_agent",),
            )
        )
    return tools
