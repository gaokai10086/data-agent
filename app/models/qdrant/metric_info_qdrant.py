from typing import Any, NotRequired, TypedDict


class MetricInfoQdrant(TypedDict, total=False):
    id: str
    name: str
    description: str
    relevant_columns: list[str]
    alias: list[str]
    metric_key: str
    formula: str
    fact_table: str
    measure_column: str
    aggregation: str
    time_column: str
    filters: list[Any]
    dimensions: list[Any]
    implementations: NotRequired[list[dict[str, Any]]]
    default_implementation: NotRequired[str | None]
