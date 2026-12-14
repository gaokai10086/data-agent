"""Supervisor Reason 节点：读取解析结果与 Observation，生成下一决策。"""

from __future__ import annotations

import json

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field

from app.agent.anomaly_agent.Main_RootCause_Agent.actions import ACTION_REGISTRY
from app.agent.anomaly_agent.Main_RootCause_Agent.budget import sql_usage
from app.agent.anomaly_agent.Main_RootCause_Agent.diagnosis import ScopedArguments, build_input, evidence_for, finalize, reason as diagnosis_reason
from app.agent.anomaly_agent.Main_RootCause_Agent.skills.registry import (
    load_skill,
    resolve_skill_capabilities,
)
from app.agent.anomaly_agent.Main_RootCause_Agent.state import RootCauseState
from app.agent.data_agent.context import DataAgentContext
from app.core.llm import get_context_llm
from app.prompt.prompt_loader import load_prompt


class SupervisorDecisionModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: str
    tool_name: str | None = None
    tool_arguments: dict = Field(default_factory=dict)
    reason: str = ""


def _observation_summary(observations: list[dict]) -> str:
    if not observations:
        return "[]"
    compact = [
        {
            "step": item.get("step"),
            "action": item.get("action_name"),
            "status": item.get("status"),
            "reason": item.get("reason"),
            "tool_called": item.get("tool_called"),
            "evidence": item.get("evidence"),
        }
        for item in observations
    ]
    return json.dumps(compact, ensure_ascii=False, default=str)


def _wants_decomposition(question: str, task_type: str | None) -> bool:
    return task_type == "metric_decomposition" or any(
        marker in question for marker in ("订单量", "客单价", "构成因素", "指标拆解")
    )


def _wants_dimension(question: str, task_type: str | None) -> bool:
    return task_type == "dimension_attribution" or any(
        marker in question for marker in ("渠道", "商品", "门店", "地区", "维度")
    )


def _wants_business_diagnosis(question: str, task_type: str | None) -> bool:
    return task_type == "hypothesis_analysis" or any(
        marker in question for marker in ("进一步诊断", "业务原因", "根因", "驱动因素", "业务驱动")
    )


def _metric_has_decomposition(observations: list[dict]) -> bool:
    """从 change_inspection 的 MetricContext 判断指标是否发布过拆解公式。"""
    for item in observations:
        if item.get("action_name") != "change_inspection":
            continue
        metric_context = (item.get("inspection_outcome") or {}).get("metric_context") or {}
        if isinstance(metric_context, dict):
            return bool(metric_context.get("decomposition"))
        return bool(getattr(metric_context, "decomposition", None))
    return False


def _specialist_preference(
    question: str,
    task_type: str | None,
    has_decomposition: bool = False,
) -> list[str]:
    """返回受限的专业 Action 顺序；顺序仅用于组合问题，不是 LLM 自由规划。"""
    decomposition = _wants_decomposition(question, task_type)
    dimension = _wants_dimension(question, task_type)
    business = _wants_business_diagnosis(question, task_type)

    # “为什么下降/变化”类默认至少做维度归因；指标有拆解公式时再补指标拆解。
    if not (decomposition or dimension or business):
        actions = ["dimension_attribution"]
        if has_decomposition:
            actions.append("metric_decomposition")
        actions.append("diagnosis")
        return actions

    if decomposition and dimension:
        dim_pos = min((question.find(x) for x in ("渠道", "商品", "门店", "地区", "维度") if x in question), default=10**9)
        dec_pos = min((question.find(x) for x in ("订单量", "客单价", "构成因素", "指标拆解") if x in question), default=10**9)
        ordered = ["dimension_attribution", "metric_decomposition"] if dim_pos <= dec_pos else ["metric_decomposition", "dimension_attribution"]
        return ordered + ["diagnosis"]
    if decomposition:
        return ["metric_decomposition", "diagnosis"]
    if dimension:
        actions = ["dimension_attribution"]
        if has_decomposition:
            actions.append("metric_decomposition")
        actions.append("diagnosis")
        return actions
    if business:
        return ["diagnosis"]
    return ["dimension_attribution", "diagnosis"]


