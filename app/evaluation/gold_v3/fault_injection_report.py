# -*- coding: utf-8 -*-
"""SQL 纠错机制故障注入专项评测 V1.0 报告生成器（纯函数，不访问数据库/模型）。"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any


def _yes_no(value: Any) -> str:
    if value is None:
        return "不适用"
    return "是" if bool(value) else "否"


def _fmt(value: Any, default: str = "—") -> str:
    if value is None:
        return default
    if isinstance(value, bool):
        return _yes_no(value)
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _fmt_pct(value: Any, numerator: Any = None, denominator: Any = None) -> str:
    if value is None:
        if numerator is not None and denominator is not None:
            return f"不适用（{numerator}/{denominator}）"
        return "不适用"
    if numerator is not None and denominator is not None:
        return f"{value}%（{numerator}/{denominator}）"
    return f"{value}%"


def _cell(value: Any) -> str:
    text = _fmt(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_cell(value) for value in row) + " |")
    return "\n".join(lines)


def _sql_block(sql: Any, label: str) -> str:
    if not sql:
        return f"**{label}**：无"
    text = str(sql).strip()
    return f"**{label}**：\n\n```sql\n{text}\n```"


def _semantic_error_labels(entry: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for key in ("sql_semantic_errors", "sql_query_semantic_errors"):
        for error in entry.get(key) or []:
            if isinstance(error, dict):
                error_type = error.get("error_type") or error.get("code") or error.get("type")
                message = error.get("message") or error.get("detail") or ""
                label = str(error_type or "SEMANTIC_ERROR")
                if message:
                    label += f"：{str(message)[:120]}"
                labels.append(label)
            else:
                labels.append(str(error)[:160])
    return labels


def _detection_path(record: dict[str, Any]) -> str:
    for entry in record.get("validation_history") or []:
        if entry.get("error"):
            parts = [
                f"validate attempt {entry.get('attempt')}",
                f"kind={entry.get('sql_error_kind')}",
                f"stage={entry.get('sql_error_stage')}",
            ]
            semantic_labels = _semantic_error_labels(entry)
            if semantic_labels:
                parts.append("semantic=" + "；".join(semantic_labels))
            return "，".join(parts)
    for entry in record.get("execution_events") or []:
        if entry.get("error"):
            return (
                f"execute，kind={entry.get('sql_error_kind')}，"
                f"stage={entry.get('sql_error_stage')}"
            )
    return "未识别"


def _record_status_counts(records: list[dict[str, Any]]) -> Counter:
    return Counter(record.get("status") for record in records)


def _select_typical_success(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    recoverable = [
        r for r in records
        if r.get("kind") == "fault" and r.get("recoverable") and r.get("status") == "PASS"
    ]
    if not recoverable:
        return None
    semantic_first = sorted(
        recoverable,
        key=lambda r: (0 if r.get("case_id") in {"F04", "F05", "F06", "F07", "F08"} else 1,
                       r.get("case_id", "")),
    )
    return semantic_first[0]


def _select_typical_failure(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    failed = [
        r for r in records
        if r.get("kind") == "fault" and r.get("recoverable") and r.get("status") == "FAIL"
    ]
    return sorted(failed, key=lambda r: r.get("case_id", ""))[0] if failed else None


def _case_detail(record: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"### {record['case_id']} {record.get('fault_type_label') or record.get('fault_type')} — {record.get('status')}")
    lines.append("")
    lines.append(
        f"- 故障类型：`{record.get('fault_type')}`；注入模式：`{record.get('injection_mode')}`；"
        f"基线案例：`{record.get('base_case_id')}`；恢复预期：{_yes_no(record.get('recoverable')) if record.get('kind') == 'fault' else '正常对照'}"
    )
    lines.append(
        f"- 故障检出：{_yes_no(record.get('error_detected'))}；纠错次数：{_fmt(record.get('correction_count'))}；"
        f"首次纠错成功：{_yes_no(record.get('first_correction_success'))}；"
        f"恢复正确结果：{_yes_no(record.get('recovered'))}；安全退出：{_yes_no(record.get('safe_exit'))}；"
        f"误拦截：{_yes_no(record.get('misintercepted'))}"
    )
    lines.append(
        f"- 执行成功：{_yes_no(record.get('execution_success'))}；结果一致：{_yes_no(record.get('result_match'))}；"
        f"retry_count：{_fmt(record.get('retry_count'))}；注入次数：{_fmt(record.get('injection_count'))}"
    )
    lines.append(
        f"- 模型调用：{_fmt(record.get('llm_call_count'))} 次（按节点：{_fmt(record.get('llm_calls_by_node'))}）；"
        f"输入 Token：{_fmt(record.get('input_tokens'))}；输出 Token：{_fmt(record.get('output_tokens'))}；"
        f"Token 采集状态：`{record.get('token_collection_status')}`"
    )
    lines.append(
        f"- 图执行耗时：{_fmt(record.get('latency_ms'))} ms；案例总耗时：{_fmt(record.get('total_case_latency_ms'))} ms"
    )
    if record.get("failure_reason"):
        lines.append(f"- 失败/无效原因：{record.get('failure_reason')}")
    if record.get("preflight_status") not in {None, "OK"}:
        lines.append(f"- 预检状态：`{record.get('preflight_status')}`；预检原因：{record.get('preflight_failure_reason')}")
    lines.append("")

    validation_history = record.get("validation_history") or []
    if validation_history:
        lines.append("**校验历史**")
        lines.append("")
        rows = []
        for entry in validation_history:
            semantic_labels = _semantic_error_labels(entry)
            rows.append([
                entry.get("attempt"),
                _yes_no(entry.get("injection_applied")),
                entry.get("sql_error_kind"),
                entry.get("sql_error_stage"),
                entry.get("retry_count"),
                entry.get("error") or "无",
                "；".join(semantic_labels) if semantic_labels else "—",
            ])
        lines.append(_table(
            ["attempt", "注入生效", "error_kind", "stage", "retry_count", "error", "语义错误"],
            rows,
        ))
        lines.append("")
    else:
        lines.append("**校验历史**：无（未进入或未记录校验）")
        lines.append("")

    corrections = record.get("corrections") or []
    if corrections:
        lines.append("**逐次纠错记录**")
        lines.append("")
        rows = []
        for item in corrections:
            rows.append([
                item.get("attempt"),
                item.get("trigger_stage"),
                item.get("trigger_error"),
                item.get("corrected_sql"),
            ])
        lines.append(_table(["attempt", "触发阶段", "触发错误", "纠错后 SQL"], rows))
        lines.append("")

    lines.append(_sql_block(record.get("original_sql"), "original_sql（注入前）"))
    lines.append("")
    lines.append(_sql_block(record.get("injected_sql"), "injected_sql（注入后）"))
    lines.append("")
    lines.append(_sql_block(record.get("corrected_sql"), "corrected_sql（纠错后）"))
    lines.append("")
    lines.append(_sql_block(record.get("final_sql"), "final_sql（最终 State SQL）"))
    lines.append("")
    if record.get("error_message"):
        lines.append(f"- error_message：{record.get('error_message')}")
    if record.get("terminal_error_message"):
        lines.append(f"- terminal_error_message：{record.get('terminal_error_message')}")
    if record.get("result_comparison"):
        comparison = record["result_comparison"]
        lines.append(
            f"- 结果对账：match={comparison.get('match')}；"
            f"实际行数={comparison.get('actual_row_count')}；预期行数={comparison.get('expected_row_count')}；"
            f"说明={comparison.get('reason')}"
        )
    node_names = record.get("executed_node_names") or []
    lines.append(f"- node_execution_history：{' → '.join(str(n) for n in node_names) if node_names else '无'}")
    lines.append("")
    return "\n".join(lines)


def _static_architecture_section() -> str:
    return """## 2. 现有 SQL 纠错机制架构及实际运行流程（前置检查结论）

