"""SQL 安全与 Schema 字段解析的共享校验能力。"""
import re

from app.models.mysql.column_info_mysql import ColumnInfoMySQL
from app.core.meta.display_intent import DISPLAY_INTENT_RULES
from app.core.sql_safety import SQLSafetyPolicy, FORBIDDEN_SQL_PATTERN
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.core.query_semantics.actual_contract import build_actual_query_contract
from app.core.query_semantics.semantic_comparator import compare_query_semantics
from app.service.sql_join_validation import validate_join_relations as validate_join_relations_impl
from app.service.sql_semantic_validator import SqlSemanticValidator, parse_sql_structure

# 只把「表名.字段名」形式的引用纳入候选 Schema 校验，
# 避免把 CTE 或子查询产生的派生别名（如 order_count）误判成物理字段。
QUALIFIED_COLUMN_PATTERN = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")

# FROM / JOIN 后面可能被误识别为别名的关键字
RESERVED_ALIAS_WORDS = frozenset({
    "on", "where", "group", "order", "having", "limit", "as", "using",
    "left", "right", "inner", "outer", "full", "cross", "join", "and", "or",
    "natural", "straight_join", "union", "intersect", "except", "offset", "for",
    "window", "into",
})

# 必须在捕获别名前排除关键字，避免消耗 JOIN 后漏掉下一张表。
# 词边界确保 join_store、ordering 等合法别名不被关键字前缀误伤。
_RESERVED_ALIAS_PATTERN = "|".join(re.escape(word) for word in sorted(RESERVED_ALIAS_WORDS))
TABLE_ALIAS_PATTERN = re.compile(
    r"\b(?:FROM|JOIN)\s+(?:`?[A-Za-z_][A-Za-z0-9_]*`?\.)?`?([A-Za-z_][A-Za-z0-9_]*)`?"
    rf"(?:\s+(?:AS\s+)?(?!(?:{_RESERVED_ALIAS_PATTERN})\b)`?([A-Za-z_][A-Za-z0-9_]*)`?)?",
    flags=re.IGNORECASE,
)

