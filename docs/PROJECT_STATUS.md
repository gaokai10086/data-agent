# Data-Agent 项目状态（L3）

> 快照时间：2026-12-24。状态以当前代码、配置、测试记录与真实评测产物为准；易变信息以本文件为入口，后续按触发条件更新。

## 1. 总体阶段

项目处于**架构较完整的 MVP / Demo 向工程化过渡阶段**。核心能力（Orchestrator、智能问数、异动归因、Meta 治理）已实现并有不同程度的测试与真实联调；MCP Connector V1.0 基础设施完成但未接入业务 Agent；File Agent / Coding Agent / 完整 Human-in-the-loop 尚未开始。

## 2. 模块状态矩阵

判定口径：已实现且经过测试 / 已实现但尚未充分验证 / 部分实现 / 仅完成设计 / 尚未开始。

| 模块 | 状态 | 依据与边界 |
| --- | --- | --- |
| Orchestrator 意图路由 | 已实现且经过测试 | `app/agent/orchestrator/graph.py`；`app/tests/test_orchestrator_routing.py`、`orchestrator/tests/` |
| 智能问数主链路（Text-to-SQL） | 已实现且经过测试（技术执行层面） | `app/agent/data_agent/graph.py`；旧评测 22/22（2026-09-24）；V2 基线生成 SQL 20/20、EXECUTED 18/20 |
| 四路召回 / Schema Linking | 已实现但尚未充分验证（业务准确率未评） | Qdrant 字段 48、指标 2；ES 索引；V2 Table Recall 1.0，但 10 例最终 SQL 缺预期表；Column Recall 未定义、JOIN Accuracy 未评 |
| SQL 校验 / 只读安全 / 纠错恢复 | 已实现且经过测试 | `sql_safety.py`、`sql_error_handling.py`、`sql_routing.py`；`docs/sql_error_recovery.md` 记录 45 项离线测试；V2 纠错 5 次成功 2/3；非完整安全隔离 |
| 多轮会话与改写 | 部分实现 / 验证有限 | `rewrite_question.py` + 会话持久化测试；V2 两条多轮仅 v2_020 两轮成功，v2_019 第二轮校验失败 |
| 异动归因（Main RootCause + Dimension + Metric + Change Inspection） | 已实现但尚未充分验证 | 子图与离线测试齐全；`docs/anomaly_react_live_validation.md` 仅 2026-10-26 单案例真实联调；无系统评测集；迁移文档自述当时未执行 pytest |
| 并发调度与预算控制 | 已实现且经过测试（组件级） | `DimensionAttribution_Agent/scheduler.py`、`app/core/sql_budget.py`、`Main_RootCause_Agent/budget.py`；`baseline_runner.py` AdaptiveLimiter 实测并发 5、0 次 429；无全局生产任务调度器 |
| MCP Connector V1.0 | 已实现且经过测试（基础设施）；业务接入尚未开始 | `app/mcp/`、`conf/mcp_*.yaml`；文档记录 41 passed + smoke 脚本 PASS；仅 `lifespan.py` 初始化，无 Agent 调用 |
| File Agent / Coding Agent / HITL | 仅完成设计/预留 | 权限矩阵预留 agent 名与 L3 `APPROVAL_REQUIRED`；无 Graph 与审批流 |
| Meta 治理（指标 / 字段语义 / 金标 SQL / 影响分析） | 已实现且经过测试 | `app/service/*`、`app/web/*`、`app/api/routers/*` 与对应 tests |
| 金标评测 V1.0 | 技术验证完成，待人工审核 | 20 条全部 VALIDATED、线上 MySQL 20/20；`review_status` 全 PENDING |
| 金标评测 V2.0 | 阶段一 + Baseline 完成，正式金标未开始 | 见第 3 节与 `app/evaluation/gold_v2/SESSION_HANDOFF.md` |
| 旧评测框架 | 已实现且经过测试（历史基线） | `golden_questions.jsonl` 22 条；最近报告 2026-09-24 100% |

## 3. 评测真实进度

### 3.1 V1.0（`app/evaluation/gold_v1/`）
- 20 条样本，`VALIDATED 20 / VALIDATION_FAILED 0`；线上 MySQL 复核 20/20（2026-12-23 11:18:08）。
- 人工审核状态：全部 `PENDING`；审核通过前不得标记 APPROVED。

