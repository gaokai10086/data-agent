"""MCP 文件工作区布局与路径安全校验。

目录约定：
    workspace/input   原始输入文件（只读，Agent 不可修改）
    workspace/output  生成的交付文件
    workspace/temp    任务临时文件（按 task_id 隔离）
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.mcp.errors import ErrorCategory, MCPConnectorError
from app.mcp.schemas import WorkspaceConfig

_SAFE_TASK_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SENSITIVE_NAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
}
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".crt", ".keystore")
_SENSITIVE_PREFIXES = (".env.", "credentials.", "secrets.")


def safe_task_segment(task_id: str) -> str:
    """把外部 task_id 映射为安全的单层目录名。"""
    if _SAFE_TASK_SEGMENT_RE.fullmatch(task_id) and task_id not in {".", ".."}:
        return task_id
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:16]
    return f"task-{digest}"


@dataclass(frozen=True)
class ResolvedPath:
    raw: str
    resolved: Path
    zone: str  # input / output / temp
    relative: str
    existed: bool
    is_file: bool
    is_symlink: bool


class WorkspaceLayout:
    def __init__(self, root: Path, config: WorkspaceConfig | None = None) -> None:
        config = config or WorkspaceConfig()
        self._config = config
        self.root = Path(root).expanduser().resolve()
        self.input_dir = (self.root / config.input_dir).resolve()
        self.output_dir = (self.root / config.output_dir).resolve()
        self.temp_dir = (self.root / config.temp_dir).resolve()

    @property
    def config(self) -> WorkspaceConfig:
        return self._config

    def ensure_layout(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.input_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def task_temp_dir(self, task_id: str) -> Path:
        return (self.temp_dir / safe_task_segment(task_id)).resolve()

    def ensure_task_temp(self, task_id: str) -> Path:
        path = self.task_temp_dir(task_id)
        if not path.is_relative_to(self.temp_dir):
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "任务临时目录非法"
            )
        path.mkdir(parents=True, exist_ok=True)
        return path

    def roots_for_scope(self, scope_names: list[str], task_id: str) -> dict[str, Path]:
        """返回该 Server 在当前任务下可访问的 zone -> 根目录。"""
        roots: dict[str, Path] = {}
        for name in scope_names:
            if name == "input":
                roots["input"] = self.input_dir
            elif name == "output":
                roots["output"] = self.output_dir
            elif name == "temp":
                roots["temp"] = self.task_temp_dir(task_id)
        return roots

    def _zone_of(self, resolved: Path, task_id: str) -> tuple[str, Path] | None:
        candidate_dirs = (
            ("input", self.input_dir),
            ("output", self.output_dir),
            ("temp", self.task_temp_dir(task_id)),
        )
        for zone, root in candidate_dirs:
            if resolved == root:
                return zone, root
            if resolved.is_relative_to(root):
                return zone, root
        return None

    @staticmethod
    def _is_sensitive(relative_parts: tuple[str, ...]) -> bool:
        for part in relative_parts:
            lowered = part.lower()
            if lowered.startswith("."):
                return True
            if lowered in _SENSITIVE_NAMES:
                return True
            if lowered.startswith(_SENSITIVE_PREFIXES):
                return True
            if lowered.endswith(_SENSITIVE_SUFFIXES):
                return True
        return False

    def resolve_path(
        self,
        raw_path: str,
        *,
        scope_names: list[str],
        task_id: str,
        allow_zone_root: bool = True,
    ) -> ResolvedPath:
        """解析并校验路径必须位于授权工作区范围内。

        - 相对路径统一相对 workspace 根目录解析（由可信业务层生成，语义确定）。
        - 使用 realpath/resolve 拦截 `..` 路径穿越与符号链接逃逸。
        - 临时目录只能访问 temp/<当前 task_id>，禁止跨任务访问。
        """
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise MCPConnectorError(
                ErrorCategory.INVALID_ARGUMENT, "文件路径参数必须是非空字符串"
            )
        if "\x00" in raw_path:
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "文件路径包含非法空字节"
            )

        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate

        # 先做词法归一，再做真实路径解析（跟随已存在符号链接）。
        normalized = Path(os.path.normpath(str(candidate)))
        try:
            resolved = normalized.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, f"文件路径无法解析: {exc}"
            ) from exc

        # 原始路径本身是符号链接且最终目标逃逸时同样拒绝。
        if normalized.is_symlink():
            link_target = normalized.resolve(strict=False)
            if not link_target.is_relative_to(self.root):
                raise MCPConnectorError(
                    ErrorCategory.PATH_OUT_OF_SCOPE, "禁止通过符号链接访问工作区之外的文件"
                )

        if resolved == self.root:
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "路径必须指向 input/output/temp 子目录"
            )
        if not resolved.is_relative_to(self.root):
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "文件路径越出工作区范围"
            )

        zone_match = self._zone_of(resolved, task_id)
        if zone_match is None:
            # 位于 temp 根目录或其它任务的临时目录
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "文件路径不在当前任务授权的工作区范围内"
            )
        zone, zone_root = zone_match

        allowed_zones = set(scope_names)
        if zone not in allowed_zones:
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE,
                f"Server 未授权访问 {zone} 目录",
            )

        relative_to_zone = resolved.relative_to(zone_root)
        if str(relative_to_zone) == ".":
            if not allow_zone_root:
                raise MCPConnectorError(
                    ErrorCategory.PATH_OUT_OF_SCOPE, "路径不能直接指向授权目录根"
                )
            relative_parts: tuple[str, ...] = ()
        else:
            relative_parts = relative_to_zone.parts

        if self._is_sensitive(relative_parts):
            raise MCPConnectorError(
                ErrorCategory.PATH_OUT_OF_SCOPE, "禁止访问隐藏文件、密钥或敏感配置文件"
            )

        existed = resolved.exists()
        is_file = resolved.is_file() if existed else False
        is_symlink = normalized.is_symlink()
        return ResolvedPath(
            raw=raw_path,
            resolved=resolved,
            zone=zone,
            relative=str(relative_to_zone),
            existed=existed,
            is_file=is_file,
            is_symlink=is_symlink,
        )
