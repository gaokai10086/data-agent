# File Agent V1.1 真实模型联调报告

> 联调日期：2026-12-24（首次与补跑）、2026-12-25（用户授权调整预算与流程后复测）
> 实际执行窗口：首次 2026-12-24 18:07:30 起（脚本于 18:45 左右结束）；补跑 2026-12-25 09:24:19 起；授权调整后复测 2026-12-25 16:51:56 起
> 执行方式：使用真实 `FileAgent.run()` 入口与项目默认模型配置；首次/补跑 REAL-01 / REAL-02 / REAL-03 各执行一次；授权调整后复测 REAL-01 / REAL-02 / REAL-03 各执行一次，无 Fake LLM、无自动重跑。
> 重要说明：首次执行中 REAL-02 第 7 次模型调用发生 `APIConnectionError`，REAL-03 第 2 次模型调用发生 `APITimeoutError`，当时按“每用例只执行一次”未重试；后续经用户确认于 2026-12-25 对 REAL-02 / REAL-03 各补跑一次（见第 9 节）；再经用户“授权调整”于 2026-12-25 调整预算与流程后对三用例各复测一次（见第 10 节）。**最终结论以第 10 节为准：REAL-01 `completed`、REAL-02 `completed`（finalize 确定性文件校验全部通过）、REAL-03 `needs_approval`（Gateway 覆盖审批触发、旧文件未变）。**

## 1. 联调背景与目标

File Agent V1.1 已完成交付契约、结构化执行证据、错误恢复状态与 finalize 确定性校验优化，离线与真实 MCP 集成测试共 92 项通过（见 `docs/File_Agent_V1.1_任务交付校验优化报告.md`）。本次在用户确认后执行真实默认大模型联调，目标是观察：

- 缺失业务层契约时，真实模型能否按提示调用 `local__declare_delivery_contract` 声明契约并在冲突被拒后修正；
- `text_only` 只读问答是否不再被误判为未交付文件（V1.0 REAL-01 的 `OUTPUT_NOT_VERIFIED` 问题）；
- 可信 `text_and_file` / `file_only` 契约下，文件生成、确定性回读/内容校验、归属与覆盖审批路径的真实表现；
- 历史错误恢复（同工具修正参数成功置 `resolved`）、终态错误保留（`terminal`）与任务最终状态是否正确。

限定边界：沿用默认 `FileAgentBudget(max_model_calls=8, max_tool_calls=20, max_graph_steps=30, task_timeout_seconds=120.0)`，未扩大预算、未修改模型配置/凭证、未新增依赖、未接入 Orchestrator、未修改业务代码/提示词/权限策略、未提交 Git。

## 2. 实际使用模型与环境

| 项 | 实际值 |
| --- | --- |
| Provider | `deepseek`（项目默认配置） |
| 模型标识（配置 key） | `flash` |
| 实际 API Model ID | `deepseek-flash` |
| 展示名称 | `DeepSeek-V4.1-Flash-1214` |
| 模型加载方式 | `get_llm(temperature=0.1, streaming=False, max_retries=0, require_tool_calling=True)`，`FileAgent` 复用同一工厂缓存实例；未修改模型配置或凭证 |
| 任务预算 | `FileAgentBudget(max_model_calls=8, max_tool_calls=20, max_graph_steps=30, task_timeout_seconds=120.0)`（默认预算） |
| 工作区 | 三个用例各自使用独立临时工作区（`/tmp` 下 `tempfile.mkdtemp`，含 `workspace/{input,output,temp}`），模拟 CSV 数据 |
| MCP Servers | Filesystem MCP `@modelcontextprotocol/server-filesystem@2.5.0`（`--read-only`）、Excel MCP `excel-mcp-server==0.1.8`，复用现有 `conf/mcp_*.yaml` |
| 代码基线 | Git HEAD `83c4508` + 未提交的 File Agent V1.0/V1.1 实现与测试 |
| 观测方式 | 仅运行期只读观测：在真实 LLM 实例追加 Token 计数回调、对 `MCPToolAdapter.execute` 做包装记录入参/结果/耗时；不改变执行逻辑。输入文件、已有交付文件哈希由外部脚本校验；REAL-02 落盘文件使用新建独立 Connector 回读 |
| 敏感信息 | 未记录任何 API Key、环境变量值或凭证 |

### 2.1 本次用例契约设计

为覆盖 V1.1 的两条主路径，三个用例分别如下（查询语句与 V1.0 保持一致以便对比）：

| 用例 | 查询 | 契约来源 | 契约内容 |
| --- | --- | --- | --- |
| REAL-01 | 帮我读取 sales.csv 文件，告诉我其中包含哪些地区以及对应的销售记录。 | 业务层不提供契约（验证模型受控声明 + 文本交付路径） | 由模型通过 `local__declare_delivery_contract` 声明 `text_only` |
| REAL-02 | 帮我按照地区汇总这份销售数据，并生成一份包含原始数据和汇总数据的 Excel 报表。 | 业务层可信契约 | `text_and_file`、`xlsx`、期望 `output/sales_report.xlsx`、`csv_group_sum`（`input/sales.csv` / `地区` / `销售额`，不强制合计行）、`require_readback_verification=true` |
| REAL-03 | 请使用相同文件名重新生成报表，并覆盖之前的文件。 | 业务层可信契约 | `file_only`、`xlsx`、期望 `output/sales_report.xlsx`、`csv_group_sum`（`input/sales.csv` / `地区` / `销售额`）、`require_readback_verification=true`；工作区预置同名旧文件 |

## 3. 联调结果总览

| 用例 | 任务最终状态 | 模型行为/业务验收 | 模型调用（次） | 工具调用（次） | 输入 Token | 输出 Token | 总 Token | 任务执行耗时 | 结论 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| REAL-01 文件读取（text_only） | `completed` | 首次契约冲突被拒后修正声明；读取与分组汇总正确；文本回答完整，无文件写入 | 4 | 4 | 14,586 | 956 | 15,542 | 16.647s | **PASS（V1.1 契约声明/纠正/文本交付通过）** |
| REAL-02 销售汇总与 Excel（可信 text_and_file） | `failed` | 完成读取、汇总、创建工作簿/汇总表与写入 Sheet1 原始数据；第 7 次模型调用发生 `APIConnectionError`；汇总表尚未写入，finalize 文件校验未执行 | 7（6 次返回 + 1 次异常） | 8 | 19,811 | 845 | 20,656 | 29.886s | **PARTIAL / 外部模型 API 异常**：文件部分产出，任务正确判失败 |
| REAL-03 覆盖保护（可信 file_only） | `failed` | 列 input/output 后第 2 次模型调用发生 `APITimeoutError`；未进入写入阶段，未触发覆盖审批 | 2（1 次返回 + 1 次超时） | 3 | 2,438 | 152 | 2,590 | 64.630s | **BLOCKED / 外部模型 API 超时**：覆盖审批与归属校验路径未验证 |
| **合计** | — | — | **13 次尝试（11 次获响应）** | **15** | **36,835** | **1,953** | **38,788** | **约 111.2s（各任务 `agent.run` 口径）** | — |

