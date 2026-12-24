# Data-Agent 独立金标评测集 V1.0 建设报告

- 生成日期：2026-12-23
- 交付目录：`app/evaluation/gold_v1/`
- 样本总数：20
- 人工审核状态：全部 PENDING（20 条），未经人工审核不得标记 APPROVED
- 技术验证状态：VALIDATED 20 条 / VALIDATION_FAILED 0 条
- 线上 MySQL 复核：已通过 20/20（执行时间 2026-12-23 11:18:08，dw@localhost）

## 1. 数据库表结构及业务语义概述

当前 DW 为电商零售数仓，共 6 张表（`dw` 数据库，DDL 见 `data_rebuild/sql/schema.sql`）：

| 表 | 类型 | 粒度 | 主键/外键 | 核心业务语义 | 关键字段 |
| --- | --- | --- | --- | --- | --- |
| `dim_user` | 用户维度 | 一位用户一行 | PK `user_id` | 用户属性（会员、地域、注册渠道） | `user_level`、`province`、`city`、`gender`、`age` |
| `dim_product` | 商品维度 | 一个商品一行 | PK `product_id` | 商品类目与品牌 | `category_level1`、`category_level2`、`brand` |
| `dim_store` | 门店/渠道维度 | 一个门店一行 | PK `store_id` | 门店所属大区、城市、渠道形态 | `region`、`city`、`channel_type`、`opened_date` |
| `dim_promotion` | 促销维度 | 一个促销活动一行 | PK `promo_id` | 促销类型与折扣率 | `promo_type`、`discount_rate` |
| `fact_order` | 订单主事实 | 一笔订单一行 | PK `order_sn`；FK `user_id`/`store_id`/`promo_id` | 订单金额、状态、支付时间 | `pay_amount`、`order_status`、`pay_time`、`store_id` |
| `fact_order_detail` | 订单明细事实 | 一笔订单中的一个商品一行 | PK `detail_id`；FK `order_sn`/`product_id` | 明细销量、销售额、成本、毛利 | `total_sales_amount`、`buy_quantity`、`product_id` |

关键语义与约束：

- **只统计已完成订单**：已发布指标 `sales_amount` 与 `order_count` 固定过滤 `fact_order.order_status = '已完成'`；待付款、已发货、已退款、已取消不计入。
- **订单口径 vs 商品口径**：订单销售额用 `SUM(fact_order.pay_amount)`（订单粒度）；商品/类目/品牌销售额用 `SUM(fact_order_detail.total_sales_amount)`（明细粒度），两者不可混用。
- **防止重复累计**：`fact_order` 与 `fact_order_detail` 通过 `order_sn` 一对多关联；按类目/品牌统计时如对 `fact_order.pay_amount` 求和会把订单金额按明细行重复累计。
- **时间字段**：统一使用 `fact_order.pay_time`，`fact_order_detail` 不含时间/状态字段；时间过滤统一采用左闭右开区间。
- **枚举值**：`order_status`（已完成/已发货/已退款/待付款/已取消）、`dim_store.channel_type`（线上自营/线上商城/线下旗舰店/线下加盟店）、`dim_store.region`（华东/华中/华北/华南/华西）、`dim_user.user_level`（普通会员/黄金会员/白金会员/钻石会员）、`dim_promotion.promo_type`（满减券/直降打折/无优惠/秒杀促销）、`dim_product.category_level1`（手机数码/家用电器/运动户外/服装服饰/食品饮料）。
- **特殊日期**：2026-12-01 南昌新开 4 家门店（`S0117`-`S0120`），2025-12 无经营数据，用于覆盖基期 NULL / 零分母场景。

## 2. 20 条测试问题的分类及分布

| 测试类别 | 计划数量 | 实际数量 | 能力考察 |
| --- | ---: | ---: | --- |
| 基础指标查询 | 3 | 3 | 指标定义、字段识别、时间过滤 |
| 多维度聚合 | 4 | 4 | 维度识别、分组聚合、Schema Linking |
| 多表关联查询 | 3 | 3 | JOIN 路径、聚合粒度 |
| 同比、环比计算 | 4 | 4 | 时间语义、跨周期计算 |
| 复杂筛选与排名 | 3 | 3 | 枚举映射、过滤、排序、Top N |
| 多轮追问 | 3 | 3 | 历史上下文继承、问题改写 |
| **合计** | 20 | 20 | 智能问数综合能力 |

用例明细：