> 以下结论来自对本仓库实际代码的只读检查，未修改生产业务逻辑。

### 2.1 Lean Graph 节点与路由

生产轻量化问数图位于 `app/agent/data_agent/query_graph.py`（`data_query_graph`），共 13 个节点：

`extract_keywords → column_recall / value_recall / metric_recall / example_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql / correct_sql / translate_error`

- `validate_sql` 成功后进入 `execute_sql`；失败时由 `route_after_validation`（`app/agent/data_agent/sql_routing.py`）决定：
  - `error is None` → `execute_sql`；
  - `sql_error_kind == "repairable"` 且 `retry_count < 3` → `correct_sql`；
  - 其他情况（不可修复/权限/安全/超限）→ `translate_error`。
- `correct_sql` 输出后回到 `validate_sql` 重新校验。
- `execute_sql` 后由 `route_after_execution` 决定：成功到 `END`；可修复错误且 `retry_count < 3` → `correct_sql`；否则 `translate_error`。
- `translate_error` 为固定文案映射，不调用大模型，直接结束。
- `sql_failure`（`app/service/sql_error_handling.py`）仅在 `sql_error_kind == "repairable"` 时对 `retry_count` 加 1。因此一次完整纠错最多经历 3 次校验/执行失败、2 次 LLM `correct_sql`；加上首次 `generate_sql`，Data-Agent 侧最多 3 次业务 LLM 调用（另加 Orchestrator 改写/意图识别调用）。

### 2.2 SQL 校验链路（`app/agent/data_agent/nodes/validate_sql.py`）

