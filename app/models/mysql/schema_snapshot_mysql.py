"""DW 物理 Schema 快照的 Meta 权威存储，用于启动时的差异检测。"""
from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.models.mysql.base import Base


class SchemaSnapshotMySQL(Base):
    __tablename__ = "schema_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True, comment="内容 SHA-256"
    )
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, comment="完整快照 JSON")
    status: Mapped[str] = mapped_column(
        String(32),
        default="current",
        server_default="current",
        nullable=False,
        index=True,
        comment="current、superseded",
    )
    created_at: Mapped[object] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
