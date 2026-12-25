# Data-Agent 业务规则与约束

> 最后核对：2026-12-24。口径以 Meta 已发布定义与真实 DDL 为准；本文是稳定业务事实的集中说明。

## 1. 数仓业务域

当前 DW 为电商零售数仓（`dw`），6 张表：

| 表 | 粒度 | 主键/主要关联 | 关键字段 |
| --- | --- | --- | --- |
| `fact_order` | 一笔订单一行 | PK `order_sn`；FK `user_id`、`store_id`、`promo_id` | `pay_amount`、`order_status`、`pay_time` |
| `fact_order_detail` | 订单中一个商品一行 | PK `detail_id`；FK `order_sn`、`product_id` | `total_sales_amount`、`buy_quantity`、`gross_profit` |
| `dim_user` | 一位用户一行 | PK `user_id` | `user_level`、`province`、`city`、`gender`、`age` |
| `dim_product` | 一个商品一行 | PK `product_id` | `category_level1`、`category_level2`、`brand` |
| `dim_store` | 一个门店一行 | PK `store_id` | `region`、`city`、`channel_type`、`opened_date` |
| `dim_promotion` | 一个促销活动一行 | PK `promo_id` | `promo_type`、`discount_rate` |

业务边界与特殊数据见 `docs/数仓表关系图.md`；当前数据范围为 2025-01-01 至 2026-12-31（24 个自然月），2026-12-01 新增 4 家门店（S0117–S0120）。

## 2. 核心业务口径

### 2.1 已发布指标

**销售额 `sales_amount`**（Meta 已发布，version=5，支持多计算口径）
- 逻辑指标包含两个物理计算口径，保留 `metric_key=sales_amount` 以兼容异动分析等引用；默认口径 `default_implementation=order_level`。
- `order_level`（订单口径，默认）：`SUM(fact_order.pay_amount)`，粒度 `order`；适用于订单、渠道、促销、用户、门店/大区等订单维度分析，以及“订单总支付金额/购买过某商品的订单金额”等订单粒度问题。
- `product_level`（商品明细口径）：`SUM(fact_order_detail.total_sales_amount)`，粒度 `order_detail`；按商品、品牌、一级/二级类目分析时必须使用，也支持合法关联路径上的订单维度（如渠道、大区、会员等级、促销类型）。
- 两个口径共同约束：固定过滤 `fact_order.order_status = '已完成'`；时间字段 `fact_order.pay_time` 左闭右开；不得在 1:N JOIN 后直接对 `fact_order.pay_amount` 求和，也不得用其他事实表金额或非规范比例分摊替代注册公式。
- 旧指标无 `implementations` 时按原有单口径字段工作（例如 `order_count` 保持 `COUNT(DISTINCT fact_order.order_sn)`）。
- 拆解：`销售额 = 订单数量 × 平均支付订单金额`；`平均支付订单金额 = sales_amount / order_count`，是拆解内部因素 `avg_order_amount`，不是独立发布指标。

**订单数量 `order_count`**（Meta 已发布）
- 公式：`COUNT(DISTINCT fact_order.order_sn)`；固定过滤 `fact_order.order_status = '已完成'`；当前为旧单口径结构。

### 2.2 关键红线

1. 只统计已完成订单：待付款、已发货、已退款、已取消不计入。
2. 订单口径用 `fact_order.pay_amount`；商品/类目/品牌口径用 `fact_order_detail.total_sales_amount`，二者不可混用。
3. `fact_order` → `fact_order_detail` 为一对多；按明细维度统计时不得对订单金额求和（防重复累计）。
4. 时间过滤统一使用 `fact_order.pay_time`，采用左闭右开区间；`fact_order_detail` 无时间/状态字段。
5. 零分母（基期金额/订单数为 0 或 NULL）时比率返回 NULL，不得硬设为零。
6. 不得编造未发布指标、维度、枚举或公式；新增/修改指标必须走 Meta 治理。
7. 表关系基数由已确认的主键/唯一键/外键及业务元数据判定，支持 `ONE_TO_ONE`、`ONE_TO_MANY`、`MANY_TO_ONE`、`MANY_TO_MANY`、`UNKNOWN`；禁止仅凭字段名猜测，无法确认时保留 `UNKNOWN`。当前 5 条已发布关系均记录为 `MANY_TO_ONE`（反向为 `ONE_TO_MANY`）。
8. 指标口径存在歧义或无法确定兼容口径时安全失败并要求用户澄清，不得静默猜测；SQL 业务语义无法可靠验证时标记 `not_verified`，不得视为语义正确。

