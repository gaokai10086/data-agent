# -*- coding: utf-8 -*-
"""在线上 MySQL DW 上只读复核金标 V1 的 20 条用例（路径 A + 路径 B）。

用法：
    python app/evaluation/gold_v1/verify_gold_v1_mysql.py

行为：
1. 读取同目录 text2sql_gold_v1.jsonl；
2. 使用 .env 中 DB_DW_* 配置连接 dw，开启只读事务；
3. 仅执行以 SELECT / WITH 开头的只读 SQL：expected_sql 与 verification_sql；
4. 用 verifiers.py 的 Python 逻辑独立计算路径 B，按 comparison_config 对账；
5. 更新 JSONL 的 expected_result / verification_result / verification_status 等字段，
   重新生成审核 CSV 与验证报告，并写出 live_mysql_verification_<ts>.json；
6. 同时只读查询 meta.metric_info 的指标版本与 dw 的行数/时间范围，写入快照信息。

本脚本不写入 DW / meta 业务表，不写 Qdrant / ES，不修改生产 Graph。
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.app_config import app_config  # noqa: E402
from app.evaluation.gold_v1.build_gold_v1 import (  # noqa: E402
    compare_results,
    render_report,
    write_jsonl,
    write_review_csv,
)
from app.evaluation.gold_v1.verifiers import verify as run_verifier  # noqa: E402

GOLD_DIR = Path(__file__).resolve().parent
JSONL_PATH = GOLD_DIR / "text2sql_gold_v1.jsonl"
CSV_PATH = GOLD_DIR / "text2sql_gold_review_v1.csv"
REPORT_PATH = GOLD_DIR / "gold_dataset_validation_report.md"

READ_ONLY_PREFIX = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)


def _json_value(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        v = float(value)
        return round(v, 2)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return value


def _normalize_rows(rows: list[dict]) -> list[dict]:
    return [{k: _json_value(v) for k, v in row.items()} for row in rows]


def _guard_read_only(sql: str) -> None:
    if not READ_ONLY_PREFIX.match(sql):
        raise ValueError(f"拒绝执行非只读 SQL：{sql[:80]!r}")


def _run_select(conn, sql: str) -> list[dict]:
    _guard_read_only(sql)
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
    return _normalize_rows(list(rows))


def _query_metric_versions() -> list[dict]:
    conn = pymysql.connect(
        host=app_config.db_meta.host,
        port=app_config.db_meta.port,
        user=app_config.db_meta.user,
        password=app_config.db_meta.password,
        database=app_config.db_meta.database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT metric_key, name, version, status, updated_at "
                "FROM metric_info WHERE metric_key IN ('sales_amount', 'order_count') "
                "ORDER BY metric_key"
            )
            rows = cur.fetchall()
        return list(rows)
    finally:
        conn.close()


def main() -> int:
    records = [json.loads(line) for line in JSONL_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]

    conn = pymysql.connect(
        host=app_config.db_dw.host,
        port=app_config.db_dw.port,
        user=app_config.db_dw.user,
        password=app_config.db_dw.password,
        database=app_config.db_dw.database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )
    results_summary = []
    try:
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")

        dw_counts = {}
        for table in ("dim_user", "dim_product", "dim_store", "dim_promotion", "fact_order", "fact_order_detail"):
            rows = _run_select(conn, f"SELECT COUNT(*) AS cnt FROM `{table}`")
            dw_counts[table] = int(rows[0]["cnt"])
        range_rows = _run_select(
            conn,
            "SELECT MIN(pay_time) AS min_pay_time, MAX(pay_time) AS max_pay_time, "
            "COUNT(DISTINCT DATE_FORMAT(pay_time, '%Y-%m')) AS month_count FROM fact_order",
        )
        dw_range = range_rows[0]
        print(f"[DW] 行数={dw_counts} 时间范围={dw_range}")

        for record in records:
            case_id = record["case_id"]
            try:
                expected_rows = _run_select(conn, record["expected_sql"])
                verification_sets = [_run_select(conn, sql) for sql in record["verification_sql"]]
                verification_rows = run_verifier(case_id, verification_sets)
                ok_live_vs_snapshot, reason_snapshot = compare_results(
                    record["expected_result"], expected_rows, record["comparison_config"]
                )
                ok_dual, reason_dual = compare_results(
                    expected_rows, verification_rows, record["comparison_config"]
                )
                ok = ok_live_vs_snapshot and ok_dual
                status = "VALIDATED" if ok else "VALIDATION_FAILED"
                detail = (
                    f"线上 MySQL 路径 A 与路径 B：{reason_dual}；与快照标准结果：{reason_snapshot}"
                )
                record["expected_result"] = expected_rows
                record["verification_result"] = verification_rows
                record["verification_status"] = status
                record["verification_compare_detail"] = detail
            except Exception as exc:  # 单条失败不影响其他用例的整体报告
                status = "VALIDATION_FAILED"
                detail = f"执行异常：{type(exc).__name__}: {exc}"
                record["verification_status"] = status
                record["verification_compare_detail"] = detail
            record["verification_environment"] = "mysql_dw_live"
            record["live_mysql_verification"] = {
                "verified_at": datetime.now().isoformat(timespec="seconds"),
                "dw_database": app_config.db_dw.database,
                "dw_host": app_config.db_dw.host,
            }
            results_summary.append({"case_id": case_id, "status": status, "detail": detail})
            print(f"[{case_id}] {status} | {detail}")
        conn.rollback()
    finally:
        conn.close()

    try:
        metric_versions = _query_metric_versions()
        metric_versions_text = ", ".join(
            f"{r['metric_key']}={r['name']} v{r['version']} ({r['status']})" for r in metric_versions
        )
    except Exception as exc:
        metric_versions = []
        metric_versions_text = f"meta 查询失败：{type(exc).__name__}: {exc}"
    print(f"[META] {metric_versions_text}")

    now = datetime.now()
    passed = sum(1 for r in records if r["verification_status"] == "VALIDATED")
    failed = sum(1 for r in records if r["verification_status"] == "VALIDATION_FAILED")

    # 重新生成三个交付文件（审核状态保持 PENDING，不放行人工审核）
    write_jsonl(records, JSONL_PATH)
    write_review_csv(records, CSV_PATH)

    live_summary = {
        "status_line": f"已通过 {passed}/{len(records)}（执行时间 {now.strftime('%Y-%m-%d %H:%M:%S')}，dw@{app_config.db_dw.host}）",
        "detail": (
            f"MySQL 只读事务复核：VALIDATED {passed} / VALIDATION_FAILED {failed}；"
            f"dw 行数 {json.dumps(dw_counts, ensure_ascii=False)}；"
            f"pay_time 范围 {dw_range.get('min_pay_time')} 至 {dw_range.get('max_pay_time')}（{dw_range.get('month_count')} 个自然月）；"
            f"meta.metric_info：{metric_versions_text}"
        ),
    }
    REPORT_PATH.write_text(render_report(records, live_summary), encoding="utf-8")

    live_report_path = GOLD_DIR / f"live_mysql_verification_{now.strftime('%Y%m%d_%H%M%S')}.json"
    live_report_path.write_text(
        json.dumps(
            {
                "executed_at": now.isoformat(timespec="seconds"),
                "dw_database": app_config.db_dw.database,
                "dw_counts": dw_counts,
                "dw_range": dw_range,
                "metric_versions": [
                    {k: (v.isoformat(sep=" ") if isinstance(v, (datetime, date)) else str(v)) for k, v in r.items()}
                    for r in metric_versions
                ],
                "results": results_summary,
                "passed": passed,
                "failed": failed,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(f"[写入] {JSONL_PATH}")
    print(f"[写入] {CSV_PATH}")
    print(f"[写入] {REPORT_PATH}")
    print(f"[写入] {live_report_path}")
    print(f"[结论] VALIDATED {passed} / VALIDATION_FAILED {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
