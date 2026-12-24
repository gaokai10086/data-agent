# ADR-003：评测体系演进——旧框架 → 金标 V1.0 → V2.0 基线

- 状态：推进中（V2 阶段二未开始）
- 日期：2026-12-23
- 相关文档：`docs/评测框架说明.md`、`app/evaluation/gold_v1/gold_dataset_validation_report.md`、`app/evaluation/gold_v2/SESSION_HANDOFF.md`

## 背景

旧评测框架（22 条，`golden_questions.jsonl`）题量小、难度低，且只覆盖基础能力，无法证明复杂 Text-to-SQL 能力；同时历史进度容易与实际产物脱节。

## 决策

1. **旧框架保留为历史基线**，不删除；当前主力转为 `gold_v1` / `gold_v2`。
2. **V1.0 金标**（20 条）：建立独立 JSONL/CSV、双路径校验与线上 MySQL 只读复核；未人工审核前不得标记 APPROVED。
3. **V2.0 分阶段**：先产出候选问题与能力矩阵（阶段一），人工确认后再建设正式金标 SQL/标准结果与人工审核；在正式金标建立前不输出 Execution Accuracy。
4. **Baseline 先行**：用真实端到端调用（`baseline_runner.py`）暴露技术执行瓶颈；固定模型、commit、并发、超时与污染检查（golden_sql=0、Qdrant sql_examples=0）。
5. **真实产物为准**：进度必须由 run_meta、results JSONL、report、review CSV 判断，禁止引用聊天记忆中的旧进度。
6. **业务歧义不自动判分**：标记 `REVIEW_REQUIRED` 交人工审核。

## 后果

- V2 基线已产出可复现报告，但只能说明技术执行表现（20/20 生成、18/20 执行），不等于业务准确率。
- 需在进入正式 V2 评测前完成阶段一确认、正式金标 SQL、人工审核与失败用例复盘。
- V1 与 V2 样本/数据需隔离，避免互相污染或误用。
