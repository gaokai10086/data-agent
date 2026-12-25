"""Schema Linking V2.0 离线单元测试。

覆盖：
- 多关键词证据聚合与字段唯一标识
- 跨表同名字段隔离
- 显式业务别名低分字段保护
- 指标与枚举字段保护
- 多表 JOIN 路径与关联字段补齐
- 动态压缩、必需字段完整性与不可恢复显式异常
- 证据冲突、缺失元数据与无关指标隔离
- 确定性输出
- 完整 Graph 与 Lean Graph 共享同一批 Schema Linking 节点
"""
from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace

from app.agent.data_agent.nodes.column_recall import column_recall
from app.agent.data_agent.nodes.extract_keywords import extract_keywords
from app.agent.data_agent.nodes.filter_table_info import (
    SchemaCompletenessError,
    filter_table_info,
)
from app.agent.data_agent.nodes.merge_retrieved_info import (
    _select_metrics_by_relevance,
    merge_retrieved_info,
)
from app.agent.data_agent.schema_evidence import build_schema_evidence
from app.agent.data_agent.state import DataAgentState


def table(name: str, columns: list[dict]) -> dict:
    return {"name": name, "role": "fact", "description": name, "columns": columns}


def column(
    name: str,
    role: str = "dimension",
    description: str = "",
    alias: list[str] | None = None,
    examples: list | None = None,
) -> dict:
    return {
        "name": name,
        "type": "VARCHAR",
        "role": role,
        "description": description or name,
        "alias": alias or [],
        "examples": examples or [],
    }


def recalled(table_name: str, column_name: str, score: float, **extra) -> dict:
    return {
        "id": f"{table_name}.{column_name}",
        "unique_id": f"{table_name}.{column_name}",
        "column_id": extra.pop("column_id", f"id-{table_name}-{column_name}"),
        "table_name": table_name,
        "name": column_name,
        "column_name": column_name,
        "type": "VARCHAR",
        "role": extra.pop("role", "dimension"),
        "description": extra.pop("description", column_name),
        "alias": extra.pop("alias", []),
        "examples": extra.pop("examples", []),
        "score": score,
        "max_score": score,
        "hit_count": extra.pop("hit_count", 1),
        "search_terms": extra.pop("search_terms", []),
        "evidence": extra.pop("evidence", []),
        **extra,
    }


def runtime(context: dict | None = None):
    return SimpleNamespace(context=context or {}, stream_writer=lambda _payload: None)


class EmbeddingStub:
    def __init__(self, vectors: dict[str, list[float]]):
        self.vectors = vectors
        self.calls: list[str] = []

    async def aembed_documents(self, terms: list[str]):
        self.calls.extend(terms)
        return [self.vectors[term] for term in terms]


class ColumnRepoStub:
    def __init__(self, mapping: dict[float, list[dict]]):
        self.mapping = mapping
        self.calls = 0

    async def search(self, vector, limit: int = 10):
        self.calls += 1
        return list(self.mapping.get(vector[0], []))[:limit]


class FakeColumn:
    def __init__(self, column_id, table_id, name, role="dimension", description="", alias=None, examples=None):
        self.id = column_id
        self.table_id = table_id
        self.name = name
        self.type = "VARCHAR"
        self.role = role
        self.description = description
        self.alias = alias or []
        self.examples = examples or []


class FakeTable:
    def __init__(self, table_id, name, role="fact", description=""):
        self.id = table_id
        self.name = name
        self.role = role
        self.description = description


class FakeMetric:
    def __init__(self):
        self.id = "metric-sales"
        self.name = "销售额"
        self.metric_key = "sales_amount"
        self.description = "已完成订单实付金额"
        self.formula = "SUM(fact_order.pay_amount)"
        self.fact_table = "fact_order"
        self.measure_column = "pay_amount"
        self.aggregation = "SUM"
        self.time_column = "pay_time"
        self.filters = [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}]
        self.dimensions = [{"name": "大区", "column": "dim_store.region"}]
        self.alias = ["销售金额", "成交金额"]
        self.relevant_columns = ["fact_order.pay_amount"]