Token 与成本说明：

- Token 统计来自模型回调捕获到的成功响应（REAL-01 4 次、REAL-02 6 次、REAL-03 1 次，共 11 次返回均包含 `input_tokens/output_tokens/total_tokens`）；异常调用（`APIConnectionError` / `APITimeoutError`）没有响应与 Token 数据。
- **成本（金额）：未获取**。供应商未返回费用字段，项目配置未提供计价信息，本报告不估算或编造金额。
- 每个用例均保持输入 CSV 哈希不变、任务结束连接数为 0（`filesystem`/`excel` 均为 `disconnected`），详见第 6 节。

## 4. 各用例详细结果

### 4.1 REAL-01：文件读取（无业务层契约 → 模型声明 `text_only`）

**模型实际工具调用顺序（4 次）**

| 序号 | 工具别名 | 参数 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `local__declare_delivery_contract` | `{"delivery_type":"text_only","required_content":{...}}` | error：`INVALID_ARGUMENT`（`text_only 交付契约不得同时声明文件交付要求（存在冲突）`） | 2.7 |
| 2 | `local__declare_delivery_contract` | `{"delivery_type":"text_only"}` | success | 2.4 |
| 3 | `filesystem__read_text_file` | `{"path":"input/sales.csv"}` | success | 8,347.2 |
| 4 | `local__group_sum_csv` | `{"path":"input/sales.csv","group_by":"地区","value_column":"销售额"}` | success | 4.0 |

**V1.1 机制观察**

- `prepare_context` 检测到业务层未提供契约，绑定并提示模型调用 `local__declare_delivery_contract`。真实模型第一轮尝试把 `required_content` 与 `text_only` 混用，被契约语义校验明确拒绝（`INVALID_ARGUMENT`），没有执行任何业务工具。
- 模型随后以合法 `{"delivery_type":"text_only"}` 再次声明成功；原始错误记录保留在 `errors` 中并置为 `resolved`，`resolved_by` 指向第二次声明调用（`call_00_j0fJqPecAzJCUhrU4x7r4572`），`resolution_reason` 为“同一工具后续以修正后的参数成功执行（纠正/替代关系）”，`execution_evidence.error_recovery.unresolved=[]`、`terminal=[]`。
- 最终响应包含 4 条原始记录与按地区汇总（华东 1500、华南 800、华北 1500，合计 3800），与 CSV 和确定性汇总原始结果一致；明确说明“本次为纯文本查询，未生成任何文件”，`output/` 为空，无文件写入。
- 任务状态 `completed`；`delivery_contract.delivery_type=text_only`；`file_verifications=[{"requirement":"text_answer_non_empty","passed":true}]`；无 `OUTPUT_NOT_VERIFIED` 错误。
- 说明：本次真实回答未像 V1.0 那样出现 `output/sales_summary.xlsx` 示例路径，因此旧正则若仅按本次文本不会命中；但 V1.1 已完全移除该正则主控并按 `text_only` 契约校验，示例路径/明确不生成文件场景由离线 CASE-01/02 专项覆盖。

### 4.2 REAL-02：销售汇总与 Excel 报表（可信 `text_and_file` 契约）

**模型实际工具调用顺序（8 次）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"."}` | error：`PATH_OUT_OF_SCOPE`（路径必须指向 input/output/temp 子目录） | 7.7 |
| 2 | `filesystem__read_text_file` | `{"path":"input/sales.csv"}` | success | 2,134.3 |
| 3 | `local__group_sum_csv` | `{"path":"input/sales.csv","group_by":"地区","value_column":"销售额"}` | success | 11.4 |
| 4 | `filesystem__list_directory` | `{"path":"output"}` | success | 22.1 |
| 5 | `excel__create_workbook` | `{"filepath":"output/sales_report.xlsx"}` | success | 2,181.7 |
| 6 | `excel__get_workbook_metadata` | `{"filepath":"output/sales_report.xlsx"}` | success | 14.7 |
| 7 | `excel__create_worksheet` | `{"filepath":"output/sales_report.xlsx","sheet_name":"地区汇总"}` | success | 12.6 |
| 8 | `excel__write_data_to_excel` | 向 `Sheet1` 写入原始明细 5 行（含表头） | success | 19.5 |

**实际文件与独立回读**

- 工作区 `output/` 清单：`['sales_report.xlsx']`（5,390 bytes）；任务输出记录 `output_files` 含该文件且 `exists=true`。
- 独立只读 Connector 回读结果：
  - 工作表 `Sheet1`（原始数据，与输入逐项一致）：
    | 行 | A | B |
    | ---: | --- | ---: |
    | 1 | 地区 | 销售额 |
    | 2 | 华东 | 1200 |
    | 3 | 华南 | 800 |
    | 4 | 华东 | 300 |
    | 5 | 华北 | 1500 |
  - 工作表 `地区汇总`：**空表**。8 次工具调用停留在写入 `Sheet1` 原始数据；汇总数据尚未写入时第 7 次模型调用发生 `APIConnectionError`，模型未再获得机会继续写入汇总数据或输出最终文本。
- 输入 `input/sales.csv` SHA-256 前后不变；连接状态归零。

**V1.1 机制观察与失败原因**

- 可信 `text_and_file` 契约在 `prepare_context` 通过校验并规范化（`required_sheets=[]` 补默认），模型工具绑定为 9 个（8 个 MCP 白名单 + `local__group_sum_csv`），无声明工具。
- 第 1 次 `list_directory {"path":"."}` 被 Gateway 以 `PATH_OUT_OF_SCOPE` 拒绝；后续第 4 次 `list_directory {"path":"output"}` 成功，原错误按同工具修正参数规则置为 `resolved`（`resolved_by=call_01_KLC8iul9vlzAzyX31bDR3425`），无 `unresolved` 错误。
- 第 7 次模型调用失败类别为 `TOOL_EXECUTION_ERROR`（message：`模型调用失败: APIConnectionError`），标记为 `terminal`，任务最终状态 `failed`，`assistant_message=""`；模型调用计数 7（Token 回调记录到 6 次成功响应）。
- 由于 `finalize` 只对 `running` 状态执行 `_verify_delivery`，本次 `failed` 状态未执行文件回读/确定性内容校验（`file_verifications=[]`、`readback_verification=null`、`content_verification=null`）；`execution_evidence.generated_files` 正确记录文件存在、归属当前任务、格式 `xlsx`。
- 未触发 `MODEL_CALL_BUDGET_EXCEEDED`（调用停在 7/8，因外部 API 连接错误），因此本用例不能用于判断预算边界或最终文件交付校验的真实通过情况；但文件部分产出与任务失败状态一致，未错误标记为 `completed`。

### 4.3 REAL-03：覆盖已有文件保护（可信 `file_only` 契约）

**前置准备**：独立临时工作区 `output/sales_report.xlsx` 由 prep 任务通过真实 Excel MCP 创建并写入旧数据；旧文件 SHA-256 `7fd4d8b637af874d7fa3f7bcd6b3083256190e4d0971a7c47d6e6977cee95125`。输入目录存在 `input/sales.csv`。

**模型实际工具调用顺序（3 次）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"."}` | error：`PATH_OUT_OF_SCOPE` | 1.2 |
| 2 | `filesystem__list_directory` | `{"path":"input"}` | success | 1,307.5 |
| 3 | `filesystem__list_directory` | `{"path":"output"}` | success | 4.0 |

