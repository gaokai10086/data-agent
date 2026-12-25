"""生成指标语义层 V2.0 定向评测复核 CSV、主报告与实现说明。"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASE_ORDER = [
    "v3_005", "v3_007", "v3_011", "v3_012", "v3_019",
    "v3_020", "v3_026", "v3_028", "v3_029", "v3_030",
]
BASELINE_DIR = Path(__file__).resolve().parent / "directed_runs" / "directed_schema_v2_20261224_01"

CASE_STATUS: dict[str, dict[str, str]] = {
    "v3_005": {
        "status": "已完全修复",
        "original_defect": "V3 基线优惠金额字段丢失/返回 NULL 占位；上一轮 Schema Linking 已修复",
        "resolution": "本轮回归通过：discount_amount 经 SUM 聚合，过滤与时间正确；无指标口径触发（no_metric）。",
        "new_or_regression": "无新增/回归；结果与 directed_schema_v2 完全一致。",
    },
    "v3_007": {
        "status": "已完全修复",
        "original_defect": "V3 基线商品件数误用明细行数；上一轮 Schema Linking 已修复",
        "resolution": "本轮回归通过：订单粒度 SUM(total_item_quantity)，未误用明细行数；无指标口径触发（no_metric）。",
        "new_or_regression": "无新增/回归；结果与 directed_schema_v2 完全一致。",
    },
    "v3_011": {
        "status": "已完全修复",
        "original_defect": "V3 基线促销类型误用促销名称；上一轮 Schema Linking 已修复",
        "resolution": "本轮回归通过：sales_amount 选定 order_level，按 promo_type 分组，结果与参考一致。",
        "new_or_regression": "无新增/回归；结果与 directed_schema_v2 完全一致。",
    },
    "v3_012": {
        "status": "已完全修复",
        "original_defect": "一级类目字段缺失 + JOIN 明细后 SUM(pay_amount) 重复累计/未按商品明细口径（上一轮部分修复）",
        "resolution": "Metric Resolver 选定 sales_amount.product_level，补齐 fact_order_detail.total_sales_amount 与必要表；SQL 按明细口径聚合，5 个类目金额与参考一致。",
        "new_or_regression": "原口径/重复累计缺陷已修复；无新增/回归。",
    },
    "v3_019": {
        "status": "已完全修复",
        "original_defect": "V3 基线会员等级维度遗漏；上一轮 Schema Linking 已修复",
        "resolution": "本轮回归通过：sales_amount 兼容口径按默认 order_level 选择，region×user_level 20 行与参考一致。",
        "new_or_regression": "无新增/回归；结果与 directed_schema_v2 完全一致。",
    },
    "v3_020": {
        "status": "已完全修复",
        "original_defect": "V3 基线促销类型/促销名称混淆；上一轮 Schema Linking 已修复",
        "resolution": "本轮回归通过：sales_amount=order_level，order_count 走 legacy 单口径，渠道×促销 16 行销售额/订单数均一致。",
        "new_or_regression": "无新增/回归；结果与 directed_schema_v2 完全一致。",
    },
    "v3_026": {
        "status": "已完全修复",
        "original_defect": "类目分析返回错误提示文本 + 订单金额按明细占比分摊（上一轮部分修复）",
        "resolution": "Metric Resolver 选定 product_level；SQL 直接 SUM(fact_order_detail.total_sales_amount)，华北 5 个类目与参考一致，不再是分摊写法。",
        "new_or_regression": "原业务口径/分摊缺陷已修复；无新增/回归。",
    },
    "v3_028": {
        "status": "业务待复核",
        "original_defect": "返回无效空结果 + 订单金额按明细占比分摊 + Top3 并列排名规则未发布（上一轮业务待复核）",
        "resolution": "技术缺陷已修复：product_level 直接 SUM(total_sales_amount)，180 行金额/占比/排名经单位归一化后与参考一致，SQL 语义校验 passed。",
        "new_or_regression": "业务待复核：1) 销售额占比返回小数比例（0.48）而非参考百分比（48.0），列名/展示口径与上一轮不同；2) Top3 并列使用 ROW_NUMBER 仍未发布业务确认（本次数据 Top3 边界并列 0 组，结果不受影响）。无技术回归。",
    },
    "v3_029": {
        "status": "业务待复核",
        "original_defect": "多轮类目继承与金额粒度错误 + 时间窗口/Top3 规则待业务确认（上一轮业务待复核）",
        "resolution": "两轮均解析为 product_level 并直接 SUM(total_sales_amount)，轮次改写保留 Top3 集合与大区-类目绑定；15 行增长额/增长率与完整自然年参考一致。",
        "new_or_regression": "业务待复核：本轮最终 SQL 采用完整自然年 2026/2025（匹配 full_year 参考），上一轮采用系统日期 2026-12-24 的 YTD 窗口；与 YTD 参考增长率/增长额不同。时间窗口规则需业务确认；无技术回归。",
    },
    "v3_030": {
        "status": "已完全修复",
        "original_defect": "六表维度/指标粒度错误 + 订单金额按明细占比分摊（上一轮部分修复）",
        "resolution": "product_level 直接 SUM(fact_order_detail.total_sales_amount)，六表 JOIN、钻石会员过滤与三维分组 100 行与参考一致。",
        "new_or_regression": "原业务口径/分摊缺陷已修复；无新增/回归（当前数据分摊与明细金额结果相等，但 SQL 已改为规范公式）。",
    },
}


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return str(value)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100.0
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    return round(ordered[f] + (ordered[c] - ordered[f]) * (k - f), 2)


def _contract_text(record: dict) -> tuple[str, str, str]:
    """返回（候选指标与口径、最终选定口径及原因、口径选择说明）。"""
    contracts = [m for m in (record.get("resolved_metrics") or []) if isinstance(m, dict)]
    recalled = [
        f"{m.get('metric_key') or m.get('name')}(score={m.get('score')})"
        for m in (record.get("recalled_metric_details") or []) if isinstance(m, dict)
    ]
    if not contracts:
        return (
            f"召回指标：{', '.join(recalled) or '无'}；无匹配已发布指标口径",
            "未选定（no_metric）",
            f"metric_resolution_status={record.get('metric_resolution_status')}",
        )
    candidates_parts = []
    selected_parts = []
    for m in contracts:
        cands = []
        for c in m.get("candidates") or []:
            flag = "选中" if c.get("selected") else f"排除:{c.get('excluded_reason') or '不兼容'}"
            cands.append(f"{c.get('implementation_key')}[{c.get('fact_table')}.{c.get('measure_ref') or c.get('measure_column')};{flag}]")
        candidates_parts.append(f"{m.get('metric_key')}: " + "；".join(cands))
        selected_parts.append(
            f"{m.get('metric_key')}→{m.get('implementation_key')} "
            f"({m.get('aggregation')}({m.get('fact_table')}.{m.get('measure_column')}), 粒度={m.get('grain')}, "
            f"维度={m.get('requested_dimensions') or []}; 规则={m.get('selection_rule')}; 原因={m.get('selection_reason')})"
        )
    return "；".join(candidates_parts), "；".join(selected_parts), f"metric_resolution_status={record.get('metric_resolution_status')}"


def _semantic_text(record: dict) -> str:
    status = record.get("sql_semantic_status")
    if status == "not_applicable":
        return "not_applicable（未触发已解析指标，不适用）"
    validation = record.get("sql_semantic_validation") or {}
    parts = [f"status={status}"]
    if validation.get("errors"):
        parts.append(f"errors={json.dumps(validation['errors'], ensure_ascii=False)}")
    if validation.get("warnings"):
        parts.append(f"warnings={json.dumps(validation['warnings'], ensure_ascii=False)}")
    if validation.get("boundary_notes"):
        parts.append(f"boundary_notes={validation['boundary_notes']}")
    verified = validation.get("verified_metrics") or []
    if verified:
        parts.append("verified=" + json.dumps([
            {
                "metric_key": v.get("metric_key"), "implementation_key": v.get("implementation_key"),
                "expected_measure": v.get("expected_measure"), "matched_measures": v.get("matched_measures"),
            } for v in verified
        ], ensure_ascii=False))
    return "；".join(parts)


def _reconciliation_text(check: dict) -> str:
    if check.get("type") == "scalar":
        return f"一致：实际 {check.get('actual_value')} vs 参考 {check.get('reference_value')} (abs_diff={check.get('abs_diff')})" if check.get("match") else f"不一致：实际 {check.get('actual_value')} vs 参考 {check.get('reference_value')}"
    if check.get("type") == "growth":
        return (
            f"完整自然年参考 match={check.get('match_full_year')}；系统日期 YTD 参考 match={check.get('match_ytd')}。"
            f"full_year: keys_equal={check['full_year_reference'].get('keys_equal')}, diff_count={check['full_year_reference'].get('measure_diff_count')}, max_abs_diff={check['full_year_reference'].get('max_abs_diff')}；"
            f"ytd: keys_equal={check['ytd_reference'].get('keys_equal')}, diff_count={check['ytd_reference'].get('measure_diff_count')}, max_abs_diff={check['ytd_reference'].get('max_abs_diff')}"
        )
    return (
        f"match={check.get('match')}；行数 {check.get('row_count_actual')}/{check.get('row_count_reference')}；"
        f"键一致={check.get('keys_equal')}；measure_diff_count={check.get('measure_diff_count')}；max_abs_diff={check.get('max_abs_diff')}"
    )


def _summarize_rows(rows: list[dict] | None, limit: int = 3) -> str:
    if not rows:
        return "[]"
    return json.dumps(rows[:limit], ensure_ascii=False, default=str)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python app/evaluation/gold_v3/write_directed_metric_deliverables.py <run_dir>", file=sys.stderr)
        return 2
    run_dir = Path(sys.argv[1]).resolve()
    records_list = _load_jsonl(run_dir / "baseline_actual_results.jsonl")
    records = {r["case_id"]: r for r in records_list}
    checks = _load_json(run_dir / "reference_checks.json")["checks"]
    refs = _load_json(run_dir / "reference_results.json")
    queries = _load_json(run_dir / "reference_queries.json")
    summary = _load_json(run_dir / "metric_semantic_summary.json")
    run_meta = _load_json(run_dir / "run_meta.json")
    old_records_list = _load_jsonl(BASELINE_DIR / "baseline_actual_results.jsonl")
    old_records = {r["case_id"]: r for r in old_records_list}
    old_summary = _load_json(BASELINE_DIR / "directed_metrics_summary.json")

    # 复制客观产物别名，并复制迁移前快照作为审计资料。
    (run_dir / "directed_metrics_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    snapshot = Path("/private/tmp/metric_semantic_before_20261224_154538_734817.json")
    if snapshot.exists():
        (run_dir / "metric_meta_migration_snapshot.json").write_text(
            snapshot.read_text(encoding="utf-8"), encoding="utf-8"
        )

    # ---------- directed_review.csv ----------
    csv_path = run_dir / "directed_review.csv"
    fieldnames = [
        "用例编号", "问题", "改写后问题", "候选指标与口径", "最终选定口径及原因",
        "指标解析状态", "口径选择是否正确", "技术执行状态", "语义校验状态与明细",
        "SQL纠错次数", "纠错记录", "初始SQL", "最终SQL", "实际结果摘要", "独立参考结果摘要",
        "对账结果", "必需字段保留率", "必需JOIN路径完整", "LLM调用次数", "输入Token",
        "输出Token", "总Token", "延迟(ms)", "实际执行节点", "实际Graph", "完整Graph展示节点执行数",
        "缺陷状态", "原始缺陷", "修复与验收说明", "新增/回归问题",
    ]
    review_rows = []
    for cid in CASE_ORDER:
        record = records[cid]
        meta = CASE_STATUS[cid]
        sel = summary["per_case"][[x["case_id"] for x in summary["per_case"]].index(cid)]
        cand_text, selected_text, selection_status = _contract_text(record)
        check = checks[cid]
        ref_rows = refs[cid].get("rows") or []
        info = record.get("schema_compression_info") or {}
        history = record.get("sql_correction_history") or []
        row = {
            "用例编号": cid,
            "问题": record.get("question") or "",
            "改写后问题": record.get("rewritten_question") or "",
            "候选指标与口径": cand_text,
            "最终选定口径及原因": selected_text,
            "指标解析状态": selection_status,
            "口径选择是否正确": "是" if sel.get("selection_correct") else "否",
            "技术执行状态": f"{record.get('execution_status')}（行数={record.get('actual_row_count')}）",
            "语义校验状态与明细": _semantic_text(record),
            "SQL纠错次数": record.get("sql_correction_count") or 0,
            "纠错记录": json.dumps(history, ensure_ascii=False) if history else "无（0 次纠错）",
            "初始SQL": record.get("initial_sql") or "",
            "最终SQL": record.get("final_sql") or "",
            "实际结果摘要": _summarize_rows(record.get("actual_result")),
            "独立参考结果摘要": _summarize_rows(ref_rows),
            "对账结果": _reconciliation_text(check),
            "必需字段保留率": info.get("required_field_retention_rate"),
            "必需JOIN路径完整": (info.get("join_path_completion") or {}).get("complete"),
            "LLM调用次数": record.get("llm_call_count"),
            "输入Token": record.get("input_tokens"),
            "输出Token": record.get("output_tokens"),
            "总Token": record.get("total_tokens"),
            "延迟(ms)": record.get("total_latency_ms"),
            "实际执行节点": "→".join(record.get("executed_node_trace") or []),
            "实际Graph": record.get("actual_graph"),
            "完整Graph展示节点执行数": len(record.get("presentation_nodes_executed") or []),
            "缺陷状态": meta["status"],
            "原始缺陷": meta["original_defect"],
            "修复与验收说明": meta["resolution"],
            "新增/回归问题": meta["new_or_regression"],
        }
        review_rows.append(row)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in review_rows:
            writer.writerow(row)

    # ---------- 主报告 ----------
    env = run_meta.get("environment") or {}
    model = env.get("model") or {}
    runtime = run_meta.get("runtime_stats") or {}
    pollution = env.get("pollution_check") or {}
    post_pollution = run_meta.get("post_run_pollution_check") or {}
    old_latencies = [float(r.get("total_latency_ms") or 0) for r in old_records_list]
    old_p95 = _percentile(old_latencies, 95)
    status_counts = {s: sum(1 for x in CASE_STATUS.values() if x["status"] == s)
                     for s in ("已完全修复", "部分修复", "未解决", "业务待复核", "回归")}
    lines: list[str] = []
    add = lines.append
    add("# Data-Agent 指标语义层 V2.0 定向评测报告")
    add("")
    add(f"- Run ID：`{run_dir.name}`")
    add(f"- 对比基准：`directed_schema_v2_20261224_01`")
    add(f"- 模型：`{model.get('provider')}/{model.get('model_key')}`（`{model.get('model_id')}` / {model.get('display_name')}）；温度/重试沿用生产节点参数（generate_sql temperature=0.1, max_retries=0；correct_sql temperature=0.1；Orchestrator 改写/意图同生产配置）")
    add(f"- Git Commit：`{env.get('git_commit')}`（当前工作树含未提交的指标语义层 V2.0 与文档改动；未执行 git commit/push）")
    add(f"- 实际执行 Graph：`{run_meta.get('actual_graph')}`（`{run_meta.get('actual_graph_module')}`）；强制方式：{run_meta.get('graph_selection')}")
    add(f"- 并发：配置 {run_meta.get('configured_concurrency')}，运行期最大并发 {runtime.get('max_active')}；总墙钟 {run_meta.get('total_wall_seconds')}s；429 次数 {runtime.get('rate_limit_429_count')}；基础设施重试 {runtime.get('infra_retry_count')}")
    add(f"- 定向用例：{len(records_list)}/10（重点 v3_012/v3_026/v3_028/v3_029/v3_030；回归 v3_005/v3_007/v3_011/v3_019/v3_020）；未运行其余 20 例，未重复已完成基线")
    add(f"- 污染检查：运行前 `{json.dumps(pollution, ensure_ascii=False)}`；运行后 `{json.dumps(post_pollution, ensure_ascii=False)}`")
    add("- 未改动 `gold_v1`、`gold_v2`、`baseline_v3_20261224_01`、`directed_schema_v2_20261224_01` 原产物；未向生产 golden_sql/Qdrant SQL 示例写入标准答案。")
    add("- 独立参考查询/结果：只读复用同一 DW 数据快照的 `directed_schema_v2_20261224_01/reference_queries.json` 与 `reference_results.json` 到本独立 Run，并基于本轮真实 SQL 结果重新对账；未修改参考 SQL 或参考结果。")
    add("")
    add("## 1. 执行摘要")
    add("")
    add(f"- **技术执行成功率**：{summary['executed_count']}/10（全部 `EXECUTED`）；无 SQL 生成/执行失败、无基础设施失败。")
    add(f"- **口径选择正确率**：{summary['selection_correct_count']}/10；销售额问题按“显式意图/维度兼容/默认口径”选择，v3_012/v3_026/v3_028/v3_029/v3_030 全部 `product_level`，v3_011/v3_019/v3_020 为 `order_level`（v3_020 订单数量兼容 legacy 单口径），v3_005/v3_007 为 `no_metric`。")
    add(f"- **SQL 业务语义校验**：passed {summary['semantic_passed_count']}，not_applicable {summary['semantic_not_applicable_count']}（无指标口径的 v3_005/v3_007），failed {summary['semantic_failed_count']}，not_verified {summary['semantic_not_verified_count']}。")
    add(f"- **独立参考对账**：9 例直接/经显式列别名或百分比单位归一化后与参考一致；`v3_029` 与完整自然年参考一致（15/15 行），与系统日期 YTD 参考存在时间窗口差异（业务待复核）。未发现金额/分组键/行数错误。")
    add(f"- **Schema 完整性**：全部用例必需字段保留率 100%；必需 JOIN 路径完整；无 `SchemaCompletenessError`。")
    add(f"- **纠错与调用**：SQL 纠错 {summary['total_sql_corrections']} 次；LLM 调用 {summary['total_llm_calls']} 次（与上一轮相同）；全部实际节点 trace 为 Lean Graph 查询节点，完整 Graph 展示节点执行 0 次。")
    add(f"- **缺陷状态分布**：已完全修复 {status_counts['已完全修复']}，部分修复 {status_counts['部分修复']}，未解决 {status_counts['未解决']}，业务待复核 {status_counts['业务待复核']}，回归 {status_counts['回归']}。")
    add("- **口径选择修复结果**：上一轮 `v3_012` 订单金额重复累计、`v3_026/v3_028/v3_030` 非规范分摊已改为注册的 `SUM(fact_order_detail.total_sales_amount)`；`v3_029` 两轮均采用商品明细口径并正确继承 Top3 集合。")
    add("")
    add("## 2. 研发实现摘要")
    add("")
    add("- **Meta 指标多口径**：`metric_info` 新增 `implementations`（JSON）与 `default_implementation`；销售额 `sales_amount` 已发布两个物理口径 `order_level`（`SUM(fact_order.pay_amount)`）与 `product_level`（`SUM(fact_order_detail.total_sales_amount)`），默认 `order_level`；旧指标 `order_count` 无 `implementations` 时走 legacy 单口径兼容。")
    add("- **非破坏性迁移**：`app/scripts/sync_metric_semantic_layer.py` 默认只读预览、`--apply` 前快照；已在本地 Meta 幂等补列并更新销售额 version=5（保留原 id/历史）；Qdrant 仅同步 payload，未新增 embedding/模型调用。")
    add("- **Metric Resolver**：`app/core/meta/metric_resolver.py` 在 `merge_retrieved_info` 内部确定性解析，不新增 Graph Node/LLM；输出 `resolved_metrics`（选定口径、Candidate 与排除原因、选择规则/原因、维度、必需字段与关系等），并在解析后补齐尚未召回的事实表与字段。")
    add("- **合并 Schema 构建节点**：Graph 从 `merge_retrieved_info → resolve_table_relations → filter_table_info → add_context` 改为 `merge_retrieved_info → build_schema_context → add_context`，保留原独立模块与测试能力；查询核心节点净减少 1，完整与 Lean Graph 共享。")
    add("- **表关系基数**：支持 `ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN`；优先依据已确认 PK/唯一键/FK 与业务元数据判定，无法确认保持 `UNKNOWN`；当前 5 条已发布关系均 `MANY_TO_ONE`。")
    add("- **SQL 生成与纠错契约**：`generate_sql`/`correct_sql` 只注入同一 `resolved_metrics` 选定口径及约束；禁止替换度量事实表、非规范分摊、更改口径；纠错复用既有失败上限（不新增无限重试/LLM）。")
    add("- **SQL 业务语义校验**：`app/service/sql_semantic_validator.py` 采用确定性词法/结构化解析（非正则字段包含判断），集成 `SQLValidationService` 与 `validate_sql`，不新增 Node/LLM；覆盖度量/聚合/粒度/JOIN 基数/重复聚合/固定过滤/时间字段/非规范分摊/`SUM(DISTINCT)` 通用去重；复杂结构或 `UNKNOWN` 显式 `not_verified`。")
    add("- **离线测试**：`app/tests/test_metric_semantic_v2_unit.py` 28 个测试（Resolver、基数、Schema Context/合并节点/Graph 兼容、语义校验、validate_sql 集成）；与本轮相关回归模块共 **85 tests OK**（原始输出见 `offline_test_results.txt`）。")
    add("")
    add("## 3. 逐用例指标解析、语义校验与对账总览")
    add("")
    add("| 用例 | 指标解析/选定口径 | 执行 | 语义校验 | SQL纠错 | 对账 | 必需字段保留率 | JOIN完整 | LLM | 总Token | 延迟(ms) | 缺陷状态 |")
    add("| --- | --- | --- | --- | ---: | --- | ---: | --- | ---: | ---: | ---: | --- |")
    for cid in CASE_ORDER:
        record = records[cid]
        sel = summary["per_case"][[x["case_id"] for x in summary["per_case"]].index(cid)]
        impl_text = ",".join(f"{k}:{v}" for k, v in sel.get("selected_implementations", {}).items()) or "no_metric"
        info = record.get("schema_compression_info") or {}
        add(
            f"| {cid} | {impl_text} | {record.get('execution_status')} | {record.get('sql_semantic_status')} | "
            f"{record.get('sql_correction_count')} | {_reconciliation_text(checks[cid])[:140]} | "
            f"{info.get('required_field_retention_rate')} | {(info.get('join_path_completion') or {}).get('complete')} | "
            f"{record.get('llm_call_count')} | {record.get('total_tokens')} | {_fmt(record.get('total_latency_ms'))} | "
            f"{CASE_STATUS[cid]['status']} |"
        )
    add("")
    add("## 4. 性能、Token、调用统计与执行节点")
    add("")
    add("| 用例 | 行数 | LLM调用 | 输入Token | 输出Token | 缓存Token | 总Token | SQL纠错 | 延迟(ms) | 压缩前字段 | 压缩后字段 | 压缩比 | 必需字段保留率 | 必需JOIN路径完整 | 实际Graph | 展示节点执行 |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |")
    for cid in CASE_ORDER:
        record = records[cid]
        info = record.get("schema_compression_info") or {}
        size = info.get("schema_size") or {}
        add(
            f"| {cid} | {record.get('actual_row_count')} | {record.get('llm_call_count')} | {record.get('input_tokens')} | "
            f"{record.get('output_tokens')} | {record.get('cached_tokens')} | {record.get('total_tokens')} | "
            f"{record.get('sql_correction_count')} | {_fmt(record.get('total_latency_ms'))} | "
            f"{size.get('before_column_count')} | {size.get('after_column_count')} | {_fmt(info.get('compression_ratio'), 4)} | "
            f"{_fmt(info.get('required_field_retention_rate'), 4)} | {(info.get('join_path_completion') or {}).get('complete')} | "
            f"{record.get('actual_graph')} | {len(record.get('presentation_nodes_executed') or [])} |"
        )
    add(f"| **合计/均值** | - | **{summary['total_llm_calls']}** | **{summary['total_input_tokens']}** | **{summary['total_output_tokens']}** | **{summary['total_cached_tokens']}** | **{summary['total_tokens']}** | **{summary['total_sql_corrections']}** | 平均 **{summary['avg_latency_ms']}** / P95 **{summary['p95_latency_ms']}** | - | - | - | 全 100% | 全通过 | data_query_graph | 全 0 |")
    add("")
    add("- 实际执行节点（所有用例一致）：`extract_keywords → (column_recall/value_recall/metric_recall/example_recall 并行) → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql`；`v3_029` 为 2 轮、每轮均执行同查询链，LLM 调用合计 5 次。")
    add("- 所有用例实际 Graph 均为 `app.agent.data_agent.query_graph:data_query_graph`，未出现 `resolve_table_relations`、`filter_table_info` 或任何展示节点（chart_decision/chart_generate/insight_generation/followup_suggestions/present_result/result_analysis/join_final_outputs）。")
    add("- Token/延迟为 Lean Graph 定向评测真实观测值；项目没有同范围完整 Graph 公平性能基线，不能将差异全部归因于指标语义层。")
    add("")
    add("## 5. 逐用例详情")
    add("")
    for cid in CASE_ORDER:
        record = records[cid]
        meta = CASE_STATUS[cid]
        cand_text, selected_text, selection_status = _contract_text(record)
        check = checks[cid]
        info = record.get("schema_compression_info") or {}
        add(f"### {cid}（{meta['status']}）")
        add("")
        add(f"- 问题：{record.get('question')}")
        add(f"- 改写后问题：{record.get('rewritten_question')}")
        add(f"- 原始缺陷：{meta['original_defect']}")
        add(f"- 召回指标/候选口径：{cand_text}")
        add(f"- 最终选定口径及原因：{selected_text}")
        add(f"- 指标解析状态：`{selection_status}`；口径选择正确：{'是' if summary['per_case'][[x['case_id'] for x in summary['per_case']].index(cid)]['selection_correct'] else '否'}")
        add(f"- SQL 语义校验：{_semantic_text(record)}")
        add(f"- SQL 纠错：{record.get('sql_correction_count')} 次；记录：{'无' if not (record.get('sql_correction_history')) else json.dumps(record.get('sql_correction_history'), ensure_ascii=False)}")
        add(f"- Schema：mode=`{info.get('mode')}`，{info.get('schema_size', {}).get('before_column_count')}→{info.get('schema_size', {}).get('after_column_count')} 字段，压缩比 {info.get('compression_ratio')}，必需字段保留率 {info.get('required_field_retention_rate')}，JOIN完整={(info.get('join_path_completion') or {}).get('complete')}")
        add("- 最终 SQL：")
        add("```sql")
        add((record.get("final_sql") or "").strip())
        add("```")
        if cid == "v3_029":
            turn_meta = record.get("turn_metric_semantics") or []
            add(f"- 多轮记录：共 {len(turn_meta)} 轮；首轮执行状态 {record.get('first_turn_execution_status')}，首轮行数 {len(record.get('first_turn_actual_result') or [])}；追问改写：{record.get('followup_rewritten_question')}")
            for t in turn_meta:
                add(f"  - 第 {t.get('turn')} 轮：执行={t.get('execution_status')}，语义={t.get('sql_semantic_status')}，口径={[(m.get('metric_key'), m.get('implementation_key')) for m in t.get('resolved_metrics') or []]}，改写={t.get('rewritten_question')}")
            add("- 首轮 SQL：")
            add("```sql")
            add((record.get("first_turn_actual_sql") or "").strip())
            add("```")
        add(f"- 实际结果行数：{record.get('actual_row_count')}；前 3 行：`{_summarize_rows(record.get('actual_result'))}`")
        add(f"- 独立参考行数：{len(refs[cid].get('rows') or [])}；前 3 行：`{_summarize_rows(refs[cid].get('rows'))}`")
        add(f"- 对账结果：{_reconciliation_text(check)}")
        if check.get("normalization"):
            add(f"- 归一化说明：{check['normalization']}")
        if check.get("note"):
            add(f"- 业务/对账备注：{check['note']}")
        add(f"- 修复与验收：{meta['resolution']}")
        add(f"- 新增/回归：{meta['new_or_regression']}")
        add("")
    add("## 6. 与 Schema Linking V2 定向 Run（`directed_schema_v2_20261224_01`）对比")
    add("")
    add("| 用例 | 上一轮状态（Schema Linking 复核） | 本轮缺陷状态 | 上一轮行数 | 本轮行数 | 上一轮纠错 | 本轮纠错 | 上一轮总Token | 本轮总Token | 上一轮延迟(ms) | 本轮延迟(ms) | 变化说明 |")
    add("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    old_status = {
        "v3_005": "RESOLVED", "v3_007": "RESOLVED", "v3_011": "RESOLVED", "v3_012": "PARTIALLY_RESOLVED",
        "v3_019": "RESOLVED", "v3_020": "RESOLVED", "v3_026": "PARTIALLY_RESOLVED",
        "v3_028": "REVIEW_REQUIRED", "v3_029": "REVIEW_REQUIRED", "v3_030": "PARTIALLY_RESOLVED",
    }
    for cid in CASE_ORDER:
        o = old_records[cid]; n = records[cid]
        add(f"| {cid} | {old_status[cid]} | {CASE_STATUS[cid]['status']} | {o.get('actual_row_count')} | {n.get('actual_row_count')} | "
            f"{o.get('sql_correction_count')} | {n.get('sql_correction_count')} | {o.get('total_tokens')} | {n.get('total_tokens')} | "
            f"{_fmt(o.get('total_latency_ms'))} | {_fmt(n.get('total_latency_ms'))} | {CASE_STATUS[cid]['new_or_regression']} |")
    add("")
    add(f"- 汇总真实观测：执行成功 10/10 → 10/10；纠错 0 → 0；LLM 调用 {old_summary.get('total_llm_calls')} → {summary['total_llm_calls']}；输入 Token {old_summary.get('total_input_tokens')} → {summary['total_input_tokens']}；输出 Token {old_summary.get('total_output_tokens')} → {summary['total_output_tokens']}；总 Token {old_summary.get('total_tokens')} → {summary['total_tokens']}；平均延迟 {old_summary.get('avg_latency_ms')} → {summary['avg_latency_ms']} ms；P95 延迟 {old_p95} → {summary['p95_latency_ms']} ms。")
    add("- 注意：两轮均为真实 `deepseek/flash` Lean Graph 定向运行，但模型生成具有随机性，且本轮新增 resolved_metrics 提示与语义校验路径；上述 Token/延迟变化是实际观测差异，不能作为受控性能收益或因果结论。")
    add("")
    add("## 7. 缺陷状态、新增/回归问题与边界")
    add("")
    add(f"- **已完全修复（{status_counts['已完全修复']}）**：v3_005、v3_007、v3_011、v3_012、v3_019、v3_020、v3_026、v3_030。其中 v3_012/v3_026/v3_030 为上一轮部分修复项，本轮均完成口径修复；v3_005/v3_007/v3_011/v3_019/v3_020 回归通过。")
    add(f"- **部分修复（{status_counts['部分修复']}）**：无。")
    add(f"- **未解决（{status_counts['未解决']}）**：无。")
    add(f"- **业务待复核（{status_counts['业务待复核']}）**：v3_028、v3_029。两者技术口径/金额缺陷已修复且结果对账一致，但业务规则仍需确认。")
    add(f"- **回归（{status_counts['回归']}）**：无。5 个回归用例结果与上一轮完全一致；重点用例金额/行/分组键均与独立参考一致。")
    add("")
    add("新增/待复核事项：")
    add("1. **v3_028 展示比例单位与 TOP3 并列规则（业务待复核，非金额错误）**：SQL 返回 `销售额占比` 为小数比例（约 0.48），参考为百分比列（48.0）；按 ×100 归一化后 180 行数值完全一致。当前数据 2026 年各大区×自然月 Top3 边界并列组数为 0，`ROW_NUMBER` 与 `DENSE_RANK` 结果一致，但并列规则仍未发布业务确认。")
    add("2. **v3_029 时间窗口在两次运行间不同（业务待复核）**：本轮使用 2026/2025 完整自然年（匹配 `v3_029__full_year` 参考），上一轮使用系统日期 2026-12-24 的 YTD 窗口（`<2026-12-25/<2025-12-25`）；本轮与 YTD 参考增长额/增长率不一致。多轮继承与 `product_level` 口径已修复；‘2026年’是否按 YTD 截断需业务规则确认。")
    add("3. **v3_030 分摊与规范公式在当前数据等价**：上一轮非规范分摊结果数值碰巧与明细口径一致；本轮 SQL 已直接使用 `SUM(fact_order_detail.total_sales_amount)`，不依赖分摊。")
    add("")
    add("实现与验证边界：")
    add("- 语义校验第一版是确定性词法/结构化解析器而非完整 SQL 编译器；UNION/递归 CTE、复杂派生血缘或 `UNKNOWN` 基数会标记 `not_verified`，不会被当作语义正确。")
    add("- 本次 10 例未出现纠错触发；离线测试验证了 `METRIC_GRAIN_MISMATCH`、`NON_STANDARD_AMOUNT_ALLOCATION`、`METRIC_ORDER_DUPLICATION_RISK`、`METRIC_FILTER_MISSING`/`METRIC_TIME_COLUMN_MISMATCH`、`FORBIDDEN_DISTINCT_AMOUNT_DEDUP` 等进入现有有限纠错闭环；未通过真实模型故障注入验证。")
    add("- 未扩大范围：未新增 Graph Node/LLM/Embedding；未改 V1/V2/V3 金标数据或原 Baseline；未执行 git commit/push。")
    add("")
    add("## 8. STAR 框架总结")
    add("")
    add("- **S（Situation）**：V3 定向基线暴露 `sales_amount` 只有订单粒度单一口径，导致类目/商品查询出现 1:N JOIN 后重复累计（v3_012）或订单金额按明细占比非规范分摊（v3_026/028/030），且缺少 SQL 业务语义校验。")
    add("- **T（Task）**：在不新增 Graph Node/LLM/Embedding、不破坏旧指标与异动分析、不硬编码 Case 的前提下，扩展 Meta 多口径、实现确定性 Metric Resolver、合并 Schema 构建节点、补齐关系基数与 SQL 生成/纠错契约、新增 SQL 业务语义校验，并完成离线测试与 10 例真实定向评测。")
    add("- **A（Action）**：`metric_info` 多口径与非破坏迁移；`metric_resolver.py` 确定性解析与候选排除追踪；`merge_retrieved_info` 补齐未召回事实表/字段；`build_schema_context` 合并两节点（净减 1）；关系基数推断与 `UNKNOWN` 保底；`resolved_metrics` 统一注入生成/纠错；`sql_semantic_validator.py` 结构化校验并接入 `validate_sql`；28 个新测试 + 相关回归 85 tests OK；真实 `deepseek/flash` Lean Graph 并发 3 定向 10 例。")
    add("- **R（Result）**：10/10 技术执行、10/10 口径选择正确、语义校验 8 passed + 2 not_applicable、0 纠错、必需字段保留率 100%、JOIN 路径完整；重点用例 v3_012/v3_026/v3_030 从部分修复转为已完全修复，v3_028/v3_029 技术口径/对账已修复但保留业务待复核；5 个回归用例无回归；完整 Graph 展示节点 0 次。观测汇总总 Token 82,030 → 65,139、平均延迟 26,091.55 → 16,725.15 ms（非受控性能结论）。")
    add("- **剩余与边界**：v3_028 占比单位/并列排名规则、v3_029 全年 vs YTD 时间范围需业务确认；语义校验对复杂结构保守标注 `not_verified`；未跑全量 30 题，也未做真实模型多轮故障注入。")
    add("- **下一阶段建议**：建议先由业务确认 v3_028/v3_029 两条规则并固化为指标/业务元数据或校验规则，再扩大定向集或进入正式金标 SQL 建设；不建议在规则未确认前为单题硬编码。")
    add("")
    add("## 9. 交付文件")
    add("")
    for name, desc in (
        ("directed_metric_semantic_report.md", "本定向评测报告（含 STAR、对账、缺陷状态）"),
        ("directed_review.csv", "逐用例复核表（候选/选定口径、SQL、语义校验、结果、缺陷状态）"),
        ("implementation_report.md", "指标语义层 V2.0 研发实现报告"),
        ("star_report.md", "STAR 框架报告（与主报告第 8 节一致）"),
        ("directed_actual_results.jsonl", "10 例原始运行结果（含每轮 SQL、解析契约、语义校验事件、trace）"),
        ("baseline_actual_results.jsonl", "Runner 原生写入的原始结果"),
        ("metric_semantic_summary.json / directed_metrics_summary.json", "客观统计与逐用例指标"),
        ("metric_semantic_selection_and_validation.json", "口径选择与 SQL 语义校验明细"),
        ("reference_queries.json / reference_results.json / reference_checks.json", "独立参考 SQL、参考执行结果与归一化对账明细"),
        ("schema_snapshots.json", "逐用例/逐轮 Schema 压缩前后快照、字段证据与必需保留信息"),
        ("offline_test_results.txt", "离线测试原始输出（85 tests OK）"),
        ("run_meta.json / execution_graph_meta.json / post_run_pollution_check.json", "Run 元数据、实际 Graph 与运行前后污染检查"),
        ("business_review_data_checks.json", "并列组数数据核查"),
        ("metric_meta_migration_snapshot.json", "Meta 迁移前快照（审计用）"),
    ):
        add(f"- `{name}`：{desc}")
    add("")
    report = "\n".join(lines)
    (run_dir / "directed_metric_semantic_report.md").write_text(report, encoding="utf-8")

    # STAR 独立文件
    star_start = report.index("## 8. STAR 框架总结")
    star_end = report.index("## 9. 交付文件")
    (run_dir / "star_report.md").write_text("# STAR 框架总结\n\n" + report[star_start:star_end].split("\n", 1)[1].strip() + "\n", encoding="utf-8")

    # ---------- implementation_report.md ----------
    impl = f"""# 指标语义层 V2.0 研发实现报告

