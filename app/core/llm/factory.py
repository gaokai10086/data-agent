"""LLM 工厂：Agent 只通过这里获取模型实例。"""
from __future__ import annotations

import asyncio
import logging
from functools import lru_cache

from langchain_core.language_models.chat_models import BaseChatModel

from app.config.app_config import (
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_PROVIDER,
    app_config,
)
from app.core.llm.base import (
    LLMConfigError,
    LLMProvider,
    ModelCapabilityError,
    ModelDisabledError,
    ModelNotFoundError,
    ModelSpec,
)
from app.core.llm.providers.deepseek import DeepSeekProvider
from app.core.llm.providers.zhipu import ZhipuProvider

logger = logging.getLogger(__name__)


class LLMFactory:
    """统一创建不同 Provider、规格和调用模式的 LLM 实例。"""

    _providers: dict[str, LLMProvider] = {}

    @classmethod
    def register(cls, provider: LLMProvider) -> None:
        """注册一个 Provider 实例；同名注册会覆盖旧实例。"""
        cls._providers[provider.name.lower()] = provider

    @classmethod
    def validate_catalog(cls) -> None:
        """校验配置中心中的 Provider 已注册且默认模型可用。"""
        catalog_providers = {
            name.lower() for name in app_config.llm_catalog.providers
        }
        missing = sorted(catalog_providers - set(cls._providers))
        if missing:
            supported = ", ".join(sorted(cls._providers))
            raise LLMConfigError(
                f"模型配置中的 Provider 尚未注册: {', '.join(missing)}，"
                f"当前已注册: {supported}"
            )
        default = app_config.llm_catalog.default
        cls.resolve_model(default.provider, default.model)

    @classmethod
    def available_providers(cls) -> list[str]:
        """返回已注册且至少有一个启用模型的 Provider。"""
        return sorted(
            name
            for name, provider in cls._providers.items()
            if any(spec.enabled for spec in provider.model_specs.values())
        )

    @classmethod
    def available_model_tiers(cls, provider: str = DEFAULT_LLM_PROVIDER) -> list[str]:
        """按配置展示顺序返回指定 Provider 已启用的模型标识。"""
        provider_instance = cls._providers.get(provider.lower())
        if provider_instance is None:
            return []
        ordered = sorted(
            provider_instance.model_specs.values(),
            key=lambda spec: (spec.order, spec.key),
        )
        return [spec.key for spec in ordered if spec.enabled]

    @classmethod
    def resolve_model(cls, provider: str, model_tier: str) -> tuple[LLMProvider, ModelSpec]:
        """解析 Provider 与模型标识，返回已注册 Provider 与启用模型规格。

        支持三种输入：
        1. 当前稳定模型标识（key）；
        2. conf/llm_config.yaml 中显式配置的旧模型标识（legacy_aliases）；
        3. 当前模型 API Model ID（兼容直接传 API ID 的旧调用方）。
        任何无法解析、已禁用或未注册的情况都抛出明确异常，绝不静默切换模型。
        """
        selected_provider = (provider or DEFAULT_LLM_PROVIDER).strip().lower()
        provider_instance = cls._providers.get(selected_provider)
        if provider_instance is None:
            supported = ", ".join(sorted(cls._providers))
            raise ModelNotFoundError(
                f"不支持的模型提供商: {selected_provider}，当前支持: {supported}"
            )

        identifier = (model_tier or DEFAULT_LLM_MODEL).strip()
        spec = provider_instance.model_specs.get(identifier)

        if spec is None:
            alias_target = provider_instance.legacy_aliases.get(identifier)
            if alias_target is not None:
                spec = provider_instance.model_specs.get(alias_target)
                if spec is None:
                    raise LLMConfigError(
                        f"{selected_provider} 的旧模型标识 {identifier} "
                        f"指向不存在的模型标识 {alias_target}"
                    )

        if spec is None:
            # 兼容调用方直接传入 API Model ID 的情况。
            matches = [
                item
                for item in provider_instance.model_specs.values()
                if item.model_id == identifier
            ]
            if len(matches) == 1:
                spec = matches[0]

        if spec is None:
            supported_tiers = ", ".join(cls.available_model_tiers(selected_provider))
            raise ModelNotFoundError(
                f"{selected_provider} 不支持模型标识 {identifier}，"
                f"当前可用: {supported_tiers or '无'}"
            )
        if not spec.enabled:
            raise ModelDisabledError(
                f"{selected_provider} 的模型 {spec.key}（{spec.display_name}）已被禁用"
            )
        return provider_instance, spec

    @classmethod
    def resolve_selection(cls, provider: str, model_tier: str) -> tuple[str, str]:
        """把请求中的模型选择规范化为稳定的 (provider, model_key)。"""
        provider_instance, spec = cls.resolve_model(provider, model_tier)
        return provider_instance.name.lower(), spec.key

    @classmethod
    def model_name(cls, provider: str, model_tier: str) -> str:
        """返回实际请求供应商 API 的 Model ID。"""
        _, spec = cls.resolve_model(provider, model_tier)
        return spec.model_id

    @classmethod
    def display_name(cls, provider: str, model_tier: str) -> str:
        """返回前端展示名称。"""
        _, spec = cls.resolve_model(provider, model_tier)
        return spec.display_name

    @classmethod
    def default_selection(cls) -> tuple[str, str]:
        """返回配置中心声明的默认 (provider, model_key)。"""
        default = app_config.llm_catalog.default
        return cls.resolve_selection(default.provider, default.model)

    @classmethod
    def create(
        cls,
        *,
        provider: str = DEFAULT_LLM_PROVIDER,
        model_tier: str = DEFAULT_LLM_MODEL,
        temperature: float = 0.3,
        streaming: bool = False,
        max_retries: int = 3,
        require_tool_calling: bool = False,
        require_structured_output: bool = False,
    ) -> BaseChatModel:
        if not 0.0 <= temperature <= 2.0:
            logger.warning("温度 %.2f 超出范围，已自动修正为 0.3", temperature)
            temperature = 0.3

        provider_instance, spec = cls.resolve_model(provider, model_tier)

        if streaming and not spec.supports_streaming:
            raise ModelCapabilityError(
                f"{provider_instance.name}/{spec.key} 不支持流式输出"
            )
        if require_tool_calling and not spec.supports_tool_calling:
            raise ModelCapabilityError(
                f"{provider_instance.name}/{spec.key} 不支持工具调用"
            )
        if require_structured_output and not spec.supports_structured_output:
            raise ModelCapabilityError(
                f"{provider_instance.name}/{spec.key} 不支持结构化输出"
            )

        logger.info(
            "[LLM Factory] provider=%s model_key=%s model_id=%s "
            "temperature=%s streaming=%s tool_calling=%s structured_output=%s",
            provider_instance.name,
            spec.key,
            spec.model_id,
            temperature,
            streaming,
            spec.supports_tool_calling,
            spec.supports_structured_output,
        )
        return provider_instance.create(
            model_tier=spec.key,
            temperature=temperature,
            streaming=streaming,
            max_retries=max_retries,
        )