| 用例编号 | 类别 | 难度 | 用户问题（多轮为改写后语义） | 验证状态 | 审核状态 |
| --- | --- | --- | --- | --- | --- |
| gold_v1_001 | 基础指标查询 | 简单 | 2025年全年已完成订单的销售额是多少？ | VALIDATED | PENDING |
| gold_v1_002 | 基础指标查询 | 简单 | 2025年11月30日当天已完成订单的销售额是多少？ | VALIDATED | PENDING |
| gold_v1_003 | 基础指标查询 | 中等 | 2026年11月已完成订单的平均订单金额是多少？ | VALIDATED | PENDING |
| gold_v1_004 | 多维度聚合 | 简单 | 2025年每个月的已完成订单销售额分别是多少？请按月份从早到晚排列。 | VALIDATED | PENDING |
| gold_v1_005 | 多维度聚合 | 中等 | 2026年各大区的销售额和订单数量分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_006 | 多维度聚合 | 中等 | 2025年各会员等级的销售额分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_007 | 多维度聚合 | 中等 | 2026年各渠道类型的销售额和订单数量分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_008 | 多表关联查询 | 中等 | 2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_009 | 多表关联查询 | 中等 | 2025年各省份用户的已完成订单销售额分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_010 | 多表关联查询 | 中等 | 2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。 | VALIDATED | PENDING |
| gold_v1_011 | 同比、环比计算 | 中等 | 2026年11月的销售额相比2025年11月同比增长了多少？同比增长率是多少？ | VALIDATED | PENDING |
| gold_v1_012 | 同比、环比计算 | 中等 | 2026年3月的销售额相比2026年2月环比增长了多少？环比增长率是多少？ | VALIDATED | PENDING |
| gold_v1_013 | 同比、环比计算 | 中等 | 2026年第一季度已完成订单数量相比2025年第一季度同比增长了多少？同比增长率是多少？ | VALIDATED | PENDING |
| gold_v1_014 | 同比、环比计算 | 困难 | 2026年12月南昌新开业的4家门店，当月销售额相比2025年12月增长了多少？ | VALIDATED | PENDING |
| gold_v1_015 | 复杂筛选与排名 | 中等 | 2025年销售额最高的5家门店是哪些？请按销售额从高到低排列。 | VALIDATED | PENDING |
| gold_v1_016 | 复杂筛选与排名 | 困难 | 2025年订单量最多的10个城市是哪些？如果订单量相同，按城市名称升序排列。 | VALIDATED | PENDING |
| gold_v1_017 | 复杂筛选与排名 | 中等 | 2025年销售额超过1000万元的线下门店有哪些？ | VALIDATED | PENDING |
| gold_v1_018 | 多轮追问 | 中等 | 那每个月的订单量呢？ | VALIDATED | PENDING |
| gold_v1_019 | 多轮追问 | 中等 | 其中销售额最低的是哪个城市？销售额是多少？ | VALIDATED | PENDING |
| gold_v1_020 | 多轮追问 | 中等 | 那2026年2月呢？ | VALIDATED | PENDING |

## 3. 数据快照标识和指标口径版本

- 数据快照：`dw-retail-v2 / seed=20261203 / generated_at=2026-12-03 16:37:18`
- 快照 SHA-256（`data_rebuild/artifacts/dataset_v2/SHA256SUM`）：`298cf6f951070cd05b70b45a20fe9c5926add83d931fc391c9432195c3d81b86`
- 数据日期范围：2025-01-01 至 2026-12-31
- 行数（manifest.json）：`dim_user`=3000，`dim_product`=240，`dim_store`=120，`dim_promotion`=8，`fact_order`=426758，`fact_order_detail`=695373
- 指标口径版本：业务指标口径：docs/业务指标口径.md（最后更新 2026-09-24）；Meta 元数据发布版本（data_rebuild/CURRENT_STATE.md 2026-12-01 检查）：sales_amount v4、order_count v1
- 快照一致性说明：2026-12-22 应用日志中 `2025年1月-12月各月已完成订单销售额` 查询结果与 `dataset_v2` 快照在 SQLite 上的逐月计算结果 12 个月全部精确一致，据此确认线上 DW 当前数据与快照一致。
- 线上 MySQL 复核信息：MySQL 只读事务复核：VALIDATED 20 / VALIDATION_FAILED 0；dw 行数 {"dim_user": 3000, "dim_product": 240, "dim_store": 120, "dim_promotion": 8, "fact_order": 426758, "fact_order_detail": 695373}；pay_time 范围 2025-01-01 09:02:09 至 2026-12-31 21:58:30（24 个自然月）；meta.metric_info：order_count=订单数量 v1 (published), sales_amount=销售额 v4 (published)

