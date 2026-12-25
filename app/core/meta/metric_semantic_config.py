"""已发布指标的多计算口径配置。

这里只放置经业务规则确认的种子口径，不包含针对评测题目的硬编码。
旧指标没有 ``implementations`` 时仍按 ``fact_table``/``measure_column`` 等
原有单口径字段工作。
"""
from __future__ import annotations

from typing import Any

ORDER_LEVEL_DIMENSIONS: list[dict[str, Any]] = [
    {"column": "fact_order.pay_time", "name": "支付时间", "aliases": ["支付时间", "付款时间"]},
    {"column": "dim_store.store_name", "name": "门店", "aliases": ["门店名称", "渠道名称", "店铺名称"]},
    {
        "column": "dim_store.city",
        "name": "城市",
        "aliases": ["城市", "门店城市", "所在城市"],
        "determines": ["dim_store.region"],
    },
    {"column": "dim_store.region", "name": "大区", "aliases": ["大区", "区域", "销售大区"]},
    {
        "column": "dim_store.channel_type",
        "name": "渠道",
        "aliases": ["渠道", "渠道类型", "销售渠道", "渠道形态"],
    },
    {"column": "dim_user.user_id", "name": "用户", "aliases": ["用户", "客户"]},
    {
        "column": "dim_user.user_level",
        "name": "会员等级",
        "aliases": ["会员等级", "会员级别", "用户等级", "用户级别"],
    },
    {"column": "dim_promotion.promo_name", "name": "促销活动", "aliases": ["促销活动", "活动名称"]},
    {
        "column": "dim_promotion.promo_type",
        "name": "促销类型",
        "aliases": ["促销类型", "活动形式", "营销类型", "优惠类型"],
    },
]

PRODUCT_LEVEL_DIMENSIONS: list[dict[str, Any]] = [
    *ORDER_LEVEL_DIMENSIONS,
    {"column": "dim_product.product_id", "name": "商品编码", "aliases": ["商品编码", "商品ID", "产品编号"]},
    {"column": "dim_product.product_name", "name": "商品名称", "aliases": ["商品名称", "产品名称", "货品名称"]},
    {"column": "dim_product.brand", "name": "品牌", "aliases": ["品牌", "商品品牌", "产品品牌", "品牌名称"]},
    {
        "column": "dim_product.category_level1",
        "name": "一级类目",
        "aliases": ["一级类目", "一级商品类目", "一级商品", "商品类目", "商品大类", "一级分类"],
    },
    {
        "column": "dim_product.category_level2",
        "name": "二级类目",
        "aliases": ["二级类目", "二级品类", "子类目", "二级分类"],
    },
]

SALES_AMOUNT_FILTERS: list[dict[str, Any]] = [
    {"column": "fact_order.order_status", "operator": "=", "value": "已完成"}
]

SALES_AMOUNT_DEFAULT_IMPLEMENTATION = "order_level"

SALES_AMOUNT_IMPLEMENTATIONS: list[dict[str, Any]] = [
    {
        "implementation_key": "order_level",
        "description": "订单粒度销售额：已完成订单的实际支付金额之和。",
        "grain": "order",
        "fact_table": "fact_order",
        "measure_column": "pay_amount",
        "aggregation": "SUM",
        "formula": "SUM(fact_order.pay_amount)",
        "supported_dimensions": ORDER_LEVEL_DIMENSIONS,
        "time_column": "fact_order.pay_time",
        "filters": SALES_AMOUNT_FILTERS,
        "required_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
        ],
        "required_relations": [],
    },
    {
        "implementation_key": "product_level",
        "description": (
            "商品明细粒度销售额：已完成订单的商品明细销售金额之和；"
            "按商品、品牌或类目分析时必须使用 fact_order_detail.total_sales_amount。"
        ),
        "grain": "order_detail",
        "fact_table": "fact_order_detail",
        "measure_column": "total_sales_amount",
        "aggregation": "SUM",
        "formula": "SUM(fact_order_detail.total_sales_amount)",
        "supported_dimensions": PRODUCT_LEVEL_DIMENSIONS,
        "time_column": "fact_order.pay_time",
        "filters": SALES_AMOUNT_FILTERS,
        "required_columns": [
            "fact_order_detail.total_sales_amount",
            "fact_order_detail.order_sn",
            "fact_order_detail.product_id",
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
        ],
        "required_relations": [
            {
                "source_table": "fact_order_detail",
                "source_column": "order_sn",
                "target_table": "fact_order",
                "target_column": "order_sn",
            },
            {
                "source_table": "fact_order_detail",
                "source_column": "product_id",
                "target_table": "dim_product",
                "target_column": "product_id",
            },
        ],
    },
]


def sales_amount_implementations() -> list[dict[str, Any]]:
    """返回可序列化的销售额多口径配置副本。"""
    import copy

    return copy.deepcopy(SALES_AMOUNT_IMPLEMENTATIONS)