LLMFactory.register(DeepSeekProvider())
LLMFactory.register(ZhipuProvider())
LLMFactory.validate_catalog()


@lru_cache(maxsize=32)
def get_llm(
    provider: str = DEFAULT_LLM_PROVIDER,
    model_tier: str = DEFAULT_LLM_MODEL,
    temperature: float = 0.3,
    streaming: bool = False,
    max_retries: int = 3,
    require_tool_calling: bool = False,
    require_structured_output: bool = False,
) -> BaseChatModel:
    """兼容现有调用方的工厂函数，实际创建委托给 ``LLMFactory``。"""
    return LLMFactory.create(
        provider=provider,
        model_tier=model_tier,
        temperature=temperature,
        streaming=streaming,
        max_retries=max_retries,
        require_tool_calling=require_tool_calling,
        require_structured_output=require_structured_output,
    )


def get_context_model_selection(
    runtime,
    *,
    default_provider: str = DEFAULT_LLM_PROVIDER,
    default_model_tier: str = DEFAULT_LLM_MODEL,
) -> tuple[str, str]:
    """读取 LangGraph Runtime Context 中的当前请求模型选择。"""
    context = getattr(runtime, "context", None) or {}
    provider = context.get("llm_provider") or default_provider
    model_tier = context.get("llm_model_tier") or default_model_tier
    return provider, model_tier


def get_context_llm(
    runtime,
    *,
    temperature: float = 0.3,
    streaming: bool = False,
    max_retries: int = 3,
    default_provider: str = DEFAULT_LLM_PROVIDER,
    default_model_tier: str = DEFAULT_LLM_MODEL,
    require_tool_calling: bool = False,
    require_structured_output: bool = False,
) -> BaseChatModel:
    """根据 LangGraph Runtime Context 创建当前请求使用的模型。

    Web 请求选择的 Provider 和模型标识会放在 Context 中；节点只需要调用
    此函数，不需要感知前端请求或环境变量。未显式选择时使用配置中心默认模型。
    """
    provider, model_tier = get_context_model_selection(
        runtime,
        default_provider=default_provider,
        default_model_tier=default_model_tier,
    )
    return get_llm(
        provider=provider,
        model_tier=model_tier,
        temperature=temperature,
        streaming=streaming,
        max_retries=max_retries,
        require_tool_calling=require_tool_calling,
        require_structured_output=require_structured_output,
    )


if __name__ == "__main__":
    async def test() -> None:
        response = await get_llm().ainvoke("中国的首都是哪里？")
        print(response.content)

    asyncio.run(test())