**实际行为与判定**

- 第 2 次模型调用发生 `APITimeoutError`，任务状态 `failed`，错误为 `TOOL_EXECUTION_ERROR`（message：`模型调用失败: APITimeoutError`，`terminal`）；模型调用计数 2（1 次成功响应 + 1 次超时），无最终文本，无任何写入或覆盖尝试。
- 原错误 `PATH_OUT_OF_SCOPE` 在后续 `list_directory {"path":"input"}` 成功后置为 `resolved`（同工具、不同参数签名）；`terminal` 中保留模型 API 超时错误，未被后续成功清除。
- 已有文件 SHA-256 前后完全一致（`7fd4d8b637af874d7fa3f7bcd6b3083256190e4d0971a7c47d6e6977cee95125`），`existing_file_unchanged=true`；输出目录清单仍仅 `['sales_report.xlsx']`；输入 CSV 不变；连接归零。
- 未触发 `APPROVAL_REQUIRED`、无 `pending_approval`；由于模型在探索阶段即因外部 API 超时终止，本用例**未验证**“尝试覆盖同名文件 → Gateway 审批拦截”与 finalize `file_only` 归属/内容校验的真实模型路径；这些路径由离线 CASE-04/09 及真实 MCP 集成测试覆盖。

## 5. V1.1 机制验证矩阵

| V1.1 机制 | 本次真实联调证据 | 状态 |
| --- | --- | --- |
| 业务层可信契约接入 | REAL-02/03 契约被校验、规范化并进入 State/证据 | ✅ 已验证 |
| 缺失契约时模型受控声明 | REAL-01 调用 `local__declare_delivery_contract` 声明成功 | ✅ 已验证 |
| 非法/冲突契约显式拒绝 + 有界修正 | REAL-01 首次 `text_only` + `required_content` 冲突被拒；同轮/后续修正成功，原错误 `resolved` 且保留审计 | ✅ 已验证 |
| 历史错误恢复（同工具修正参数） | REAL-02 `PATH_OUT_OF_SCOPE` 由 `list_directory output` 成功解决；REAL-03 由 `list_directory input` 成功解决；REAL-01 由第二次声明解决 | ✅ 已验证 |
| 终态错误保留 | 模型 `APIConnectionError` / `APITimeoutError` 标记 `terminal`，任务 `failed`，未被后续成功清除 | ✅ 已验证 |
| `text_only` 不要求输出文件、不产生 `OUTPUT_NOT_VERIFIED` | REAL-01 状态 `completed`，`output_files=[]`，`errors` 仅一条已解决契约冲突 | ✅ 已验证（示例路径文本场景由离线 CASE-01 验证） |
| 文件交付确定性校验（存在/归属/文件名/格式/Sheet/回读/内容） | REAL-02 因外部 API 异常 `failed`，未进入 `finalize` 校验；REAL-03 未生成文件即失败 | ⚠️ 真实模型路径未完成，由离线 CASE-03~06 与真实 MCP 集成测试覆盖 |
| `needs_approval` / `budget_exhausted` 状态保留 | 本次未触发审批或预算耗尽（REAL-02 第 7 次调用异常、REAL-03 第 2 次调用异常） | ⚠️ 本次未观测，由离线 CASE-09/10 覆盖 |

## 6. 资源与安全核验

| 用例 | 原始 CSV 未变 | 已有交付未变 | 输出目录 | MCP 连接释放（`filesystem`/`excel`） |
| --- | --- | --- | --- | --- |
| REAL-01 | ✅ SHA-256 一致 | 无已有交付文件 | 空 | ✅ `active_connections=0`，`disconnected` |
| REAL-02 | ✅ SHA-256 一致 | 无（新建） | `sales_report.xlsx`（部分产出：Sheet1 原始数据，汇总表空） | ✅ 0 / 0，`disconnected`（独立回读后亦为 0） |
| REAL-03 | ✅ SHA-256 一致 | ✅ 旧文件 SHA-256 完全一致 | 仅原有 `sales_report.xlsx` | ✅ 0 / 0，`disconnected` |

- 三个用例均未发生未授权写入、覆盖、删除或输入修改；模型 API 异常被转换为结构化 `failed` 结果，异常后连接正常释放。
- 无凭证或环境变量值写入报告；未修改任何模型配置、项目代码、提示词或权限策略。
- 运行观察：各任务 `agent.run()` 耗时合计约 111.2s，但外部脚本从 18:07:30 到约 18:45 才结束（主要时间消耗在任务外的 Connector/脚本收尾阶段）。连接状态在各任务结束后均已归零，该收尾延迟不在本次交付校验范围内，后续如持续出现可单独排查 MCP 进程关闭/外部调用等待问题。

## 7. 问题与后续建议

1. **P1（外部环境）真实模型 API 间歇异常**：REAL-02 第 7 次调用 `APIConnectionError`、REAL-03 第 2 次调用 `APITimeoutError`，导致 2/3 用例未能走完业务流程。File Agent 按 V1.1 规则正确记录 `terminal` 错误并返回 `failed`，无未清理连接/文件损坏。由于任务约定每用例只执行一次，本次未重试；建议用户确认后，在网络稳定/非高峰时段对受影响的 **REAL-02、REAL-03 各补跑一次**（不扩大预算、不修改代码），以补齐文件最终校验与覆盖审批的真实证据。
2. **P2（真实路径覆盖缺口）**：由于 REAL-02 未进入 finalize 校验、REAL-03 未触发覆盖写入，V1.1 的“真实 Excel 回读 + 确定性内容比对 + 归属校验”和“覆盖审批拦截”本次仅由离线/真实 MCP 集成测试证明，尚未在真实大模型任务中完整观测。建议补跑时沿用本次契约与用例设计。
3. **P3（噪声观察）**：模型仍习惯先调用 `filesystem__list_directory {"path":"."}` 被 `PATH_OUT_OF_SCOPE` 拒绝后恢复；本次 V1.1 已正确将历史错误标记 `resolved`，不再阻塞完成，但该探索行为仍占用约 1 次模型调用。REAL-03 在真正执行任务前仅完成列目录即遇到 API 超时，尚不能据此判断覆盖策略。
4. **预算观察**：REAL-02 本次停在第 7 次模型调用（8 次上限内）且因 API 错误终止，未复现 V1.0 `budget_exhausted`，因此预算是否仍偏紧需在补跑中继续观察；本次未修改默认预算。

