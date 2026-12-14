"""将真实 DW Schema 对齐后的金标 SQL 写入 Meta 权威库并增量同步 Qdrant。"""
import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.clients.mysql_client import dw_client_manager, meta_client_manager
from app.clients.qdrant_client import qdrant_client_manager
from app.clients.embedding_client import embedding_client_manager
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.service.golden_sql_service import GoldenSqlService


# 已与真实 DW Schema 对齐的 15 条金标资产（字段名、时间字段、枚举值均来自真实库）。
GOLDEN_EXAMPLES: list[dict] = [
    {
        "question": "统计女性且年龄在18至25岁之间的注册用户总数",
        "sql": "SELECT COUNT(user_id) AS young_female_count FROM dim_user WHERE gender = '女' AND age BETWEEN 18 AND 25;",
        "pattern": "单表切片与基础聚合",
        "difficulty": "简单 (单表聚合)",
    },
    {
        "question": "查询满减券类促销活动清单及折扣率",
        "sql": "SELECT promo_id, promo_name, discount_rate FROM dim_promotion WHERE promo_type = '满减券' ORDER BY discount_rate ASC;",
        "pattern": "单表切片与基础聚合",
        "difficulty": "简单 (单表聚合)",
    },
    {
        "question": "统计各个大区的实体店铺总数量",
        "sql": "SELECT region, COUNT(store_id) AS store_cnt FROM dim_store GROUP BY region ORDER BY store_cnt DESC;",
        "pattern": "单表切片与基础聚合",
        "difficulty": "简单 (单表聚合)",
    },
    {
        "question": "查询2025年实付金额大于1000元的高价值订单总数与总销售额",
        "sql": "SELECT COUNT(order_sn) AS high_value_order_cnt, SUM(pay_amount) AS total_amount FROM fact_order WHERE pay_time >= '2025-01-01' AND pay_time < '2026-01-01' AND pay_amount > 1000;",
        "pattern": "单表切片与基础聚合",
        "difficulty": "简单 (单表聚合)",
    },
    {
        "question": "查询华东大区各店铺在2025年的订单总数与实付金额",
        "sql": "SELECT s.store_id, s.store_name, COUNT(DISTINCT o.order_sn) AS total_orders, SUM(o.pay_amount) AS total_sales FROM fact_order o JOIN dim_store s ON o.store_id = s.store_id WHERE s.region = '华东' AND o.pay_time >= '2025-01-01' AND o.pay_time < '2026-01-01' GROUP BY s.store_id, s.store_name ORDER BY total_sales DESC;",
        "pattern": "跨表深度关联分析",
        "difficulty": "中等 (多表 JOIN)",
    },
    {
        "question": "统计各商品一级类目下的总销量与销售总金额",
        "sql": "SELECT p.category_level1, SUM(d.buy_quantity) AS total_qty, SUM(d.total_sales_amount) AS total_amount FROM fact_order_detail d JOIN dim_product p ON d.product_id = p.product_id GROUP BY p.category_level1 ORDER BY total_amount DESC;",
        "pattern": "跨表深度关联分析",
        "difficulty": "中等 (多表 JOIN)",
    },
    {
        "question": "查询从未在平台产生过任何下单行为的沉睡用户",
        "sql": "SELECT u.user_id, u.user_name FROM dim_user u LEFT JOIN fact_order o ON u.user_id = o.user_id WHERE o.order_sn IS NULL;",
        "pattern": "跨表深度关联分析",
        "difficulty": "中等 (多表 JOIN)",
    },
    {
        "question": "查询每个一级类目下销售额排名前3的商品品牌",
        "sql": "WITH ranked_brand AS (SELECT p.category_level1, p.brand, SUM(d.total_sales_amount) AS brand_sales, DENSE_RANK() OVER(PARTITION BY p.category_level1 ORDER BY SUM(d.total_sales_amount) DESC) AS rnk FROM fact_order_detail d JOIN dim_product p ON d.product_id = p.product_id GROUP BY p.category_level1, p.brand) SELECT category_level1, brand, brand_sales FROM ranked_brand WHERE rnk <= 3;",
        "pattern": "组内排序与排名截断",
        "difficulty": "困难 (窗口函数)",
    },
    {
        "question": "查询每位用户在平台的首笔消费订单及实付金额",
        "sql": "WITH user_first_order AS (SELECT o.user_id, o.order_sn, o.pay_time, o.pay_amount, ROW_NUMBER() OVER(PARTITION BY o.user_id ORDER BY o.pay_time ASC, o.order_sn ASC) AS rn FROM fact_order o) SELECT user_id, order_sn, pay_time, pay_amount FROM user_first_order WHERE rn = 1;",
        "pattern": "组内排序与排名截断",
        "difficulty": "困难 (窗口函数)",
    },
    {
        "question": "统计各一级类目的销售额以及占全站大盘总销售额的百分比",
        "sql": "SELECT p.category_level1, SUM(d.total_sales_amount) AS cat_sales, ROUND(SUM(d.total_sales_amount) * 100.0 / SUM(SUM(d.total_sales_amount)) OVER(), 2) AS sales_pct FROM fact_order_detail d JOIN dim_product p ON d.product_id = p.product_id GROUP BY p.category_level1;",
        "pattern": "开窗统计与累计占比",
        "difficulty": "困难 (窗口函数)",
    },
    {
        "question": "计算每日销售总额以及按时间顺序向前滚动的7日移动平均销售额",
        "sql": "WITH daily_sales AS (SELECT DATE(pay_time) AS order_date, SUM(pay_amount) AS day_amount FROM fact_order GROUP BY DATE(pay_time)) SELECT order_date, day_amount, AVG(day_amount) OVER(ORDER BY order_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS rolling_avg_7d FROM daily_sales;",
        "pattern": "开窗统计与累计占比",
        "difficulty": "困难 (窗口函数)",
    },
    {
        "question": "计算每日销售额与前一日相比的销售增长金额（日环比差额）",
        "sql": "WITH daily_agg AS (SELECT DATE(pay_time) AS order_date, SUM(pay_amount) AS current_amount FROM fact_order GROUP BY DATE(pay_time)) SELECT order_date, current_amount, LAG(current_amount, 1) OVER (ORDER BY order_date) AS prev_amount, (current_amount - LAG(current_amount, 1) OVER (ORDER BY order_date)) AS day_diff FROM daily_agg;",
        "pattern": "时间序列与周期比对",
        "difficulty": "困难 (窗口函数)",
    },
    {
        "question": "统计平台下单活跃用户的次日留存率指标",
        "sql": "WITH daily_active AS (SELECT DISTINCT user_id, DATE(pay_time) AS order_date FROM fact_order) SELECT today.order_date, COUNT(DISTINCT today.user_id) AS active_users, COUNT(DISTINCT tomorrow.user_id) AS retained_users, ROUND(COUNT(DISTINCT tomorrow.user_id) * 100.0 / COUNT(DISTINCT today.user_id), 2) AS retention_rate FROM daily_active today LEFT JOIN daily_active tomorrow ON today.user_id = tomorrow.user_id AND tomorrow.order_date = DATE_ADD(today.order_date, INTERVAL 1 DAY) GROUP BY today.order_date ORDER BY today.order_date DESC;",
        "pattern": "时间序列与周期比对",
        "difficulty": "困难 (多表自关联)",
    },
    {
        "question": "按品类统计2025年第一季度各月销售额（月份作为独立列透视）",
        "sql": "SELECT p.category_level1, SUM(CASE WHEN MONTH(o.pay_time) = 1 THEN d.total_sales_amount ELSE 0 END) AS m1_sales, SUM(CASE WHEN MONTH(o.pay_time) = 2 THEN d.total_sales_amount ELSE 0 END) AS m2_sales, SUM(CASE WHEN MONTH(o.pay_time) = 3 THEN d.total_sales_amount ELSE 0 END) AS m3_sales FROM fact_order_detail d JOIN fact_order o ON d.order_sn = o.order_sn JOIN dim_product p ON d.product_id = p.product_id WHERE o.pay_time >= '2025-01-01' AND o.pay_time < '2025-04-01' GROUP BY p.category_level1;",
        "pattern": "交叉透视与条件聚合",
        "difficulty": "困难 (多表 JOIN 条件聚合)",
    },
    {
        "question": "统计各大区不同订单支付状态的订单笔数分布",
        "sql": "SELECT s.region, COUNT(CASE WHEN o.order_status = '已完成' THEN 1 END) AS done_cnt, COUNT(CASE WHEN o.order_status = '已退款' THEN 1 END) AS refund_cnt, COUNT(CASE WHEN o.order_status = '待付款' THEN 1 END) AS pending_cnt FROM fact_order o JOIN dim_store s ON o.store_id = s.store_id GROUP BY s.region;",
        "pattern": "交叉透视与条件聚合",
        "difficulty": "中等 (条件聚合)",
    },
]


