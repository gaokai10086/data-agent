#!/usr/bin/env python3
"""把 50 条已验证金标 SQL 灌入 Qdrant data_agent_sql_examples（先删后建）。

与 app/scripts/seed_gold_examples.py 不同：这里使用 data_rebuild 生成并经过
SQL 对账的金标文件，保证 question/sql 与当前 dw 六张表物理结构一致。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qdrant_client.http import models as rest_models

from app.clients.embedding_client import embedding_client_manager
from app.clients.qdrant_client import qdrant_client_manager


COLLECTION = "data_agent_sql_examples"
TABLE_RE = re.compile(r"\b(?:from|join)\s+`?(\w+)`?", re.IGNORECASE)


def extract_tables(sql: str) -> list[str]:
    tables = set()
    for match in TABLE_RE.finditer(sql):
        name = match.group(1)
        if name.startswith(("dim_", "fact_")):
            tables.add(name)
    return sorted(tables)


async def seed(goldens_path: Path):
    goldens = [json.loads(line) for line in goldens_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    embedding_client_manager.init()
    qdrant_client_manager.init()
    client = qdrant_client_manager.client
    embedding = embedding_client_manager.client
    try:
        if await client.collection_exists(COLLECTION):
            await client.delete_collection(COLLECTION)
        await client.create_collection(
            collection_name=COLLECTION,
            vectors_config=rest_models.VectorParams(size=1024, distance=rest_models.Distance.COSINE),
        )

        points = []
        for g in goldens:
            question = g["question"]
            sql = g["sql"].strip().rstrip(";")
            point_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{question}_{sql}"))
            vector = embedding.embed_query(question)
            points.append(rest_models.PointStruct(
                id=point_id,
                vector=vector,
                payload={
                    "id": point_id,
                    "question": question,
                    "sql": sql,
                    "pattern": "零售数仓标准范式",
                    "tables": extract_tables(sql),
                    "dialect": "mysql",
                    "difficulty": "中等",
                },
            ))
        await client.upsert(collection_name=COLLECTION, points=points)
        print(f"seeded {len(points)} golden SQL examples into {COLLECTION}")
    finally:
        await qdrant_client_manager.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--goldens", default=str(ROOT / "data_rebuild/artifacts/dataset_v2/intelligent_query_goldens.jsonl"))
    a = ap.parse_args()
    asyncio.run(seed(Path(a.goldens)))