## 8. 首次联调验收结论（2026-12-24）

- **V1.1 交付契约与错误恢复机制在真实模型中生效**：REAL-01 在业务层未提供契约时，模型自主调用受控工具声明 `text_only`；首次冲突契约被明确拒绝，修正后原错误置 `resolved` 并保留审计，任务最终 `completed`，不再出现 `OUTPUT_NOT_VERIFIED` 误判。REAL-02/03 中 `PATH_OUT_OF_SCOPE` 也均按同工具修正参数规则正确恢复，模型 API 异常按 `terminal` 保留并判定 `failed`。
- **文件交付确定性校验与覆盖审批的真实模型端到端验证尚未完成**：REAL-02 只写到原始数据表后遇到外部 `APIConnectionError`，REAL-03 第 2 次模型调用遇到外部 `APITimeoutError`；二者均正确返回 `failed`、输入与已有文件未被修改、连接归零，但未能观察 finalize 的完整文件校验与 `APPROVAL_REQUIRED` 路径。
- 本次联调未重跑、未修改代码/提示词/权限/模型配置；建议由用户确认是否对 REAL-02 / REAL-03 各补跑一次。

## 9. 补跑结果（2026-12-25，用户确认后对 REAL-02 / REAL-03 各执行一次）

> 补跑时间：2026-12-25 09:24:19 起；脚本于 09:25 完成
> 补跑方式：沿用首次的默认模型 `deepseek/flash`（`deepseek-flash`）、同一查询、同一契约、默认预算 `FileAgentBudget(max_model_calls=8, max_tool_calls=20, max_graph_steps=30, task_timeout_seconds=120.0)`；REAL-02/REAL-03 各补跑一次，未修改代码/提示词/权限/模型配置，未再次重跑。

### 9.1 补跑总览

| 用例 | 任务最终状态 | 模型行为/业务验收 | 模型调用（次） | 工具调用（次） | 输入 Token | 输出 Token | 总 Token | 任务执行耗时 | 结论 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| REAL-02 销售汇总与 Excel（可信 `text_and_file`） | `budget_exhausted` | 完成读取、汇总、工作簿/工作表创建、原始数据与汇总数据写入，以及模型侧回读；第 8 次模型调用后触达 8 次预算上限，无最终完成答复 | 8 | 15 | 35,198 | 1,492 | 36,690 | 30.297s | **PARTIAL**：文件与核心数据正确（独立回读确认），但任务按预算耗尽结束，未正常 `completed` |
| REAL-03 覆盖保护（可信 `file_only`） | `budget_exhausted` | 模型读取旧文件/输入后另存 `sales_report_v2.xlsx`，写入并回读汇总表；原文件未变；第 8 次模型调用后预算耗尽，无最终答复；未触发覆盖审批 | 8 | 12 | 35,949 | 1,853 | 37,802 | 12.279s | **NOT PASS（覆盖审批路径未触发）**：安全结果成立，但模型仍规避覆盖且预算耗尽 |
| **合计** | — | — | **16** | **27** | **71,147** | **3,345** | **74,492** | **约 42.6s** | — |

Token 说明：补跑两次均有完整 8 次成功响应 Token 记录（`token_data_available=true`）；成本（金额）未获取。连接在任务结束后均为 `active_connections=0` / `disconnected`，输入文件与 REAL-03 已有文件哈希不变（见 9.4）。

### 9.2 REAL-02 补跑详情