async def supervisor_reason(
    state: RootCauseState,
    runtime: Runtime[DataAgentContext],
) -> dict[str, object]:
    """每轮仅返回一个决策；不执行 Tool。"""
    skill_result = state.get("skill_result") or {}
    skill_name = skill_result.get("skill_name") or ""
    skill = load_skill(skill_name)
    capabilities = resolve_skill_capabilities(skill)
    allowed_actions = [
        name
        for name in ACTION_REGISTRY
        if ACTION_REGISTRY[name].capability in capabilities["available_capabilities"]
    ]

    observations = state.get("observations", [])
    latest = observations[-1] if observations else None
    if not observations:
        return {
            "supervisor_decision": {
                "action": "call_tool", "tool_name": "change_inspection",
                "reason": "必须先验证两个周期的实际变化",
            },
            "step_count": state.get("step_count", 0) + 1,
        }
    if latest and latest.get("action_name") == "change_inspection" and latest.get("status") == "failed":
        failures = sum(
            1 for item in observations
            if item.get("action_name") == "change_inspection" and item.get("status") == "failed"
        )
        if failures < 2 and "change_inspection" in allowed_actions:
            return {
                "supervisor_decision": {
                    "action": "call_tool", "tool_name": "change_inspection",
                    "reason": "变化检验技术失败，按有限重试协议重试一次",
                },
                "step_count": state.get("step_count", 0) + 1,
            }
        reason = "change_inspection_failed_retry_exhausted"
        return {
            "supervisor_decision": {"action": "stop", "tool_name": None, "reason": reason},
            "step_count": state.get("step_count", 0) + 1,
            "stop_reason": reason,
        }
    question = state.get("raw_question", "")
    task_type = (state.get("schema_result") or {}).get("task_type")
    preferences = _specialist_preference(
        question, task_type, has_decomposition=_metric_has_decomposition(observations)
    )
    if latest and latest.get("action_name") in {"dimension_attribution", "metric_decomposition", "scoped_metric_decomposition"}:
        status = latest.get("status") or "blocked"
        completion = latest.get("completion_status") or "none"
        child_stop = (
            latest.get("attribution_stop_reason")
            or latest.get("decomposition_stop_reason")
            or latest.get("business_diagnosis_stop_reason")
            or latest.get("reason")
        )
        if status in {"failed", "blocked"}:
            outcome_reason = f"{latest.get('action_name')}_{status}:{completion}:{child_stop}"
            return {
                "supervisor_decision": {"action": "stop", "tool_name": None, "reason": outcome_reason},
                "step_count": state.get("step_count", 0) + 1,
                "stop_reason": outcome_reason,
            }
        done_actions = {
            item.get("action_name") for item in observations
            if item.get("action_name") in {"dimension_attribution", "metric_decomposition"}
            and item.get("status") in {"completed", "partial", "unavailable"}
        }
        next_action = next((name for name in preferences if name not in done_actions and name in allowed_actions), None)
        if next_action:
            return {
                "supervisor_decision": {"action": "call_tool", "tool_name": next_action,
                                        "reason": f"保留上一专业 Agent 证据，继续执行 {next_action}"},
                "step_count": state.get("step_count", 0) + 1,
            }
        if (
            "diagnosis" in preferences
            and "scoped_metric_decomposition" in allowed_actions
            and status == "completed"
        ):
            from app.agent.anomaly_agent.Main_RootCause_Agent.nodes.action_executor import _build_analysis_request
            try:
                request = _build_analysis_request((state.get("parsed_result") or {}).get("parsed_request") or {})
                input_data = build_input(observations, request, skill, question, allow_scoped=state.get("diagnosis_scoped_allowed", True))
                evidence = evidence_for(state, input_data)
                budget_limit = min(skill.strategy.max_query_budget, state.get("sql_budget_limit", skill.strategy.max_query_budget))
                remaining = max(0, budget_limit - int(sql_usage(observations)["total"]))
            except Exception as exc:
                return {"supervisor_decision": {"action": "stop", "tool_name": None, "reason": f"diagnosis_reason_failed:{type(exc).__name__}"},
                        "step_count": state.get("step_count", 0) + 1, "stop_reason": "diagnosis_reason_failed"}
            try:
                choice, hypotheses = await diagnosis_reason(state, runtime, input_data, evidence, remaining_sql=remaining)
            except Exception as exc:
                # 假设生成/解析失败时，仍基于已验证证据产出确定性结论，不中断诊断收尾。
                diagnostic_state = {**state, "diagnosis_hypotheses": state.get("diagnosis_hypotheses", [])}
                return {
                    "diagnosis_result": finalize(diagnostic_state, input_data, evidence).model_dump(mode="json"),
                    "supervisor_decision": {"action": "finish", "tool_name": None,
                                            "reason": f"假设生成失败，已基于证据产出确定性结论（{type(exc).__name__}）"},
                    "step_count": state.get("step_count", 0) + 1,
                    "stop_reason": "partial_completion",
                }
            prior = {item["hypothesis_id"]: item for item in state.get("diagnosis_hypotheses", [])}
            prior.update({item["hypothesis_id"]: item for item in hypotheses})
            output = {"diagnosis_hypotheses": list(prior.values()), "step_count": state.get("step_count", 0) + 1}
            if choice.action == "execute_tool":
                output["supervisor_decision"] = {"action": "call_tool", "tool_name": "scoped_metric_decomposition",
                                                  "tool_arguments": choice.tool_arguments, "reason": choice.reason}
            else:
                diagnostic_state = {**state, "diagnosis_hypotheses": list(prior.values())}
                output["diagnosis_result"] = finalize(diagnostic_state, input_data, evidence).model_dump(mode="json")
                output["supervisor_decision"] = {"action": "finish", "tool_name": None, "reason": choice.reason}
                output["stop_reason"] = "completed" if not any(item.get("status") in {"partial", "failed", "unavailable"} for item in observations) else "partial_completion"
            return output
        outcome_reason = f"{latest.get('action_name')}_{status}:{completion}:{child_stop}"
        return {
            "supervisor_decision": {"action": "finish", "tool_name": None, "reason": outcome_reason},
            "step_count": state.get("step_count", 0) + 1,
            "stop_reason": outcome_reason,
        }
    if (
        latest and latest.get("action_name") == "change_inspection"
        and latest.get("status") == "ready"
        and latest.get("inspection_outcome")
    ):
        next_action = next((name for name in preferences if name in allowed_actions), None)
        if next_action is None and "diagnosis" in preferences and "dimension_attribution" in allowed_actions:
            next_action = "dimension_attribution"
        if next_action:
            return {
                "supervisor_decision": {
                    "action": "call_tool", "tool_name": next_action,
                    "reason": f"变化检验 ready，委派已授权的 {next_action} Agent",
                },
                "step_count": state.get("step_count", 0) + 1,
            }
    if len(observations) >= 3:
        return {
            "supervisor_decision": {
                "action": "stop",
                "tool_name": None,
                "reason": "budget_exhausted",
            },
            "step_count": state.get("step_count", 0) + 1,
            "stop_reason": "budget_exhausted",
        }

    llm = get_context_llm(runtime, temperature=0.0, streaming=False)
    prompt = ChatPromptTemplate.from_template(load_prompt("anomaly/supervisor_reason"))
    parser = JsonOutputParser(pydantic_object=SupervisorDecisionModel)
    parsed = await (prompt | llm | parser).ainvoke({
        "allowed_actions": "\n".join(f"- {name}" for name in allowed_actions),
        "raw_question": state.get("raw_question", ""),
        "parsed_request": json.dumps(
            (state.get("parsed_result") or {}).get("parsed_request"),
            ensure_ascii=False,
            default=str,
        ),
        "observations": _observation_summary(observations),
    })
    decision = SupervisorDecisionModel.model_validate(parsed)

    if decision.action == "call_tool":
        if decision.tool_name not in allowed_actions:
            decision = SupervisorDecisionModel(
                action="stop",
                tool_name=None,
                reason=f"LLM 选择了未授权 Action：{decision.tool_name}",
            )
        elif decision.tool_name == "scoped_metric_decomposition":
            ScopedArguments.model_validate(decision.tool_arguments)

    return {
        "supervisor_decision": {
            "action": decision.action,
            "tool_name": decision.tool_name,
            "tool_arguments": decision.tool_arguments,
            "reason": decision.reason,
        },
        "step_count": state.get("step_count", 0) + 1,
    }