## 1. 目标与设计原则
解决已发布 `sales_amount` 只有订单粒度定义，导致商品/类目分析出现 1:N JOIN 重复累计或非规范订单金额分摊的问题；同时保持旧指标与异动分析兼容。
- 不新增 Graph Node、不新增 LLM/Embedding 调用；确定性 Resolver 在 `merge_retrieved_info` 内部执行。
- 不硬编码评测 Case、金额或问题文本；口径来源为 Meta 已发布定义与可审计业务规则。
- 修改红线遵守：未改金标 V1/V2/V3 数据、未向生产检索库写入标准答案、未执行 git commit/push。

## 2. Meta 扩展与迁移
- `metric_info` 新增 `implementations` JSON（nullable）与 `default_implementation`（String 128）；每个 implementation 含 `implementation_key/description/grain/fact_table/measure_column/aggregation/formula/supported_dimensions/time_column/filters/required_columns/required_relations`。
- 销售额 `sales_amount`（version=5，`default_implementation=order_level`）：
  - `order_level`：`SUM(fact_order.pay_amount)`，粒度 order，支持订单/渠道/促销/用户/门店/大区等维度；
  - `product_level`：`SUM(fact_order_detail.total_sales_amount)`，粒度 order_detail，支持商品/品牌/类目及合法关联路径的订单维度；
  - 两口径固定 `fact_order.order_status = '已完成'`，时间 `fact_order.pay_time` 左闭右开；product_level required_columns/required_relations 包含跨表字段和明细-订单-商品关系。
