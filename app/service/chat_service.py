from langchain_huggingface import HuggingFaceEndpointEmbeddings
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.data_agent.context import DataAgentContext
from app.config.app_config import DEFAULT_LLM_MODEL, DEFAULT_LLM_PROVIDER
from app.core.llm import LLMFactory
from app.core.logging import logger
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_repository_qdrant import ColumnQdrantRepository
from app.repositories.qdrant.metric_repository_qdrant import MetricQdrantRepository
from app.service.conversation_context import (
    QueryContext, conversation_history, conversation_store, infer_filters, new_session_id,
)
from app.service.query_result_summary import build_query_result_summary

"""
核心职责：ChatService 是整个系统的“业务上下文打包器与状态机点火器”。它本身不包含具体业务算法
核心作用是将底层的静态基础设施（数据库、向量库、ES、模型）与动态用户输入打包，启动 LangGraph 状态图
并将图产出的事件块以异步流（AsyncGenerator）的形式实时向外传递
前置链路（：chat_router.py（FastAPI 的 SSE 接口层）通过 Depends(get_chat_service) 拿到该实例，调用 stream_chat 并将拿到的 chunk 包装为 data: ...\n\n 冲刷给前端浏览器.
后置链路（它在驱动谁）：进入 self.graph.astream(...)，即 LangGraph 状态图内部，驱动各个节点（Schema 召回 $\to$ 语义层指标匹配 $\to$ SQL 生成 $\to$ 查库与报错自愈 $\to$ 图表生成）按顺序或条件分支执行
"""