## 4. 双路径验证结果

每条用例均采用两条独立路径：

- **路径 A**：直接执行 `expected_sql` 获取标准结果（离线构建阶段在 `dataset_v2` 快照副本上执行，账实与线上 DW 一致；线上 MySQL 只读复核脚本见 `verify_gold_v1_mysql.py`）。
- **路径 B**：执行不同的 `verification_sql` 获取底层明细/拆分结果，再用 `verifiers.py` 中的独立 Python 逻辑完成统计计算（不是复制参考 SQL 或修改别名）。

| 指标 | 数量 |
| --- | ---: |
| 样本总数 | 20 |
| 双路径验证通过（VALIDATED） | 20 |
| 双路径验证失败（VALIDATION_FAILED） | 0 |
| 待人工审核（PENDING） | 20 |

对账规则：浮点数绝对误差 <= 0.01；金额保留 2 位小数；订单数/计数为整数需完全相等；NULL 与 0 不相等（null_equals_zero=false）；排名类按约定排序逐行比较，空结果要求两者均为 0 行。

各用例验证结果汇总：

| 用例编号 | 路径 A 行数 | 路径 B 行数 | 对账结论 | 说明 |
| --- | ---: | ---: | --- | --- |
| gold_v1_001 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_002 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_003 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_004 | 12 | 12 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_005 | 5 | 5 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_006 | 4 | 4 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_007 | 4 | 4 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_008 | 5 | 5 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_009 | 18 | 18 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_010 | 4 | 4 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_011 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_012 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_013 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_014 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |
| gold_v1_015 | 5 | 5 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_016 | 10 | 10 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_017 | 0 | 0 | VALIDATED | 线上 MySQL 路径 A 与路径 B：空结果一致（0 行）；与快照标准结果：空结果一致（0 行） |
| gold_v1_018 | 12 | 12 | VALIDATED | 线上 MySQL 路径 A 与路径 B：逐行一致；与快照标准结果：逐行一致 |
| gold_v1_019 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：按键一致；与快照标准结果：按键一致 |
| gold_v1_020 | 1 | 1 | VALIDATED | 线上 MySQL 路径 A 与路径 B：无序结果一致；与快照标准结果：无序结果一致 |

## 5. 边界场景覆盖情况

| 边界场景 | 覆盖用例 | 覆盖说明 |
| --- | --- | --- |
| NULL 与 0 的业务含义区别 | `gold_v1_014` | 2026-12 南昌 4 家新店在 2025-12 无订单，基期 `SUM(pay_amount)` 返回 NULL 而非 0；NULL 不参与除法，比率输出 NULL |
| 多表 JOIN 导致重复累计 | `gold_v1_008` | 订单与明细一对多；商品销售额使用 `SUM(total_sales_amount)`，并以半连接子查询 + Python 映射独立验证；业务规则明确禁止对 `o.pay_amount` 求和 |
| 无匹配数据的空结果 | `gold_v1_017`；`gold_v1_014` | 2025 年无销售额超 1000 万元的线下门店（返回 0 行）；新店基期无数据（NULL） |
| 时间范围及月份边界 | `gold_v1_002`、`gold_v1_004`、`gold_v1_011`、`gold_v1_012`、`gold_v1_013`、`gold_v1_020` | 单日左闭右开区间；自然月分组；月/季度同比环比窗口；验证 SQL 检查相邻日期确认边界不漏不重 |
| 同比、环比分母为零 | `gold_v1_014` | 基期为 NULL（无数据）时增长率返回 NULL；脚本用 `IS NULL OR = 0` 双重保护，不以 0 作除数 |
| 排名并列及排序规则 | `gold_v1_016`；`gold_v1_015` | 2025 年城市订单量第 10/11 名（厦门、成都）同为 10297 单，按城市名称升序取厦门；第 8/9 名（石家庄、重庆）同为 10300 单；Top5 门店明确销售额降序、名称升序兜底 |
| 自然语言与实际枚举值之间的映射 | `gold_v1_017`、`gold_v1_010`、`gold_v1_007` | “线下门店”→`channel_type IN ('线下旗舰店','线下加盟店')`；“无优惠”为真实 promo_type 枚举；渠道类型与真实 4 个枚举一致 |

