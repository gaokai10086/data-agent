"""File Agent V1.0 状态、运行时上下文与预算契约。

State 中只保存可序列化的业务状态；Connector、LLM、Tool Adapter 等
不可序列化对象放在 LangGraph Runtime Context 中，不写入 Checkpoint State。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


TASK_RUNNING = "running"
TASK_COMPLETED = "completed"
TASK_NEEDS_APPROVAL = "needs_approval"
TASK_BUDGET_EXHAUSTED = "budget_exhausted"
TASK_FAILED = "failed"

TERMINAL_STATUSES = {
    TASK_NEEDS_APPROVAL,
    TASK_BUDGET_EXHAUSTED,
    TASK_FAILED,
}


@dataclass(frozen=True)
class FileAgentBudget:
    """File Agent 单任务预算（可配置，禁止无限循环）。

    V1.1 真实模型联调显示 8 次模型调用左右不足以覆盖真实模型的探索、写入、回读与
    最终答复；经用户授权调整为 12 次模型调用 / 30 次工具调用 / 40 步 Graph / 180s。
    """

    max_model_calls: int = 12
    max_tool_calls: int = 30
    max_graph_steps: int = 40
    task_timeout_seconds: float = 180.0

    def __post_init__(self) -> None:
        if self.max_model_calls < 1:
            raise ValueError("max_model_calls 必须 >= 1")
        if self.max_tool_calls < 1:
            raise ValueError("max_tool_calls 必须 >= 1")
        if self.max_graph_steps < 4:
            raise ValueError("max_graph_steps 必须 >= 4")
        if self.task_timeout_seconds <= 0:
            raise ValueError("task_timeout_seconds 必须 > 0")


@dataclass
class FileAgentRuntimeHandle:
    """单次任务运行期句柄：保存适配器与实际产出（不进入 State）。"""

    adapter: Any = None
    output_files: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


class FileAgentContext(TypedDict, total=False):
    """LangGraph Runtime Context（不可序列化依赖，不进入 Checkpoint）。"""

    connector: Any
    llm: Any
    trusted_context: Any
    runtime_handle: FileAgentRuntimeHandle
    budget: FileAgentBudget


class FileAgentState(TypedDict, total=False):
    """File Agent 全局状态总线。"""

    user_query: str
    messages: Annotated[list[AnyMessage], add_messages]
    request_id: str
    task_id: str
    agent_id: str
    input_files: list[dict[str, Any]]
    output_files: list[dict[str, Any]]
    tool_call_count: int
    model_call_count: int
    task_status: str
    errors: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    final_result: dict[str, Any] | None
    delivery_contract: dict[str, Any] | None
    execution_evidence: dict[str, Any]
