# SQL Semantic Validation V2.0 研发实现说明

## 1. 目标与边界
将自然语言查询意图转为确定性 Expected Query Contract，与 SQL 解析得到的 Actual Query Contract 逐项比较，补齐原有指标语义校验未覆盖的“用户查询约束”偏离。不新增 Graph Node、不新增固定 LLM/Embedding 调用、不建设通用 SQL 编译器和完整等价性证明、不硬编码评测 Case、不修改 Query Rewrite V2 核心文件、不修改原始金标资产。

## 2. 核心模块
- `app/core/query_semantics/query_contract.py`：Expected Contract 构建（时间/筛选/分组/排序/TopN/引用实体/歧义与边界），`prompt_query_contract` 输出紧凑 Prompt 视图；从 `add_context` 在 `generate_sql` 前确定性形成。
- `app/core/query_semantics/actual_contract.py`：复用 SQL Semantic Validator 的 Tokenizer/结构解析器，仅遍历最终输出可达查询块，提取物理字段归属、聚合、最终输出粒度（穿透 CTE/派生表血缘）、DNF 布尔谓词、时间边界、ORDER BY 别名解析、LIMIT、窗口 TopN 与元组 IN。
- `app/core/query_semantics/semantic_comparator.py`：六类校验（时间、筛选、分组、排序、TopN、引用实体），支持等价归一化、OR 扩大范围、无关 CTE 排除、date/datetime 边界区分、额外稳定排序允许、分组/全局 TopN 作用域、实体组合交叉检测；结构化错误包含 error_type/expected/actual/field/repairable/status。
- `app/service/sql_semantic_validator.py`：新增 `ParsedSql`/`parse_sql_structure`、LIMIT/OFFSET 字段、支持共享解析入参。
- `app/service/sql_validation_service.py`：新增共享解析入口、`validate_query_semantics` 与统一报告 `build_unified_sql_semantic_report`。
- `app/agent/data_agent/nodes/add_context.py`：生成 `query_contract`（不新增节点）。
- `app/agent/data_agent/nodes/validate_sql.py`：顺序只读安全→EXPLAIN→引用校验→共享解析→指标语义→查询语义→统一报告；failed 进入既有 correct_sql；ambiguous 抛 `QuerySemanticAmbiguityError` 非修复安全失败；not_verified 保留状态不伪报通过。
- `app/agent/data_agent/nodes/generate_sql.py` / `correct_sql.py` + prompts：注入紧凑契约与结构化错误；纠错期间契约只读不变；保留既有重试机制（retry_count<3）。
- `app/service/sql_error_handling.py` / `translate_error.py`：新增 `QuerySemanticAmbiguityError` 非修复分类与用户提示。
- `app/agent/data_agent/state.py`：新增 NotRequired 字段，保持旧状态兼容。
- 测试：`app/tests/test_query_semantic_validation_v2_unit.py`（42 单个/集成测试含新增离线用例），显式标注基准 `app/evaluation/gold_v3/sql_semantic_benchmark_cases.py`。

## 3. 状态与路由语义
- `passed`：约束已验证；`not_applicable`：无该约束不影响其他校验；`failed`：可修复错误进入 correct_sql 并完整重校验；`not_verified`：保守边界，显式写入 validation/report，禁止报告为完整语义通过；`ambiguous`：安全失败/提示澄清，不进入反复纠错；只读安全错误永远优先且不可通过纠错绕过。

## 4. 规范/等价处理
- 表别名/大小写/字段限定统一；单值 IN 与 = 等价；AND 顺序无关；ORDER BY 别名解析到真实聚合/字段；额外稳定次级排序允许；前导额外排序改变主顺序拒绝。
- 时间统一左闭右开；BETWEEN/<= 仅按列 DATE/DATETIME 类型和包含关系证明，无法证明时 not_verified；多周期/同比环比保守 not_verified。
- 最终分组基于最终输出粒度（外层 GROUP BY 或 CTE 血缘推导最终维度/时间桶），中间预聚合额外分组不误判；未使用 CTE/无关子查询条件不计入最终数据集。
- TopN 支持 LIMIT 全局与 ROW_NUMBER/RANK/DENSE_RANK + rank 过滤的全局/分组作用域，分区必须匹配；并列规则未指定不强制单一函数，只记录边界。
- 引用实体按组合集合校验，支持 OR 分支与元组 IN，拒绝独立 IN 交叉扩大和缺组合；历史排名描述在原始问题未要求重排时不强制本轮 TopN。

## 5. 本次真实六例评测结论
6/6 EXECUTED；5/6 查询语义 passed 且业务独立参考一致；v3_029 两轮执行且 15 实体组合继承正确、full_year 参考一致，但 SQL 含 UNION ALL 导致解析不支持而 not_verified；真实误拦截 0，纠错触发 0；离线标注集错误检出 20/20，正确集误拦截 0/10；LLM 调用无增加，Token 总 +28.8%（单轮 +570~1294，v3_029 多轮 +7835）。

## 6. 当前局限
- UNION/INTERSECT/EXCEPT、递归 CTE、部分深层窗口/子查询表达式不支持完整验证（保守 not_verified）；复杂多周期/同比环比只做保守边界；TopN 并列规则待业务发布；复杂布尔无法证明等价时返回 not_verified/ambiguous。
