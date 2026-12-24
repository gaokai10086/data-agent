# Data-Agent 高难度金标评测集 V2.0 —— 阶段一：候选问题设计与方案确认

> 状态：**阶段一产出，待人工确认；尚未进入阶段二，未生成 V2.0 正式金标 JSONL/CSV，未编写参考 SQL，未修改 V1.0。**

## 1. 前置检查结论

### 1.1 DW 表结构与业务语义（以现有数据库/快照核对）

- 数据库：`dw`；快照：`dw-retail-v2 / seed=20261203`，`pay_time` 范围 2025-01-01 09:02:09 至 2026-12-31 21:58:30，共 24 个自然月，无缺失月份。
- 行数：`fact_order` 426,758；`fact_order_detail` 695,373；`dim_user` 3,000；`dim_product` 240；`dim_store` 120；`dim_promotion` 8。
- 表/粒度/主外键：

| 表 | 粒度 | 主键 | 外键/主要关联 | 关键字段 |
| --- | --- | --- | --- | --- |
| `fact_order` | 一笔订单一行 | `order_sn` | `user_id→dim_user`、`store_id→dim_store`、`promo_id→dim_promotion` | `pay_amount`、`order_status`、`pay_time` |
| `fact_order_detail` | 订单中的一个商品一行 | `detail_id` | `order_sn→fact_order`、`product_id→dim_product` | `total_sales_amount`、`buy_quantity`、`gross_profit` |
| `dim_user` | 一位用户一行 | `user_id` | 被 `fact_order.user_id` 引用 | `user_level`、`province`、`city`、`gender`、`age` |
| `dim_product` | 一个商品一行 | `product_id` | 被 `fact_order_detail.product_id` 引用 | `category_level1`、`category_level2`、`brand` |
| `dim_store` | 一个门店一行 | `store_id` | 被 `fact_order.store_id` 引用 | `channel_type`、`region`、`city`、`opened_date` |
| `dim_promotion` | 一个促销活动一行 | `promo_id` | 被 `fact_order.promo_id` 引用 | `promo_type`、`discount_rate` |

- 索引（`data_rebuild/sql/schema.sql`）：`dim_user(city,user_level)`、`dim_product(category_level1,brand)`、`fact_order(user_id,pay_time)`、`fact_order(order_status,pay_time)`、`fact_order_detail(product_id,total_sales_amount)`。
- 关键粒度约束：`fact_order`→`fact_order_detail` 为一对多；订单销售额用 `SUM(fact_order.pay_amount)`，商品销售额用 `SUM(fact_order_detail.total_sales_amount)`，不可混用/重复累计。

### 1.2 已发布指标口径与 Meta 版本

- `sales_amount` 销售额：`SUM(fact_order.pay_amount)`，固定过滤 `order_status='已完成'`，时间字段 `pay_time`；Meta 版本 **v4 / published**。
- `order_count` 订单数量：`COUNT(DISTINCT fact_order.order_sn)`，固定过滤 `order_status='已完成'`；Meta 版本 **v1 / published**。
- 平均订单金额（V1.0 已确认为派生口径）= 销售额 ÷ 订单数量；派生指标在 V2.0 中仅作为题内派生计算，不修改生产指标。
- 数据版本依据：V1.0 线上 MySQL 只读复核文件 `app/evaluation/gold_v1/live_mysql_verification_20261223_111808.json`（2026-12-23，20/20 VALIDATED）。

### 1.3 实际枚举值与分布

- `fact_order.order_status`：已完成、已发货、已退款、待付款、已取消。
- `dim_store.region`：华东、华中、华北、华南、华西（各 24 家门店）；`dim_store.channel_type`：线上自营、线上商城、线下旗舰店、线下加盟店。
- `dim_user.user_level`：普通会员、黄金会员、白金会员、钻石会员。
- `dim_product.category_level1`：手机数码、家用电器、运动户外、服装服饰、食品饮料；品牌 27 个。
- `dim_promotion.promo_type`：满减券、直降打折、无优惠、秒杀促销（“无优惠”为真实枚举）。
- 2026-12-01 南昌新开 4 家门店（`S0117`-`S0120`），2025-12 无经营数据；2026-12 新店为连续月份/缺失基期等边界提供真实数据。

### 1.4 V1.0 现状与不足核对

- V1.0 位于 `app/evaluation/gold_v1/`，20 条样本，全部 `VALIDATED`、`PENDING`（未人工审核），双路径 + MySQL 实库复核通过；**本次不修改、不覆盖、不删除 V1.0**。
- V1.0 SQL 能力统计（按 V1.0 `case_specs.py` 核对）：窗口函数仅 1 条 `ROW_NUMBER`（`gold_v1_016`）；三表关联仅 1 条（`gold_v1_008`），无四表及以上；无 `LAG`、`SUM() OVER`、`AVG() OVER`、`ROWS BETWEEN`、累计贡献率、连续下降/复购率等派生计算。与任务描述一致。
- V1.0 对账规则（V2.0 沿用）：浮点绝对误差 ≤ 0.01、金额 round 2、计数整数精确、`null_equals_zero=false`、按 `comparison_config` 决定行序敏感性。

### 1.5 当前 Graph / 历史问题改写 / SQL 生成实现（只读确认，不改动）

- 应用层 Orchestrator 含 `rewrite_question` 节点处理多轮历史问题改写；Data Agent 子图包含 `extract_keywords`、`column_recall`、`value_recall`、`metric_recall`、`example_recall`、`resolve_table_relations`、`filter_table_info`、`add_context`、`generate_sql`、`validate_sql`、`correct_sql`、`execute_sql`、`result_analysis` 等节点。
- V2.0 的高难度多轮用例用于检验现有改写/继承能力；本阶段不修改任何生产 Graph、Prompt、召回数据源或指标口径。

## 2. 20 条候选测试问题清单（完整）

### 2.1 总览

