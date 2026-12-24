"""复用 Data-Agent 现有 loguru 日志体系，同时保证独立运行测试时可降级。"""

from __future__ import annotations

try:  # 复用 app.core.logging 的格式与 request_id 注入
    from app.core.logging import logger  # type: ignore
except Exception:  # pragma: no cover - 无 .env / 独立测试环境
    from loguru import logger  # type: ignore

__all__ = ["logger"]
