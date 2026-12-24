# -*- coding: utf-8 -*-
"""从 dw-retail-v2 快照副本构建 Jin标 V1 三个交付文件。

说明：
- 本脚本只读取 data_rebuild/artifacts/dataset_v2 的 CSV，导入临时 SQLite，用于离线构建
  （该快照与线上 DW 的 2025 年月度销售额已逐月核对一致）。
- 线上 MySQL 的只读复核由 verify_gold_v1_mysql.py 完成。
- 本脚本不连接、不写入 Qdrant / Elasticsearch / meta.golden_sql，也不修改生产 Graph。
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evaluation.gold_v1.case_specs import CASES  # noqa: E402
from app.evaluation.gold_v1.verifiers import explain as build_explanation  # noqa: E402
from app.evaluation.gold_v1.verifiers import verify as run_verifier  # noqa: E402

GOLD_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = ROOT / "data_rebuild" / "artifacts" / "dataset_v2"
SNAPSHOT_META = {
    "snapshot_id": "dw-retail-v2 / seed=20261203 / generated_at=2026-12-03 16:37:18",
    "snapshot_sha256": "298cf6f951070cd05b70b45a20fe9c5926add83d931fc391c9432195c3d81b86",
    "date_range": ["2025-01-01", "2026-12-31"],
    "row_counts": {
        "dim_user": 3000,
        "dim_product": 240,
        "dim_store": 120,
        "dim_promotion": 8,
        "fact_order": 426758,
        "fact_order_detail": 695373,
    },
    "metric_version": (
        "业务指标口径：docs/业务指标口径.md（最后更新 2026-09-24）；"
        "Meta 元数据发布版本（data_rebuild/CURRENT_STATE.md 2026-12-01 检查）：sales_amount v4、order_count v1"
    ),
}
CSV_FILES = {
    "dim_user": "dim_user.csv",
    "dim_product": "dim_product.csv",
    "dim_store": "dim_store.csv",
    "dim_promotion": "dim_promotion.csv",
    "fact_order": "fact_order.csv",
    "fact_order_detail": "fact_order_detail.csv",
}


# ==================== SQLite 适配（仅离线构建用） ====================
def translate_mysql_to_sqlite(sql: str) -> str:
    """把 MySQL 的日期函数改写为 SQLite 等价写法，仅用于快照副本上复核。"""
    out = re.sub(r"DATE_FORMAT\(\s*([\w.]+)\s*,\s*'%Y-%m'\s*\)", r"substr(\1, 1, 7)", sql)
    out = re.sub(r"\bDATE\(\s*([\w.]+)\s*\)", r"substr(\1, 1, 10)", out)
    return out


def _snapshot_db_ready(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not set(CSV_FILES).issubset(names):
                return False
            counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in CSV_FILES}
            return counts == SNAPSHOT_META["row_counts"]
        finally:
            conn.close()
    except Exception:
        return False


def load_snapshot_sqlite() -> tuple[sqlite3.Connection, str]:
    import os

    override = os.environ.get("GOLD_V1_SQLITE_DB")
    db_path = Path(override) if override else (Path(tempfile.gettempdir()) / "data_agent_gold_v1_snapshot.sqlite")
    if not _snapshot_db_ready(db_path):
        if db_path.exists():
            db_path.unlink()
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=OFF")
        cur.execute("PRAGMA synchronous=OFF")
        for table, filename in CSV_FILES.items():
            csv_path = SNAPSHOT_DIR / filename
            with csv_path.open(newline="", encoding="utf-8") as fh:
                reader = csv.reader(fh)
                header = next(reader)
                cols = ", ".join(f'"{c}" TEXT' for c in header)
                cur.execute(f'CREATE TABLE "{table}" ({cols})')
                placeholders = ",".join("?" * len(header))
                cur.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', reader)
        for ddl in (
            "CREATE INDEX idx_order_sn ON fact_order(order_sn)",
            "CREATE INDEX idx_order_status_time ON fact_order(order_status, pay_time)",
            "CREATE INDEX idx_detail_order ON fact_order_detail(order_sn)",
            "CREATE INDEX idx_order_store ON fact_order(store_id)",
            "CREATE INDEX idx_order_user ON fact_order(user_id)",
        ):
            cur.execute(ddl)
        conn.commit()
        conn.close()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn, str(db_path)


def run_sql(conn: sqlite3.Connection, sql: str) -> list[dict]:
    cur = conn.execute(translate_mysql_to_sqlite(sql))
    return [dict(row) for row in cur.fetchall()]


def normalize_result(rows: list[dict]) -> list[dict]:
    normalized = []
    for row in rows:
        item = {}
        for key, value in row.items():
            if value is None:
                item[key] = None
            elif isinstance(value, bool):
                item[key] = value
            elif isinstance(value, (int, float, Decimal)):
                v = round(float(value), 2)
                item[key] = int(v) if v.is_integer() and isinstance(value, int) else v
            else:
                item[key] = value
        normalized.append(item)
    return normalized


# ==================== 对账规则 ====================
def _is_number(v) -> bool:
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)


def _cell_equal(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if _is_number(a) and _is_number(b):
        return abs(float(a) - float(b)) <= tol
    return str(a) == str(b)


def _row_equal(a: dict, b: dict, tol: float) -> bool:
    if set(a.keys()) != set(b.keys()):
        return False
    return all(_cell_equal(a[k], b[k], tol) for k in a)


def _unordered_equal(expected: list[dict], actual: list[dict], tol: float) -> bool:
    if len(expected) != len(actual):
        return False
    remaining = list(actual)
    for row in expected:
        for idx, cand in enumerate(remaining):
            if _row_equal(row, cand, tol):
                remaining.pop(idx)
                break
        else:
            return False
    return True


def compare_results(expected: list[dict], actual: list[dict], config: dict) -> tuple[bool, str]:
    tol = float(config.get("float_abs_tolerance", 0.01))
    if len(expected) != len(actual):
        return False, f"行数不一致：expected={len(expected)}, actual={len(actual)}"
    if not expected:
        return True, "空结果一致（0 行）"
    if config.get("row_order_sensitive", True):
        for idx, (e, a) in enumerate(zip(expected, actual)):
            if not _row_equal(e, a, tol):
                return False, f"第 {idx + 1} 行不一致：expected={e}, actual={a}"
        return True, "逐行一致"
    keys = config.get("key_columns") or []
    if keys:
        e_map = {tuple(r.get(k) for k in keys): r for r in expected}
        a_map = {tuple(r.get(k) for k in keys): r for r in actual}
        if set(e_map) != set(a_map):
            return False, f"主键集合不一致：expected={sorted(e_map)}, actual={sorted(a_map)}"
        for key in e_map:
            if not _row_equal(e_map[key], a_map[key], tol):
                return False, f"key={key} 行不一致：expected={e_map[key]}, actual={a_map[key]}"
        return True, "按键一致"
    ok = _unordered_equal(expected, actual, tol)
    return (True, "无序结果一致") if ok else (False, "无序结果不一致")


# ==================== 构建记录 ====================
def build_records() -> tuple[list[dict], dict]:
    conn, db_path = load_snapshot_sqlite()
    try:
        records = []
        debug = {}
        for case in CASES:
            case_id = case["case_id"]
            expected_rows = normalize_result(run_sql(conn, case["expected_sql"]))
            verification_sets = [run_sql(conn, sql) for sql in case["verification_sql"]]
            verification_rows = run_verifier(case_id, verification_sets)
            ok, reason = compare_results(expected_rows, verification_rows, case["comparison_config"])
            status = "VALIDATED" if ok else "VALIDATION_FAILED"
            record = dict(case)
            record["expected_result"] = expected_rows
            record["verification_result"] = verification_rows
            record["verification_status"] = status
            record["verification_compare_detail"] = reason
            record["expected_explanation"] = build_explanation(case_id, expected_rows)
            record["review_status"] = "PENDING"
            record["dataset_snapshot"] = SNAPSHOT_META["snapshot_id"]
            record["verification_environment"] = "snapshot_replica_sqlite"
            records.append(record)
            debug[case_id] = {"status": status, "reason": reason, "expected": expected_rows, "verification": verification_rows}
        return records, {"db_path": db_path, "debug": debug}
    finally:
        conn.close()


# ==================== 输出 ====================
REVIEW_COLUMNS = [
    ("用例编号", "case_id"),
    ("问题类别", "category"),
    ("难度", "difficulty"),
    ("用户问题", "question"),
    ("历史对话", "conversation_history"),
    ("指标口径", "metric_definition"),
    ("时间范围", "time_range"),
    ("分析维度", "dimensions"),
    ("过滤条件", "filters"),
    ("聚合粒度", "aggregation_grain"),
    ("业务规则", "business_rules"),
    ("预期数据表", "expected_tables"),
    ("预期关键字段", "expected_columns"),
    ("必要枚举值", "expected_enum_values"),
    ("参考SQL", "expected_sql"),
    ("标准查询结果", "expected_result"),
    ("正确业务解释", "expected_explanation"),
    ("独立验证SQL", "verification_sql"),
    ("独立验证逻辑", "verification_logic"),
    ("独立验证结果", "verification_result"),
    ("对账配置", "comparison_config"),
    ("对账状态", "verification_status"),
    ("人工审核状态", "review_status"),
    ("审核备注", "review_notes"),
]


def _to_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        if not value:
            return "无"
        if all(isinstance(x, str) for x in value):
            return "；".join(value)
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return value
    return str(value)


def _conversation_to_text(history: list) -> str:
    if not history:
        return "无（单轮问题）"
    lines = []
    for turn in history:
        role = "用户" if turn.get("role") == "user" else "助手"
        lines.append(f"{role}：{turn.get('content', '')}")
    return "\n".join(lines)


def write_jsonl(records: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_review_csv(records: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, quoting=csv.QUOTE_ALL)
        writer.writerow([zh for zh, _ in REVIEW_COLUMNS])
        for record in records:
            row = []
            for _, field in REVIEW_COLUMNS:
                if field == "conversation_history":
                    row.append(_conversation_to_text(record.get(field) or []))
                else:
                    row.append(_to_cell(record.get(field)))
            writer.writerow(row)


CATEGORY_ORDER = [
    ("基础指标查询", 3),
    ("多维度聚合", 4),
    ("多表关联查询", 3),
    ("同比、环比计算", 4),
    ("复杂筛选与排名", 3),
    ("多轮追问", 3),
]


def render_report(records: list[dict], live_summary: dict | None = None) -> str:
    total = len(records)
    passed = sum(1 for r in records if r.get("verification_status") == "VALIDATED")
    failed = sum(1 for r in records if r.get("verification_status") == "VALIDATION_FAILED")
    pending_review = sum(1 for r in records if r.get("review_status") == "PENDING")

    cat_counts: dict[str, int] = {}
    for r in records:
        cat_counts[r["category"]] = cat_counts.get(r["category"], 0) + 1

    lines: list[str] = []
    lines.append("# Data-Agent 独立金标评测集 V1.0 建设报告")
    lines.append("")
    lines.append(f"- 生成日期：2026-12-23")
    lines.append(f"- 交付目录：`app/evaluation/gold_v1/`")
    lines.append(f"- 样本总数：{total}")
    lines.append(f"- 人工审核状态：全部 PENDING（{pending_review} 条），未经人工审核不得标记 APPROVED")
    lines.append(f"- 技术验证状态：VALIDATED {passed} 条 / VALIDATION_FAILED {failed} 条")
    if live_summary:
        lines.append(f"- 线上 MySQL 复核：{live_summary.get('status_line', '')}")
    else:
        lines.append("- 线上 MySQL 复核：待运行 `python app/evaluation/gold_v1/verify_gold_v1_mysql.py`")
    lines.append("")
    lines.append("## 1. 数据库表结构及业务语义概述")
    lines.append("")
    lines.append("当前 DW 为电商零售数仓，共 6 张表（`dw` 数据库，DDL 见 `data_rebuild/sql/schema.sql`）：")
    lines.append("")
    lines.append("| 表 | 类型 | 粒度 | 主键/外键 | 核心业务语义 | 关键字段 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    lines.append("| `dim_user` | 用户维度 | 一位用户一行 | PK `user_id` | 用户属性（会员、地域、注册渠道） | `user_level`、`province`、`city`、`gender`、`age` |")
    lines.append("| `dim_product` | 商品维度 | 一个商品一行 | PK `product_id` | 商品类目与品牌 | `category_level1`、`category_level2`、`brand` |")
    lines.append("| `dim_store` | 门店/渠道维度 | 一个门店一行 | PK `store_id` | 门店所属大区、城市、渠道形态 | `region`、`city`、`channel_type`、`opened_date` |")
    lines.append("| `dim_promotion` | 促销维度 | 一个促销活动一行 | PK `promo_id` | 促销类型与折扣率 | `promo_type`、`discount_rate` |")
    lines.append("| `fact_order` | 订单主事实 | 一笔订单一行 | PK `order_sn`；FK `user_id`/`store_id`/`promo_id` | 订单金额、状态、支付时间 | `pay_amount`、`order_status`、`pay_time`、`store_id` |")
    lines.append("| `fact_order_detail` | 订单明细事实 | 一笔订单中的一个商品一行 | PK `detail_id`；FK `order_sn`/`product_id` | 明细销量、销售额、成本、毛利 | `total_sales_amount`、`buy_quantity`、`product_id` |")
    lines.append("")
    lines.append("关键语义与约束：")
    lines.append("")
    lines.append("- **只统计已完成订单**：已发布指标 `sales_amount` 与 `order_count` 固定过滤 `fact_order.order_status = '已完成'`；待付款、已发货、已退款、已取消不计入。")
    lines.append("- **订单口径 vs 商品口径**：订单销售额用 `SUM(fact_order.pay_amount)`（订单粒度）；商品/类目/品牌销售额用 `SUM(fact_order_detail.total_sales_amount)`（明细粒度），两者不可混用。")
    lines.append("- **防止重复累计**：`fact_order` 与 `fact_order_detail` 通过 `order_sn` 一对多关联；按类目/品牌统计时如对 `fact_order.pay_amount` 求和会把订单金额按明细行重复累计。")
    lines.append("- **时间字段**：统一使用 `fact_order.pay_time`，`fact_order_detail` 不含时间/状态字段；时间过滤统一采用左闭右开区间。")
    lines.append("- **枚举值**：`order_status`（已完成/已发货/已退款/待付款/已取消）、`dim_store.channel_type`（线上自营/线上商城/线下旗舰店/线下加盟店）、`dim_store.region`（华东/华中/华北/华南/华西）、`dim_user.user_level`（普通会员/黄金会员/白金会员/钻石会员）、`dim_promotion.promo_type`（满减券/直降打折/无优惠/秒杀促销）、`dim_product.category_level1`（手机数码/家用电器/运动户外/服装服饰/食品饮料）。")
    lines.append("- **特殊日期**：2026-12-01 南昌新开 4 家门店（`S0117`-`S0120`），2025-12 无经营数据，用于覆盖基期 NULL / 零分母场景。")
    lines.append("")
    lines.append("## 2. 20 条测试问题的分类及分布")
    lines.append("")
    lines.append("| 测试类别 | 计划数量 | 实际数量 | 能力考察 |")
    lines.append("| --- | ---: | ---: | --- |")
    abilities = {
        "基础指标查询": "指标定义、字段识别、时间过滤",
        "多维度聚合": "维度识别、分组聚合、Schema Linking",
        "多表关联查询": "JOIN 路径、聚合粒度",
        "同比、环比计算": "时间语义、跨周期计算",
        "复杂筛选与排名": "枚举映射、过滤、排序、Top N",
        "多轮追问": "历史上下文继承、问题改写",
    }
    for cat, planned in CATEGORY_ORDER:
        lines.append(f"| {cat} | {planned} | {cat_counts.get(cat, 0)} | {abilities.get(cat, '')} |")
    lines.append(f"| **合计** | {sum(p for _, p in CATEGORY_ORDER)} | {total} | 智能问数综合能力 |")
    lines.append("")
    lines.append("用例明细：")
    lines.append("")
    lines.append("| 用例编号 | 类别 | 难度 | 用户问题（多轮为改写后语义） | 验证状态 | 审核状态 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for r in records:
        q = r["question"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {r['case_id']} | {r['category']} | {r['difficulty']} | {q} | {r['verification_status']} | {r['review_status']} |"
        )
    lines.append("")
    lines.append("## 3. 数据快照标识和指标口径版本")
    lines.append("")
    lines.append(f"- 数据快照：`{SNAPSHOT_META['snapshot_id']}`")
    lines.append(f"- 快照 SHA-256（`data_rebuild/artifacts/dataset_v2/SHA256SUM`）：`{SNAPSHOT_META['snapshot_sha256']}`")
    lines.append(f"- 数据日期范围：{SNAPSHOT_META['date_range'][0]} 至 {SNAPSHOT_META['date_range'][1]}")
    lines.append("- 行数（manifest.json）：" + "，".join(f"`{k}`={v}" for k, v in SNAPSHOT_META["row_counts"].items()))
    lines.append(f"- 指标口径版本：{SNAPSHOT_META['metric_version']}")
    lines.append("- 快照一致性说明：2026-12-22 应用日志中 `2025年1月-12月各月已完成订单销售额` 查询结果与 `dataset_v2` 快照在 SQLite 上的逐月计算结果 12 个月全部精确一致，据此确认线上 DW 当前数据与快照一致。")
    if live_summary:
        lines.append(f"- 线上 MySQL 复核信息：{live_summary.get('detail', '')}")
    lines.append("")
    lines.append("## 4. 双路径验证结果")
    lines.append("")
    lines.append("每条用例均采用两条独立路径：")
    lines.append("")
    lines.append("- **路径 A**：直接执行 `expected_sql` 获取标准结果（离线构建阶段在 `dataset_v2` 快照副本上执行，账实与线上 DW 一致；线上 MySQL 只读复核脚本见 `verify_gold_v1_mysql.py`）。")
    lines.append("- **路径 B**：执行不同的 `verification_sql` 获取底层明细/拆分结果，再用 `verifiers.py` 中的独立 Python 逻辑完成统计计算（不是复制参考 SQL 或修改别名）。")
    lines.append("")
    lines.append("| 指标 | 数量 |")
    lines.append("| --- | ---: |")
    lines.append(f"| 样本总数 | {total} |")
    lines.append(f"| 双路径验证通过（VALIDATED） | {passed} |")
    lines.append(f"| 双路径验证失败（VALIDATION_FAILED） | {failed} |")
    lines.append(f"| 待人工审核（PENDING） | {pending_review} |")
    lines.append("")
    lines.append("对账规则：浮点数绝对误差 <= 0.01；金额保留 2 位小数；订单数/计数为整数需完全相等；NULL 与 0 不相等（null_equals_zero=false）；排名类按约定排序逐行比较，空结果要求两者均为 0 行。")
    lines.append("")
    lines.append("各用例验证结果汇总：")
    lines.append("")
    lines.append("| 用例编号 | 路径 A 行数 | 路径 B 行数 | 对账结论 | 说明 |")
    lines.append("| --- | ---: | ---: | --- | --- |")
    for r in records:
        lines.append(
            f"| {r['case_id']} | {len(r.get('expected_result') or [])} | {len(r.get('verification_result') or [])} | "
            f"{r['verification_status']} | {r.get('verification_compare_detail', '')} |"
        )
    lines.append("")
    lines.append("## 5. 边界场景覆盖情况")
    lines.append("")
    lines.append("| 边界场景 | 覆盖用例 | 覆盖说明 |")
    lines.append("| --- | --- | --- |")
    lines.append("| NULL 与 0 的业务含义区别 | `gold_v1_014` | 2026-12 南昌 4 家新店在 2025-12 无订单，基期 `SUM(pay_amount)` 返回 NULL 而非 0；NULL 不参与除法，比率输出 NULL |")
    lines.append("| 多表 JOIN 导致重复累计 | `gold_v1_008` | 订单与明细一对多；商品销售额使用 `SUM(total_sales_amount)`，并以半连接子查询 + Python 映射独立验证；业务规则明确禁止对 `o.pay_amount` 求和 |")
    lines.append("| 无匹配数据的空结果 | `gold_v1_017`；`gold_v1_014` | 2025 年无销售额超 1000 万元的线下门店（返回 0 行）；新店基期无数据（NULL） |")
    lines.append("| 时间范围及月份边界 | `gold_v1_002`、`gold_v1_004`、`gold_v1_011`、`gold_v1_012`、`gold_v1_013`、`gold_v1_020` | 单日左闭右开区间；自然月分组；月/季度同比环比窗口；验证 SQL 检查相邻日期确认边界不漏不重 |")
    lines.append("| 同比、环比分母为零 | `gold_v1_014` | 基期为 NULL（无数据）时增长率返回 NULL；脚本用 `IS NULL OR = 0` 双重保护，不以 0 作除数 |")
    lines.append("| 排名并列及排序规则 | `gold_v1_016`；`gold_v1_015` | 2025 年城市订单量第 10/11 名（厦门、成都）同为 10297 单，按城市名称升序取厦门；第 8/9 名（石家庄、重庆）同为 10300 单；Top5 门店明确销售额降序、名称升序兜底 |")
    lines.append("| 自然语言与实际枚举值之间的映射 | `gold_v1_017`、`gold_v1_010`、`gold_v1_007` | “线下门店”→`channel_type IN ('线下旗舰店','线下加盟店')`；“无优惠”为真实 promo_type 枚举；渠道类型与真实 4 个枚举一致 |")
    lines.append("")
    lines.append("未覆盖或需要补充数据的边界场景（不修改数据库、不虚构结果）：")
    lines.append("")
    lines.append("1. **基期销售额恰为数值 0（而非 NULL）的零分母场景**：当前快照所有自然月与可切片均有销售，无法在真实数据中构造 `base_sales_amount = 0`；已由 `gold_v1_014` 覆盖“基期为 NULL 无数据”分支，数值 0 分支待后续数据补充。")
    lines.append("2. **销售额数值完全并列的排名**：门店/城市销售额在当前快照中没有精确并列；已用城市订单数量并列（`gold_v1_016`）覆盖并列与破并列规则，金额并列场景待补充。")
    lines.append("3. **秒级日/年边界极值（23:59:59）**：快照最晚支付时间为 21:58:30，无 23:59:59 极值记录；当前以日/月/季度窗口语义覆盖边界。")
    lines.append("4. **退款/取消时间（cancel_time）相关指标**：当前已发布指标只有 `sales_amount` 与 `order_count`，没有退款率等指标口径，因此未设计该维度问题，待业务发布指标后再补充。")
    lines.append("")
    lines.append("## 6. 需要人工审核的重点问题")
    lines.append("")
    lines.append("以下问题需业务人员在 `text2sql_gold_review_v1.csv` 中逐条确认（所有用例 `review_status` 均为 PENDING）：")
    lines.append("")
    key_cases = [
        ("gold_v1_016", "并列排名口径：厦门与成都同为 10297 单，当前按题目约定“城市名称升序”用 ROW_NUMBER 截断到 10 城市；若业务要求并列均计入（返回 11 城市）需确认。"),
        ("gold_v1_014", "基期 NULL 与 0 的区别、新店范围（南昌 + opened_date>=2026-12-01，S0117-S0120）及增长率 NULL 的展示规则。"),
        ("gold_v1_008", "商品销售额采用明细口径 total_sales_amount，而非订单实付金额按明细累加；需确认类目/商品类问题统一口径。"),
        ("gold_v1_010", "“无优惠”是否作为促销类型保留在分布中，还是业务希望剔除无促销订单。"),
        ("gold_v1_017", "“线下门店”映射为线下旗舰店+线下加盟店，阈值严格大于 1000 万元；空结果在评测中的判分口径。"),
        ("gold_v1_005", "华北与华西 2026 年销售额仅差 131.01 元（72,638,221.98 vs 72,638,090.97），排序对小数精度敏感，需确认展示与比对规则。"),
        ("gold_v1_003", "平均订单金额=销售额÷订单数量（订单口径），不是用户人均消费；确认指标命名与展示单位。"),
        ("gold_v1_019", "多轮追问“其中”限定为上一轮 Top5 城市；确认改写的上下文边界。"),
        ("gold_v1_018", "多轮追问仅切换指标（销售额→订单数量），继承 2025 年与月度粒度；确认改写规则。"),
        ("gold_v1_020", "多轮追问继承同比比较意图，月份切换为 2026-02 vs 2025-02。"),
    ]
    for cid, note in key_cases:
        lines.append(f"- `{cid}`：{note}")
    lines.append("")
    lines.append("其余用例的业务定义、枚举值、排除/纳入规则及 `review_notes` 请见审核表逐条核验。**双路径结果一致仅代表技术验证通过，不代表业务审核通过。**")
    lines.append("")
    lines.append("## 7. 数据隔离与合规声明")
    lines.append("")
    lines.append("- 本评测集仅存放于 `app/evaluation/gold_v1/`，**未写入 Qdrant、Elasticsearch 或任何生产召回数据源**，未注入 Prompt，未修改生产 Graph。")
    lines.append("- 所有 SQL 均为只读 `SELECT`/`WITH` 查询，未修改、删除或重置 DW 数据；未执行任何写库操作。")
    lines.append("- 标准结果来自 `dw-retail-v2` 快照（与线上 DW 日志结果逐月核对一致）的参考 SQL 执行，独立验证来自不同 SQL + Python 计算；线上 MySQL 复核脚本见 `verify_gold_v1_mysql.py`。")
    lines.append("- 未编写自动化 Evaluation 框架，未启动正式端到端评测。")
    lines.append("")
    lines.append("## 8. 交付文件")
    lines.append("")
    lines.append("- `app/evaluation/gold_v1/text2sql_gold_v1.jsonl`：20 条候选金标样本完整字段。")
    lines.append("- `app/evaluation/gold_v1/text2sql_gold_review_v1.csv`：人工审核明细表（UTF-8 BOM，可直接用 Excel 打开）。")
    lines.append("- `app/evaluation/gold_v1/gold_dataset_validation_report.md`：本报告。")
    lines.append("- `app/evaluation/gold_v1/case_specs.py` / `verifiers.py` / `build_gold_v1.py`：用例规格与离线双路径构建脚本。")
    lines.append("- `app/evaluation/gold_v1/verify_gold_v1_mysql.py`：线上 MySQL 只读复核脚本。")
    lines.append("")
    return "\n".join(lines)


def write_all(records: list[dict], live_summary: dict | None = None) -> dict:
    GOLD_DIR.mkdir(parents=True, exist_ok=True)
    jsonl_path = GOLD_DIR / "text2sql_gold_v1.jsonl"
    csv_path = GOLD_DIR / "text2sql_gold_review_v1.csv"
    report_path = GOLD_DIR / "gold_dataset_validation_report.md"
    write_jsonl(records, jsonl_path)
    write_review_csv(records, csv_path)
    report_path.write_text(render_report(records, live_summary), encoding="utf-8")
    return {"jsonl": str(jsonl_path), "csv": str(csv_path), "report": str(report_path)}


def main() -> int:
    records, build_info = build_records()
    for case_id, info in build_info["debug"].items():
        print(f"[{case_id}] {info['status']} | rows={len(info['expected'])} | {info['reason']}")
    paths = write_all(records)
    print("written:", json.dumps(paths, ensure_ascii=False, indent=2))
    failed = [r["case_id"] for r in records if r["verification_status"] != "VALIDATED"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
