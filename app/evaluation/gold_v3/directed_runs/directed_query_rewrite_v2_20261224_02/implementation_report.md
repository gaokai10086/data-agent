# Query Rewrite V2.0 研发实现报告（directed_query_rewrite_v2_20261224_02）

## 1. 研发目标
在不新增 LangGraph Node、不新增固定 LLM 调用环节、不引入 Redis/向量记忆/长期记忆的前提下，将多轮改写从“仅字符串历史问题”升级为“结构化会话历史 + 确定性查询结果摘要 + 可验证结构化实体引用”，解决多轮追问中结果集继承、排名指代、多维组合绑定与口径保持问题。

## 2. 实现内容
1. **结构化会话存储**（`app/service/conversation_context.py`）
   - 新增 `QueryResultSummary`、`ConversationTurn`；`ConversationHistory` 升级为按 `session_id` 隔离的滑动窗口队列，默认最多保留最近 3 轮，FIFO 淘汰，线程安全，并有全局会话数上限。
   - 兼容旧接口 `append` / `recent`（返回字符串列表）与 `ConversationStore` / `QueryContext`，异动追问与旧测试保持可用。
   - 配置集中在 `app/config/conversation_memory_config.py` 并接入 `AppConfig.conversation_memory`：`max_history_turns=3`、`max_result_entities_per_turn=30`、`max_summary_chars_per_turn=4000`、`max_history_injection_chars=10000`、`max_sessions=10000`，支持环境变量覆盖。
2. **确定性查询结果摘要**（`app/service/query_result_summary.py`）
   - 仅从成功 Data-Agent 结果提取：`resolved_metrics` 口径契约、结果维度、实体（保留原始行顺序、rank 与多维度组合）、SQL 中可可靠识别的时间/筛选条件、原始行数、截断标记、完整性状态与未知项。
   - 错误或未执行结果返回 `None`；空结果是独立 `completeness_status=empty`；截断时保留原始 `row_count` 并标记 `is_truncated`；多窗口 OR 时间条件标记未知而非错误合并。
   - 不保存完整结果集、图表配置、洞察报告或连接对象。
3. **查询结果回流**（`app/service/chat_service.py`）
   - `stream_chat` / `run_once` 统一调用 `_remember_success` → `_record_conversation_turn`，每次请求完成后最多写入一条结构化记录；成功生成摘要，空结果记录 `empty`，失败记录 `failed` 且摘要为空；执行中不提前入史。
   - 保留 `conversation_store` 的成功查询/异动上下文兼容行为。
4. **问题改写升级**（`app/agent/orchestrator/nodes/rewrite_question.py`、`prompts/rewrite_question.prompt`）
   - 输入最近 3 轮原始/改写问题与结果摘要（受独立注入预算限制，超预算显式标注截断）。
   - 单次 LLM 调用输出 `rewritten_query`、`rewrite_status`、`referenced_turn_id`、`referenced_entities`；覆盖条件替换、排名指代、实体集合引用、跨轮引用四种场景与口径/时间/重新排名/防污染/防提示词注入约束。
   - 结构化引用逐项校验必须来自真实历史摘要实体，不可验证时降级为原问题（`degraded`）；无法确定时返回澄清问题，经既有 `intent_detection` → `run_direct_answer` 直接输出澄清，不生成猜测性 SQL。
   - 无历史仍直接透传，不调用 LLM；保留原 `query_rewritten` SSE 事件。
5. **结构化引用下游传递（最小修改）**
   - `OrchestratorState` 增加 `rewrite_status`、`referenced_turn_id`、`referenced_entities`；`run_data_agent` 透传到 `DataAgentState`；`generate_sql.prompt` 增加固定实体引用区块，提示 SQL 限定在固定组合内且用户明确重新排名时忽略。
   - 未新增节点、未重构指标语义层、未改变 Graph 拓扑。
6. **可观测性**
   - `rewrite_question` 与 `ChatService` 记录命中的历史轮数、摘要大小、注入大小、引用 turn_id、实体数量、摘要是否截断、改写前后问题、改写状态、是否降级与校验问题；不打印完整敏感数据集。

## 3. 验证与真实评测
- 离线测试：新增 `app/tests/test_query_rewrite_v2_storage.py`（15 项）与 `app/tests/test_query_rewrite_v2_node.py`（22 项），覆盖滑动窗口、会话隔离、流式/非流式一致、失败/空结果、截断、旧接口兼容、透传、条件替换、排名指代、实体集合组合、跨轮引用、截断澄清、不可验证引用降级、LLM 异常降级、Graph 拓扑与 Data Agent 引用透传；相关回归测试全部通过（详见 `offline_test_results.txt`）。
- 真实模型定向评测：3 个多轮用例（6 轮），`data_query_graph`，真实 `ChatService`；总计 LLM 调用 16 次、Token 52990；结果与限制见 `directed_query_rewrite_report.md`。

## 4. 修改文件清单
- 新增：`app/config/conversation_memory_config.py`、`app/service/query_result_summary.py`、`app/tests/test_query_rewrite_v2_storage.py`、`app/tests/test_query_rewrite_v2_node.py`、`app/evaluation/gold_v3/directed_query_rewrite_runner_v3.py`、`app/evaluation/gold_v3/build_directed_query_rewrite_report_v3.py`
- 修改：`app/config/app_config.py`、`app/service/conversation_context.py`、`app/service/chat_service.py`、`app/agent/orchestrator/state.py`、`app/agent/orchestrator/nodes/rewrite_question.py`、`app/agent/orchestrator/prompts/rewrite_question.prompt`、`app/agent/orchestrator/nodes/intent_detection.py`、`app/agent/orchestrator/nodes/run_direct_answer.py`、`app/agent/orchestrator/nodes/run_data_agent.py`、`app/agent/data_agent/state.py`、`app/agent/data_agent/nodes/generate_sql.py`、`prompts/data_agent/generate_sql.prompt`、`app/agent/orchestrator/tests/run_acceptance_evaluation.py`（仅兼容结构化历史 mock）
