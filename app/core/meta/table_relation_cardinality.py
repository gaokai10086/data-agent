"""表关系基数常量、反向推导与基于约束的确定性判定。"""
from __future__ import annotations

ONE_TO_ONE = "ONE_TO_ONE"
ONE_TO_MANY = "ONE_TO_MANY"
MANY_TO_ONE = "MANY_TO_ONE"
MANY_TO_MANY = "MANY_TO_MANY"
UNKNOWN = "UNKNOWN"

VALID_CARDINALITIES = frozenset({ONE_TO_ONE, ONE_TO_MANY, MANY_TO_ONE, MANY_TO_MANY, UNKNOWN})

_INVERSE = {
    ONE_TO_ONE: ONE_TO_ONE,
    ONE_TO_MANY: MANY_TO_ONE,
    MANY_TO_ONE: ONE_TO_MANY,
    MANY_TO_MANY: MANY_TO_MANY,
    UNKNOWN: UNKNOWN,
}


def normalize_cardinality(value: str | None) -> str:
    normalized = str(value or "").strip().upper()
    return normalized if normalized in VALID_CARDINALITIES else UNKNOWN


def inverse_cardinality(value: str | None) -> str:
    return _INVERSE.get(normalize_cardinality(value), UNKNOWN)


def infer_cardinality_from_uniqueness(
    *,
    source_unique: bool | None,
    target_unique: bool | None,
) -> str:
    """根据已确认的主键/唯一键判定 source → target 的基数。

    无法确认唯一性时返回 UNKNOWN，禁止按字段名猜测。
    """
    if source_unique is None or target_unique is None:
        return UNKNOWN
    if source_unique and target_unique:
        return ONE_TO_ONE
    if source_unique and not target_unique:
        return ONE_TO_MANY
    if not source_unique and target_unique:
        return MANY_TO_ONE
    return MANY_TO_MANY
