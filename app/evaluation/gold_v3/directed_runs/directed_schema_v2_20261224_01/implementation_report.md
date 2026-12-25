# Schema Linking V2.0 研发实现报告

## 1. 目标与范围
针对 V3 定向问题暴露的字段召回/压缩缺陷，实现多源检索证据融合与动态 Schema 压缩：
- 关键词提取稳定顺序；
- 字段唯一标识 `table_name.column_name`，多检索词命中聚合；
- 融合字段语义、Meta 字段名/业务别名/描述、枚举值、已发布指标依赖、表关系、金标 SQL 辅助证据；
- 动态必需字段保护、相关度排序、按候选 Schema 规模动态压缩、必需 JOIN 路径补齐与完整性校验/恢复；
- 完整 Graph 与 Lean Graph 复用同一批节点；不新增 LLM 节点或复杂预算调度器。

## 2. 主要代码变更
- `app/agent/data_agent/nodes/extract_keywords.py`：jieba 权重排序、首现稳定去重，过滤纯数值，保留原问题。
- `app/agent/data_agent/nodes/column_recall.py`：按 `table_name.column_name` 聚合多关键词命中，保留 search_term/score/rank/max_score/hit_count/source/evidence；不新增 Embedding/Qdrant 调用。
- `app/agent/data_agent/nodes/value_recall.py`、`metric_recall.py`、`example_recall.py`：多命中证据聚合与稳定排序，沿用既有调用次数。
- `app/agent/data_agent/schema_evidence.py`（新增）：纯函数多源证据融合与相关度计算；显式业务别名/字段名/枚举/指标核心依赖/必需 JOIN 字段作为强证据；指标维度、描述、金标 SQL 为弱/辅助证据；金标 SQL 永不单独标记必需。
- `app/agent/data_agent/nodes/merge_retrieved_info.py`：字段去重聚合；值证据合并；修复指标选择为显式名称/别名/metric_key 匹配（无匹配不再盲目取向量 top1）；Meta 补齐主外键、指标必需字段、显式业务别名/展示/城市字段与金标辅助候选；返回 `schema_evidence`。
- `app/agent/data_agent/nodes/filter_table_info.py`：动态必需字段集合（业务别名/指标/枚举/展示/城市/必需 JOIN 路径及路径表主外键）；非必需字段按多源证据相关度排序；按候选 Schema 规模动态预算（小 Schema 不破坏性压缩，中等/大 Schema 动态裁剪）；必需 JOIN 路径补齐；压缩后完整性检查；必需字段丢失优先从压缩前候选 Schema 恢复，无法恢复抛 `SchemaCompletenessError` 并带压缩详情；输出 `schema_compression_info` 及快照/证据/保留删除原因/恢复状态。
- `app/agent/data_agent/state.py`：补充 Schema Linking 可观测字段（NotRequired）与指标 `relevant_columns`。
- `app/evaluation/gold_v3/directed_runner_v3.py`（新增）：运行期强制 Orchestrator 子图引用为 `query_graph.py:data_query_graph`，保留改写/会话/多轮历史；采集实际 Graph、节点 trace、LLM 调用、Schema 快照并校验展示节点未执行。
- `app/tests/test_schema_linking_v2_unit.py`（新增）：10 个离线测试覆盖全部要求场景。

## 3. 关键契约
- 字段唯一 ID：`table_name.column_name`。
- 证据记录：`sources`、`required`、`required_reasons`、`relevance_score`、`semantic_max_score`、`semantic_hit_count`、`semantic_best_rank`、`search_terms`、`evidence`、`enum_values`。
- 压缩结果：`schema_compression_info` 包含 before/after schema、mode、schema_size、compression_ratio、required_fields、required_join_paths、missing_required_fields、recovery、field_evidence、retention_decisions、metadata_warnings。
- 异常策略：压缩后必需字段或必需 JOIN 路径缺失且无法从压缩前候选 Schema 恢复时显式抛 `SchemaCompletenessError`，不静默进入 SQL 生成。

## 4. 回归与评测
- 离线测试：`python -m unittest app.tests.test_schema_linking_v2_unit -v`，10/10 通过。
- 定向真实模型评测：Run `directed_schema_v2_20261224_01`，10/10 完成；详见 `directed_evaluation_report.md` 与原始结果。
- 未修改 V1/V2/V3 原始评测资产与生产 golden_sql/Qdrant 示例；未执行 git commit/push。
