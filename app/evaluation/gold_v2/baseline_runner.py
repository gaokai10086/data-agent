# -*- coding: utf-8 -*-
"""V2.0 高难度候选问题的真实端到端 Baseline Runner。

特点：
- 复用生产 ChatService / Orchestrator / Data-Agent Graph，不绕过任何节点；
- 仅做运行期只读采集（包装 graph 调用与 LLM 回调），不修改生产文件；
- 支持并发控制、多轮真实会话、断点续跑、限流退避与结果持久化；
- 没有正式金标结果，因此不计算 Execution Accuracy，业务正确性默认 NOT_EVALUATED /
  REVIEW_REQUIRED，绝不自动标记 CORRECT。

用法示例：
    # 全流程（先自动跑 3 条冒烟用例，并发 3；完成后再跑剩余用例，默认并发 5）
    python app/evaluation/gold_v2/baseline_runner.py --run-id baseline_20261223_001

    # 指定只跑冒烟
    python app/evaluation/gold_v2/baseline_runner.py --run-id baseline_20261223_001 \
        --cases v2_001,v2_010,v2_015 --concurrency 3

    # 断点续跑
    python app/evaluation/gold_v2/baseline_runner.py --run-id baseline_20261223_001 \
        --resume --concurrency 5
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import csv
import importlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from langchain_core.callbacks import AsyncCallbackHandler  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.clients.embedding_client import embedding_client_manager  # noqa: E402
from app.clients.es_client import es_client_manager  # noqa: E402
from app.clients.mysql_client import dw_client_manager, meta_client_manager  # noqa: E402
from app.clients.qdrant_client import qdrant_client_manager  # noqa: E402
from app.config.app_config import app_config  # noqa: E402
from app.core.context import request_id_ctx_var  # noqa: E402
from app.core.llm import LLMFactory  # noqa: E402
from app.evaluation.runner import build_chat_service  # noqa: E402

GOLD_V2_DIR = Path(__file__).resolve().parent
CANDIDATE_CSV = GOLD_V2_DIR / "stage1_candidate_questions_v2.csv"
RUNS_DIR = GOLD_V2_DIR / "baseline_runs"

BUSINESS_REVIEW_REQUIRED = {
    "v2_004", "v2_011", "v2_013", "v2_014", "v2_017", "v2_019", "v2_020",
}
SMOKE_CASE_IDS = ["v2_001", "v2_010", "v2_015"]
DW_TABLES = ("fact_order", "fact_order_detail", "dim_user", "dim_product", "dim_store", "dim_promotion")
QDRANT_TARGET_COLLECTIONS = ("data_agent_metric", "data_agent_column", "data_agent_sql_examples")

# ==================== 序列化 / 通用工具 ====================


def jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "model_dump"):
        try:
            return jsonable(value.model_dump())
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        try:
            return jsonable(vars(value))
        except Exception:
            pass
    return str(value)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sum_optional(values: list[Any]) -> Any:
    numeric = [v for v in values if isinstance(v, (int, float))]
    if not numeric:
        return None
    return sum(numeric)


def _pct(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(numerator * 100.0 / denominator, 2)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct / 100.0
    lower = int(pos)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return round(float(ordered[lower]), 2)
    return round(float(ordered[lower] + (ordered[upper] - ordered[lower]) * (pos - lower)), 2)


# ==================== 用例加载 ====================

_JOIN_RE = re.compile(r"([A-Za-z_][\w]*)\.([A-Za-z_][\w]*)\s*=\s*([A-Za-z_][\w]*)\.([A-Za-z_][\w]*)")


def parse_expected_join_pairs(join_text: str) -> list[list[str]]:
    pairs: list[list[str]] = []
    for part in (join_text or "").split("；"):
        match = _JOIN_RE.search(part)
        if match:
            pair = sorted([match.group(1), match.group(3)])
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def parse_conversation_turns(history_text: str, final_question: str) -> list[str]:
    """多轮样例：从历史对话中解析第一轮用户问题，再拼接当前轮问题。"""
    if not history_text or history_text.startswith("无"):
        return [final_question]
    first_user = None
    for line in history_text.splitlines():
        line = line.strip()
        if line.startswith("用户：") or line.startswith("用户:"):
            first_user = line.split("：", 1)[1] if "：" in line else line.split(":", 1)[1]
            break
    return [first_user.strip(), final_question] if first_user else [final_question]


def load_cases() -> list[dict]:
    cases = []
    with CANDIDATE_CSV.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            case_id = row["用例编号"].strip()
            question = row["用户问题"].strip()
            history_text = row.get("历史对话", "")
            cases.append({
                "case_id": case_id,
                "category": row["测试类别"].strip(),
                "difficulty": row["难度等级"].strip(),
                "question": question,
                "history_text": history_text,
                "turns": parse_conversation_turns(history_text, question),
                "capabilities": [x.strip() for x in row.get("预期SQL技术能力", "").split("；") if x.strip()],
                "expected_tables": [x.strip() for x in row.get("涉及数据表", "").split("、") if x.strip()],
                "expected_join_pairs": parse_expected_join_pairs(row.get("JOIN路径", "")),
                "join_table_count": int(row.get("关联表数量") or 0),
                "business_review_required": case_id in BUSINESS_REVIEW_REQUIRED,
            })
    return cases


# ==================== 运行期采集：LLM 用量 ====================

@dataclass
class TurnCapture:
    case_id: str
    turn_index: int
    query: str
    session_id: str
    t0: float = field(default_factory=time.perf_counter)
    outer_final_state: dict = field(default_factory=dict)
    inner_final_state: dict = field(default_factory=dict)
    outer_node_events: list = field(default_factory=list)
    inner_node_events: list = field(default_factory=list)
    initial_sql: str | None = None
    last_sql: str | None = None
    corrections: list = field(default_factory=list)
    validation_events: list = field(default_factory=list)
    execution_events: list = field(default_factory=list)
    pending_error: str | None = None
    pending_error_stage: str | None = None
    bi_report_summary: dict | None = None
    custom_events: list = field(default_factory=list)
    llm_calls: list = field(default_factory=list)

    def offset_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000, 2)

    def record_outer_update(self, chunk: Any) -> None:
        if not isinstance(chunk, dict):
            return
        for node in chunk:
            self.outer_node_events.append({"node": node, "offset_ms": self.offset_ms()})

    def record_inner_update(self, chunk: Any) -> None:
        if not isinstance(chunk, dict):
            return
        for node, update in chunk.items():
            if not isinstance(update, dict):
                update = {}
            event = {"node": node, "offset_ms": self.offset_ms()}
            if node == "generate_sql":
                sql = update.get("sql")
                if sql:
                    self.initial_sql = sql
                    self.last_sql = sql
                self.inner_node_events.append(event)
            elif node == "validate_sql":
                err = update.get("error")
                self.validation_events.append({
                    "error": err,
                    "sql_error_kind": update.get("sql_error_kind"),
                    "sql_error_stage": update.get("sql_error_stage"),
                    "offset_ms": event["offset_ms"],
                })
                if err:
                    self.pending_error = err
                    self.pending_error_stage = update.get("sql_error_stage") or "validate"
                else:
                    self.pending_error = None
                    self.pending_error_stage = None
                self.inner_node_events.append(event)
            elif node == "correct_sql":
                new_sql = update.get("sql")
                self.corrections.append({
                    "attempt": len(self.corrections) + 1,
                    "previous_sql": self.last_sql,
                    "corrected_sql": new_sql,
                    "trigger_error": self.pending_error,
                    "trigger_stage": self.pending_error_stage,
                    "offset_ms": event["offset_ms"],
                })
                if new_sql:
                    self.last_sql = new_sql
                self.inner_node_events.append(event)
            elif node == "execute_sql":
                result = update.get("sql_result")
                self.execution_events.append({
                    "error": update.get("error"),
                    "sql_error_kind": update.get("sql_error_kind"),
                    "sql_error_stage": update.get("sql_error_stage"),
                    "row_count": len(result) if isinstance(result, list) else None,
                    "offset_ms": event["offset_ms"],
                })
                if update.get("error"):
                    self.pending_error = update.get("error")
                    self.pending_error_stage = "execute"
                else:
                    self.pending_error = None
                    self.pending_error_stage = None
                self.inner_node_events.append(event)
            else:
                # 其它节点只记录时序，不保存可能很大的中间 state
                self.inner_node_events.append(event)

    def record_custom(self, chunk: Any) -> None:
        if not isinstance(chunk, dict):
            return
        event_type = chunk.get("type")
        if event_type == "bi_report":
            self.bi_report_summary = {
                "row_count": chunk.get("row_count"),
                "sql": chunk.get("sql"),
                "source_tables": chunk.get("source_tables"),
                "question": chunk.get("question"),
                "insight_summary": (chunk.get("insight") or {}).get("summary"),
                "chart_type": (chunk.get("chart_config") or {}).get("chart_type"),
            }
            self.custom_events.append({"type": "bi_report", "offset_ms": self.offset_ms()})
        elif event_type in {"query_rewritten", "intent_result", "error_response"}:
            compact = {"type": event_type, "offset_ms": self.offset_ms()}
            for key in ("original_query", "rewritten_query", "intent", "reason", "content", "session_id"):
                if key in chunk:
                    compact[key] = chunk[key]
            self.custom_events.append(jsonable(compact))


CURRENT_CAPTURE: contextvars.ContextVar[TurnCapture | None] = contextvars.ContextVar(
    "gold_v2_baseline_capture", default=None
)


class GlobalUsageCallback(AsyncCallbackHandler):
    """全局 LLM 调用采集器：通过 ContextVar 归属到当前测试用例。"""

    def __init__(self) -> None:
        self._starts: dict[str, float] = {}

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._starts[str(run_id)] = time.monotonic()

    @staticmethod
    def _usage_from_response(response) -> dict:
        input_tokens = output_tokens = total_tokens = cached_tokens = None
        model_name = None
        llm_output = getattr(response, "llm_output", None) or {}
        if isinstance(llm_output, dict):
            model_name = llm_output.get("model_name") or llm_output.get("model")
            token_usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
            if isinstance(token_usage, dict):
                input_tokens = token_usage.get("prompt_tokens", input_tokens)
                output_tokens = token_usage.get("completion_tokens", output_tokens)
                total_tokens = token_usage.get("total_tokens", total_tokens)
                details = token_usage.get("prompt_tokens_details") or {}
                if isinstance(details, dict):
                    cached_tokens = details.get("cached_tokens", cached_tokens)
                if cached_tokens is None:
                    cached_tokens = token_usage.get("prompt_cache_hit_tokens")
        generations = getattr(response, "generations", None) or []
        try:
            message = generations[0][0].message
        except Exception:
            message = None
        usage_metadata = getattr(message, "usage_metadata", None) or {}
        if isinstance(usage_metadata, dict) and usage_metadata:
            if usage_metadata.get("input_tokens") is not None:
                input_tokens = usage_metadata.get("input_tokens")
            if usage_metadata.get("output_tokens") is not None:
                output_tokens = usage_metadata.get("output_tokens")
            if usage_metadata.get("total_tokens") is not None:
                total_tokens = usage_metadata.get("total_tokens")
            details = usage_metadata.get("input_token_details") or {}
            if isinstance(details, dict):
                if cached_tokens is None:
                    cached_tokens = details.get("cache_read", details.get("cached_tokens"))
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        return {
            "model_name": model_name,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
        }

    async def on_llm_end(self, response, *, run_id, **kwargs):
        capture = CURRENT_CAPTURE.get()
        if capture is None:
            return
        duration_ms = round((time.monotonic() - self._starts.pop(str(run_id), time.monotonic())) * 1000, 2)
        usage = self._usage_from_response(response)
        capture.llm_calls.append({
            "status": "success",
            "duration_ms": duration_ms,
            **usage,
        })

    async def on_llm_error(self, error, *, run_id, **kwargs):
        capture = CURRENT_CAPTURE.get()
        if capture is None:
            return
        duration_ms = round((time.monotonic() - self._starts.pop(str(run_id), time.monotonic())) * 1000, 2)
        capture.llm_calls.append({
            "status": "error",
            "duration_ms": duration_ms,
            "error_type": type(error).__name__,
            "error": str(error)[:500],
        })


GLOBAL_USAGE_CALLBACK = GlobalUsageCallback()
_INSTRUMENTED = False


class OuterGraphProxy:
    """包装 Orchestrator Graph，行为不变，额外采集 values/updates/custom。"""

    def __init__(self, real_graph, capture: TurnCapture):
        self._real = real_graph
        self._capture = capture

    async def ainvoke(self, input, context=None, config=None, **kwargs):
        final_state = {}
        async for mode, chunk in self._real.astream(
            input=input, context=context, stream_mode=["custom", "values", "updates"], config=config
        ):
            if mode == "values":
                final_state = chunk
                self._capture.outer_final_state = chunk
            elif mode == "updates":
                self._capture.record_outer_update(chunk)
            elif mode == "custom":
                self._capture.record_custom(chunk)
        self._capture.outer_final_state = final_state
        return final_state


class InnerGraphProxy:
    """包装 Data-Agent Graph，行为不变，额外采集节点级 updates。"""

    def __init__(self, real_graph):
        self._real = real_graph

    def __getattr__(self, name):
        return getattr(self._real, name)

    async def astream(self, input=None, config=None, context=None, stream_mode=None, **kwargs):
        original_modes = stream_mode
        if isinstance(stream_mode, str):
            requested = [stream_mode]
        elif stream_mode is None:
            requested = []
        else:
            requested = list(stream_mode)
        internal_modes = list(dict.fromkeys(requested + ["updates"]))
        capture = CURRENT_CAPTURE.get()
        async for mode, chunk in self._real.astream(
            input=input, config=config, context=context, stream_mode=internal_modes, **kwargs
        ):
            if capture is not None:
                if mode == "updates":
                    capture.record_inner_update(chunk)
                elif mode == "values":
                    capture.inner_final_state = chunk
            if not requested or mode in requested:
                yield mode, chunk


def install_instrumentation() -> None:
    """运行期只读采集注入：仅包装调用，不改生产文件与业务行为。"""
    global _INSTRUMENTED
    if _INSTRUMENTED:
        return
    import app.core.llm as core_llm_pkg
    import app.core.llm.factory as factory_module

    original_get_llm = factory_module.get_llm

    def patched_get_llm(*args, **kwargs):
        model = original_get_llm(*args, **kwargs)
        try:
            return model.with_config(callbacks=[GLOBAL_USAGE_CALLBACK])
        except Exception:
            return model

    factory_module.get_llm = patched_get_llm
    core_llm_pkg.get_llm = patched_get_llm

    # 直接 import get_llm 的业务模块（如结果格式化服务）也补上回调包装
    for module_name in ("app.service.result_format_service", "app.service.meta_knowledge_service", "app.service.example_service"):
        try:
            module = importlib.import_module(module_name)
            if hasattr(module, "get_llm"):
                module.get_llm = patched_get_llm
        except Exception:
            pass

    # 包装 Data-Agent 子图引用，采集内部节点 updates（保留原图与所有节点）
    import app.agent.orchestrator.nodes.run_data_agent as run_data_agent_module

    if not isinstance(run_data_agent_module.data_agent_graph, InnerGraphProxy):
        run_data_agent_module.data_agent_graph = InnerGraphProxy(run_data_agent_module.data_agent_graph)
    _INSTRUMENTED = True


# ==================== 环境检查 ====================

async def _fetch_git_commit() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10
        )
        return proc.stdout.strip() or None
    except Exception:
        return None


def model_identity() -> dict:
    provider, model_key = LLMFactory.default_selection()
    _, spec = LLMFactory.resolve_model(provider, model_key)
    return {
        "provider": provider,
        "model_key": model_key,
        "model_id": spec.model_id,
        "display_name": spec.display_name,
        "temperature_policy": "生产节点各自配置：rewrite=0.0、intent=0.1、generate_sql=0.1(max_retries=0)、correct_sql=0.1、chart/insight/followup=0.0-0.2",
        "reasoning_mode": "非流式 chat completions（generate_sql/correct_sql 等）；未配置 reasoning_effort",
        "max_retries": "生产节点参数：默认 3；generate_sql 为 0",
    }


async def collect_environment(include_pings: bool = True) -> dict:
    env: dict[str, Any] = {"collected_at": now_iso(), "git_commit": await _fetch_git_commit()}
    env["model"] = model_identity()

    # DW
    try:
        async with dw_client_manager.session_factory() as session:
            version = (await session.execute(text("SELECT VERSION()"))).scalar()
            counts = {}
            for table in DW_TABLES:
                counts[table] = int((await session.execute(text(f"SELECT COUNT(*) FROM `{table}`"))).scalar())
            rng = (await session.execute(text(
                "SELECT MIN(pay_time), MAX(pay_time), COUNT(DISTINCT DATE_FORMAT(pay_time, '%Y-%m')) FROM fact_order"
            ))).first()
            env["dw"] = {
                "ok": True,
                "version": str(version),
                "row_counts": counts,
                "pay_time_min": str(rng[0]) if rng and rng[0] else None,
                "pay_time_max": str(rng[1]) if rng and rng[1] else None,
                "month_count": int(rng[2]) if rng and rng[2] is not None else None,
            }
    except Exception as exc:
        env["dw"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # Meta
    try:
        async with meta_client_manager.session_factory() as session:
            metric_rows = (await session.execute(text(
                "SELECT metric_key, name, version, status, updated_at FROM metric_info "
                "WHERE metric_key IN ('sales_amount','order_count') ORDER BY metric_key"
            ))).mappings().all()
            metrics = [
                {
                    "metric_key": row["metric_key"], "name": row["name"], "version": row["version"],
                    "status": row["status"], "updated_at": str(row["updated_at"]),
                }
                for row in metric_rows
            ]
            golden_count = int((await session.execute(text("SELECT COUNT(*) FROM golden_sql"))).scalar())
            env["meta"] = {"ok": True, "metrics": metrics, "golden_sql_count": golden_count}
    except Exception as exc:
        env["meta"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # Qdrant
    try:
        client = qdrant_client_manager.client
        collections = await client.get_collections()
        names = [c.name for c in collections.collections]
        counts_q = {}
        for name in QDRANT_TARGET_COLLECTIONS:
            if name in names:
                info = await client.get_collection(name)
                counts_q[name] = int(info.points_count or 0)
            else:
                counts_q[name] = None
        env["qdrant"] = {"ok": True, "collections": names, "target_counts": counts_q}
    except Exception as exc:
        env["qdrant"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ES
    try:
        es = es_client_manager.client
        index_name = app_config.es.index_name
        exists = bool(await es.indices.exists(index=index_name))
        count = None
        if exists:
            resp = await es.count(index=index_name)
            count = int(resp.get("count")) if isinstance(resp, dict) else None
        env["es"] = {"ok": True, "index_name": index_name, "index_exists": exists, "document_count": count}
    except Exception as exc:
        env["es"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # Embedding / LLM 连通性（轻量探测，不计入用例 Token 统计）
    env["connectivity"] = {"llm": None, "embedding": None}
    if include_pings:
        try:
            provider = env["model"]["provider"]
            model_key = env["model"]["model_key"]
            llm = LLMFactory.create(provider=provider, model_tier=model_key, temperature=0.0, streaming=False, max_retries=1)
            await asyncio.wait_for(llm.ainvoke("只回复 OK"), timeout=45)
            env["connectivity"]["llm"] = {"ok": True}
        except Exception as exc:
            env["connectivity"]["llm"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            await asyncio.wait_for(embedding_client_manager.client.aembed_documents(["ping"]), timeout=45)
            env["connectivity"]["embedding"] = {"ok": True}
        except Exception as exc:
            env["connectivity"]["embedding"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    env["pollution_check"] = {
        "golden_sql_count": (env.get("meta") or {}).get("golden_sql_count"),
        "qdrant_sql_examples_points": ((env.get("qdrant") or {}).get("target_counts") or {}).get("data_agent_sql_examples"),
        "clean": bool(
            (env.get("meta") or {}).get("golden_sql_count") == 0
            and ((env.get("qdrant") or {}).get("target_counts") or {}).get("data_agent_sql_examples") == 0
        ),
    }
    return env


def consistency_key(env: dict) -> dict:
    return {
        "git_commit": env.get("git_commit"),
        "model": {
            "provider": (env.get("model") or {}).get("provider"),
            "model_key": (env.get("model") or {}).get("model_key"),
            "model_id": (env.get("model") or {}).get("model_id"),
        },
        "dw": {
            "row_counts": (env.get("dw") or {}).get("row_counts"),
            "pay_time_min": (env.get("dw") or {}).get("pay_time_min"),
            "pay_time_max": (env.get("dw") or {}).get("pay_time_max"),
        },
        "metrics": (env.get("meta") or {}).get("metrics"),
    }


# ==================== 并发 / 结果存储 ====================

class AdaptiveLimiter:
    def __init__(self, limit: int, stats: dict):
        self.limit = max(1, int(limit))
        self.initial_limit = self.limit
        self.current = 0
        self.stats = stats
        self._cond = asyncio.Condition()

    async def acquire(self):
        async with self._cond:
            while self.current >= self.limit:
                await self._cond.wait()
            self.current += 1
            self.stats["max_active"] = max(self.stats.get("max_active", 0), self.current)

    async def release(self):
        async with self._cond:
            self.current -= 1
            self._cond.notify_all()

    async def reduce(self, reason: str):
        async with self._cond:
            old = self.limit
            if self.limit > 1:
                self.limit -= 1
                self.stats.setdefault("degradations", []).append({
                    "at": now_iso(), "from": old, "to": self.limit, "reason": reason,
                })
            self._cond.notify_all()


class ResultStore:
    def __init__(self, jsonl_path: Path):
        self.jsonl_path = jsonl_path
        self._lock = asyncio.Lock()

    def load_existing(self) -> list[dict]:
        if not self.jsonl_path.exists():
            return []
        records = []
        for line in self.jsonl_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

    async def append(self, record: dict) -> None:
        line = json.dumps(jsonable(record), ensure_ascii=False)
        async with self._lock:
            def _write():
                with self.jsonl_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            await asyncio.to_thread(_write)


# ==================== 单轮执行 ====================

def _is_rate_limit_error(exc: Exception) -> bool:
    text_value = f"{type(exc).__name__} {exc}".lower()
    return "429" in text_value or "rate limit" in text_value or "too many requests" in text_value


def _is_infra_error(exc: Exception) -> bool:
    text_value = f"{type(exc).__name__} {exc}".lower()
    keywords = (
        "429", "rate limit", "too many requests", "timeout", "timed out", "timeouterror",
        "connection", "apiconnection", "apitimeout", "service unavailable", "503", "502",
        "overloaded", "internal server error", "authentication", "unauthorized", "401",
    )
    return any(k in text_value for k in keywords)


def _build_turn_summary(capture: TurnCapture, exc: Exception | None, elapsed_ms: float) -> dict:
    summary: dict[str, Any] = {
        "query": capture.query,
        "latency_ms": round(elapsed_ms, 2),
        "exception": None,
        "rewritten_question": None,
        "detected_intent": None,
        "initial_sql": capture.initial_sql,
        "final_sql": None,
        "sql_validation_status": "NOT_GENERATED",
        "sql_correction_history": capture.corrections,
        "sql_validation_events": capture.validation_events,
        "sql_execution_events": capture.execution_events,
        "execution_status": "AGENT_FAILED",
        "database_error": None,
        "error_response": None,
        "actual_result": None,
        "actual_row_count": None,
        "final_answer": None,
        "final_answer_detail": {},
        "recalled_tables": [],
        "recalled_columns": [],
        "recalled_enum_values": [],
        "recalled_metrics": [],
        "metric_infos": [],
        "recalled_golden_sql_ids": [],
        "resolved_join_paths": [],
        "node_events": capture.inner_node_events,
        "outer_node_events": capture.outer_node_events,
        "custom_events": capture.custom_events,
        "llm_calls": capture.llm_calls,
    }
    if exc is not None:
        summary["exception"] = f"{type(exc).__name__}: {exc}"
        summary["execution_status"] = "INFRASTRUCTURE_ERROR" if _is_infra_error(exc) else "AGENT_FAILED"
        return summary

    outer = capture.outer_final_state or {}
    inner = outer.get("agent_result") or capture.inner_final_state or {}
    if not isinstance(inner, dict):
        inner = {}
    summary["rewritten_question"] = outer.get("rewritten_query")
    summary["detected_intent"] = outer.get("intent")
    summary["inner_state_keys"] = sorted(list(inner.keys()))

    # 召回结果
    table_infos = inner.get("table_infos") or []
    summary["recalled_tables"] = sorted({
        t.get("name") for t in table_infos if isinstance(t, dict) and t.get("name")
    })
    columns = []
    for col in inner.get("retrieved_columns") or []:
        if isinstance(col, dict):
            columns.append({
                "table": col.get("table_name") or "",
                "column": col.get("column_name") or col.get("name") or "",
                "score": round(float(col.get("score", 0.0)), 4) if col.get("score") is not None else None,
            })
    summary["recalled_columns"] = columns
    enum_values = []
    for val in inner.get("retrieved_values") or []:
        if isinstance(val, dict):
            enum_values.append({
                "table": val.get("table_name"), "column": val.get("column_name"),
                "value": val.get("value"), "matched_text": val.get("matched_text"),
            })
    summary["recalled_enum_values"] = enum_values
    metrics = []
    for metric in inner.get("retrieved_metrics") or []:
        if isinstance(metric, dict):
            metrics.append({
                "name": metric.get("name"), "metric_key": metric.get("metric_key"),
                "score": round(float(metric.get("score", 0.0)), 4) if metric.get("score") is not None else None,
            })
    summary["recalled_metrics"] = metrics
    summary["metric_infos"] = [
        {"name": m.get("name"), "metric_key": m.get("metric_key"), "formula": m.get("formula")}
        for m in (inner.get("metric_infos") or []) if isinstance(m, dict)
    ]
    summary["recalled_golden_sql_ids"] = [
        e.get("id") for e in (inner.get("retrieved_examples") or []) if isinstance(e, dict)
    ]
    relations = []
    for rel in inner.get("table_relations") or []:
        if isinstance(rel, dict):
            relations.append({
                "source_table": rel.get("source_table"), "source_column": rel.get("source_column"),
                "target_table": rel.get("target_table"), "target_column": rel.get("target_column"),
                "operator": rel.get("operator"),
            })
    summary["resolved_join_paths"] = relations

    # SQL 与执行结果
    final_sql = inner.get("sql") or capture.last_sql
    summary["final_sql"] = final_sql
    error = inner.get("error")
    error_stage = inner.get("sql_error_stage")
    summary["database_error"] = error
    summary["error_response"] = inner.get("error_response")
    sql_result = inner.get("sql_result")
    summary["actual_result"] = jsonable(sql_result) if isinstance(sql_result, list) else sql_result
    summary["actual_row_count"] = len(sql_result) if isinstance(sql_result, list) else None

    if not final_sql:
        summary["sql_validation_status"] = "NOT_GENERATED"
    elif error and error_stage == "validate":
        summary["sql_validation_status"] = "FAILED"
    else:
        summary["sql_validation_status"] = "PASSED"

    intent = summary["detected_intent"]
    if intent and intent != "query_database":
        summary["execution_status"] = "AGENT_FAILED"
    elif not final_sql:
        summary["execution_status"] = "SQL_GENERATION_FAILED"
    elif error:
        if error_stage == "validate":
            summary["execution_status"] = "SQL_VALIDATION_FAILED"
        elif error_stage == "execute":
            summary["execution_status"] = "SQL_EXECUTION_FAILED"
        else:
            summary["execution_status"] = "AGENT_FAILED"
    elif isinstance(sql_result, list):
        summary["execution_status"] = "EXECUTED"
    else:
        summary["execution_status"] = "AGENT_FAILED"

    insight = inner.get("insight") or {}
    chart_config = inner.get("chart_config") or {}
    summary["final_answer"] = (
        summary["error_response"]
        or (insight.get("summary") if isinstance(insight, dict) else None)
        or (f"查询完成，返回 {len(sql_result)} 行" if isinstance(sql_result, list) else None)
    )
    summary["final_answer_detail"] = {
        "insight_source": insight.get("source") if isinstance(insight, dict) else None,
        "chart_type": chart_config.get("chart_type") if isinstance(chart_config, dict) else None,
        "report_row_count": (capture.bi_report_summary or {}).get("row_count"),
        "report_chart_type": (capture.bi_report_summary or {}).get("chart_type"),
    }
    return summary


async def execute_turn(
    case: dict, query: str, session_id: str, turn_index: int, timeout_seconds: float
) -> tuple[TurnCapture, Exception | None, float]:
    capture = TurnCapture(case_id=case["case_id"], turn_index=turn_index, query=query, session_id=session_id)
    capture_token = CURRENT_CAPTURE.set(capture)
    request_token = request_id_ctx_var.set(f"goldv2-{case['case_id']}-t{turn_index}-{uuid.uuid4().hex[:8]}")
    started = time.perf_counter()
    exc: Exception | None = None
    try:
        async with dw_client_manager.session_factory() as dw_session, \
                meta_client_manager.session_factory() as meta_session:
            service = build_chat_service(meta_session, dw_session)
            service.graph = OuterGraphProxy(service.graph, capture)
            try:
                await asyncio.wait_for(service.run_once(query, session_id=session_id), timeout=timeout_seconds)
            except Exception as error:
                exc = error
    except Exception as error:
        exc = error
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        CURRENT_CAPTURE.reset(capture_token)
        request_id_ctx_var.reset(request_token)
    return capture, exc, elapsed_ms


async def execute_turn_with_infra_retry(
    case: dict, query: str, session_id: str, turn_index: int,
    timeout_seconds: float, max_infra_retries: int, limiter: AdaptiveLimiter, stats: dict,
) -> dict:
    retries: list[dict] = []
    all_calls: list[dict] = []
    attempt = 0
    while True:
        capture, exc, elapsed_ms = await execute_turn(case, query, session_id, turn_index, timeout_seconds)
        all_calls.extend(capture.llm_calls)
        if exc is not None and _is_rate_limit_error(exc):
            stats["rate_limit_429_count"] = stats.get("rate_limit_429_count", 0) + 1
            await limiter.reduce(f"{case['case_id']} 触发 429/限流")
        if exc is not None and _is_infra_error(exc) and attempt < max_infra_retries:
            delay = 2.0 ** (attempt + 1)
            retries.append({
                "attempt": attempt + 1, "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                "backoff_seconds": delay, "at": now_iso(),
            })
            stats["infra_retry_count"] = stats.get("infra_retry_count", 0) + 1
            await asyncio.sleep(delay)
            attempt += 1
            continue
        summary = _build_turn_summary(capture, exc, elapsed_ms)
        summary["llm_calls"] = all_calls
        summary["infra_retries"] = retries
        return summary


# ==================== 单条用例执行 ====================

def _safe_divide(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _extract_sql_tables(sql: str | None) -> list[str]:
    if not sql:
        return []
    names = re.findall(r"\b(?:from|join)\s+`?([A-Za-z_][\w$]*)`?", sql, flags=re.IGNORECASE)
    result = []
    for name in names:
        key = name.lower()
        if key in DW_TABLES and key not in result:
            result.append(key)
    return sorted(result)


def _compute_schema_metrics(inner_turn: dict, case: dict) -> dict:
    expected = set(case["expected_tables"])
    recalled = set(inner_turn.get("recalled_tables") or [])
    sql_tables = set(_extract_sql_tables(inner_turn.get("final_sql")))
    table_recall = round(len(expected & recalled) / len(expected), 4) if expected else None
    sql_table_recall = round(len(expected & sql_tables) / len(expected), 4) if expected else None

    resolved_pairs = set()
    for rel in inner_turn.get("resolved_join_paths") or []:
        if rel.get("source_table") and rel.get("target_table"):
            resolved_pairs.add(tuple(sorted([rel["source_table"], rel["target_table"]])))
    expected_pairs = {tuple(pair) for pair in case.get("expected_join_pairs") or []}
    join_path_recall = (
        round(len(expected_pairs & resolved_pairs) / len(expected_pairs), 4)
        if expected_pairs else None
    )
    return {
        "expected_tables": sorted(expected),
        "expected_join_pairs": [list(p) for p in sorted(expected_pairs)],
        "sql_tables": sorted(sql_tables),
        "sql_missing_expected_tables": sorted(expected - sql_tables),
        "sql_extra_tables": sorted(sql_tables - expected),
        "schema_linking_recall": table_recall,
        "sql_table_recall": sql_table_recall,
        "column_recall": None,
        "column_recall_note": "阶段一候选 CSV 未定义 expected_columns（关键字段），基线阶段不计算字段召回率。",
        "join_path_recall": join_path_recall,
        "resolved_join_pairs": [list(p) for p in sorted(resolved_pairs)],
        "join_accuracy": None,
        "join_accuracy_status": "NOT_EVALUATED",
        "join_accuracy_note": "无正式金标 SQL 与业务审核，不对 JOIN Accuracy 自动判分。",
    }


def _failure_attribution(execution_status: str, top_turn: dict, schema_metrics: dict) -> tuple[str | None, list[str]]:
    secondary: list[str] = []
    if execution_status == "EXECUTED":
        primary = None
    elif execution_status == "SQL_GENERATION_FAILED":
        primary = "SQL_GENERATION_ERROR"
    elif execution_status == "SQL_VALIDATION_FAILED":
        primary = "SQL_VALIDATION_ERROR"
    elif execution_status == "SQL_EXECUTION_FAILED":
        primary = "DATABASE_ERROR"
    elif execution_status == "INFRASTRUCTURE_ERROR":
        primary = "INFRASTRUCTURE_ERROR"
    elif execution_status == "AGENT_FAILED":
        if top_turn.get("detected_intent") and top_turn["detected_intent"] != "query_database":
            primary = "INTENT_ERROR"
        else:
            primary = "UNKNOWN"
    elif execution_status == "BLOCKED_BY_PREVIOUS_TURN":
        primary = "UNKNOWN"
        secondary.append("BLOCKED_BY_PREVIOUS_TURN")
    else:
        primary = "UNKNOWN"

    if execution_status != "EXECUTED":
        if schema_metrics.get("schema_linking_recall") is not None and schema_metrics["schema_linking_recall"] < 1:
            secondary.append("SCHEMA_RECALL_ERROR")
        if schema_metrics.get("join_path_recall") is not None and schema_metrics["join_path_recall"] < 1:
            secondary.append("JOIN_ERROR")
    return primary, secondary


async def run_case(case: dict, run_id: str, limiter: AdaptiveLimiter, stats: dict,
                   turn_timeout: float, max_infra_retries: int, model_info: dict) -> dict:
    queued_at = time.perf_counter()
    await limiter.acquire()
    queue_latency_ms = round((time.perf_counter() - queued_at) * 1000, 2)
    started_at = now_iso()
    case_started = time.perf_counter()
    session_id = f"goldv2-{run_id}-{case['case_id']}-{uuid.uuid4().hex[:10]}"

    turns = case["turns"]
    turn_summaries: list[dict] = []
    try:
        turn1 = await execute_turn_with_infra_retry(
            case, turns[0], session_id, 1, turn_timeout, max_infra_retries, limiter, stats
        )
        turn_summaries.append(turn1)

        blocked = len(turns) > 1 and turn1.get("execution_status") != "EXECUTED"
        if len(turns) > 1 and not blocked:
            turn2 = await execute_turn_with_infra_retry(
                case, turns[1], session_id, 2, turn_timeout, max_infra_retries, limiter, stats
            )
            turn_summaries.append(turn2)
    finally:
        await limiter.release()
    finished_at = now_iso()
    total_latency_ms = round((time.perf_counter() - case_started) * 1000, 2)

    # 组装多轮字段
    if len(turns) > 1:
        top_turn = turn_summaries[1] if len(turn_summaries) > 1 else {
            "execution_status": "BLOCKED_BY_PREVIOUS_TURN",
            "query": turns[1],
            "initial_sql": None, "final_sql": None, "sql_validation_status": "NOT_GENERATED",
            "sql_correction_history": [], "actual_result": None, "actual_row_count": None,
            "rewritten_question": None, "detected_intent": None, "database_error": None,
            "error_response": None, "final_answer": None, "final_answer_detail": {},
            "recalled_tables": [], "recalled_columns": [], "recalled_enum_values": [],
            "recalled_metrics": [], "metric_infos": [], "recalled_golden_sql_ids": [],
            "resolved_join_paths": [], "node_events": [], "custom_events": [],
            "llm_calls": [], "infra_retries": [],
        }
        execution_status = (
            "BLOCKED_BY_PREVIOUS_TURN"
            if len(turn_summaries) == 1
            else turn_summaries[1]["execution_status"]
        )
        conversation_turn_count = len(turn_summaries)
        first_turn = turn_summaries[0]
        followup = turn_summaries[1] if len(turn_summaries) > 1 else None
        conversation_history = []
        for idx, ts in enumerate(turn_summaries, start=1):
            conversation_history.append({"turn": idx, "role": "user", "content": ts["query"]})
            conversation_history.append({
                "turn": idx, "role": "assistant",
                "content": ts.get("final_answer"),
                "sql": ts.get("final_sql"),
                "row_count": ts.get("actual_row_count"),
                "execution_status": ts.get("execution_status"),
            })
        if len(turn_summaries) == 1:
            conversation_history.append({
                "turn": 2, "role": "assistant",
                "content": "未执行第二轮：第一轮执行状态为 " + str(first_turn.get("execution_status")),
                "execution_status": "BLOCKED_BY_PREVIOUS_TURN",
            })
    else:
        top_turn = turn_summaries[0]
        execution_status = top_turn["execution_status"]
        conversation_turn_count = 1
        first_turn = None
        followup = None
        conversation_history = [
            {"turn": 1, "role": "user", "content": turns[0]},
            {
                "turn": 1, "role": "assistant", "content": top_turn.get("final_answer"),
                "sql": top_turn.get("final_sql"), "row_count": top_turn.get("actual_row_count"),
                "execution_status": top_turn.get("execution_status"),
            },
        ]

    schema_metrics = _compute_schema_metrics(top_turn, case)
    primary_failure, secondary = _failure_attribution(execution_status, top_turn, schema_metrics)

    all_calls = [call for ts in turn_summaries for call in (ts.get("llm_calls") or [])]
    all_retries = [r for ts in turn_summaries for r in (ts.get("infra_retries") or [])]
    total_tokens = _sum_optional([c.get("total_tokens") for c in all_calls])
    input_tokens = _sum_optional([c.get("input_tokens") for c in all_calls])
    output_tokens = _sum_optional([c.get("output_tokens") for c in all_calls])
    cached_tokens = _sum_optional([c.get("cached_tokens") for c in all_calls])

    failure_reason = ""
    if execution_status != "EXECUTED":
        failure_reason = str(top_turn.get("database_error") or top_turn.get("error_response") or top_turn.get("exception") or "")
    if execution_status == "BLOCKED_BY_PREVIOUS_TURN":
        failure_reason = f"第一轮执行状态={first_turn.get('execution_status')}；第二轮未执行"
        if first_turn and (first_turn.get("database_error") or first_turn.get("error_response") or first_turn.get("exception")):
            failure_reason += f"；第一轮错误：{first_turn.get('exception') or first_turn.get('database_error') or first_turn.get('error_response')}"

    node_update_timeline = []
    for idx, ts in enumerate(turn_summaries, start=1):
        node_update_timeline.append({
            "turn": idx,
            "inner_nodes": ts.get("node_events") or [],
            "outer_nodes": ts.get("outer_node_events") or [],
        })

    record = {
        "case_id": case["case_id"],
        "question": case["question"],
        "category": case["category"],
        "difficulty": case["difficulty"],
        "business_review_required": case["business_review_required"],
        "business_correctness_status": (
            "REVIEW_REQUIRED" if case["business_review_required"] else "NOT_EVALUATED"
        ),
        "model_provider": model_info["provider"],
        "model_key": model_info["model_key"],
        "model_id": model_info["model_id"],
        "model_display_name": model_info["display_name"],
        "temperature_policy": model_info.get("temperature_policy"),
        "reasoning_mode": model_info.get("reasoning_mode"),
        "max_retries": model_info.get("max_retries"),
        "session_id": session_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "queue_latency_ms": queue_latency_ms,
        "total_latency_ms": total_latency_ms,
        "end_to_end_latency_ms": round(queue_latency_ms + total_latency_ms, 2),
        "expected_tables": case["expected_tables"],
        "expected_join_pairs": case["expected_join_pairs"],
        "expected_sql_capabilities": case["capabilities"],
        "original_question": turns[-1],
        "rewritten_question": top_turn.get("rewritten_question"),
        "detected_intent": top_turn.get("detected_intent"),
        "recalled_tables": top_turn.get("recalled_tables") or [],
        "recalled_columns": top_turn.get("recalled_columns") or [],
        "recalled_enum_values": top_turn.get("recalled_enum_values") or [],
        "recalled_metrics": top_turn.get("recalled_metrics") or [],
        "metric_infos": top_turn.get("metric_infos") or [],
        "recalled_golden_sql_ids": top_turn.get("recalled_golden_sql_ids") or [],
        "resolved_join_paths": top_turn.get("resolved_join_paths") or [],
        "schema_linking_recall": schema_metrics["schema_linking_recall"],
        "sql_table_recall": schema_metrics["sql_table_recall"],
        "schema_linking_details": schema_metrics,
        "initial_sql": top_turn.get("initial_sql"),
        "final_sql": top_turn.get("final_sql"),
        "sql_validation_status": top_turn.get("sql_validation_status"),
        "sql_correction_count": len(top_turn.get("sql_correction_history") or []),
        "sql_correction_history": top_turn.get("sql_correction_history") or [],
        "sql_validation_events": top_turn.get("sql_validation_events") or [],
        "sql_execution_events": top_turn.get("sql_execution_events") or [],
        "execution_status": execution_status,
        "database_error": top_turn.get("database_error"),
        "error_response": top_turn.get("error_response"),
        "actual_result": top_turn.get("actual_result"),
        "actual_row_count": top_turn.get("actual_row_count"),
        "final_answer": top_turn.get("final_answer"),
        "final_answer_detail": top_turn.get("final_answer_detail") or {},
        "node_latency_ms": None,
        "node_timing_note": "未可靠采集节点级耗时：LangGraph updates 事件在节点完成时到达，且并行召回节点无法区分独立耗时；已记录 node_update_timeline 的相对时间偏移。",
        "node_update_timeline": node_update_timeline,
        "llm_call_count": len(all_calls),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_tokens": cached_tokens,
        "total_tokens": total_tokens,
        "estimated_cost": None,
        "cost_note": "项目未配置模型价格表，实际成本无法可靠估算，按要求填 NULL。",
        "llm_calls": all_calls,
        "conversation_turn_count": conversation_turn_count,
        "conversation_history": conversation_history,
        "first_turn_actual_sql": first_turn.get("final_sql") if first_turn else None,
        "first_turn_actual_result": first_turn.get("actual_result") if first_turn else None,
        "first_turn_execution_status": first_turn.get("execution_status") if first_turn else None,
        "first_turn_rewritten_question": first_turn.get("rewritten_question") if first_turn else None,
        "followup_rewritten_question": followup.get("rewritten_question") if followup else None,
        "followup_actual_sql": followup.get("final_sql") if followup else None,
        "followup_actual_result": followup.get("actual_result") if followup else None,
        "failure_primary": primary_failure,
        "failure_secondary": secondary,
        "failure_reason": failure_reason,
        "infra_retries": all_retries,
        "turn_summaries": [
            {
                "turn": idx, "query": ts.get("query"), "execution_status": ts.get("execution_status"),
                "rewritten_question": ts.get("rewritten_question"), "detected_intent": ts.get("detected_intent"),
                "final_sql": ts.get("final_sql"), "initial_sql": ts.get("initial_sql"),
                "actual_row_count": ts.get("actual_row_count"), "database_error": ts.get("database_error"),
                "exception": ts.get("exception"), "latency_ms": ts.get("latency_ms"),
            }
            for idx, ts in enumerate(turn_summaries, start=1)
        ],
        "run_id": run_id,
        "review_notes": (
            "业务口径存在歧义，需人工观察/复核，不自动判分。" if case["business_review_required"] else ""
        ),
    }
    return record


# ==================== CSV / 报告生成 ====================

REVIEW_COLUMNS = [
    ("用例编号", "case_id"),
    ("用户问题", "question"),
    ("多轮对话过程", "conversation_history"),
    ("测试类别", "category"),
    ("难度等级", "difficulty"),
    ("改写后问题", "rewritten_question"),
    ("识别意图", "detected_intent"),
    ("实际召回数据表", "recalled_tables"),
    ("实际召回字段", "recalled_columns"),
    ("JOIN 路径", "resolved_join_paths"),
    ("初始 SQL", "initial_sql"),
    ("最终 SQL", "final_sql"),
    ("实际查询结果", "actual_result"),
    ("结果行数", "actual_row_count"),
    ("执行状态", "execution_status"),
    ("业务正确性审核状态", "business_correctness_status"),
    ("SQL 纠错次数", "sql_correction_count"),
    ("模型调用次数", "llm_call_count"),
    ("排队耗时(ms)", "queue_latency_ms"),
    ("执行耗时(ms)", "total_latency_ms"),
    ("Token 消耗", "total_tokens"),
    ("失败原因", "failure_reason"),
    ("审核备注", "review_notes"),
    ("业务审核标记", "business_review_required"),
    ("主要失败归因", "failure_primary"),
]


def _format_cell(field: str, value: Any) -> str:
    if value is None:
        return ""
    if field == "conversation_history":
        if isinstance(value, list):
            parts = []
            for turn in value:
                if not isinstance(turn, dict):
                    continue
                role = "用户" if turn.get("role") == "user" else "助手"
                content = str(turn.get("content") or "")
                parts.append(f"T{turn.get('turn', '')} {role}: {content}")
            return " | ".join(parts)
        return str(value)
    if field == "recalled_tables":
        return "、".join(str(v) for v in value) if isinstance(value, list) else str(value)
    if field == "recalled_columns":
        if isinstance(value, list):
            return "、".join(f"{c.get('table')}.{c.get('column')}" for c in value if isinstance(c, dict))
        return str(value)
    if field == "resolved_join_paths":
        if isinstance(value, list):
            parts = []
            for r in value:
                if isinstance(r, dict):
                    parts.append(
                        f"{r.get('source_table')}.{r.get('source_column')}={r.get('target_table')}.{r.get('target_column')}"
                    )
            return "；".join(parts)
        return str(value)
    if field in {"actual_result", "first_turn_actual_result", "followup_actual_result"}:
        return json.dumps(jsonable(value), ensure_ascii=False)
    if field == "business_review_required":
        return "是" if value else "否"
    if isinstance(value, (list, dict)):
        return json.dumps(jsonable(value), ensure_ascii=False)
    return str(value)


def write_review_csv(records: list[dict], case_order: list[str], path: Path) -> None:
    by_id = {r["case_id"]: r for r in records}
    ordered = [by_id[cid] for cid in case_order if cid in by_id]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, quoting=csv.QUOTE_ALL)
        writer.writerow([zh for zh, _ in REVIEW_COLUMNS])
        for record in ordered:
            writer.writerow([_format_cell(field, record.get(field)) for _, field in REVIEW_COLUMNS])


def _group_stats(records: list[dict], key: str) -> list[tuple[str, dict]]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record.get(key) or "未知", []).append(record)
    result = []
    for name, items in groups.items():
        executed = sum(1 for r in items if r.get("execution_status") == "EXECUTED")
        latencies = [r["total_latency_ms"] for r in items if isinstance(r.get("total_latency_ms"), (int, float))]
        result.append((name, {
            "total": len(items),
            "attempted": len(items),
            "executed": executed,
            "execution_rate_pct": _pct(executed, len(items)),
            "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
            "avg_tokens": (
                round(statistics.mean([r["total_tokens"] for r in items if r.get("total_tokens") is not None]), 2)
                if any(r.get("total_tokens") is not None for r in items) else None
            ),
        }))
    return result


def generate_report(records: list[dict], cases: list[dict], run_meta: dict, run_dir: Path) -> str:
    case_order = [c["case_id"] for c in cases]
    by_id = {r["case_id"]: r for r in records}
    ordered = [by_id[cid] for cid in case_order if cid in by_id]
    total_planned = len(cases)
    attempted = len(ordered)
    status_counts = Counter(r.get("execution_status") for r in ordered)
    executed = sum(1 for r in ordered if r.get("execution_status") == "EXECUTED")
    sql_generated = sum(1 for r in ordered if r.get("final_sql"))
    validation_passed = sum(1 for r in ordered if r.get("sql_validation_status") == "PASSED")
    first_exec_success = sum(
        1 for r in ordered
        if r.get("execution_status") == "EXECUTED" and (r.get("sql_correction_count") or 0) == 0
    )
    corrected_cases = [r for r in ordered if (r.get("sql_correction_count") or 0) > 0]
    correction_total = sum((r.get("sql_correction_count") or 0) for r in ordered)
    correction_success = sum(1 for r in corrected_cases if r.get("execution_status") == "EXECUTED")
    agent_failed = status_counts.get("AGENT_FAILED", 0)
    infra_failed = status_counts.get("INFRASTRUCTURE_ERROR", 0)
    blocked = status_counts.get("BLOCKED_BY_PREVIOUS_TURN", 0)

    env = run_meta.get("environment", {})
    dw = env.get("dw", {})
    meta = env.get("meta", {})
    qdrant = env.get("qdrant", {})
    es = env.get("es", {})
    model = env.get("model", {})
    pollution = env.get("pollution_check", {})

    lines: list[str] = []
    lines.append("# Data-Agent Text-to-SQL V2.0 真实端到端 Baseline 评测报告")
    lines.append("")
    lines.append(f"- Run ID：`{run_meta.get('run_id')}`")
    lines.append(f"- 生成时间：{now_iso()}")
    lines.append(f"- 性质：**Baseline Run（未经针对性优化的真实调用尝试）；正式 V2.0 金标 SQL/标准结果尚未建立，本轮不输出 Execution Accuracy。**")
    lines.append(f"- 模型：`{model.get('provider')}/{model.get('model_key')}`（API Model ID：`{model.get('model_id')}`，{model.get('display_name')}）")
    lines.append("")

    lines.append("## 1. 测试环境及模型配置")
    lines.append("")
    lines.append("| 项目 | 检查结果 |")
    lines.append("| --- | --- |")
    lines.append(f"| Git Commit | `{env.get('git_commit')}` |")
    lines.append(f"| DW MySQL | {'OK' if dw.get('ok') else 'FAILED'}；version={dw.get('version')} |")
    lines.append(f"| DW 行数 | {json.dumps(dw.get('row_counts'), ensure_ascii=False)} |")
    lines.append(f"| pay_time 范围 | {dw.get('pay_time_min')} 至 {dw.get('pay_time_max')}（{dw.get('month_count')} 个自然月） |")
    lines.append(f"| Meta 指标版本 | {json.dumps(meta.get('metrics'), ensure_ascii=False)} |")
    lines.append(f"| Meta golden_sql 记录数 | {meta.get('golden_sql_count')} |")
    lines.append(f"| Qdrant 目标集合点数 | {json.dumps(qdrant.get('target_counts'), ensure_ascii=False)} |")
    lines.append(f"| ES 索引 | {es.get('index_name')}，exists={es.get('index_exists')}，docs={es.get('document_count')} |")
    conn = env.get("connectivity", {})
    lines.append(f"| LLM API 连通性探测 | {json.dumps(conn.get('llm'), ensure_ascii=False)} |")
    lines.append(f"| Embedding 连通性探测 | {json.dumps(conn.get('embedding'), ensure_ascii=False)} |")
    lines.append(f"| 污染检查（V2 数据未入库） | {json.dumps(pollution, ensure_ascii=False)} |")
    lines.append(f"| 模型 Provider / Model Key / API Model ID | {model.get('provider')} / {model.get('model_key')} / {model.get('model_id')} |")
    lines.append(f"| Temperature 策略 | {model.get('temperature_policy')} |")
    lines.append(f"| 推理模式 | {model.get('reasoning_mode')} |")
    lines.append(f"| 最大重试次数 | {model.get('max_retries')} |")
    lines.append("")

    lines.append("## 2. 测试执行概览")
    lines.append("")
    lines.append(f"- 计划测试用例：{total_planned} 条（18 条单轮 + 2 条双轮，正常共 22 次用户级工作流调用）")
    lines.append(f"- 已记录/已尝试用例：{attempted} 条")
    user_calls = sum((r.get("conversation_turn_count") or 0) for r in ordered)
    lines.append(f"- 实际用户级工作流调用次数：{user_calls}（正常目标 22 次 = 18 单轮 + 2 双轮×2）")
    lines.append(f"- 执行状态分布：{json.dumps(dict(status_counts), ensure_ascii=False)}")
    lines.append(f"- 配置并发数：{run_meta.get('configured_concurrency')}；实际最大并发数：{run_meta.get('runtime_stats', {}).get('max_active')}")
    lines.append("")
    lines.append("| 指标 | 分子 | 分母 | 比率 | 分母说明 |")
    lines.append("| --- | ---: | ---: | ---: | --- |")
    lines.append(f"| SQL 生成成功率 | {sql_generated} | {attempted} | {_pct(sql_generated, attempted)}% | 已尝试用例数 |")
    lines.append(f"| SQL 校验通过率 | {validation_passed} | {sql_generated} | {_pct(validation_passed, sql_generated)}% | 已生成最终 SQL 的用例数 |")
    lines.append(f"| SQL 首次执行成功率 | {first_exec_success} | {sql_generated} | {_pct(first_exec_success, sql_generated)}% | 已生成最终 SQL 的用例数（无纠错且 EXECUTED） |")
    lines.append(f"| SQL 最终执行成功率 | {executed} | {attempted} | {_pct(executed, attempted)}% | 已尝试用例数 |")
    lines.append(f"| SQL 自动纠错成功率 | {correction_success} | {len(corrected_cases)} | {_pct(correction_success, len(corrected_cases))}% | 发生纠错的用例数 |")
    lines.append(f"| Agent 异常率 | {agent_failed} | {attempted} | {_pct(agent_failed, attempted)}% | 已尝试用例数（不含基础设施异常） |")
    lines.append(f"| 基础设施异常率 | {infra_failed} | {attempted} | {_pct(infra_failed, attempted)}% | 已尝试用例数 |")
    lines.append(f"| SQL 自动纠错总次数 | {correction_total} | — | — | 所有 correct_sql 节点实际执行次数 |")
    lines.append(f"| 多轮被前轮阻塞数 | {blocked} | — | — | BLOCKED_BY_PREVIOUS_TURN |")
    lines.append("")
    lines.append("> 技术执行成功 ≠ 业务正确；未建立正式金标前，不输出 Execution Accuracy。")
    lines.append("")

    lines.append("## 3. 不同难度测试问题的执行表现")
    lines.append("")
    lines.append("| 难度 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for level in ("L2", "L3", "L4"):
        stats = next((s for name, s in _group_stats(ordered, "difficulty") if name == level), None)
        if stats:
            lines.append(
                f"| {level} | {stats['total']} | {stats['attempted']} | {stats['executed']} | "
                f"{stats['execution_rate_pct']}% | {stats['avg_latency_ms']} | {stats['avg_tokens']} |"
            )
    lines.append("")

    lines.append("## 4. 不同 SQL 能力类别的执行表现")
    lines.append("")
    lines.append("| 测试类别 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for cat, stats in _group_stats(ordered, "category"):
        lines.append(
            f"| {cat} | {stats['total']} | {stats['attempted']} | {stats['executed']} | "
            f"{stats['execution_rate_pct']}% | {stats['avg_latency_ms']} | {stats['avg_tokens']} |"
        )
    lines.append("")

    lines.append("## 5. RAG 与 Schema Linking 召回表现")
    lines.append("")
    recalls = [r["schema_linking_recall"] for r in ordered if r.get("schema_linking_recall") is not None]
    sql_recalls = [r["sql_table_recall"] for r in ordered if r.get("sql_table_recall") is not None]
    join_recalls = [r["schema_linking_details"].get("join_path_recall") for r in ordered
                    if r.get("schema_linking_details", {}).get("join_path_recall") is not None]
    lines.append("- Table Recall（基于阶段一候选 CSV 的预期数据表 vs 实际召回 table_infos）："
                 f"平均 {round(statistics.mean(recalls), 4) if recalls else 'NULL'}（{len(recalls)} 条有预期表）")
    lines.append("- SQL 实际使用表召回率（SQL 物理表 vs 预期数据表）："
                 f"平均 {round(statistics.mean(sql_recalls), 4) if sql_recalls else 'NULL'}")
    lines.append("- Column Recall：NULL（阶段一未定义 expected_columns，无法可靠计算；已记录实际召回字段明细）")
    lines.append("- 指标召回：已记录每条用例的 recalled_metrics / metric_infos；阶段一未给出结构化 expected_metric，不计算指标召回率。")
    lines.append("- JOIN 路径召回（table_relations 边 vs 阶段一 JOIN 路径边，仅检索指标，不等于 JOIN Accuracy）："
                 f"平均 {round(statistics.mean(join_recalls), 4) if join_recalls else 'NULL'}")
    lines.append("- JOIN Accuracy：NOT_EVALUATED（无正式金标 SQL/业务审核，不自动判分）")
    lines.append("")
    lines.append("| 用例 | 预期表 | 实际召回表 | SQL 实际使用表 | Table Recall | SQL Table Recall | JOIN 路径召回 | 枚举召回数 | 指标召回数 | 金标示例召回数 |")
    lines.append("| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in ordered:
        d = r.get("schema_linking_details") or {}
        lines.append(
            f"| {r['case_id']} | {d.get('expected_tables')} | {r.get('recalled_tables')} | {d.get('sql_tables')} | "
            f"{r.get('schema_linking_recall')} | {r.get('sql_table_recall')} | {d.get('join_path_recall')} | "
            f"{len(r.get('recalled_enum_values') or [])} | {len(r.get('recalled_metrics') or [])} | "
            f"{len(r.get('recalled_golden_sql_ids') or [])} |"
        )
    lines.append("")

    lines.append("## 6. JOIN 路径及 SQL 生成表现")
    lines.append("")
    sql_gen_ok = [r for r in ordered if r.get("final_sql")]
    lines.append(f"- 生成最终 SQL 的用例：{len(sql_gen_ok)}/{attempted}")
    lines.append(f"- 最终 SQL 中缺少预期表的用例：{sum(1 for r in ordered if (r.get('schema_linking_details') or {}).get('sql_missing_expected_tables'))}")
    lines.append(f"- 最终 SQL 中额外使用非预期表的用例：{sum(1 for r in ordered if (r.get('schema_linking_details') or {}).get('sql_extra_tables'))}")
    lines.append("")
    lines.append("| 用例 | 预期表数 | SQL 使用表 | 缺少预期表 | 额外表 | 初始 SQL 生成 | 最终 SQL 非空 |")
    lines.append("| --- | ---: | --- | --- | --- | --- | --- |")
    for r in ordered:
        d = r.get("schema_linking_details") or {}
        lines.append(
            f"| {r['case_id']} | {len(r.get('expected_tables') or [])} | {d.get('sql_tables')} | "
            f"{d.get('sql_missing_expected_tables')} | {d.get('sql_extra_tables')} | "
            f"{'是' if r.get('initial_sql') else '否'} | {'是' if r.get('final_sql') else '否'} |"
        )
    lines.append("")

    lines.append("## 7. SQL 校验、纠错和执行表现")
    lines.append("")
    lines.append(f"- SQL 校验通过：{validation_passed}/{sql_generated}（分母为已生成最终 SQL 用例）")
    lines.append(f"- SQL 自动纠错：发生纠错用例 {len(corrected_cases)} 条，总纠错次数 {correction_total}，纠错后成功 {correction_success} 条")
    lines.append(f"- 执行状态统计：{json.dumps(dict(status_counts), ensure_ascii=False)}")
    lines.append("")
    if corrected_cases:
        lines.append("| 用例 | 纠错次数 | 纠错前错误 | 最终状态 |")
        lines.append("| --- | ---: | --- | --- |")
        for r in corrected_cases:
            hist = r.get("sql_correction_history") or []
            first_err = (hist[0].get("trigger_error") if hist else "") or ""
            lines.append(f"| {r['case_id']} | {r.get('sql_correction_count')} | {str(first_err)[:200]} | {r.get('execution_status')} |")
        lines.append("")

    lines.append("## 8. 多轮对话表现")
    lines.append("")
    multi = [r for r in ordered if (r.get("conversation_turn_count") or 1) > 1 or r["case_id"] in {"v2_019", "v2_020"}]
    lines.append("| 用例 | 第一轮状态 | 第二轮状态 | 首轮 SQL | 改写后第二轮问题 | 第二轮 SQL 行数 |")
    lines.append("| --- | --- | --- | --- | --- | ---: |")
    for r in multi:
        lines.append(
            f"| {r['case_id']} | {r.get('first_turn_execution_status')} | {r.get('execution_status')} | "
            f"{'有' if r.get('first_turn_actual_sql') else '无'} | {str(r.get('followup_rewritten_question') or '')[:200]} | "
            f"{r.get('actual_row_count')} |"
        )
    lines.append("")

    lines.append("## 9. Token 消耗、延迟及并发性能分析")
    lines.append("")
    latencies = [r["total_latency_ms"] for r in ordered if isinstance(r.get("total_latency_ms"), (int, float))]
    queues = [r["queue_latency_ms"] for r in ordered if isinstance(r.get("queue_latency_ms"), (int, float))]
    llm_calls_total = sum(r.get("llm_call_count") or 0 for r in ordered)
    total_tokens = _sum_optional([r.get("total_tokens") for r in ordered])
    input_tokens = _sum_optional([r.get("input_tokens") for r in ordered])
    output_tokens = _sum_optional([r.get("output_tokens") for r in ordered])
    cached_tokens = _sum_optional([r.get("cached_tokens") for r in ordered])
    runtime_stats = run_meta.get("runtime_stats", {})
    total_wall = run_meta.get("total_wall_seconds")
    throughput = round(len(ordered) / (total_wall / 60.0), 2) if total_wall else None
    lines.append(f"- 配置并发数：{run_meta.get('configured_concurrency')}；实际最大并发数：{runtime_stats.get('max_active')}")
    lines.append(f"- 总评测耗时（wall clock，含冒烟/续跑阶段）：{total_wall} 秒；吞吐量约 {throughput} 条/分钟")
    lines.append(f"- 单条用例延迟：平均 {round(statistics.mean(latencies), 2) if latencies else None} ms；P50 {percentile(latencies, 50)} ms；P95 {percentile(latencies, 95)} ms（并发负载={run_meta.get('configured_concurrency')}，不等同串行延迟）；最大 {max(latencies) if latencies else None} ms")
    lines.append(f"- 排队耗时：平均 {round(statistics.mean(queues), 2) if queues else None} ms；最大 {max(queues) if queues else None} ms")
    lines.append(f"- LLM 总调用次数：{llm_calls_total}；输入 Token：{input_tokens}；输出 Token：{output_tokens}；总 Token：{total_tokens}；缓存命中 Token：{cached_tokens}")
    lines.append(f"- 实际/估算 API 成本：NULL（项目无价格表，未虚构成本）")
    lines.append(f"- 429/限流次数：{runtime_stats.get('rate_limit_429_count', 0)}；并发降级次数：{len(runtime_stats.get('degradations') or [])}；额外基础设施重试：{runtime_stats.get('infra_retry_count', 0)}；基础设施异常用例：{infra_failed}")
    if runtime_stats.get("degradations"):
        lines.append(f"- 降级记录：{json.dumps(runtime_stats['degradations'], ensure_ascii=False)}")
    lines.append("")

    lines.append("## 10. 失败用例详情")
    lines.append("")
    failed = [r for r in ordered if r.get("execution_status") != "EXECUTED"]
    if not failed:
        lines.append("本轮所有已执行用例均达到 EXECUTED 技术状态（不代表业务正确）。")
    else:
        lines.append("| 用例 | 难度 | 执行状态 | 主要归因 | 次要因素 | 失败原因 | 初始 SQL 是否生成 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for r in failed:
            reason = str(r.get("failure_reason") or "")[:300].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {r['case_id']} | {r.get('difficulty')} | {r.get('execution_status')} | "
                f"{r.get('failure_primary')} | {', '.join(r.get('failure_secondary') or [])} | "
                f"{reason} | {'是' if r.get('initial_sql') else '否'} |"
            )
    lines.append("")
    lines.append("需要人工观察的业务歧义用例（全部 REVIEW_REQUIRED，不自动判定对错）：")
    lines.append("")
    for r in ordered:
        if r.get("business_review_required"):
            lines.append(f"- `{r['case_id']}`（{r.get('execution_status')}）：{r.get('question')}")
    lines.append("")

    lines.append("## 11. 典型成功 SQL 展示")
    lines.append("")
    success_cases = [r for r in ordered if r.get("execution_status") == "EXECUTED" and r.get("final_sql")]
    if not success_cases:
        lines.append("本轮没有技术执行成功的用例。")
    for r in success_cases[:3]:
        lines.append(f"### {r['case_id']}（{r.get('category')} / {r.get('difficulty')}，返回 {r.get('actual_row_count')} 行）")
        lines.append("")
        lines.append("```sql")
        lines.append(str(r.get("final_sql")))
        lines.append("```")
        lines.append("")
    lines.append("## 12. 典型失败 SQL 展示")
    lines.append("")
    failed_sql_cases = [r for r in failed if r.get("final_sql") or r.get("initial_sql")]
    if not failed_sql_cases:
        lines.append("本轮没有失败用例。")
    for r in failed_sql_cases[:3]:
        lines.append(f"### {r['case_id']}（{r.get('execution_status')}）")
        lines.append("")
        lines.append("```sql")
        lines.append(str(r.get("final_sql") or r.get("initial_sql")))
        lines.append("```")
        lines.append("")
        lines.append(f"错误：{str(r.get('failure_reason') or '')[:500]}")
        lines.append("")

    lines.append("## 13. 能力瓶颈总结")
    lines.append("")
    lvl_stats = dict(_group_stats(ordered, "difficulty"))
    lines.append(f"- 总体技术执行成功 {executed}/{attempted}（{_pct(executed, attempted)}%）；其中 L2 执行成功 {lvl_stats.get('L2', {}).get('executed', 0)}/{lvl_stats.get('L2', {}).get('total', 0)}，L3 {lvl_stats.get('L3', {}).get('executed', 0)}/{lvl_stats.get('L3', {}).get('total', 0)}，L4 {lvl_stats.get('L4', {}).get('executed', 0)}/{lvl_stats.get('L4', {}).get('total', 0)}。")
    if failed:
        lines.append(f"- 失败状态分布：{json.dumps(dict(Counter(r.get('execution_status') for r in failed)), ensure_ascii=False)}；主要归因：{json.dumps(dict(Counter(r.get('failure_primary') for r in failed)), ensure_ascii=False)}。")
    lines.append(f"- Schema Linking：Table Recall 平均 {round(statistics.mean(recalls), 4) if recalls else 'NULL'}；存在缺失预期表的用例数：{sum(1 for r in ordered if (r.get('schema_linking_details') or {}).get('sql_missing_expected_tables'))}。")
    lines.append(f"- JOIN 路径召回：有预期 JOIN 的用例平均 {round(statistics.mean(join_recalls), 4) if join_recalls else 'NULL'}。")
    lines.append(f"- 自动纠错：{len(corrected_cases)} 条用例触发共 {correction_total} 次，纠错后成功 {correction_success} 条。")
    multi_str = ", ".join(f"{r['case_id']}={r.get('execution_status')}" for r in multi) or "无"
    lines.append(f"- 多轮追问：{multi_str}。")
    if total_tokens is None:
        lines.append("- Token 采集：本轮未从模型响应中获取到可用 usage（字段为 NULL），已记录 LLM 调用次数与逐次调用清单；报告未将未知 Token 记为 0。")
    lines.append("- 说明：本轮没有正式金标结果，以上仅为技术执行与流程表现，不等同业务准确率；业务歧义用例需人工审核。")
    lines.append("")

    lines.append("## 14. 后续优化建议及优先级")
    lines.append("")
    suggestions = []
    if sum(1 for r in ordered if (r.get('schema_linking_details') or {}).get('sql_missing_expected_tables')):
        suggestions.append("P0：针对最终 SQL 缺失预期表的用例，补强多表 Schema Linking / JOIN 路径召回与 SQL 引用校验。")
    if failed:
        suggestions.append("P0：按第 10 节失败明细逐条复盘 SQL 生成/校验/纠错链路，优先修复高频失败状态。")
    if corrected_cases:
        suggestions.append("P1：分析自动纠错的触发错误类型，沉淀通用 SQL 生成约束（不针对单题写特例）。")
    if any((r.get("conversation_turn_count") or 1) > 1 and r.get("execution_status") != "EXECUTED" for r in multi):
        suggestions.append("P1：检查多轮问题改写与上下文继承（时间范围、结果集合范围、指标切换）。")
    if any(r.get("business_review_required") for r in ordered):
        suggestions.append("P1：先完成 V2.0 正式金标 SQL / 标准结果与人工业务审核，再计算 Execution Accuracy；业务歧义用例不要自动判分。")
    suggestions.append("P2：补充可靠节点级耗时与模型成本采集（当前 node_latency_ms / estimated_cost 按要求为 NULL）。")
    suggestions.append("P2：在相同 Run 环境与相同并发负载下重复运行，观察模型随机性与并发对延迟/成功率的影响。")
    for idx, item in enumerate(suggestions, 1):
        lines.append(f"{idx}. {item}")
    lines.append("")

    lines.append("---")
    lines.append("附：交付文件位于 `app/evaluation/gold_v2/baseline_runs/<run_id>/`：`baseline_actual_results.jsonl`、`baseline_review.csv`、`baseline_evaluation_report.md`、`run_meta.json`。")
    lines.append("")
    return "\n".join(lines)


# ==================== 主流程 ====================


async def run_batches(
    batches: list[tuple[list[dict], int]], run_id: str, store: ResultStore,
    stats: dict, turn_timeout: float, max_infra_retries: int, model_info: dict,
) -> None:
    for batch_index, (batch_cases, concurrency) in enumerate(batches, start=1):
        if not batch_cases:
            continue
        limiter = AdaptiveLimiter(concurrency, stats)
        print(f"[Batch {batch_index}] cases={len(batch_cases)} concurrency={concurrency}", flush=True)

        async def _one(case: dict):
            record = await run_case(case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info)
            await store.append(record)
            print(
                f"[DONE] {record['case_id']} status={record['execution_status']} "
                f"rows={record.get('actual_row_count')} latency={record.get('total_latency_ms')}ms "
                f"llm_calls={record.get('llm_call_count')} tokens={record.get('total_tokens')}",
                flush=True,
            )
            return record

        await asyncio.gather(*[_one(case) for case in batch_cases])


async def async_main(args: argparse.Namespace) -> int:
    # 0. 初始化客户端（与 lifespan 同序）
    dw_client_manager.init()
    meta_client_manager.init()
    qdrant_client_manager.init()
    es_client_manager.init()
    embedding_client_manager.init()
    install_instrumentation()

    cases = load_cases()
    if args.cases:
        selected_ids = [x.strip() for x in args.cases.split(",") if x.strip()]
        unknown = [x for x in selected_ids if x not in {c["case_id"] for c in cases}]
        if unknown:
            print(f"未知用例编号：{unknown}", file=sys.stderr)
            return 2
        selected_cases = [c for c in cases if c["case_id"] in selected_ids]
    else:
        selected_cases = cases

    run_id = args.run_id or f"baseline_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not re.match(r"^[A-Za-z0-9_.-]+$", run_id):
        print("run_id 只允许字母、数字、下划线、点、短横线", file=sys.stderr)
        return 2
    run_dir = RUNS_DIR / run_id
    jsonl_path = run_dir / "baseline_actual_results.jsonl"

    try:
        env = await collect_environment(include_pings=not args.skip_connectivity_check)
        if args.check_env_only:
            print(json.dumps(jsonable(env), ensure_ascii=False, indent=2))
            return 0
        if not env.get("dw", {}).get("ok"):
            raise RuntimeError(f"DW MySQL 检查失败: {env.get('dw')}")
        if not args.skip_connectivity_check:
            for name in ("llm", "embedding"):
                check = (env.get("connectivity") or {}).get(name) or {}
                if check.get("ok") is False:
                    print(f"前置连通性检查失败（{name}）：{json.dumps(check, ensure_ascii=False)}", file=sys.stderr)
                    return 5
        pollution = env.get("pollution_check", {})
        if not pollution.get("clean"):
            print(
                "检测到生产召回库可能存在 V2 评测数据污染或非预期 Golden SQL："
                f"{json.dumps(pollution, ensure_ascii=False)}；按要求暂停，不清理生产数据。",
                file=sys.stderr,
            )
            return 4

        if run_dir.exists():
            if not args.resume:
                print(f"Run 目录已存在：{run_dir}；如需继续请使用 --resume，或使用新的 --run-id。", file=sys.stderr)
                return 2
            run_meta_path = run_dir / "run_meta.json"
            if not run_meta_path.exists():
                print(f"缺少 run_meta.json：{run_meta_path}", file=sys.stderr)
                return 2
            run_meta = json.loads(run_meta_path.read_text(encoding="utf-8"))
            old_key = consistency_key(run_meta.get("environment", {}))
            new_key = consistency_key(env)
            if old_key != new_key:
                print(
                    "恢复运行的一致性校验失败（模型/数据快照/指标版本/Git Commit 发生变化）：\n"
                    f"旧: {json.dumps(old_key, ensure_ascii=False)}\n新: {json.dumps(new_key, ensure_ascii=False)}",
                    file=sys.stderr,
                )
                return 3
            run_meta.setdefault("resume_history", []).append({
                "resumed_at": now_iso(), "concurrency": args.concurrency,
                "environment_checked": True,
            })
        else:
            run_meta = {
                "run_id": run_id,
                "created_at": now_iso(),
                "environment": env,
                "configured_concurrency": args.concurrency,
                "turn_timeout_seconds": args.turn_timeout,
                "max_infra_retries": args.max_infra_retries,
                "phase_log": [],
                "runtime_stats": {
                    "max_active": 0, "rate_limit_429_count": 0,
                    "infra_retry_count": 0, "degradations": [],
                },
            }
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "run_meta.json").write_text(
                json.dumps(jsonable(run_meta), ensure_ascii=False, indent=2), encoding="utf-8"
            )

        store = ResultStore(jsonl_path)
        existing_records = store.load_existing()
        completed_ids = {r.get("case_id") for r in existing_records if r.get("case_id")}
        print(f"[Run] {run_id} existing={len(completed_ids)} selected={len(selected_cases)}", flush=True)

        remaining = [c for c in selected_cases if c["case_id"] not in completed_ids]
        batches: list[tuple[list[dict], int]] = []
        if args.cases:
            if remaining:
                batches.append((remaining, args.concurrency))
        else:
            smoke_ids = set(SMOKE_CASE_IDS)
            smoke_remaining = [c for c in remaining if c["case_id"] in smoke_ids]
            other_remaining = [c for c in remaining if c["case_id"] not in smoke_ids]
            if smoke_remaining:
                batches.append((smoke_remaining, min(args.concurrency, 3)))
            if other_remaining:
                batches.append((other_remaining, args.concurrency))

        # 运行时统计承接旧值（resume 场景）
        runtime_stats = run_meta.setdefault("runtime_stats", {})
        for key, default in (("max_active", 0), ("rate_limit_429_count", 0), ("infra_retry_count", 0), ("degradations", [])):
            runtime_stats.setdefault(key, default)
        runtime_stats["max_active"] = max(runtime_stats.get("max_active", 0), 0)

        wall_start = time.perf_counter()
        if batches:
            run_meta.setdefault("phase_log", []).append({
                "at": now_iso(),
                "phases": [
                    {"case_ids": [c["case_id"] for c in b], "concurrency": c}
                    for b, c in batches
                ],
            })
            await run_batches(
                batches, run_id, store, runtime_stats, args.turn_timeout,
                args.max_infra_retries, model_identity(),
            )
        total_wall_seconds = round(time.perf_counter() - wall_start, 2)
        previous_wall = float(run_meta.get("total_wall_seconds") or 0)
        run_meta["total_wall_seconds"] = round(previous_wall + total_wall_seconds, 2)
        run_meta["updated_at"] = now_iso()
        run_meta["configured_concurrency"] = args.concurrency
        run_meta["runtime_stats"] = runtime_stats
        (run_dir / "run_meta.json").write_text(
            json.dumps(jsonable(run_meta), ensure_ascii=False, indent=2), encoding="utf-8"
        )

        all_records = store.load_existing()
        case_order = [c["case_id"] for c in cases]
        write_review_csv(all_records, case_order, run_dir / "baseline_review.csv")
        report = generate_report(all_records, cases, run_meta, run_dir)
        (run_dir / "baseline_evaluation_report.md").write_text(report, encoding="utf-8")
        print(f"[Output] {jsonl_path}")
        print(f"[Output] {run_dir / 'baseline_review.csv'}")
        print(f"[Output] {run_dir / 'baseline_evaluation_report.md'}")
        print(f"[Output] {run_dir / 'run_meta.json'}")
        print(f"[Summary] records={len(all_records)}/{len(cases)}")
        return 0
    finally:
        await dw_client_manager.close()
        await meta_client_manager.close()
        await qdrant_client_manager.close()
        await es_client_manager.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Data-Agent V2.0 真实端到端 Baseline Runner")
    parser.add_argument("--run-id", default=None, help="运行 ID；缺省使用时间戳")
    parser.add_argument("--concurrency", type=int, default=5, help="并发数，默认 5（冒烟阶段最多 3）")
    parser.add_argument("--cases", default=None, help="逗号分隔的用例编号，如 v2_001,v2_010,v2_015")
    parser.add_argument("--resume", action="store_true", help="断点续跑（跳过已完成用例并校验环境一致性）")
    parser.add_argument("--turn-timeout", type=float, default=300.0, help="单轮工作流超时秒数，默认 300")
    parser.add_argument("--max-infra-retries", type=int, default=2, help="基础设施异常时单轮最大额外重试次数")
    parser.add_argument("--skip-connectivity-check", action="store_true", help="跳过 LLM/Embedding 连通性探测（不计入用例统计）")
    parser.add_argument("--check-env-only", action="store_true", help="只执行环境检查并输出 JSON，不运行任何用例")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.concurrency < 1:
        print("--concurrency 必须 >= 1", file=sys.stderr)
        return 2
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    sys.exit(main())