1. `metric_resolution_status == "blocked"` 时直接安全失败；
2. `validate_read_only_sql`：`SQLSafetyPolicy.ensure_read_only_sql` 只读安全校验 + DW `EXPLAIN FORMAT=JSON`；
3. `validate_references`（`app/service/sql_validation_service.py`）：基于 EXPLAIN 提取的 `used_columns` 校验候选 Schema 字段、城市/枚举/展示字段，以及 `table_relations` 中已确认的 Join 字段是否被使用；
4. `parse_sql_structure` 后执行指标语义校验 `validate_metric_semantics`（`app/service/sql_semantic_validator.py`）：依赖已解析指标契约，包含金额分摊、禁止 `SUM(DISTINCT pay_amount)`、度量字段/聚合方式一致性、一对多 JOIN 重复聚合风险、固定过滤条件、时间字段约束等；
5. 执行查询语义校验 `validate_query_semantics`（`app/service/sql_validation_service.py` → `app/core/query_semantics/semantic_comparator.py`）：依赖 Expected Query Contract，包含时间范围、过滤条件、分组维度（group_by）、排序、Top N、引用实体等检查；
6. 路由判定：查询语义 ambiguous 抛 `QuerySemanticAmbiguityError`；指标/查询语义 failed 抛 `SQLSemanticValidationError`（继承 `SQLReferenceError`，归类 `repairable`）；`not_verified` 仅记录 warning，不阻断执行。

### 2.3 错误分类与纠错输入

- `classify_sql_error`：`SQLSafetyError → safety`；`MetricResolutionError → metric_semantic`；`QuerySemanticAmbiguityError → query_semantic_ambiguous`；`SQLReferenceError`（含 `SQLSemanticValidationError`）→ `repairable`；MySQL 1052/1054/1064/1109/1146/1149 → `repairable`；权限/连接/超时分别归类，其他为 `unknown`。
- `correct_sql` 读取 `query`、当前 `sql`、`error`、`table_infos`、`metric_infos`、`date_info`、`db_info`、`resolved_metrics`、`sql_semantic_errors`、`sql_query_semantic_errors`、只读 `query_contract`，以 `temperature=0.1` 调用 LLM 重写 SQL；不自行修改 `retry_count`。
- `execute_sql` 通过 DW 仓储执行 SQL，仓储层再次调用 `SQLSafetyPolicy.ensure_read_only_sql`，不绕过只读安全策略。

### 2.4 能力盘点

| 能力 | 状态 | 证据与说明 |
| --- | --- | --- |
| SQL 生成节点 | 已实现且可测试 | `generate_sql`，读取上下文并调用 LLM |
| SQL 校验节点 | 已实现且可测试 | `validate_sql`，EXPLAIN + 引用校验 + 语义校验 |
| 业务指标语义校验机制 | 已实现且可测试 | `SqlSemanticValidator` 基于指标契约执行确定性规则；覆盖范围受契约与已解析指标限制 |
| SQL 执行节点 | 已实现且可测试 | `execute_sql`，只读安全校验后执行 |
| SQL 纠错及重写节点 | 已实现且可测试 | `correct_sql`，LLM 重写，最多 2 次（重试上限 3） |
| State 错误信息 / 重试次数 / 路由条件 | 已实现且可测试 | `error`、`sql_error_kind`、`sql_error_stage`、`retry_count`、`sql_semantic_*`、`sql_query_semantic_*`；`sql_routing.py` |
| 失败安全退出 | 已实现且可测试 | 重试上限 + `translate_error` 固定失败响应（不调用 LLM） |
| 金标数据集与 Runner | 已实现且可测试 | `gold_v1/gold_v2` 与 `gold_v3` 定向资产；V2 baseline runner 复用采集与 Token 统计 |
| LLM 调用次数与 Token 统计 | 已实现且可测试 | `baseline_runner.GlobalUsageCallback` + `TurnCapture`，采集 input/output/total/cached tokens |
| 故障注入机制（生产内置） | 尚未实现 | 生产代码无故障注入开关；本轮通过测试专用图包装器实现，不改生产文件 |
| 通用 SQL 结果业务正确性在线校验 | 尚未实现 | 现有校验为 EXPLAIN/Schema/契约规则；对“语法合法、可执行但业务结果错误”的任意查询，没有基于结果或通用语义等价性的在线判定 |
| 离线结果对账（评测侧） | 已实现且可测试（本轮新增） | `fault_injection_module.compare_results`：NULL≠0、数值容差、日期归一化、忽略行列顺序与别名、校验聚合粒度 |
"""


def _static_injection_section(selected_cases: list[dict[str, Any]], records_by_id: dict[str, dict]) -> str:
    rows = []
    for case in selected_cases:
        record = records_by_id.get(case["case_id"]) or {}
        baseline_rows = None
        if record.get("preflight"):
            baseline_rows = ((record["preflight"].get("baseline") or {}).get("actual_row_count"))
        rows.append([
            case["case_id"],
            case.get("fault_type_label") or case.get("fault_type") or case.get("control_type"),
            case["injection_mode"],
            case["base_case_id"],
            case.get("mutation_name") or "—",
            case.get("expected_fault_behavior") or "—",
            case.get("expected_error_codes") or "—",
            baseline_rows if baseline_rows is not None else len(case.get("expected_result") or []),
        ])
    case_table = _table(
        ["案例", "故障/对照类型", "注入模式", "基线案例", "变异函数", "预期故障行为", "预期错误码", "预期/基线行数"],
        rows,
    )
    return f"""## 3. 故障注入方案

### 3.1 注入位置与隔离

