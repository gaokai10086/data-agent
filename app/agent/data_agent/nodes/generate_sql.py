"""
================================================================================
模块名称：SQL 代码智能生成核心节点 🚀🧠
文件路径：app/data_agent/nodes/generate_sql.py
核心职责：
    1. 汇总数仓表结构、业务指标、时间锚点、方言环境以及【Few-Shot 金标参考示例】
    2. 增加调试探针，透明化监测实际注入大模型 Prompt 的金标上下文
    3. 通过 LCEL 管道异步调用核心 LLM 生成高精、语法对齐的纯文本 SQL
================================================================================
"""
import asyncio
from typing import List, Dict, Any
import yaml
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.core.llm import get_context_llm
from app.agent.data_agent.state import DataAgentState
from app.core.logging import logger
from app.agent.data_agent.progress import emit_node_result
from app.prompt.prompt_loader import load_prompt
from app.core.meta.value_grounding import prompt_value_evidence
from app.core.meta.metric_resolver import prompt_resolved_metrics_contract
from app.core.query_semantics.query_contract import (
    ensure_query_contract_from_state,
    prompt_query_contract,
)


def _format_sql_examples_for_prompt(examples: List[Dict[str, Any]]) -> str:
    """
    将召回的金标 SQL 对象列表格式化为清晰无噪音的 Prompt 上下文
    优先选用与当前候选物理表吻合 (is_table_aligned=True) 的高质量范例
    """
    if not examples:
        return "暂无直接相关的参考范例。"

    formatted_parts = []
    # 按照是否表对齐、相似度分数倒序排序
    sorted_examples = sorted(
        examples,
        key=lambda x: (x.get("is_table_aligned", False), x.get("score", 0.0)),
        reverse=True
    )

    for idx, ex in enumerate(sorted_examples[:2], start=1):
        pattern = ex.get("pattern", "通用复杂分析")
        question = ex.get("question", "")
        # 去掉结尾分号与首尾空白，规范排版
        clean_sql = ex.get("sql", "").strip().rstrip(";")

        part = (
            f"--- 范例 {idx} [分析模式: {pattern}] ---\n"
            f"业务问题: {question}\n"
            f"参考 SQL:\n"
            f"{clean_sql}"
        )
        formatted_parts.append(part)

    return "\n\n".join(formatted_parts)