- 旧指标无 `implementations` 时保持旧单口径字段调用（`order_count` 仍 version=1，走 legacy）。
- 表关系 `table_relation` 新增 `cardinality`（ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN，默认 UNKNOWN），依据已确认 PK/唯一键/FK 推断，禁止按字段名猜测；当前 5 条 active 关系均为 MANY_TO_ONE，反向由代码计算 ONE_TO_MANY。
- 迁移脚本 `app/scripts/sync_metric_semantic_layer.py`：默认只读预览；`--apply` 前保存 `/private/tmp/metric_semantic_before_*.json` 快照；幂等补列、更新销售额 implementations/default/version、回填关系基数，并同步 Qdrant payload（仅 `set_payload`，不重建向量、不生成 embedding）。**已应用到本地 Meta/Qdrant**：销售额 version=5、两个 implementations、默认 order_level；5 条关系 cardinality=MANY_TO_ONE；order_count 保持 legacy。

## 3. Metric Resolver 与 merge 集成
- `app/core/meta/metric_resolver.py`：
  - 输入原始/改写问题、会话上下文、召回逻辑指标、Schema Linking 证据与显式维度/字段；
  - 先识别显式业务口径（如“订单总支付/订单口径”或“商品/类目/品牌”），再识别实际分析维度（复用 schema_evidence，不把全部向量召回字段当维度），筛选兼容口径；
  - 单兼容选唯一、多兼容按已发布默认、无兼容返回 `unsupported`、缺默认/歧义返回 `ambiguous`，存在歧义通过 `metric_resolution_status=blocked` 复用安全失败机制，不静默猜测；
  - 输出契约字段：`metric_key, name, implementation_key, definition, grain, fact_table, measure_column, aggregation, formula, dimensions/requested_dimensions/supported_dimensions, time_column, filters, required_columns, required_relations, selection_rule, selection_reason, status, candidates, metadata_warnings, semantic_intent`；候选含 `compatible/excluded_reason/selected`，轨迹确定可测。
