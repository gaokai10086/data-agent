"""DeepSeek Provider。"""
from app.config.app_config import app_config
from app.core.llm.base import LLMConfigError, ProviderConfig
from app.core.llm.providers.openai_compatible import OpenAICompatibleProvider


class DeepSeekProvider(OpenAICompatibleProvider):
    def __init__(self) -> None:
        provider_catalog = app_config.llm_catalog.providers.get("deepseek")
        if provider_catalog is None:
            raise LLMConfigError("Provider deepseek 未在 conf/llm_config.yaml 中配置")
        super().__init__(
            ProviderConfig.from_catalog(
                name="deepseek",
                api_key=app_config.llm.api_key,
                base_url=app_config.llm.base_url,
                provider_catalog=provider_catalog,
            )
        )
