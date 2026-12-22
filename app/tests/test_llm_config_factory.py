"""模型配置中心与 LLMFactory 的 Mock 单元测试。

覆盖：
- conf/llm_config.yaml 加载、默认模型、展示顺序与异常配置校验
- 模型标识 / 旧标识 / API Model ID 解析
- 禁用模型、未知模型、能力不满足时显式失败，不静默切换
- Runtime Context 模型选择与前端选择到后端 API Model ID 的一致性
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from app.config.app_config import LLM_CONFIG_PATH, load_llm_catalog
from app.core.llm import (
    LLMFactory,
    ModelCapabilityError,
    ModelDisabledError,
    ModelNotFoundError,
    get_context_llm,
    get_context_model_selection,
)
from app.core.llm.base import ModelSpec, ProviderConfig
from app.core.llm.providers.openai_compatible import OpenAICompatibleProvider
from app.schemas.chat import QuerySchema


def _base_config() -> dict:
    return {
        "default": {"provider": "deepseek", "model": "flash"},
        "providers": {
            "deepseek": {
                "legacy_aliases": {"old-flash": "flash"},
                "models": [
                    {
                        "key": "flash",
                        "model_id": "deepseek-flash",
                        "display_name": "DeepSeek-V4.1-Flash-1214",
                        "enabled": True,
                        "order": 1,
                    },
                    {
                        "key": "pro",
                        "model_id": "deepseek-v4-pro",
                        "display_name": "DeepSeek-V4-Pro-0813",
                        "enabled": True,
                        "order": 2,
                    },
                ],
            },
            "zhipu": {
                "models": [
                    {
                        "key": "flash",
                        "model_id": "glm-5.3-flash",
                        "display_name": "GLM-5.3-Flash",
                        "enabled": True,
                        "order": 1,
                    },
                    {
                        "key": "flagship",
                        "model_id": "glm-5.4",
                        "display_name": "GLM-5.4",
                        "enabled": True,
                        "order": 2,
                    },
                ]
            },
        },
    }


def _write_yaml(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "llm_config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


# ------------------------- 配置加载与校验 -------------------------

def test_project_config_contains_four_enabled_models_and_default():
    catalog = load_llm_catalog()
    assert catalog.default.provider == "deepseek"
    assert catalog.default.model == "flash"

    deepseek = catalog.providers["deepseek"]
    zhipu = catalog.providers["zhipu"]
    assert [(m.key, m.model_id, m.display_name) for m in deepseek.ordered_models()] == [
        ("flash", "deepseek-flash", "DeepSeek-V4.1-Flash-1214"),
        ("pro", "deepseek-v4-pro", "DeepSeek-V4-Pro-0813"),
    ]
    assert [(m.key, m.model_id, m.display_name) for m in zhipu.ordered_models()] == [
        ("flash", "glm-5.3-flash", "GLM-5.3-Flash"),
        ("flagship", "glm-5.4", "GLM-5.4"),
    ]
    assert all(m.enabled for provider in catalog.providers.values() for m in provider.models)
    assert LLM_CONFIG_PATH.is_absolute()


def test_config_loading_does_not_depend_on_current_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    catalog = load_llm_catalog()
    assert catalog.default.model == "flash"
    assert catalog.providers["zhipu"].models[1].model_id == "glm-5.4"


def test_invalid_default_provider_is_rejected(tmp_path):
    data = _base_config()
    data["default"]["provider"] = "not-exist"
    with pytest.raises(RuntimeError, match="默认 Provider"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_disabled_default_model_is_rejected(tmp_path):
    data = _base_config()
    data["providers"]["deepseek"]["models"][0]["enabled"] = False
    with pytest.raises(RuntimeError, match="禁用"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_missing_default_model_is_rejected(tmp_path):
    data = _base_config()
    data["default"]["model"] = "not-exist"
    with pytest.raises(RuntimeError, match="不存在"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_duplicate_model_key_is_rejected(tmp_path):
    data = _base_config()
    data["providers"]["deepseek"]["models"][1]["key"] = "flash"
    with pytest.raises(RuntimeError, match="模型标识重复"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_duplicate_api_model_id_is_rejected(tmp_path):
    data = _base_config()
    data["providers"]["deepseek"]["models"][1]["model_id"] = "deepseek-flash"
    with pytest.raises(RuntimeError, match="API Model ID 重复"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_empty_api_model_id_is_rejected(tmp_path):
    data = _base_config()
    data["providers"]["deepseek"]["models"][0]["model_id"] = "   "
    with pytest.raises(RuntimeError, match="model_id"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_legacy_alias_must_point_to_existing_model(tmp_path):
    data = _base_config()
    data["providers"]["deepseek"]["legacy_aliases"] = {"old": "missing"}
    with pytest.raises(RuntimeError, match="旧模型标识"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_provider_without_enabled_model_is_rejected(tmp_path):
    data = _base_config()
    for model in data["providers"]["zhipu"]["models"]:
        model["enabled"] = False
    with pytest.raises(RuntimeError, match="至少需要启用一个模型"):
        load_llm_catalog(_write_yaml(tmp_path, data))


def test_missing_config_file_has_clear_error(tmp_path):
    with pytest.raises(RuntimeError, match="不存在"):
        load_llm_catalog(tmp_path / "missing.yaml")


# ------------------------- 模型解析与调用 -------------------------

@pytest.mark.parametrize(
    ("provider", "key", "expected_model_id", "expected_display"),
    [
        ("deepseek", "flash", "deepseek-flash", "DeepSeek-V4.1-Flash-1214"),
        ("deepseek", "pro", "deepseek-v4-pro", "DeepSeek-V4-Pro-0813"),
        ("zhipu", "flash", "glm-5.3-flash", "GLM-5.3-Flash"),
        ("zhipu", "flagship", "glm-5.4", "GLM-5.4"),
    ],
)
def test_factory_resolves_all_configured_models(provider, key, expected_model_id, expected_display):
    _, spec = LLMFactory.resolve_model(provider, key)
    assert spec.model_id == expected_model_id
    assert spec.display_name == expected_display
    assert LLMFactory.model_name(provider, key) == expected_model_id
    assert LLMFactory.display_name(provider, key) == expected_display


def test_factory_available_models_are_ordered_and_only_enabled():
    assert LLMFactory.available_providers() == ["deepseek", "zhipu"]
    assert LLMFactory.available_model_tiers("deepseek") == ["flash", "pro"]
    assert LLMFactory.available_model_tiers("zhipu") == ["flash", "flagship"]


def test_legacy_alias_and_api_model_id_resolve_to_canonical_key():
    assert LLMFactory.resolve_selection("deepseek", "deepseek-v4-flash") == ("deepseek", "flash")
    assert LLMFactory.resolve_selection("deepseek", "deepseek-flash") == ("deepseek", "flash")
    assert LLMFactory.resolve_selection("zhipu", "glm-5.3") == ("zhipu", "flagship")


def test_unknown_provider_or_model_raises_without_fallback():
    with pytest.raises(ModelNotFoundError, match="不支持的模型提供商"):
        LLMFactory.resolve_model("openai", "flash")
    with pytest.raises(ModelNotFoundError, match="不支持模型标识"):
        LLMFactory.resolve_model("deepseek", "missing")


def test_disabled_model_raises_explicit_error():
    provider = OpenAICompatibleProvider(
        ProviderConfig(
            name="fake-disabled",
            api_key="test-key",
            base_url="https://example.invalid",
            model_specs={
                "old": ModelSpec(
                    key="old",
                    model_id="fake-old",
                    display_name="Fake Old",
                    enabled=False,
                )
            },
        )
    )
    LLMFactory.register(provider)
    try:
        with pytest.raises(ModelDisabledError, match="已被禁用"):
            LLMFactory.resolve_model("fake-disabled", "old")
    finally:
        LLMFactory._providers.pop("fake-disabled", None)


def test_create_passes_resolved_api_model_id_and_callback():
    with patch("app.core.llm.providers.openai_compatible.ChatOpenAI") as chat_openai:
        LLMFactory.create(provider="zhipu", model_tier="flagship", streaming=True)

    kwargs = chat_openai.call_args.kwargs
    assert kwargs["model"] == "glm-5.4"
    assert kwargs["streaming"] is True
    assert kwargs["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    callbacks = kwargs["callbacks"]
    assert len(callbacks) == 1
    assert callbacks[0].provider == "zhipu"
    assert callbacks[0].model_id == "glm-5.4"


@pytest.mark.parametrize(
    ("provider", "key", "expected_model_id"),
    [
        ("deepseek", "flash", "deepseek-flash"),
        ("deepseek", "pro", "deepseek-v4-pro"),
        ("zhipu", "flash", "glm-5.3-flash"),
        ("zhipu", "flagship", "glm-5.4"),
    ],
)
def test_create_maps_every_frontend_choice_to_actual_api_model_id(
    provider, key, expected_model_id
):
    with patch("app.core.llm.providers.openai_compatible.ChatOpenAI") as chat_openai:
        LLMFactory.create(
            provider=provider,
            model_tier=key,
            streaming=True,
            require_tool_calling=True,
            require_structured_output=True,
        )
    assert chat_openai.call_args.kwargs["model"] == expected_model_id


def test_unsupported_capability_raises_explicit_error():
    provider = OpenAICompatibleProvider(
        ProviderConfig(
            name="fake-no-stream",
            api_key="test-key",
            base_url="https://example.invalid",
            model_specs={
                "only": ModelSpec(
                    key="only",
                    model_id="fake-only",
                    display_name="Fake Only",
                    supports_streaming=False,
                    supports_tool_calling=False,
                    supports_structured_output=False,
                )
            },
        )
    )
    LLMFactory.register(provider)
    try:
        with pytest.raises(ModelCapabilityError, match="流式输出"):
            LLMFactory.create(provider="fake-no-stream", model_tier="only", streaming=True)
        with pytest.raises(ModelCapabilityError, match="工具调用"):
            LLMFactory.create(
                provider="fake-no-stream", model_tier="only", require_tool_calling=True
            )
        with pytest.raises(ModelCapabilityError, match="结构化输出"):
            LLMFactory.create(
                provider="fake-no-stream", model_tier="only", require_structured_output=True
            )
    finally:
        LLMFactory._providers.pop("fake-no-stream", None)


# ------------------------- Context 与前后端选择一致性 -------------------------

def test_context_selection_uses_request_model_or_config_default():
    runtime = SimpleNamespace(context={"llm_provider": "zhipu", "llm_model_tier": "flagship"})
    assert get_context_model_selection(runtime) == ("zhipu", "flagship")
    assert get_context_model_selection(SimpleNamespace(context={})) == ("deepseek", "flash")


def test_context_llm_uses_request_selection():
    runtime = SimpleNamespace(context={"llm_provider": "deepseek", "llm_model_tier": "pro"})
    sentinel = object()
    with patch("app.core.llm.factory.get_llm", return_value=sentinel) as get_llm_mock:
        assert get_context_llm(runtime, temperature=0.1, streaming=False) is sentinel
    kwargs = get_llm_mock.call_args.kwargs
    assert kwargs["provider"] == "deepseek"
    assert kwargs["model_tier"] == "pro"
    assert kwargs["temperature"] == 0.1


def test_query_schema_defaults_to_configured_default_model():
    request = QuerySchema(query="查询销售额")
    assert (request.provider, request.model_tier) == ("deepseek", "flash")


def test_frontend_choice_to_backend_api_model_id_mapping():
    # 前端下拉框由 available_model_tiers + display_name 生成，选择值形如 provider:key。
    choices = [
        f"{provider}:{tier}"
        for provider in LLMFactory.available_providers()
        for tier in LLMFactory.available_model_tiers(provider)
    ]
    labels = {
        choice: LLMFactory.display_name(*choice.split(":", 1))
        for choice in choices
    }
    assert choices == [
        "deepseek:flash",
        "deepseek:pro",
        "zhipu:flash",
        "zhipu:flagship",
    ]
    assert labels["deepseek:flash"] == "DeepSeek-V4.1-Flash-1214"
    assert labels["deepseek:pro"] == "DeepSeek-V4-Pro-0813"
    assert labels["zhipu:flash"] == "GLM-5.3-Flash"
    assert labels["zhipu:flagship"] == "GLM-5.4"

    for choice in choices:
        provider, key = choice.split(":", 1)
        canonical = LLMFactory.resolve_selection(provider, key)
        assert canonical == (provider, key)


def test_business_code_contains_no_hardcoded_model_version():
    root = Path(__file__).resolve().parents[2]
    forbidden = ("deepseek-v4-flash", "deepseek-v4-pro", "glm-5.3-flash", "glm-5.4")
    source_files = [
        path
        for path in (root / "app").rglob("*.py")
        if "tests" not in path.parts and "__pycache__" not in path.parts
    ] + [root / "web_ui.py"]
    offenders = []
    for path in source_files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(token in text for token in forbidden):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []
