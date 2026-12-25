"""File Agent 交付契约：结构化交付目标定义、Schema 校验与文件名匹配。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

DELIVERY_TYPES = ("text_only", "file_only", "text_and_file")
FILE_DELIVERY_TYPES = {"file_only", "text_and_file"}
SUPPORTED_FILE_FORMATS = {"xlsx"}

DELIVERY_CONTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "File Agent 任务的结构化交付契约。必须明确任务属于 text_only / file_only / "
        "text_and_file，并在需要交付文件时声明文件格式与必要的校验要求。"
    ),
    "properties": {
        "delivery_type": {
            "type": "string",
            "enum": list(DELIVERY_TYPES),
            "description": "交付类型：仅文本回答 / 仅文件交付 / 文本回答与文件交付",
        },
        "required_file_formats": {
            "type": "array",
            "items": {"type": "string"},
            "uniqueItems": True,
            "description": f"交付文件格式，当前支持: {sorted(SUPPORTED_FILE_FORMATS)}",
        },
        "expected_filenames": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
            "description": "用户明确指定的文件名或 output/ 下相对路径，例如 output/sales_report.xlsx",
        },
        "required_sheets": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
            "description": "Excel 必须包含的工作表名称（如用户明确要求）",
        },
        "required_content": {
            "type": "object",
            "description": "明确要求的必要内容；当前仅支持 CSV 分组汇总结果校验",
            "properties": {
                "kind": {"type": "string", "enum": ["csv_group_sum"]},
                "source_path": {"type": "string", "minLength": 1},
                "group_by": {"type": "string", "minLength": 1},
                "value_column": {"type": "string", "minLength": 1},
                "require_total": {"type": "boolean"},
            },
            "required": ["kind", "source_path", "group_by", "value_column"],
            "additionalProperties": False,
        },
        "require_readback_verification": {
            "type": "boolean",
            "description": "是否要求程序对交付文件执行确定性回读核验",
        },
    },
    "required": ["delivery_type"],
    "additionalProperties": False,
}


def _ensure_contract_schema_valid() -> None:
    try:
        Draft202012Validator.check_schema(DELIVERY_CONTRACT_SCHEMA)
    except SchemaError as exc:  # pragma: no cover - 静态 schema 防御
        raise ValueError(f"交付契约 Schema 定义非法: {exc.message}") from exc


def validate_delivery_contract(raw: Any) -> dict[str, Any]:
    """Schema + 语义校验交付契约，返回规范化副本；非法契约显式报错。"""
    _ensure_contract_schema_valid()
    if not isinstance(raw, dict):
        raise ValueError("交付契约必须是 JSON 对象")
    errors = sorted(
        Draft202012Validator(DELIVERY_CONTRACT_SCHEMA).iter_errors(raw),
        key=lambda item: list(item.path),
    )
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.path) or "$"
        raise ValueError(f"交付契约 Schema 校验失败 ({location}): {first.message}")

    contract = copy.deepcopy(raw)
    contract.setdefault("required_file_formats", [])
    contract.setdefault("expected_filenames", [])
    contract.setdefault("required_sheets", [])
    if contract.get("required_content") is None:
        contract.pop("required_content", None)
    contract.setdefault("require_readback_verification", False)
    delivery_type = contract["delivery_type"]

    if delivery_type == "text_only":
        if (
            contract["required_file_formats"]
            or contract["expected_filenames"]
            or contract["required_sheets"]
            or contract.get("required_content") is not None
        ):
            raise ValueError("text_only 交付契约不得同时声明文件交付要求（存在冲突）")
        if contract["require_readback_verification"]:
            raise ValueError("text_only 交付契约不应要求文件回读核验（存在冲突）")
        return contract

    formats = [str(item).strip().lower() for item in contract["required_file_formats"]]
    contract["required_file_formats"] = list(dict.fromkeys(formats))
    expected_filenames = [str(item).strip() for item in contract["expected_filenames"]]
    contract["expected_filenames"] = list(dict.fromkeys(expected_filenames))

    if not contract["required_file_formats"] and expected_filenames:
        inferred = {
            Path(name.replace("\\", "/")).suffix.lower().lstrip(".")
            for name in expected_filenames
            if Path(name.replace("\\", "/")).suffix
        }
        contract["required_file_formats"] = sorted(inferred)
    if not contract["required_file_formats"]:
        raise ValueError(
            "文件交付契约必须声明 required_file_formats（当前支持 xlsx）"
        )
    unsupported = sorted(set(contract["required_file_formats"]) - SUPPORTED_FILE_FORMATS)
    if unsupported:
        raise ValueError(f"不支持的交付文件格式: {', '.join(unsupported)}")

    for name in contract["expected_filenames"]:
        normalized = name.replace("\\", "/")
        parts = normalized.split("/")
        if normalized.startswith("/") or ".." in parts:
            raise ValueError(
                f"expected_filenames 必须是 output/ 下的相对文件名，非法值: {name}"
            )
        if len(parts) > 1 and parts[0] != "output":
            raise ValueError(
                f"expected_filenames 仅允许 output/ 下的相对路径或文件名，非法值: {name}"
            )
        suffix = Path(normalized).suffix.lower().lstrip(".")
        if suffix not in contract["required_file_formats"]:
            raise ValueError(
                f"expected_filenames 中 {name} 的格式与 required_file_formats 不一致"
            )

    content = contract.get("required_content")
    if content is not None:
        source_path = str(content.get("source_path", ""))
        normalized_source = source_path.replace("\\", "/")
        if not normalized_source or normalized_source.startswith("/") or ".." in normalized_source.split("/"):
            raise ValueError("required_content.source_path 必须是工作区内相对路径")
        content["source_path"] = normalized_source
        content.setdefault("require_total", False)
    return contract


def expected_filename_matches(
    expected: str, output_relative_path: str, output_absolute_path: str
) -> bool:
    """判断交付文件是否满足契约中的指定文件名（支持文件名或 output/ 相对路径）。"""
    expected_norm = expected.replace("\\", "/").strip()
    rel_norm = output_relative_path.replace("\\", "/").strip()
    if expected_norm.startswith("output/"):
        return rel_norm == expected_norm
    return Path(output_absolute_path).name == expected_norm or rel_norm == f"output/{expected_norm}"