| 用例编号 | 测试类别 | 难度 | 用户问题 | 数据表数 | 核心能力 |
| --- | --- | --- | --- | ---: | --- |
| v2_001 | 窗口函数专项 | L3 | 2025年每个自然月销售额排名前三的大区分别是哪些？销售额相同的并列同名次。 | 2 | CTE、DENSE_RANK() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_002 | 窗口函数专项 | L2 | 2026年每个自然月的销售额以及截至当月的年度累计销售额分别是多少？ | 1 | CTE、SUM() OVER()、窗口 ORDER BY、ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW |
| v2_003 | 窗口函数专项 | L3 | 2026年各自然月销售额的近三个月移动平均值是多少？不足三个月的月份按已有月份计算（不把缺失月份补零）。 | 1 | CTE、AVG() OVER()、窗口 ORDER BY、ROWS BETWEEN 2 PRECEDING AND CURRENT ROW |
| v2_004 | 窗口函数专项 | L3 | 2026年各大区每个自然月的销售额及环比增长率分别是多少？没有上一个月基期的月份环比增长率返回 NULL。 | 2 | CTE、LAG() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_005 | 窗口函数专项 | L3 | 2025年销售额排名前10的门店及其累计销售额贡献率分别是多少？销售额相同时按门店名称升序排列。 | 2 | CTE、ROW_NUMBER() OVER()、SUM() OVER()、窗口 ORDER BY |
| v2_006 | 多表关联专项 | L2 | 2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。 | 3 | 三表 JOIN、多维 GROUP BY、SUM |
| v2_007 | 多表关联专项 | L2 | 2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。 | 3 | 三表 JOIN、多维 GROUP BY、SUM、COUNT(DISTINCT) |
| v2_008 | 多表关联专项 | L3 | 2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。 | 4 | 四表 JOIN、明细口径 SUM、防重复累计、多维粒度控制 |
| v2_009 | 多表关联专项 | L3 | 2026年各大区、各会员等级购买各一级商品类目的销售额分别是多少？请按大区、会员等级、销售额从高到低排列。 | 5 | 五表 JOIN、明细粒度聚合、防重复累计、三维 GROUP BY |
| v2_010 | 多表关联专项 | L4 | 2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。 | 6 | 六表 JOIN、明细口径 SUM、防重复累计、精确枚举过滤 |
| v2_011 | 复杂 CTE 与派生计算 | L3 | 2025年销售额排名前20%的门店贡献了多少销售额？占全部门店销售额的比例是多少？ | 2 | CTE、ROW_NUMBER() OVER()、SUM() OVER()、窗口 ORDER BY |
| v2_012 | 复杂 CTE 与派生计算 | L3 | 找出2026年出现过连续三个月（自然月）销售额持续下降的门店，请按门店名称升序返回去重门店名单。 | 2 | CTE、LAG() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_013 | 复杂 CTE 与派生计算 | L3 | 找出2026年销售额同比降幅大于订单量同比降幅的大区，并输出这些大区2025年和2026年的销售额、订单数量及同比变化率。 | 2 | CTE、多期条件聚合/年度对比、同比变化率、比较筛选 |
| v2_014 | 复杂 CTE 与派生计算 | L2 | 2025年购买过特步品牌的用户中，2026年再次购买特步品牌的比例（跨年复购率）是多少？请按会员等级分别给出。 | 4 | CTE、跨年集合匹配、COUNT(DISTINCT)、复购率派生指标 |
| v2_015 | 综合复杂业务查询 | L4 | 计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。 | 4 | CTE、DENSE_RANK() OVER()、SUM() OVER()、PARTITION BY |
| v2_016 | 综合复杂业务查询 | L3 | 计算2026年不同会员等级在各渠道类型中的销售额占比，并找出每个渠道类型中销售额排名第一的会员等级。 | 3 | CTE、SUM() OVER()、ROW_NUMBER() OVER()、PARTITION BY |
| v2_017 | 综合复杂业务查询 | L4 | 找出2026年各大区商品销售额同比降幅最大的一个一级类目，并计算该品类对所在大区商品销售额同比变化的贡献率。若多个类目同比变化金额相同，按类目名称升序取第一个。 | 4 | 多层 CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_018 | 综合复杂业务查询 | L4 | 分析2026年各促销类型下各一级商品类目的商品销售额、去重订单量及平均每单商品金额，并按销售额在每个促销类型内从高到低排名（销售额相同时按类目名称升序）。 | 4 | CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_019 | 高难度多轮追问 | L4 | 那这些类目相比2025年同期增长了多少？ | 4 | CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY |
| v2_020 | 高难度多轮追问 | L4 | 其中各门店销售额排名前三的商品类目分别是什么？ | 4 | CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY |

### 2.2 逐条详情

#### v2_001（窗口函数专项 / L3）

- **用户问题**：2025年每个自然月销售额排名前三的大区分别是哪些？销售额相同的并列同名次。
- **测试类别**：窗口函数专项
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、DENSE_RANK() OVER()、PARTITION BY、窗口 ORDER BY、分组内 Top N、并列排名
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：销售额=SUM(fact_order.pay_amount)，限定 order_status='已完成'、pay_time∈[2025-01-01, 2026-01-01)；按 DATE_FORMAT(pay_time,'%Y-%m') 与 dim_store.region 分组；每月内按销售额 DESC 使用 DENSE_RANK() 排名，取 rank_no<=3；输出 month、region、sales_amount、rank_no。
- **潜在边界问题**：月份左闭右开边界，排除 2024-12 与 2026-01；并列同名次（当前数据无并列，规则需保留）；只统计已完成订单；每月固定 5 个大区，共 36 行
- **难度划分依据**：需要先做月度×大区中间聚合，再做分区窗口排名并截断组内 Top N；涉及 2 表关联，达到 L3。
- **数据可行性初核**：按月度×大区排名取前三共 36 行；无并列。

#### v2_002（窗口函数专项 / L2）

- **用户问题**：2026年每个自然月的销售额以及截至当月的年度累计销售额分别是多少？
- **测试类别**：窗口函数专项
- **难度等级**：L2
- **预期 SQL 技术能力**：CTE、SUM() OVER()、窗口 ORDER BY、ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW、累计计算
- **涉及数据表**（1 张）：`fact_order`
- **JOIN 路径**：无（单表）
- **业务计算口径**：月度销售额=SUM(pay_amount) 限定已完成、pay_time∈[2026-01-01, 2027-01-01)；累计销售额=SUM(month_sales) OVER (ORDER BY month ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)；输出 month、sales_amount、cumulative_sales_amount，共 12 行。
- **潜在边界问题**：1 月累计值必须等于 1 月销售额；月份排序与年边界；窗口帧必须显式限定到当前行，不能使用默认 RANGE 造成重复累计；只统计已完成订单
- **难度划分依据**：单表但需要两层 CTE（月度聚合）加窗口累计，不是基础单表汇总；L2。
- **数据可行性初核**：2026 年 12 个自然月均存在，返回 12 行。

#### v2_003（窗口函数专项 / L3）

