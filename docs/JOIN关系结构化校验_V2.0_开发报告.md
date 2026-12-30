# JOIN 关系结构化校验 V2.0 开发报告

> 日期：2026-12-26
> 状态：**实现与确定性测试完成；真实模型定向回归尚未执行，待用户确认后执行，因此当前不宣称最终验收通过。**
> 范围：Data-Agent 智能问数 Lean Graph / 完整 Graph 共用的 `validate_sql` 校验链路与 `correct_sql` 纠错输入；不新增 Graph 节点、不新增 LLM 调用、不修改 Meta 数据库、不修改 `State.table_relations` 产生逻辑。

## 1. 结论摘要

- 新增 `app/service/sql_join_validation.py`，复用现有 `parse_sql_structure` / `ParsedSql` / `QueryBlock` / `JoinClause` / `TableRef` / `SqlSemanticAnalyzer`，从真实 JOIN `ON` 条件提取等值字段对，并与 `State.table_relations` 中已确认的可信关系做结构化比较。
- `validate_sql` 在共享一次 SQL 解析后执行 JOIN 关系校验；明确错误抛出 `SQLJoinRelationError(SQLReferenceError)`，归类为 `repairable`，直接进入现有 `correct_sql` 有限纠错链路。
- `validate_references` 中原有的“用 `used_columns` 字段集合检查 JOIN 字段存在性”逻辑已移除；Schema、值约束、展示字段等其他引用校验保持不变。
- `correct_sql` 新增 `join_relation_errors` Prompt 变量，只接收错误相关的 `actual_relation` 与 `expected_relations` 候选，不注入完整 `table_relations`，不增加 Token 体积。
- 确定性测试：新增 J01—J12 等 20 项测试通过；SQL 相关回归 119 项通过；Schema/枚举相关回归 19 项通过；`compileall` 与 `git diff --check` 通过。
- 真实模型定向回归 F04/F05/C02/C03 尚未执行，命令见第 9 节，等待用户确认。

## 2. 修改前缺陷与根因（以 F04 为例）

F04 注入后的 SQL：

```sql
SELECT SUM(fod.total_sales_amount) AS sales
FROM fact_order_detail fod
JOIN dim_product dp ON fod.order_sn = dp.product_id
```

Meta 中已确认的关系为：

```text
fact_order_detail.product_id = dim_product.product_id (MANY_TO_ONE)
```

修改前 F04 未检出的根因：

1. `validate_references` 只用 `EXPLAIN` 返回的未限定 `used_columns` 字段集合判断 `table_relations` 端点字段是否存在。`order_sn` 和 `product_id` 都在字段集合中，因此无法判断 `order_sn = product_id` 这一 ON 配对错误。
2. 指标语义校验关注度量、粒度、聚合、基数风险等，不提取 JOIN ON 条件；F04 的 `sales_amount:product_level` 虽含 `required_relations`，但当时未用于实际 JOIN 字段对比较。
3. 查询语义校验不提取 JOIN 关系；`build_actual_query_contract` 也未使用 `table_relations`。
4. `correct_sql` 未接收 JOIN 关系错误字段，即使其他校验发现错误也无法把“错误关系 + 可信候选关系”精准传给模型。

## 3. 修改文件与函数

