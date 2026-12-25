"""
================================================================================
模块名称：全系统微服务集中配置解析中心 ⚙️
文件路径：app/config/app_config.py
核心功能：
    1. 基于 Pydantic V2 强契约解析环境变量
    2. 基于文件绝对路径锚定工程根目录，防 CWD 漂移
    3. 支持嵌套命名空间式点号调用 (如 app_config.embedding.zhipu_api_key)
    4. 从 conf/llm_config.yaml 加载并校验非敏感模型配置
================================================================================
"""
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.config.conversation_memory_config import (
    ConversationMemoryConfig,
    get_conversation_memory_config,
)


# 项目根目录：配置文件统一通过绝对路径定位，避免工作目录变化造成加载失败。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LLM_CONFIG_PATH = PROJECT_ROOT / "conf" / "llm_config.yaml"


# ----------------- 1. 结构化配置契约类 -----------------

class LogFileConfig(BaseModel):
    enable: bool = True
    level: str = "INFO"
    path: str = "logs"
    rotation: str = "10 MB"
    retention: str = "7 days"


class LogConsoleConfig(BaseModel):
    enable: bool = True
    level: str = "INFO"


class LoggingConfig(BaseModel):
    file: LogFileConfig = Field(default_factory=LogFileConfig)
    console: LogConsoleConfig = Field(default_factory=LogConsoleConfig)


class DatabaseConfig(BaseModel):
    host: str = "localhost"
    port: int = 3306
    user: str
    password: str
    database: str

    @property
    def url(self) -> str:
        """组装标准 SQLAlchemy 异步/同步连接串"""
        return f"mysql+pymysql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}?charset=utf8mb4"


class QdrantConfig(BaseModel):
    host: str = "localhost"
    port: int = 6333
    embedding_size: int = 1024
    metric_collection: str = "data_agent_metric"
    column_collection: str = "data_agent_column"


class EmbeddingConfig(BaseModel):
    zhipu_api_key: str
    model_name: str = "embedding-3"


class ESConfig(BaseModel):
    host: str = "localhost"
    port: int = 9200
    index_name: str = "data_agent"


# ----------------- LLM 模型配置中心（conf/llm_config.yaml） -----------------

class LLMModelConfig(BaseModel):
    """单个模型的非敏感配置。"""

    key: str
    model_id: str
    display_name: str
    enabled: bool = True
    order: int = 0
    supports_streaming: bool = True
    supports_tool_calling: bool = True
    supports_structured_output: bool = True

    @field_validator("key", "model_id", "display_name")
    @classmethod
    def _strip_and_require_text(cls, value: str, info):
        value = value.strip()
        if not value:
            raise ValueError(f"模型配置字段 {info.field_name} 不能为空")
        return value


class LLMProviderCatalogConfig(BaseModel):
    """一个 Provider 下的模型列表及旧模型标识兼容映射。"""

    models: list[LLMModelConfig]
    legacy_aliases: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_models(self) -> "LLMProviderCatalogConfig":
        if not self.models:
            raise ValueError("至少需要配置一个模型")

        keys = [model.key for model in self.models]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            raise ValueError(f"同一 Provider 内模型标识重复: {', '.join(duplicates)}")

        model_ids = [model.model_id for model in self.models]
        duplicate_ids = sorted({mid for mid in model_ids if model_ids.count(mid) > 1})
        if duplicate_ids:
            raise ValueError(f"同一 Provider 内 API Model ID 重复: {', '.join(duplicate_ids)}")

        if not any(model.enabled for model in self.models):
            raise ValueError("至少需要启用一个模型")

        for alias, target_key in self.legacy_aliases.items():
            alias = alias.strip()
            if not alias:
                raise ValueError("legacy_aliases 中存在空的旧模型标识")
            if alias in keys:
                raise ValueError(f"旧模型标识 {alias} 与当前模型标识冲突")
            if target_key not in keys:
                raise ValueError(
                    f"旧模型标识 {alias} 指向不存在的模型标识 {target_key}"
                )
        return self

    def ordered_models(self) -> list[LLMModelConfig]:
        """按展示顺序返回模型列表（order 升序，其次按 key）。"""
        return sorted(self.models, key=lambda model: (model.order, model.key))