- **用户问题**：2026年各自然月销售额的近三个月移动平均值是多少？不足三个月的月份按已有月份计算（不把缺失月份补零）。
- **测试类别**：窗口函数专项
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、AVG() OVER()、窗口 ORDER BY、ROWS BETWEEN 2 PRECEDING AND CURRENT ROW、移动平均
- **涉及数据表**（1 张）：`fact_order`
- **JOIN 路径**：无（单表）
- **业务计算口径**：月度销售额=SUM(pay_amount) 限定已完成、2026 年；moving_avg_3m=AVG(month_sales) OVER (ORDER BY month ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)，四舍五入 2 位；1 月窗口为 1 个月、2 月为 2 个月，按实际已存在月份求均值、不补零；输出 month、sales_amount、moving_avg_3m，共 12 行。
- **潜在边界问题**：窗口不足三个月时的处理规则（按已有月份算）；窗口不得包含未来月份；月份缺失如何处理（当前 24 个月完整）；均值与四舍五入精度
- **难度划分依据**：需要理解窗口帧范围与不足窗口的业务处理，是窗口函数中最易错的移动平均场景；L3。
- **数据可行性初核**：2026 年 12 个月完整，返回 12 行。

#### v2_004（窗口函数专项 / L3）

- **用户问题**：2026年各大区每个自然月的销售额及环比增长率分别是多少？没有上一个月基期的月份环比增长率返回 NULL。
- **测试类别**：窗口函数专项
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、LAG() OVER()、PARTITION BY、窗口 ORDER BY、环比增长率、NULL/零分母保护
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：月度×大区销售额=SUM(pay_amount)，限定已完成、2026 年；prev_sales=LAG(sales_amount) OVER (PARTITION BY region ORDER BY month)；环比增长率=(sales_amount-prev_sales)/prev_sales×100，四舍五入 2 位；prev_sales 为 NULL 或 0 时返回 NULL；输出 region、month、sales_amount、prev_sales_amount、mom_growth_rate_pct，共 60 行。
- **潜在边界问题**：每个大区 1 月无基期，环比必须为 NULL 而非 0；PARTITION BY region 不能跨区取 LAG；prev_sales=0 的零分母保护；月份连续性与边界；只统计已完成订单
- **难度划分依据**：分区窗口取上一行 + 基期缺失/零分母规则 + 比率计算，涉及 2 表；L3。
- **数据可行性初核**：5 大区 ×12 月=60 行，1 月增长率为 NULL。

#### v2_005（窗口函数专项 / L3）

- **用户问题**：2025年销售额排名前10的门店及其累计销售额贡献率分别是多少？销售额相同时按门店名称升序排列。
- **测试类别**：窗口函数专项
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、ROW_NUMBER() OVER()、SUM() OVER()、窗口 ORDER BY、ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW、Top N、累计贡献率、并列兜底排序
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：门店销售额=SUM(pay_amount) 限定已完成、2025 年；rn=ROW_NUMBER() OVER (ORDER BY store_sales DESC, store_name ASC)；取 rn<=10；cumulative_sales_amount=SUM(store_sales) OVER (ORDER BY store_sales DESC, store_name ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)；cumulative_contribution_pct=累计销售额÷全部门店（120 家）销售额×100，四舍五入 2 位；输出 store_name、region、sales_amount、cumulative_sales_amount、cumulative_contribution_pct。
- **潜在边界问题**：并列时按门店名称升序；累计分母是全部 120 家门店销售额，不是 Top10 内部合计；累计贡献率不超过 100%，不足 100% 属正常；只统计已完成订单；2025 时间边界
- **难度划分依据**：ROW_NUMBER 截断 + 累计窗口 SUM + 占比分母控制；L3。
- **数据可行性初核**：返回 10 行；无并列。

#### v2_006（多表关联专项 / L2）

- **用户问题**：2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。
- **测试类别**：多表关联专项
- **难度等级**：L2
- **预期 SQL 技术能力**：三表 JOIN、多维 GROUP BY、SUM
- **涉及数据表**（3 张）：`fact_order`、`dim_store`、`dim_user`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.user_id = dim_user.user_id`
- **业务计算口径**：销售额=SUM(fact_order.pay_amount)，限定 order_status='已完成'、2025 年；按 dim_store.region、dim_user.user_level 分组；输出 region、user_level、sales_amount，按 region、user_level 升序，共 20 行。
- **潜在边界问题**：两个维度均为多对一关联，不会放大订单行；以订单粒度 SUM(pay_amount)，不得先关联明细表；会员等级取用户表当前属性；各大区×等级是否均有数据（当前 20 组合均存在）
- **难度划分依据**：三表关联 + 两个维度分组聚合；无窗口与多层计算，L2。
- **数据可行性初核**：5 大区 ×4 会员等级=20 行。

#### v2_007（多表关联专项 / L2）

- **用户问题**：2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。
- **测试类别**：多表关联专项
- **难度等级**：L2
- **预期 SQL 技术能力**：三表 JOIN、多维 GROUP BY、SUM、COUNT(DISTINCT)
- **涉及数据表**（3 张）：`fact_order`、`dim_store`、`dim_promotion`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.promo_id = dim_promotion.promo_id`
- **业务计算口径**：销售额=SUM(pay_amount)，订单数量=COUNT(DISTINCT order_sn)，限定已完成、2026 年；按 dim_store.channel_type、dim_promotion.promo_type 分组；promo_type 包含真实枚举“无优惠”；输出 4×4=16 行，按渠道类型、促销类型升序。
- **潜在边界问题**：COUNT(DISTINCT order_sn) 防明细/多对一关联重复计数；“无优惠”为真实枚举值，必须保留；维表对订单为多对一，不放大；2026 时间边界
- **难度划分依据**：三表关联 + 二维分组 + 去重指标，L2。
- **数据可行性初核**：4 渠道类型 ×4 促销类型=16 行。

#### v2_008（多表关联专项 / L3）

