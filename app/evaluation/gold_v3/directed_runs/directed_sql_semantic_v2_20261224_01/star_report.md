# STAR 总结：SQL Semantic Validation V2.0

## Situation
指标语义层已约束指标口径，但 SQL 仍可能偏离用户具体查询约束（时间年份、业务筛选、最终分组、排序方向、TopN 数量/作用域、多轮历史实体组合）。原 `validate_sql.py` 仅有只读/EXPLAIN/Schema 引用与指标语义校验，缺少用户查询契约与 SQL 实际结果语义的确定性比对，真实业务错误可能执行成功而未被发现。

## Task
在不新增 Graph Node、不新增固定 LLM/Embedding 调用、不修改 Query Rewrite V2 核心文件与原始金标资产的前提下，增量建设 Expected Contract、Actual Contract、语义归一化、Semantic Comparator，集成 validate_sql/Generate/Correct，完成离线标注测试与六例真实 Lean Graph 定向评测，并诚实披露未支持 SQL 与 not_verified 边界。

## Action
1. 复用现有 SQL 结构解析器新增共享 `ParsedSql`，确保指标/查询语义只解析一次。
2. 在 `add_context`（generate_sql 前）确定性构建 Expected Query Contract，区分 measure/group_by/filter/order_by/join_key，约束带来源/证据/明确性/歧义/required。
3. 实现 Actual Contract：仅遍历最终输出可达 CTE/派生块（排除未使用 CTE 条件），DNF 解析 AND/OR/NOT/IN/BETWEEN/元组 IN，血缘解析最终分组、时间边界、ORDER BY 别名与窗口 TopN。
4. 实现 Comparator：六类检查、等价归一化、OR 扩大范围拒绝、DATE/DATETIME 边界保守证明、额外稳定排序允许、分组/全局 TopN 作用域、实体组合交叉拒绝；输出结构化错误及 passed/failed/not_applicable/not_verified/ambiguous。
5. 集成 `validate_sql`：只读安全→语法/EXPLAIN→引用→共享解析→指标语义→查询语义→统一报告；failed 进入既有有限纠错；ambiguous 非修复安全失败；not_verified 显式保留不伪报通过。
6. Generate/Correct 注入紧凑契约与结构化错误，纠错期间契约只读；更新离线测试、显式标注基准与六例真实评测运行器/报告。

## Result
- 离线回归 148 测试通过；显式标注基准错误检出 20/20（100%）、正确 SQL 误拦截 0/10（0%）。
- 六例真实 Lean Graph：6/6 执行，5/6 查询语义 passed 且指标语义/独立参考对账一致；0 误拦截、0 纠错；v3_029 两轮继承 15 实体组合并执行正确，full_year 参考一致，但因 SQL 含 UNION ALL 被保守标 not_verified（明确未支持边界）。
- 工程指标：新增 Graph Node 0；LLM 调用无增加（15→15）；Token +28.8%（单轮 +570~1294，v3_029 多轮 +7835）；平均耗时 18206.8ms vs 上轮 19661.4ms。
- 结论：阶段验收通过（带已披露边界与业务复核项），后续补齐 UNION/集合操作解析、并列规则业务确认及 Token 精简。