class LLMDefaultConfig(BaseModel):
    provider: str
    model: str

    @field_validator("provider", "model")
    @classmethod
    def _require_non_empty(cls, value: str, info):
        value = value.strip()
        if not value:
            raise ValueError(f"默认模型配置字段 {info.field_name} 不能为空")
        return value


class LLMCatalogConfig(BaseModel):
    """conf/llm_config.yaml 的完整契约。"""

    default: LLMDefaultConfig
    providers: dict[str, LLMProviderCatalogConfig]

    @model_validator(mode="after")
    def _validate_default(self) -> "LLMCatalogConfig":
        if not self.providers:
            raise ValueError("至少需要配置一个 Provider")

        provider_name = self.default.provider.lower()
        provider = self.providers.get(provider_name)
        if provider is None:
            supported = ", ".join(sorted(self.providers))
            raise ValueError(
                f"默认 Provider {self.default.provider} 不存在，当前配置: {supported}"
            )

        model = next(
            (item for item in provider.models if item.key == self.default.model),
            None,
        )
        if model is None:
            supported = ", ".join(item.key for item in provider.ordered_models())
            raise ValueError(
                f"默认模型 {self.default.model} 不存在于 Provider {provider_name}，"
                f"当前配置: {supported}"
            )
        if not model.enabled:
            raise ValueError(
                f"默认模型 {provider_name}/{self.default.model} 处于禁用状态"
            )
        return self


