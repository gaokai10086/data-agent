from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.core.llm import get_context_llm
from app.agent.data_agent.state import DataAgentState
from app.core.logging import logger
from app.prompt.prompt_loader import load_prompt
from app.core.meta.value_grounding import prompt_value_evidence
from app.core.meta.metric_resolver import prompt_resolved_metrics_contract
from app.core.query_semantics.query_contract import (
    ensure_query_contract_from_state,
    prompt_query_contract,
)
import yaml


async def correct_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"stage": "校正SQL"})

    #  为什么需要 7 个上下文信息？
    """
    1.LLM需要完整信息才能精确修正
    2.缺少任何一项都可能导致修正错误
    3.与generate_sql 使用相同的上下文
    把 query + sql + error + table_infos 四者合一，大模型就能进行高精度的因果推断
    """
    query = state["query"] #  理解业务意图
    sql = state["sql"]  #  明确待修正的sql
    error = state["error"] #  定位错误位置
    table_infos = state["table_infos"]  #  确保字段名正确
    metric_infos = state["metric_infos"]  #  遵循指标定义
    date_info = state["date_info"]   #  解析相当时间
    db_info = state["db_info"]  #  适配数据库语法
    resolved_metrics = prompt_resolved_metrics_contract(state.get("resolved_metrics", []))
    semantic_errors = state.get("sql_semantic_errors") or []
    # Expected Contract 在纠错期间保持只读不变，不得根据错误 SQL 修改契约迎合。
    query_contract = ensure_query_contract_from_state(state)
    prompt_contract = prompt_query_contract(query_contract)
    query_semantic_errors = state.get("sql_query_semantic_errors") or []
    join_relation_errors = state.get("sql_join_relation_errors") or []

    try:
        #。把 query + sql + error + table_infos 四者合一，大模型就能进行高精度的因果推断
        prompt = PromptTemplate(template=load_prompt("data_agent/correct_sql"),
                                input_variables=["query", "sql", "error", "table_infos", "metric_infos",
                                                 "resolved_metrics", "query_contract", "sql_semantic_errors",
                                                 "query_semantic_errors", "join_relation_errors", "date_info",
                                                 "db_info", "value_groundings"])
        #  为什么使用 StrOutputParser？
        """
        1. SQL 是纯文本，不是 JSON
        2. 避免 LLM 输出 Markdown 格式
        3. 与 generate_sql 保持一致
        """
        output_parser = StrOutputParser()
        llm = get_context_llm(runtime, temperature=0.1, streaming=False)
        chain = prompt | llm | output_parser

        result = await chain.ainvoke(
            {"query": query, "sql": sql, "error": error, "table_infos": table_infos,
             "metric_infos": [
                 {key: value for key, value in metric.items()
                  if key not in {"implementations", "default_implementation"}}
                 for metric in metric_infos
             ],
             "resolved_metrics": yaml.safe_dump(resolved_metrics, allow_unicode=True, sort_keys=False)
             if resolved_metrics else "无已解析指标契约",
             "query_contract": yaml.safe_dump(prompt_contract, allow_unicode=True, sort_keys=False)
             if query_contract.get("status") not in {None, "not_applicable"} else "无额外用户查询约束契约",
             "sql_semantic_errors": yaml.safe_dump(semantic_errors, allow_unicode=True, sort_keys=False)
             if semantic_errors else "无结构化指标语义错误",
             "query_semantic_errors": yaml.safe_dump(query_semantic_errors, allow_unicode=True, sort_keys=False)
             if query_semantic_errors else "无结构化查询语义错误",
             "join_relation_errors": yaml.safe_dump(join_relation_errors, allow_unicode=True, sort_keys=False)
             if join_relation_errors else "无结构化 JOIN 关系错误",
             "date_info": date_info, "db_info": db_info,
             "value_groundings": yaml.safe_dump(prompt_value_evidence(state.get("retrieved_values", [])),
                                                allow_unicode=True, sort_keys=False)})
        clean_result = result.strip()
        if clean_result.startswith("```"):
            lines = clean_result.split("\n")
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            clean_result = "\n".join(lines).strip()
        clean_result = clean_result.rstrip(";")
        logger.info(f'校正SQL结果：{clean_result}')
        return {"sql": clean_result, "sql_evidence": clean_result}
    except Exception as e:
        logger.error(f'校正SQL失败：{e}')
        raise

"""
Agent 自愈纠错是怎么实现的？
将错题、报错堆栈连同原始提问打包成新的上下文，纠错提示词再次调用大模型
"""