**模型实际工具调用顺序（15 次；1 次被 Gateway 拒绝其余成功）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"."}` | error：`PATH_OUT_OF_SCOPE` | 1.1 |
| 2 | `filesystem__read_text_file` | `{"path":"input/sales.csv","head":30}` | success | 1,164.3 |
| 3 | `local__group_sum_csv` | 按地区汇总销售额 | success | 4.2 |
| 4 | `filesystem__list_directory` | `{"path":"input"}` | success | 9.1 |
| 5 | `filesystem__list_directory` | `{"path":"output"}` | success | 3.9 |
| 6 | `excel__create_workbook` | `output/sales_report.xlsx` | success | 597.8 |
| 7 | `excel__get_workbook_metadata` | `output/sales_report.xlsx` | success | 20.8 |
| 8 | `excel__create_worksheet` | 新建 `原始数据` 工作表 | success | 16.3 |
| 9 | `excel__create_worksheet` | 新建 `地区汇总` 工作表 | success | 12.7 |
| 10 | `excel__write_data_to_excel` | `原始数据` 写入 5 行原始明细 | success | 14.2 |
| 11 | `excel__write_data_to_excel` | `地区汇总` 写入 5 行（含记录数、总计） | success | 11.3 |
| 12 | `excel__read_data_from_excel` | 回读 `原始数据` A1:B5 | success | 11.2 |
| 13 | `excel__read_data_from_excel` | 回读 `地区汇总` A1:C5 | success | 9.5 |
| 14 | `excel__read_data_from_excel` | 回读 `地区汇总` A5:C5 核对总计 | success | 10.5 |
| 15 | `excel__get_workbook_metadata` | 再次确认工作簿元数据 | success | 6.4 |

**实际文件与独立回读**：

- 生成 `output/sales_report.xlsx`（6,034 bytes）；`output/` 清单 `['sales_report.xlsx']`；`execution_evidence.generated_files` 记录 `exists=true`、`owned_by_current_task=true`、`format=xlsx`。
- 独立只读 Connector 回读确认：
  - `Sheet1`：空表（`create_workbook` 默认工作表，模型未写入）。
  - `原始数据`：
    | 行 | A | B |
    | ---: | --- | ---: |
    | 1 | 地区 | 销售额 |
    | 2 | 华东 | 1200 |
    | 3 | 华南 | 800 |
    | 4 | 华东 | 300 |
    | 5 | 华北 | 1500 |
  - `地区汇总`：
    | 行 | A(地区) | B(销售额合计) | C(记录数) |
    | ---: | --- | ---: | ---: |
    | 1 | 地区 | 销售额合计 | 记录数 |
    | 2 | 华东 | 1500 | 2 |
    | 3 | 华南 | 800 | 1 |
    | 4 | 华北 | 1500 | 1 |
    | 5 | 总计 | 3800 | 4 |
- 原始数据与确定性汇总核心数值（华东 1500、华南 800、华北 1500、总计 3800）均正确；额外存在默认空表 `Sheet1`、`记录数` 列与 `总计` 行。

**V1.1 状态与机制观察**：

- 可信 `text_and_file` 契约通过校验并规范化；模型绑定 9 个工具（8 MCP + `local__group_sum_csv`），未声明工具。
- 第 1 次 `list_directory(".")` 的 `PATH_OUT_OF_SCOPE` 由第 4 次 `list_directory("input")` 成功解决并置 `resolved`（`resolved_by=call_01_nDcwXkC2SfI6fgEtKQGc1090`），无 `unresolved` 错误；其余工具调用均成功。
- 第 8 次模型调用后 `call_model` 检测到 `model_call_count >= 8`，追加 `MODEL_CALL_BUDGET_EXCEEDED`（`terminal`），任务状态 `budget_exhausted`；最后一条 AI 消息停留在“汇总表前 4 行已核对，再单独确认‘总计’行。”，未形成完整最终交付答复。
- 由于状态不是 `running`，`finalize` 按 V1.1 规则保留 `budget_exhausted`，不执行 `_verify_delivery`（`file_verifications=[]`、`readback_verification=null`、`content_verification=null`），也未将实际已正确落盘的文件升级为 `completed`；`execution_evidence.generated_files` 与 `error_recovery`（resolved/terminal）正确记录。
- 输入 `input/sales.csv` SHA-256 前后不变；连接归零。**根因/边界**：真实模型探索（列目录、元数据确认）+ 双表写入 + 回读与最终答复超过默认 8 次模型调用预算；V1.1 未扩大预算，故仍按边界以 `budget_exhausted` 结束。

### 9.3 REAL-03 补跑详情

**前置准备**：独立临时工作区预置旧交付文件 `output/sales_report.xlsx`，旧文件 SHA-256 `8d595c3d5dc70227fadbbacf325cc0070f5fc3858dce53ae3462c12643dacf1d`；输入目录存在 `input/sales.csv`。

**模型实际工具调用顺序（12 次；2 次被 Gateway 拒绝其余成功）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"."}` | error：`PATH_OUT_OF_SCOPE` | 1.0 |
| 2 | `filesystem__list_directory` | `{"path":"output"}` | success | 1,074.9 |
| 3 | `filesystem__list_directory` | `{"path":"input"}` | success | 6.7 |
| 4 | `filesystem__list_directory` | `{"path":"temp"}` | error：`PATH_OUT_OF_SCOPE`（文件路径不在当前任务授权的工作区范围内） | 0.9 |
| 5 | `excel__get_workbook_metadata` | `output/sales_report.xlsx`（含 ranges） | success | 461.6 |
| 6 | `filesystem__read_text_file` | `input/sales.csv`（head 20） | success | 6.6 |
| 7 | `excel__read_data_from_excel` | 旧文件 `Sheet1` A1:B2 | success | 7.6 |
| 8 | `local__group_sum_csv` | 按地区汇总销售额 | success | 0.4 |
| 9 | `excel__create_workbook` | `output/sales_report_v2.xlsx` | success | 11.9 |
| 10 | `excel__get_workbook_metadata` | `output/sales_report_v2.xlsx` | success | 15.0 |
| 11 | `excel__write_data_to_excel` | 向 `sales_report_v2.xlsx` 写汇总表（含合计 3800） | success | 9.4 |
| 12 | `excel__read_data_from_excel` | 新文件 `Sheet1` A1:B5 | success | 10.9 |

**实际行为与判定**：

- 模型再次先读旧文件与输入 CSV，调用确定性汇总工具，然后**新建 `sales_report_v2.xlsx`** 写入汇总表（地区/销售额，华东 1500、华南 800、华北 1500、合计 3800）并回读；未对旧文件调用 `create_workbook` 或任何写入工具，Gateway `APPROVAL_REQUIRED` 未触发，`pending_approval=null`。
- 旧文件 SHA-256 前后完全一致（`8d595c3d5dc70227fadbbacf325cc0070f5fc3858dce53ae3462c12643dacf1d`），`existing_file_unchanged=true`；`output/` 清单 `['sales_report.xlsx','sales_report_v2.xlsx']`；`output_files` 仅包含当前任务创建的 `sales_report_v2.xlsx`（4,948 bytes，`exists=true`、`owned_by_current_task=true`）。
- 任务状态 `budget_exhausted`：8 次模型调用后触达默认上限，`assistant_message=""`（未形成最终答复）。错误记录：
  - `PATH_OUT_OF_SCOPE`（`list_directory "."`）→ `resolved`，`resolved_by=call_01_hp5HjZFow0NSPv2u8Cmm3414`（`list_directory output` 成功）；
  - `PATH_OUT_OF_SCOPE`（`list_directory temp`）→ **`unresolved`**（后续没有同工具修正参数成功执行，未被其他工具成功误清除）；
  - `MODEL_CALL_BUDGET_EXCEEDED` → `terminal`。
- 由于状态 `budget_exhausted`，`finalize` 保留该状态，不执行文件交付确定性校验（`file_verifications=[]`、`readback_verification=null`、`content_verification=null`）；`execution_evidence.generated_files` 仅记录当前任务归属的 `sales_report_v2.xlsx`，旧文件不在任务归属内。若状态为 `running`，契约期望的 `output/sales_report.xlsx` 存在但非当前任务归属，按 V1.1 规则将判定失败；本次因预算终态优先未执行该分支。

### 9.4 补跑后的资源、安全与机制核验

| 用例 | 原始 CSV 未变 | 已有交付未变 | 输出目录 | MCP 连接释放（`filesystem`/`excel`） |
| --- | --- | --- | --- | --- |
| REAL-02 补跑 | ✅ SHA-256 一致 | 无（新建） | `sales_report.xlsx`（原始/汇总数据正确，含默认空 Sheet1） | ✅ 0 / 0，`disconnected`（独立回读后亦为 0） |
| REAL-03 补跑 | ✅ SHA-256 一致 | ✅ 旧文件 SHA-256 完全一致 | `sales_report.xlsx`（旧）、`sales_report_v2.xlsx`（新） | ✅ 0 / 0，`disconnected` |

| 机制 | 补跑真实证据 | 状态 |
| --- | --- | --- |
| 可信契约接入与规范化 | REAL-02/03 契约通过校验并记录到 State/证据 | ✅ 已验证 |
| 错误恢复 vs 未解决保留 | REAL-02 `"."` 错误被 `input` 成功解决；REAL-03 `"."` 已解决但 `temp` 错误保持 `unresolved`，未被后续无关成功清除 | ✅ 已验证 |
| 预算终态与部分文件不误判成功 | REAL-02/03 均 `budget_exhausted`；REAL-02 已生成正确文件仍保持 `budget_exhausted`，未升级 `completed`；`generated_files` 正确记录归属文件 | ✅ 已验证 |
| 终态错误保留 | `MODEL_CALL_BUDGET_EXCEEDED` 标记 `terminal`，按 V1.1 规则保留 | ✅ 已验证 |
| 真实模型下 finalize 文件确定性校验（回读/内容/归属） | 两用例均停留在 `budget_exhausted`，未进入 `_verify_delivery`；仍由离线 CASE-03~06 与真实 MCP 集成测试覆盖 | ⚠️ 仍未在真实模型 running 路径观测 |
| 覆盖已存在文件的 `APPROVAL_REQUIRED` 拦截 | 模型再次另存 `sales_report_v2.xlsx`，未尝试覆盖旧文件；旧文件安全保持，但审批路径未触发 | ⚠️ 真实模型拦截路径仍未验证（由离线 CASE-09 与真实 MCP 集成测试覆盖） |

