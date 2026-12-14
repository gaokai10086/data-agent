#!/usr/bin/env python3
"""Run deterministic, database-independent checks over a generated dataset."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path


TABLES = [
    "dim_user",
    "dim_product",
    "dim_store",
    "dim_promotion",
    "fact_order",
    "fact_order_detail",
]
ALLOWED_ORDER_STATUSES = {"已完成", "已发货", "已退款", "待付款", "已取消"}


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def decimal(value: str | None) -> Decimal:
    return Decimal(value or "0")


def add_error(result: dict, name: str, value: int | bool | str) -> None:
    result["checks"][name] = value
    if value:
        result["errors"].append(name)


def run(dataset: str | Path, require_target_scale: bool = False) -> int:
    directory = Path(dataset)
    result = {"dataset": str(directory), "checks": {}, "errors": []}
    tables = {name: read_csv(directory / f"{name}.csv") for name in TABLES}

    for name, rows in tables.items():
        result["checks"][f"{name}_rows"] = len(rows)

    users = {row["user_id"] for row in tables["dim_user"]}
    products = {row["product_id"] for row in tables["dim_product"]}
    stores = {row["store_id"]: row for row in tables["dim_store"]}
    promotions = {row["promo_id"] for row in tables["dim_promotion"]}
    orders = tables["fact_order"]
    details = tables["fact_order_detail"]

    if not orders:
        result["errors"].append("fact_order_empty")
        result["checks"]["passed"] = False
        (directory / "quality_report.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1

    pay_times = [
        datetime.strptime(row["pay_time"], "%Y-%m-%d %H:%M:%S")
        for row in orders
    ]
    actual_months = {item.strftime("%Y-%m") for item in pay_times}
    expected_months = {
        f"{year:04d}-{month:02d}"
        for year in (2025, 2026)
        for month in range(1, 13)
    }
    result["checks"].update(
        {
            "date_min": min(pay_times).strftime("%Y-%m-%d %H:%M:%S"),
            "date_max": max(pay_times).strftime("%Y-%m-%d %H:%M:%S"),
            "months": len(actual_months),
            "missing_months": sorted(expected_months - actual_months),
            "unexpected_months": sorted(actual_months - expected_months),
        }
    )
    add_error(result, "month_coverage", actual_months != expected_months)

    order_counts = Counter(row["order_sn"] for row in orders)
    detail_counts = Counter(row["detail_id"] for row in details)
    add_error(result, "duplicate_order_count", sum(count > 1 for count in order_counts.values()))
    add_error(result, "duplicate_detail_id_count", sum(count > 1 for count in detail_counts.values()))

    add_error(result, "orphan_user_count", sum(row["user_id"] not in users for row in orders))
    add_error(result, "orphan_store_count", sum(row["store_id"] not in stores for row in orders))
    add_error(result, "orphan_promo_count", sum(row["promo_id"] not in promotions for row in orders))
    order_ids = set(order_counts)
    add_error(result, "orphan_detail_order_count", sum(row["order_sn"] not in order_ids for row in details))
    add_error(result, "orphan_detail_product_count", sum(row["product_id"] not in products for row in details))

    grouped = defaultdict(lambda: {"count": 0, "qty": 0, "sales": Decimal("0")})
    line_arithmetic_mismatches = 0
    for row in details:
        quantity = int(row["buy_quantity"])
        sales = decimal(row["total_sales_amount"])
        cost = decimal(row["total_cost_amount"])
        expected_sales = (decimal(row["unit_price"]) * quantity).quantize(Decimal("0.01"))
        expected_cost = (decimal(row["unit_cost"]) * quantity).quantize(Decimal("0.01"))
        expected_profit = (expected_sales - expected_cost).quantize(Decimal("0.01"))
        if sales != expected_sales or cost != expected_cost or decimal(row["gross_profit"]) != expected_profit:
            line_arithmetic_mismatches += 1
        grouped[row["order_sn"]]["count"] += 1
        grouped[row["order_sn"]]["qty"] += quantity
        grouped[row["order_sn"]]["sales"] += sales
    add_error(result, "detail_line_arithmetic_mismatch_count", line_arithmetic_mismatches)

    order_mismatches = 0
    discount_mismatches = 0
    invalid_status_count = 0
    for order in orders:
        aggregate = grouped.get(
            order["order_sn"], {"count": 0, "qty": 0, "sales": Decimal("0")}
        )
        if (
            aggregate["count"] != int(order["total_sku_count"])
            or aggregate["qty"] != int(order["total_item_quantity"])
            or abs(aggregate["sales"] - decimal(order["pay_amount"])) > Decimal("0.01")
        ):
            order_mismatches += 1
        if abs(
            decimal(order["original_amount"])
            - decimal(order["pay_amount"])
            - decimal(order["discount_amount"])
        ) > Decimal("0.01"):
            discount_mismatches += 1
        if order["order_status"] not in ALLOWED_ORDER_STATUSES:
            invalid_status_count += 1
    add_error(result, "order_detail_reconcile_mismatch_count", order_mismatches)
    add_error(result, "order_discount_reconcile_mismatch_count", discount_mismatches)
    add_error(result, "invalid_order_status_count", invalid_status_count)

    completed = [row for row in orders if row["order_status"] == "已完成"]
    result["checks"]["completed_orders"] = len(completed)
    result["checks"]["completed_sales"] = str(
        sum((decimal(row["pay_amount"]) for row in completed), Decimal("0")).quantize(
            Decimal("0.01")
        )
    )

    result["checks"].update(
        {
            "regions": len({row["region"] for row in stores.values()}),
            "cities": len({row["city"] for row in stores.values()}),
            "channels": len({row["channel_type"] for row in stores.values()}),
            "brands": len({row["brand"] for row in tables["dim_product"]}),
            "date_coverage_ok": min(pay_times).date() <= datetime(2025, 1, 1).date()
            and max(pay_times).date() >= datetime(2026, 12, 31).date(),
        }
    )
    add_error(result, "date_coverage", not result["checks"]["date_coverage_ok"])

    if require_target_scale:
        scale_checks = {
            "target_store_scale": not 100 <= len(stores) <= 150,
            "target_product_scale": not 200 <= len(products) <= 300,
            "target_brand_scale": len({row["brand"] for row in tables["dim_product"]}) < 20,
            "target_city_scale": len({row["city"] for row in stores.values()}) < 20,
            "target_order_scale": len(orders) < 300_000,
        }
        for name, failed in scale_checks.items():
            add_error(result, name, failed)

    result["checks"]["passed"] = not result["errors"]
    (directory / "quality_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["checks"]["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--require-target-scale", action="store_true")
    args = parser.parse_args()
    raise SystemExit(run(args.dataset, args.require_target_scale))
