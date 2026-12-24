"""MCP Connector 统一错误类型定义。"""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCategory(str, Enum):
    """工具调用失败时必须区分的错误类别。"""

    SERVER_UNAVAILABLE = "SERVER_UNAVAILABLE"
    CONNECTION_TIMEOUT = "CONNECTION_TIMEOUT"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    PATH_OUT_OF_SCOPE = "PATH_OUT_OF_SCOPE"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    TOOL_EXECUTION_ERROR = "TOOL_EXECUTION_ERROR"
    TOOL_TIMEOUT = "TOOL_TIMEOUT"


class MCPConfigError(ValueError):
    """MCP Server / 权限配置校验失败。"""


class MCPConnectorError(Exception):
    """连接器内部可预期的分类异常。"""

    def __init__(
        self,
        category: ErrorCategory,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.details = details or {}