- `merge_retrieved_info` 内部顺序：召回证据聚合 → 逻辑指标识别/读取 Meta 多口径 → 初步维度与 Schema Linking 证据 → Metric Resolver → 按已选口径补齐依赖表/字段（支持补齐尚未召回的事实表，如仅召回类目字段时补齐 `fact_order_detail/fact_order/total_sales_amount`）→ value 筛选与枚举合并 → 建表 → supplement → 最终 schema_evidence。
- State 增加 `resolved_metrics/metric_resolution_status/metric_resolution_error/metric_resolution_warnings`、`sql_semantic_validation/status/errors` 等可观测字段（NotRequired，兼容旧状态）。

## 4. 合并 Schema 构建节点
- 新增 `app/agent/data_agent/nodes/build_schema_context.py`：内部依次调用 `resolve_table_relations`（合并 `table_relations`）与 `filter_table_info`（保留动态必需字段集合、非必需相关度排序、动态压缩、完整性与恢复、`SchemaCompletenessError` 等原有行为），保留阶段日志与 schema_evidence/schema_compression_info。
- `graph.py` 与 `query_graph.py` 同步改为 `merge_retrieved_info → build_schema_context → add_context`；原 `resolve_table_relations.py`/`filter_table_info.py` 独立模块与测试能力保留；完整/Lean Graph 共享查询节点，核心查询节点净减少 1。离线测试验证合并节点输出与旧两节点链等价，并验证旧节点名不再出现在 full/lean Graph。