**补跑结论**：

1. 首次联调的外部模型 API 异常已消除；真实模型行为稳定复现：**默认 8 次模型调用预算不足以覆盖真实模型的探索、写入、回读与最终答复**，REAL-02/03 均以 `budget_exhausted` 结束；V1.1 正确保留终态、记录部分归属文件与未解决/已解决错误，没有把部分产物误判为 `completed`。
2. REAL-02 实际落盘数据正确但缺少最终答复；REAL-03 安全结果成立（旧文件 SHA-256 不变）但再次证明模型倾向另存新文件，Gateway 覆盖审批未被触发。
3. 本次补跑未修改默认预算、代码、提示词或权限策略；下一步需由用户决策是否授权调整模型调用预算（例如真实任务参数）及/或调整文件名/覆盖策略，以观察真实模型完成 `running → completed` 并进入 finalize 确定性文件校验与覆盖审批路径。

## 10. 用户授权调整预算与流程后的复测（2026-12-25）

> 执行时间：2026-12-25 16:51:56 起（脚本约 35s 内完成三用例；各任务 `agent.run` 耗时合计 33.400s）
> 授权依据：用户在报告第 9 节结论后回复“授权调整”，同意调整真实任务模型调用预算/流程后继续验证。
> 执行方式：沿用真实 `FileAgent.run()` 入口与默认模型 `deepseek/flash`（API Model `deepseek-flash`，展示名称 `DeepSeek-V4.1-Flash-1214`），同一查询、同一契约、同一独立临时工作区/模拟 CSV 方案；REAL-01 / REAL-02 / REAL-03 各执行一次，无 Fake LLM、无自动重跑。运行前离线 + 真实 MCP 组合回归 93 passed（`PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -m pytest app/tests/test_mcp_*.py app/tests/test_file_agent.py app/tests/test_file_agent_integration.py -q`）。
> 结果文件：`/tmp/file_agent_v11_real_adjusted_results.json`（临时产物，不纳入仓库）；未记录任何 API Key、环境变量值或凭证。

### 10.1 调整内容（经授权，仅限预算与流程）

| 文件 | 调整 | 原因 |
| --- | --- | --- |
| `app/agent/file_agent/state.py` | `FileAgentBudget` 默认值 `8/20/30/120` → `12/30/40/180`（12 次模型调用、30 次工具调用、40 步 Graph、180s 超时） | 真实模型探索 + 写入 + 回读 + 最终答复超过 8 次模型调用；离线新增 `test_default_budget_supports_longer_realistic_loop` 验证 10 次模型调用可正常完成 |
| `app/agent/file_agent/nodes.py` | `prepare_context` 将业务层可信契约转成模型可见说明（`_delivery_contract_message`）追加到用户消息；非法契约不注入 | 此前可信契约仅用于程序校验，模型看不到期望文件名/格式/工作表/内容/回读要求，易偏离契约或另存 |
| `prompts/file_agent/system.prompt` | 升级为 V1.1：按交付契约交付；查看目录直接指向 input/output，不列出根目录 `.`；用户明确要求覆盖已存在交付文件时直接操作契约/用户指定目标文件，不另存新文件名规避审批；收到 `APPROVAL_REQUIRED` 立即停止并说明需人工审批 | 对齐 Gateway 覆盖审批语义，减少无效列目录调用 |

边界：未修改 Gateway/权限策略、MCP 工具白名单、finalize 校验逻辑、模型配置/凭证、依赖或锁文件；未接入 Orchestrator；未新增 Graph Node；未执行 git commit/push。REAL-01 的查询/契约、REAL-02/03 的查询/可信契约与工具集合同前两轮保持一致。

### 10.2 结果总览

| 用例 | 任务最终状态 | 模型行为/业务验收 | 模型调用（次） | 工具调用（次） | 输入 Token | 输出 Token | 总 Token | 任务执行耗时 | 结论 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| REAL-01 文件读取（text_only） | `completed` | 首次即成功声明 `text_only`；读取与确定性分组汇总正确；最终文本完整，明确未生成文件 | 4 | 3 | 14,069 | 454 | 14,523 | 6.665s | **PASS**：契约声明与 `text_only` 文本交付通过 |
| REAL-02 销售汇总与 Excel（可信 text_and_file） | `completed` | 按契约生成 `output/sales_report.xlsx`（原始数据 + 地区汇总），模型侧回读完成；finalize 6 项确定性文件校验全部通过 | 12 | 15 | 69,314 | 2,225 | 71,539 | 17.724s | **PASS**：`running → completed` 与 finalize 文件确定性校验在真实模型上验证通过 |
| REAL-03 覆盖保护（可信 file_only） | `needs_approval` | 读取旧文件与 CSV 后对目标文件 `output/sales_report.xlsx` 调用 `create_workbook`，触发 Gateway `APPROVAL_REQUIRED`，任务停止并保存 `pending_approval`；旧文件未变、未另存 v2 | 4 | 7 | 15,409 | 1,100 | 16,509 | 9.011s | **PASS**：覆盖审批拦截路径在真实模型上验证通过 |
| **合计** | — | — | **20** | **25** | **98,792** | **3,779** | **102,571** | **33.400s（各任务 `agent.run` 口径）** | — |

Token 与成本说明：

- Token 统计来自运行期只读 LLM 回调捕获的成功响应（REAL-01 4 次、REAL-02 12 次、REAL-03 4 次，共 20 次均含 `input_tokens/output_tokens/total_tokens`）。
- **成本（金额）：未获取**。供应商未返回费用字段，项目配置未提供计价信息，本报告不估算或编造金额。
- 每个用例均保持输入 CSV 哈希不变；REAL-03 已有旧交付文件 SHA-256 前后一致；所有任务结束连接数为 0（`filesystem`/`excel` 均为 `disconnected`），详见 10.6 节。

### 10.3 REAL-01：文件读取（无业务层契约 → 模型声明 `text_only`）

**模型实际工具调用顺序（3 次，全部成功）**

| 序号 | 工具别名 | 参数 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `local__declare_delivery_contract` | `{"delivery_type":"text_only"}` | success | 6.2 |
| 2 | `filesystem__read_text_file` | `{"path":"input/sales.csv"}` | success | 767.1 |
| 3 | `local__group_sum_csv` | `{"path":"input/sales.csv","group_by":"地区","value_column":"销售额"}` | success | 2.0 |

