"""智谱 GLM Provider。"""
from app.config.app_config import app_config
from app.core.llm.base import LLMConfigError, ProviderConfig
from app.core.llm.providers.openai_compatible import OpenAICompatibleProvider


class ZhipuProvider(OpenAICompatibleProvider):
    """通过智谱 OpenAI-compatible API 创建 GLM 模型。"""

    def __init__(self) -> None:
        provider_catalog = app_config.llm_catalog.providers.get("zhipu")
        if provider_catalog is None:
            raise LLMConfigError("Provider zhipu 未在 conf/llm_config.yaml 中配置")
        super().__init__(
            ProviderConfig.from_catalog(
                name="zhipu",
                api_key=app_config.zhipu_llm.api_key,
                base_url=app_config.zhipu_llm.base_url,
                provider_catalog=provider_catalog,
            )
        )
