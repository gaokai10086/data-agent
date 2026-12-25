"""初始化智能问数项目所需的 Meta 数据库表结构。"""
import asyncio

from sqlalchemy import text

from app.clients.mysql_client import meta_client_manager
from app.models.mysql import (  # noqa: F401，导入以注册全部 ORM 模型
    ColumnInfoMySQL,
    ColumnMetricMySQL,
    ColumnSemanticDraftMySQL,
    GoldenSqlMySQL,
    MetricExampleMySQL,
    MetricInfoMySQL,
    SchemaSnapshotMySQL,
    TableInfoMySQL,
    TableRelationMySQL,
)
from app.models.mysql.base import Base


async def _ensure_column_info_value_type(connection) -> bool:
    """为已存在的 column_info 表补 value_type 列；新表由 create_all 创建时已包含。"""
    exists = await connection.execute(
        text("""
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = DATABASE()
              AND table_name = 'column_info'
              AND column_name = 'value_type'
        """)
    )
    if exists.scalar():
        return False
    await connection.execute(
        text("""
            ALTER TABLE column_info
            ADD COLUMN value_type VARCHAR(16) NOT NULL DEFAULT 'open'
            COMMENT '取值类型：closed=封闭枚举（人工维护值），open=开放枚举（模型推导）'
        """)
    )
    return True


async def _ensure_metric_info_decomposition(connection) -> bool:
    """旧库幂等补列；不修改现有指标内容。MySQL DDL 会隐式提交。"""
    exists = await connection.execute(text("""
        SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = 'metric_info'
          AND column_name = 'decomposition'
    """))
    if exists.scalar():
        return False
    await connection.execute(text("""
        ALTER TABLE metric_info ADD COLUMN decomposition JSON NULL
        COMMENT '结构化分析拆解关系；不替代 formula 取数公式'
    """))
    return True


async def _ensure_column(connection, table: str, column: str, ddl: str) -> bool:
    """通用幂等补列：已存在返回 False，否则执行 DDL 并返回 True。"""
    exists = await connection.execute(text("""
        SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = DATABASE()
          AND table_name = :table
          AND column_name = :column
    """), {"table": table, "column": column})
    if exists.scalar():
        return False
    await connection.execute(text(ddl))
    return True


async def _ensure_lifecycle_columns(connection) -> list[str]:
    """为逻辑失效改造幂等补齐 status/dropped_at/invalid_reason 列。"""
    added: list[str] = []
    columns = [
        (
            "table_info", "status",
            "ALTER TABLE table_info ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'active' COMMENT '生命周期状态：active、dropped'",
        ),
        (
            "table_info", "dropped_at",
            "ALTER TABLE table_info ADD COLUMN dropped_at DATETIME NULL COMMENT '逻辑失效时间'",
        ),
        (
            "column_info", "status",
            "ALTER TABLE column_info ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'active' COMMENT '生命周期状态：active、dropped'",
        ),
        (
            "column_info", "dropped_at",
            "ALTER TABLE column_info ADD COLUMN dropped_at DATETIME NULL COMMENT '逻辑失效时间'",
        ),
        (
            "table_relation", "status",
            "ALTER TABLE table_relation ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'active' COMMENT '生命周期状态：active、dropped'",
        ),
        (
            "metric_info", "invalid_reason",
            "ALTER TABLE metric_info ADD COLUMN invalid_reason TEXT NULL COMMENT 'Schema 变更导致指标失效时的原因'",
        ),
        (
            "metric_info", "implementations",
            "ALTER TABLE metric_info ADD COLUMN implementations JSON NULL COMMENT '指标多计算口径集合；为空时按原有单口径字段工作'",
        ),
        (
            "metric_info", "default_implementation",
            "ALTER TABLE metric_info ADD COLUMN default_implementation VARCHAR(128) NULL COMMENT '多口径指标的默认实现标识'",
        ),
        (
            "table_relation", "cardinality",
            "ALTER TABLE table_relation ADD COLUMN cardinality VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN' COMMENT '关系基数：ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN'",
        ),
    ]
    for table, column, ddl in columns:
        if await _ensure_column(connection, table, column, ddl):
            added.append(f"{table}.{column}")
    return added


async def init_meta_database() -> None:
    """幂等创建 Meta 表；已存在的表不会被删除或覆盖。"""
    print("🚀 正在初始化 Meta 数据库表结构...")
    meta_client_manager.init()
    try:
        if meta_client_manager.engine is None:
            raise RuntimeError("Meta 数据库连接池初始化失败")
        async with meta_client_manager.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            added = await _ensure_column_info_value_type(connection)
            decomposition_added = await _ensure_metric_info_decomposition(connection)
            lifecycle_added = await _ensure_lifecycle_columns(connection)
        print("✅ Meta 数据库表结构初始化完成。")
        if added:
            print("   已为 column_info 补充 value_type 列，历史数据默认为 open。")
        if decomposition_added:
            print("   已为 metric_info 补充 decomposition 列，历史指标默认无拆解配置。")
        if lifecycle_added:
            print(f"   已补充逻辑失效列：{', '.join(lifecycle_added)}。")
        print(
            "   已确保存在：table_info、column_info、column_semantic_draft、table_relation、"
            "metric_info、column_metric、metric_example、schema_snapshot、golden_sql"
        )
    finally:
        await meta_client_manager.close()


if __name__ == "__main__":
    asyncio.run(init_meta_database())
