"""
================================================================================
模块名称：智能问数状态机数据契约 (DataAgentState)
模块路径：app/data_agent/state.py
核心职责：
    1. 定义整个 LangGraph 状态机在各个 Node 之间流动的数据总线格式
    2. 支持多路召回、SQL 生成自愈、物理数据拉取与 BI 报表出具
================================================================================
"""
from typing import Any, Literal, NotRequired, TypedDict
import yaml

from app.models.es.value_info_es import ValueInfoES
from app.models.qdrant.column_info_qdrant import ColumnInfoQdrant
from app.models.qdrant.metric_info_qdrant import MetricInfoQdrant
from app.models.qdrant.sql_example_info_qdrant import SQLExampleQdrant


class MetricInfoState(TypedDict, total=False):
    """预定义指标数据结构"""
    name: str           # 指标名称，如 "销售额占比"
    description: str    # 指标描述，如 "各品类销售额占总销售额的比例"
    alias: list[str]    # 指标别名，如 ["销售占比", "占比"]
    metric_key: str     # 指标英文标识，例如 sales_amount
    formula: str        # 计算公式
    fact_table: str     # 主事实表
    measure_column: str # 核心度量字段
    aggregation: str    # 聚合方式
    time_column: str    # 默认时间字段
    filters: list[dict] # 固定过滤条件
    dimensions: list[dict]  # 允许分析维度或已选口径的显式分析维度
    relevant_columns: NotRequired[list[str]]  # 指标直接依赖字段
    implementations: NotRequired[list[dict]]  # Meta 已发布多计算口径
    default_implementation: NotRequired[str | None]
    implementation_key: NotRequired[str | None]  # 已选计算口径标识
    grain: NotRequired[str | None]
    required_relations: NotRequired[list[dict]]


class ColumnInfoState(TypedDict):
    """数仓表中字段的数据结构"""
    name: str           # 字段物理名，如 "category"
    type: str           # 字段物理类型，如 "varchar"、"int"
    role: str           # 字段角色（主键/外键/维度/度量）
    description: str    # 字段业务含义描述
    alias: list[str]    # 别名候选词
    examples: list[Any] # 示例枚举值


class TableInfoState(TypedDict):
    """数仓表结构全貌"""
    name: str                       # 表名
    role: str                       # 表角色（事实表/维度表）
    description: str                # 表业务描述
    columns: list[ColumnInfoState]  # 表内各字段列表


class TableRelationState(TypedDict):
    """已确认的表间 Join 关系。"""
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    operator: str
    cardinality: NotRequired[str]


class DateInfoState(TypedDict):
    """数仓当前时间基准锚点"""
    date: str       # 日期，如 "2026-09-08"
    weekday: str    # 星期，如 "Tuesday"
    quarter: str    # 季度，如 "Q3"


class DBInfoState(TypedDict):
    """数仓方言与版本"""
    dialect: str    # 如 "mysql"
    version: str    # 如 "8.0.32"


class ResultAnalysisState(TypedDict, total=False):
    """SQL 结果的结构化分析，用于图表决策。"""
    summary: str
    columns: list[str]
    metrics: list[str]
    dimensions: list[str]
    row_count: int


class ChartPlanState(TypedDict, total=False):
    """图表决策结果，可能来自规则，也可能来自 LLM 辅助判断。"""
    chart_type: str
    x_column: str | None
    y_columns: list[str]
    series_dimension: str | None
    metric_semantics: dict[str, dict[str, str | None]]
    reason: str
    source: str


class ChartConfigState(TypedDict, total=False):
    """供前端渲染的统一图表配置。"""
    chart_type: str
    title: str
    x_column: str | None
    y_columns: list[str]
    series_dimension: str | None
    metric_semantics: dict[str, dict[str, str | None]]
    data: list[dict[str, Any]]
    options: dict[str, Any]
    reason: str
    source: str


class InsightState(TypedDict, total=False):
    """业务洞察结果：事实计算 + LLM 摘要。"""
    summary: str
    facts: list[dict[str, Any]]
    source: str
    kpis: list[dict[str, Any]]


class FollowUpActionState(TypedDict, total=False):
    """基于当前结果推荐的下一步分析动作。"""
    id: str
    type: str
    label: str
    query: str
    reason: str
    source: str