async def generate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """
    生成 SQL 节点主函数
    读取上游四路召回与过滤后的全量上下文，产出最终执行 SQL
    """
    # 1. 向客户端推送流式进度
    writer = runtime.stream_writer if runtime else None
    if writer:
        writer({"stage": "生成SQL"})

    # 2. 情报汇总：防御性获取上下文数据
    table_infos = state.get("table_infos", [])
    table_relations = state.get("table_relations", [])
    metric_infos = state.get("metric_infos", [])
    date_info = state.get("date_info", {})
    db_info = state.get("db_info", {})
    query = state.get("query", "")

    if state.get("metric_resolution_status") == "blocked":
        error = state.get("metric_resolution_error") or "指标口径无法可靠确定"
        logger.warning("GenerateSQL: 指标口径解析未通过，安全终止，不调用 LLM：{}", error)
        return {
            "sql": "",
            "sql_evidence": "",
            "error": error,
            "sql_error_kind": "metric_semantic",
            "sql_error_stage": "metric_resolution",
            "retry_count": state.get("retry_count", 0),
            "sql_result": None,
        }

    resolved_metrics = prompt_resolved_metrics_contract(state.get("resolved_metrics", []))
    query_contract = ensure_query_contract_from_state(state)
    if query_contract.get("status") == "ambiguous":
        error = "用户查询条件存在歧义，无法可靠生成 SQL：" + "；".join(
            str(item) for item in (query_contract.get("warnings") or query_contract.get("boundary_notes") or [])
        )
        logger.warning("GenerateSQL: 查询契约存在歧义，安全终止，不调用 LLM：{}", error)
        return {
            "sql": "",
            "sql_evidence": "",
            "error": error,
            "sql_error_kind": "query_semantic_ambiguous",
            "sql_error_stage": "query_contract",
            "retry_count": state.get("retry_count", 0),
            "sql_result": None,
            "query_contract": query_contract,
        }
    prompt_contract = prompt_query_contract(query_contract)
    # 只向模型暴露已选口径，不同时提供互相冲突的 implementations。
    prompt_metric_infos = [
        {
            key: value for key, value in metric.items()
            if key not in {"implementations", "default_implementation"}
        }
        for metric in metric_infos
    ]

    # 🌟 提取并格式化第四路金标 SQL 资产
    raw_examples = state.get("retrieved_examples", [])
    sql_examples = _format_sql_examples_for_prompt(raw_examples)

    # 🔍【关键调试探针】：确认金标数据流是否顺畅抵达 generate_sql 节点！
    logger.info(f"🧐 [GenerateSQL-Probe] 捕获 retrieved_examples 原始条数: {len(raw_examples)}")
    logger.info(f"🧐 [GenerateSQL-Probe] 最终注入 Prompt 的 sql_examples 内容:\n{sql_examples}")

    try:
        # 3. 装配 LCEL 提示词模板
        prompt = PromptTemplate(
            template=load_prompt("data_agent/generate_sql"),
            input_variables=[
                "table_infos",
                "table_relations",
                "metric_infos",
                "resolved_metrics",
                "query_contract",
                "date_info",
                "db_info",
                "sql_examples",
                "value_groundings",
                "referenced_entities",
                "query"
            ]
        )
        output_parser = StrOutputParser()
        logger.info("GenerateSQL: 开始获取 LLM 客户端")
        llm = get_context_llm(runtime, temperature=0.1, streaming=False, max_retries=0)
        logger.info("GenerateSQL: LLM 客户端获取完成")
        chain = prompt | llm | output_parser

        # 4. 异步推理调用 (使用 safe_dump 保持层级排版，提升大模型解析准确度)
        logger.info("GenerateSQL: 即将调用 LLM")
        result = await asyncio.wait_for(chain.ainvoke({
            "table_infos": yaml.safe_dump(table_infos, allow_unicode=True, sort_keys=False) if table_infos else "暂无可用表结构",
            "table_relations": yaml.safe_dump(table_relations, allow_unicode=True, sort_keys=False) if table_relations else "暂无已确认的多表关联关系",
            "metric_infos": yaml.safe_dump(prompt_metric_infos, allow_unicode=True, sort_keys=False) if prompt_metric_infos else "暂无预定义指标",
            "resolved_metrics": yaml.safe_dump(resolved_metrics, allow_unicode=True, sort_keys=False) if resolved_metrics else "无已解析指标契约；仍需遵守业务口径与候选 Schema",
            "query_contract": yaml.safe_dump(prompt_contract, allow_unicode=True, sort_keys=False)
            if query_contract.get("status") not in {None, "not_applicable"} else "无额外用户查询约束契约；按用户问题与已解析指标执行",
            "date_info": yaml.safe_dump(date_info, allow_unicode=True, sort_keys=False) if date_info else "暂无时间锚点",
            "db_info": yaml.safe_dump(db_info, allow_unicode=True, sort_keys=False) if db_info else "MySQL 8.0",
            "sql_examples": sql_examples,
            "value_groundings": yaml.safe_dump(
                prompt_value_evidence(state.get("retrieved_values", [])),
                allow_unicode=True, sort_keys=False,
            ),
            "referenced_entities": yaml.safe_dump(
                state.get("referenced_entities") or [],
                allow_unicode=True, sort_keys=False,
            ) if state.get("referenced_entities") else "无",
            "query": query
        }), timeout=60.0)
        logger.info("GenerateSQL: LLM 调用成功返回")

        # 5. 代码纯净度清洗：剔除模型偶然生成的 ```sql 标签或多余分号
        clean_result = result.strip()
        if clean_result.startswith("```"):
            lines = clean_result.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            clean_result = "\n".join(lines).strip()

        # 剔除末尾多余分号（适配部分预检执行引擎）
        clean_result = clean_result.rstrip(";")

        logger.info(f"✨ [GenerateSQL] 成功生成 SQL:\n{clean_result}")
        emit_node_result(runtime, f"SQL 生成完成：{clean_result[:120]}")
        return {"sql": clean_result, "sql_evidence": clean_result}

    except Exception as e:
        logger.error(f"❌ [GenerateSQL] 生成 SQL 失败: {e}")
        raise
