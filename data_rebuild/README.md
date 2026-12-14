# DW 业务数仓重建准备包（v2）

本目录只负责生成和验收隔离数据，默认不会连接或写入现有 `dw`。正式切换脚本要求显式传入 `--confirm-dw-write`，当前任务未执行该操作。

## 推荐流程

```bash
# 1. 生成 2025-01 至 2026-12 的 CSV（约 42 万订单，固定随机种子可复现）
python3 data_rebuild/scripts/generate_dataset.py --output data_rebuild/artifacts/dataset_v2

# 2. 独立做数据层对账、外键与规模检查
python3 data_rebuild/scripts/run_quality_checks.py --dataset data_rebuild/artifacts/dataset_v2 --require-target-scale

# 3. 生成 50 条问数金标与 21 个异动场景真值（金额全部来自生成文件，SQL 可独立对账）
python3 data_rebuild/scripts/generate_test_assets.py --dataset data_rebuild/artifacts/dataset_v2

# 4. 备份现有 dw（只读导出，不清理原库）
python3 data_rebuild/scripts/backup_dw.py --output data_rebuild/artifacts/dw_backup.sql

# 5. 仅在用户明确确认后，创建隔离库并导入
python3 data_rebuild/scripts/apply_dw.py --database dw_test --dataset data_rebuild/artifacts/dataset_v2
```

`apply_dw.py` 默认拒绝 `dw` 目标。写入原库必须同时使用 `--database dw --confirm-dw-write`。

## v2 相比 v1 的关键改进

- 门店维度可控：20 城 × 6 店 = 120 家，每城 2 自营 + 2 商城 + 1 旗舰 + 1 加盟，四级下钻路径可精确定位。
- 异动事件按「目标月 + 维度子句」注入，11 个事件分别落在 2026-01 至 2026-11 各一个月，互不污染。
- 同门店同自然月使用同一随机种子，2025-X 与 2026-X 订单结构一致，同比差异只来自事件，噪声不再稀释异动信号。
- 新门店 2026-12 开业，作为业务事件保留但不污染 1–11 月异动场景。
- 环比、同比方向相反、变化不明显、无数据、零基期等场景由标准答案从最终数据派生。

## 目录约定

- `scripts/generate_dataset.py` 固定随机种子生成六张现有表结构对应的 CSV，并注入可解释的渠道、区域、城市、门店和商品事件。
- `scripts/run_quality_checks.py` 对 CSV 做覆盖、外键、金额、重复订单和规模检查。
- `scripts/generate_test_assets.py` 生成 50 条问数测试和 21 个异动场景真值。标准答案文件不在应用检索目录中。
- `scripts/backup_dw.py` 生成 `mysqldump` 备份并计算 SHA-256。
- `scripts/apply_dw.py` 只在显式确认后操作指定数据库。
- `sql/schema.sql` 与当前六张表兼容，未新增正式业务表。
- `artifacts/` 是本地生成产物目录，按版本保存并在提交前清理大 CSV。