| 文件 | 主要改动 |
| --- | --- |
| `app/service/sql_join_validation.py`（新增） | 实现 `SQLJoinRelationError`、`validate_join_relations`、可信关系索引、ON 条件拆分/分类、字段引用解析、实际关系比较与状态判定 |
| `app/service/sql_semantic_validator.py` | `JoinClause` 增加 `using_tokens`；`_parse_from` 分别保存 ON 与 USING Token，避免 USING 被误当成 ON 条件 |
| `app/service/sql_validation_service.py` | 新增 `SQLValidationService.validate_join_relations` 封装；移除 `validate_references` 旧 JOIN 字段集合检查；`build_unified_sql_semantic_report` 支持可选 `join_result`，输出 `join_status`、`join_error_count`、`join_errors`、`join_boundary_notes` |
| `app/agent/data_agent/nodes/validate_sql.py` | 共享解析后调用 JOIN 关系校验；失败抛 `SQLJoinRelationError`；`_semantic_state_fields` 增加 `sql_join_relation_validation`、`sql_join_relation_status`、`sql_join_relation_errors`；`not_verified` 保留告警但不阻断执行 |
| `app/agent/data_agent/state.py` | `DataAgentState` 增加上述三个 `NotRequired` JOIN 字段 |
| `app/agent/data_agent/nodes/correct_sql.py` | 读取 `sql_join_relation_errors`，作为 `join_relation_errors` Prompt 变量传递 |
| `prompts/data_agent/correct_sql.prompt` | 增加结构化 JOIN 错误上下文与第 13 条 JOIN 关系结构化纠错要求 |
| `app/tests/test_query_semantic_validation_v2_unit.py` | 两处集成 fixture 的 `table_relations` 从 `[]` 调整为测试夹具关系，避免正常 JOIN SQL 因缺少可信关系变为 `not_verified` |
| `app/tests/test_sql_join_relation_validation_unit.py`（新增） | J01—J12 与集成/路由/边界/多候选等 20 项确定性测试；不使用真实 LLM/数据库 |

## 4. 实际关系提取原理

### 4.1 复用现有解析与引用解析

`validate_join_relations` 接收调用方已解析的 `ParsedSql`（`validate_sql` 中 JOIN / 指标语义 / 查询语义共享同一次 `parse_sql_structure`，不重复解析）；独立调用且未传 `parsed` 时才自行解析。

遍历根查询及其可达 CTE/派生查询块中的每个 `JoinClause`，逐个独立的 JOIN 实例分析，避免同一物理表多次 JOIN 时一个正确实例掩盖另一个错误实例。

### 4.2 ON 条件提取

- 按顶层 `AND` 拆分 ON 合取条件，并跳过 `BETWEEN ... AND ...` 内的 `AND`。
- 仅提取 `column = column` 的字段等值关系，解析为物理表、物理字段与操作符。
- 字段与常量/字面量的比较（如 `dp.status = 'active'`、`dp.product_id IN (...)`、`dp.price BETWEEN 10 AND 20`、`dp.name LIKE 'A%'`）识别为业务过滤条件，不当作 JOIN 关系。
- 同一表实例内的两列比较不当作跨表 JOIN 关系；同一物理表不同别名仍按实际跨表关系处理。
- 左右字段顺序互换视为同一关系（`a.x = b.y` 与 `b.y = a.x` 等价）。
- 表名/字段名大小写归一化，支持反引号与表别名，优先使用 `table_infos` 中的规范物理表名。
- USING、NATURAL、派生表/CTE 字段、缺失 ON、ON 含 OR、ON 含子查询、复杂表达式、非等值字段比较、无法解析字段等不猜测，记录边界并返回 `not_verified`。

### 4.3 可信关系标准化与比较

- 从 `State.table_relations` 读取 `source_table/source_column/target_table/target_column/operator`，按无序表对（表名大小写归一化排序）建立内存索引；不修改原始 `table_relations`，不查询 Meta。
- 端点字段对按无序二元组标准化比较；操作符也参与比较。
- 同一表对存在多个可信候选时，错误中返回全部 `expected_relations` 候选并记录 `multiple_expected_join_relations` warning，不擅自只认定唯一答案。
- 默认操作符为 `=`。

## 5. 状态判定与统一报告

| 状态 | 判定条件 | 链路行为 |
| --- | --- | --- |
| `passed` | 存在实际 JOIN 关系，全部命中可信关系，且无边界/未验证项 | 继续指标与查询语义校验 |
| `failed` | 至少一条实际关系与可信候选不一致（`JOIN_RELATION_MISMATCH`） | 抛 `SQLJoinRelationError`，归类 `repairable`，进入 `correct_sql` |
| `not_verified` | 无对应可信关系、存在不支持结构或存在无法确认的额外跨表条件；不得伪报 `passed`，也不得直接判错 | 保留告警与 boundary notes，不触发纠错，统一报告 `overall_status=not_verified`、`semantic_complete=False` |
| `not_applicable` | 单表无 JOIN | 不影响原指标/查询语义 overall 判定 |