class FakeMetaRepository:
    def __init__(self):
        self.tables = {
            "fact_order": FakeTable(1, "fact_order"),
            "dim_user": FakeTable(2, "dim_user", "dimension"),
            "dim_store": FakeTable(3, "dim_store", "dimension"),
        }
        self.columns = {
            1: [
                FakeColumn("c-pay", 1, "pay_amount", "measure", "实付金额", ["实付金额"]),
                FakeColumn("c-time", 1, "pay_time", "dimension", "支付时间", ["支付时间"]),
                FakeColumn("c-status", 1, "order_status", "dimension", "订单状态", ["订单状态"]),
                FakeColumn("c-order", 1, "order_sn", "primary_key", "订单号", ["订单号"]),
                FakeColumn("c-uid", 1, "user_id", "foreign_key", "用户ID", ["用户"]),
            ],
            2: [
                FakeColumn("c-user-level", 2, "user_level", "dimension", "会员等级", ["会员等级"]),
                FakeColumn("c-user-name", 2, "user_name", "dimension", "用户姓名", ["姓名"]),
                FakeColumn("c-user-id", 2, "user_id", "primary_key", "用户ID", ["用户编号"]),
            ],
            3: [
                FakeColumn("c-region", 3, "region", "dimension", "大区", ["大区"]),
                FakeColumn("c-store-id", 3, "store_id", "primary_key", "门店ID", ["门店编号"]),
            ],
        }
        self.metric = FakeMetric()

    async def get_metric_by_name(self, name: str):
        return self.metric if name == "销售额" else None

    async def get_metric_by_key(self, key: str):
        return self.metric if key == "sales_amount" else None

    async def get_table_by_name(self, name: str):
        return self.tables.get(name)

    async def get_table_by_id(self, table_id: int):
        return next((t for t in self.tables.values() if t.id == table_id), None)

    async def list_columns_by_table_id(self, table_id: int):
        return list(self.columns.get(table_id, []))

    async def get_column_by_id(self, column_id: str):
        for columns in self.columns.values():
            for col in columns:
                if col.id == column_id:
                    return col
        return None


