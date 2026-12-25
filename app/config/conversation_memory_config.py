"""会话记忆与查询结果摘要配置（Query Rewrite V2.0）。

集中管理多轮历史窗口、摘要裁剪上限与历史注入预算，避免在业务代码中散落硬编码。
所有字段均可通过环境变量覆盖，未设置时使用默认值：
- CONVERSATION_MAX_HISTORY_TURNS（默认 3）
- CONVERSATION_MAX_RESULT_ENTITIES_PER_TURN（默认 30）
- CONVERSATION_MAX_SUMMARY_CHARS_PER_TURN（默认 4000）
- CONVERSATION_MAX_HISTORY_INJECTION_CHARS（默认 10000）
- CONVERSATION_MAX_SESSIONS（默认 10000）
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class ConversationMemoryConfig:
    """结构化会话历史与结果摘要的容量配置。"""

    max_history_turns: int = 3
    max_result_entities_per_turn: int = 30
    max_summary_chars_per_turn: int = 4000
    max_history_injection_chars: int = 10000
    max_sessions: int = 10_000

    @classmethod
    def from_env(cls) -> "ConversationMemoryConfig":
        return cls(
            max_history_turns=_positive_int_env("CONVERSATION_MAX_HISTORY_TURNS", 3),
            max_result_entities_per_turn=_positive_int_env("CONVERSATION_MAX_RESULT_ENTITIES_PER_TURN", 30),
            max_summary_chars_per_turn=_positive_int_env("CONVERSATION_MAX_SUMMARY_CHARS_PER_TURN", 4000),
            max_history_injection_chars=_positive_int_env("CONVERSATION_MAX_HISTORY_INJECTION_CHARS", 10000),
            max_sessions=_positive_int_env("CONVERSATION_MAX_SESSIONS", 10_000),
        )


def get_conversation_memory_config() -> ConversationMemoryConfig:
    """每次读取环境变量，便于测试隔离与运行期覆盖。"""
    return ConversationMemoryConfig.from_env()
