"""用 LLM 结合结构化对话历史与查询结果摘要，把问题改写成可独立理解的完整问题。

Query Rewrite V2.0：
- 输入最近 N 轮（默认 3 轮）原始问题、改写问题与确定性查询结果摘要；
- 最多一次 LLM 调用，不额外生成摘要或做二次校验；
- 结构化引用（referenced_turn_id / referenced_entities）必须能在真实历史摘要中
  逐项验证，否则安全降级为原问题或请求澄清；
- 保留无历史直接透传与失败降级机制。
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from app.agent.data_agent.context import DataAgentContext
from app.agent.orchestrator import PROMPT_DIR
from app.agent.orchestrator.state import OrchestratorState
from app.config.conversation_memory_config import get_conversation_memory_config
from app.core.llm import get_context_llm
from app.core.logging import logger
from app.prompt.prompt_loader import load_prompt
from app.service.conversation_context import (
    ConversationTurn,
    conversation_history,
)

VALID_REWRITE_STATUSES = {"rewritten", "passthrough", "clarification_required"}
DEFAULT_CLARIFICATION = "无法确定您指代的历史查询对象，请补充具体对象或范围后重试。"


class RewrittenQuestion(BaseModel):
    """改写节点的结构化输出。"""

    rewritten_query: str
    rewrite_status: str | None = None
    referenced_turn_id: str | None = None
    referenced_entities: list[dict[str, Any]] | None = Field(default=None)


def _is_referenceable(turn: ConversationTurn) -> bool:
    return (
        turn.intent in {"query_database", "unknown"}
        and turn.status in {"success", "empty", "completed"}
        and turn.result_summary is not None
    )


def _turn_block(turn: ConversationTurn, summary_payload: dict[str, Any] | None, note: str = "") -> str:
    lines = [
        f"[turn_id={turn.turn_id} intent={turn.intent} status={turn.status}]",
        f"原始问题：{turn.original_query}",
        f"改写后问题：{turn.rewritten_query}",
    ]
    if summary_payload is None:
        lines.append("结果摘要：无（该轮没有可用查询结果摘要）")
    else:
        lines.append("结果摘要：" + json.dumps(summary_payload, ensure_ascii=False, separators=(",", ":")))
    if note:
        lines.append(note)
    return "\n".join(lines)


def _shrink_summary_for_budget(summary_dict: dict[str, Any], max_chars: int) -> dict[str, Any] | None:
    """在注入预算内裁剪摘要（只影响发给模型的历史文本，不修改已存储摘要）。"""
    shrunk = dict(summary_dict)
    entities = list(shrunk.get("result_entities") or [])
    shrunk["result_entities"] = entities
    shrunk["is_truncated"] = True
    while entities:
        candidate = json.dumps(shrunk, ensure_ascii=False, separators=(",", ":"))
        if len(candidate) <= max_chars:
            return shrunk
        entities = entities[:-1]
        shrunk["result_entities"] = entities
    shrunk["result_entities"] = []
    shrunk["injection_truncated"] = True
    if len(json.dumps(shrunk, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
        return shrunk
    return None


def build_history_context(
    turns: list[ConversationTurn],
    max_chars: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """构建注入 Prompt 的结构化历史文本，并返回观测元信息。"""
    cfg = get_conversation_memory_config()
    budget = max_chars if max_chars is not None else cfg.max_history_injection_chars
    total_summary_chars = sum(
        turn.result_summary.char_size for turn in turns if turn.result_summary is not None
    )
    summary_truncated = any(
        turn.result_summary.is_truncated for turn in turns if turn.result_summary is not None
    )
    included: list[str] = []
    included_turn_ids: list[str] = []
    omitted = 0
    remaining = budget
    for turn in reversed(turns):
        summary_payload = turn.result_summary.to_dict() if turn.result_summary is not None else None
        block = _turn_block(turn, summary_payload)
        if len(block) <= remaining:
            included.append(block)
            included_turn_ids.append(turn.turn_id)
            remaining -= len(block) + 2
            continue
        minimal = _turn_block(turn, None)
        if len(minimal) > remaining:
            omitted += 1
            continue
        shrunk = _shrink_summary_for_budget(summary_payload, remaining - len(minimal) - 40) if summary_payload else None
        if shrunk is not None:
            block = _turn_block(turn, shrunk, "注意：该结果摘要因注入预算被截断，仅包含部分实体，不能视为完整结果。")
            if len(block) <= remaining:
                included.append(block)
                included_turn_ids.append(turn.turn_id)
                remaining -= len(block) + 2
                summary_truncated = True
                continue
        included.append(minimal + "\n结果摘要：因历史注入预算限制未展示；不得伪造缺失实体。")
        included_turn_ids.append(turn.turn_id)
        remaining -= len(minimal) + 12
        summary_truncated = True
    included.reverse()
    included_turn_ids.reverse()
    prefix = f"（更早的 {omitted} 轮因历史注入预算未展示）\n" if omitted else ""
    text = prefix + "\n\n".join(included) if included else "无"
    meta = {
        "history_turns": len(turns),
        "history_summary_chars": total_summary_chars,
        "injected_chars": len(text),
        "included_turn_ids": included_turn_ids,
        "omitted_turns": omitted,
        "summary_truncated": summary_truncated,
    }
    return text, meta


def _same_value(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)) and not isinstance(left, bool) and not isinstance(right, bool):
        return abs(float(left) - float(right)) <= 1e-6 * max(1.0, abs(float(left)))
    return str(left).strip() == str(right).strip()


def _match_entities(
    summary_entities: list[dict[str, Any]],
    references: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    matched: list[dict[str, Any]] = []
    issues: list[str] = []
    seen_keys: set[str] = set()
    for reference in references:
        if not isinstance(reference, dict) or not reference:
            issues.append("invalid_reference_entity")
            continue
        candidates = [
            entity
            for entity in summary_entities
            if all(key in entity and _same_value(entity.get(key), value) for key, value in reference.items())
        ]
        if not candidates:
            issues.append(f"unverifiable_reference_entity:{json.dumps(reference, ensure_ascii=False, sort_keys=True)}")
            continue
        unique_entities: list[dict[str, Any]] = []
        seen_candidate_keys: set[str] = set()
        for candidate in candidates:
            key = json.dumps(candidate, ensure_ascii=False, sort_keys=True, default=str)
            if key not in seen_candidate_keys:
                seen_candidate_keys.add(key)
                unique_entities.append(dict(candidate))
        if len(unique_entities) > 1:
            issues.append(f"ambiguous_reference_entity:{json.dumps(reference, ensure_ascii=False, sort_keys=True)}")
            continue
        canonical = unique_entities[0]
        canonical_key = json.dumps(canonical, ensure_ascii=False, sort_keys=True, default=str)
        if canonical_key not in seen_keys:
            seen_keys.add(canonical_key)
            matched.append(canonical)
    return matched, issues


def validate_references(
    turns: list[ConversationTurn],
    raw_turn_id: str | None,
    raw_entities: list[dict[str, Any]] | None,
) -> tuple[str | None, list[dict[str, Any]], list[str]]:
    """校验结构化引用必须来自真实历史查询结果，并规范化实体组合。"""
    references = [item for item in (raw_entities or []) if isinstance(item, dict)]
    eligible = {turn.turn_id: turn for turn in turns if _is_referenceable(turn)}
    turn_id = (raw_turn_id or "").strip() or None
    if turn_id:
        if turn_id not in eligible:
            return None, [], [f"referenced_turn_not_found:{turn_id}"]
        turn = eligible[turn_id]
        if not references:
            return turn_id, [], []
        matched, issues = _match_entities(list(turn.result_summary.result_entities), references)
        return turn_id, matched, issues
    if not references:
        return None, [], []
    matches: list[tuple[str, list[dict[str, Any]]]] = []
    drift_issues: list[str] = []
    for candidate_turn in reversed(turns):
        if candidate_turn.turn_id not in eligible:
            continue
        matched, issues = _match_entities(
            list(eligible[candidate_turn.turn_id].result_summary.result_entities), references
        )
        if issues:
            drift_issues.extend(issues)
        else:
            matches.append((candidate_turn.turn_id, matched))
    if len(matches) == 1:
        return matches[0][0], matches[0][1], []
    if len(matches) > 1:
        return None, [], ["ambiguous_reference_turn"]
    return None, [], drift_issues or ["reference_turn_unknown"]


async def rewrite_question(
    state: OrchestratorState,
    runtime: Runtime[DataAgentContext],
) -> dict[str, object]:
    """结合最近结构化对话历史与查询结果摘要改写当前问题。"""
    query = state.get("query", "")
    session_id = state.get("session_id")
    turns = conversation_history.recent_turns(session_id)

    # 没有历史就无需改写，直接透传，省一次模型调用。
    if not turns:
        logger.info(
            "[QueryRewrite] status=passthrough session_id={} history_turns=0 history_summary_chars=0 "
            "referenced_turn_id=None referenced_entity_count=0 summary_truncated=False degraded=False "
            "original_query={!r} rewritten_query={!r}",
            session_id, query, query,
        )
        return {
            "rewritten_query": query,
            "rewrite_status": "passthrough",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }

    history_text, meta = build_history_context(turns)
    rewritten = query
    status = "degraded"
    referenced_turn_id: str | None = None
    referenced_entities: list[dict[str, Any]] = []
    degraded = False
    validation_issues: list[str] = []

    try:
        llm = get_context_llm(runtime, temperature=0.0, streaming=False)
        prompt = ChatPromptTemplate.from_template(
            load_prompt("rewrite_question", base_dir=PROMPT_DIR)
        )
        parser = JsonOutputParser(pydantic_object=RewrittenQuestion)
        result = RewrittenQuestion.model_validate(
            await (prompt | llm | parser).ainvoke({
                "history": history_text,
                "query": query,
            })
        )
        rewritten = result.rewritten_query.strip() or query
        status = (result.rewrite_status or "").strip()
        if status not in VALID_REWRITE_STATUSES:
            status = "rewritten" if rewritten != query else "passthrough"
        if status == "passthrough" and rewritten != query:
            status = "rewritten"
        if status == "rewritten" and rewritten == query:
            status = "passthrough"
        referenced_turn_id, referenced_entities, validation_issues = validate_references(
            turns, result.referenced_turn_id, result.referenced_entities
        )
        if validation_issues and status != "clarification_required":
            # 结构化引用无法在真实历史结果中验证：安全降级为原问题。
            logger.warning(
                "[QueryRewrite] 结构化引用校验失败，安全降级: session_id={} issues={}",
                session_id, validation_issues[:3],
            )
            rewritten = query
            status = "degraded"
            referenced_turn_id = None
            referenced_entities = []
        elif status == "clarification_required":
            if not rewritten or rewritten == query:
                rewritten = DEFAULT_CLARIFICATION
            referenced_turn_id = None
            referenced_entities = []
        elif status == "degraded":
            rewritten = query
            referenced_turn_id = None
            referenced_entities = []
    except Exception as exc:
        # 改写是增强能力，失败时降级为原问题，不阻断主链路。
        logger.warning("Orchestrator 问题改写失败，使用原问题: %s", exc)
        rewritten = query
        status = "degraded"
        referenced_turn_id = None
        referenced_entities = []
        validation_issues = [f"rewrite_exception:{type(exc).__name__}"]

    degraded = status == "degraded"
    logger.info(
        "[QueryRewrite] status={} session_id={} history_turns={} history_summary_chars={} "
        "injected_chars={} referenced_turn_id={} referenced_entity_count={} summary_truncated={} "
        "degraded={} validation_issues={} original_query={!r} rewritten_query={!r}",
        status,
        session_id,
        meta["history_turns"],
        meta["history_summary_chars"],
        meta["injected_chars"],
        referenced_turn_id,
        len(referenced_entities),
        meta["summary_truncated"],
        degraded,
        validation_issues[:3],
        query,
        rewritten,
    )

    if rewritten != query:
        runtime.stream_writer({
            "type": "query_rewritten",
            "original_query": query,
            "rewritten_query": rewritten,
            "session_id": session_id,
        })
    return {
        "rewritten_query": rewritten,
        "rewrite_status": status,
        "referenced_turn_id": referenced_turn_id,
        "referenced_entities": referenced_entities,
    }