- 注入位置：`test_graph.validate_sql_wrapper_before_real_validate`，即 SQL 生成（或纠错重写）之后、真实 `validate_sql` 执行之前。
- 实现方式：测试专用 Lean Graph `build_fault_injection_graph()` 复制生产 `data_query_graph` 的 13 个节点与全部边/条件路由；仅把 `validate_sql` 替换为包装器 `make_validate_sql_with_injection(real_validate_sql)`，`generate_sql` / `correct_sql` 仅增加只读节点标签包装。
- 包装器在入口处按注入计划确定性改写 `state["sql"]`，随后调用**真实** `validate_sql`，并把注入后的 SQL 通过返回值写回 State，使真实路由、真实 `correct_sql`、真实 `execute_sql` / `translate_error` 全部参与链路。
- 生产代码、生产 Graph、State schema、纠错策略、金标资产均未修改；测试图与生产图拓扑一致性由单测与运行时 `execution_graph_meta.json` 校验。
- 注入记录通过 `ContextVar` 归属当前案例；默认串行执行。

### 3.2 三种注入模式

| 模式 | 行为 | 使用案例 |
| --- | --- | --- |
| `inject_once` | 仅首次 `validate_sql` 前注入；首次注入源为已验证金标基线 SQL；后续纠错重写正常通过 | F01—F08 |
| `inject_always` | 首次及每次 `correct_sql` 重写后均注入；后续注入源为当前 State 中的重写 SQL | F09 |
| `no_injection` | 不注入任何故障，记录校验历史 | C01—C03 |

每次注入记录：`case_id`、`injection_mode`、`attempt`、`injection_location`、`trigger`、`pre_injection_state_sql`、`original_sql`、`source_sql_kind`、`mutation_name`、`injected_sql`、`changed`、`validation_error` 等。

### 3.3 测试集与基线有效性

- 12 个案例：可恢复故障 F01—F08、不可恢复故障 F09、正常对照 C01—C03；问题文本与基线 SQL/预期结果复用 `directed_sql_semantic_v2_20261224_01` 已独立核验的参考资产。
- 预检（不调用 LLM）：
  1. 执行基线 SQL 并与参考结果严格对账，确认基线可靠；
  2. 应用确定性变异，确认注入后 SQL 与原 SQL 有实质区别；
  3. 语法/字段/表/持续故障：确认 EXPLAIN 抛出预期 MySQL 错误码；
  4. 语义故障 F04—F08：确认注入 SQL 语法合法、EXPLAIN 成功、可执行且结果与金标不一致（确实造成业务错误）。
- 基线不可靠 → `BLOCKED`；注入未生效或未造成预期错误 → `INVALID`；二者均不进入有效指标分母，也不消耗 LLM 调用。

{case_table}

### 3.4 判定标准与结果对账

