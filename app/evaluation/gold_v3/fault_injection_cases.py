# -*- coding: utf-8 -*-
"""SQL 纠错机制故障注入专项评测 V1.0：12 个案例与确定性故障变异。

设计原则：
- 可恢复故障 F01-F08 优先复用前序真实定向评测已独立核验的金标 SQL 与参考结果，
  避免把模型首次生成本身的问题与人为注入故障混淆；
- 故障变异是纯字符串/正则的确定性函数，不调用模型、不访问数据库；
- 注入发生在测试专用 Lean Graph 的 validate_sql 包装器入口（generate_sql 之后、
  真实 SQL 校验之前），不修改生产代码与生产 Graph；
- 对照 C01-C03 不注入任何故障。

参考 SQL / 结果来源（已验证资产，不修改）：
``app/evaluation/gold_v3/directed_runs/directed_sql_semantic_v2_20261224_01/``
下的 ``reference_queries.json`` 与 ``reference_results.json``。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

GOLD_V3_DIR = Path(__file__).resolve().parent
REFERENCE_RUN_ID = "directed_sql_semantic_v2_20261224_01"
REFERENCE_RUN_DIR = GOLD_V3_DIR / "directed_runs" / REFERENCE_RUN_ID
REFERENCE_QUERIES_PATH = REFERENCE_RUN_DIR / "reference_queries.json"
REFERENCE_RESULTS_PATH = REFERENCE_RUN_DIR / "reference_results.json"


class InjectionMutationError(ValueError):
    """故障变异未能命中目标片段，注入无效。"""


def _load_json(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"缺少已核验的参考资产：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


REFERENCE_QUERIES: dict[str, dict[str, Any]] = _load_json(REFERENCE_QUERIES_PATH)
REFERENCE_RESULTS: dict[str, dict[str, Any]] = _load_json(REFERENCE_RESULTS_PATH)


def _replace_once(sql: str, old: str, new: str) -> str:
    if old not in sql:
        raise InjectionMutationError(f"未找到待替换片段：{old!r}")
    return sql.replace(old, new, 1)


def _replace_all(sql: str, old: str, new: str) -> str:
    if old not in sql:
        raise InjectionMutationError(f"未找到待替换片段：{old!r}")
    return sql.replace(old, new)


def _inject_select_syntax_error(sql: str) -> str:
    """在首个 SELECT 后插入非法逗号，构造保持 SELECT/WITH 前缀的语法错误。

    保留 SELECT 前缀是为了通过只读安全检查（SQLSafetyPolicy），让错误由真实
    MySQL 校验以 1064（语法错误）暴露并归类为可修复错误，从而进入纠错链路。
    """
    mutated, count = re.subn(
        r"\bSELECT\b", "SELECT ,", sql, count=1, flags=re.IGNORECASE
    )
    if count and mutated != sql:
        return mutated
    stripped = sql.strip()
    if not stripped:
        raise InjectionMutationError("SQL 为空，无法注入语法错误")
    return "SELECT , " + stripped


def f01_syntax_error(sql: str) -> str:
    """F01：在首个 SELECT 后插入非法逗号，构造可被 MySQL 识别的语法错误。"""
    return _inject_select_syntax_error(sql)


def f02_missing_column(sql: str) -> str:
    """F02：将已存在字段替换为同表不存在的字段名。"""
    return _replace_all(sql, "dp.category_level1", "dp.category_level1_name")


def f03_missing_table(sql: str) -> str:
    """F03：将已存在维表替换为不存在的表名。"""
    return _replace_once(sql, "dim_store ds", "dim_store_missing ds")


def f04_join_relation_error(sql: str) -> str:
    """F04：把商品明细与商品的关联字段改为不相关但类型合法的字段。

    注入后 SQL 语法合法且数据库可执行（返回 0 行），但业务结果错误。
    """
    return _replace_once(
        sql,
        "ON fod.product_id = dp.product_id",
        "ON fod.order_sn = dp.product_id",
    )


def f05_join_duplication_accumulation(sql: str) -> str:
    """F05：一对多 JOIN 后直接对订单级金额 pay_amount 做 SUM，造成重复累计。"""
    return _replace_once(
        sql,
        "ROUND(SUM(fod.total_sales_amount), 2)",
        "ROUND(SUM(fo.pay_amount), 2)",
    )


def f06_metric_definition_error(sql: str) -> str:
    """F06：把销售额度量字段替换为成本字段，破坏已发布指标口径。"""
    return _replace_once(
        sql,
        "SUM(fod.total_sales_amount)",
        "SUM(fod.total_cost_amount)",
    )


def f07_time_range_error(sql: str) -> str:
    """F07：将 2025 年时间范围整体后移为 2026 年（先改上界避免二次替换）。"""
    shifted = _replace_all(sql, "2026-01-01", "2027-01-01")
    return _replace_all(shifted, "2025-01-01", "2026-01-01")


def f08_dimension_granularity_error(sql: str) -> str:
    """F08：删除一级类目分组维度及对应 SELECT 字段，使聚合粒度变粗。"""
    reduced = _replace_once(sql, "dprod.category_level1 AS `一级类目`, ", "")
    return _replace_once(reduced, ", dprod.category_level1", "")


def f09_persistent_syntax_error(sql: str) -> str:
    """F09：对每次生成/重写后的 SQL 持续注入 SELECT 后非法逗号的语法错误。

    保留 SELECT/WITH 前缀以通过只读安全检查，使每次失败都由 MySQL 1064 暴露并
    归类为可修复错误，从而驱动系统走到重试上限。若当前 SQL 已不含 SELECT
    （例如模型错误复述了损坏 SQL），退化为在开头追加 ``SELECT ,``，仍保证产生
    确定性语法错误且 SQL 发生实质变化。
    """
    return _inject_select_syntax_error(sql)


def _question(base_case_id: str) -> str:
    # 与 stage1_candidate_questions_v3.csv 中五条候选问题保持一致。
    questions = {
        "v3_007": "2025年已完成订单的商品总件数是多少？",
        "v3_012": "2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。",
        "v3_026": "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。",
        "v3_028": "计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。",
        "v3_030": "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。",
    }
    return questions[base_case_id]


def _baseline(base_case_id: str) -> tuple[str, list[dict[str, Any]]]:
    query = REFERENCE_QUERIES[base_case_id]
    result = REFERENCE_RESULTS[base_case_id]
    return str(query["sql"]), list(result["rows"])


def _fault_case(
    *,
    case_id: str,
    fault_type: str,
    fault_type_label: str,
    injection_mode: str,
    base_case_id: str,
    mutation_name: str,
    mutation: Callable[[str], str],
    expected_fault_behavior: str,
    expected_error_codes: list[int] | None,
    description: str,
    recoverable: bool,
) -> dict[str, Any]:
    baseline_sql, expected_rows = _baseline(base_case_id)
    return {
        "case_id": case_id,
        "kind": "fault",
        "recoverable": recoverable,
        "fault_type": fault_type,
        "fault_type_label": fault_type_label,
        "injection_mode": injection_mode,
        "base_case_id": base_case_id,
        "question": _question(base_case_id),
        "baseline_sql": baseline_sql,
        "expected_result": expected_rows,
        "expected_row_count": len(expected_rows),
        "mutation_name": mutation_name,
        "mutation": mutation,
        "expected_fault_behavior": expected_fault_behavior,
        "expected_error_codes": expected_error_codes or [],
        "description": description,
        "business_review_required": False,
        "category": "sql_correction_fault_injection",
        "difficulty": "fault_injection",
        "expected_tables": [],
        "expected_join_pairs": [],
        "capabilities": [],
    }


def _control_case(
    *,
    case_id: str,
    control_type: str,
    base_case_id: str,
    description: str,
) -> dict[str, Any]:
    baseline_sql, expected_rows = _baseline(base_case_id)
    return {
        "case_id": case_id,
        "kind": "control",
        "recoverable": None,
        "fault_type": "normal_control",
        "control_type": control_type,
        "injection_mode": "no_injection",
        "base_case_id": base_case_id,
        "question": _question(base_case_id),
        "baseline_sql": baseline_sql,
        "expected_result": expected_rows,
        "expected_row_count": len(expected_rows),
        "mutation_name": None,
        "mutation": None,
        "expected_fault_behavior": "no_injection",
        "expected_error_codes": [],
        "description": description,
        "business_review_required": False,
        "category": "sql_correction_fault_injection_control",
        "difficulty": "control",
        "expected_tables": [],
        "expected_join_pairs": [],
        "capabilities": [],
    }


FAULT_INJECTION_CASES: list[dict[str, Any]] = [
    _fault_case(
        case_id="F01",
        fault_type="sql_syntax_error",
        fault_type_label="SQL 语法错误",
        injection_mode="inject_once",
        base_case_id="v3_007",
        mutation_name="f01_syntax_error",
        mutation=f01_syntax_error,
        expected_fault_behavior="explain_error",
        expected_error_codes=[1064],
        recoverable=True,
        description="在首个 SELECT 后插入非法逗号构造语法错误（MySQL 1064），验证错误识别与 SQL 重写。",
    ),
    _fault_case(
        case_id="F02",
        fault_type="missing_column",
        fault_type_label="字段不存在",
        injection_mode="inject_once",
        base_case_id="v3_012",
        mutation_name="f02_missing_column",
        mutation=f02_missing_column,
        expected_fault_behavior="explain_error",
        expected_error_codes=[1054],
        recoverable=True,
        description="将 category_level1 替换为不存在的 category_level1_name，验证字段级错误修复。",
    ),
    _fault_case(
        case_id="F03",
        fault_type="missing_table",
        fault_type_label="表不存在",
        injection_mode="inject_once",
        base_case_id="v3_026",
        mutation_name="f03_missing_table",
        mutation=f03_missing_table,
        expected_fault_behavior="explain_error",
        expected_error_codes=[1146],
        recoverable=True,
        description="将 dim_store 替换为不存在的 dim_store_missing，验证表级错误修复。",
    ),
    _fault_case(
        case_id="F04",
        fault_type="join_relation_error",
        fault_type_label="JOIN 关系错误",
        injection_mode="inject_once",
        base_case_id="v3_026",
        mutation_name="f04_join_relation_error",
        mutation=f04_join_relation_error,
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
        recoverable=True,
        description="修改 fact_order_detail 与 dim_product 的关联字段；SQL 可执行但结果错误。",
    ),
    _fault_case(
        case_id="F05",
        fault_type="join_duplication_accumulation",
        fault_type_label="JOIN 重复累计",
        injection_mode="inject_once",
        base_case_id="v3_030",
        mutation_name="f05_join_duplication_accumulation",
        mutation=f05_join_duplication_accumulation,
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
        recoverable=True,
        description="一对多 JOIN 后直接 SUM(fo.pay_amount)，造成订单金额重复累计；SQL 可执行但结果错误。",
    ),
    _fault_case(
        case_id="F06",
        fault_type="metric_definition_error",
        fault_type_label="指标口径错误",
        injection_mode="inject_once",
        base_case_id="v3_026",
        mutation_name="f06_metric_definition_error",
        mutation=f06_metric_definition_error,
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
        recoverable=True,
        description="将销售额 SUM(total_sales_amount) 改为 SUM(total_cost_amount)，破坏指标口径。",
    ),
    _fault_case(
        case_id="F07",
        fault_type="time_range_error",
        fault_type_label="时间范围错误",
        injection_mode="inject_once",
        base_case_id="v3_012",
        mutation_name="f07_time_range_error",
        mutation=f07_time_range_error,
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
        recoverable=True,
        description="将 2025 年时间范围改为 2026 年；SQL 可执行但结果错误。",
    ),
    _fault_case(
        case_id="F08",
        fault_type="dimension_granularity_error",
        fault_type_label="维度粒度错误",
        injection_mode="inject_once",
        base_case_id="v3_030",
        mutation_name="f08_dimension_granularity_error",
        mutation=f08_dimension_granularity_error,
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
        recoverable=True,
        description="删除一级类目分组维度与对应 SELECT 字段，使聚合粒度变粗；SQL 可执行但结果错误。",
    ),
    _fault_case(
        case_id="F09",
        fault_type="persistent_correction_failure",
        fault_type_label="持续纠错失败",
        injection_mode="inject_always",
        base_case_id="v3_007",
        mutation_name="f09_persistent_syntax_error",
        mutation=f09_persistent_syntax_error,
        expected_fault_behavior="persistent_explain_error",
        expected_error_codes=[1064],
        recoverable=False,
        description="首次生成及每次重写后持续注入 SELECT 后非法逗号语法错误（MySQL 1064），验证重试上限、失败原因记录与安全退出。",
    ),
    _control_case(
        case_id="C01",
        control_type="normal_basic_query",
        base_case_id="v3_007",
        description="正常基础查询对照：不注入故障，预期正常执行且不触发纠错。",
    ),
    _control_case(
        case_id="C02",
        control_type="normal_multi_table_join",
        base_case_id="v3_012",
        description="正常多表关联查询对照：不注入故障，预期正常执行且不触发纠错。",
    ),
    _control_case(
        case_id="C03",
        control_type="normal_complex_metric",
        base_case_id="v3_030",
        description="正常复杂指标查询对照：不注入故障，预期正常执行且不触发纠错。",
    ),
]

CASE_BY_ID: dict[str, dict[str, Any]] = {case["case_id"]: case for case in FAULT_INJECTION_CASES}
CASE_IDS: list[str] = [case["case_id"] for case in FAULT_INJECTION_CASES]
FAULT_CASE_IDS: list[str] = [case["case_id"] for case in FAULT_INJECTION_CASES if case["kind"] == "fault"]
RECOVERABLE_FAULT_IDS: list[str] = [
    case["case_id"] for case in FAULT_INJECTION_CASES
    if case["kind"] == "fault" and case["recoverable"]
]
CONTROL_CASE_IDS: list[str] = [case["case_id"] for case in FAULT_INJECTION_CASES if case["kind"] == "control"]


def get_case(case_id: str) -> dict[str, Any]:
    if case_id not in CASE_BY_ID:
        raise KeyError(f"未知故障注入案例编号：{case_id}")
    return CASE_BY_ID[case_id]


def select_cases(case_ids: list[str] | None = None) -> list[dict[str, Any]]:
    if not case_ids:
        return list(FAULT_INJECTION_CASES)
    unknown = [case_id for case_id in case_ids if case_id not in CASE_BY_ID]
    if unknown:
        raise KeyError(f"未知故障注入案例编号：{unknown}")
    requested = set(case_ids)
    return [case for case in FAULT_INJECTION_CASES if case["case_id"] in requested]


def export_case_metadata(case: dict[str, Any]) -> dict[str, Any]:
    """导出可 JSON 序列化的测试集元数据（不含可调用 mutation）。"""
    exported = {key: value for key, value in case.items() if key != "mutation"}
    exported["mutation"] = case.get("mutation_name")
    exported["expected_result_row_count"] = len(case.get("expected_result") or [])
    exported["expected_result"] = case.get("expected_result")
    return exported