### 2.3 实际枚举值

- `order_status`：已完成、已发货、已退款、待付款、已取消
- `dim_store.region`：华东、华中、华北、华南、华西
- `dim_store.channel_type`：线上自营、线上商城、线下旗舰店、线下加盟店
- `dim_user.user_level`：普通会员、黄金会员、白金会员、钻石会员
- `dim_product.category_level1`：手机数码、家用电器、运动户外、服装服饰、食品饮料
- `dim_promotion.promo_type`：满减券、直降打折、无优惠、秒杀促销（“无优惠”为真实枚举）

## 3. SQL 生成与安全规则

1. 仅允许只读查询；`app/core/sql_safety.py` 做文本级只读校验，执行层有 MySQL 只读保护与 `EXPLAIN` 预检查。
2. 生成或纠错产生危险 SQL 一律终止，不进入执行。
3. SQL 引用校验：最终 SQL 必须使用候选 Schema 中的字段，并满足可读名称字段等业务校验；校验失败进入纠错闭环。
4. 纠错与校验共享累计 3 次失败上限（最多两次 LLM 纠错）；技术重试独立计数（临时连接错误/失效连接最多 3 次，回滚失败停止重试）。
5. 单节点数据库操作超时 15 秒（非整个请求预算）；慢查询不重复执行。
6. 校验/执行错误统一由 `app/service/sql_error_handling.py` 分类，最终向用户输出脱敏提示。
7. 当前安全不等于完整隔离：上线前仍需 AST 白名单、只读账号、超时、行数与数据权限限制。

## 4. Meta 治理规则

1. Schema 同步只写入可验证物理事实（表/字段/类型/主外键/Join 关系），不覆盖人工语义。
2. 字段业务语义采用“模型生成候选 → 人工审核 → 发布回 `column_info`”，草稿存 `column_semantic_draft`。
3. 指标由业务人员提交，系统做技术校验后发布；不引入人工审批环节。
4. 金标 SQL 录入需只读安全检查与 `EXPLAIN` 校验，通过后写入 Qdrant；底表由后端从 SQL 自动识别。
5. `golden_sql` 与 Qdrant SQL 示例在正式评测前必须隔离，防止评测题泄漏进检索上下文（2026-12-23 已清理为 0）。

## 5. 智能问数行为规则

- 四路召回并行；`merge_retrieved_info` 聚合证据并调用确定性 Metric Resolver 选定计算口径、补齐必需表/字段，再由共享 `build_schema_context` 完成表关系解析与动态 Schema 压缩。
- 指标筛选与口径选择在 `merge_retrieved_info` / `app/core/meta/metric_resolver.py` 中确定性完成，不新增 LLM 节点。
- `generate_sql` 与 `correct_sql` 使用同一 `resolved_metrics` 契约，只提供选定公式与约束，不得在纠错中自行切换口径。
- `validate_sql` 在现有引用校验后执行 SQL 业务语义校验（AST 风格结构化解析，非正则字段包含判断），语义错误进入既有有限纠错链路；无法可靠解析或存在 `UNKNOWN` 基数时显式 `not_verified`。
- 用户查询语义校验（SQL Semantic Validation V2.0）：在生成 SQL 前由现有前置节点确定性形成 Expected Query Contract，只记录用户明确表达（或结构化多轮引用）的时间/筛选/分组/排序/TopN/引用实体约束，不把向量召回字段当分组、不伪造未要求的约束、未匹配已发布指标仍保留时间/筛选契约。Actual Contract 只分析实际执行的可达查询（不将未使用 CTE 或 OR 扩大范围视为满足）。语义比对遵循：
  - 时间：业务默认左闭右开；按字段 DATE/DATETIME 类型归一化边界，无法证明时 `not_verified`；多周期/同比环比若无明确单一区间保持 `ambiguous`/`not_verified`。
  - 筛选：同值 `=` 与单值 `IN` 等价、`AND` 顺序无关、大小写/别名规范化；OR 分支不得扩大或丢失必需约束；缺失必选条件为 `REQUIRED_FILTER_MISSING`，用户未要求的额外维度限制为 `UNEXPECTED_FILTER_RESTRICTION`。
  - 分组：以最终结果的真实分组粒度和时桶为准，允许中间 CTE 预聚合有更细粒度；额外/缺失分组均不通过。
  - 排序与 TopN：按真实输出顺序/方向比对（别名解析到真实聚合表达式）；TopN 区分全局与分组作用域，未发布的并列规则不强行强制具体排名函数，记录边界说明。
  - 多轮引用实体：按上一轮真实结构化 `referenced_entities` 的组合精确校验，支持等价 OR/元组 IN；不得用独立 IN 交叉扩大或遗漏组合。
  - 状态：指标语义与查询语义分别记录 `passed/failed/not_applicable/not_verified/ambiguous`；`not_verified`/`ambiguous` 不得冒充语义通过；`failed` 进入既有有限纠错，`ambiguous` 为非修复安全失败，只读安全拒绝不可被纠错绕过；纠错期间 Expected Contract 只读不变。