class SQLValidationService:
    """统一提供表字段解析与 SQL 执行计划校验。"""

    def __init__(
        self,
        meta_repository: MetaMySQLRepository | None = None,
        dw_repository: DWMySQLRepository | None = None,
    ):
        self.meta_repository = meta_repository
        self.dw_repository = dw_repository

    @staticmethod
    def validate_city_filter(sql: str, query: str, used_columns: set[str]) -> list[str]:
        """保护标准查询中的城市筛选，防止把城市解释成大区。"""
        city_values = re.findall(r"城市\s*=\s*([^、，；;]+)", query or "")
        if not city_values:
            return []
        violations = []
        if "city" not in used_columns:
            violations.append("查询要求城市筛选，但 SQL 未使用城市字段 city；不能用大区 region 替代")
        for value in city_values:
            value = value.strip()
            if re.search(r"`?region`?\s*=\s*['\"]" + re.escape(value) + r"['\"]", sql, re.IGNORECASE):
                violations.append(f"城市 [{value}] 被错误用于大区 region 筛选，应按 Schema 使用 city 字段")
        return violations

    @staticmethod
    def validate_grounded_city_values(sql: str, values: list[dict]) -> list[str]:
        """校验常见单表/Join 聚合查询中的城市条件，保护字段对象及数据库原值。"""
        cleaned = re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.DOTALL)
        where = re.search(r"\bWHERE\b(.*)", cleaned, re.IGNORECASE | re.DOTALL)
        predicates = where.group(1) if where else ""
        referenced = {}
        for match in TABLE_ALIAS_PATTERN.finditer(cleaned):
            table, alias = match.groups()
            referenced.setdefault(table.lower(), set()).add(table)
            if alias and alias.lower() not in RESERVED_ALIAS_WORDS:
                referenced[table.lower()].add(alias)
        violations = []
        for value in values:
            if value.get("column_name") != "city":
                continue
            table = str(value.get("table_name") or "")
            canonical = str(value.get("value") or "")
            aliases = referenced.get(table.lower(), set())
            qualifier = "|".join(re.escape(alias) for alias in aliases)
            column_pattern = rf"(?:`?(?:{qualifier})`?\.)`?city`?" if qualifier else r"(?!)"
            # 仅一张有 city 字段的表被引用时，允许不带表别名的写法。
            if table.lower() in referenced and not ({"dim_store", "dim_user"} - {table.lower()}) & referenced.keys():
                column_pattern = rf"(?:{column_pattern}|(?<![.\w`])`?city`?)"
            literal = re.escape(canonical.replace("'", "''"))
            expected = rf"{column_pattern}\s*(?:=\s*['\"]{literal}['\"]|IN\s*\(\s*['\"]{literal}['\"]\s*\))"
            if not re.search(expected, predicates, re.IGNORECASE):
                violations.append(
                    f"城市取值校验失败：用户表达 [{value.get('matched_text') or canonical}] "
                    f"应筛选 {table}.city = '{canonical}'；不能替换为门店名、大区、其他对象的城市或未登记别名"
                )
        return violations

    async def resolve_column(self, qualified_name: str, fact_table: str) -> ColumnInfoMySQL:
        """把「表名.字段名」或事实表内字段名解析为真实的 ColumnInfo。"""
        if self.meta_repository is None:
            raise RuntimeError("缺少 Meta 仓储，无法解析字段")
        if "." in qualified_name:
            table_name, column_name = qualified_name.split(".", 1)
        else:
            table_name, column_name = fact_table, qualified_name

        table = await self.meta_repository.get_table_by_name(table_name.strip())
        if table is None:
            raise ValueError(f"引用的表 [{table_name}] 不存在")
        column = await self.meta_repository.get_column(table.id, column_name.strip())
        if column is None:
            raise ValueError(f"引用的字段 [{qualified_name}] 不存在")
        return column

    async def validate_read_only_sql(self, sql: str) -> None:
        """先做只读安全判断，再用 EXPLAIN 校验 SQL 能在 DW 上生成执行计划。"""
        SQLSafetyPolicy.ensure_read_only_sql(sql)
        if self.dw_repository is None:
            raise RuntimeError("缺少 DW 仓储，无法执行 SQL 校验")
        await self.dw_repository.validate_sql(sql)

    @staticmethod
    def parse_sql_structure(sql: str):
        """共享一次 SQL 词法/结构解析，供指标语义与查询语义复用。"""
        return parse_sql_structure(sql)

    def validate_join_relations(
        self,
        sql: str,
        table_relations: list[dict] | None,
        table_infos: list[dict] | None = None,
        parsed=None,
        parse_boundary: list[str] | None = None,
    ) -> dict:
        """按 State.table_relations 对实际 JOIN ON 关系做结构化校验。"""
        return validate_join_relations_impl(
            sql=sql,
            table_relations=table_relations or [],
            table_infos=table_infos or [],
            parsed=parsed,
            parse_boundary=parse_boundary,
        )

    def validate_metric_semantics(
        self,
        sql: str,
        resolved_metrics: list[dict] | None,
        table_relations: list[dict] | None,
        table_infos: list[dict] | None,
        parsed=None,
    ) -> dict:
        """按 Metric Resolver 契约校验 SQL 业务语义，不调用 LLM。"""
        return SqlSemanticValidator().validate(
            sql=sql,
            resolved_metrics=resolved_metrics,
            table_relations=table_relations,
            table_infos=table_infos,
            parsed=parsed,
        )

    def validate_query_semantics(
        self,
        sql: str,
        query_contract: dict | None,
        table_infos: list[dict] | None = None,
        table_relations: list[dict] | None = None,
        resolved_metrics: list[dict] | None = None,
        parsed=None,
    ) -> dict:
        """按 Expected Query Contract 校验 SQL 用户查询语义，不调用 LLM。"""
        if not isinstance(query_contract, dict) or query_contract.get("status") in {None, "not_applicable"}:
            return {
                "version": "1.0",
                "status": "not_applicable",
                "comparator_status": "not_applicable",
                "checks": {},
                "errors": [],
                "not_verified_errors": [],
                "ambiguous_errors": [],
                "all_errors": [],
                "warnings": [],
                "boundary_notes": [],
                "fixable": False,
                "requires_clarification": False,
                "constraint_coverage": {"checked": [], "verified": [], "not_verified": [], "failed": []},
            }
        actual_contract = build_actual_query_contract(
            sql=sql,
            parsed=parsed,
            table_infos=table_infos,
            table_relations=table_relations,
        )
        result = compare_query_semantics(
            query_contract,
            actual_contract,
            table_infos=table_infos,
            resolved_metrics=resolved_metrics,
        )
        result["actual_contract"] = actual_contract
        result["expected_contract_version"] = query_contract.get("version")
        return result

    async def validate_references(
        self,
        sql: str,
        table_infos: list[dict],
        table_relations: list[dict],
        retrieved_values: list[dict],
        query: str,
    ) -> list[str]:
        """检查 SQL 是否只使用候选 Schema，并保留已召回的值约束。

        JOIN 关系已由 SQLJoinRelationValidator 基于 AST 与 State.table_relations
        做结构化比较，本方法不再用 used_columns 字段集合代替关系校验。
        """
        if self.dw_repository is None:
            raise RuntimeError("缺少 DW 仓储，无法提取 SQL 使用字段")

        used_columns = set(await self.dw_repository.get_used_columns_from_sql(sql))
        allowed_columns = {
            str(column.get("name"))
            for table in table_infos
            for column in table.get("columns", [])
            if column.get("name")
        }
        violations: list[str] = []

        # 只校验「物理表别名.字段名」形式，避免把 CTE 或派生表的别名误判成非法字段。
        physical_tables = await self.dw_repository.get_all_table_names()
        table_aliases = self._collect_physical_table_aliases(sql, physical_tables)
        illegal_columns = sorted({
            column
            for alias, column in QUALIFIED_COLUMN_PATTERN.findall(sql)
            if alias.lower() in table_aliases and column not in allowed_columns
        })
        if illegal_columns:
            violations.append(f"引用了不在候选 Schema 中的字段: {', '.join(illegal_columns)}")

        query_text = (query or "").strip()
        violations.extend(self.validate_city_filter(sql, query_text, used_columns))
        violations.extend(self.validate_grounded_city_values(sql, retrieved_values or []))

        for keywords, column_patterns in DISPLAY_INTENT_RULES:
            if not any(keyword in query_text for keyword in keywords):
                continue
            matched = any(
                column.endswith(pattern) or column == pattern
                for column in used_columns
                for pattern in column_patterns
            )
            if not matched:
                violations.append(
                    f"问题要求返回「{'/'.join(keywords)}」，"
                    f"但 SQL 未使用对应的可读名称字段（如 {'/'.join(column_patterns)}），"
                    f"禁止只用编码字段代替"
                )

        for value in retrieved_values or []:
            column_name = str(value.get("column_name") or "")
            table_name = str(value.get("table_name") or "")
            value_text = str(value.get("value") or "")
            if (
                value_text
                and value_text in query_text
                and column_name
                and column_name not in used_columns
            ):
                violations.append(
                    f"问题涉及枚举值 [{value.get('value')}]，但 SQL 未使用字段 [{table_name}.{column_name}]"
                )

        # JOIN 关系不在字段集合层面判断，由 validate_sql 中基于解析 AST 的结构化校验负责。
        return list(dict.fromkeys(violations))

    @staticmethod
    def _collect_physical_table_aliases(sql: str, physical_tables: list[str]) -> set[str]:
        """收集 SQL 中真实物理表的别名（含表名自身），用于区分 CTE 别名。"""
        physical_lower = {name.lower() for name in physical_tables}
        aliases: set[str] = set()
        for match in TABLE_ALIAS_PATTERN.finditer(sql):
            table_name, alias = match.group(1), match.group(2)
            if table_name.lower() not in physical_lower:
                continue
            aliases.add(table_name.lower())
            if alias and alias.lower() not in RESERVED_ALIAS_WORDS:
                aliases.add(alias.lower())
        return aliases


