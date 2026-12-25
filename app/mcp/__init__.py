"""Data-Agent 公共 MCP Connector 基础设施（V1.0）。"""

from app.mcp.connector import MCPConnector
from app.mcp.errors import ErrorCategory, MCPConfigError, MCPConnectorError
from app.mcp.tool_adapter import (
    FILE_AGENT_V1_TOOL_IDS,
    MCPToolAdapter,
    ToolBinding,
)
from app.mcp.schemas import (
    ApprovalDecision,
    ApprovalRequest,
    DiscoveryResult,
    PermissionLevel,
    ServerConfig,
    ServerState,
    ServerStatus,
    ToolCallContext,
    ToolCallError,
    ToolCallResult,
    ToolDefinition,
)

__all__ = [
    "ApprovalDecision",
    "ApprovalRequest",
    "DiscoveryResult",
    "ErrorCategory",
    "FILE_AGENT_V1_TOOL_IDS",
    "MCPConfigError",
    "MCPConnector",
    "MCPConnectorError",
    "MCPToolAdapter",
    "PermissionLevel",
    "ServerConfig",
    "ServerState",
    "ServerStatus",
    "ToolCallContext",
    "ToolCallError",
    "ToolBinding",
    "ToolCallResult",
    "ToolDefinition",
]
