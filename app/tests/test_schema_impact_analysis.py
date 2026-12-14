"""Schema 变更后的知识影响分析单元测试。"""
import unittest

from app.core.datasource.schema_snapshot import (
    ColumnChange,
    ConstraintChange,
    SchemaDiff,
)
from app.service.schema_impact_analysis import analyze_impact


def make_diff(
    *,
    tables_deleted=None,
    columns_deleted=None,
    columns_modified=None,
    columns_added=None,
    fk_changes=False,
):
    return SchemaDiff(
        old_database="dw",
        new_database="dw",
        old_hash="a",
        new_hash="b",
        changed=True,
        tables_deleted=tables_deleted or [],
        columns_deleted=columns_deleted or [],
        columns_modified=columns_modified or [],
        columns_added=columns_added or [],
        constraints_changed=[
            ConstraintChange(
                table="fact_order", kind="FOREIGN_KEY", change_type="DELETED",
                details=["fk_order_user"],
            )
        ] if fk_changes else [],
    )


def metric(key, fact_table="fact_order", measure="pay_amount", **kwargs):
    base = {
        "metric_key": key,
        "name": key,
        "fact_table": fact_table,
        "measure_column": measure,
        "time_column": "pay_time",
        "filters": [{"column": "order_status"}],
        "dimensions": [],
        "relevant_columns": [f"{fact_table}.{measure}"],
        "decomposition": kwargs.pop("decomposition", None),
    }
    base.update(kwargs)
    return base


class ImpactAnalysisTest(unittest.TestCase):
    def test_table_drop_invalidates_metric_golden_and_relation(self):
        impact = analyze_impact(
            make_diff(tables_deleted=["fact_order"]),
            relations=[{
                "relation_key": "r1",
                "source_table": "fact_order", "source_column": "user_id",
                "target_table": "dim_user", "target_column": "user_id",
            }],
            metrics=[metric("sales_amount")],
            golden_sql=[{
                "id": "g1", "tables": ["fact_order"], "column_deps": ["fact_order.pay_amount"],
            }],
        )
        self.assertEqual(impact.invalidated_metric_keys, ["sales_amount"])
        self.assertEqual(impact.invalidated_golden_ids, ["g1"])
        self.assertTrue(all(r.invalidated for r in impact.affected_relations))

    def test_column_drop_invalidates_dependent_metric(self):
        impact = analyze_impact(
            make_diff(columns_deleted=[
                ColumnChange(table="fact_order", column="pay_amount", change_type="COLUMN_DELETED"),
            ]),
            metrics=[metric("sales_amount", relevant_columns=["fact_order.pay_amount"])],
        )
        self.assertEqual(impact.invalidated_metric_keys, ["sales_amount"])

    def test_column_modify_marks_metric_for_revalidation_not_invalid(self):
        impact = analyze_impact(
            make_diff(columns_modified=[
                ColumnChange(table="fact_order", column="pay_amount",
                             change_type="COLUMN_MODIFIED", details=["type changed"]),
            ]),
            metrics=[metric("sales_amount")],
        )
        affected = impact.affected_metrics[0]
        self.assertFalse(affected.invalidated)
        self.assertTrue(any("修改" in r for r in affected.reasons))

    def test_decomposition_indirect_impact(self):
        impact = analyze_impact(
            make_diff(columns_deleted=[
                ColumnChange(table="fact_order", column="order_sn", change_type="COLUMN_DELETED"),
            ]),
            metrics=[
                metric("order_count", measure="order_sn", relevant_columns=["fact_order.order_sn"]),
                metric("sales_amount", decomposition={
                    "factors": {
                        "count": {"source": {"metric_key": "order_count"}},
                        "average": {"source": {"metric_key": "sales_amount"}},
                    },
                }),
            ],
        )
        self.assertIn("order_count", impact.invalidated_metric_keys)
        indirect = next(m for m in impact.affected_metrics if m.metric_key == "sales_amount")
        self.assertFalse(indirect.invalidated)
        self.assertTrue(any("order_count" in r for r in indirect.reasons))

    def test_no_change_has_no_impact(self):
        impact = analyze_impact(SchemaDiff(
            old_database="dw", new_database="dw", old_hash="x", new_hash="x", changed=False,
        ))
        self.assertEqual(impact.affected_metrics, [])
        self.assertEqual(impact.affected_golden_sql, [])
        self.assertEqual(impact.affected_relations, [])


if __name__ == "__main__":
    unittest.main()