- **用户问题**：2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。
- **测试类别**：多表关联专项
- **难度等级**：L3
- **预期 SQL 技术能力**：四表 JOIN、明细口径 SUM、防重复累计、多维粒度控制
- **涉及数据表**（4 张）：`fact_order`、`fact_order_detail`、`dim_product`、`dim_store`
- **JOIN 路径**：`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`；`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：商品销售额=SUM(fact_order_detail.total_sales_amount)，限定 order_status='已完成'、pay_time∈[2025-01-01, 2026-01-01)、dim_store.region='华北'；按 dim_product.category_level1 分组；输出 category_level1、product_sales_amount，按销售额降序，共 5 行。
- **潜在边界问题**：订单与明细一对多，禁止对 fact_order.pay_amount 求和；订单状态/时间必须取自 fact_order；大区筛选来自 dim_store，不能按门店名称猜；5 个一级类目
- **难度划分依据**：四表关联 + 订单/明细粒度控制 + 区域过滤；L3。
- **数据可行性初核**：华北地区 5 个一级类目均有销售额，返回 5 行。

#### v2_009（多表关联专项 / L3）

- **用户问题**：2026年各大区、各会员等级购买各一级商品类目的销售额分别是多少？请按大区、会员等级、销售额从高到低排列。
- **测试类别**：多表关联专项
- **难度等级**：L3
- **预期 SQL 技术能力**：五表 JOIN、明细粒度聚合、防重复累计、三维 GROUP BY
- **涉及数据表**（5 张）：`fact_order`、`dim_store`、`dim_user`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.user_id = dim_user.user_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：商品销售额=SUM(fact_order_detail.total_sales_amount)，限定已完成、2026 年；按 region、user_level、category_level1 分组；输出 region、user_level、category_level1、product_sales_amount，按 region、user_level 升序、销售额降序，共 100 行。
- **潜在边界问题**：订单→明细为一对多，聚合粒度必须落在明细金额口径；三张维度表都通过多对一关联，不会放大；状态与时间过滤只能来自 fact_order；5×4×5=100 组合均有数据
- **难度划分依据**：五表真实关联 + 明细粒度 + 三维分组，L3。
- **数据可行性初核**：5×4×5=100 行。

#### v2_010（多表关联专项 / L4）

- **用户问题**：2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。
- **测试类别**：多表关联专项
- **难度等级**：L4
- **预期 SQL 技术能力**：六表 JOIN、明细口径 SUM、防重复累计、精确枚举过滤、三维 GROUP BY
- **涉及数据表**（6 张）：`fact_order`、`dim_store`、`dim_user`、`dim_promotion`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.user_id = dim_user.user_id`；`fact_order.promo_id = dim_promotion.promo_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：商品销售额=SUM(fact_order_detail.total_sales_amount)，限定 order_status='已完成'、2026 年、dim_user.user_level='钻石会员'；按 region、promo_type、category_level1 分组（促销类型含“无优惠”）；输出 region、promo_type、category_level1、product_sales_amount，共 100 行。
- **潜在边界问题**：六张表全部具有业务用途，不得添加无效 JOIN；订单→明细为一对多，必须使用明细金额口径；“钻石会员”精确枚举匹配；“无优惠”是否保留需业务确认；2026 年新开门店（2026-12）也包含在时间范围内
- **难度划分依据**：六表 Schema Linking + 明细粒度控制 + 精确枚举过滤 + 三维聚合，L4。
- **数据可行性初核**：5 大区 ×4 促销类型 ×5 类目共 100 行，均有数据。

#### v2_011（复杂 CTE 与派生计算 / L3）

- **用户问题**：2025年销售额排名前20%的门店贡献了多少销售额？占全部门店销售额的比例是多少？
- **测试类别**：复杂 CTE 与派生计算
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、ROW_NUMBER() OVER()、SUM() OVER()、窗口 ORDER BY、Top 20% 截断、贡献率/占比
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：全部门店 120 家，前 20%=24 家（120×20% 向上取整）；门店销售额=SUM(pay_amount)（已完成、2025）；rn=ROW_NUMBER() OVER (ORDER BY store_sales DESC, store_name ASC)；top20_sales_amount=SUM(CASE WHEN rn<=24 THEN store_sales END)；total_sales_amount=SUM(store_sales) OVER ()；contribution_pct=top20/total×100，四舍五入 2 位；输出 top20_store_count、top20_sales_amount、total_sales_amount、contribution_pct。
- **潜在边界问题**：前 20% 的取整规则与边界门店（第 24/25 名）；并列时排序兜底；分母是全部门店而非前 20% 自身；total=0 时占比返回 NULL；金额只统计已完成订单
- **难度划分依据**：CTE + 窗口排名 + Top 比例截断 + 贡献率派生计算；L3。
- **数据可行性初核**：前 24 家门店销售额 80,614,728.33 元，全部门店 355,449,200.23 元，贡献率约 22.68%（初步核对，非最终标准结果）。

#### v2_012（复杂 CTE 与派生计算 / L3）

- **用户问题**：找出2026年出现过连续三个月（自然月）销售额持续下降的门店，请按门店名称升序返回去重门店名单。
- **测试类别**：复杂 CTE 与派生计算
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、LAG() OVER()、PARTITION BY、窗口 ORDER BY、连续月份/连续下降判定
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：门店月度销售额=SUM(pay_amount)（已完成、2026 年）；对每家门店按月份排序，取 LAG(sales,1)、LAG(sales,2) 及 LAG(month,1)、LAG(month,2)；若存在窗口满足 curr<prev1<prev2 且三个月为连续自然月，则该门店入选；输出去重 store_id、store_name，按门店名称升序。
- **潜在边界问题**：1、2 月缺少前值不得参与判定；缺失月份必须断开连续（2026-12 新开 4 家门店只有 1 个月数据）；“下降”为严格小于，不能包含持平；2026 年时间边界；门店名称排序
- **难度划分依据**：需要两层 CTE + 两次 LAG + 分区连续序列判断；L3。
- **数据可行性初核**：初步核对约 99 家门店出现过连续 3 个月下降（165 个窗口），存在 2026-12 新店边界。

#### v2_013（复杂 CTE 与派生计算 / L3）

- **用户问题**：找出2026年销售额同比降幅大于订单量同比降幅的大区，并输出这些大区2025年和2026年的销售额、订单数量及同比变化率。
- **测试类别**：复杂 CTE 与派生计算
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、多期条件聚合/年度对比、同比变化率、比较筛选、零分母保护
- **涉及数据表**（2 张）：`fact_order`、`dim_store`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：按大区、年度聚合已完成订单：sales_2025、sales_2026、order_2025、order_2026（COUNT(DISTINCT order_sn)）；sales_yoy_pct=(sales_2026-sales_2025)/sales_2025×100，order_yoy_pct=(order_2026-order_2025)/order_2025×100；筛选条件 sales_yoy_pct < order_yoy_pct（负数下等价于销售额降幅大于订单量降幅）；输出 region、sales_2025、sales_2026、sales_yoy_pct、order_count_2025、order_count_2026、order_yoy_pct，按 sales_yoy_pct 升序。
- **潜在边界问题**：同比降幅比较的方向（负值大小比较容易写反）；基期金额/订单数若为 0 或 NULL 时同比返回 NULL 并排除；订单数必须 COUNT(DISTINCT order_sn)；年度窗口 [2025-01-01,2026-01-01)、[2026-01-01,2027-01-01)
- **难度划分依据**：年度对比需要条件聚合/自关联 CTE + 两指标同比计算 + 方向性筛选；L3。
- **数据可行性初核**：初步核对全区销售额、订单量同比均为负；满足“销售额降幅大于订单量降幅”的仅华中（-1.54% vs -1.49%）。原参考场景“销售额下降但订单量增长”在当前数据中无匹配大区，已调整问题表述。

#### v2_014（复杂 CTE 与派生计算 / L2）

- **用户问题**：2025年购买过特步品牌的用户中，2026年再次购买特步品牌的比例（跨年复购率）是多少？请按会员等级分别给出。
- **测试类别**：复杂 CTE 与派生计算
- **难度等级**：L2
- **预期 SQL 技术能力**：CTE、跨年集合匹配、COUNT(DISTINCT)、复购率派生指标、LEFT JOIN 防漏、分组统计
- **涉及数据表**（4 张）：`fact_order`、`fact_order_detail`、`dim_product`、`dim_user`
- **JOIN 路径**：`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`；`fact_order.user_id = dim_user.user_id`
- **业务计算口径**：分母：2025 年已完成订单中通过明细→dim_product 匹配 brand='特步' 的去重用户，按 dim_user.user_level 分组；分子：分母用户中在 2026 年已完成订单中再次购买特步品牌的去重用户；repeat_rate_pct=分子/分母×100，四舍五入 2 位；输出 user_level、buyer_count_2025、repeat_buyer_count_2026、repeat_rate_pct，共 4 行。
- **潜在边界问题**：跨年复购定义（2025 购买→2026 再次购买），不是同一年内多次购买；同一年多次购买不能重复计入分母/分子；品牌匹配必须走明细→商品维度，不能用订单表；会员等级取用户表当前属性；LEFT JOIN 保留未复购用户；当前数据全年用户活跃，同年内复购恒为 100%，因此采用跨年口径，需人工确认
- **难度划分依据**：四表关联 + CTE 集合匹配 + 去重计数 + 派生比率；无窗口，L2。
- **数据可行性初核**：按会员等级 4 行；特步跨年复购率约 98.6%-100%（初步核对，非最终标准结果）。

#### v2_015（综合复杂业务查询 / L4）

- **用户问题**：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- **测试类别**：综合复杂业务查询
- **难度等级**：L4
- **预期 SQL 技术能力**：CTE、DENSE_RANK() OVER()、SUM() OVER()、PARTITION BY、窗口 ORDER BY、分组内 Top N、占比计算、四表 JOIN、防重复累计
- **涉及数据表**（4 张）：`fact_order`、`dim_store`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：商品销售额=SUM(fact_order_detail.total_sales_amount)，限定已完成、2026 年；按 region、month、category_level1 聚合；rank_no=DENSE_RANK() OVER (PARTITION BY region, month ORDER BY category_sales DESC)；取 rank_no<=3；region_month_total=SUM(category_sales) OVER (PARTITION BY region, month)；sales_share_pct=category_sales/region_month_total×100；输出 region、month、category_level1、product_sales_amount、region_month_total_sales、sales_share_pct、rank_no，共 180 行。
- **潜在边界问题**：Top N 并列时 DENSE_RANK 可能返回超过 3 个类目；占比分母是“该大区当月全部商品销售额”，不是订单实付金额或全平台；订单→明细一对多防重复累计；月份边界与 12 月新开门店；2026 年跨 24 个月中的后 12 个月
- **难度划分依据**：四表关联 + 明细粒度 + 月度分区排名 + 窗口占比，多个高级能力组合；L4。
- **数据可行性初核**：5 大区 ×12 月 × 前 3 类目 = 180 行，无并列。

#### v2_016（综合复杂业务查询 / L3）

- **用户问题**：计算2026年不同会员等级在各渠道类型中的销售额占比，并找出每个渠道类型中销售额排名第一的会员等级。
- **测试类别**：综合复杂业务查询
- **难度等级**：L3
- **预期 SQL 技术能力**：CTE、SUM() OVER()、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY、占比计算、三表 JOIN
- **涉及数据表**（3 张）：`fact_order`、`dim_user`、`dim_store`
- **JOIN 路径**：`fact_order.user_id = dim_user.user_id`；`fact_order.store_id = dim_store.store_id`
- **业务计算口径**：按 channel_type、user_level 聚合 2026 年已完成订单销售额；sales_share_pct=sales_amount/SUM(sales_amount) OVER (PARTITION BY channel_type)×100（round 2）；rank_no=ROW_NUMBER() OVER (PARTITION BY channel_type ORDER BY sales_amount DESC, user_level ASC)；is_top1=CASE WHEN rank_no=1；输出 channel_type、user_level、sales_amount、sales_share_pct、rank_no、is_top1，共 16 行。
- **潜在边界问题**：并列第一时按 user_level 升序兜底；占比分母为该渠道全部会员等级销售额合计；会员等级/渠道均取真实维度表；无重复累计（订单粒度）
- **难度划分依据**：三表关联 + 分区窗口占比与排名 + Top1 标识；L3。
- **数据可行性初核**：4 渠道 ×4 会员等级=16 行，每个渠道第一名均为普通会员（初步核对）。

#### v2_017（综合复杂业务查询 / L4）

- **用户问题**：找出2026年各大区商品销售额同比降幅最大的一个一级类目，并计算该品类对所在大区商品销售额同比变化的贡献率。若多个类目同比变化金额相同，按类目名称升序取第一个。
- **测试类别**：综合复杂业务查询
- **难度等级**：L4
- **预期 SQL 技术能力**：多层 CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY、同比变化、贡献度计算、NULLIF 零分母、四表 JOIN、防重复累计
- **涉及数据表**（4 张）：`fact_order`、`dim_store`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：按 region、category_level1、年度（2025/2026）聚合商品销售额 SUM(detail.total_sales_amount)；透视得到每类目 s2025、s2026 及 yoy_change_amount=s2026-s2025；每个大区取 yoy_change_amount 最小（最负）的类目（并列按 category 升序，ROW_NUMBER=1）；region_yoy_change_amount=SUM(COALESCE(s2026,0)-COALESCE(s2025,0)) OVER (PARTITION BY region)；contribution_pct=yoy_change_amount/region_yoy_change_amount×100（分母 0/NULL 返回 NULL）；输出 region、category_level1、product_sales_2025、product_sales_2026、yoy_change_amount、region_yoy_change_amount、contribution_pct，共 5 行。
- **潜在边界问题**：负数比较：降幅最大是同比变化金额最小而非绝对值最大；分母（大区整体变化）为 0 时贡献率返回 NULL；某类目缺少某年度时按 0 处理；并列类目按名称升序；明细口径与 1:N 防重复累计
- **难度划分依据**：多层 CTE（年度聚合→透视→大区汇总→排名）+ 负值筛选 + 贡献度；L4。
- **数据可行性初核**：5 个大区均选手机数码，贡献率约 45%-65%（初步核对，非最终标准结果）。

#### v2_018（综合复杂业务查询 / L4）

- **用户问题**：分析2026年各促销类型下各一级商品类目的商品销售额、去重订单量及平均每单商品金额，并按销售额在每个促销类型内从高到低排名（销售额相同时按类目名称升序）。
- **测试类别**：综合复杂业务查询
- **难度等级**：L4
- **预期 SQL 技术能力**：CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY、分组内排名、COUNT(DISTINCT)、比值计算、四表 JOIN、防重复累计
- **涉及数据表**（4 张）：`fact_order`、`dim_promotion`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.promo_id = dim_promotion.promo_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：按 promo_type、category_level1 聚合 2026 年已完成订单：product_sales_amount=SUM(detail.total_sales_amount)，order_count=COUNT(DISTINCT order_sn)，avg_product_amount_per_order=product_sales_amount/order_count（round 2）；sales_rank_in_promo=ROW_NUMBER() OVER (PARTITION BY promo_type ORDER BY product_sales_amount DESC, category_level1 ASC)；输出 promo_type、category_level1、product_sales_amount、order_count、avg_product_amount_per_order、sales_rank_in_promo，共 20 行（4×5）。
- **潜在边界问题**：明细展开后 COUNT(DISTINCT order_sn) 防重复计数；平均每单商品金额=商品销售额/去重订单量，不是客单价、不是每件商品均价；“无优惠”是真实促销类型；并列按类目名称升序；20 行全量输出而非仅 TopN
- **难度划分依据**：四表关联 + 明细口径 + 去重订单 + 比值 + 分区排名；L4。
- **数据可行性初核**：4×5=20 行，无并列。

#### v2_019（高难度多轮追问 / L4）

- **用户问题**：那这些类目相比2025年同期增长了多少？
- **历史对话**：用户：2026年各大区销售额排名前三的商品类目分别是什么？ / 助手：已返回 2026 年各大区商品销售额排名前三的类目，共 15 个（大区，类目）组合。
- **测试类别**：高难度多轮追问
- **难度等级**：L4
- **预期 SQL 技术能力**：CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY、分组内 Top N、多轮上下文集合继承、同比计算、四表 JOIN、NULL 基期处理
- **涉及数据表**（4 张）：`fact_order`、`dim_store`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：上一轮结果集：每个大区 2026 年商品销售额（SUM(detail.total_sales_amount)）排名前 3 的类目，按销售额 DESC、类目名称 ASC 取 3，共 15 个 (region, category) 组合；本轮对每个继承组合计算 2025 年与 2026 年商品销售额、同比变化额=2026-2025、同比变化率=(2026-2025)/2025×100（基期 NULL/0 返回 NULL）；输出 region、category_level1、product_sales_2025、product_sales_2026、yoy_change_amount、yoy_growth_rate_pct，共 15 行。
- **潜在边界问题**：“这些类目”必须限定为上一轮 Top3 的 15 个 (region, category) 组合，不能退化为全部 5×5 类目；大区与类目的绑定关系要保留，不能只按类目全局关联；2025 基期缺失返回 NULL，不得按 0 计算增长率；上下轮均为商品销售额口径（非订单实付金额）；并列类目排序规则
- **难度划分依据**：多轮继承 + 分区排名 Top3 + 保集合范围同比计算 + 四表关联；L4。
- **数据可行性初核**：上一轮 5×3=15 个组合，2025 基期均存在；本轮 15 行。

#### v2_020（高难度多轮追问 / L4）

- **用户问题**：其中各门店销售额排名前三的商品类目分别是什么？
- **历史对话**：用户：2025年销售额最高的十家门店是哪些？ / 助手：已返回 2025 年销售额最高的 10 家门店（按销售额降序，门店名称升序兜底）。
- **测试类别**：高难度多轮追问
- **难度等级**：L4
- **预期 SQL 技术能力**：CTE、ROW_NUMBER() OVER()、PARTITION BY、窗口 ORDER BY、分组内 Top N、多轮上下文集合继承、四表 JOIN、明细口径
- **涉及数据表**（4 张）：`fact_order`、`dim_store`、`fact_order_detail`、`dim_product`
- **JOIN 路径**：`fact_order.store_id = dim_store.store_id`；`fact_order.order_sn = fact_order_detail.order_sn`；`fact_order_detail.product_id = dim_product.product_id`
- **业务计算口径**：上一轮结果集：2025 年门店订单销售额 SUM(fact_order.pay_amount) 排名前 10 的门店（销售额 DESC，门店名称 ASC，rn<=10）；本轮仅对这 10 家门店，2025 年商品销售额=SUM(detail.total_sales_amount) 按 category_level1 聚合，在每门店内按商品销售额 DESC、类目名称 ASC 取前 3（ROW_NUMBER<=3）；输出 store_name、category_level1、product_sales_amount、rank_no，共 30 行。
- **潜在边界问题**：只保留上一轮 10 家门店集合，不能对全部 120 家门店重新取 Top3；上一轮门店排名使用订单实付金额，本轮类目使用商品明细金额，两种口径不能混用；上下轮指标/聚合层级切换；并列类目按名称升序；2025 年时间范围继承
- **难度划分依据**：多轮集合继承 + 门店内分区 Top3 + 订单/明细口径切换 + 四表关联；L4。
- **数据可行性初核**：上一轮 10 家门店，本轮 10×3=30 行。

## 3. SQL 能力覆盖矩阵

### 3.1 逐用例能力矩阵（✓ 表示该用例计划覆盖）

| 能力 | 001 | 002 | 003 | 004 | 005 | 006 | 007 | 008 | 009 | 010 | 011 | 012 | 013 | 014 | 015 | 016 | 017 | 018 | 019 | 020 | 数量 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | ---: |
| 测试类别 | 窗口函数专项 | 窗口函数专项 | 窗口函数专项 | 窗口函数专项 | 窗口函数专项 | 多表关联专项 | 多表关联专项 | 多表关联专项 | 多表关联专项 | 多表关联专项 | 复杂 CTE 与派生计算 | 复杂 CTE 与派生计算 | 复杂 CTE 与派生计算 | 复杂 CTE 与派生计算 | 综合复杂业务查询 | 综合复杂业务查询 | 综合复杂业务查询 | 综合复杂业务查询 | 高难度多轮追问 | 高难度多轮追问 | - |
| 难度 | L3 | L2 | L3 | L3 | L3 | L2 | L2 | L3 | L3 | L4 | L3 | L3 | L3 | L2 | L4 | L3 | L4 | L4 | L4 | L4 | - |
| 关联表数 | 2 | 1 | 1 | 2 | 2 | 3 | 3 | 4 | 5 | 6 | 2 | 2 | 2 | 4 | 4 | 3 | 4 | 4 | 4 | 4 | - |
| ROW_NUMBER |  |  |  |  | ✓ |  |  |  |  |  | ✓ |  |  |  |  | ✓ | ✓ | ✓ | ✓ | ✓ | 7 |
| RANK/DENSE_RANK | ✓ |  |  |  |  |  |  |  |  |  |  |  |  |  | ✓ |  |  |  |  |  | 2 |
| SUM() OVER |  | ✓ |  |  | ✓ |  |  |  |  |  | ✓ |  |  |  | ✓ | ✓ |  |  |  |  | 5 |
| AVG() OVER |  |  | ✓ |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  | 1 |
| LAG() |  |  |  | ✓ |  |  |  |  |  |  |  | ✓ |  |  |  |  |  |  |  |  | 2 |
| PARTITION BY | ✓ |  |  | ✓ |  |  |  |  |  |  |  | ✓ |  |  | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 9 |
| 窗口 ORDER BY | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  | ✓ | ✓ |  |  | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 13 |
| ROWS BETWEEN |  | ✓ | ✓ |  | ✓ |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  | 3 |
| 分组内 Top N | ✓ |  |  |  | ✓ |  |  |  |  |  | ✓ |  |  |  | ✓ |  |  |  | ✓ | ✓ | 6 |
| 累计计算 |  | ✓ |  |  | ✓ |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  | 2 |
| 累计贡献率 |  |  |  |  | ✓ |  |  |  |  |  | ✓ |  |  |  |  |  |  |  |  |  | 2 |
| CTE | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 15 |
| 多层 CTE | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 15 |
| 三表 |  |  |  |  |  | ✓ | ✓ |  |  |  |  |  |  |  |  | ✓ |  |  |  |  | 3 |
| 四表 |  |  |  |  |  |  |  | ✓ |  |  |  |  |  | ✓ | ✓ |  | ✓ | ✓ | ✓ | ✓ | 7 |
| 五表 |  |  |  |  |  |  |  |  | ✓ |  |  |  |  |  |  |  |  |  |  |  | 1 |
| 六表 |  |  |  |  |  |  |  |  |  | ✓ |  |  |  |  |  |  |  |  |  |  | 1 |
| 防重复累计 |  |  |  |  |  |  |  | ✓ | ✓ | ✓ |  |  |  |  | ✓ |  | ✓ | ✓ | ✓ | ✓ | 8 |
| COUNT(DISTINCT) |  |  |  |  |  |  | ✓ |  |  |  |  |  | ✓ | ✓ |  |  |  | ✓ |  |  | 4 |
| 占比 |  |  |  |  | ✓ |  |  |  |  |  | ✓ |  |  | ✓ | ✓ | ✓ | ✓ |  |  |  | 6 |
| 同比 |  |  |  |  |  |  |  |  |  |  |  |  | ✓ |  |  |  | ✓ |  | ✓ |  | 3 |
| 环比 |  |  |  | ✓ |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  | 1 |
| 并列规则 | ✓ |  |  |  | ✓ |  |  |  |  |  | ✓ |  |  |  | ✓ | ✓ | ✓ | ✓ |  | ✓ | 8 |
| NULL/零分母 |  |  |  | ✓ |  |  |  |  |  |  |  |  | ✓ |  |  |  | ✓ |  | ✓ |  | 4 |
| 多轮上下文 |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  | ✓ | ✓ | 2 |

### 3.2 数量与约束核对

**类别分布**：

| 测试类别 | 要求数量 | 实际数量 |
| --- | ---: | ---: |
| 窗口函数专项 | 5 | 5 |
| 多表关联专项 | 5 | 5 |
| 复杂 CTE 与派生计算 | 4 | 4 |
| 综合复杂业务查询 | 4 | 4 |
| 高难度多轮追问 | 2 | 2 |
| **合计** | 20 | 20 |

**难度分布**：

| 难度 | 要求数量 | 实际数量 |
| --- | ---: | ---: |
| L2 | 4 | 4 |
| L3 | 10 | 10 |
| L4 | 6 | 6 |
| **合计** | 20 | 20 |

**关联表数量分布（按不同业务表去重计数）**：

| 维度 | 关联表数 | 数量 | 任务要求 | 是否满足 |
| --- | ---: | ---: | --- | --- |
| 单表 | 1 | 2 | — | — |
| 两表 | 2 | 6 | — | — |
| 三表（不含四表及以上） | 3 张 | 3 | 不少于 2 条 | 满足 |
| 四表 | 4 张 | 7 | 不少于 3 条 | 满足 |
| 五表 | 5 张 | 1 | 不少于 1 条 | 满足 |
| 六表 | 6 张 | 1 | 不少于 1 条 | 满足 |

六表说明：仅 `v2_010` 使用全部 6 张表；六张表均有业务用途（订单、门店、用户、促销、明细、商品），不存在无效 JOIN。

**重点窗口函数覆盖统计**：

| 窗口能力 | 覆盖用例数 | 涉及用例 |
| --- | ---: | --- |
| ROW_NUMBER | 7 | v2_005, v2_011, v2_016, v2_017, v2_018, v2_019, v2_020 |
| RANK/DENSE_RANK | 2 | v2_001, v2_015 |
| SUM() OVER | 5 | v2_002, v2_005, v2_011, v2_015, v2_016 |
| AVG() OVER | 1 | v2_003 |
| LAG() | 2 | v2_004, v2_012 |
| PARTITION BY | 9 | v2_001, v2_004, v2_012, v2_015, v2_016, v2_017, v2_018, v2_019, v2_020 |
| 窗口 ORDER BY | 13 | v2_001, v2_002, v2_003, v2_004, v2_005, v2_011, v2_012, v2_015, v2_016, v2_017, v2_018, v2_019, v2_020 |
| ROWS BETWEEN | 3 | v2_002, v2_003, v2_005 |
| 分组内 Top N | 6 | v2_001, v2_005, v2_011, v2_015, v2_019, v2_020 |
| 累计计算 | 2 | v2_002, v2_005 |
| 累计贡献率 | 2 | v2_005, v2_011 |

**CTE 使用**：20 条中 15 条计划使用 CTE；其中多层 CTE（两个及以上 CTE / 嵌套派生表）15 条（`v2_001`-`v2_005`、`v2_011`-`v2_020`）。计算层级分布：单层中间聚合 → 分组窗口/排名 → 外层筛选或占比/同比派生（3 层为主）；`v2_017` 为 4 层（年度聚合→年度透视→大区变化汇总→分区排名）。

## 4. 初步数据可行性核对（仅用于验证问题可回答，不是最终金标结果）

以下结果来自 `data_rebuild/artifacts/dataset_v2` 的离线 SQLite 临时核对（与线上 DW 的 V1.0 复核结果一致），仅用于证明问题在当前真实数据上有意义；阶段二将用固定快照 + 独立路径 + 线上 MySQL 重新验证。

| 用例 | 初步结果形态 |
| --- | --- |
| v2_001 | 按月度×大区排名取前三共 36 行；无并列。 |
| v2_002 | 2026 年 12 个自然月均存在，返回 12 行。 |
| v2_003 | 2026 年 12 个月完整，返回 12 行。 |
| v2_004 | 5 大区 ×12 月=60 行，1 月增长率为 NULL。 |
| v2_005 | 返回 10 行；无并列。 |
| v2_006 | 5 大区 ×4 会员等级=20 行。 |
| v2_007 | 4 渠道类型 ×4 促销类型=16 行。 |
| v2_008 | 华北地区 5 个一级类目均有销售额，返回 5 行。 |
| v2_009 | 5×4×5=100 行。 |
| v2_010 | 5 大区 ×4 促销类型 ×5 类目共 100 行，均有数据。 |
| v2_011 | 前 24 家门店销售额 80,614,728.33 元，全部门店 355,449,200.23 元，贡献率约 22.68%（初步核对，非最终标准结果）。 |
| v2_012 | 初步核对约 99 家门店出现过连续 3 个月下降（165 个窗口），存在 2026-12 新店边界。 |
| v2_013 | 初步核对全区销售额、订单量同比均为负；满足“销售额降幅大于订单量降幅”的仅华中（-1.54% vs -1.49%）。原参考场景“销售额下降但订单量增长”在当前数据中无匹配大区，已调整问题表述。 |
| v2_014 | 按会员等级 4 行；特步跨年复购率约 98.6%-100%（初步核对，非最终标准结果）。 |
| v2_015 | 5 大区 ×12 月 × 前 3 类目 = 180 行，无并列。 |
| v2_016 | 4 渠道 ×4 会员等级=16 行，每个渠道第一名均为普通会员（初步核对）。 |
| v2_017 | 5 个大区均选手机数码，贡献率约 45%-65%（初步核对，非最终标准结果）。 |
| v2_018 | 4×5=20 行，无并列。 |
| v2_019 | 上一轮 5×3=15 个组合，2025 基期均存在；本轮 15 行。 |
| v2_020 | 上一轮 10 家门店，本轮 10×3=30 行。 |

**核对中发现并调整的问题**：

1. 任务参考场景“找出销售额同比下降但订单量同比增长的大区”在当前数据中没有匹配大区（5 个大区销售额与订单量同比均为下降）。因此 `v2_013` 调整为“销售额同比降幅大于订单量同比降幅的大区”，当前数据匹配华中大区（销售额 -1.54% vs 订单量 -1.49%），仍然考察同比、方向比较与 CTE。
2. 用户层面同年内复购率在当前数据恒为 100%（2025 年所有 3,000 名用户均有 15-101 笔已完成订单，次年也全部活跃），无法区分模型；`v2_014` 调整为“2025 年购买特步品牌用户在 2026 年再次购买同品牌的跨年复购率”，按会员等级拆分后数值非恒等（约 98.6%-100%），并明确“复购”定义。
3. 在销售额维度的月度/大区/城市排名中未发现精确并列，`v2_001` / `v2_015` / `v2_016` / `v2_018` / `v2_019` / `v2_020` 仍保留并列规则说明；`v2_016` 已核对 16 行均无并列，Top1 全为普通会员。
4. 2026-12 新开 4 家门店只有单月数据，正是 `v2_012`（连续月份不能跨缺失月）与 `v2_014` / `v2_019`（缺失基期）等边界的数据来源。

## 5. 待人工确认的业务口径（阶段二前）

- [ ] `v2_003` 移动平均：不足三个月的月份按已有月份求平均（不补零、不返回 NULL）；确认是否采用。
- [ ] `v2_011` 前 20%：120 家门店取 24 家，按销售额降序、门店名称升序确定；确认取整与并列兜底规则。
- [ ] `v2_012` 连续下降：严格小于（不含持平），连续自然月（缺月即断）；确认。
- [ ] `v2_013` 同比降幅比较采用 `sales_yoy_pct < order_yoy_pct`（负数下即销售额降幅更大）；确认。
- [ ] `v2_014` 跨年复购定义（2025 买特步→2026 再买特步），品牌“特步”作为指定群体；确认是否接受该派生定义与品牌选择。
- [ ] `v2_015` Top3 并列时使用 `DENSE_RANK`（并列同名次，可能超过 3 条）；确认是否改为 `ROW_NUMBER` 严格 3 条。
- [ ] `v2_017`“同比降幅最大”= 同比变化金额最小（最负）的类目；贡献率分母为大区全部类目同比变化金额之和。确认负值比较及分母为 0 返回 NULL。
- [ ] `v2_018` 平均每单商品金额 = 商品销售额 ÷ 去重订单量；确认不是客单价（订单实付口径）或每件商品均价。
- [ ] `v2_019` / `v2_020` 多轮范围继承：保留上一轮 (region, category) / store 集合，不重新对全量数据取 TopN；确认。
- [ ] 所有 V2 样本 `review_status` 初始化为 `PENDING`，技术验证只标 `VALIDATED`；确认。

## 6. 阶段二计划（未执行，待确认）

1. 依据确认后的口径编写 20 条 `expected_sql`（MySQL 8 语法，只读 SELECT/WITH）；
2. 编写独立验证 SQL + Python 路径 B（排名/累计/移动平均/同比变化由 Python 独立计算，不复制路径 A 逻辑）；
3. 在 `dw-retail-v2` 固定快照上执行双路径验证；
4. 运行 `verify_gold_v2_mysql.py` 在本地真实 MySQL DW 只读复核（路径 C）；
5. 生成 `app/evaluation/gold_v2/` 下正式交付文件：`text2sql_gold_v2.jsonl`、`text2sql_gold_review_v2.csv`、`gold_dataset_validation_report_v2.md` 及 MySQL 复核记录；
6. 增加审核状态保护机制（内容指纹/版本号判断，已审核通过样本不被无意义重置；内容发生变化时重新进入 PENDING）；
7. 保持 V1.0 文件、生产 Graph、Qdrant、ES、DW 数据完全不被改动。

**阶段一到此结束，等待人工确认后再进入阶段二。**