class DataAgentState(TypedDict):
    """
    智能问数全局状态总线 (Global State Pipeline)
    """
    # ---------------- 1. 用户输入层 ----------------
    query: str  # 用户（或 Orchestrator 改写后）的提问
    original_query: NotRequired[str]  # 原始用户问题，用于指标口径解析与溯源
    # Query Rewrite V2.0：可验证的历史结果结构化引用（固定实体组合，禁止重算 TopN）。
    referenced_turn_id: NotRequired[str | None]
    referenced_entities: NotRequired[list[dict[str, Any]]]

    # ---------------- 2. 查询链路输入 ----------------
    # 意图识别由 app.agent.orchestrator 负责，DataAgent 只接收 query_database 请求。
    error_response: str | None                                 # 面向用户的业务错误提示
    is_valid_query: bool                                       # 是否为合法问数提问

    # ---------------- 3. 实体多路召回与上下文绑定 ----------------
    keywords: list[str]                        # 提取的关键词
    retrieved_metrics: list[MetricInfoQdrant]  # Qdrant 召回的指标
    retrieved_columns: list[ColumnInfoQdrant]  # Qdrant 召回的字段
    retrieved_values: list[ValueInfoES]        # ES 精确召回的值
    retrieved_examples: list[SQLExampleQdrant]
    table_infos: list[TableInfoState]          # 过滤组装后的候选表及字段元数据
    table_relations: list[TableRelationState]  # 候选表之间已确认的 Join 关系
    metric_infos: list[MetricInfoState]        # 过滤组装后的候选指标（已选口径的唯一有效定义）
    resolved_metrics: NotRequired[list[dict[str, Any]]]  # Metric Resolver 输出契约与候选排除原因
    metric_resolution_status: NotRequired[str]  # resolved / no_metric / blocked
    metric_resolution_error: NotRequired[str | None]
    metric_resolution_warnings: NotRequired[list[str]]
    schema_evidence: NotRequired[dict[str, Any]]  # 多源字段证据融合结果（含来源/相关度/必需原因）
    schema_compression_info: NotRequired[dict[str, Any]]  # 动态压缩前后快照、保留/删除原因与完整性状态
    schema_compression_ratio: NotRequired[float | None]
    schema_completeness_status: NotRequired[str]
    schema_recovery_status: NotRequired[str]
    schema_missing_required_fields: NotRequired[list[dict[str, Any]]]
    query_contract: NotRequired[dict[str, Any] | None]  # Expected Query Contract（generate_sql 之前形成）
    date_info: DateInfoState                   # 基准时间基准
    db_info: DBInfoState                       # 方言与版本信息

    # ---------------- 4. SQL 生成与自愈反思回路 ----------------
    sql: str                # 生成或修正后的执行 SQL
    sql_evidence: str       # 生成/修正时保存的原始 SQL 审计证据，不由后续节点覆盖
    error: str | None       # EXPLAIN 预检报错日志 (通过时为 None)
    sql_error_kind: str | None  # repairable/permission/connection/timeout/safety/unknown
    sql_error_stage: str | None # validate/execute
    retry_count: int        # 连续修正重试计数器
    sql_semantic_validation: NotRequired[dict[str, Any] | None]  # 指标语义校验状态/边界/明细
    sql_semantic_status: NotRequired[str | None]  # passed / failed / not_verified / not_applicable
    sql_semantic_errors: NotRequired[list[dict[str, Any]]]  # 进入纠错链路的指标语义错误
    # Query Semantic Validation V2.0：用户查询约束语义校验（与指标语义分别记录状态）
    sql_query_semantic_validation: NotRequired[dict[str, Any] | None]
    sql_query_semantic_status: NotRequired[str | None]  # passed / failed / not_verified / not_applicable / ambiguous
    sql_query_semantic_errors: NotRequired[list[dict[str, Any]]]  # 进入纠错链路的查询语义错误
    # JOIN Relation Validation V2.0：实际 ON 等值字段对与可信表关系的结构化校验
    sql_join_relation_validation: NotRequired[dict[str, Any] | None]
    sql_join_relation_status: NotRequired[str | None]  # passed / failed / not_verified / not_applicable
    sql_join_relation_errors: NotRequired[list[dict[str, Any]]]  # 进入纠错链路的 JOIN 关系错误
    sql_semantic_report: NotRequired[dict[str, Any] | None]  # JOIN 关系 + 指标语义 + 查询语义统一报告

    # ================ 5. 数据执行与结果输出层 (新增) ================
    sql_result: list[dict[str, Any]] | str | None  # SQL 在业务库执行后返回的真实数据结果 (list[dict])

    # ================ 6. 结果分析与图表生成层 ================
    result_analysis: ResultAnalysisState | None
    chart_plan: ChartPlanState | None
    chart_config: ChartConfigState | None
    insight: InsightState | None
    follow_up_actions: list[FollowUpActionState]
    report_emitted: bool | None


if __name__ == '__main__':
    columns = [
        ColumnInfoState(
            name="id",
            type="int",
            role="primary_key",
            description="编号",
            alias=["编号"],
            examples=["1", "2", "3"]
        ),
        ColumnInfoState(
            name="name",
            type="varchar",
            role="dimension",
            description="名称",
            alias=["名称"],
            examples=["张三", "李四", "王五"]
        ),
        ColumnInfoState(
            name="age",
            type="int",
            role="measure",
            description="年龄",
            alias=["年龄"],
            examples=["18", "19", "20"]
        )
    ]
    table = TableInfoState(
        name="user",
        role="fact",
        description="用户信息",
        columns=columns
    )

    print(yaml.safe_dump(table, allow_unicode=True, sort_keys=False))
