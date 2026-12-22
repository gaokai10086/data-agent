"""LLM Provider 的最小配置契约与统一异常类型。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel


class LLMConfigError(ValueError):
    """LLM 配置或模型选择错误。配置错误必须显式失败，不允许静默降级。"""


class ModelNotFoundError(LLMConfigError):
    """请求的 Provider 或模型不存在。"""


class ModelDisabledError(LLMConfigError):
    """请求的模型存在但已被配置禁用。"""


class ModelCapabilityError(LLMConfigError):
    """请求的模型不支持当前调用所需能力。"""


@dataclass(frozen=True)
class ModelSpec:
    """一个模型规格的非敏感元数据。"""

    key: str
    model_id: str
    display_name: str
    enabled: bool = True
    order: int = 0
    supports_streaming: bool = True
    supports_tool_calling: bool = True
    supports_structured_output: bool = True

    @classmethod
    def from_catalog_entry(cls, entry: Any) -> "ModelSpec":
        return cls(
            key=entry.key,
            model_id=entry.model_id,
            display_name=entry.display_name,
            enabled=entry.enabled,
            order=entry.order,
            supports_streaming=entry.supports_streaming,
            supports_tool_calling=entry.supports_tool_calling,
            supports_structured_output=entry.supports_structured_output,
        )


@dataclass(frozen=True)
class ProviderConfig:
    """一个模型供应商创建 OpenAI-compatible Chat Model 所需的配置。"""

    name: str
    api_key: str
    base_url: str
    model_specs: dict[str, ModelSpec] = field(default_factory=dict)
    legacy_aliases: dict[str, str] = field(default_factory=dict)

    @property
    def models(self) -> dict[str, str]:
        """启用模型 key -> API Model ID 映射（兼容旧调用方）。"""
        return {
            key: spec.model_id
            for key, spec in self.model_specs.items()
            if spec.enabled
        }

    @classmethod
    def from_catalog(
        cls,
        *,
        name: str,
        api_key: str,
        base_url: str,
        provider_catalog: Any,
    ) -> "ProviderConfig":
        return cls(
            name=name,
            api_key=api_key,
            base_url=base_url,
            model_specs={
                entry.key: ModelSpec.from_catalog_entry(entry)
                for entry in provider_catalog.models
            },
            legacy_aliases=dict(provider_catalog.legacy_aliases),
        )


class LLMProvider(ABC):
    """所有模型供应商必须实现的统一接口。"""

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider 注册名称。"""

    @property
    @abstractmethod
    def model_specs(self) -> dict[str, ModelSpec]:
        """全部模型规格（包含禁用模型）的 key -> ModelSpec 映射。"""

    @property
    def legacy_aliases(self) -> dict[str, str]:
        """旧模型标识 -> 当前模型 key 的显式兼容映射。"""
        return {}

    @property
    def models(self) -> dict[str, str]:
        """启用模型 key -> 真实 API Model ID 的映射。"""
        return {
            key: spec.model_id
            for key, spec in self.model_specs.items()
            if spec.enabled
        }

    @abstractmethod
    def create(
        self,
        *,
        model_tier: str,
        temperature: float,
        streaming: bool,
        max_retries: int,
    ) -> BaseChatModel:
        """创建 LangChain Chat Model。"""
