"""金标 SQL 权威资产：MySQL 保存原始资产，Qdrant 仅保存可重建的检索索引。"""
import uuid

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.models.mysql.base import Base


def generate_uuid() -> str:
    return uuid.uuid4().hex


class GoldenSqlMySQL(Base):
    __tablename__ = "golden_sql"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=generate_uuid, comment="确定性资产 ID"
    )
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="业务提问")
    sql: Mapped[str] = mapped_column(Text, nullable=False, comment="金标 SQL")
    pattern: Mapped[str | None] = mapped_column(String(128), comment="计算范式")
    tables: Mapped[list | None] = mapped_column(JSON, default=list, comment="涉及物理表")
    column_deps: Mapped[list | None] = mapped_column(JSON, default=list, comment="字段依赖")
    dialect: Mapped[str | None] = mapped_column(String(32), default="mysql", comment="SQL 方言")
    difficulty: Mapped[str | None] = mapped_column(String(64), comment="复杂度")
    status: Mapped[str] = mapped_column(
        String(32),
        default="active",
        server_default="active",
        nullable=False,
        index=True,
        comment="active、invalidated、deprecated",
    )
    invalid_reason: Mapped[str | None] = mapped_column(Text, comment="失效原因")
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False, comment="版本")
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True, comment="question+sql 内容 Hash"
    )
    created_at: Mapped[object] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[object] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