def build_unified_sql_semantic_report(
    metric_result: dict | None,
    query_result: dict | None,
    query_contract: dict | None = None,
    join_result: dict | None = None,
) -> dict:
    """合并 JOIN 关系、指标语义与用户查询语义校验结果，分别保留状态且不互相覆盖。"""
    metric_result = metric_result or {"status": "not_applicable", "errors": [], "warnings": [], "boundary_notes": []}
    query_result = query_result or {"status": "not_applicable", "errors": [], "not_verified_errors": [], "warnings": [], "boundary_notes": []}
    metric_status = str(metric_result.get("status") or "not_applicable")
    query_status = str(query_result.get("status") or "not_applicable")
    join_status = (
        str(join_result.get("status") or "not_applicable")
        if isinstance(join_result, dict) else None
    )
    statuses = [metric_status, query_status]
    if join_status not in {None, "not_applicable"}:
        statuses.append(join_status)
    if "failed" in statuses:
        overall = "failed"
    elif "ambiguous" in statuses:
        overall = "ambiguous"
    elif "not_verified" in statuses:
        overall = "not_verified"
    elif all(status == "not_applicable" for status in statuses):
        overall = "not_applicable"
    else:
        overall = "passed"

    metric_errors = list(metric_result.get("errors") or [])
    query_failed_errors = list(query_result.get("errors") or [])
    query_not_verified = list(query_result.get("not_verified_errors") or [])
    query_ambiguous = list(query_result.get("ambiguous_errors") or [])
    join_errors = list((join_result or {}).get("errors") or []) if isinstance(join_result, dict) else []
    join_boundary_notes = list((join_result or {}).get("boundary_notes") or []) if isinstance(join_result, dict) else []
    metric_not_verified = (
        [{"error_type": "METRIC_SEMANTIC_NOT_VERIFIED", "status": "not_verified", "repairable": False,
          "boundary_notes": list(metric_result.get("boundary_notes") or []), "message": "指标语义校验存在未验证边界"}]
        if metric_status == "not_verified" else []
    )
    boundary_notes = list(dict.fromkeys(
        list(metric_result.get("boundary_notes") or [])
        + list(query_result.get("boundary_notes") or [])
        + join_boundary_notes
    ))
    return {
        "version": "2.0",
        "overall_status": overall,
        "semantic_complete": overall == "passed",
        "metric_status": metric_status,
        "query_status": query_status,
        "join_status": join_status,
        "query_contract_status": (query_contract or {}).get("status") if isinstance(query_contract, dict) else None,
        "metric_error_count": len(metric_errors),
        "query_failed_error_count": len(query_failed_errors),
        "query_not_verified_count": len(query_not_verified),
        "query_ambiguous_count": len(query_ambiguous),
        "join_error_count": len(join_errors),
        "metric_errors": metric_errors,
        "query_errors": query_failed_errors,
        "query_not_verified": query_not_verified,
        "query_ambiguous": query_ambiguous,
        "join_errors": join_errors,
        "join_boundary_notes": join_boundary_notes,
        "metric_not_verified": metric_not_verified,
        "boundary_notes": boundary_notes,
        "constraint_coverage": query_result.get("constraint_coverage") or {},
        "checks": {
            name: {
                "status": check.get("status"),
                "error_count": len(check.get("errors") or []),
                "boundary_notes": check.get("boundary_notes") or [],
            }
            for name, check in (query_result.get("checks") or {}).items()
        },
        "warnings": list(dict.fromkeys(
            list(metric_result.get("warnings") or []) + list(query_result.get("warnings") or [])
        )),
    }