class ChatService:
    #  基础设施依赖的收敛与托管（__init__）：
    # 接收上一层装配好的 7 大武器（图状态机、Embedding 模型、两个 MySQL 仓储、两个 Qdrant 仓储、一个 ES 仓储）
    # 把它们聚合在当前服务实例内，避免散落在各处。
    def __init__(self, graph: CompiledStateGraph,
                 embedding_client: HuggingFaceEndpointEmbeddings,
                 meta_mysql_repository: MetaMySQLRepository,
                 dw_mysql_repository: DWMySQLRepository,
                 dw_session_factory,
                 column_qdrant_repository: ColumnQdrantRepository,
                 value_es_repository: ValueESRepository,
                 metric_qdrant_repository: MetricQdrantRepository,
                 meta_session_factory=None,
                 ):
        # 由 LangGraph 编译出的工作流状态图，所有的“找表、写 SQL、自愈报错、生成图表”都是这个图里的节点
        self.graph = graph
        self.embedding_client = embedding_client
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository
        self.dw_session_factory = dw_session_factory
        self.meta_session_factory = meta_session_factory
        self.column_qdrant_repository = column_qdrant_repository
        self.value_es_repository = value_es_repository
        self.metric_qdrant_repository = metric_qdrant_repository


    def _build_context(self, *, provider: str = DEFAULT_LLM_PROVIDER, model_tier: str = DEFAULT_LLM_MODEL) -> DataAgentContext:
        """静态资源打包：把数据库、ES、Qdrant、Embedding 句柄组装成图运行上下文。"""
        provider_instance, spec = LLMFactory.resolve_model(provider, model_tier)
        provider = provider_instance.name.lower()
        model_tier = spec.key
        return DataAgentContext(
            metric_qdrant_repository=self.metric_qdrant_repository,
            value_es_repository=self.value_es_repository,
            column_qdrant_repository=self.column_qdrant_repository,
            embedding_client=self.embedding_client,
            meta_mysql_repository=self.meta_mysql_repository,
            dw_mysql_repository=self.dw_mysql_repository,
            dw_session_factory=self.dw_session_factory,
            meta_session_factory=self.meta_session_factory,
            llm_provider=provider,
            llm_model_tier=model_tier,
        )

    async def stream_chat(self, query: str, *, session_id: str | None = None,
                          provider: str = DEFAULT_LLM_PROVIDER, model_tier: str = DEFAULT_LLM_MODEL):
        # 问题改写与意图识别都已收敛到 Orchestrator 图内部。
        context = self._build_context(provider=provider, model_tier=model_tier)
        _, spec = LLMFactory.resolve_model(context["llm_provider"], context["llm_model_tier"])
        logger.info(
            "[Chat Service] selected provider={} model_key={} model_id={}",
            context["llm_provider"],
            context["llm_model_tier"],
            spec.model_id,
        )
        session_id = session_id or new_session_id()
        # 前端可持久化该 ID，后续请求显式复用即可保持会话。
        yield {"type": "session", "session_id": session_id}
        final_state = None
        async for mode, chunk in self.graph.astream(
            input={"query": query, "session_id": session_id}, context=context,
            stream_mode=["custom", "values"]
        ):
            if mode == "custom":
                yield chunk
            else:
                final_state = chunk
        # 流式与非流式统一走同一套历史记录逻辑，完成后再写入，避免执行中提前入史。
        self._remember_success(session_id, query, final_state)

    async def run_once(self, query: str, *, session_id: str | None = None,
                       provider: str = DEFAULT_LLM_PROVIDER, model_tier: str = DEFAULT_LLM_MODEL) -> dict:
        """非流式执行一次问数，返回最终 State，供离线评测与批量任务使用。"""
        context = self._build_context(provider=provider, model_tier=model_tier)
        session_id = session_id or new_session_id()
        result = await self.graph.ainvoke(
            input={"query": query, "session_id": session_id}, context=context
        )
        self._remember_success(session_id, query, result)
        return result.get("agent_result") or result

    @staticmethod
    def _record_conversation_turn(
        session_id: str,
        original_query: str,
        state: dict,
        *,
        intent: str,
        rewritten_query: str,
        is_data_query: bool,
    ) -> None:
        """把一次已完成请求写入结构化会话历史（成功生成摘要，失败留空）。"""
        result = state.get("agent_result") or state
        result = result if isinstance(result, dict) else {}
        failed = bool(result.get("error") or result.get("error_response"))
        result_summary = None
        if is_data_query:
            if failed:
                status = "failed"
            else:
                result_summary = build_query_result_summary(result)
                if result_summary is not None:
                    status = "empty" if result_summary.row_count == 0 else "success"
                else:
                    # 兼容缺少 sql_result 的旧状态：未报错视为成功，但无结果摘要。
                    status = "success"
        elif intent == "anomaly_analysis":
            status = "failed" if failed or result.get("analysis_request") is None else "success"
        else:
            status = "failed" if failed else "success"

        rewrite_status = str(state.get("rewrite_status") or "passthrough")
        referenced_entities = state.get("referenced_entities") or []
        turn = conversation_history.record_turn(
            session_id,
            original_query=original_query,
            rewritten_query=rewritten_query,
            intent=intent or "unknown",
            status=status,
            result_summary=result_summary,
            rewrite_status=rewrite_status,
            referenced_turn_id=state.get("referenced_turn_id"),
            referenced_entities=referenced_entities if isinstance(referenced_entities, list) else [],
        )
        if turn is not None:
            logger.info(
                "[Conversation] session_id={} turn_id={} intent={} status={} rewrite_status={} "
                "summary_chars={} summary_truncated={} entity_count={} history_turns={}",
                session_id,
                turn.turn_id,
                turn.intent,
                turn.status,
                turn.rewrite_status,
                result_summary.char_size if result_summary else 0,
                result_summary.is_truncated if result_summary else False,
                len(result_summary.result_entities) if result_summary else 0,
                conversation_history.turn_count(session_id),
            )

    @classmethod
    def _remember_success(cls, session_id: str, original_query: str, state: dict | None) -> None:
        if not state:
            return
        result = state.get("agent_result") or state
        result = result if isinstance(result, dict) else {}
        intent = state.get("intent")
        rewritten_query = state.get("rewritten_query") or original_query
        # astream 的最终 values 在不同 LangGraph 版本中可能只保留 agent_result；
        # 以实际 Data-Agent 结果字段兜底，避免成功查询未写入多轮上下文。
        is_data_query = intent == "query_database" or bool(
            result.get("sql") or result.get("sql_result")
        )

        # 统一记录结构化会话轮次（每请求最多一条，成功/失败/空结果均留痕）。
        cls._record_conversation_turn(
            session_id,
            original_query,
            state,
            intent=intent or ("query_database" if is_data_query else "unknown"),
            rewritten_query=rewritten_query,
            is_data_query=is_data_query,
        )

        if is_data_query:
            if result.get("error") or result.get("error_response"):
                return
            conversation_store.put(session_id, QueryContext(
                original_query=original_query, rewritten_query=rewritten_query,
                intent="query_database", filters=infer_filters(rewritten_query),
            ))
            return

        if intent == "anomaly_analysis":
            request = result.get("analysis_request") if isinstance(result, dict) else None
            if request is None:
                return
            request_payload = (
                request.model_dump(mode="json") if hasattr(request, "model_dump") else dict(request)
            )
            conversation_store.put(session_id, QueryContext(
                original_query=original_query, rewritten_query=rewritten_query,
                intent="anomaly_analysis", analysis_request=request_payload,
            ))
            return

#   为什么要把数据拆分为 DataAgentState 和 DataAgentContext 两个不同的对象
"""
State 专管业务状态：代表流转中的数据,如提问、生成的 SQL、错误日志、重试次数。它是轻量级的纯数据模型，便于状态快照（Checkpointer）保存与版本回滚；
Context 专管系统资源：包含数据库连接池、ES 客户端、向量库实例。重型句柄无法且不应该被序列化存储。
"""

#  LangGraph 支持多种流式模式（如 values、updates、messages），为什么在复杂的 BI 问数链路中推荐使用 stream_mode="custom"？
"""
作用：stream_mode是LangGraph 中 astream() / stream() 方法的核心控制参数，用来决定状态图在运行时吐出什么样粒度、什么样类型的数据
主要模式：LangGraph 原生支持多种流式模式（支持单选或组合传入）：
values：图每走一步，吐出当前完整的全局状态快照；
updates：图每走一步，仅吐出当前节点对状态所做的增量修改；
messages：专门针对大模型输出，流式吐出大模型生成的 Token 块与消息元数据；
custom：由开发者完全自主控制，允许在节点内部手动推送任意自定义业务事件（如进度通知、SQL 语句、图表 JSON）；向前端精准通报“正在召回”、“SQL 已生成”、“图表已绘制”等业务事件
debug：吐出全链路底层调试信息（节点执行细节、状态转移等）。
"""