async def main() -> int:
    print("🚀 开始把金标 SQL 写入 Meta 权威库并增量同步 Qdrant...")
    meta_client_manager.init()
    dw_client_manager.init()
    embedding_client_manager.init()
    qdrant_client_manager.init()
    try:
        async with meta_client_manager.session_factory() as session, dw_client_manager.session_factory() as dw_session:
            meta_repo = MetaMySQLRepository(session)
            dw_repo = DWMySQLRepository(dw_session)
            service = GoldenSqlService(
                meta_repo,
                embedding_client_manager.client,
                qdrant_client_manager.client,
            )
            valid = invalid = 0
            for item in GOLDEN_EXAMPLES:
                tables = await dw_repo.extract_tables_from_sql(item["sql"])
                column_deps = await dw_repo.get_used_columns_from_sql(item["sql"])
                record = await service.upsert(
                    item["question"],
                    item["sql"],
                    pattern=item["pattern"],
                    tables=tables,
                    column_deps=column_deps,
                    difficulty=item["difficulty"],
                )
                ok, reason = await GoldenSqlService.validate(record, meta_repo, dw_repo)
                record.status = "active" if ok else "invalidated"
                record.invalid_reason = None if ok else reason
                await meta_repo.save_golden_sql(record)
                if ok:
                    valid += 1
                else:
                    invalid += 1
                    print(f"  ⚠️ 校验未通过 [{item['question']}]: {reason}")
            await session.commit()
            report = await service.sync_to_qdrant()
            await session.commit()
        print(f"✅ 金标 SQL 完成：有效 {valid} 条，失效 {invalid} 条")
        print(f"   Qdrant 同步：新增向量 {report.vectors_created}，复用 {report.unchanged}，"
              f"仅更新 Payload {report.payload_only_updated}，清理陈旧 {report.stale_removed}")
        return 0 if invalid == 0 else 1
    finally:
        await asyncio.gather(
            meta_client_manager.close(),
            dw_client_manager.close(),
            qdrant_client_manager.close(),
        )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
