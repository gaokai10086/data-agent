# Data-Agent 金标评测集 V2.0 会话交接（L4）

- 更新时间：2026-12-24
- 当前阶段：**阶段一完成、Baseline 已完成；阶段二正式金标建设尚未开始**
- 关联文档：`docs/ADR-003-evaluation-gold-v1-v2.md`、`docs/评测框架说明.md`、`docs/PROJECT_STATUS.md`

## 1. 当前真实状态（以产物为准）

| 产物 | 路径 | 状态 |
| --- | --- | --- |
| 阶段一候选问题 | `app/evaluation/gold_v2/stage1_candidate_questions_v2.csv` | 20 条，待人工确认 |
| 阶段一方案 | `app/evaluation/gold_v2/stage1_question_proposal_v2.md` | 明确“阶段一产出，待人工确认；未生成正式金标 JSONL/CSV、未编写参考 SQL、未修改 V1.0” |
| 能力矩阵 | `app/evaluation/gold_v2/stage1_sql_capability_matrix_v2.csv` | 覆盖窗口函数、多表关联、复杂 CTE、综合业务、高难度多轮等 |
| 基线运行器 | `app/evaluation/gold_v2/baseline_runner.py` | 支持并发、超时、基础设施重试、断点续跑、环境与污染检查 |
| 基线交付 | `app/evaluation/gold_v2/baseline_runs/baseline_v2_20261223_01/` | 4 件套完整：`baseline_actual_results.jsonl`、`baseline_review.csv`、`baseline_evaluation_report.md`、`run_meta.json` |

结论：**不存在“17 条待测”状态**；20 条基线已全部跑完。当前推进的卡点是阶段一候选问题的人工确认，以及后续阶段二正式金标 SQL / 标准结果与人工审核。

## 2. Baseline Run 关键事实

- Run ID：`baseline_v2_20261223_01`；时间：2026-12-23 14:01–14:14；总 wall time：487.78s。
- 环境：Git commit `4652ef1`；模型 `deepseek/flash`（`deepseek-flash`，DeepSeek-V4.1-Flash-1214）；并发配置 5、实际最大 5；`turn_timeout=300s`、`max_infra_retries=2`。
- 数据：DW 6 表（`fact_order` 426,758 等，24 个自然月）；Meta 指标 `sales_amount` v4、`order_count` v1；golden_sql=0；Qdrant 指标 2、字段 48、SQL 示例 0；污染检查 clean。
- 用例：20 条（18 单轮 + 2 双轮，22 次用户级调用）。
- 执行状态：`EXECUTED` 18，`SQL_VALIDATION_FAILED` 2（v2_017、v2_019）。
- 指标：SQL 生成成功率 100%（20/20）；校验通过率 90%（18/20）；首次执行成功率 80%（16/20）；最终执行成功率 90%（18/20）；纠错用例 3 条、共 5 次、成功 2 条；Agent/基础设施异常率 0%。
- 业务正确性：`NOT_EVALUATED` 13；`REVIEW_REQUIRED` 7（v2_004、v2_011、v2_013、v2_014、v2_017、v2_019、v2_020）。
- RAG：Table Recall 1.0；SQL 实际使用表召回率 0.7075（10 条缺预期表）；JOIN 路径召回 1.0；Column Recall 与 JOIN Accuracy 未计算/未评。
- 资源：LLM 调用 132 次；输入 Token 129,574；输出 Token 127,854；总 Token 257,428；缓存命中 20,862；429=0。
- **未输出 Execution Accuracy**：正式 V2 金标 SQL/标准结果尚未建立。

## 3. 已知失败与待人工审核项

- 失败用例：
  - `v2_017`（L4，综合复杂业务查询）：SQL 引用校验失败（要求返回名称字段，但 SQL 仅使用编码/错误列），累计纠错 2 次后仍失败；最终 SQL 为 `error_message` 占位查询。
  - `v2_019`（L4，多轮追问）：第二轮改写后 SQL 校验失败（必须以 SELECT/WITH 开头），最终 SQL 为中文提示文本。
- 缺失预期表较多：v2_009（0.4）、v2_017（0.25）、v2_019/v2_015/v2_016（0.0）等，需复盘 Schema Linking 与 SQL 生成。
- 7 条业务歧义需人工审核，不得自动判分。

## 4. 下一步（待人工确认后执行）

1. 人工确认阶段一 20 条候选问题（可调整/淘汰，保持能力覆盖）。
2. 编写阶段二正式金标 SQL、`comparison_config`、期望标准结果与业务说明；经线上 MySQL 只读复核。
3. 组织人工审核，区分 APPROVED / REJECTED / 待定；业务歧义用例保留人工口径。
4. 复盘 v2_017、v2_019 与 10 条缺表问题，沉淀通用 SQL 生成/校验/多轮改写改进（不针对单题写特例）。
5. 在正式金标与审核完成后，再运行正式 V2 评测并输出 Execution Accuracy；新增基线或优化前后对比时保持同环境、同模型、同并发并记录 run_meta。
6. 如需重复运行，评估模型随机性与并发对延迟/成功率影响。

## 5. 约束与禁止事项

- 不得修改 `app/evaluation/gold_v1/` 的评测数据、标准答案与审核状态。
- 未经明确授权，不得修改 V2 样本、基线交付，不得启动正式基线评测或大规模模型调用。
- 不得将 V2 数据写入 Meta `golden_sql` 或 Qdrant `data_agent_sql_examples` 后再跑基线（污染隔离）；运行前必须确认 `pollution_check.clean=true`。
- 不得用聊天记忆中的进度替代本文件与真实产物；后续进度更新以新的 run_meta/报告为准。
- V2 阶段一与基线反馈产物已由外部自动同步提交 `025512b` 纳入 Git；本交接文件为新增未提交文档，后续提交/推送仍需人工确认。

## 6. 恢复工作前检查清单

1. 读取本文件 + `run_meta.json` + `baseline_evaluation_report.md`。
2. 确认当前 Git commit、模型配置与 DW/Meta 数据版本是否仍一致。
3. 确认 `golden_sql` 与 Qdrant SQL 示例仍为 0（若为正式评测则按正式评测数据隔离方案处理）。
4. 确认是否需要新建 run_id 或使用 `--resume`（仅对未完成 run）。
