"""DW 物理 Schema 只读快照与差异对比入口。

用法：
  python -m app.scripts.snapshot_dw_schema snapshot [-o 输出路径]
  python -m app.scripts.snapshot_dw_schema diff --base 旧快照.json --target 新快照.json
  python -m app.scripts.snapshot_dw_schema diff --base 旧快照.json --live

所有数据库操作只读 information_schema，不写入 DW 与 Meta。
"""
import argparse
import asyncio
import sys
from pathlib import Path

from app.config.app_config import PROJECT_ROOT, app_config
from app.core.datasource.mysql_connector import MySQLConnector
from app.core.datasource.schema_snapshot import (
    SchemaDiff,
    SchemaSnapshot,
    compute_schema_hash,
    diff_schemas,
)
from app.service.schema_snapshot_service import SchemaSnapshotService


def _connector() -> MySQLConnector:
    return MySQLConnector(
        host=app_config.db_dw.host,
        port=app_config.db_dw.port,
        user=app_config.db_dw.user,
        password=app_config.db_dw.password,
        database=app_config.db_dw.database,
    )


async def _capture_live() -> SchemaSnapshot:
    connector = _connector()
    try:
        return await SchemaSnapshotService(connector).capture()
    finally:
        await connector.close()


def _default_snapshot_dir() -> Path:
    return PROJECT_ROOT / "data" / "schema_snapshots"


def _safe_timestamp(iso_time: str) -> str:
    return (
        iso_time.replace(":", "").replace(".", "").replace("+", "").replace("-", "")
    )


async def cmd_snapshot(args: argparse.Namespace) -> int:
    snapshot = await _capture_live()
    output = Path(args.output) if args.output else (
        _default_snapshot_dir()
        / f"schema_{snapshot.database}_{_safe_timestamp(snapshot.captured_at)}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
    column_count = sum(len(t.columns) for t in snapshot.tables)
    print("✅ DW Schema 快照已保存（只读）：")
    print(f"   路径：{output}")
    print(f"   数据库：{snapshot.database}")
    print(f"   表：{len(snapshot.tables)}，字段：{column_count}，外键：{len(snapshot.foreign_keys)}")
    print(f"   内容 Hash：{compute_schema_hash(snapshot)}")
    return 0


def _load_snapshot(path: Path) -> SchemaSnapshot:
    return SchemaSnapshot.model_validate_json(path.read_text(encoding="utf-8"))


def render_diff(diff: SchemaDiff) -> str:
    lines = ["[Schema Diff]"]
    lines.append(f"旧 Hash：{diff.old_hash}")
    lines.append(f"新 Hash：{diff.new_hash}")
    lines.append(f"是否变化：{'是' if diff.changed else '否'}")
    lines.append(f"新增表：{', '.join(diff.tables_added) if diff.tables_added else '无'}")
    lines.append(f"删除表：{', '.join(diff.tables_deleted) if diff.tables_deleted else '无'}")
    lines.append(
        "修改表："
        + ("; ".join(f"{c.table}（{'; '.join(c.details)}）" for c in diff.tables_modified)
           if diff.tables_modified else "无")
    )
    lines.append(
        "新增字段："
        + ("; ".join(f"{c.table}.{c.column}" for c in diff.columns_added)
           if diff.columns_added else "无")
    )
    lines.append(
        "删除字段："
        + ("; ".join(f"{c.table}.{c.column}" for c in diff.columns_deleted)
           if diff.columns_deleted else "无")
    )
    lines.append(
        "修改字段："
        + ("; ".join(
            f"{c.table}.{c.column}（{'; '.join(c.details)}）" for c in diff.columns_modified
        ) if diff.columns_modified else "无")
    )
    lines.append(
        "约束变化："
        + ("; ".join(
            f"{c.table}[{c.kind}] {c.change_type}（{'; '.join(c.details)}）"
            for c in diff.constraints_changed
        ) if diff.constraints_changed else "无")
    )
    return "\n".join(lines)


async def cmd_diff(args: argparse.Namespace) -> int:
    base = _load_snapshot(Path(args.base))
    if args.live:
        target = await _capture_live()
    else:
        target = _load_snapshot(Path(args.target))
    diff = diff_schemas(base, target)
    if args.json:
        print(diff.model_dump_json(indent=2))
    else:
        print(render_diff(diff))
    return 0 if not diff.changed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="DW 物理 Schema 只读快照与差异对比",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    snapshot_parser = sub.add_parser("snapshot", help="采集并保存当前 DW Schema 快照")
    snapshot_parser.add_argument("-o", "--output", help="快照 JSON 输出路径")
    snapshot_parser.set_defaults(func=cmd_snapshot)

    diff_parser = sub.add_parser("diff", help="比较两个快照或快照与当前 DW")
    diff_parser.add_argument("--base", required=True, help="基线快照 JSON 路径")
    group = diff_parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--target", help="对比目标快照 JSON 路径")
    group.add_argument("--live", action="store_true", help="与当前 DW 实时 Schema 对比")
    diff_parser.add_argument("--json", action="store_true", help="以 JSON 输出差异结果")
    diff_parser.set_defaults(func=cmd_diff)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