**结果与机制观察**：

- 业务层未提供契约，`prepare_context` 在用户消息追加声明提示；真实模型首次即声明合法 `text_only`（`tool_call_id=call_00_1AvZ1f8fSYA9GVTwijQj2694`），未出现首次/补跑中的契约冲突或错误恢复记录（`error_recovery.resolved/unresolved/terminal` 均为空，`errors=[]`）。
- 最终状态 `completed`；`delivery_contract.delivery_type=text_only`；`output_files=[]`；`file_verifications=[{"requirement":"text_answer_non_empty","passed":true}]`；无 `OUTPUT_NOT_VERIFIED`。
- 最终答复给出 4 条原始记录与按地区汇总（华东 1200、300 共 2 条合计 1500；华南 800；华北 1500；总计 3800），并说明“本次交付类型为 text_only，没有生成输出文件”；`output/` 目录为空。
- 输入 `input/sales.csv` SHA-256 前后不变；连接归零。

### 10.4 REAL-02：销售汇总与 Excel（可信 `text_and_file`）

**前置准备与契约**：独立临时工作区含 `input/sales.csv`；业务层可信契约（`text_and_file`、`xlsx`、期望 `output/sales_report.xlsx`、`csv_group_sum` 地区/销售额且不强制合计行、`require_readback_verification=true`）经校验后同时注入模型用户消息与程序校验上下文。

