"""应用级意图识别，不依赖任何具体子 Agent 的 State。"""
from __future__ import annotations

from typing import Literal

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from app.core.logging import logger
from app.agent.data_agent.context import DataAgentContext
from app.core.llm import get_context_llm
from app.agent.orchestrator import PROMPT_DIR
from app.agent.orchestrator.state import OrchestratorState
from app.prompt.prompt_loader import load_prompt


class IntentResult(BaseModel):
    """LLM 意图识别的结构化输出。"""

    intent: Literal[
        "query_database",
        "anomaly_analysis",
        "direct_answer",
    ]
    reason: str = ""
    keywords: list[str] = Field(default_factory=list)


async def intent_detection(
    state: OrchestratorState,
    runtime: Runtime[DataAgentContext]
) -> dict[str, object]:

    """使用 LLM 识别应用意图，输出稳定的三分类标签。"""
    runtime.stream_writer({"stage": "意图识别"})
    # 历史引用对象无法确定时，改写节点已给出澄清问题；直接走直接回答分支，不猜 SQL。
    if state.get("rewrite_status") == "clarification_required":
        runtime.stream_writer({
            "type": "intent_result",
            "intent": "direct_answer",
            "reason": "历史引用对象无法可靠确定，需要用户澄清",
            "keywords": [],
        })
        runtime.stream_writer({"stage": "识别为 direct_answer（需要澄清）"})
        return {"intent": "direct_answer"}
    # 优先使用改写后的完整问题，改写未发生时回退到原始问题。
    query = state.get("rewritten_query") or state.get("query", "")
    llm = get_context_llm(runtime, temperature=0.1, streaming=False)

    try:
        prompt = ChatPromptTemplate.from_template(
            load_prompt("intent_detection", base_dir=PROMPT_DIR)
        )
        parser = JsonOutputParser(pydantic_object=IntentResult)
        result = IntentResult.model_validate(
            await (prompt | llm | parser).ainvoke({"query": query})
        )
        runtime.stream_writer({
            "type": "intent_result",
            "intent": result.intent,
            "reason": result.reason,
            "keywords": result.keywords,
        })
        runtime.stream_writer({"stage": f"识别为 {result.intent}"})
        # reason / keywords 已通过 intent_result 事件对外输出，不占 State。
        return {
            "intent": result.intent,
        }
    except Exception as exc:
        # 分类失败时不能猜测为普通问数；错误路由可能产生看似可信的错误答案。
        logger.error("Orchestrator 意图识别失败，停止分流: {}", exc)
        raise
