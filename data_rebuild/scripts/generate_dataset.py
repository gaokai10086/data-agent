#!/usr/bin/env python3
"""Deterministic retail DW generator v2.

与 v1 的区别：
1. 门店维度可控：20 城 x 6 店 = 120 家，每城 2 自营 + 2 商城 + 1 旗舰 + 1 加盟，
   使渠道/大区/城市/门店四级路径可被精确定位。
2. 加入逐年增长趋势，同比(2026-X vs 2025-X)时季节自动抵消，异动事件可被 SQL 独立验证。
3. 事件改为「目标月 + 若干维度子句」，子句按 AND 匹配、连乘生效，可表达逐层下钻的
   异动结构；事件只作用于目标月，避免污染其他月份。
4. 只写 CSV，不连接 MySQL。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

SEED = 20261203

# region -> [(city, province)]
REGIONS = [
    ("华东", [("上海", "上海"), ("杭州", "浙江"), ("南京", "江苏"), ("苏州", "江苏")]),
    ("华北", [("北京", "北京"), ("天津", "天津"), ("石家庄", "河北"), ("太原", "山西")]),
    ("华南", [("广州", "广东"), ("深圳", "广东"), ("厦门", "福建"), ("海口", "海南")]),
    ("华西", [("成都", "四川"), ("重庆", "重庆"), ("西安", "陕西"), ("昆明", "云南")]),
    ("华中", [("武汉", "湖北"), ("长沙", "湖南"), ("郑州", "河南"), ("南昌", "江西")]),
]

CHANNELS = ["线上自营", "线上商城", "线下旗舰店", "线下加盟店"]
# 每城 6 家门店的渠道排布（i%6）
CITY_CHANNELS = ["线上自营", "线上自营", "线上商城", "线上商城", "线下旗舰店", "线下加盟店"]

BRANDS = [
    "华为", "苹果", "小米", "荣耀", "vivo", "美的", "海尔", "格力", "容声", "苏泊尔",
    "耐克", "阿迪达斯", "李宁", "安踏", "三只松鼠", "百草味", "蒙牛", "伊利",
    "农夫山泉", "元气森林", "尤尼克斯", "迪卡侬", "九阳", "飞利浦", "戴森", "特步", "蕉内",
]

CATEGORIES = [
    ("手机数码", "智能手机", 4200), ("手机数码", "数码配件", 380),
    ("家用电器", "大家电", 2800), ("家用电器", "厨房电器", 420),
    ("服装服饰", "运动鞋", 520), ("服装服饰", "休闲服", 260),
    ("食品饮料", "零食坚果", 90), ("食品饮料", "乳品冲饮", 75),
    ("运动户外", "球类运动", 390), ("运动户外", "野营装备", 620),
]

PROMOS = [
    ("PRM001", "常态无优惠", "无优惠", 1.00),
    ("PRM002", "春季焕新季", "直降打折", 0.90),
    ("PRM003", "618年中狂欢", "满减券", 0.82),
    ("PRM004", "暑期会员促销", "满减券", 0.88),
    ("PRM005", "双11巅峰大促", "直降打折", 0.78),
    ("PRM006", "双12返场", "直降打折", 0.84),
    ("PRM007", "周末会员日", "满减券", 0.93),
    ("PRM008", "直播秒杀", "秒杀促销", 0.72),
]

# 每个事件只在 target 月生效；comparison 只记录标准答案的对比月。
# clause 的键：channel / region / city / stores / brand，多个键之间 AND，连乘生效。
# 为保证异动场景互不污染，11 个事件分别落在 2026-01 至 2026-11 各一个月，
# 品牌下降并入 6 月（与多门店下降正交），环比与边缘场景由标准答案从数据派生。
EVENTS = [
    {"id": "EV01", "target": "2026-01", "comparison": "2025-01",
     "scenario": "decomposition_both_down", "start_dimension": "channel",
     "clauses": [{"channel": "线上商城", "volume": 0.58, "aov": 0.90}],
     "note": "线上商城大促结束，订单量与客单价同时下降"},
    {"id": "EV02", "target": "2026-02", "comparison": "2025-02",
     "scenario": "decomposition_aov_up", "start_dimension": "channel",
     "clauses": [{"channel": "线下旗舰店", "volume": 0.96, "aov": 1.16}],
     "note": "旗舰店商品结构升级，客单价上升"},
    {"id": "EV03", "target": "2026-03", "comparison": "2025-03",
     "scenario": "no_single_dominant", "start_dimension": "channel",
     "clauses": [{"channel": "线上自营", "volume": 0.90, "aov": 1.0},
                 {"channel": "线上商城", "volume": 0.88, "aov": 1.0},
                 {"channel": "线下旗舰店", "volume": 0.91, "aov": 1.0},
                 {"channel": "线下加盟店", "volume": 0.89, "aov": 1.0}],
     "note": "四个渠道同步小幅下滑，无单一主导因素"},
    {"id": "EV04", "target": "2026-04", "comparison": "2025-04",
     "scenario": "positive_channel", "start_dimension": "channel",
     "clauses": [{"channel": "线上自营", "volume": 1.38, "aov": 1.06}],
     "note": "线上自营新品上线，销售明显上涨"},
    {"id": "EV05", "target": "2026-05", "comparison": "2025-05",
     "scenario": "offset_contributions", "start_dimension": "region",
     "clauses": [{"region": "华东", "volume": 0.70, "aov": 1.0},
                 {"region": "华南", "volume": 0.72, "aov": 1.0},
                 {"region": "华西", "volume": 1.35, "aov": 1.0},
                 {"region": "华北", "volume": 1.28, "aov": 1.0}],
     "note": "华东华南下降、华西华北增长，正负贡献相互抵消"},
    {"id": "EV06", "target": "2026-06", "comparison": "2025-06",
     "scenario": "multi_store_and_brand_decline", "start_dimension": "store",
     "clauses": [{"stores": ["S0040", "S0085", "S0103"], "volume": 0.35, "aov": 1.0},
                 {"brand": "苹果", "volume": 0.60, "aov": 0.94}],
     "note": "三处门店同步装修，同时苹果品牌供给下降"},
    {"id": "EV07", "target": "2026-07", "comparison": "2025-07",
     "scenario": "single_city_decline", "start_dimension": "city",
     "clauses": [{"city": "上海", "volume": 0.40, "aov": 0.92}],
     "note": "上海核心门店改造，城市销售集中下滑"},
    {"id": "EV08", "target": "2026-08", "comparison": "2025-08",
     "scenario": "single_channel_decline", "start_dimension": "channel",
     "clauses": [{"channel": "线上商城", "volume": 0.58, "aov": 1.0}],
     "note": "线上商城平台补贴结束，订单量明显下滑"},
    {"id": "EV09", "target": "2026-09", "comparison": "2025-09",
     "scenario": "multi_channel_decline", "start_dimension": "channel",
     "clauses": [{"channel": "线上商城", "volume": 0.82, "aov": 1.0},
                 {"channel": "线下加盟店", "volume": 0.68, "aov": 1.0}],
     "note": "商城与加盟渠道同步走弱"},
    {"id": "EV10", "target": "2026-10", "comparison": "2025-10",
     "scenario": "multi_region_decline", "start_dimension": "region",
     "clauses": [{"region": "华东", "volume": 0.80, "aov": 1.0},
                 {"region": "华南", "volume": 0.72, "aov": 1.0}],
     "note": "华东、华南两个大区需求回落"},
    {"id": "EV11", "target": "2026-11", "comparison": "2025-11",
     "scenario": "full_drilldown", "start_dimension": "channel",
     "clauses": [{"channel": "线上商城", "volume": 0.72, "aov": 1.0},
                 {"channel": "线上商城", "region": "华东", "volume": 0.55, "aov": 1.0},
                 {"channel": "线上商城", "region": "华东", "city": "上海", "volume": 0.45, "aov": 0.94},
                 {"stores": ["S0003", "S0004"], "volume": 0.18, "aov": 1.0}],
     "note": "商城渠道下滑，集中在华东上海两家商城门店"},
]

NEW_STORE_OPEN_DATE = date(2026, 12, 1)
NEW_STORE_IDS = {"S0117", "S0118", "S0119", "S0120"}


def money(v) -> str:
    return str(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def month_iter(start=date(2025, 1, 1), end=date(2026, 12, 1)):
    cur = start
    while cur <= end:
        yield cur.strftime("%Y-%m"), cur
        cur = date(cur.year + (cur.month == 12), 1 if cur.month == 12 else cur.month + 1, 1)


def clause_matches(clause: dict, *, channel=None, region=None, city=None, store_id=None, brand=None) -> bool:
    if "channel" in clause and clause["channel"] != channel:
        return False
    if "region" in clause and clause["region"] != region:
        return False
    if "city" in clause and clause["city"] != city:
        return False
    if "stores" in clause and store_id not in clause["stores"]:
        return False
    if "brand" in clause and clause["brand"] != brand:
        return False
    return True


def store_multiplier(event, store, period) -> tuple[float, float]:
    if event is None or event["target"] != period:
        return 1.0, 1.0
    volume, aov = 1.0, 1.0
    for clause in event["clauses"]:
        if "brand" in clause:
            continue
        if clause_matches(clause, channel=store["channel_type"], region=store["region"],
                          city=store["city"], store_id=store["store_id"]):
            volume *= clause.get("volume", 1.0)
            aov *= clause.get("aov", 1.0)
    return volume, aov


def brand_multiplier(event, brand, period) -> tuple[float, float]:
    if event is None or event["target"] != period:
        return 1.0, 1.0
    volume, aov = 1.0, 1.0
    for clause in event["clauses"]:
        if "brand" not in clause:
            continue
        if clause_matches(clause, brand=brand):
            volume *= clause.get("volume", 1.0)
            aov *= clause.get("aov", 1.0)
    return volume, aov


def build_dimensions(rng, user_count=3000, product_count=240, store_count=120):
    cities = [(region, city, prov) for region, items in REGIONS for city, prov in items]
    stores = []
    for i in range(store_count):
        city_index = i // 6
        local_index = i % 6
        region, city, province = cities[city_index]
        channel = CITY_CHANNELS[local_index]
        store_id = f"S{i + 1:04d}"
        opened = NEW_STORE_OPEN_DATE if store_id in NEW_STORE_IDS else date(2024, 6, 1)
        stores.append({
            "store_id": store_id,
            "store_name": f"{city}{channel}{local_index + 1}号店",
            "channel_type": channel,
            "region": region,
            "city": city,
            "manager_name": f"店长{i + 1:03d}",
            "opened_date": opened.isoformat(),
        })

    products = []
    for i in range(product_count):
        cat, sub, base = CATEGORIES[i % len(CATEGORIES)]
        brand = BRANDS[i % len(BRANDS)]
        factor = 0.78 + (i % 9) * 0.06
        price = round(base * factor, 2)
        products.append({
            "product_id": f"SKU{i + 1:04d}",
            "product_name": f"{brand}{sub}{i + 1:03d}",
            "category_level1": cat,
            "category_level2": sub,
            "brand": brand,
            "market_price": money(price),
            "cost_price": money(price * 0.62),
        })

    users = []
    city_list = [x[1] for x in cities]
    for i in range(user_count):
        city = city_list[i % len(city_list)]
        province = next(prov for _, c, prov in cities if c == city)
        created = date(2023, 1, 1) + timedelta(days=rng.randrange(730))
        users.append({
            "user_id": f"U{i + 1:06d}",
            "user_name": f"用户{i + 1:06d}",
            "gender": rng.choice(["男", "女"]),
            "age": rng.randint(18, 65),
            "city": city,
            "province": province,
            "user_level": rng.choices(["普通会员", "黄金会员", "白金会员", "钻石会员"], [.55, .28, .13, .04])[0],
            "register_channel": rng.choice(["App", "微信小程序", "网页端", "抖音直播间"]),
            "created_time": datetime.combine(created, datetime.min.time()).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return users, products, stores


def write_csv(path, rows, fields):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def generate(out, seed=SEED, orders_per_store_month=140):
    rng = random.Random(seed)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    users, products, stores = build_dimensions(rng)
    promotions = [{"promo_id": a, "promo_name": b, "promo_type": c, "discount_rate": money(d)}
                  for a, b, c, d in PROMOS]
    user_by_city = {c: [u for u in users if u["city"] == c]
                    for _, items in REGIONS for c, _ in items}
    event_by_period = {e["target"]: e for e in EVENTS}

    orders, details = [], []
    seq = 1
    detail_seq = 1
    for period, first in month_iter():
        days = (date(first.year + (first.month == 12), 1 if first.month == 12 else first.month + 1, 1) - first).days
        seasonal = {1: .88, 2: .82, 3: .96, 4: 1.00, 5: 1.08, 6: 1.26,
                    7: 1.08, 8: 1.00, 9: .96, 10: 1.02, 11: 1.46, 12: 1.22}[first.month]
        promo_bump = 1.18 if first.month in (6, 11, 12) else 1.0
        event = event_by_period.get(period)
        for store in stores:
            if date.fromisoformat(store["opened_date"]) > date(first.year, first.month, days):
                continue
            base = orders_per_store_month * seasonal * promo_bump \
                * (1 + ((int(store["store_id"][1:]) % 9) - 4) / 40)
            vm, _ = store_multiplier(event, store, period)
            count = max(0, int(round(base * vm)))
            # 同门店 + 同自然月使用同一随机种子：2025-X 与 2026-X 的订单结构一致，
            # 同比差异只来自事件，噪声不会稀释异动信号。
            r = random.Random(f"{seed}:{store['store_id']}:{first.month}")
            for _ in range(count):
                day = 1 + r.randrange(days)
                hour = r.randrange(9, 22)
                minute = r.randrange(60)
                pay_time = datetime(first.year, first.month, day, hour, minute, r.randrange(60))
                product_choices = r.sample(products, r.choices([1, 2, 3, 4], [.58, .25, .13, .04])[0])
                promo = r.choice(promotions)
                chosen, original, cost = [], Decimal("0"), Decimal("0")
                for p in product_choices:
                    bv, ba = brand_multiplier(event, p["brand"], period)
                    qty = r.choices([1, 2, 3], [.72, .23, .05])[0]
                    qty = max(0, int(round(qty * bv)))
                    if qty == 0:
                        continue
                    _, sa = store_multiplier(event, store, period)
                    unit = Decimal(p["market_price"]) * Decimal(str(sa)) * Decimal(str(ba)) \
                        * Decimal(str(r.uniform(.92, 1.0))) * Decimal(promo["discount_rate"])
                    unit = unit.quantize(Decimal("0.01"))
                    unit_cost = Decimal(p["cost_price"])
                    line = unit * qty
                    original += Decimal(p["market_price"]) * qty
                    cost += unit_cost * qty
                    chosen.append((p, qty, unit, unit_cost))
                if not chosen:
                    continue
                pay = sum((x[2] * x[1] for x in chosen), Decimal("0")).quantize(Decimal("0.01"))
                discount = (original - pay).quantize(Decimal("0.01"))
                status = r.choices(["已完成", "已发货", "已退款", "待付款", "已取消"],
                                   [.92, .025, .025, .02, .01])[0]
                order_sn = f"ORD{seq:09d}"
                seq += 1
                user = r.choice(user_by_city[store["city"]])
                orders.append({
                    "order_sn": order_sn, "user_id": user["user_id"], "store_id": store["store_id"],
                    "promo_id": promo["promo_id"], "total_sku_count": len(chosen),
                    "total_item_quantity": sum(x[1] for x in chosen),
                    "original_amount": money(original), "discount_amount": money(discount),
                    "pay_amount": money(pay), "order_status": status,
                    "pay_time": pay_time.strftime("%Y-%m-%d %H:%M:%S"),
                    "cancel_time": (pay_time + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
                    if status in {"已退款", "已取消"} else "",
                })
                for p, qty, unit, unit_cost in chosen:
                    sales = (unit * qty).quantize(Decimal("0.01"))
                    cst = (unit_cost * qty).quantize(Decimal("0.01"))
                    details.append({
                        "detail_id": detail_seq, "order_sn": order_sn, "product_id": p["product_id"],
                        "buy_quantity": qty, "unit_price": money(unit), "unit_cost": money(unit_cost),
                        "total_sales_amount": money(sales), "total_cost_amount": money(cst),
                        "gross_profit": money(sales - cst),
                    })
                    detail_seq += 1

    fields = {
        "dim_user": list(users[0]), "dim_product": list(products[0]),
        "dim_store": list(stores[0]), "dim_promotion": list(promotions[0]),
        "fact_order": list(orders[0]), "fact_order_detail": list(details[0]),
    }
    for name, rows in [("dim_user", users), ("dim_product", products), ("dim_store", stores),
                       ("dim_promotion", promotions), ("fact_order", orders),
                       ("fact_order_detail", details)]:
        write_csv(out / f"{name}.csv", rows, fields[name])

    manifest = {
        "version": "dw-retail-v2",
        "seed": seed,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date_range": ["2025-01-01", "2026-12-31"],
        "row_counts": {k: len(v) for k, v in [
            ("dim_user", users), ("dim_product", products), ("dim_store", stores),
            ("dim_promotion", promotions), ("fact_order", orders),
            ("fact_order_detail", details)]},
        "events": EVENTS,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    digest = hashlib.sha256()
    for p in sorted(out.glob("*.csv")):
        digest.update(p.read_bytes())
    (out / "SHA256SUM").write_text(digest.hexdigest() + "\n", encoding="utf-8")
    print(json.dumps(manifest["row_counts"], ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--orders-per-store-month", type=int, default=140)
    a = ap.parse_args()
    generate(a.output, a.seed, a.orders_per_store_month)