- 多轮问题由 Orchestrator 的 `rewrite_question` 改写；会话上下文需保留时间范围、指标、筛选等继承语义。SQL Semantic Validation V2.0 不修改 Query Rewrite V2 核心，兼容其 `referenced_entities`/`referenced_turn_id`。
- 结果展示：结构化 BI 报告 + 图表 + 洞察 + 追问建议；展示数据必须来自真实 SQL 结果，不得编造。

## 6. 异动归因行为规则

1. 当前 Skill 面向已发布销售额指标的相邻完整月份下降分析，支持总体及地区/渠道等合法筛选。
2. 必须先通过 Change Inspection（变化核实 Ready），才能进入归因/拆解/诊断。
3. 只允许受控 Action：维度归因、指标拆解、受预算约束的成员范围补查；模型不得自由生成 SQL 或公式。
4. 证据强制校验：维度结果与父基准两期对账；拆解核对 request_id、指标、周期、筛选并按原值重算。
5. 预算约束：Skill 总 SQL 预算（当前 96）、共享 Action 预算、时间超时；耗尽时输出 `budget_exhausted` 与 `partial`，不声称全部分析完成。
6. 贡献为统计分摊，不是业务因果；不同视角或父子范围的贡献不得相加。
7. 业务诊断（原 BusinessDiagnosisAgent）已并入主 Agent 的 `diagnosis_support/`，不再有独立 Graph。

## 7. 评测与数据规则

1. 评测正式结论以**真实运行产物**为准，历史聊天进度不得当作当前状态。
2. V1.0 金标 20 条全部 `VALIDATED`，但 `review_status` 全部 `PENDING`；未经人工审核不得标记 APPROVED。
3. V2.0 阶段一仅为候选问题；在正式金标 SQL/标准结果与人工审核完成前，不输出 Execution Accuracy。
4. 基线运行前需确认环境污染检查（golden_sql=0、Qdrant sql_examples=0）并记录 Git commit、模型、并发、数据版本。
5. 业务歧义用例标记 `REVIEW_REQUIRED`，不自动判分。

## 8. 安全与权限规则

1. MCP 默认拒绝：未在 `conf/mcp_permissions.yaml` 配置的工具或未授权 Agent 一律拒绝；工具发现≠授权。
2. 权限等级：L1 只读允许；L2 受限写入（需路径归属、大小、累计写入限制）；L3 高风险操作 V1.0 返回 `APPROVAL_REQUIRED`，不执行。
3. 工作区隔离：仅允许 `workspace/{input,output,temp}`，禁止 `..` 与符号链接逃逸、敏感文件访问；temp 按任务隔离。
4. 凭证与 API Key 仅保存在本地 `.env` 或受控环境变量，禁止写入日志、文档、代码或提交。