### 3.2 V2.0（`app/evaluation/gold_v2/`）
- **阶段一已完成**：20 条候选问题、能力矩阵、方案文档；尚待人工确认，未生成正式金标 JSONL/CSV 与参考 SQL。
- **Baseline Run `baseline_v2_20261223_01` 已完整完成**（2026-12-23）：
  - 20/20 用例、22 次用户级调用；`EXECUTED` 18，`SQL_VALIDATION_FAILED` 2（v2_017、v2_019）
  - SQL 生成 20/20；校验通过 18/20；首次执行成功 16/20；纠错 3 例 5 次成功 2 例
  - 业务正确性：`NOT_EVALUATED` 13、`REVIEW_REQUIRED` 7（v2_004/011/013/014/017/019/020）
  - 并发 5、最大并发 5、总耗时 487.78s、LLM 132 次、总 Token 257,428、429=0
  - 环境 commit `4652ef1`、`deepseek/flash`；golden_sql=0、sql_examples=0（污染检查 clean）
- **不输出 Execution Accuracy**：V2 正式金标 SQL/标准结果尚未建立。
- 结论：不存在“17 条待测”；当前卡点为阶段一人工确认 → 阶段二正式金标 SQL/标准结果 → 人工审核 → 正式评测。

## 4. 版本状态（截至 2026-12-24）

- 2026-12-24 09:36 外部自动同步已创建提交 `025512b`（`auto sync Data_Agent`），纳入 MCP 代码/配置/文档、`gold_v1`、`gold_v2`（含基线交付）与相关测试/清理脚本。
- 当前未提交：本阶段上下文文档新增（`AGENTS.md`、`CLAUDE.md`、`docs/ARCHITECTURE.md`、`docs/BUSINESS_RULES.md`、`docs/PROJECT_STATUS.md`、`docs/adr/`、`docs/templates/`、`app/evaluation/gold_v2/SESSION_HANDOFF.md`）与既有文档的状态说明/同步修改（`README.md`、`docs/项目结构说明.md`、`docs/评测框架说明.md`、`docs/anomaly_react_architecture.md`、`docs/business_diagnosis_migration.md`、`docs/Meta数据库设计.md`）。
- 提示：提交/推送需人工决定并先检查内容，避免带入凭证；不要用清理命令覆盖未提交改动。

## 5. 已知问题与风险

1. **文档过时**：`docs/项目结构说明.md`、`docs/评测框架说明.md`、`docs/anomaly_react_architecture.md` 路径/范围过时；已加状态说明并指向新文档。
2. **历史测试断链**：`app/tests/test_anomaly_request_parser.py`、`test_anomaly_policy_services.py` 引用已删除模块，无法收集；未修改。
3. **健康度**：`conf/mcp_servers.yaml` 与 `conf/mcp_servers.example.yaml` 内容相同；README 引用的 `.env.example` 不存在。
4. **SQL 安全**：仍缺 AST 白名单、只读账号、超时、行数与数据权限的完整隔离。
5. **文档占位表**：`docs/Meta数据库设计.md` 表清单原先遗漏 `golden_sql`、`schema_snapshot`；已补充。
6. **评测缺口**：V2 正式金标未建；失败用例 v2_017/v2_019 待复盘；7 条业务歧义待人工审核；Column/Join Accuracy 未评。
7. **异动验证不足**：真实联调仅单案例，缺少固定评测集与端到端耗时/Token 统计；诊断预算依赖底层 SQL 计数，异常中断可能少计。
8. **多轮稳定性**：V2 多轮第二条（v2_019）改写/校验失败，需要检查上下文继承。
9. **MCP 集成**：基础能力就绪但未接入 Orchestrator/Agent；stdlib HTTP 未实现；Node 22 与 filesystem@2.5.0 的 engines 警告。
10. **API 重叠**：`app/api/example.py` 与 `example_router.py` 功能重叠待合并；`app/tests/` 中测试与数据准备脚本未分离。
11. **前沿 Agent**：File Agent / Coding Agent / 完整 HITL 尚未开始。

## 6. 下一步建议（按优先级）

1. 人工确认 V2 阶段一候选问题，建立正式金标 SQL/标准结果与审核流程。
2. 复盘 V2 失败用例与缺失表问题，补强 Schema Linking / SQL 引用校验与多轮改写。
3. 补齐 V1 人工审核，避免 V1/V2 数据混用。
4. 为异动归因建立固定评测集（总体、筛选、零分母、方向不符、非法请求、对账失败、超时）。
5. 决定是否将未提交资产纳入版本管理；补齐 `.env.example` 与历史测试清理。
6. 推进 MCP 接入 File Agent 前的权限/审批设计；补强 SQL 安全隔离与可观测性。

## 7. 相关文档

- 架构：[ARCHITECTURE.md](ARCHITECTURE.md)
- 业务规则：[BUSINESS_RULES.md](BUSINESS_RULES.md)
- ADR：[adr/README.md](adr/README.md)
- 交接模板：[templates/TASK_HANDOFF.md](templates/TASK_HANDOFF.md)
- V2 评测交接：[../app/evaluation/gold_v2/SESSION_HANDOFF.md](../app/evaluation/gold_v2/SESSION_HANDOFF.md)
