from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.progress import emit_node_result
from app.agent.data_agent.state import DataAgentState
from app.core.logging import logger
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.service.sql_error_handling import (
    MetricResolutionError,
    QuerySemanticAmbiguityError,
    SQLReferenceError,
    run_sql_operation,
    sql_failure,
)
from app.service.sql_join_validation import SQLJoinRelationError
from app.service.sql_semantic_validator import SQLParseUnsupported, SQLSemanticValidationError
from app.service.sql_validation_service import (
    SQLValidationService,
    build_unified_sql_semantic_report,
)


def _empty_metric_result() -> dict:
    return {"status": "not_applicable", "errors": [], "warnings": [], "boundary_notes": [], "verified_metrics": []}


def _empty_query_result() -> dict:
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


def _empty_join_result(status: str = "not_applicable") -> dict:
    return {
        "version": "1.0",
        "status": status,
        "errors": [],
        "warnings": [],
        "boundary_notes": [],
        "actual_relations": [],
        "verified_relations": [],
        "unverified_relations": [],
        "join_count": 0,
    }


def _semantic_state_fields(
    metric_result: dict,
    query_result: dict,
    query_contract: dict | None,
    join_result: dict | None = None,
) -> dict:
    join_result = join_result or _empty_join_result()
    report = build_unified_sql_semantic_report(metric_result, query_result, query_contract, join_result)
    return {
        "sql_join_relation_validation": join_result,
        "sql_join_relation_status": join_result.get("status"),
        "sql_join_relation_errors": join_result.get("errors") or [],
        "sql_semantic_validation": metric_result,
        "sql_semantic_status": metric_result.get("status"),
        "sql_semantic_errors": metric_result.get("errors") or [],
        "sql_query_semantic_validation": query_result,
        "sql_query_semantic_status": query_result.get("status"),
        "sql_query_semantic_errors": query_result.get("errors") or [],
        "sql_semantic_report": report,
    }


