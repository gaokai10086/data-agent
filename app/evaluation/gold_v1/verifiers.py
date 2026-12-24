# -*- coding: utf-8 -*-
"""金标 V1 的独立验证路径（路径 B）与业务解释生成。

每个 case 的 verify_* 接收“验证 SQL 的原始结果集列表”（list[list[dict]]），
在 Python 中独立完成统计，返回与 expected_result 同结构的验证结果。
不调用生产 Graph，不写入任何召回数据源。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

OFFLINE_CHANNELS = {"线下旗舰店", "线下加盟店"}
THRESHOLD_10M = Decimal("10000000")


def _d(v) -> Decimal:
    return Decimal(str(v))


def _r2(v) -> Decimal:
    return _d(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _f(v):
    return None if v is None else float(_r2(v))


def _fmt(v, nd: int = 2) -> str:
    return f"{Decimal(str(v)):,.{nd}f}"


def _date_str(v) -> str:
    return str(v)[:10]


def _direction(cur: Decimal, base: Decimal) -> str:
    if cur > base:
        return "增长"
    if cur < base:
        return "下降"
    return "持平"


def _period_compare(cur: Decimal, base: Decimal, prefix: str) -> dict:
    diff = cur - base
    rate = diff * 100 / base
    keys = {
        "yoy": ("current_sales_amount", "base_sales_amount", "yoy_change_amount", "yoy_growth_rate_pct", "yoy_direction"),
        "mom": ("current_sales_amount", "base_sales_amount", "mom_change_amount", "mom_growth_rate_pct", "mom_direction"),
    }[prefix]
    return {
        keys[0]: _f(cur),
        keys[1]: _f(base),
        keys[2]: _f(diff),
        keys[3]: _f(rate),
        keys[4]: _direction(cur, base),
    }


def verify(case_id: str, qs: list[list[dict]]) -> list[dict]:
    return _DISPATCH[case_id](qs)


# -------------------- 基础指标查询 --------------------
def verify_g001(qs):
    rows = qs[0]
    months = sorted(_date_str(r["month"])[:7] for r in rows)
    assert len(months) == 12 and months[0] == "2025-01" and months[-1] == "2025-12", months
    total = sum((_d(r["sales_amount"]) for r in rows), Decimal("0"))
    return [{"sales_amount": _f(total)}]


def verify_g002(qs):
    day_map = {_date_str(r["pay_date"]): _d(r["sales_amount"]) for r in qs[0]}
    assert "2025-11-30" in day_map and "2025-12-01" in day_map, sorted(day_map)
    return [{"sales_amount": _f(day_map["2025-11-30"])}]


def verify_g003(qs):
    total = _d(qs[0][0]["total_sales"])
    count = int(qs[1][0]["order_count"])
    avg = total / Decimal(count) if count else None
    return [{
        "sales_amount": _f(total),
        "order_count": count,
        "avg_order_amount": _f(avg) if avg is not None else None,
    }]


# -------------------- 多维度聚合 --------------------
def verify_g004(qs):
    monthly: dict[str, Decimal] = {}
    for r in qs[0]:
        month = _date_str(r["pay_date"])[:7]
        monthly[month] = monthly.get(month, Decimal("0")) + _d(r["sales_amount"])
    return [{"month": m, "sales_amount": _f(monthly[m])} for m in sorted(monthly)]


def verify_g005(qs):
    agg: dict[str, list] = {}
    for r in qs[0]:
        region = r["region"]
        item = agg.setdefault(region, [Decimal("0"), 0])
        item[0] += _d(r["store_sales"])
        item[1] += int(r["store_orders"])
    ordered = sorted(agg.items(), key=lambda kv: kv[1][0], reverse=True)
    return [
        {"region": region, "sales_amount": _f(vals[0]), "order_count": vals[1]}
        for region, vals in ordered
    ]


def verify_g006(qs):
    agg: dict[str, Decimal] = {}
    for r in qs[0]:
        agg[r["user_level"]] = agg.get(r["user_level"], Decimal("0")) + _d(r["user_sales"])
    ordered = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    return [{"user_level": level, "sales_amount": _f(total)} for level, total in ordered]


def verify_g007(qs):
    agg: dict[str, list] = {}
    for r in qs[0]:
        ch = r["channel_type"]
        item = agg.setdefault(ch, [Decimal("0"), 0])
        item[0] += _d(r["store_sales"])
        item[1] += int(r["store_orders"])
    ordered = sorted(agg.items(), key=lambda kv: kv[1][0], reverse=True)
    return [
        {"channel_type": ch, "sales_amount": _f(vals[0]), "order_count": vals[1]}
        for ch, vals in ordered
    ]


# -------------------- 多表关联查询 --------------------
def verify_g008(qs):
    product_rows, product_map_rows = qs[0], qs[1]
    category_by_product = {r["product_id"]: r["category_level1"] for r in product_map_rows}
    agg: dict[str, Decimal] = {}
    for r in product_rows:
        category = category_by_product[r["product_id"]]
        agg[category] = agg.get(category, Decimal("0")) + _d(r["product_sales"])
    ordered = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    return [{"category_level1": c, "product_sales_amount": _f(total)} for c, total in ordered]


def verify_g009(qs):
    agg: dict[str, Decimal] = {}
    for r in qs[0]:
        agg[r["province"]] = agg.get(r["province"], Decimal("0")) + _d(r["user_sales"])
    ordered = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    return [{"province": p, "sales_amount": _f(total)} for p, total in ordered]


def verify_g010(qs):
    promo_rows, promo_map_rows = qs[0], qs[1]
    type_by_promo = {r["promo_id"]: r["promo_type"] for r in promo_map_rows}
    agg: dict[str, Decimal] = {}
    for r in promo_rows:
        ptype = type_by_promo[r["promo_id"]]
        agg[ptype] = agg.get(ptype, Decimal("0")) + _d(r["promo_sales"])
    assert "无优惠" in agg, "promo_type='无优惠' 分组不应丢失"
    ordered = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    return [{"promo_type": t, "sales_amount": _f(total)} for t, total in ordered]


# -------------------- 同比、环比计算 --------------------
def verify_g011(qs):
    cur = _d(qs[0][0]["sales_amount"])
    base = _d(qs[1][0]["sales_amount"])
    return [_period_compare(cur, base, "yoy")]


def verify_g012(qs):
    cur = _d(qs[0][0]["sales_amount"])
    base = _d(qs[1][0]["sales_amount"])
    return [_period_compare(cur, base, "mom")]


def verify_g013(qs):
    cur = int(qs[0][0]["order_count"])
    base = int(qs[1][0]["order_count"])
    diff = cur - base
    rate = Decimal(diff) * 100 / Decimal(base)
    return [{
        "current_order_count": cur,
        "base_order_count": base,
        "yoy_change_orders": diff,
        "yoy_growth_rate_pct": _f(rate),
        "yoy_direction": "增长" if diff > 0 else ("下降" if diff < 0 else "持平"),
    }]


def verify_g014(qs):
    cur_rows, base_rows, store_rows = qs[0], qs[1], qs[2]
    assert len(store_rows) == 4, f"期望 4 家新店，实际 {len(store_rows)}"
    assert len(cur_rows) == 4 and len(base_rows) == 4
    assert sum(int(r["order_count"]) for r in base_rows) == 0, "基期不应有订单"
    current = sum((_d(r["store_sales"]) for r in cur_rows if r["store_sales"] is not None), Decimal("0"))
    base_orders = sum(int(r["order_count"]) for r in base_rows)
    base_total = None if base_orders == 0 else Decimal("0")
    if base_total is None or base_total == 0:
        return [{
            "current_sales_amount": _f(current),
            "base_sales_amount": _f(base_total) if base_total is not None else None,
            "yoy_change_amount": None,
            "yoy_growth_rate_pct": None,
            "comparison_status": "基期无数据" if base_total is None else "基期销售额为0",
        }]
    return [{
        "current_sales_amount": _f(current),
        "base_sales_amount": _f(base_total),
        "yoy_change_amount": _f(current - base_total),
        "yoy_growth_rate_pct": _f((current - base_total) * 100 / base_total),
        "comparison_status": "可计算",
    }]


# -------------------- 复杂筛选与排名 --------------------
def verify_g015(qs):
    rows = [
        {
            "store_name": r["store_name"],
            "channel_type": r["channel_type"],
            "region": r["region"],
            "sales_amount": _f(r["store_sales"]),
            "_raw": _d(r["store_sales"]),
        }
        for r in qs[0]
    ]
    rows.sort(key=lambda x: (-x["_raw"], x["store_name"]))
    top5 = rows[:5]
    return [{k: v for k, v in r.items() if k != "_raw"} for r in top5]


def verify_g016(qs):
    rows = [{"city": r["city"], "order_count": int(r["order_count"])} for r in qs[0]]
    rows.sort(key=lambda x: (-x["order_count"], x["city"]))
    return rows[:10]


def verify_g017(qs):
    matched = []
    for r in qs[0]:
        if r["channel_type"] in OFFLINE_CHANNELS and _d(r["store_sales"]) > THRESHOLD_10M:
            matched.append({
                "store_name": r["store_name"],
                "channel_type": r["channel_type"],
                "region": r["region"],
                "sales_amount": _f(r["store_sales"]),
            })
    matched.sort(key=lambda x: (-_d(x["sales_amount"]), x["store_name"]))
    return matched


# -------------------- 多轮追问 --------------------
def verify_g018(qs):
    monthly: dict[str, int] = {}
    for r in qs[0]:
        month = _date_str(r["pay_date"])[:7]
        monthly[month] = monthly.get(month, 0) + int(r["order_count"])
    return [{"month": m, "order_count": monthly[m]} for m in sorted(monthly)]


def verify_g019(qs):
    rows = [{"city": r["city"], "sales_amount": _d(r["sales_amount"])} for r in qs[0]]
    rows.sort(key=lambda x: (-x["sales_amount"], x["city"]))
    top5 = rows[:5]
    lowest = sorted(top5, key=lambda x: (x["sales_amount"], x["city"]))[0]
    return [{"city": lowest["city"], "sales_amount": _f(lowest["sales_amount"])}]


def verify_g020(qs):
    cur = _d(qs[0][0]["sales_amount"])
    base = _d(qs[1][0]["sales_amount"])
    return [_period_compare(cur, base, "yoy")]


_DISPATCH = {
    "gold_v1_001": verify_g001,
    "gold_v1_002": verify_g002,
    "gold_v1_003": verify_g003,
    "gold_v1_004": verify_g004,
    "gold_v1_005": verify_g005,
    "gold_v1_006": verify_g006,
    "gold_v1_007": verify_g007,
    "gold_v1_008": verify_g008,
    "gold_v1_009": verify_g009,
    "gold_v1_010": verify_g010,
    "gold_v1_011": verify_g011,
    "gold_v1_012": verify_g012,
    "gold_v1_013": verify_g013,
    "gold_v1_014": verify_g014,
    "gold_v1_015": verify_g015,
    "gold_v1_016": verify_g016,
    "gold_v1_017": verify_g017,
    "gold_v1_018": verify_g018,
    "gold_v1_019": verify_g019,
    "gold_v1_020": verify_g020,
}


# ==================== 业务解释（基于标准查询结果生成，不做无证据的因果推断） ====================
def _joined(rows, key, val):
    return "、".join(f"{r[key]} {_fmt(r[val])} 元" for r in rows)


def explain(case_id: str, rows: list[dict]) -> str:
    r0 = rows[0] if rows else {}
    if case_id == "gold_v1_001":
        return f"2025年1月1日至2025年12月31日，订单状态为“已完成”的订单销售额合计为 {_fmt(r0['sales_amount'])} 元。"
    if case_id == "gold_v1_002":
        return (
            f"2025年11月30日当天（2025-11-30 00:00:00 至 2025-12-01 00:00:00 前）已完成订单的销售额为 "
            f"{_fmt(r0['sales_amount'])} 元；2025年12月1日起的订单未计入。"
        )
    if case_id == "gold_v1_003":
        return (
            f"2026年11月已完成订单销售额为 {_fmt(r0['sales_amount'])} 元，已完成订单数量为 {r0['order_count']} 单，"
            f"平均订单金额为 {_fmt(r0['avg_order_amount'])} 元/单（销售额 ÷ 订单数量，保留 2 位小数）。"
        )
    if case_id == "gold_v1_004":
        body = "；".join(f"{r['month']} {_fmt(r['sales_amount'])} 元" for r in rows)
        hi = max(rows, key=lambda r: r["sales_amount"])
        lo = min(rows, key=lambda r: r["sales_amount"])
        return (
            f"2025年各月已完成订单销售额分别为：{body}。其中 {hi['month']} 最高（{_fmt(hi['sales_amount'])} 元），"
            f"{lo['month']} 最低（{_fmt(lo['sales_amount'])} 元）。"
        )
    if case_id == "gold_v1_005":
        body = "；".join(
            f"{r['region']} 销售额 {_fmt(r['sales_amount'])} 元、订单数量 {r['order_count']} 单" for r in rows
        )
        return f"2026年各大区按销售额从高到低为：{body}。其中 {rows[0]['region']} 销售额最高，{rows[-1]['region']} 最低。"
    if case_id == "gold_v1_006":
        return "2025年各会员等级销售额从高到低为：" + "；".join(
            f"{r['user_level']} {_fmt(r['sales_amount'])} 元" for r in rows
        ) + "。"
    if case_id == "gold_v1_007":
        body = "；".join(
            f"{r['channel_type']} 销售额 {_fmt(r['sales_amount'])} 元、订单数量 {r['order_count']} 单" for r in rows
        )
        return f"2026年各渠道类型按销售额从高到低为：{body}。"
    if case_id == "gold_v1_008":
        body = "；".join(f"{r['category_level1']} {_fmt(r['product_sales_amount'])} 元" for r in rows)
        return (
            f"2025年各一级类目商品销售额（商品明细口径 SUM(fact_order_detail.total_sales_amount)，"
            f"限定已完成订单）从高到低为：{body}。订单状态与支付时间条件通过 fact_order 关联过滤，"
            f"未将订单实付金额与明细行重复累加。"
        )
    if case_id == "gold_v1_009":
        body = "；".join(f"{r['province']} {_fmt(r['sales_amount'])} 元" for r in rows)
        return f"2025年各省份用户（dim_user.province）的已完成订单销售额从高到低为：{body}。"
    if case_id == "gold_v1_010":
        body = "；".join(f"{r['promo_type']} {_fmt(r['sales_amount'])} 元" for r in rows)
        return (
            f"2026年各促销类型按已完成订单销售额从高到低为：{body}。其中“无优惠”为 promo_type 的真实枚举值，"
            f"代表未参与促销活动的订单，已作为独立分组保留。"
        )
    if case_id in {"gold_v1_011", "gold_v1_020"}:
        label = "同比" if case_id == "gold_v1_011" else "同比"
        change = "增加" if r0["yoy_change_amount"] >= 0 else "减少"
        trend = r0["yoy_direction"]
        rate = r0["yoy_growth_rate_pct"]
        return (
            f"本期销售额 {_fmt(r0['current_sales_amount'])} 元，基期销售额 {_fmt(r0['base_sales_amount'])} 元，"
            f"{label}{change} {_fmt(abs(r0['yoy_change_amount']))} 元，同比增长率为 {rate:+.2f}%，方向为“{trend}”。"
        )
    if case_id == "gold_v1_012":
        change = "增加" if r0["mom_change_amount"] >= 0 else "减少"
        return (
            f"2026年3月销售额 {_fmt(r0['current_sales_amount'])} 元，2026年2月销售额 {_fmt(r0['base_sales_amount'])} 元，"
            f"环比{change} {_fmt(abs(r0['mom_change_amount']))} 元，环比增长率为 {r0['mom_growth_rate_pct']:+.2f}%，"
            f"方向为“{r0['mom_direction']}”。"
        )
    if case_id == "gold_v1_013":
        change = "增加" if r0["yoy_change_orders"] >= 0 else "减少"
        return (
            f"2026年第一季度已完成订单数量 {r0['current_order_count']} 单，2025年第一季度 {r0['base_order_count']} 单，"
            f"同比{change} {abs(r0['yoy_change_orders'])} 单，同比增长率为 {r0['yoy_growth_rate_pct']:+.2f}%，"
            f"方向为“{r0['yoy_direction']}”。"
        )
    if case_id == "gold_v1_014":
        return (
            f"2026年12月南昌新开业的4家门店当月已完成订单销售额合计 {_fmt(r0['current_sales_amount'])} 元；"
            f"2025年12月这4家门店尚未开业、没有订单记录，基期销售额为 NULL（无数据，不等同于 0 元销售额），"
            f"因此同比增长金额与增长率不可计算（输出 NULL），比较状态为“{r0['comparison_status']}”。"
        )
    if case_id == "gold_v1_015":
        body = "；".join(
            f"第{i}名 {r['store_name']}（{r['region']}，{r['channel_type']}）{_fmt(r['sales_amount'])} 元"
            for i, r in enumerate(rows, 1)
        )
        return f"2025年销售额最高的5家门店为：{body}。"
    if case_id == "gold_v1_016":
        body = "；".join(f"第{i}名 {r['city']} {r['order_count']} 单" for i, r in enumerate(rows, 1))
        return (
            f"2025年订单数量最多的10个城市为：{body}。其中石家庄与重庆均为 10300 单，按城市名称升序排列为第8、第9名；"
            f"第10名厦门与第11名成都均为 10297 单，按题目约定以城市名称升序取厦门进入前10，成都未进入结果。"
        )
    if case_id == "gold_v1_017":
        return (
            "2025年销售额超过1000万元的线下门店（channel_type 为“线下旗舰店”或“线下加盟店”）为 0 家，"
            "查询返回空结果（0 行）。空结果表示没有门店达到该阈值，不代表门店不存在。"
        )
    if case_id == "gold_v1_018":
        body = "；".join(f"{r['month']} {r['order_count']} 单" for r in rows)
        hi = max(rows, key=lambda r: r["order_count"])
        lo = min(rows, key=lambda r: r["order_count"])
        return (
            f"2025年各月已完成订单数量分别为：{body}。其中 {hi['month']} 最高（{hi['order_count']} 单），"
            f"{lo['month']} 最低（{lo['order_count']} 单）。"
        )
    if case_id == "gold_v1_019":
        return (
            f"2026年3月销售额前5城市中，销售额最低的是{r0['city']}，销售额为 {_fmt(r0['sales_amount'])} 元。"
        )
    raise KeyError(case_id)