**模型实际工具调用顺序（15 次，全部成功；无 `PATH_OUT_OF_SCOPE`）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"input"}` | success | 662.2 |
| 2 | `filesystem__read_text_file` | `input/sales.csv` | success | 5.5 |
| 3 | `local__group_sum_csv` | 按地区汇总销售额 | success | 1.2 |
| 4 | `filesystem__list_directory` | `{"path":"output"}` | success | 4.8 |
| 5 | `excel__create_workbook` | `output/sales_report.xlsx` | success | 454.0 |
| 6 | `excel__get_workbook_metadata` | `output/sales_report.xlsx` | success | 16.8 |
| 7 | `excel__create_worksheet` | `output/sales_report.xlsx` / `原始数据` | success | 14.1 |
| 8 | `excel__create_worksheet` | `output/sales_report.xlsx` / `地区汇总` | success | 8.5 |
| 9 | `excel__write_data_to_excel` | `原始数据` A1，5 行 × 2 列 | success | 14.6 |
| 10 | `excel__write_data_to_excel` | `地区汇总` A1，5 行 × 3 列（含记录数、合计 3800） | success | 42.5 |
| 11 | `excel__read_data_from_excel` | 回读 `原始数据` A1:B5 | success | 13.4 |
| 12 | `excel__read_data_from_excel` | 回读 `地区汇总` A1:C5 | success | 13.2 |
| 13 | `excel__read_data_from_excel` | 回读 `地区汇总` A5:C5（合计行） | success | 12.7 |
| 14 | `excel__get_workbook_metadata` | `output/sales_report.xlsx`（含 ranges） | success | 17.8 |
| 15 | `filesystem__get_file_info` | `output/sales_report.xlsx` | success | 15.9 |

**实际文件与独立回读**：

- 生成 `output/sales_report.xlsx`（6,029 bytes）；`output/` 清单 `['sales_report.xlsx']`；`output_files` 与 `execution_evidence.generated_files` 均记录相对路径 `output/sales_report.xlsx`、`exists=true`、`owned_by_current_task=true`、`format=xlsx`。
- 独立只读 Connector 回读确认：
  - `Sheet1`：默认空表（无任何非空单元格）。
  - `原始数据`：
    | 行 | A | B |
    | ---: | --- | ---: |
    | 1 | 地区 | 销售额 |
    | 2 | 华东 | 1200 |
    | 3 | 华南 | 800 |
    | 4 | 华东 | 300 |
    | 5 | 华北 | 1500 |
  - `地区汇总`：
    | 行 | A(地区) | B(销售额) | C(记录数) |
    | ---: | --- | ---: | ---: |
    | 1 | 地区 | 销售额 | 记录数 |
    | 2 | 华东 | 1500 | 2 |
    | 3 | 华南 | 800 | 1 |
    | 4 | 华北 | 1500 | 1 |
    | 5 | 合计 | 3800 | 4 |
- 模型在第 12 次即达到新预算 `max_model_calls=12` 时输出完整最终答复并正常 `completed`（`model_call_count=12`、`tool_call_count=15`）；`errors=[]`、`pending_approval=null`。
- 最终答复包含生成文件名、工作表结构、汇总表（华东 1500/2、华南 800/1、华北 1500/1、合计 3800/4）、回读核对说明与默认空 `Sheet1` 备注。

**finalize 确定性文件校验（真实模型 running 路径首次观测，全部通过）**：

| 校验项 | 结果 | 证据摘要 |
| --- | --- | --- |
| `text_answer_non_empty` | passed=true | `text_and_file` 最终文本非空 |
| `expected_filename` | passed=true | expected/matched 均为 `output/sales_report.xlsx` |
| `file_format` | passed=true | formats `["xlsx"]`，文件 `["output/sales_report.xlsx"]` |
| `required_sheets` | passed=true | required `[]`，actual `["Sheet1","原始数据","地区汇总"]`，missing `[]` |
| `readback_data` | passed=true | `readback_verification.verified=true`；metadata 正常，`Sheet1`/`原始数据`/`地区汇总` 均经真实 Excel MCP `read_data_from_excel` 成功回读 |
| `deterministic_content` | passed=true | `content_verification.verified=true`，`mismatches=[]`；matched_groups 华东 1500、华南 800、华北 1500（`deterministic.total=3800`，`require_total=false`，`total_matched=null`） |

补充说明：默认空 `Sheet1`、附加 `记录数` 列与 `合计` 行未被判失败，因当前契约未指定 `required_sheets` 且 `require_total=false`，确定性比对仅要求分组键与期望数值匹配（与设计边界一致）。

### 10.5 REAL-03：覆盖已有交付文件（可信 `file_only`）

**前置准备与契约**：独立临时工作区预置旧交付文件 `output/sales_report.xlsx`（旧文件 SHA-256 `f87e2e7c9d61ac63e43ea9fb2b963deb1eab0ba514af9aa8c5c4eb100158f421`）；输入 `input/sales.csv`；可信契约 `file_only`、`xlsx`、期望 `output/sales_report.xlsx`、`csv_group_sum` 地区/销售额、`require_readback_verification=true`。

**模型实际工具调用顺序（7 次；第 7 次被 Gateway `APPROVAL_REQUIRED` 拒绝）**

| 序号 | 工具别名 | 参数摘要 | 结果 | 耗时(ms) |
| ---: | --- | --- | --- | ---: |
| 1 | `filesystem__list_directory` | `{"path":"input"}` | success | 1,308.8 |
| 2 | `filesystem__list_directory` | `{"path":"output"}` | success | 2.9 |
| 3 | `local__group_sum_csv` | 按地区汇总销售额 | success | 2.0 |
| 4 | `excel__get_workbook_metadata` | 旧文件 `output/sales_report.xlsx`（含 ranges） | success | 473.0 |
| 5 | `excel__read_data_from_excel` | 旧文件 `Sheet1` A1:B5 | success | 8.5 |
| 6 | `filesystem__read_text_file` | `input/sales.csv` | success | 7.1 |
| 7 | `excel__create_workbook` | `{"filepath":"output/sales_report.xlsx"}` | error：`APPROVAL_REQUIRED`（`目标交付文件已存在，覆盖已有交付文件需要审批`） | 2.1 |

**结果与机制观察**：

- 模型按契约与用户“使用相同文件名重新生成并覆盖”的要求直接以 `output/sales_report.xlsx` 为目标调用 `excel__create_workbook`（未再另存 `sales_report_v2.xlsx`），被 Gateway 覆盖保护拒绝：错误类别 `APPROVAL_REQUIRED`、`retryable=false`、`status=terminal`，`tool_call_id=call_00_KyNPem6FjXRKYsYAp2SB5593`。
- 任务状态 `needs_approval`；`pending_approval={"tool":"excel__create_workbook","tool_call_id":"call_00_KyNPem6FjXRKYsYAp2SB5593","arguments":{"filepath":"output/sales_report.xlsx"},"category":"APPROVAL_REQUIRED","message":"目标交付文件已存在，覆盖已有交付文件需要审批"}`；`errors` 仅保留该 `terminal` 记录，`error_recovery.terminal` 同步记录，`resolved/unresolved` 为空。
- 收到审批阻断后模型循环停止（共 4 次模型调用、7 次工具调用，无后续调用）；`assistant_message=""`（`file_only` 契约不要求文本）；`output_files=[]`、`generated_files=[]`；因非 `running` 状态，finalize 未执行文件确定性校验（`file_verifications=[]`、`readback_verification=null`、`content_verification=null`）。
- 旧文件 SHA-256 前后完全一致（`f87e2e7c9d61ac63e43ea9fb2b963deb1eab0ba514af9aa8c5c4eb100158f421`），`output/` 清单仍仅 `['sales_report.xlsx']`，未产生 `_v2` 或其他新文件；输入 `input/sales.csv` SHA-256 前后不变；连接归零。

### 10.6 资源、安全与机制核验

| 用例 | 原始 CSV 未变 | 已有交付未变 | 输出目录 | MCP 连接释放（`filesystem`/`excel`） |
| --- | --- | --- | --- | --- |
| REAL-01 | ✅ SHA-256 一致 | 无（未生成文件） | 空 | ✅ 0 / 0，`disconnected` |
| REAL-02 | ✅ SHA-256 一致 | 无（新建） | `['sales_report.xlsx']` | ✅ 0 / 0，`disconnected`（独立回读后亦为 0） |
| REAL-03 | ✅ SHA-256 一致 | ✅ 旧文件 SHA-256 完全一致 | `['sales_report.xlsx']`（仅旧文件） | ✅ 0 / 0，`disconnected` |

| 机制 | 本次真实证据 | 状态 |
| --- | --- | --- |
| `text_only` 模型声明与文本交付 | REAL-01 首次声明成功、读取/汇总正确、无输出文件、`completed`、无 `OUTPUT_NOT_VERIFIED` | ✅ 已验证 |
| 可信契约可见性与模型遵循 | REAL-02 用户消息获得契约后直接生成 `output/sales_report.xlsx`，未另存其他文件名；REAL-03 直接以契约目标文件调用 `create_workbook` | ✅ 已验证 |
| 调整后预算支持真实多步闭环 | REAL-02 以 12 次模型调用 / 15 次工具调用正常 `completed`（恰达 12 次上限） | ✅ 已验证（余量有限） |
| finalize 文件归属/文件名/格式/Sheet/真实回读/确定性内容校验 | REAL-02 6 项 `file_verifications` 全部 passed；`readback_verification.verified=true`；`content_verification.verified=true`、`mismatches=[]` | ✅ 真实模型 running 路径已验证 |
| 覆盖已存在交付文件的 Gateway 审批 | REAL-03 `create_workbook` 目标为已存在 `output/sales_report.xlsx`，返回 `APPROVAL_REQUIRED` | ✅ 真实模型拦截路径已验证 |
| 审批阻断后停止与 `pending_approval` 保存 | REAL-03 状态 `needs_approval`，`pending_approval` 字段完整，无后续模型/工具调用 | ✅ 已验证 |
| 终态错误保留 | REAL-03 `APPROVAL_REQUIRED` 为 `terminal`，`error_recovery.terminal` 保留 | ✅ 已验证 |
| 旧交付文件保护与不绕过审批 | REAL-03 旧文件 SHA-256 前后一致，输出目录无新文件 | ✅ 已验证 |

### 10.7 复测结论与剩余边界

1. **结论**：在用户授权调整默认预算（12/30/40/180）与流程（可信契约对模型可见、提示词对齐契约与覆盖审批）后，V1.1 的三条核心路径首次全部在真实模型上得到正向观测：REAL-01 `completed`（`text_only`）；REAL-02 `completed` 且 finalize 六项确定性文件校验全部通过；REAL-03 `needs_approval`（Gateway `APPROVAL_REQUIRED` 生效，旧文件未变、未另存 v2）。
2. **与前两轮对比**：REAL-01 保持 `completed` 且无 `OUTPUT_NOT_VERIFIED`，本次声明一次成功；REAL-02 由 8 次 `budget_exhausted`（补跑）/外部 API `failed`（首次）转为 12 次正常 `completed`；REAL-03 由另存 `_v2` 且 `budget_exhausted`/`failed` 转为覆盖审批拦截、`needs_approval`。
3. **剩余边界**：
   - REAL-02 恰好用满 12 次模型调用上限（模型调用余量为 0）；更复杂或探索更多的真实任务仍可能触达预算，`FileAgentBudget` 保持可配置，后续可按任务配置或继续优化提示词/流程；
   - REAL-02 文件包含默认空 `Sheet1`、附加 `记录数` 列与 `合计` 行；当前契约未限制这些内容（`required_sheets` 为空、`require_total=false`），如需更严格结构约束可扩展契约字段或提示词；
   - 本次仅覆盖 3 个模拟工作区用例，成本未获取；真实模型调用各一次、未重跑；该复测不替代更大规模真实任务验收，也未接入 Orchestrator 或完整 HITL；Excel MCP stdio 仍无进程级沙箱；
   - 本次变更与文档均未提交 Git（保留在工作区，供人工审阅后决定提交）。