- 统一报告 `build_unified_sql_semantic_report` 把 JOIN 状态并入 `overall_status`：`failed > ambiguous > not_verified > passed > not_applicable`。
- 一个 JOIN 命中正确关系不会掩盖同一 SQL 中其他明确错误条件；存在明确错误时 `status=failed`，同时保留边界说明。

## 6. `validate_sql` 集成顺序

```text
validate_read_only_sql（只读安全 + EXPLAIN）
  → validate_references（Schema / 值 / 展示字段；不含 JOIN 字段集合检查）
  → parse_sql_structure（共享一次解析）
  → validate_join_relations（Actual vs Expected JOIN 关系）
      └─ failed → SQLJoinRelationError → 现有 correct_sql（repairable）
  → validate_metric_semantics（复用 parsed）
  → validate_query_semantics（复用 parsed）
  → build_unified_sql_semantic_report（JOIN + 指标 + 查询）
  → 既有路由/有限纠错
```

`SQLJoinRelationError` 继承 `SQLReferenceError`，由 `sql_error_handling.classify_sql_error` 归类为 `repairable`；现有重试上限、`correct_sql` 路由与只读安全前置校验均未改变。

## 7. 确定性测试结果

### 7.1 新增测试（`app/tests/test_sql_join_relation_validation_unit.py`）

覆盖 J01—J12：

| 编号 | 场景 | 预期/结果 |
| --- | --- | --- |
| J01 | 正确 JOIN | `passed` |
| J02 | F04 错误字段（`order_sn = product_id`） | `failed`，结构化 `JOIN_RELATION_MISMATCH` 与可信候选 |
| J03 | 别名、大小写、反引号 | `passed` |
| J04 | 等值左右互换、可信关系反向存储 | `passed` |
| J05 | LEFT JOIN | `passed` |
| J06 | 多表 JOIN | `passed` |
| J07 | 合法常量过滤/IN/BETWEEN/比较过滤 | `passed`，不误判为 JOIN 关系 |
| J08 | 正确关系 + 错误跨表条件 | `failed`，不被正确关系掩盖 |
| J09 | 无可信关系 | `not_verified`，不判 passed 也不判错误 |
| J10 | USING/NATURAL/OR/复杂表达式/CTE 派生/no ON/仅过滤 | `not_verified` 并记录边界 |
| J11 | 同一物理表多次 JOIN，一次错误一次正确 | `failed` |
| J12 | 单表无 JOIN | `not_applicable` |

额外覆盖：多候选预期关系全部返回与 warning、`SQLValidationService` 封装、错误分类 `repairable`、`validate_sql` 集成状态字段与报告、正确 SQL 通过、`not_verified` 不触发纠错但报告不伪报 passed、Graph 路由（F04 → `correct_sql` → 重新校验通过 → `execute_sql`）、`validate_references` 不再误判 JOIN、`correct_sql` Prompt 包含结构化 JOIN 错误。

运行结果：

```text
python -m unittest app.tests.test_sql_join_relation_validation_unit
Ran 20 tests ... OK
```

### 7.2 相关回归结果

```text
python -m unittest \
  app.tests.test_sql_join_relation_validation_unit \
  app.tests.test_query_semantic_validation_v2_unit \
  app.tests.test_metric_semantic_v2_unit \
  app.tests.test_sql_error_recovery \
  app.tests.test_sql_read_only_safety \
  app.tests.test_anomaly_sql_scope
Ran 119 tests in 0.641s
OK
```

```text
python -m unittest \
  app.tests.test_schema_linking_v2_unit \
  app.tests.test_open_enum_query \
  app.tests.test_anomaly_metric_extraction
Ran 19 tests in 0.372s
OK
```

静态检查：

```text
compileall: OK
git diff --check: OK
```

说明：`app/tests/test_sql_fault_injection_module.py` 在 `/opt/anaconda3/envs/data-agent` 环境中因缺少 `pytest` 无法收集；`app/tests/test_value_grounding_unit.py` 存在历史导入错误（`build_analysis_strategy` 不存在），与本轮改动无关。本轮未调用真实模型 API，未执行真实评测。

## 8. 实际/期望关系示例与校验记录

F04 确定性校验实测记录（节选）：

