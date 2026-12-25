"""非破坏性迁移指标语义层 V2.0 元数据。

默认只读预览；--apply 幂等补列、保存修改前快照，再为销售额发布多计算口径并
回填表关系统一基数。不会重新初始化 Meta，不覆盖不同的人工多口径配置。
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from qdrant_client import models
from sqlalchemy import text

from app.clients.mysql_client import meta_client_manager
from app.clients.qdrant_client import qdrant_client_manager
from app.config.app_config import app_config
from app.core.meta.metric_semantic_config import (
    SALES_AMOUNT_DEFAULT_IMPLEMENTATION,
    sales_amount_implementations,
)
from app.core.meta.table_relation_cardinality import (
    UNKNOWN,
    infer_cardinality_from_uniqueness,
)


async def _ensure_column(connection, table: str, column: str, ddl: str) -> bool:
    exists = await connection.execute(text("""
        SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = :table AND column_name = :column
    """), {"table": table, "column": column})
    if exists.scalar():
        return False
    await connection.execute(text(ddl))
    return True


async def _ensure_semantic_columns(connection) -> list[str]:
    added: list[str] = []
    definitions = [
        (
            "metric_info",
            "implementations",
            "ALTER TABLE metric_info ADD COLUMN implementations JSON NULL "
            "COMMENT '指标多计算口径集合；为空时按原有单口径字段工作'",
        ),
        (
            "metric_info",
            "default_implementation",
            "ALTER TABLE metric_info ADD COLUMN default_implementation VARCHAR(128) NULL "
            "COMMENT '多口径指标的默认实现标识'",
        ),
        (
            "table_relation",
            "cardinality",
            "ALTER TABLE table_relation ADD COLUMN cardinality VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN' "
            "COMMENT '关系基数：ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN'",
        ),
    ]
    for table, column, ddl in definitions:
        if await _ensure_column(connection, table, column, ddl):
            added.append(f"{table}.{column}")
    return added


def _loads_json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


async def migrate(connection, *, apply: bool = False, snapshot_dir: Path = Path("/private/tmp")) -> dict:
    async def column_exists(table: str, column: str) -> bool:
        result = await connection.execute(text("""
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = DATABASE() AND table_name = :table AND column_name = :column
        """), {"table": table, "column": column})
        return bool(result.scalar())

    exists = await column_exists("metric_info", "implementations")
    default_exists = await column_exists("metric_info", "default_implementation")
    cardinality_exists = await column_exists("table_relation", "cardinality")
    implementation_column = "implementations" if exists else "NULL AS implementations"
    default_column = "default_implementation" if default_exists else "NULL AS default_implementation"
    metric_result = await connection.execute(text(f"""
        SELECT id, metric_key, name, status, version,
               {implementation_column}, {default_column}
        FROM metric_info WHERE metric_key = :key
    """), {"key": "sales_amount"})
    sales = metric_result.mappings().first()
    if sales is None or sales["status"] != "published":
        raise ValueError("缺少已发布销售额指标")
    sales = dict(sales)
    sales["implementations"] = _loads_json(sales.get("implementations"))

    desired_implementations = sales_amount_implementations()
    desired_default = SALES_AMOUNT_DEFAULT_IMPLEMENTATION
    current_implementations = sales.get("implementations")
    if current_implementations not in (None, [], {}) and current_implementations != desired_implementations:
        raise ValueError("销售额已有不同的多口径配置，拒绝覆盖，请先审核现有配置")
    metric_changed = (
        current_implementations != desired_implementations
        or sales.get("default_implementation") != desired_default
    )

    cardinality_column = "tr.cardinality" if cardinality_exists else "'UNKNOWN' AS cardinality"
    relation_result = await connection.execute(text(f"""
        SELECT tr.id, tr.source_table_id, tr.source_column_id,
               tr.target_table_id, tr.target_column_id, tr.relation_type,
               {cardinality_column}, sc.role AS source_role, tc.role AS target_role
        FROM table_relation tr
        JOIN column_info sc ON sc.id = tr.source_column_id
        JOIN column_info tc ON tc.id = tr.target_column_id
        WHERE tr.status = 'active'
        ORDER BY tr.id
    """))
    relation_updates: list[dict] = []
    relation_conflicts: list[dict] = []
    for row in relation_result.mappings():
        relation = dict(row)
        inferred = infer_cardinality_from_uniqueness(
            source_unique=relation["source_role"] == "primary_key",
            target_unique=relation["target_role"] == "primary_key",
        )
        current = str(relation.get("cardinality") or UNKNOWN)
        if current != UNKNOWN and current != inferred:
            relation_conflicts.append({
                "id": relation["id"], "current": current, "inferred": inferred,
            })
            continue
        if current != inferred:
            relation_updates.append({"id": relation["id"], "cardinality": inferred})

    report = {
        "apply": apply,
        "columns_will_be_added": [
            name for name, present in (
                ("metric_info.implementations", exists),
                ("metric_info.default_implementation", default_exists),
                ("table_relation.cardinality", cardinality_exists),
            ) if not present
        ],
        "metric_key": "sales_amount",
        "metric_will_change": metric_changed,
        "version": sales["version"],
        "default_implementation": desired_default,
        "implementation_keys": [item["implementation_key"] for item in desired_implementations],
        "relation_cardinality_updates": relation_updates,
        "relation_cardinality_conflicts": relation_conflicts,
    }
    if not apply:
        return report

    if metric_changed or relation_updates:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        snapshot = snapshot_dir / f"metric_semantic_before_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
        snapshot.write_text(json.dumps({
            "metric": sales,
            "columns_existed": {
                "metric_info.implementations": exists,
                "metric_info.default_implementation": default_exists,
                "table_relation.cardinality": cardinality_exists,
            },
            "relation_updates": relation_updates,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        report["snapshot"] = str(snapshot)

    added_columns = await _ensure_semantic_columns(connection)
    report["columns_added"] = added_columns

    if metric_changed:
        updated = await connection.execute(text("""
            UPDATE metric_info
            SET implementations = :implementations,
                default_implementation = :default_implementation,
                version = version + 1
            WHERE metric_key = :key AND version = :version
              AND (implementations IS NULL OR JSON_LENGTH(implementations) = 0)
        """), {
            "implementations": json.dumps(desired_implementations, ensure_ascii=False),
            "default_implementation": desired_default,
            "key": "sales_amount",
            "version": sales["version"],
        })
        if updated.rowcount != 1:
            raise RuntimeError("销售额指标已被其他操作修改，本次停止，请重新预览")
        report["version"] = sales["version"] + 1

    for update in relation_updates:
        await connection.execute(text("""
            UPDATE table_relation SET cardinality = :cardinality
            WHERE id = :id AND (cardinality IS NULL OR cardinality = 'UNKNOWN')
        """), update)
    report["metric_id"] = sales["id"]
    report["implementations"] = desired_implementations
    return report


async def sync_index(report: dict) -> None:
    qdrant_client_manager.init()
    try:
        client = qdrant_client_manager.client
        collection = app_config.qdrant.metric_collection
        points, _ = await client.scroll(
            collection_name=collection, limit=2, with_vectors=False,
            scroll_filter=models.Filter(must=[models.FieldCondition(
                key="metric_key", match=models.MatchValue(value="sales_amount"))]),
        )
        if len(points) != 1 or str(points[0].payload.get("id")) != str(report["metric_id"]):
            raise RuntimeError("销售额索引数量或指标 ID 不一致，拒绝更新错误索引")
        await client.set_payload(
            collection_name=collection,
            points=[points[0].id],
            payload={
                "implementations": report["implementations"],
                "default_implementation": report["default_implementation"],
                "version": report["version"],
            },
            wait=True,
        )
    finally:
        await qdrant_client_manager.close()


async def sync(apply: bool = False) -> None:
    meta_client_manager.init()
    try:
        async with meta_client_manager.engine.begin() as connection:
            report = await migrate(connection, apply=apply)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if apply:
            try:
                await sync_index(report)
            except Exception as exc:
                raise RuntimeError(
                    "MySQL 多口径元数据已保存，但 Qdrant payload 同步失败；修复连接后重跑本脚本补齐索引"
                ) from exc
            print("指标语义层元数据迁移完成，Qdrant payload 已同步。")
    finally:
        await meta_client_manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    asyncio.run(sync(parser.parse_args().apply))
