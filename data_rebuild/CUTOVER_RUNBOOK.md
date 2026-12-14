# 正式切换与回滚操作说明

## 切换前检查

1. 使用 `backup_dw.py` 生成逻辑备份，并保存 `.sha256`。
2. 对备份执行 `gzip -t` 或在临时 MySQL 实例恢复一份，验证表数、行数和关键聚合。
3. 使用 `generate_dataset.py` 生成目标版本，记录 `manifest.json` 和 `SHA256SUM`。
4. 在 `dw_test` 等隔离数据库执行 `apply_dw.py`，运行 `run_quality_checks.py` 和 Agent 验收。
5. 确认 Meta 指标仍指向现有六张表和既有口径，确认应用仍只读访问 DW。

## 切换命令

默认命令只加载隔离库，不会碰原 `dw`。

```bash
python3 data_rebuild/scripts/apply_dw.py \
  --database dw_test \
  --dataset data_rebuild/artifacts/dataset_v1
```

只有得到用户明确确认后，才允许对原 `dw` 操作。命令必须显式包含保护开关，脚本会先备份。

```bash
python3 data_rebuild/scripts/apply_dw.py \
  --database dw \
  --dataset data_rebuild/artifacts/dataset_v1 \
  --confirm-dw-write
```

## 回滚

保留切换前的备份文件和 SHA-256。回滚时先停止依赖 DW 的应用写入，再在维护窗口使用经过恢复验证的备份导入 `dw`，随后执行表行数、金额和 Meta Join 检查。当前脚本不自动执行回滚，也不会删除备份。

## 禁止事项

在用户确认前，不执行原 `dw` 的 `DROP`、`TRUNCATE` 或批量 `DELETE`，不清空 `meta`、`data_agent_app`、Qdrant、Elasticsearch 或 Podman 数据卷。