未覆盖或需要补充数据的边界场景（不修改数据库、不虚构结果）：

1. **基期销售额恰为数值 0（而非 NULL）的零分母场景**：当前快照所有自然月与可切片均有销售，无法在真实数据中构造 `base_sales_amount = 0`；已由 `gold_v1_014` 覆盖“基期为 NULL 无数据”分支，数值 0 分支待后续数据补充。
2. **销售额数值完全并列的排名**：门店/城市销售额在当前快照中没有精确并列；已用城市订单数量并列（`gold_v1_016`）覆盖并列与破并列规则，金额并列场景待补充。
3. **秒级日/年边界极值（23:59:59）**：快照最晚支付时间为 21:58:30，无 23:59:59 极值记录；当前以日/月/季度窗口语义覆盖边界。
4. **退款/取消时间（cancel_time）相关指标**：当前已发布指标只有 `sales_amount` 与 `order_count`，没有退款率等指标口径，因此未设计该维度问题，待业务发布指标后再补充。

## 6. 需要人工审核的重点问题

以下问题需业务人员在 `text2sql_gold_review_v1.csv` 中逐条确认（所有用例 `review_status` 均为 PENDING）：

- `gold_v1_016`：并列排名口径：厦门与成都同为 10297 单，当前按题目约定“城市名称升序”用 ROW_NUMBER 截断到 10 城市；若业务要求并列均计入（返回 11 城市）需确认。
- `gold_v1_014`：基期 NULL 与 0 的区别、新店范围（南昌 + opened_date>=2026-12-01，S0117-S0120）及增长率 NULL 的展示规则。
- `gold_v1_008`：商品销售额采用明细口径 total_sales_amount，而非订单实付金额按明细累加；需确认类目/商品类问题统一口径。
- `gold_v1_010`：“无优惠”是否作为促销类型保留在分布中，还是业务希望剔除无促销订单。
- `gold_v1_017`：“线下门店”映射为线下旗舰店+线下加盟店，阈值严格大于 1000 万元；空结果在评测中的判分口径。
- `gold_v1_005`：华北与华西 2026 年销售额仅差 131.01 元（72,638,221.98 vs 72,638,090.97），排序对小数精度敏感，需确认展示与比对规则。
- `gold_v1_003`：平均订单金额=销售额÷订单数量（订单口径），不是用户人均消费；确认指标命名与展示单位。
- `gold_v1_019`：多轮追问“其中”限定为上一轮 Top5 城市；确认改写的上下文边界。
- `gold_v1_018`：多轮追问仅切换指标（销售额→订单数量），继承 2025 年与月度粒度；确认改写规则。
- `gold_v1_020`：多轮追问继承同比比较意图，月份切换为 2026-02 vs 2025-02。

其余用例的业务定义、枚举值、排除/纳入规则及 `review_notes` 请见审核表逐条核验。**双路径结果一致仅代表技术验证通过，不代表业务审核通过。**

## 7. 数据隔离与合规声明

- 本评测集仅存放于 `app/evaluation/gold_v1/`，**未写入 Qdrant、Elasticsearch 或任何生产召回数据源**，未注入 Prompt，未修改生产 Graph。
- 所有 SQL 均为只读 `SELECT`/`WITH` 查询，未修改、删除或重置 DW 数据；未执行任何写库操作。
- 标准结果来自 `dw-retail-v2` 快照（与线上 DW 日志结果逐月核对一致）的参考 SQL 执行，独立验证来自不同 SQL + Python 计算；线上 MySQL 复核脚本见 `verify_gold_v1_mysql.py`。
- 未编写自动化 Evaluation 框架，未启动正式端到端评测。

## 8. 交付文件

- `app/evaluation/gold_v1/text2sql_gold_v1.jsonl`：20 条候选金标样本完整字段。
- `app/evaluation/gold_v1/text2sql_gold_review_v1.csv`：人工审核明细表（UTF-8 BOM，可直接用 Excel 打开）。
- `app/evaluation/gold_v1/gold_dataset_validation_report.md`：本报告。
- `app/evaluation/gold_v1/case_specs.py` / `verifiers.py` / `build_gold_v1.py`：用例规格与离线双路径构建脚本。
- `app/evaluation/gold_v1/verify_gold_v1_mysql.py`：线上 MySQL 只读复核脚本。