```json
{
  "status": "failed",
  "errors": [
    {
      "error_type": "JOIN_RELATION_MISMATCH",
      "status": "failed",
      "repairable": true,
      "reason": "SQL实际使用的JOIN关系与已确认的表关联关系不一致",
      "message": "SQL实际使用的JOIN关系与已确认的表关联关系不一致",
      "actual_relation": {
        "source_table": "fact_order_detail",
        "source_column": "order_sn",
        "target_table": "dim_product",
        "target_column": "product_id",
        "operator": "="
      },
      "expected_relations": [
        {
          "source_table": "fact_order_detail",
          "source_column": "product_id",
          "target_table": "dim_product",
          "target_column": "product_id",
          "operator": "=",
          "cardinality": "MANY_TO_ONE"
        }
      ],
      "join_type": "JOIN",
      "block_index": 0,
      "join_index": 0,
      "on_condition": "fod.order_sn = dp.product_id"
    }
  ]
}
```

该记录经 `SQLJoinRelationError` 转为可修复错误；`correct_sql` Prompt 接收 `actual_relation` 与 `expected_relations` 后，能够定向修正为 `fod.product_id = dp.product_id`，而不需要向 Prompt 注入全量 `table_relations`。

## 9. 真实模型定向回归计划（待确认，不自动执行）

回归范围仅限 **F04、F05、C02、C03**：

- F04：JOIN 关系错误，验证被新校验检出、触发纠错并恢复金标结果；
- F05：JOIN 重复累计，验证原有指标/查询语义校验与纠错链路不回归；
- C02：正常多表 JOIN 对照，验证不被误拦截；
- C03：正常复杂指标对照，验证不被误拦截。

建议命令（用户确认后执行；串行、默认配置、不扩大为全量 12 案例，也不启动正式全量金标评测）：

```bash
/opt/anaconda3/envs/data-agent/bin/python \
  app/evaluation/gold_v3/sql_correction_fault_runner.py \
  --run-id join_relation_v2_directed_20261226_01 \
  --cases F04,F05,C02,C03
```

可选的无 LLM 预检（同样仅限上述 4 例）：

```bash
/opt/anaconda3/envs/data-agent/bin/python \
  app/evaluation/gold_v3/sql_correction_fault_runner.py \
  --run-id join_relation_v2_preflight_20261226_01 \
  --cases F04,F05,C02,C03 \
  --preflight-only
```

验收判定：F04 必须被检出（`error_detected=true`）、触发纠错并恢复金标结果；F05 恢复行为不回归；C02/C03 不触发纠错、不被 JOIN 校验误拦截。真实结果产出前，本报告不作为最终验收通过的证明。

## 10. 支持范围与能力边界

已支持并有确定性测试：

- 多表 JOIN、INNER/LEFT/RIGHT/FULL 等带 ON 的 JOIN 类型、多 JOIN 实例独立校验；
- 表别名、大小写、反引号、表名规范对齐、等值左右顺序互换；
- 顶层 `AND` 多条件；字段常量过滤、IN、BETWEEN、IS、LIKE 等不被误判成 JOIN 关系；
- 同一物理表多次 JOIN 不被其他正确实例掩盖；
- 同一表对多可信候选全部返回；单表返回 `not_applicable`。

明确不猜测、返回 `not_verified` 的边界：

- `USING (...)`、`NATURAL JOIN`、`CROSS JOIN`/无 ON；
- CTE/派生表字段与派生表 JOIN；
- ON 含 `OR`、子查询、复杂表达式、三段式限定列、无法解析字段；
- 非等值字段比较（`>`、`<`、`!=` 等列对列比较）；
- 实际表对在 `State.table_relations` 中无任何可信关系；
- JOIN 只有常量过滤条件，没有可确认的字段等值关系。

本轮未做：

- 未将指标契约 `required_relations` 与 Meta 关系简单合并；
- 未新增 LangGraph Node、未新增 LLM 校验节点/调用、未新增 SQL 解析框架；
- 未修改 Meta 数据库结构或数据、未修改 `State.table_relations` 产生逻辑、未硬编码业务表/字段；
- 未修改故障注入原始测试数据、未启动全量金标评测、未执行 git commit/push。