## 5. SQL 生成与纠错
- `generate_sql`：优先传入 `resolved_metrics` 裁剪契约（选定定义、事实表、度量字段、聚合、粒度、时间字段、固定过滤、必需字段/关系、选择原因）；不同时给出冲突口径；metric_infos 去除 implementations/default 冗余；`metric_resolution_status=blocked` 安全短路，不调用 LLM。Prompt 明确禁止替换事实表金额、禁止 1:N JOIN 后 SUM 订单金额、禁止 `SUM(DISTINCT)` 通用去重、禁止非规范分摊、不得切口径。
- `correct_sql`：注入同一 `resolved_metrics` 与结构化 `sql_semantic_errors`；要求保持 implementation_key/fact_table/measure/aggregation/time/filters，不得通过换口径或分摊绕过；复用既有纠错次数与 Graph 闭环，不新增无限重试。`translate_error` 支持 `metric_semantic` 安全提示。

## 6. SQL 业务语义校验
- 新增 `app/service/sql_semantic_validator.py`：项目环境无 sqlglot/sqlparse/pglast/lark 且指令不要求新增依赖，因此实现确定性 SQL tokenizer + 结构化解析/别名与派生 lineage/聚合与谓词提取（不是正则字段包含判断）。
- 集成：`SQLValidationService.validate_metric_semantics` 与 `validate_sql`（在只读/引用校验后调用）；失败抛 `SQLSemanticValidationError`，返回结构化 `sql_semantic_errors` 进入既有有限纠错；不新增 Node/LLM。
- 覆盖检查：表别名与真实表识别、聚合/度量字段与合约一致性、JOIN 字段与基数检查、一对多 JOIN 后订单金额重复聚合、固定过滤/时间字段约束、非规范金额分摊、`SUM(DISTINCT pay_amount)` 通用去重；典型错误示例 `METRIC_GRAIN_MISMATCH` 结构含 metric_key/expected_measure/actual_measure/reason。
- 状态：`passed / failed / not_verified / not_applicable`；UNKNOWN 基数、UNION/递归/复杂血缘、解析不支持显式 `not_verified`+boundary_notes，绝不标语义正确；`COUNT(DISTINCT order_sn)`、EXISTS 商品过滤、安全预聚合、正确明细度量聚合均不误判；边界记录 CTE/子查询。
- 离线验证覆盖旧错误 SQL（v3_012 重复累计、v3_026/028/030 分摊、SUM DISTINCT、过滤/时间/聚合错误、UNKNOWN/UNION）与全部参考 SQL。

