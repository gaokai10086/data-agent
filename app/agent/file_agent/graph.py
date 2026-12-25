"""File Agent V1.0 Graph 与独立运行入口。

控制流：
    START → prepare_context → call_model
      ├─ 存在 Tool Calls → execute_tools → call_model
      ├─ 任务完成 → finalize → END
      └─ 预算耗尽 / 高风险审批 / 不可恢复异常 → finalize → END
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from langgraph.constants import END, START
from langgraph.errors import GraphRecursionError
from langgraph.graph import StateGraph

from app.agent.file_agent.nodes import (
    _collect_task_output_files,
    call_model,
    execute_tools,
    finalize,
    prepare_context,
    route_after_model,
    route_after_prepare,
    route_after_tools,
)
from app.agent.file_agent.state import (
    TASK_BUDGET_EXHAUSTED,
    TASK_FAILED,
    FileAgentBudget,
    FileAgentContext,
    FileAgentRuntimeHandle,
    FileAgentState,
)
from app.mcp.logging_utils import logger
from app.mcp.schemas import ToolCallContext


def build_file_agent_graph():
    builder = StateGraph(FileAgentState, context_schema=FileAgentContext)
    builder.add_node("prepare_context", prepare_context)
    builder.add_node("call_model", call_model)
    builder.add_node("execute_tools", execute_tools)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "prepare_context")
    builder.add_conditional_edges(
        "prepare_context",
        route_after_prepare,
        {"call_model": "call_model", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "call_model",
        route_after_model,
        {"execute_tools": "execute_tools", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {"call_model": "call_model", "finalize": "finalize"},
    )
    builder.add_edge("finalize", END)
    return builder.compile()


file_agent_graph = build_file_agent_graph()


class FileAgent:
    """File Agent V1.0 独立运行器（尚未接入 Orchestrator）。"""

    def __init__(
        self,
        connector: Any,
        *,
        llm: Any | None = None,
        budget: FileAgentBudget | None = None,
        provider: str | None = None,
        model_tier: str | None = None,
        temperature: float = 0.1,
        graph: Any | None = None,
    ) -> None:
        self._connector = connector
        self._llm = llm
        self._budget = budget or FileAgentBudget()
        self._provider = provider
        self._model_tier = model_tier
        self._temperature = temperature
        self._graph = graph or file_agent_graph

    @property
    def budget(self) -> FileAgentBudget:
        return self._budget

    def _resolve_llm(self) -> Any:
        if self._llm is not None:
            return self._llm
        # 复用项目现有模型工厂与配置中心，不新增独立模型配置体系。
        from app.core.llm import get_llm

        kwargs: dict[str, Any] = {
            "temperature": self._temperature,
            "streaming": False,
            "max_retries": 0,
            "require_tool_calling": True,
        }
        if self._provider is not None:
            kwargs["provider"] = self._provider
        if self._model_tier is not None:
            kwargs["model_tier"] = self._model_tier
        return get_llm(**kwargs)

    async def run(
        self,
        user_query: str,
        *,
        input_files: list[str] | None = None,
        task_id: str | None = None,
        request_id: str | None = None,
        agent_id: str = "file_agent",
        user_id: str | None = None,
        delivery_contract: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """在任务作用域内执行一次 File Agent 任务并返回结构化交付结果。"""
        task_id = task_id or f"file-agent-{uuid.uuid4().hex[:12]}"
        request_id = request_id or f"req-{uuid.uuid4().hex[:12]}"
        trusted_context = ToolCallContext(
            request_id=request_id,
            task_id=task_id,
            agent_id=agent_id,
            user_id=user_id,
        )
        handle = FileAgentRuntimeHandle()
        llm = self._resolve_llm()
        context: FileAgentContext = {
            "connector": self._connector,
            "llm": llm,
            "trusted_context": trusted_context,
            "runtime_handle": handle,
            "budget": self._budget,
        }
        initial_state: FileAgentState = {
            "user_query": user_query,
            "messages": [],
            "request_id": request_id,
            "task_id": task_id,
            "agent_id": agent_id,
            "input_files": list(input_files or []),
            "output_files": [],
            "tool_call_count": 0,
            "model_call_count": 0,
            "task_status": "running",
            "errors": [],
            "pending_approval": None,
            "final_result": None,
            "delivery_contract": dict(delivery_contract) if delivery_contract is not None else None,
            "execution_evidence": {},
        }

        async with self._connector.task_scope(task_id):
            try:
                result = await asyncio.wait_for(
                    self._graph.ainvoke(
                        initial_state,
                        context=context,
                        config={"recursion_limit": self._budget.max_graph_steps},
                    ),
                    timeout=self._budget.task_timeout_seconds,
                )
                final_result = result.get("final_result")
                if isinstance(final_result, dict):
                    return final_result
                return self._fallback_result(
                    initial_state,
                    status=TASK_FAILED,
                    category="TOOL_EXECUTION_ERROR",
                    message="Graph 未返回结构化交付结果",
                    handle=handle,
                )
            except GraphRecursionError:
                logger.warning(
                    "file_agent_graph_step_limit task_id={} limit={}",
                    task_id,
                    self._budget.max_graph_steps,
                )
                return self._fallback_result(
                    initial_state,
                    status=TASK_BUDGET_EXHAUSTED,
                    category="GRAPH_STEP_LIMIT",
                    message=f"Graph 执行步数达到上限 {self._budget.max_graph_steps}",
                    handle=handle,
                )
            except TimeoutError:
                logger.warning(
                    "file_agent_task_timeout task_id={} timeout={}",
                    task_id,
                    self._budget.task_timeout_seconds,
                )
                return self._fallback_result(
                    initial_state,
                    status=TASK_BUDGET_EXHAUSTED,
                    category="TASK_TIMEOUT",
                    message=f"任务执行超时 ({self._budget.task_timeout_seconds}s)",
                    handle=handle,
                )
            except Exception as exc:  # noqa: BLE001 - 对外返回结构化失败
                logger.warning(
                    "file_agent_task_failed task_id={} error_type={}",
                    task_id,
                    type(exc).__name__,
                )
                return self._fallback_result(
                    initial_state,
                    status=TASK_FAILED,
                    category="TOOL_EXECUTION_ERROR",
                    message=f"File Agent 执行异常: {type(exc).__name__}",
                    handle=handle,
                )

    def _fallback_result(
        self,
        initial_state: FileAgentState,
        *,
        status: str,
        category: str,
        message: str,
        handle: FileAgentRuntimeHandle,
    ) -> dict[str, Any]:
        outputs: list[dict[str, Any]] = []
        try:
            outputs, _ = _collect_task_output_files(
                self._connector, initial_state["task_id"]
            )
        except Exception:  # noqa: BLE001
            outputs = list(handle.output_files)
        return {
            "status": status,
            "request_id": initial_state["request_id"],
            "task_id": initial_state["task_id"],
            "agent_id": initial_state["agent_id"],
            "output_files": outputs,
            "assistant_message": "",
            "tool_call_count": 0,
            "model_call_count": 0,
            "errors": [{"category": category, "message": message}],
            "pending_approval": None,
            "delivery_contract": initial_state.get("delivery_contract"),
            "execution_evidence": {},
        }
