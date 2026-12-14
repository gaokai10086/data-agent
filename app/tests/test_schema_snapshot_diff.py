"""Schema 快照与 Diff 的单元测试与基于真实 DW DDL 的离线回归。"""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.datasource.schema_snapshot import (
    ColumnSnapshot,
    ForeignKeySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    UniqueConstraintSnapshot,
    compute_schema_hash,
    diff_schemas,
)
from app.service.schema_snapshot_service import SchemaScanError, SchemaSnapshotService


def col(
    name,
    column_type,
    *,
    nullable=False,
    default=None,
    pk=False,
    unique=False,
    comment="",
    ordinal=0,
    extra="",
):
    data_type = column_type.split("(")[0]
    return ColumnSnapshot(
        name=name,
        column_type=column_type,
        data_type=data_type,
        is_nullable=nullable,
        column_default=default,
        is_primary_key=pk,
        is_unique=unique,
        comment=comment,
        ordinal_position=ordinal,
        extra=extra,
    )


def table(name, columns, *, comment="", unique_constraints=None):
    for idx, column in enumerate(columns):
        if column.ordinal_position == 0:
            column.ordinal_position = idx + 1
    return TableSnapshot(
        name=name,
        comment=comment,
        columns=columns,
        unique_constraints=unique_constraints or [],
    )


def snap(tables, fks, *, database="dw", captured_at="2026-12-04T00:00:00+00:00"):
    return SchemaSnapshot(
        database=database,
        captured_at=captured_at,
        tables=tables,
        foreign_keys=fks,
    )


def fk(name, source_table, source_columns, target_table, target_columns):
    return ForeignKeySnapshot(
        constraint_name=name,
        source_table=source_table,
        source_columns=list(source_columns),
        target_table=target_table,
        target_columns=list(target_columns),
    )


class SchemaHashTest(unittest.TestCase):
    def test_hash_is_deterministic_and_excludes_captured_at(self):
        base = snap([table("t", [col("a", "INT", pk=True)])], [])
        same_schema_later = base.model_copy(deep=True)
        same_schema_later.captured_at = "2027-01-01T12:00:00+00:00"
        self.assertEqual(compute_schema_hash(base), compute_schema_hash(same_schema_later))

    def test_hash_changes_when_schema_changes(self):
        before = snap([table("t", [col("a", "INT", pk=True)])], [])
        after = snap([table("t", [col("a", "BIGINT", pk=True)])], [])
        self.assertNotEqual(compute_schema_hash(before), compute_schema_hash(after))