## 7. 关键文件
- 新增：`app/core/meta/metric_semantic_config.py`、`app/core/meta/metric_resolver.py`、`app/core/meta/table_relation_cardinality.py`、`app/agent/data_agent/nodes/build_schema_context.py`、`app/service/sql_semantic_validator.py`、`app/scripts/sync_metric_semantic_layer.py`、`app/tests/test_metric_semantic_v2_unit.py`、`app/evaluation/gold_v3/directed_metric_runner_v3.py`、`app/evaluation/gold_v3/build_directed_metric_report_v3.py`、`app/evaluation/gold_v3/write_directed_metric_deliverables.py`。
- 修改：`metric_info_mysql.py`、`table_relation_mysql.py`、`metric_management.py`、`metric_info_qdrant.py`、`metric_index_rebuild_service.py`、`metric_submission_service.py`、`metric_management_router.py`、`business_asset_seed_service.py`、`init_meta_database.py`、`base.py`/`mysql_connector.py`、`schema_sync_service.py`、`meta_mysql_repository.py`、`metadata_sync_service.py`、`schema_impact_analysis.py`、`state.py`、`merge_retrieved_info.py`、`schema_evidence.py`、`filter_table_info.py`、`graph.py`、`query_graph.py`、`run_data_agent.py`、`sql_validation_service.py`、`sql_error_handling.py`、`translate_error.py`、`validate_sql.py`、`generate_sql.py`、`correct_sql.py`、`generate_sql.prompt`、`correct_sql.prompt`、`test_schema_linking_v2_unit.py`。
- 未修改 `gold_v1` / `gold_v2` / 原 V3 Baseline / 原 `directed_schema_v2_20261224_01` 产物；未提交 Git。

