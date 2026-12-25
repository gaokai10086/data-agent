# Data-Agent 项目协作规范（L1 入口）

本文件是 Data-Agent 项目面向所有 AI 协作工具（Claude Code、Codex、ChatGPT 等）的**统一入口与规则源**。客户端专属配置放在各自的适配文件（如 `CLAUDE.md`）中，不复制本文件内容。

## 1. 项目定位

企业数仓智能数据分析系统，基于 FastAPI + LangGraph 编排：
- **Orchestrator**：多轮改写 → 意图识别 → 分流到智能问数 / 异动归因 / 直接回答。
- **智能问数（Data Agent）**：四路召回（字段/值/指标/金标示例）→ `merge_retrieved_info`（证据融合 + Metric Resolver + 必需表/字段补齐）→ `build_schema_context`（表关系解析 + 动态 Schema 压缩）→ SQL 生成 → 只读/引用/业务语义校验 → 有限纠错 → 只读执行 → 分析与展示。
- **异动归因（Anomaly Agent）**：Main RootCause 主调度 + Change Inspection + Dimension Attribution + Metric Decomposition + 受控范围诊断。
- **MCP Connector（V1.0）**：公共 MCP 工具接入基础设施（filesystem/excel），仅基础设施层，尚未接入业务 Agent。
- **Meta 治理**：指标（含多计算口径 `implementations`/`default_implementation`，旧指标 legacy 兼容）、字段语义、金标 SQL、Schema 快照、表关系基数与影响分析。
- **评测**：旧评测框架 + `gold_v1`（待人工审核）+ `gold_v2`（阶段一与 Baseline 已完成）+ `gold_v3`（阶段一 + baseline + Schema Linking V2 + 指标语义层 V2 + Query Rewrite V2 + SQL Semantic Validation V2 定向验证已完成，正式金标待建）。

项目处于架构较完整的 MVP / Demo 向工程化过渡阶段，**不要假设已具备生产级安全、权限或准确率**。

## 2. 上下文加载顺序（L1 → L4）

| 层级 | 文件 | 用途 |
| --- | --- | --- |
| L1 | `AGENTS.md`（本文件）、`CLAUDE.md` | 规则与入口 |
| L2 | `docs/ARCHITECTURE.md`、`docs/BUSINESS_RULES.md`、`docs/adr/` | 稳定架构与业务事实 |
| L3 | `docs/PROJECT_STATUS.md` | 当前状态、评测进度、已知问题 |
| L4 | `docs/templates/TASK_HANDOFF.md`、`app/evaluation/gold_v2/SESSION_HANDOFF.md`、`app/evaluation/gold_v3/SESSION_HANDOFF.md` 等交接记录 | 任务级上下文 |

按任务类型的最小必要加载：
- 状态/问答：`AGENTS.md` + `docs/PROJECT_STATUS.md`
- 智能问数/SQL/RAG 修改：`AGENTS.md` + `ARCHITECTURE.md` + `BUSINESS_RULES.md` + `docs/数仓表关系图.md` + 目标代码与测试
- 指标/Meta/金标 SQL：`BUSINESS_RULES.md` + `docs/Meta数据库设计.md` + `docs/字段语义治理.md` + 对应 service/router
- 异动归因：`ARCHITECTURE.md` 异动章节 + 目标子图与测试（历史设计文档仅按需参考）
- MCP：`ARCHITECTURE.md` + `docs/MCP_Connector架构说明.md` + `docs/MCP_Server接入指南.md` + `docs/MCP工具权限矩阵.md` + `conf/mcp_*.yaml` + `app/mcp/`
- 评测：`PROJECT_STATUS.md` + `docs/评测框架说明.md` + `gold_v1`/`gold_v2`/`gold_v3` 目录 + `SESSION_HANDOFF.md`
- 新任务接手：`AGENTS.md` + `PROJECT_STATUS.md` + 对应交接记录

## 3. 目录与事实源

- 真实代码与运行配置是**唯一事实源**；文档过期时以代码、配置、测试和评测产物为准，并顺手记录差异。
- 当前核心路径：`app/agent/`、`app/service/`、`app/repositories/`、`app/models/`、`app/clients/`、`app/api/`、`app/web/`、`app/core/`、`app/mcp/`、`app/scripts/`、`app/tests/`、`app/evaluation/`、`prompts/`、`conf/`。
- 模型配置在 `conf/llm_config.yaml`，敏感配置在本地 `.env`（不提交）。

## 4. 修改红线

1. 不得输出或提交任何 API Key、密码、令牌、连接串等敏感信息。
2. 不得修改大模型配置或 API 凭证，除非任务明确要求。
3. 不得修改金标评测数据及标准答案（`app/evaluation/gold_v1/`、`gold_v2` 样本与基线交付），除非任务明确授权。
4. 不得启动正式基线评测或产生额外模型调用费用，除非任务明确要求。
5. 不得删除已有项目文档；过时文档保留原文并添加状态说明或指向新文档。
6. 不得自动提交或推送 Git；不得覆盖未提交的业务代码。
7. 不得新增运行依赖或重构 Agent/Graph，除非任务明确要求。
8. SQL 安全：只允许只读查询；不得绕过 `sql_safety.py` 与 MySQL 只读保护。
9. 业务口径：不得自行编造指标公式、维度或数据；以 Meta 已发布定义与 `docs/数仓表关系图.md` 为准。
10. 证据约束：异动分析不得伪造 SQL 证据、贡献拆分或因果结论。

## 5. 验证方式

- 离线单元/集成测试：`pytest app/tests/...` 或 `python -m unittest ...`（部分历史测试引用已删除模块，无法收集，需甄别）。
- MCP 测试：`pytest app/tests/test_mcp_*.py`。
- 评测入口：`python -m app.evaluation.run_evaluation`（旧框架）、`app/evaluation/gold_v2/baseline_runner.py`（V2 基线）、`app/evaluation/gold_v3/directed_metric_runner_v3.py`、`directed_sql_semantic_runner_v3.py`（Lean Graph 定向，均需显式授权再运行）；定向报告在 `app/evaluation/gold_v3/directed_runs/`。
- 提交前检查：`git diff --check`、目标测试、关键路径 `compileall`。

## 6. 文档同步机制

- 架构/目录变更 → 更新 `docs/ARCHITECTURE.md`，重大决策补 ADR。
- 指标口径或表结构变更 → 更新 `docs/BUSINESS_RULES.md`。
- 里程碑、评测运行、未决事项变化 → 更新 `docs/PROJECT_STATUS.md`；评测任务同步 `SESSION_HANDOFF.md`。
- 任务结束/中断 → 使用 `docs/templates/TASK_HANDOFF.md` 留档。

> 本文件为 V1.0 项目上下文体系入口，2026-12-24 建立。
