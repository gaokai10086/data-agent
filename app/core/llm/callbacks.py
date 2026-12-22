"""模型调用日志回调：记录 Provider、实际 API Model ID 与调用结果，不记录 API Key。"""
from __future__ import annotations

import logging
import time

from langchain_core.callbacks import AsyncCallbackHandler

logger = logging.getLogger(__name__)


class LLMCallLogCallback(AsyncCallbackHandler):
    """在模型调用开始/结束/异常时输出脱敏后的结构化日志。"""

    def __init__(self, *, provider: str, model_key: str, model_id: str) -> None:
        self.provider = provider
        self.model_key = model_key
        self.model_id = model_id
        self._starts: dict[str, float] = {}

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._starts[str(run_id)] = time.monotonic()
        logger.info(
            "[LLM Call] provider=%s model_key=%s model_id=%s result=started",
            self.provider,
            self.model_key,
            self.model_id,
        )

    async def on_llm_end(self, response, *, run_id, **kwargs):
        duration_ms = round(
            (time.monotonic() - self._starts.pop(str(run_id), time.monotonic())) * 1000,
            2,
        )
        generations = getattr(response, "generations", None) or []
        message = generations[0][0].message if generations and generations[0] else None
        usage = getattr(message, "usage_metadata", None) or {}
        logger.info(
            "[LLM Call] provider=%s model_key=%s model_id=%s result=success "
            "duration_ms=%s input_tokens=%s output_tokens=%s",
            self.provider,
            self.model_key,
            self.model_id,
            duration_ms,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
        )

    async def on_llm_error(self, error, *, run_id, **kwargs):
        duration_ms = round(
            (time.monotonic() - self._starts.pop(str(run_id), time.monotonic())) * 1000,
            2,
        )
        logger.warning(
            "[LLM Call] provider=%s model_key=%s model_id=%s result=failed "
            "duration_ms=%s error_type=%s",
            self.provider,
            self.model_key,
            self.model_id,
            duration_ms,
            type(error).__name__,
        )
