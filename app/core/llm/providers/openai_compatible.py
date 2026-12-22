"""基于 OpenAI-compatible API 的通用 Chat Model 创建器。"""
from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from app.core.llm.base import (
    LLMProvider,
    ModelDisabledError,
    ModelNotFoundError,
    ModelSpec,
    ProviderConfig,
)
from app.core.llm.callbacks import LLMCallLogCallback


class OpenAICompatibleProvider(LLMProvider):
    """OpenAI-compatible Provider 的公共实现。"""

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def model_specs(self) -> dict[str, ModelSpec]:
        return self.config.model_specs

    @property
    def legacy_aliases(self) -> dict[str, str]:
        return self.config.legacy_aliases

    def create(
        self,
        *,
        model_tier: str,
        temperature: float,
        streaming: bool,
        max_retries: int,
    ) -> BaseChatModel:
        spec = self.model_specs.get(model_tier)
        if spec is None:
            supported = ", ".join(sorted(self.models))
            raise ModelNotFoundError(
                f"{self.name} 不支持模型规格 {model_tier}，当前支持: {supported}"
            )
        if not spec.enabled:
            raise ModelDisabledError(f"{self.name} 模型规格 {model_tier} 已被禁用")

        return ChatOpenAI(
            api_key=self.config.api_key,
            base_url=self.config.base_url,
            model=spec.model_id,
            temperature=temperature,
            streaming=streaming,
            max_retries=max_retries,
            timeout=60.0,
            callbacks=[
                LLMCallLogCallback(
                    provider=self.name,
                    model_key=spec.key,
                    model_id=spec.model_id,
                )
            ],
        )