def load_llm_catalog(config_path: Path | None = None) -> LLMCatalogConfig:
    """加载并校验 LLM 模型配置文件。

    默认通过项目根目录绝对路径定位 ``conf/llm_config.yaml``，不受当前工作目录影响。
    配置错误统一抛出带明确上下文的 RuntimeError，不允许静默降级。
    """
    path = Path(config_path) if config_path is not None else LLM_CONFIG_PATH
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.is_file():
        raise RuntimeError(f"LLM 模型配置文件不存在: {path}")

    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RuntimeError(f"LLM 模型配置文件解析失败 ({path}): {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError(f"LLM 模型配置文件格式错误 ({path}): 顶层必须是映射")

    try:
        return LLMCatalogConfig.model_validate(raw)
    except ValidationError as exc:
        raise RuntimeError(f"LLM 模型配置校验失败 ({path}):\n{exc}") from exc


class LLMConfig(BaseModel):
    """DeepSeek 凭证配置；模型列表由 conf/llm_config.yaml 管理。"""

    api_key: str
    base_url: str = "https://api.deepseek.com/v1"


class ZhipuLLMConfig(BaseModel):
    """智谱对话模型凭证配置；模型列表由 conf/llm_config.yaml 管理。"""

    api_key: str
    base_url: str = "https://open.bigmodel.cn/api/paas/v4"


# ----------------- 2. 根配置容器与加载器 -----------------

class AppConfig(BaseModel):
    logging: LoggingConfig
    db_meta: DatabaseConfig
    db_dw: DatabaseConfig
    qdrant: QdrantConfig
    embedding: EmbeddingConfig
    es: ESConfig
    llm: LLMConfig
    zhipu_llm: ZhipuLLMConfig
    llm_catalog: LLMCatalogConfig
    conversation_memory: ConversationMemoryConfig = Field(default_factory=get_conversation_memory_config)

    @classmethod
    def load_from_env(cls, llm_config_path: Path | None = None) -> "AppConfig":
        """从环境变量 + YAML 模型配置创建运行配置；敏感信息只来自环境变量。"""
        required = (
            "DB_META_USER", "DB_META_PASSWORD", "DB_META_DATABASE",
            "DB_DW_USER", "DB_DW_PASSWORD", "DB_DW_DATABASE",
            "ZHIPU_API_KEY", "DEEPSEEK_API_KEY",
        )
        missing = [name for name in required if not os.getenv(name)]
        if missing:
            raise RuntimeError(
                "缺少必要环境变量: " + ", ".join(missing) +
                "。请复制 .env 为 .env 后填写本机凭证。"
            )

        return cls(
            logging=LoggingConfig(
                file=LogFileConfig(
                    enable=os.getenv("LOG_FILE_ENABLE", "true").lower() == "true",
                    level=os.getenv("LOG_FILE_LEVEL", "INFO"),
                    path=os.getenv("LOG_FILE_PATH", "logs"),
                    rotation=os.getenv("LOG_FILE_ROTATION", "10 MB"),
                    retention=os.getenv("LOG_FILE_RETENTION", "7 days"),
                ),
                console=LogConsoleConfig(
                    enable=os.getenv("LOG_CONSOLE_ENABLE", "true").lower() == "true",
                    level=os.getenv("LOG_CONSOLE_LEVEL", "INFO"),
                ),
            ),
            db_meta=DatabaseConfig(
                host=os.getenv("DB_META_HOST", "localhost"),
                port=int(os.getenv("DB_META_PORT", "3306")),
                user=os.environ["DB_META_USER"],
                password=os.environ["DB_META_PASSWORD"],
                database=os.environ["DB_META_DATABASE"],
            ),
            db_dw=DatabaseConfig(
                host=os.getenv("DB_DW_HOST", "localhost"),
                port=int(os.getenv("DB_DW_PORT", "3306")),
                user=os.environ["DB_DW_USER"],
                password=os.environ["DB_DW_PASSWORD"],
                database=os.environ["DB_DW_DATABASE"],
            ),
            qdrant=QdrantConfig(
                host=os.getenv("QDRANT_HOST", "localhost"),
                port=int(os.getenv("QDRANT_PORT", "6333")),
                embedding_size=int(os.getenv("QDRANT_EMBEDDING_SIZE", "1024")),
                metric_collection=os.getenv("QDRANT_METRIC_COLLECTION", "data_agent_metric"),
                column_collection=os.getenv("QDRANT_COLUMN_COLLECTION", "data_agent_column"),
            ),
            embedding=EmbeddingConfig(
                zhipu_api_key=os.environ["ZHIPU_API_KEY"],
                model_name=os.getenv("EMBEDDING_MODEL_NAME", "embedding-3"),
            ),
            es=ESConfig(
                host=os.getenv("ES_HOST", "localhost"),
                port=int(os.getenv("ES_PORT", "9200")),
                index_name=os.getenv("ES_INDEX_NAME", "data_agent"),
            ),
            llm=LLMConfig(
                api_key=os.environ["DEEPSEEK_API_KEY"],
                base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            ),
            zhipu_llm=ZhipuLLMConfig(
                api_key=os.environ["ZHIPU_API_KEY"],
                base_url=os.getenv("ZHIPU_LLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"),
            ),
            llm_catalog=load_llm_catalog(llm_config_path),
            conversation_memory=get_conversation_memory_config(),
        )


# 在配置模块首次导入时加载项目根目录的本机凭证文件。生产环境可直接注入环境变量。
load_dotenv(PROJECT_ROOT / ".env")

# 全局单例实例化暴露
app_config: AppConfig = AppConfig.load_from_env()

# 调用方未显式选择模型时使用的默认配置，唯一来源是 conf/llm_config.yaml。
DEFAULT_LLM_PROVIDER = app_config.llm_catalog.default.provider
DEFAULT_LLM_MODEL = app_config.llm_catalog.default.model


# ----------------- 3. 独立运行自检 -----------------
if __name__ == '__main__':
    print("🚀 正在验证 app_config.py 加载行为...")
    print("✅ 配置来源: 环境变量（本地可使用 .env） + conf/llm_config.yaml")
    print(f"✅ Qdrant 向量维度: {app_config.qdrant.embedding_size}")
    print(f"✅ 智谱 Embedding 模型: {app_config.embedding.model_name}")
    print(f"✅ 默认 LLM: {DEFAULT_LLM_PROVIDER}/{DEFAULT_LLM_MODEL}")
    for provider_name, provider_config in app_config.llm_catalog.providers.items():
        print(f"✅ {provider_name} 模型: {[m.key + '->' + m.model_id for m in provider_config.ordered_models()]}")
    print("\n🎉 app_config 配置模块校验 100% 成功，即插即用！")
