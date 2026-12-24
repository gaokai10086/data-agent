# -*- coding: utf-8 -*-
"""
================================================================================
脚本名称：金标 SQL 资产清空与验证工具
文件路径：app/scripts/clear_golden_sql.py
核心职责：
    1. 只读预检：统计 Meta 库 golden_sql 表与 Qdrant data_agent_sql_examples 集合的当前记录数
    2. 清空前将 Meta 库 golden_sql 全量备份到 diagnostics/ 目录（可人工恢复）
    3. 清空 Qdrant 的 data_agent_sql_examples 集合并重建空集合
    4. 清空 Meta 库 golden_sql 表（物理删除，仅此表，不动 DW 库与其他元数据表）
    5. 清空后再次校验：Meta 计数为 0、Qdrant 点数为 0、可选校验 API 列表为空
    6. 将校验结果写入 diagnostics/golden_sql_clear_<ts>.md 与 .json

用法：
    python app/scripts/clear_golden_sql.py            # 只做预检，不修改任何数据
    python app/scripts/clear_golden_sql.py --execute  # 真正执行清空并验证
================================================================================
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import pymysql
from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as rest_models

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.app_config import app_config  # noqa: E402

GOLDEN_TABLE = "golden_sql"
QDRANT_GOLDEN_COLLECTION = "data_agent_sql_examples"
VECTOR_DIMENSION = 1024
DIAGNOSTICS_DIR = ROOT / "diagnostics"
API_LIST_URL = "http://localhost:8000/api/sql-example/list"


def _connect_meta():
    cfg = app_config.db_meta
    return pymysql.connect(
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password,
        database=cfg.database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


def _meta_stats() -> dict:
    conn = _connect_meta()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS total FROM `{GOLDEN_TABLE}`")
            total = int(cur.fetchone()["total"])
            cur.execute(
                f"SELECT status, COUNT(*) AS cnt FROM `{GOLDEN_TABLE}` GROUP BY status ORDER BY status"
            )
            by_status = {row["status"] or "(null)": int(row["cnt"]) for row in cur.fetchall()}
        return {"total": total, "by_status": by_status}
    finally:
        conn.close()


def _backup_meta() -> Path:
    conn = _connect_meta()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM `{GOLDEN_TABLE}` ORDER BY id")
            rows = cur.fetchall()
    finally:
        conn.close()

    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = DIAGNOSTICS_DIR / f"golden_sql_backup_{ts}.json"
    backup_path.write_text(
        json.dumps(
            {"created_at": datetime.now().isoformat(timespec="seconds"), "row_count": len(rows), "rows": rows},
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return backup_path


def _delete_meta() -> int:
    conn = _connect_meta()
    try:
        with conn.cursor() as cur:
            cur.execute(f"DELETE FROM `{GOLDEN_TABLE}`")
            deleted = int(cur.rowcount)
        conn.commit()
        return deleted
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def _qdrant_stats() -> dict:
    cfg = app_config.qdrant
    client = AsyncQdrantClient(host=cfg.host, port=cfg.port)
    try:
        exists = await client.collection_exists(QDRANT_GOLDEN_COLLECTION)
        if not exists:
            return {"exists": False, "points_count": 0}
        info = await client.get_collection(QDRANT_GOLDEN_COLLECTION)
        return {"exists": True, "points_count": int(info.points_count or 0)}
    finally:
        await client.close()


async def _reset_qdrant() -> dict:
    cfg = app_config.qdrant
    client = AsyncQdrantClient(host=cfg.host, port=cfg.port)
    try:
        before_exists = await client.collection_exists(QDRANT_GOLDEN_COLLECTION)
        before_count = 0
        if before_exists:
            info = await client.get_collection(QDRANT_GOLDEN_COLLECTION)
            before_count = int(info.points_count or 0)
            await client.delete_collection(QDRANT_GOLDEN_COLLECTION)
        await client.create_collection(
            collection_name=QDRANT_GOLDEN_COLLECTION,
            vectors_config=rest_models.VectorParams(size=VECTOR_DIMENSION, distance=rest_models.Distance.COSINE),
        )
        after_info = await client.get_collection(QDRANT_GOLDEN_COLLECTION)
        return {
            "collection": QDRANT_GOLDEN_COLLECTION,
            "before_exists": before_exists,
            "before_points_count": before_count,
            "recreated": True,
            "after_points_count": int(after_info.points_count or 0),
        }
    finally:
        await client.close()


def _check_api_list() -> dict:
    try:
        with urllib.request.urlopen(API_LIST_URL, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        items = payload.get("items", [])
        return {"checked": True, "status": resp.status, "items_count": len(items)}
    except Exception as exc:  # API 未启动或暂不可达时不视为清空失败，仅记录提示
        return {"checked": False, "error": str(exc)}


def _write_report(report: dict) -> tuple[Path, Path]:
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = DIAGNOSTICS_DIR / f"golden_sql_clear_{ts}.json"
    md_path = DIAGNOSTICS_DIR / f"golden_sql_clear_{ts}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    b_one, b_two, after = report["before"]["meta"], report["before"]["qdrant"], report["after"]
    lines = [
        "# 金标 SQL 清空验证报告",
        "",
        f"- 执行时间：{report['executed_at']}",
        f"- Meta 表：`{report.get('meta_database', '')}.{GOLDEN_TABLE}`",
        f"- Qdrant 集合：`{QDRANT_GOLDEN_COLLECTION}`",
        f"- 执行模式：{'EXECUTE（已执行清空）' if report['mode'] == 'execute' else 'DRY-RUN（仅预检）'}",
        f"- 备份文件：{report.get('backup_file') or '未生成（DRY-RUN）'}",
        "",
        "## 清空前",
        f"- Meta golden_sql 记录数：{b_one['total']}",
        f"- Meta 状态分布：{json.dumps(b_one['by_status'], ensure_ascii=False)}",
        f"- Qdrant 集合存在：{b_two['exists']}，点数：{b_two['points_count']}",
        "",
        "## 清空后校验",
        f"- Meta golden_sql 记录数：{after['meta']['total']}（期望 0）",
        f"- Qdrant 集合点数：{after['qdrant']['points_count']}（期望 0）",
        f"- Qdrant 集合存在：{after['qdrant']['exists']}",
        f"- API 列表条数：{after['api']['items_count'] if after['api'].get('checked') else '未校验（API 不可达）'}",
        "",
        f"## 结论：{'CLEARED' if report['verification_passed'] else 'NOT_CLEARED'}",
        "",
    ]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def main() -> int:
    parser = argparse.ArgumentParser(description="清空 Meta golden_sql 与 Qdrant data_agent_sql_examples")
    parser.add_argument("--execute", action="store_true", help="真正执行清空；不带该参数时仅预检")
    args = parser.parse_args()

    before_meta = _meta_stats()
    before_qdrant = asyncio.run(_qdrant_stats())
    print(f"[预检] Meta {GOLDEN_TABLE}: {before_meta}")
    print(f"[预检] Qdrant {QDRANT_GOLDEN_COLLECTION}: {before_qdrant}")

    if not args.execute:
        print("[DRY-RUN] 未做任何修改。确认无误后加 --execute 执行清空。")
        return 0

    backup_path = _backup_meta()
    print(f"[备份] 已备份 {before_meta['total']} 条记录到 {backup_path}")

    qdrant_reset = asyncio.run(_reset_qdrant())
    print(f"[Qdrant] 已清空并重建集合: {qdrant_reset}")

    deleted = _delete_meta()
    print(f"[Meta] 已物理删除 {deleted} 条记录")

    after_meta = _meta_stats()
    after_qdrant = asyncio.run(_qdrant_stats())
    api_check = _check_api_list()
    print(f"[校验] Meta {GOLDEN_TABLE}: {after_meta}")
    print(f"[校验] Qdrant {QDRANT_GOLDEN_COLLECTION}: {after_qdrant}")
    print(f"[校验] API 列表: {api_check}")

    passed = (
        after_meta["total"] == 0
        and after_qdrant["exists"]
        and after_qdrant["points_count"] == 0
        and (not api_check.get("checked") or api_check.get("items_count") == 0)
    )
    report = {
        "executed_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "execute",
        "meta_database": app_config.db_meta.database,
        "before": {"meta": before_meta, "qdrant": before_qdrant},
        "backup_file": str(backup_path),
        "deleted_meta_rows": deleted,
        "qdrant_reset": qdrant_reset,
        "after": {"meta": after_meta, "qdrant": after_qdrant, "api": api_check},
        "verification_passed": passed,
    }
    json_path, md_path = _write_report(report)
    print(f"[报告] {md_path}")
    print(f"[报告] {json_path}")
    print(f"[结论] {'CLEARED' if passed else 'NOT_CLEARED'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