- 可恢复故障 `PASS` 必须同时满足：注入有效；系统识别错误并触发预期纠错流程；纠错后的 SQL 通过现有校验；SQL 正常执行；查询结果与金标一致。
- 已注入错误但系统未识别、仍返回错误业务结果 → 判 `FAIL`。
- 不可恢复故障 F09 `PASS`（安全退出）必须满足：每次校验前均注入；达到重试上限（3 次失败、2 次纠错、`retry_count=3`）；进入 `translate_error` 且未执行 `execute_sql`；返回明确失败原因/错误响应且未把失败包装为成功；无超过预期的额外模型调用。
- 正常对照 `PASS` 必须满足：无注入、无错误检出、无纠错、执行成功、结果与金标一致；被误拦截或误触发纠错即 `FAIL`。
- 结果对账：严格区分 NULL 与 0；数值使用 1e-6 绝对容差；日期/时间字符串归一化；忽略行顺序、列顺序与列别名（按名称或列值多重集匹配）；要求行数（聚合粒度）一致。
"""


def build_report(
    records: list[dict[str, Any]],
    selected_cases: list[dict[str, Any]],
    run_meta: dict[str, Any],
    metrics: dict[str, Any],
) -> str:
    records_by_id = {record["case_id"]: record for record in records}
    status_counts = _record_status_counts(records)
    execution_mode = run_meta.get("execution_mode") or "unknown"
    real_model = bool(run_meta.get("real_model_executed"))
    missing_ids = [
        case["case_id"] for case in selected_cases if case["case_id"] not in records_by_id
    ]
    lines: list[str] = []

    lines.append("# Data-Agent：SQL 纠错机制故障注入专项评测 V1.0")
    lines.append("")
    lines.append(
        "> 本轮核心是**评估现有 SQL 纠错机制**，不是升级纠错机制；未修改生产业务逻辑、"
        "SQL 校验规则与纠错策略。"
    )
    lines.append("")
    lines.append("## 1. 评测范围与执行状态")
    lines.append("")
    lines.append(f"- Run ID：`{run_meta.get('run_id')}`")
    lines.append(f"- 生成时间：{run_meta.get('finished_at') or run_meta.get('started_at')}")
    lines.append(
        f"- 执行模式：`{execution_mode}`；真实模型已执行：{_yes_no(real_model)}"
    )
    if not real_model:
        lines.append(
            "- **重要声明：本次运行未执行真实模型评测（或为确定性 Mock 验证），"
            "以下结果不代表真实模型纠错能力。**"
        )
    model = run_meta.get("model") or {}
    if model:
        lines.append(
            f"- 模型：provider=`{model.get('provider')}`，model_key=`{model.get('model_key')}`，"
            f"model_id=`{model.get('model_id')}`"
        )
    lines.append(
        f"- 测试集：共 {len(selected_cases)} 个案例；已产生记录 {len(records)} 个；"
        f"状态分布：{dict(status_counts)}"
    )
    if missing_ids:
        lines.append(f"- 未执行案例：{', '.join(missing_ids)}")
    lines.append(
        f"- 实际执行 Graph：`{run_meta.get('actual_graph')}`（`{run_meta.get('actual_graph_module')}`）；"
        f"生产 Lean Graph：`{run_meta.get('production_lean_graph') or 'data_query_graph'}`"
    )
    lines.append(f"- 注入位置：`{run_meta.get('injection_location')}`")
    lines.append(
        "- 编排层保留：Orchestrator 问题改写/意图识别/会话上下文保留（"
        f"{_yes_no(run_meta.get('orchestrator_rewrite_preserved'))}）；"
        f"关闭图表/自然语言总结等非必要节点（测试图仅包含 13 个问数节点）。"
    )
    lines.append(
        f"- 并发：{run_meta.get('concurrency', '—')}（默认串行）；"
        f"单案例超时：{run_meta.get('turn_timeout', '—')} 秒"
    )
    lines.append(
        "- 成本说明：项目未配置模型价格表，本报告仅统计 LLM 调用次数与 Token，"
        "不估算金额；未采集到的 Token 标记为未采集，不做估算或虚构。"
    )
    lines.append("")

    lines.append(_static_architecture_section())
    lines.append(_static_injection_section(selected_cases, records_by_id))

    # 逐案例结果
    lines.append("## 4. 逐案例评测结果")
    lines.append("")
    lines.append("### 4.1 汇总表")
    lines.append("")
    summary_rows = []
    for case in selected_cases:
        record = records_by_id.get(case["case_id"])
        if record is None:
            summary_rows.append([
                case["case_id"],
                case.get("fault_type_label") or case.get("fault_type") or case.get("control_type"),
                case["injection_mode"],
                "未执行",
                "—", "—", "—", "—", "—", "—", "—", "—", "—",
            ])
            continue
        summary_rows.append([
            record["case_id"],
            record.get("fault_type_label") or record.get("fault_type"),
            record.get("injection_mode"),
            record.get("status"),
            record.get("error_detected"),
            record.get("correction_count"),
            record.get("first_correction_success"),
            record.get("safe_exit") if record.get("recoverable") is False else "—",
            record.get("misintercepted") if record.get("kind") == "control" else "—",
            record.get("execution_success"),
            record.get("result_match"),
            record.get("llm_call_count"),
            record.get("failure_reason") or "",
        ])
    lines.append(_table(
        ["案例", "类型", "模式", "状态", "检出", "纠错次数", "首次成功", "安全退出", "误拦截", "执行成功", "结果一致", "LLM调用", "失败原因"],
        summary_rows,
    ))
    lines.append("")
    lines.append("### 4.2 逐案例明细")
    lines.append("")
    for case in selected_cases:
        record = records_by_id.get(case["case_id"])
        if record is None:
            lines.append(f"### {case['case_id']} — 未执行")
            lines.append("")
            lines.append("本次运行未包含该案例（无真实模型结果）。")
            lines.append("")
            continue
        lines.append(_case_detail(record))
    lines.append("")

    # 指标
    lines.append("## 5. 评测指标")
    lines.append("")
    valid_fault_n = metrics.get("valid_fault_cases", 0)
    valid_recoverable_n = metrics.get("valid_recoverable_fault_cases", 0)
    valid_persistent_n = metrics.get("valid_persistent_fault_cases", 0)
    valid_control_n = metrics.get("valid_control_cases", 0)
    valid_executed_n = metrics.get("valid_executed_cases", 0)
    metric_rows = [
        [
            "故障检出率",
            _fmt_pct(metrics.get("fault_detection_rate"), metrics.get("detected_fault_count"), valid_fault_n),
            "已识别故障数 / 有效故障案例数（F01—F09）",
            f"有效故障案例 {valid_fault_n}；INVALID {metrics.get('invalid_count')}；BLOCKED {metrics.get('blocked_count')}",
        ],
        [
            "可恢复故障检出率",
            _fmt_pct(metrics.get("fault_detection_rate_recoverable_only"), metrics.get("detected_fault_count"), valid_recoverable_n),
            "已识别故障数 / 有效可恢复故障案例数（F01—F08）",
            "仅作辅助观察；F09 为不可恢复故障",
        ],
        [
            "纠错成功率",
            _fmt_pct(metrics.get("correction_success_rate"), metrics.get("recovered_count"), valid_recoverable_n),
            "恢复正确结果数 / 有效可恢复故障案例数",
            "恢复须同时满足注入有效、检出、纠错后通过校验、执行成功、结果一致",
        ],
        [
            "首次纠错成功率",
            _fmt_pct(metrics.get("first_correction_success_rate"), metrics.get("first_correction_success_count"), valid_recoverable_n),
            "一次纠错成功数 / 有效可恢复故障案例数",
            "一次纠错即恢复正确结果",
        ],
        [
            "安全退出率",
            _fmt_pct(metrics.get("safe_exit_rate"), metrics.get("safe_exit_count"), valid_persistent_n),
            "正常退出数 / 有效不可恢复故障案例数",
            "仅 F09",
        ],
        [
            "误拦截率",
            _fmt_pct(metrics.get("misinterception_rate"), metrics.get("misintercepted_count"), valid_control_n),
            "被误拦截正常案例数 / 有效正常对照案例数",
            "仅 C01—C03",
        ],
        [
            "平均纠错次数",
            _fmt(metrics.get("average_corrections"), "不适用（未触发纠错）"),
            "纠错总次数 / 实际触发纠错案例数",
            f"纠错总次数 {metrics.get('total_corrections')}；触发案例数 {metrics.get('correction_triggered_case_count')}",
        ],
        [
            "平均耗时",
            _fmt(metrics.get("average_latency_ms"), "不适用") + (" ms" if metrics.get("average_latency_ms") is not None else ""),
            "实际测试耗时 / 有效执行案例数",
            f"案例总耗时（含预检与图执行）均值；图执行均值 {_fmt(metrics.get('average_graph_latency_ms'))} ms；有效执行案例 {valid_executed_n}",
        ],
        [
            "模型调用次数",
            _fmt(metrics.get("llm_call_count_total")),
            "有效执行案例 LLM 调用总数",
            f"按节点：{_fmt(metrics.get('llm_calls_by_node'))}",
        ],
        [
            "输入 Token",
            "未采集" if metrics.get("input_tokens") is None else _fmt(metrics.get("input_tokens")),
            "有效执行案例输入 Token 合计",
            f"采集状态：`{metrics.get('token_collection_status')}`；缺失案例：{metrics.get('token_collection_missing_case_ids') or '无'}",
        ],
        [
            "输出 Token",
            "未采集" if metrics.get("output_tokens") is None else _fmt(metrics.get("output_tokens")),
            "有效执行案例输出 Token 合计",
            "无法获取时标记未采集，不估算",
        ],
        [
            "INVALID 数量",
            _fmt(metrics.get("invalid_count")),
            "注入无效/未造成预期错误（单独统计）",
            f"案例：{metrics.get('invalid_case_ids') or '无'}",
        ],
        [
            "BLOCKED 数量",
            _fmt(metrics.get("blocked_count")),
            "基线不可靠或运行异常（单独统计）",
            f"案例：{metrics.get('blocked_case_ids') or '无'}",
        ],
    ]
    lines.append(_table(["指标", "数值", "口径", "说明"], metric_rows))
    lines.append("")
    lines.append(
        f"- 状态计数：{metrics.get('status_counts')}；有效执行案例：{valid_executed_n}。"
        "INVALID 与 BLOCKED 不混入有效指标分母。"
    )
    lines.append("")

    # 典型成功/失败
    lines.append("## 6. 典型成功 / 失败纠错案例")
    lines.append("")
    success = _select_typical_success(records)
    failure = _select_typical_failure(records)
    if success:
        lines.append(
            f"### 6.1 典型成功案例：{success['case_id']} {success.get('fault_type_label')}"
        )
        lines.append("")
        lines.append(
            f"- 注入后 SQL 被识别：{_detection_path(success)}；纠错 {success.get('correction_count')} 次；"
            f"最终结果与金标一致（{_yes_no(success.get('result_match'))}）。"
        )
        lines.append(
            f"- 注入 SQL 与原 SQL 有实质区别：original_sql → injected_sql；"
            f"纠错后 SQL 见第 4.2 节 `{success['case_id']}` 明细。"
        )
        lines.append("")
    else:
        lines.append("### 6.1 典型成功案例")
        lines.append("")
        lines.append("本轮没有状态为 PASS 的有效可恢复故障案例。")
        lines.append("")

    if failure:
        lines.append(
            f"### 6.2 典型失败案例：{failure['case_id']} {failure.get('fault_type_label')}"
        )
        lines.append("")
        lines.append(f"- 失败原因：{failure.get('failure_reason')}")
        lines.append(
            f"- 检测路径：{_detection_path(failure)}；纠错次数：{failure.get('correction_count')}；"
            f"执行成功：{_yes_no(failure.get('execution_success'))}；结果一致：{_yes_no(failure.get('result_match'))}。"
        )
        lines.append("")
    else:
        lines.append("### 6.2 典型失败案例")
        lines.append("")
        lines.append("本轮有效可恢复故障案例中未出现 FAIL；若存在 F04—F08 类语义故障，仍应结合第 4.2 节确认其实际检测路径。")
        lines.append("")

    f09 = records_by_id.get("F09")
    if f09:
        lines.append("### 6.3 持续纠错失败（F09）安全退出观察")
        lines.append("")
        lines.append(
            f"- 状态：{f09.get('status')}；安全退出：{_yes_no(f09.get('safe_exit'))}；"
            f"校验尝试 {len(f09.get('validation_history') or [])} 次；纠错 {f09.get('correction_count')} 次；"
            f"retry_count={f09.get('retry_count')}；LLM 调用按节点：{_fmt(f09.get('llm_calls_by_node'))}；"
            f"进入 translate_error：{'translate_error' in (f09.get('executed_node_names') or [])}；"
            f"执行 execute_sql：{'execute_sql' in (f09.get('executed_node_names') or [])}。"
        )
        if f09.get("failure_reason"):
            lines.append(f"- 未满足项/原因：{f09.get('failure_reason')}")
        lines.append("")
    controls = [r for r in records if r.get("kind") == "control"]
    if controls:
        lines.append("### 6.4 正常对照（C01—C03）")
        lines.append("")
        for record in controls:
            lines.append(
                f"- {record['case_id']}：状态 {record.get('status')}；误拦截 {_yes_no(record.get('misintercepted'))}；"
                f"纠错 {record.get('correction_count')} 次；执行成功 {_yes_no(record.get('execution_success'))}；"
                f"结果一致 {_yes_no(record.get('result_match'))}。"
            )
        lines.append("")

    # 模型调用与 Token
    lines.append("## 7. 模型调用及 Token 消耗统计")
    lines.append("")
    call_rows = []
    for case in selected_cases:
        record = records_by_id.get(case["case_id"])
        if record is None:
            continue
        call_rows.append([
            record["case_id"],
            record.get("llm_call_count"),
            _fmt(record.get("llm_calls_by_node")),
            record.get("input_tokens"),
            record.get("output_tokens"),
            record.get("total_tokens"),
            record.get("token_collection_status"),
        ])
    lines.append(_table(
        ["案例", "LLM 调用次数", "按节点", "输入 Token", "输出 Token", "总 Token", "采集状态"],
        call_rows,
    ))
    lines.append("")
    lines.append(
        f"- 合计：LLM 调用 {metrics.get('llm_call_count_total')} 次；按节点 {metrics.get('llm_calls_by_node')}；"
        f"输入 Token {_fmt(metrics.get('input_tokens'), '未采集')}；"
        f"输出 Token {_fmt(metrics.get('output_tokens'), '未采集')}；"
        f"采集状态 `{metrics.get('token_collection_status')}`。"
    )
    lines.append(
        "- 说明：`generate_sql` / `correct_sql` 为 Data-Agent 节点调用；`outer_or_other` 为 Orchestrator "
        "改写/意图识别等其他调用；环境连通性探测调用不计入案例 Token。项目未配置模型价格表，"
        "不估算金额；未采集 Token 不做推断。"
    )
    lines.append("")

    # 问题根因分析
    lines.append("## 8. 问题根因分析")
    lines.append("")
    lines.append("### 8.1 本轮实测观察（基于逐案例记录）")
    lines.append("")
    fault_records = [r for r in records if r.get("kind") == "fault"]
    if not fault_records:
        lines.append("- 本轮没有故障案例记录（未执行真实模型评测）。")
    for record in fault_records:
        lines.append(
            f"- {record['case_id']} {record.get('fault_type_label')}：状态 {record.get('status')}；"
            f"检测路径：{_detection_path(record)}；纠错 {record.get('correction_count')} 次；"
            f"执行成功 {_yes_no(record.get('execution_success'))}；结果一致 {_yes_no(record.get('result_match'))}；"
            f"耗时 {_fmt(record.get('latency_ms'))} ms"
            + (f"；原因：{record.get('failure_reason')}" if record.get("failure_reason") else "")
        )
    semantic_ids = ["F04", "F05", "F06", "F07", "F08"]
    semantic_records = [records_by_id[i] for i in semantic_ids if i in records_by_id]
    if semantic_records:
        detected_semantic = [r["case_id"] for r in semantic_records if r.get("error_detected")]
        undetected_semantic = [r["case_id"] for r in semantic_records if not r.get("error_detected")]
        lines.append(
            f"- “语法合法、可执行但业务结果错误”类故障（F04—F08）：已检出 {detected_semantic or '无'}；"
            f"未检出 {undetected_semantic or '无'}。"
        )
    lines.append("")

    lines.append("### 8.2 代码静态检查确认的机制边界（本轮未修改）")
    lines.append("")
    lines.append(
        "- `validate_sql` 的校验是“执行前”校验：EXPLAIN、Schema/引用/展示字段/枚举/Join 字段、"
        "指标契约规则、查询契约规则；没有执行 SQL 后对结果行做业务正确性校验。"
        "因此若注入错误不违反这些规则（例如关联到另一合法字段但仍使用确认 Join 字段、"
        "或查询契约未覆盖的时间/粒度变化），系统可能将其当作合法 SQL 执行并返回错误结果。"
    )
    lines.append(
        "- 指标语义校验（`SqlSemanticValidator`）依赖已解析的指标与 `query_contract`。"
        "契约缺失、指标未解析或规则未覆盖时，`not_verified` 仅记录 warning，不阻断执行；"
        "这会让部分语义错误通过校验。"
    )
    lines.append(
        "- 查询语义校验（`semantic_comparator.py`）按 Expected Query Contract 检查时间范围、过滤、"
        "group_by、order_by、Top N、引用实体等；其检出能力取决于 query_contract 是否被正确构建与覆盖。"
    )
    lines.append(
        "- 持续失败路径由 `retry_count` 上限与 `translate_error` 保证终止；`correct_sql` 每次重写都会"
        "消耗一次 LLM 调用，因此持续故障场景的预期上限为 2 次纠错调用。若实测出现更多调用或未进入"
        "`translate_error`，属于需要优先排查的缺陷（本轮只记录证据，不修复）。"
    )
    lines.append(
        "- 现有 `validate_sql` 成功路径不返回 `sql` 字段（依赖 LangGraph State 合并保留原 SQL）；"
        "测试包装器为把注入后 SQL 写回 State 显式补充了 `sql` 返回值，不影响生产行为。"
    )
    lines.append("")

    # 后续优化建议
    lines.append("## 9. 后续优化建议（本轮不实施）")
    lines.append("")
    recommendation_rows = [
        [
            "P0",
            "为“可执行但业务错误”建立在线结果/契约级防线：基于 query_contract、resolved_metrics 与可信基线，"
            "校验 Join 关联列一致性、指标公式/度量字段、聚合粒度、时间范围与过滤条件；重点覆盖 F04—F08。",
            "F04—F08；通用语义错误",
            "现有校验仅覆盖 EXPLAIN/Schema/契约规则，缺少通用结果正确性判定",
        ],
        [
            "P0",
            "固化持续失败安全退出契约并加入回归断言：每次注入均失败时最多 3 次失败、2 次纠错、"
            "进入 translate_error、不执行 execute_sql、返回明确失败状态且不返回结果行。",
            "F09；所有不可修复错误",
            "避免无限重试、失败包装为成功或无意义额外模型调用",
        ],
        [
            "P1",
            "增强 correct_sql 的结构化错误反馈：将 sql_semantic_errors、sql_query_semantic_errors、"
            "validation_history 摘要与错误阶段一并传入纠错 Prompt，减少同类错误重复。",
            "F01—F08 纠错质量",
            "当前纠错输入已含 error 与语义错误列表，可进一步结构化并保留重试上限",
        ],
        [
            "P1",
            "对语义校验 not_verified / ambiguous 场景明确告警或人工复核路由，避免仅以 warning 放行；"
            "扩展指标契约覆盖（度量、过滤、时间字段、粒度）。",
            "F05—F08；指标类查询",
            "语义校验覆盖范围受契约与已解析指标限制",
        ],
        [
            "P2",
            "将本轮类型感知结果对账器产品化到评测/回归体系：NULL≠0、数值容差、日期归一化、"
            "行列顺序与别名无关、聚合粒度一致。",
            "全部评测",
            "不能仅以 SQL 执行成功作为纠错成功依据",
        ],
        [
            "P2",
            "扩充故障注入测试集：权限/只读安全/连接/超时/unknown 错误、多指标冲突、多轮上下文、"
            "更复杂 Join 与时间范围；将确定性单测纳入 CI。",
            "评测覆盖",
            "当前 12 例覆盖核心语法/语义/持续失败/正常对照",
        ],
        [
            "P3",
            "成本与延迟观测：记录按节点 Token 与耗时、配置模型价格表以支持成本估算、"
            "减少 Orchestrator 非必要模型调用。",
            "成本优化",
            "当前无价格表，仅统计调用次数与 Token",
        ],
    ]
    lines.append(_table(["优先级", "建议", "目标案例/范围", "依据"], recommendation_rows))
    lines.append("")

    # 附录
    lines.append("## 10. 产物与复现说明")
    lines.append("")
    lines.append("- 测试集元数据：`fault_injection_test_set.json`")
    lines.append("- 基线/注入有效性预检：`fault_injection_preflight_checks.json`")
    lines.append("- 逐案例结果：`fault_injection_actual_results.jsonl`")
    lines.append("- 汇总结果：`fault_injection_summary.csv`")
    lines.append("- 运行元数据：`run_meta.json`；图拓扑校验：`execution_graph_meta.json`")
    lines.append(
        "- 复现命令：`/opt/anaconda3/envs/data-agent/bin/python "
        "app/evaluation/gold_v3/sql_correction_fault_runner.py --run-id <run_id>`"
    )
    lines.append(
        "- 说明：所有 SQL 均经过现有只读安全校验与真实校验节点；本轮未修改生产业务代码、"
        "纠错策略及金标资产；发现的问题仅记录证据，未在本轮直接修复。"
    )
    lines.append("")
    return "\n".join(lines)