async def validate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    # 流式通知主动推送校验阶段事件，前端界面的步骤条此时会从“生成 SQL”切换到“验证 SQL”。
    writer({"stage": "验证SQL语句"})

    if state.get("metric_resolution_status") == "blocked":
        failure = sql_failure(
            state,
            MetricResolutionError(state.get("metric_resolution_error") or "指标口径无法可靠确定"),
            "metric_resolution",
        )
        failure.update({
            "sql_semantic_status": "not_evaluated",
            "sql_semantic_validation": None,
            "sql_semantic_errors": [],
            "sql_query_semantic_status": "not_evaluated",
            "sql_query_semantic_validation": None,
            "sql_query_semantic_errors": [],
            "sql_join_relation_validation": None,
            "sql_join_relation_status": "not_evaluated",
            "sql_join_relation_errors": [],
            "sql_semantic_report": {
                "version": "2.0",
                "overall_status": "not_evaluated",
                "semantic_complete": False,
                "metric_status": "not_evaluated",
                "query_status": "not_evaluated",
                "join_status": "not_evaluated",
                "join_error_count": 0,
                "query_contract_status": (state.get("query_contract") or {}).get("status")
                if isinstance(state.get("query_contract"), dict) else None,
            },
        })
        return failure

    sql = state["sql"]
    # 从 runtime.context 中提取在 ChatService 打包好的 dw_mysql_repository 实例，而不是硬编码创建数据库连接
    dw_mysql_repository: DWMySQLRepository = runtime.context["dw_mysql_repository"]
    metric_result: dict = _empty_metric_result()
    query_result: dict = _empty_query_result()
    join_result: dict = _empty_join_result()
    query_contract = state.get("query_contract")
    parse_boundary: list[str] = []

    async def validate():
        nonlocal metric_result, query_result, join_result
        validator = SQLValidationService(dw_repository=dw_mysql_repository)
        # 1) 只读安全 + EXPLAIN；安全拒绝在任何语义校验/纠错之前终止。
        await validator.validate_read_only_sql(sql)
        # 2) Schema 引用/值/展示字段校验；JOIN 关系由后续结构化校验处理。
        violations = await validator.validate_references(
            sql=sql,
            table_infos=state.get("table_infos", []),
            table_relations=state.get("table_relations", []),
            retrieved_values=state.get("retrieved_values", []),
            query=state.get("query", ""),
        )
        if violations:
            raise SQLReferenceError("SQL引用校验失败：" + "；".join(violations))

        # 3) 共享一次结构化解析，供 JOIN / 指标语义 / 查询语义复用。
        parsed = None
        try:
            parsed = validator.parse_sql_structure(sql)
        except SQLParseUnsupported as exc:
            parse_boundary.append(f"sql_parse_unsupported:{exc}")
        except Exception as exc:  # 解析失败保留边界，由语义校验各自返回 not_verified
            parse_boundary.append(f"sql_parse_error:{type(exc).__name__}:{exc}")

        # 4) JOIN 关系结构化校验：真实 JOIN ON 字段对 vs State.table_relations。
        join_result = validator.validate_join_relations(
            sql=sql,
            table_relations=state.get("table_relations", []),
            table_infos=state.get("table_infos", []),
            parsed=parsed,
            parse_boundary=parse_boundary,
        )
        if join_result.get("status") == "failed":
            raise SQLJoinRelationError(join_result.get("errors") or [])

        # 5) 指标业务语义校验（保留既有口径校验）。
        metric_result = validator.validate_metric_semantics(
            sql=sql,
            resolved_metrics=state.get("resolved_metrics", []),
            table_relations=state.get("table_relations", []),
            table_infos=state.get("table_infos", []),
            parsed=parsed,
        )
        if parse_boundary:
            metric_result.setdefault("boundary_notes", []).extend(parse_boundary)

        # 6) 用户查询约束语义校验（Expected Query Contract vs Actual Query Contract）。
        query_result = validator.validate_query_semantics(
            sql=sql,
            query_contract=query_contract,
            table_infos=state.get("table_infos", []),
            table_relations=state.get("table_relations", []),
            resolved_metrics=state.get("resolved_metrics", []),
            parsed=parsed,
        )
        if parse_boundary and isinstance(query_result, dict):
            query_result.setdefault("boundary_notes", []).extend(parse_boundary)

        # 7) 路由判定：ambiguous 禁止反复纠错猜测；failed 进入有限纠错；not_verified 显式保留但不伪报通过。
        if query_result.get("status") == "ambiguous":
            ambiguous_errors = query_result.get("ambiguous_errors") or query_result.get("errors") or []
            message = "；".join(str(item.get("message") or item.get("error_type") or "") for item in ambiguous_errors)
            raise QuerySemanticAmbiguityError(message or "用户查询条件存在歧义，无法可靠验证")
        failed_metric_errors = list(metric_result.get("errors") or []) if metric_result.get("status") == "failed" else []
        failed_query_errors = list(query_result.get("errors") or []) if query_result.get("status") == "failed" else []
        if failed_metric_errors or failed_query_errors:
            raise SQLSemanticValidationError(failed_metric_errors + failed_query_errors)
        if metric_result.get("status") == "not_verified":
            logger.warning(
                "SQL 指标语义校验未完成（not_verified）：boundary_notes={}",
                metric_result.get("boundary_notes"),
            )
        if query_result.get("status") == "not_verified":
            logger.warning(
                "SQL 查询语义校验未完成（not_verified）：boundary_notes={}",
                query_result.get("boundary_notes"),
            )
        if join_result.get("status") == "not_verified":
            logger.warning(
                "SQL JOIN 关系校验未完成（not_verified）：boundary_notes={}",
                join_result.get("boundary_notes"),
            )

    report_holder: dict = {}

    try:
        await run_sql_operation(dw_mysql_repository, validate)
        fields = _semantic_state_fields(metric_result, query_result, query_contract, join_result)
        report_holder = fields["sql_semantic_report"]
        logger.info(
            "SQL校验通过 overall_semantic_status={} join_status={} metric_status={} query_status={} boundary={}",
            report_holder.get("overall_status"),
            join_result.get("status"),
            metric_result.get("status"),
            query_result.get("status"),
            report_holder.get("boundary_notes"),
        )
        emit_node_result(runtime, "SQL 校验通过")
        return {
            "error": None,
            "sql_error_kind": None,
            "sql_error_stage": None,
            **fields,
            "sql_semantic_errors": [],
            "sql_query_semantic_errors": [],
        }
    except QuerySemanticAmbiguityError as exc:
        failure = sql_failure(state, exc, "validate")
        fields = _semantic_state_fields(metric_result, query_result, query_contract, join_result)
        failure.update(fields)
        failure["sql_query_semantic_errors"] = query_result.get("ambiguous_errors") or query_result.get("errors") or []
        return failure
    except SQLJoinRelationError as exc:
        failure = sql_failure(state, exc, "validate")
        fields = _semantic_state_fields(metric_result, query_result, query_contract, join_result)
        failure.update(fields)
        failure["sql_join_relation_errors"] = join_result.get("errors") or []
        return failure
    except SQLSemanticValidationError as exc:
        failure = sql_failure(state, exc, "validate")
        fields = _semantic_state_fields(metric_result, query_result, query_contract, join_result)
        failure.update(fields)
        # 保持旧字段语义（指标语义错误）+ 新字段（查询语义错误）分别传递。
        failure["sql_semantic_errors"] = metric_result.get("errors") or [] if metric_result.get("status") == "failed" else []
        failure["sql_query_semantic_errors"] = query_result.get("errors") or [] if query_result.get("status") == "failed" else []
        return failure
    except Exception as exc:
        failure = sql_failure(state, exc, "validate")
        fields = _semantic_state_fields(metric_result, query_result, query_contract, join_result)
        failure.update(fields)
        failure["sql_semantic_errors"] = metric_result.get("errors") or []
        failure["sql_query_semantic_errors"] = query_result.get("errors") or []
        return failure