class SchemaDiffTest(unittest.TestCase):
    def test_no_change(self):
        before = snap([table("t", [col("a", "INT", pk=True)])], [])
        after = before.model_copy(deep=True)
        diff = diff_schemas(before, after)
        self.assertFalse(diff.changed)
        self.assertEqual(diff.tables_added, [])
        self.assertEqual(diff.tables_deleted, [])
        self.assertEqual(diff.columns_modified, [])
        self.assertEqual(diff.constraints_changed, [])

    def test_table_added_and_deleted(self):
        before = snap([table("a", [col("id", "INT", pk=True)])], [])
        after = snap([table("b", [col("id", "INT", pk=True)])], [])
        diff = diff_schemas(before, after)
        self.assertEqual(diff.tables_added, ["b"])
        self.assertEqual(diff.tables_deleted, ["a"])
        self.assertTrue(diff.changed)

    def test_column_added_deleted_and_modified(self):
        before = snap([
            table("t", [
                col("a", "INT", pk=True),
                col("b", "VARCHAR(32)", comment="old comment"),
                col("gone", "DATE"),
            ])
        ], [])
        after = snap([
            table("t", [
                col("a", "INT", pk=True),
                col("b", "VARCHAR(64)", nullable=True, default="x", comment="new comment"),
                col("new_col", "DECIMAL(12,2)"),
            ])
        ], [])
        diff = diff_schemas(before, after)
        self.assertEqual([c.column for c in diff.columns_added], ["new_col"])
        self.assertEqual([c.column for c in diff.columns_deleted], ["gone"])
        modified = {c.column: c.details for c in diff.columns_modified}
        self.assertIn("b", modified)
        joined = "; ".join(modified["b"])
        self.assertIn("column_type", joined)
        self.assertIn("is_nullable", joined)
        self.assertIn("column_default", joined)
        self.assertIn("comment", joined)

    def test_primary_key_changed(self):
        before = snap([table("t", [col("a", "INT", pk=True), col("b", "INT")])], [])
        after = snap([table("t", [col("a", "INT"), col("b", "INT", pk=True)])], [])
        diff = diff_schemas(before, after)
        pk_changes = [c for c in diff.constraints_changed if c.kind == "PRIMARY_KEY"]
        self.assertEqual(len(pk_changes), 1)
        self.assertEqual(pk_changes[0].change_type, "MODIFIED")

    def test_unique_constraint_changed(self):
        before = snap([table("t", [col("a", "INT", pk=True), col("b", "INT")])], [])
        after = snap([
            table(
                "t",
                [col("a", "INT", pk=True), col("b", "INT", unique=True)],
                unique_constraints=[UniqueConstraintSnapshot(name="uk_b", columns=["b"])],
            )
        ], [])
        diff = diff_schemas(before, after)
        unique_changes = [c for c in diff.constraints_changed if c.kind == "UNIQUE_CONSTRAINT"]
        self.assertEqual([c.change_type for c in unique_changes], ["ADDED"])

    def test_foreign_key_added(self):
        before = snap([
            table("a", [col("id", "INT", pk=True)]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [])
        after = snap([
            table("a", [col("id", "INT", pk=True)]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [fk("fk_ba", "b", ["a_id"], "a", ["id"])])
        diff = diff_schemas(before, after)
        fk_changes = [c for c in diff.constraints_changed if c.kind == "FOREIGN_KEY"]
        self.assertEqual([c.change_type for c in fk_changes], ["ADDED"])

    def test_foreign_key_deleted(self):
        before = snap([
            table("a", [col("id", "INT", pk=True)]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [fk("fk_ba", "b", ["a_id"], "a", ["id"])])
        after = snap([
            table("a", [col("id", "INT", pk=True)]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [])
        diff = diff_schemas(before, after)
        fk_changes = [c for c in diff.constraints_changed if c.kind == "FOREIGN_KEY"]
        self.assertEqual([c.change_type for c in fk_changes], ["DELETED"])

    def test_foreign_key_modified(self):
        before = snap([
            table("a", [col("id", "INT", pk=True), col("id2", "INT")]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [fk("fk_ba", "b", ["a_id"], "a", ["id"])])
        after = snap([
            table("a", [col("id", "INT", pk=True), col("id2", "INT")]),
            table("b", [col("id", "INT", pk=True), col("a_id", "INT")]),
        ], [fk("fk_ba", "b", ["a_id"], "a", ["id2"])])
        diff = diff_schemas(before, after)
        fk_changes = [c for c in diff.constraints_changed if c.kind == "FOREIGN_KEY"]
        self.assertEqual([c.change_type for c in fk_changes], ["MODIFIED"])

    def test_column_rename_is_delete_plus_add(self):
        before = snap([table("t", [col("old_name", "INT", pk=True)])], [])
        after = snap([table("t", [col("new_name", "INT", pk=True)])], [])
        diff = diff_schemas(before, after)
        self.assertEqual([c.column for c in diff.columns_deleted], ["old_name"])
        self.assertEqual([c.column for c in diff.columns_added], ["new_name"])


class RealDwSchemaRegressionTest(unittest.TestCase):
    """基于 data_rebuild/sql/schema.sql 的真实 DW 结构做离线差异回归。"""

    @staticmethod
    def build_real_schema():
        tables = [
            table("dim_user", [
                col("user_id", "VARCHAR(32)", pk=True),
                col("user_name", "VARCHAR(64)"),
                col("gender", "VARCHAR(10)"),
                col("age", "INT"),
                col("city", "VARCHAR(64)"),
                col("province", "VARCHAR(64)"),
                col("user_level", "VARCHAR(32)"),
                col("register_channel", "VARCHAR(32)"),
                col("created_time", "DATETIME"),
            ]),
            table("dim_product", [
                col("product_id", "VARCHAR(32)", pk=True),
                col("product_name", "VARCHAR(128)"),
                col("category_level1", "VARCHAR(64)"),
                col("category_level2", "VARCHAR(64)"),
                col("brand", "VARCHAR(64)"),
                col("market_price", "DECIMAL(10,2)"),
                col("cost_price", "DECIMAL(10,2)"),
            ]),
            table("dim_store", [
                col("store_id", "VARCHAR(32)", pk=True),
                col("store_name", "VARCHAR(128)"),
                col("channel_type", "VARCHAR(32)"),
                col("region", "VARCHAR(32)"),
                col("city", "VARCHAR(64)"),
                col("manager_name", "VARCHAR(64)"),
                col("opened_date", "DATE"),
            ]),
            table("dim_promotion", [
                col("promo_id", "VARCHAR(32)", pk=True),
                col("promo_name", "VARCHAR(128)"),
                col("promo_type", "VARCHAR(32)"),
                col("discount_rate", "DECIMAL(4,2)", default="1.00"),
            ]),
            table("fact_order", [
                col("order_sn", "VARCHAR(32)", pk=True),
                col("user_id", "VARCHAR(32)"),
                col("store_id", "VARCHAR(32)"),
                col("promo_id", "VARCHAR(32)"),
                col("total_sku_count", "INT"),
                col("total_item_quantity", "INT"),
                col("original_amount", "DECIMAL(12,2)"),
                col("discount_amount", "DECIMAL(12,2)"),
                col("pay_amount", "DECIMAL(12,2)"),
                col("order_status", "VARCHAR(32)"),
                col("pay_time", "DATETIME"),
                col("cancel_time", "DATETIME", nullable=True),
            ]),
            table("fact_order_detail", [
                col("detail_id", "BIGINT", pk=True, extra="auto_increment"),
                col("order_sn", "VARCHAR(32)"),
                col("product_id", "VARCHAR(32)"),
                col("buy_quantity", "INT"),
                col("unit_price", "DECIMAL(10,2)"),
                col("unit_cost", "DECIMAL(10,2)"),
                col("total_sales_amount", "DECIMAL(12,2)"),
                col("total_cost_amount", "DECIMAL(12,2)"),
                col("gross_profit", "DECIMAL(12,2)"),
            ]),
        ]
        fks = [
            fk("fk_order_user", "fact_order", ["user_id"], "dim_user", ["user_id"]),
            fk("fk_order_store", "fact_order", ["store_id"], "dim_store", ["store_id"]),
            fk("fk_order_promo", "fact_order", ["promo_id"], "dim_promotion", ["promo_id"]),
            fk("fk_detail_order", "fact_order_detail", ["order_sn"], "fact_order", ["order_sn"]),
            fk("fk_detail_product", "fact_order_detail", ["product_id"], "dim_product", ["product_id"]),
        ]
        return snap(tables, fks)

    def test_diff_detects_realistic_mutations(self):
        before = self.build_real_schema()
        after = self.build_real_schema()

        after.tables.append(table("dim_campaign", [
            col("campaign_id", "VARCHAR(32)", pk=True),
            col("campaign_name", "VARCHAR(128)"),
        ]))
        after.tables.remove(next(t for t in after.tables if t.name == "dim_promotion"))
        fact_order = next(t for t in after.tables if t.name == "fact_order")
        fact_order.columns.append(col("settle_amount", "DECIMAL(12,2)"))
        pay_amount = next(c for c in fact_order.columns if c.name == "pay_amount")
        pay_amount.column_type = "DECIMAL(14,2)"
        cancel_time = next(c for c in fact_order.columns if c.name == "cancel_time")
        cancel_time.is_nullable = False
        dim_user = next(t for t in after.tables if t.name == "dim_user")
        dim_user.columns = [c for c in dim_user.columns if c.name != "register_channel"]
        after.foreign_keys = [f for f in after.foreign_keys if f.constraint_name != "fk_order_promo"]

        diff = diff_schemas(before, after)
        self.assertTrue(diff.changed)
        self.assertEqual(diff.tables_added, ["dim_campaign"])
        self.assertEqual(diff.tables_deleted, ["dim_promotion"])
        self.assertEqual([c.column for c in diff.columns_added], ["settle_amount"])
        self.assertEqual([c.column for c in diff.columns_deleted], ["register_channel"])
        modified = {(c.table, c.column): c.details for c in diff.columns_modified}
        self.assertIn(("fact_order", "pay_amount"), modified)
        self.assertIn(("fact_order", "cancel_time"), modified)
        fk_deleted = [
            c for c in diff.constraints_changed
            if c.kind == "FOREIGN_KEY" and c.change_type == "DELETED"
        ]
        self.assertTrue(any("fk_order_promo" in d for c in fk_deleted for d in c.details))


class SchemaSnapshotServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_capture_returns_snapshot(self):
        expected = snap([table("t", [col("a", "INT", pk=True)])], [])
        connector = SimpleNamespace(get_schema_snapshot=AsyncMock(return_value=expected))
        result = await SchemaSnapshotService(connector).capture()
        self.assertEqual(result.database, "dw")
        self.assertEqual(len(result.tables), 1)

    async def test_scan_failure_does_not_misreport_deletion(self):
        connector = SimpleNamespace(
            get_schema_snapshot=AsyncMock(side_effect=RuntimeError("connection lost"))
        )
        with self.assertRaises(SchemaScanError):
            await SchemaSnapshotService(connector).capture()

    async def test_empty_snapshot_is_rejected(self):
        connector = SimpleNamespace(get_schema_snapshot=AsyncMock(return_value=snap([], [])))
        with self.assertRaises(SchemaScanError):
            await SchemaSnapshotService(connector).capture()


if __name__ == "__main__":
    unittest.main()
