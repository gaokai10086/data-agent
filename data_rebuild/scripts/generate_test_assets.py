#!/usr/bin/env python3
"""Generate golden assets from CSV data.

本脚本只读取生成后的 CSV，用与标准 SQL 等价的确定性 Python 计算期望结果。
所有金额使用 Decimal，避免浮点误差；标准答案不在应用检索目录中。
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


def read(p: Path) -> list[dict]:
    with p.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def D(v) -> Decimal:
    return Decimal(str(v or "0"))


def q2(v: Decimal) -> float:
    return float(v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def period_end(period: str) -> str:
    y, m = map(int, period.split("-"))
    return f"{y + 1:04d}-01-01" if m == 12 else f"{y:04d}-{m + 1:02d}-01"


def load(directory: Path):
    tables = {n: read(directory / f"{n}.csv") for n in [
        "fact_order", "fact_order_detail", "dim_store", "dim_product", "dim_user",
    ]}
    orders = tables["fact_order"]
    details = tables["fact_order_detail"]
    stores = {r["store_id"]: r for r in tables["dim_store"]}
    products = {r["product_id"]: r for r in tables["dim_product"]}

    completed = [o for o in orders if o["order_status"] == "已完成"]
    detail_by_order = defaultdict(list)
    for d in details:
        detail_by_order[d["order_sn"]].append(d)
    return completed, detail_by_order, stores, products


def in_period(pay_time: str, period: str) -> bool:
    return period + "-01" <= pay_time < period_end(period)


def month_gmv(completed, period: str) -> Decimal:
    return sum((D(o["pay_amount"]) for o in completed if in_period(o["pay_time"], period)), Decimal("0"))


def month_orders(completed, period: str) -> int:
    return len({o["order_sn"] for o in completed if in_period(o["pay_time"], period)})


def dim_gmv(completed, stores, period: str, attr: str, member: str | None = None) -> dict[str, Decimal]:
    out = defaultdict(Decimal)
    for o in completed:
        if not in_period(o["pay_time"], period):
            continue
        value = stores[o["store_id"]][attr]
        if member is None or value == member:
            out[value] += D(o["pay_amount"])
    return dict(out)


def brand_gmv(completed, detail_by_order, products, period: str, brand: str) -> Decimal:
    total = Decimal("0")
    seen = set()
    for o in completed:
        if not in_period(o["pay_time"], period):
            continue
        for d in detail_by_order.get(o["order_sn"], []):
            key = (o["order_sn"], d["detail_id"])
            if key in seen:
                continue
            seen.add(key)
            if products[d["product_id"]]["brand"] == brand:
                total += D(d["total_sales_amount"])
    return total


def mysql_month(period: str) -> tuple[str, str]:
    return f"'{period}-01'", f"'{period_end(period)}'"


def build_goldens(completed, detail_by_order, stores, products) -> list[dict]:
    cases: list[dict] = []

    def add(cid, question, sql, rows, tol=0.01):
        cases.append({"id": cid, "question": question, "sql": sql,
                      "expected_result": rows, "tolerance": tol, "status": "pending"})

    # 1. 基础年度指标
    for y in (2025, 2026):
        year_sales = sum((D(o["pay_amount"]) for o in completed if o["pay_time"].startswith(str(y))), Decimal("0"))
        rows = [{"year": y, "sales_amount": q2(year_sales)}]
        add(f"basic_year_{y}", f"{y}年已完成订单销售额是多少？",
            f"SELECT SUM(pay_amount) AS sales_amount FROM fact_order WHERE order_status='已完成' AND pay_time>='{y}-01-01' AND pay_time<'{y + 1}-01-01'", rows)

    # 2. 城市指标
    for city in ("北京", "上海"):
        rows = [{"city": city, "sales_amount": q2(sum((D(o['pay_amount']) for o in completed
                 if o['pay_time'].startswith('2026') and stores[o['store_id']]['city'] == city), Decimal('0')))}]
        add(f"city_{city}", f"2026年{city}销售额是多少？",
            f"SELECT SUM(fo.pay_amount) AS sales_amount FROM fact_order fo JOIN dim_store ds ON fo.store_id=ds.store_id WHERE fo.order_status='已完成' AND ds.city='{city}' AND fo.pay_time>='2026-01-01' AND fo.pay_time<'2027-01-01'", rows)

    # 3. 月度客单价
    for i, p in enumerate(["2025-03", "2025-06", "2025-09", "2025-12", "2026-03", "2026-06", "2026-09", "2026-11"]):
        gmv = month_gmv(completed, p)
        n = month_orders(completed, p)
        aov = (gmv / Decimal(n)).quantize(Decimal("0.01")) if n else Decimal("0")
        add(f"aov_{i + 1:02d}", f"{p}平均客单价是多少？",
            f"SELECT SUM(pay_amount)/COUNT(DISTINCT order_sn) AS avg_order_amount FROM fact_order WHERE order_status='已完成' AND pay_time>='{p}-01' AND pay_time<'{period_end(p)}'",
            [{"period": p, "avg_order_amount": q2(aov)}])

    # 4. 排名分析
    for i, (attr, col, question_zh) in enumerate([
        ("region", "region", "2026年8月各大区销售额排名"),
        ("channel_type", "channel_type", "2026年8月各渠道销售额排名"),
        ("city", "city", "2026年8月各城市销售额排名"),
        ("store_name", "store_name", "2026年8月各门店销售额Top10"),
    ]):
        d = dim_gmv(completed, stores, "2026-08", attr)
        ranked = sorted(d.items(), key=lambda kv: kv[1], reverse=True)[:10 if attr == "store_name" else 5]
        rows = [{"member": k, "sales_amount": q2(v)} for k, v in ranked]
        limit = "LIMIT 10" if attr == "store_name" else "LIMIT 5"
        add(f"rank_{i + 1:02d}", question_zh,
            f"SELECT ds.{col} AS member, SUM(fo.pay_amount) AS sales_amount FROM fact_order fo JOIN dim_store ds ON fo.store_id=ds.store_id WHERE fo.order_status='已完成' AND fo.pay_time>='2026-08-01' AND fo.pay_time<'2026-09-01' GROUP BY ds.{col} ORDER BY sales_amount DESC {limit}", rows)

    # 5. 同比环比
    for i, (cur, prev) in enumerate([("2026-08", "2025-08"), ("2026-11", "2025-11"), ("2025-07", "2025-06"), ("2026-03", "2026-02")]):
        a, b = month_gmv(completed, cur), month_gmv(completed, prev)
        rows = [{"current_period": cur, "base_period": prev, "current_sales": q2(a), "base_sales": q2(b), "delta_sales": q2(a - b)}]
        add(f"change_{i + 1:02d}", f"{cur}相比{prev}销售额变化多少？",
            f"SELECT SUM(CASE WHEN pay_time>='{cur}-01' AND pay_time<'{period_end(cur)}' THEN pay_amount ELSE 0 END) AS current_sales, SUM(CASE WHEN pay_time>='{prev}-01' AND pay_time<'{period_end(prev)}' THEN pay_amount ELSE 0 END) AS base_sales FROM fact_order WHERE order_status='已完成'", rows)

    # 6. 品牌 Join
    for i, (p, brand) in enumerate([("2025-06", "华为"), ("2025-11", "苹果"), ("2026-05", "三只松鼠"), ("2026-08", "苹果")]):
        rows = [{"period": p, "brand": brand, "sales_amount": q2(brand_gmv(completed, detail_by_order, products, p, brand))}]
        add(f"brand_{i + 1:02d}", f"{p}{brand}品牌销售额是多少？",
            f"SELECT SUM(d.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail d ON fo.order_sn=d.order_sn JOIN dim_product p ON d.product_id=p.product_id WHERE fo.order_status='已完成' AND p.brand='{brand}' AND fo.pay_time>='{p}-01' AND fo.pay_time<'{period_end(p)}'", rows)

    # 7. 类目 Join
    for i, (p, cat) in enumerate([("2026-06", "手机数码"), ("2026-08", "食品饮料"), ("2026-11", "家用电器"), ("2025-11", "服装服饰")]):
        total = Decimal("0")
        seen = set()
        for o in completed:
            if not in_period(o["pay_time"], p):
                continue
            for d in detail_by_order.get(o["order_sn"], []):
                key = (o["order_sn"], d["detail_id"])
                if key in seen:
                    continue
                seen.add(key)
                if products[d["product_id"]]["category_level1"] == cat:
                    total += D(d["total_sales_amount"])
        add(f"category_{i + 1:02d}", f"{p}{cat}类目销售额是多少？",
            f"SELECT SUM(d.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail d ON fo.order_sn=d.order_sn JOIN dim_product p ON d.product_id=p.product_id WHERE fo.order_status='已完成' AND p.category_level1='{cat}' AND fo.pay_time>='{p}-01' AND fo.pay_time<'{period_end(p)}'", [{"period": p, "category": cat, "sales_amount": q2(total)}])

    # 8. 订单量
    for i, p in enumerate(["2025-01", "2025-04", "2025-08", "2026-01", "2026-04", "2026-08", "2026-11"]):
        n = month_orders(completed, p)
        add(f"order_{i + 1:02d}", f"{p}已完成订单量是多少？",
            f"SELECT COUNT(DISTINCT order_sn) AS order_count FROM fact_order WHERE order_status='已完成' AND pay_time>='{p}-01' AND pay_time<'{period_end(p)}'", [{"period": p, "order_count": n}])

    # 9. 空值/零值与过滤
    add("null_zero_01", "2024年12月已完成订单的销售额是多少？（无数据区间）",
        "SELECT COALESCE(SUM(pay_amount),0) AS sales_amount FROM fact_order WHERE order_status='已完成' AND pay_time>='2024-12-01' AND pay_time<'2025-01-01'",
        [{"sales_amount": 0.0}])
    add("null_zero_02", "2026年12月南昌新门店销售额是多少？",
        "SELECT COALESCE(SUM(fo.pay_amount),0) AS sales_amount FROM fact_order fo JOIN dim_store ds ON fo.store_id=ds.store_id WHERE fo.order_status='已完成' AND ds.city='南昌' AND fo.pay_time>='2026-12-01' AND fo.pay_time<'2027-01-01'",
        [{"sales_amount": q2(sum((D(o['pay_amount']) for o in completed if o['pay_time'].startswith('2026-12') and stores[o['store_id']]['city'] == '南昌'), Decimal('0')))}])

    # 10. 补齐到 50 条（保证问题不重复）
    seen_questions = {case["question"] for case in cases}
    all_months = [f"{y:04d}-{m:02d}" for y in (2025, 2026) for m in range(1, 13)]
    m_idx = 0
    while len(cases) < 50:
        p = all_months[m_idx % len(all_months)]
        m_idx += 1
        question = f"{p}销售额与订单量分别是多少？"
        if question in seen_questions:
            continue
        seen_questions.add(question)
        gmv, n = month_gmv(completed, p), month_orders(completed, p)
        add(f"coverage_{len(cases) + 1:02d}", question,
            f"SELECT SUM(pay_amount) AS sales_amount, COUNT(DISTINCT order_sn) AS order_count FROM fact_order WHERE order_status='已完成' AND pay_time>='{p}-01' AND pay_time<'{period_end(p)}'",
            [{"period": p, "sales_amount": q2(gmv), "order_count": n}])
    return cases[:50]


def build_anomaly_scenarios(completed, detail_by_order, stores, products, manifest: dict) -> list[dict]:
    scenarios: list[dict] = []
    monthly = {p: month_gmv(completed, p) for p in [f"{y:04d}-{m:02d}" for y in (2025, 2026) for m in range(1, 13)]}
    monthly_orders = {p: month_orders(completed, p) for p in monthly}

    attr_map = {"channel": "channel_type", "region": "region", "city": "city", "store": "store_name"}

    for ev in manifest["events"]:
        t, c = ev["target"], ev["comparison"]
        base, cur = monthly[c], monthly[t]
        nb, nu = monthly_orders[c], monthly_orders[t]
        delta = cur - base
        rate = (delta / base * 100) if base else None
        attr = attr_map.get(ev["start_dimension"])
        base_dim = dim_gmv(completed, stores, c, attr)
        cur_dim = dim_gmv(completed, stores, t, attr)
        contribs = []
        for member in sorted(set(base_dim) | set(cur_dim), key=lambda m: cur_dim.get(m, Decimal(0)) - base_dim.get(m, Decimal(0))):
            b, u = base_dim.get(member, Decimal(0)), cur_dim.get(member, Decimal(0))
            contribs.append({"member": member, "base_gmv": q2(b), "current_gmv": q2(u), "delta_gmv": q2(u - b)})
        # 对称 Shapley 拆解
        if nb and nu:
            a0, a1 = base / Decimal(nb), cur / Decimal(nu)
            dn, da = Decimal(nu - nb), a1 - a0
            qn = dn * (a0 + a1) / 2
            qa = da * (Decimal(nb) + Decimal(nu)) / 2
            decomp = {"order_count_base": nb, "order_count_current": nu,
                      "avg_order_amount_base": q2(a0), "avg_order_amount_current": q2(a1),
                      "order_count_contribution": q2(qn), "avg_order_amount_contribution": q2(qa),
                      "reconciles": abs((qn + qa) - delta) <= Decimal("0.01")}
        else:
            decomp = {"order_count_base": nb, "order_count_current": nu, "decomposition": "unavailable"}
        scenarios.append({
            "scenario_id": f"ANOM_{len(scenarios) + 1:02d}",
            "event_id": ev["id"], "scenario_type": ev["scenario"],
            "business_question": f"为什么{t}销售额相比{c}发生变化？",
            "current_period": t, "comparison_period": c,
            "scope": {}, "start_dimension": ev["start_dimension"],
            "base_gmv": q2(base), "current_gmv": q2(cur),
            "gmv_delta": q2(delta), "gmv_change_rate": q2(rate) if rate is not None else None,
            "expected_direction": "decrease" if delta < 0 else ("increase" if delta > 0 else "unchanged"),
            "contributions": contribs, "decomposition": decomp,
            "business_event": ev["note"],
        })

    # 品牌下降（来自 EV06 的品牌子句）
    apple_b, apple_c = brand_gmv(completed, detail_by_order, products, "2025-06", "苹果"), brand_gmv(completed, detail_by_order, products, "2026-06", "苹果")
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "EV06", "scenario_type": "brand_volume_decline",
        "business_question": "为什么2026年6月苹果品牌销售额相比2025年6月下降？",
        "current_period": "2026-06", "comparison_period": "2025-06", "scope": {"brand": "苹果"}, "start_dimension": "brand",
        "base_gmv": q2(apple_b), "current_gmv": q2(apple_c), "gmv_delta": q2(apple_c - apple_b),
        "gmv_change_rate": q2((apple_c - apple_b) / apple_b * 100) if apple_b else None,
        "expected_direction": "decrease", "contributions": [], "decomposition": {},
        "business_event": "苹果重点商品供给下降并调价",
    })

    # 变化不明显：在相邻月份（环比）中找变化率绝对值最小的一对
    adjacent = []
    for y in (2025, 2026):
        for m in range(2, 13):
            cur = f"{y:04d}-{m:02d}"
            prev = f"{y:04d}-{m - 1:02d}"
            adjacent.append((cur, prev))
    a, b = min(adjacent, key=lambda ab: abs((monthly[ab[0]] - monthly[ab[1]]) / monthly[ab[1]] if monthly[ab[1]] else Decimal("0")))
    ba, cu = monthly[b], monthly[a]
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "none", "scenario_type": "no_significant_change",
        "business_question": f"为什么{a}销售额相比{b}没有明显变化？",
        "current_period": a, "comparison_period": b, "scope": {}, "start_dimension": "channel",
        "base_gmv": q2(ba), "current_gmv": q2(cu), "gmv_delta": q2(cu - ba),
        "gmv_change_rate": q2((cu - ba) / ba * 100) if ba else None,
        "expected_direction": "unchanged" if cu == ba else ("decrease" if cu < ba else "increase"),
        "contributions": [], "decomposition": {}, "business_event": "无特殊事件",
    })

    # 累计下降贡献覆盖率达到 80%（EV10 多区域下降）
    region_base = dim_gmv(completed, stores, "2025-10", "region")
    region_cur = dim_gmv(completed, stores, "2026-10", "region")
    neg = sorted(((m, region_cur.get(m, Decimal(0)) - region_base.get(m, Decimal(0)))
                  for m in set(region_base) | set(region_cur)
                  if region_cur.get(m, Decimal(0)) - region_base.get(m, Decimal(0)) < 0),
                 key=lambda x: abs(x[1]), reverse=True)
    total_neg = sum((abs(d) for _, d in neg), Decimal(0))
    cum = Decimal(0)
    coverage_rows = []
    for member, d in neg:
        cum += abs(d)
        coverage_rows.append({"member": member, "delta_gmv": q2(d),
                              "cumulative_coverage": q2(cum / total_neg * 100) if total_neg else 0.0})
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "EV10", "scenario_type": "cumulative_coverage_80",
        "business_question": "2026年10月销售额下降，哪些区域的累计贡献覆盖率达到80%？",
        "current_period": "2026-10", "comparison_period": "2025-10", "scope": {}, "start_dimension": "region",
        "base_gmv": q2(monthly["2025-10"]), "current_gmv": q2(monthly["2026-10"]),
        "gmv_delta": q2(monthly["2026-10"] - monthly["2025-10"]),
        "gmv_change_rate": q2((monthly["2026-10"] - monthly["2025-10"]) / monthly["2025-10"] * 100),
        "expected_direction": "decrease", "coverage": coverage_rows, "decomposition": {},
        "business_event": "华东、华南两个大区需求回落",
    })

    # 环比（MoM）：2026-08 vs 2026-07
    mom_cur, mom_prev = "2026-08", "2026-07"
    mom_delta = monthly[mom_cur] - monthly[mom_prev]
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "none", "scenario_type": "month_over_month",
        "business_question": f"{mom_cur}销售额相比{mom_prev}环比变化多少？",
        "current_period": mom_cur, "comparison_period": mom_prev, "scope": {}, "start_dimension": "channel",
        "base_gmv": q2(monthly[mom_prev]), "current_gmv": q2(monthly[mom_cur]),
        "gmv_delta": q2(mom_delta), "gmv_change_rate": q2(mom_delta / monthly[mom_prev] * 100),
        "expected_direction": "decrease" if mom_delta < 0 else ("increase" if mom_delta > 0 else "unchanged"),
        "contributions": [], "decomposition": {}, "business_event": "线上商城补贴结束（环比）",
    })

    # 用户认为下降但实际增长（2026-02，AOV 上升）
    a, b = "2026-02", "2025-02"
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "EV02", "scenario_type": "perceived_decline_actual_increase",
        "business_question": "2026年2月销售额为什么下降了？",
        "current_period": a, "comparison_period": b, "scope": {}, "start_dimension": "channel",
        "base_gmv": q2(monthly[b]), "current_gmv": q2(monthly[a]), "gmv_delta": q2(monthly[a] - monthly[b]),
        "gmv_change_rate": q2((monthly[a] - monthly[b]) / monthly[b] * 100),
        "expected_direction": "increase", "contributions": [], "decomposition": {}, "business_event": "问题前提与数据方向相反",
    })

    # 用户认为增长但实际下降（2026-01）
    a, b = "2026-01", "2025-01"
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "EV01", "scenario_type": "perceived_increase_actual_decrease",
        "business_question": "2026年1月销售额为什么上涨了？",
        "current_period": a, "comparison_period": b, "scope": {}, "start_dimension": "channel",
        "base_gmv": q2(monthly[b]), "current_gmv": q2(monthly[a]), "gmv_delta": q2(monthly[a] - monthly[b]),
        "gmv_change_rate": q2((monthly[a] - monthly[b]) / monthly[b] * 100),
        "expected_direction": "decrease", "contributions": [], "decomposition": {}, "business_event": "问题前提与数据方向相反",
    })

    # 基期 GMV 为零：新门店 2026-12 vs 2025-12（2025-12 尚无该店）
    nanchang_26 = dim_gmv(completed, stores, "2026-12", "city").get("南昌", Decimal(0))
    nanchang_25 = dim_gmv(completed, stores, "2025-12", "city").get("南昌", Decimal(0))
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "EV14", "scenario_type": "base_gmv_zero",
        "business_question": "为什么2026年12月南昌销售额相比2025年12月增长？",
        "current_period": "2026-12", "comparison_period": "2025-12", "scope": {"city": "南昌"}, "start_dimension": "store",
        "base_gmv": q2(nanchang_25), "current_gmv": q2(nanchang_26), "gmv_delta": q2(nanchang_26 - nanchang_25),
        "gmv_change_rate": None, "expected_direction": "increase", "contributions": [], "decomposition": {},
        "business_event": "南昌四家新门店于2026年12月开业",
    })

    # 对比时间范围无数据
    scenarios.append({
        "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "none", "scenario_type": "comparison_no_data",
        "business_question": "2026年11月销售额相比2024年11月变化多少？",
        "current_period": "2026-11", "comparison_period": "2024-11", "scope": {}, "start_dimension": "channel",
        "base_gmv": 0.0, "current_gmv": q2(monthly["2026-11"]), "gmv_delta": None, "gmv_change_rate": None,
        "expected_direction": "no_data", "contributions": [], "decomposition": {}, "business_event": "对比周期无数据",
    })

    # 同比上涨但环比下降、同比下降但环比上涨
    def yoy(cur):
        prev_year = f"{int(cur[:4]) - 1:04d}-{cur[5:]}"
        return (monthly[cur] - monthly[prev_year]) / monthly[prev_year] * 100
    yoy_up_mom_down = yoy_down_mom_up = None
    for cur in sorted(monthly):
        if cur.startswith("2026") and cur != "2026-12":
            m = int(cur[5:]); prev = f"2026-{m - 1:02d}" if m > 1 else None
            if prev is None:
                continue
            y = yoy(cur); mom = (monthly[cur] - monthly[prev]) / monthly[prev] * 100
            if y > 0 and mom < 0 and yoy_up_mom_down is None:
                yoy_up_mom_down = (cur, prev, y, mom)
            if y < 0 and mom > 0 and yoy_down_mom_up is None:
                yoy_down_mom_up = (cur, prev, y, mom)
    for kind, pair in [("yoy_up_mom_down", yoy_up_mom_down), ("yoy_down_mom_up", yoy_down_mom_up)]:
        if pair:
            cur, prev, y, mom = pair
            prev_year = f"{int(cur[:4]) - 1:04d}-{cur[5:]}"
            scenarios.append({
                "scenario_id": f"ANOM_{len(scenarios) + 1:02d}", "event_id": "none", "scenario_type": kind,
                "business_question": f"{cur}同比与环比方向相反，如何解释？",
                "current_period": cur, "comparison_period": prev_year, "scope": {}, "start_dimension": "channel",
                "base_gmv": q2(monthly[prev_year]), "current_gmv": q2(monthly[cur]),
                "gmv_delta": q2(monthly[cur] - monthly[prev_year]), "gmv_change_rate": q2(y),
                "expected_direction": "decrease" if y < 0 else "increase", "contributions": [], "decomposition": {},
                "business_event": "同比与环比方向相反", "mom_change_rate": q2(mom), "mom_period": prev,
            })
    return scenarios


def main(dataset: str):
    directory = Path(dataset)
    manifest = json.loads((directory / "manifest.json").read_text())
    completed, detail_by_order, stores, products = load(directory)

    goldens = build_goldens(completed, detail_by_order, stores, products)
    (directory / "intelligent_query_goldens.jsonl").write_text(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in goldens), encoding="utf-8")

    scenarios = build_anomaly_scenarios(completed, detail_by_order, stores, products, manifest)
    (directory / "anomaly_scenarios.json").write_text(
        json.dumps(scenarios, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"golden_questions": len(goldens), "anomaly_scenarios": len(scenarios)}, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True)
    a = ap.parse_args()
    main(a.dataset)