class SchemaLinkingV2OfflineTest(unittest.IsolatedAsyncioTestCase):
    async def test_multi_keyword_evidence_aggregation_and_unique_column_id(self):
        embedding = EmbeddingStub({"1": [1.0], "2": [2.0], "查询": [3.0]})
        repo = ColumnRepoStub({
            1.0: [{"column_id": "c1", "table_id": 1, "table_name": "dim_product",
                   "column_name": "category_level1", "alias": ["一级类目"], "score": 0.8}],
            2.0: [
                {"column_id": "c1", "table_id": 1, "table_name": "dim_product",
                 "column_name": "category_level1", "alias": ["一级类目"], "score": 0.7},
                {"column_id": "c2", "table_id": 1, "table_name": "dim_product",
                 "column_name": "product_name", "alias": ["商品名称"], "score": 0.75},
            ],
            3.0: [],
        })
        state = {"query": "查询", "keywords": ["1", "2", "1"]}
        result = await column_recall(state, runtime({
            "column_qdrant_repository": repo,
            "embedding_client": embedding,
        }))
        records = {item["id"]: item for item in result["retrieved_columns"]}
        self.assertEqual(set(records), {"dim_product.category_level1", "dim_product.product_name"})
        category = records["dim_product.category_level1"]
        self.assertEqual(category["id"], "dim_product.category_level1")
        self.assertEqual(category["column_id"], "c1")
        self.assertEqual(category["max_score"], 0.8)
        self.assertEqual(category["hit_count"], 2)
        self.assertEqual(category["search_terms"], ["1", "2"])
        self.assertEqual(len(category["evidence"]), 2)
        self.assertEqual({hit["rank"] for hit in category["evidence"]}, {1})
        self.assertEqual({hit["source"] for hit in category["evidence"]}, {"column_semantic"})
        # 检索词 1、2、查询各一次 Embedding / 一次检索，不因多命中增加调用。
        self.assertEqual(embedding.calls, ["1", "2", "查询"])
        self.assertEqual(repo.calls, 3)

    async def test_same_name_columns_in_different_tables_are_isolated(self):
        embedding = EmbeddingStub({"t": [1.0], "查询": [2.0]})
        repo = ColumnRepoStub({
            1.0: [
                {"column_id": "u-city", "table_name": "dim_user", "column_name": "city", "score": 0.61},
                {"column_id": "s-city", "table_name": "dim_store", "column_name": "city", "score": 0.42},
            ],
            2.0: [
                {"column_id": "s-city", "table_name": "dim_store", "column_name": "city", "score": 0.33},
            ],
        })
        result = await column_recall({"query": "查询", "keywords": ["t"]}, runtime({
            "column_qdrant_repository": repo,
            "embedding_client": embedding,
        }))
        records = {item["id"]: item for item in result["retrieved_columns"]}
        self.assertEqual(set(records), {"dim_user.city", "dim_store.city"})
        self.assertEqual(records["dim_user.city"]["max_score"], 0.61)
        self.assertEqual(records["dim_store.city"]["max_score"], 0.42)
        self.assertEqual(records["dim_user.city"]["column_id"], "u-city")
        self.assertEqual(records["dim_store.city"]["column_id"], "s-city")
        self.assertEqual(records["dim_store.city"]["hit_count"], 2)

    async def test_explicit_business_alias_protects_low_score_field(self):
        noise_columns = [column(f"noise_{index}", description="无关字段") for index in range(46)]
        schema = [
            table("dim_user", [
                column("user_id", "primary_key", "用户编号", ["用户编号"]),
                column("user_level", "dimension", "会员等级", ["会员等级"]),
                *noise_columns,
            ]),
        ]
        retrieved = [
            recalled("dim_user", "user_level", 0.05, alias=["会员等级"], role="dimension"),
            *[
                recalled("dim_user", f"noise_{index}", 0.5 - index * 0.005)
                for index in range(46)
            ],
        ]
        state = {
            "query": "2025年各会员等级销售额",
            "keywords": ["会员等级"],
            "table_infos": schema,
            "retrieved_columns": retrieved,
            "metric_infos": [],
            "table_relations": [],
            "retrieved_values": [],
            "retrieved_examples": [],
        }
        result = await filter_table_info(state, runtime())
        compressed_user = next(t for t in result["table_infos"] if t["name"] == "dim_user")
        names = [c["name"] for c in compressed_user["columns"]]
        self.assertIn("user_level", names)
        required = {item["id"]: item for item in result["schema_compression_info"]["required_fields"]}
        self.assertIn("dim_user.user_level", required)
        self.assertIn("business_alias:会员等级", required["dim_user.user_level"]["required_reasons"])
        self.assertEqual(result["schema_completeness_status"], "PASSED")
        self.assertGreater(result["schema_compression_info"]["schema_size"]["before_column_count"], len(names))

    async def test_metric_and_enum_fields_are_required_and_retained(self):
        schema = [
            table("fact_order", [
                column("order_sn", "primary_key", "订单号"),
                column("pay_amount", "measure", "实付金额"),
                column("pay_time", "dimension", "支付时间"),
                column("order_status", "dimension", "订单状态"),
                column("note_a", "dimension", "无关备注"),
            ]),
            table("dim_user", [
                column("user_id", "primary_key", "用户编号"),
                column("user_level", "dimension", "会员等级", ["会员等级"], ["钻石会员"]),
                column("user_name", "dimension", "用户姓名", ["姓名"]),
            ]),
        ]
        metric_infos = [{
            "name": "销售额", "metric_key": "sales_amount", "formula": "SUM(fact_order.pay_amount)",
            "fact_table": "fact_order", "measure_column": "pay_amount", "time_column": "pay_time",
            "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
            "dimensions": [{"name": "用户", "column": "dim_user.user_id"}],
            "relevant_columns": ["fact_order.pay_amount"],
        }]
        state = {
            "query": "2025年钻石会员销售额",
            "keywords": ["钻石会员", "销售额"],
            "table_infos": schema,
            "retrieved_columns": [
                recalled("dim_user", "user_level", 0.2, alias=["会员等级"], examples=["钻石会员"]),
                recalled("fact_order", "pay_amount", 0.7, role="measure"),
            ],
            "retrieved_values": [{
                "id": "v-diamond", "table_name": "dim_user", "column_name": "user_level",
                "column_id": "id-dim_user-user_level", "value": "钻石会员", "matched_text": "钻石会员",
            }],
            "metric_infos": metric_infos,
            "table_relations": [],
            "retrieved_examples": [],
        }
        result = await filter_table_info(state, runtime())
        required = {item["id"]: item for item in result["schema_compression_info"]["required_fields"]}
        for ref in (
            "fact_order.pay_amount", "fact_order.pay_time", "fact_order.order_status", "dim_user.user_level",
        ):
            self.assertIn(ref, required)
        self.assertTrue(any(reason.startswith("metric_dependency:") for reason in required["fact_order.pay_amount"]["required_reasons"]))
        self.assertTrue(any(reason.startswith("enum_value:") for reason in required["dim_user.user_level"]["required_reasons"]))
        flattened = {
            f"{t['name']}.{c['name']}" for t in result["table_infos"] for c in t["columns"]
        }
        self.assertTrue({"fact_order.pay_amount", "fact_order.pay_time", "fact_order.order_status", "dim_user.user_level"} <= flattened)

    async def test_multi_table_join_path_and_relation_fields_completed(self):
        schema = [
            table("fact_order", [
                column("order_sn", "primary_key", "订单号"),
                column("store_id", "foreign_key", "门店编码"),
                column("pay_amount", "measure", "实付金额"),
                column("pay_time", "dimension", "支付时间"),
                column("order_status", "dimension", "订单状态"),
                *[column(f"fo_noise_{i}") for i in range(10)],
            ]),
            table("fact_order_detail", [
                column("detail_id", "primary_key", "明细ID"),
                column("order_sn", "foreign_key", "订单号"),
                column("product_id", "foreign_key", "商品编码"),
                column("total_sales_amount", "measure", "销售金额"),
                *[column(f"fod_noise_{i}") for i in range(10)],
            ]),
            table("dim_product", [
                column("product_id", "primary_key", "商品编码"),
                column("category_level1", "dimension", "一级类目", ["一级类目"]),
                *[column(f"dp_noise_{i}") for i in range(10)],
            ]),
            table("dim_store", [
                column("store_id", "primary_key", "门店编码"),
                column("region", "dimension", "大区", ["大区"], ["华北"]),
                *[column(f"ds_noise_{i}") for i in range(10)],
            ]),
        ]
        relations = [
            {"source_table": "fact_order", "source_column": "order_sn", "target_table": "fact_order_detail",
             "target_column": "order_sn", "operator": "="},
            {"source_table": "fact_order_detail", "source_column": "product_id", "target_table": "dim_product",
             "target_column": "product_id", "operator": "="},
            {"source_table": "fact_order", "source_column": "store_id", "target_table": "dim_store",
             "target_column": "store_id", "operator": "="},
        ]
        state = {
            "query": "2025年华北地区各一级类目销售额",
            "keywords": ["华北", "一级类目", "销售额"],
            "table_infos": schema,
            "retrieved_columns": [
                recalled("fact_order", "pay_amount", 0.7),
                recalled("fact_order_detail", "total_sales_amount", 0.65),
                recalled("dim_product", "category_level1", 0.6, alias=["一级类目"]),
                recalled("dim_store", "region", 0.4, alias=["大区"], examples=["华北"]),
            ],
            "retrieved_values": [{
                "id": "v-north", "table_name": "dim_store", "column_name": "region",
                "column_id": "id-dim_store-region", "value": "华北", "matched_text": "华北",
            }],
            "metric_infos": [{
                "name": "销售额", "metric_key": "sales_amount", "fact_table": "fact_order",
                "measure_column": "pay_amount", "time_column": "pay_time",
                "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
                "dimensions": [],
            }],
            "table_relations": relations,
            "retrieved_examples": [],
        }
        result = await filter_table_info(state, runtime())
        compressed_tables = {t["name"]: {c["name"] for c in t["columns"]} for t in result["table_infos"]}
        self.assertTrue({"fact_order", "fact_order_detail", "dim_product", "dim_store"} <= set(compressed_tables))
        self.assertIn("order_sn", compressed_tables["fact_order"])
        self.assertIn("order_sn", compressed_tables["fact_order_detail"])
        self.assertIn("product_id", compressed_tables["fact_order_detail"])
        self.assertIn("product_id", compressed_tables["dim_product"])
        self.assertIn("store_id", compressed_tables["fact_order"])
        self.assertIn("store_id", compressed_tables["dim_store"])
        self.assertIn("category_level1", compressed_tables["dim_product"])
        self.assertIn("region", compressed_tables["dim_store"])
        info = result["schema_compression_info"]
        self.assertEqual(info["metadata_warnings"], [])
        self.assertTrue(info["join_path_completion"]["complete"])
        self.assertEqual(len(info["required_join_paths"]), 3)
        self.assertEqual(info["required_field_retention_rate"], 1.0)

    async def test_dynamic_compression_small_preserved_large_trimmed_and_exception(self):
        # 小候选 Schema：有必需字段但总量低于阈值，完整保留。
        small_schema = [
            table("fact_order", [
                column("order_sn", "primary_key", "订单号"),
                column("order_status", "dimension", "订单状态"),
                column("pay_amount", "measure", "优惠金额", ["优惠金额"]),
                column("other", "dimension", "其他"),
            ]),
        ]
        small_state = {
            "query": "2025年优惠金额合计",
            "keywords": ["优惠金额"],
            "table_infos": small_schema,
            "retrieved_columns": [recalled("fact_order", "pay_amount", 0.5, alias=["优惠金额"])],
            "metric_infos": [], "table_relations": [], "retrieved_values": [], "retrieved_examples": [],
        }
        small_result = await filter_table_info(small_state, runtime())
        info = small_result["schema_compression_info"]
        self.assertEqual(info["mode"], "unchanged_small_schema")
        self.assertEqual(info["schema_size"]["before_column_count"], info["schema_size"]["after_column_count"])
        self.assertEqual(info["compression_ratio"], 1.0)
        self.assertEqual(info["required_field_retention_rate"], 1.0)

        # 大候选 Schema：必需字段 + 排序后的高相关可选字段保留，低相关字段被动态裁剪。
        large_schema = [table("fact_order", [
            column("order_sn", "primary_key", "订单号"),
            column("order_status", "dimension", "订单状态"),
            column("pay_amount", "measure", "优惠金额", ["优惠金额"]),
            *[column(f"optional_{index}", description="可选字段") for index in range(60)],
        ])]
        large_retrieved = [recalled("fact_order", "pay_amount", 0.5, alias=["优惠金额"])]
        for index in range(60):
            large_retrieved.append(recalled("fact_order", f"optional_{index}", 0.9 - index * 0.01))
        large_state = {
            "query": "2025年优惠金额合计",
            "keywords": ["优惠金额"],
            "table_infos": large_schema,
            "retrieved_columns": large_retrieved,
            "metric_infos": [], "table_relations": [], "retrieved_values": [], "retrieved_examples": [],
        }
        large_result = await filter_table_info(large_state, runtime())
        info = large_result["schema_compression_info"]
        self.assertEqual(info["mode"], "dynamic_trim")
        self.assertLess(info["schema_size"]["after_column_count"], info["schema_size"]["before_column_count"])
        self.assertLess(info["compression_ratio"], 1.0)
        self.assertEqual(info["required_field_retention_rate"], 1.0)
        retained_names = {c["name"] for c in large_result["table_infos"][0]["columns"]}
        self.assertIn("pay_amount", retained_names)
        self.assertIn("optional_0", retained_names)
        self.assertNotIn("optional_59", retained_names)
        self.assertTrue(info["retention_decisions"]["deleted"])

        # 必需字段在压缩前候选 Schema 就不存在：显式抛错，不静默继续生成 SQL。
        missing_state = {
            "query": "2025年销售额",
            "keywords": ["销售额"],
            "table_infos": [table("fact_order", [column("pay_amount", "measure", "实付金额")])],
            "retrieved_columns": [recalled("fact_order", "pay_amount", 0.7)],
            "metric_infos": [{
                "name": "销售额", "metric_key": "sales_amount", "fact_table": "fact_order",
                "measure_column": "pay_amount", "time_column": "pay_time",
                "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
            }],
            "table_relations": [], "retrieved_values": [], "retrieved_examples": [],
        }
        with self.assertRaises(SchemaCompletenessError) as context:
            await filter_table_info(missing_state, runtime())
        error_info = context.exception.schema_compression_info
        self.assertEqual(error_info["recovery"]["status"], "failed")
        self.assertTrue(error_info["recovery"]["degraded"])
        self.assertIn("fact_order.pay_time", error_info["missing_required_field_ids"])
        self.assertIn("fact_order.order_status", error_info["missing_required_field_ids"])

    async def test_evidence_conflict_missing_metadata_and_irrelevant_metric(self):
        schema = [
            table("dim_promotion", [
                column("promo_id", "primary_key", "活动编码"),
                column("promo_type", "dimension", "促销类型", ["促销类型"]),
                column("promo_name", "dimension", "促销名称", ["促销名称"]),
            ]),
        ]
        evidence = build_schema_evidence(
            query="各促销类型销售额",
            keywords=["促销类型", "销售额"],
            retrieved_columns=[
                recalled("dim_promotion", "promo_type", 0.1, alias=["促销类型"]),
                recalled("dim_promotion", "promo_name", 0.9, alias=["促销名称"]),
                {"table_name": "", "column_name": "ghost", "score": 0.5},
            ],
            retrieved_values=[],
            metric_infos=[{"name": "不完整指标", "fact_table": None, "measure_column": None}],
            table_infos=schema,
            table_relations=[],
            retrieved_examples=[{
                "id": "golden-1", "score": 0.8,
                "sql": "SELECT promo_name, COUNT(*) FROM dim_promotion GROUP BY promo_name",
                "tables": ["dim_promotion"],
            }],
        )
        promo_type = evidence["columns"]["dim_promotion.promo_type"]
        promo_name = evidence["columns"]["dim_promotion.promo_name"]
        self.assertTrue(promo_type["required"])
        self.assertIn("meta_alias", promo_type["sources"])
        self.assertIn("column_semantic", promo_type["sources"])
        # 金标 SQL 引用的 promo_name 只能是弱辅助证据，不能变成必需字段。
        self.assertIn("golden_sql", promo_name["sources"])
        self.assertFalse(promo_name["required"])
        self.assertTrue(any("metric_missing_dependency_metadata" in w for w in evidence["metadata_warnings"]))
        self.assertTrue(any("missing_table_or_name" in w for w in evidence["metadata_warnings"]))

        # 无关指标不能因为向量 top1 被选中去保护字段。
        selected = _select_metrics_by_relevance(
            [{"name": "销售额", "metric_key": "sales_amount", "alias": ["销售金额"], "score": 0.99}],
            keywords=["门店", "数量"],
            query="各门店数量是多少？",
        )
        self.assertEqual(selected, [])

    async def test_merge_retrieved_info_fuses_sources_and_keeps_golden_non_required(self):
        repo = FakeMetaRepository()
        state = DataAgentState(
            query="2025年钻石会员各会员等级销售额",
            keywords=["钻石会员", "会员等级", "销售额"],
            retrieved_columns=[
                recalled("dim_user", "user_level", 0.12, column_id="c-user-level", alias=["会员等级"],
                         description="会员等级", role="dimension"),
                recalled("fact_order", "pay_amount", 0.72, column_id="c-pay", role="measure"),
            ],
            retrieved_values=[{
                "id": "v-diamond", "table_name": "dim_user", "column_name": "user_level",
                "column_id": "c-user-level", "value": "钻石会员", "matched_text": "钻石会员",
            }],
            retrieved_metrics=[{
                "name": "销售额", "metric_key": "sales_amount", "alias": ["销售金额"], "score": 0.8,
            }],
            retrieved_examples=[{
                "id": "golden-1", "score": 0.7, "tables": ["dim_user", "fact_order"],
                "sql": "SELECT u.user_name, SUM(o.pay_amount) FROM fact_order o JOIN dim_user u ON o.user_id=u.user_id GROUP BY u.user_name",
            }],
            table_infos=[], table_relations=[], metric_infos=[],
        )
        result = await merge_retrieved_info(state, runtime({"meta_mysql_repository": repo}))
        evidence = result["schema_evidence"]
        user_level = evidence["columns"]["dim_user.user_level"]
        self.assertTrue(user_level["required"])
        self.assertIn("enum_value", user_level["sources"])
        self.assertIn("meta_alias", user_level["sources"])
        self.assertIn("column_semantic", user_level["sources"])
        pay_amount = evidence["columns"]["fact_order.pay_amount"]
        self.assertTrue(pay_amount["required"])
        self.assertIn("metric_dependency", pay_amount["sources"])
        self.assertIn("fact_order.order_status", evidence["columns"])
        self.assertIn("fact_order.pay_time", evidence["columns"])
        golden_user = evidence["columns"].get("dim_user.user_name")
        self.assertIsNotNone(golden_user)
        self.assertIn("golden_sql", golden_user["sources"])
        self.assertFalse(golden_user["required"])
        tables = {t["name"]: t for t in result["table_infos"]}
        self.assertIn("dim_user", tables)
        self.assertIn("fact_order", tables)
        self.assertIn("user_level", {c["name"] for c in tables["dim_user"]["columns"]})

    async def test_deterministic_outputs(self):
        schema = [
            table("fact_order", [
                column("order_sn", "primary_key", "订单号"),
                column("user_id", "foreign_key", "用户编号"),
                column("order_status", "dimension", "订单状态"),
                column("pay_amount", "measure", "优惠金额", ["优惠金额"]),
                *[column(f"opt_{i}") for i in range(30)],
            ]),
            table("dim_user", [
                column("user_id", "primary_key", "用户编号"),
                column("user_level", "dimension", "会员等级", ["会员等级"]),
            ]),
        ]
        retrieved = [
            recalled("fact_order", "pay_amount", 0.5, alias=["优惠金额"]),
            recalled("dim_user", "user_level", 0.2, alias=["会员等级"]),
            *[recalled("fact_order", f"opt_{i}", 0.8 - i * 0.01) for i in range(30)],
        ]
        relations = [{
            "source_table": "fact_order", "source_column": "user_id", "target_table": "dim_user",
            "target_column": "user_id", "operator": "=",
        }]
        state_base = {
            "query": "2025年各会员等级优惠金额",
            "keywords": ["会员等级", "优惠金额"],
            "table_infos": schema,
            "retrieved_columns": retrieved,
            "retrieved_values": [],
            "metric_infos": [],
            "table_relations": relations,
            "retrieved_examples": [{
                "id": "g1", "score": 0.6, "tables": ["fact_order"],
                "sql": "SELECT pay_amount FROM fact_order",
            }],
        }
        evidence_1 = build_schema_evidence(**{k: v for k, v in state_base.items() if k != "table_relations"})
        evidence_2 = build_schema_evidence(**{k: v for k, v in state_base.items() if k != "table_relations"})
        self.assertEqual(json.dumps(evidence_1, sort_keys=True, ensure_ascii=False),
                         json.dumps(evidence_2, sort_keys=True, ensure_ascii=False))
        result_1 = await filter_table_info(copy.deepcopy(state_base), runtime())
        result_2 = await filter_table_info(copy.deepcopy(state_base), runtime())
        self.assertEqual(result_1["table_infos"], result_2["table_infos"])
        self.assertEqual(
            json.dumps(result_1["schema_compression_info"], sort_keys=True, ensure_ascii=False),
            json.dumps(result_2["schema_compression_info"], sort_keys=True, ensure_ascii=False),
        )

        # 关键词顺序稳定（不再受 set 顺序影响）
        keyword_state = DataAgentState(query="2025年各会员等级的优惠金额合计是多少？")
        kw_1 = await extract_keywords(keyword_state, runtime())
        kw_2 = await extract_keywords(keyword_state, runtime())
        self.assertEqual(kw_1["keywords"], kw_2["keywords"])
        self.assertEqual(kw_1["keywords"][-1], "2025年各会员等级的优惠金额合计是多少？")
        self.assertEqual(len(kw_1["keywords"]), len(set(kw_1["keywords"])))

    async def test_full_and_lean_graph_reuse_same_schema_linking_nodes(self):
        from app.agent.data_agent.graph import graph as full_graph
        from app.agent.data_agent.query_graph import data_query_graph as lean_graph

        shared_nodes = [
            "extract_keywords", "column_recall", "value_recall", "metric_recall", "example_recall",
            "merge_retrieved_info", "build_schema_context",
            "add_context", "generate_sql", "validate_sql", "correct_sql", "execute_sql", "translate_error",
        ]
        for node_name in shared_nodes:
            self.assertIn(node_name, full_graph.nodes)
            self.assertIn(node_name, lean_graph.nodes)
            self.assertEqual(str(full_graph.nodes[node_name].bound), str(lean_graph.nodes[node_name].bound))
        self.assertNotIn("resolve_table_relations", full_graph.nodes)
        self.assertNotIn("filter_table_info", full_graph.nodes)
        self.assertNotIn("resolve_table_relations", lean_graph.nodes)
        self.assertNotIn("filter_table_info", lean_graph.nodes)
        for presentation_node in (
            "result_analysis", "chart_decision", "chart_generate", "insight_generation",
            "followup_suggestions", "join_final_outputs", "present_result",
        ):
            self.assertIn(presentation_node, full_graph.nodes)
            self.assertNotIn(presentation_node, lean_graph.nodes)


if __name__ == "__main__":
    unittest.main()