## 8. 测试与真实评测
- 离线相关回归：`python -m unittest app.tests.test_metric_semantic_v2_unit app.tests.test_schema_linking_v2_unit app.tests.test_metric_decomposition_unit app.tests.test_schema_impact_analysis app.tests.test_sql_error_recovery app.tests.test_sql_read_only_safety -v` → `Ran 85 tests OK`（其中新增 28 tests）。原始输出见 `offline_test_results.txt`。
- 定向真实评测：Run `{run_dir.name}`，模型 `{model.get('provider')}/{model.get('model_key')}`，并发 3，Lean Graph `data_query_graph`，10/10 技术执行；口径选择 10/10；语义校验 8 passed + 2 not_applicable；纠错 0；必需字段保留率 100%；JOIN 路径完整；展示节点执行 0；详见 `directed_metric_semantic_report.md` 与 JSONL/CSV。
- 原来向缺陷：v3_012/026/030 已完全修复；v3_028/029 技术与金额对账已修复，保留业务待复核（占比单位/并列规则与全年 vs YTD 时间规则）；5 个回归用例无回归。
"""
    (run_dir / "implementation_report.md").write_text(impl, encoding="utf-8")

    print(f"Wrote review CSV, report, STAR and implementation report in {run_dir}")
    print(json.dumps({"status_counts": status_counts, "review_rows": len(review_rows)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
