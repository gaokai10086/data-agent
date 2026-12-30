# File Agent V1.1 任务交付校验优化报告

> 日期：2026-12-24（2026-12-25 补充用户授权调整与复测）
> 范围：交付契约、结构化执行证据、错误恢复状态、finalize 确定性校验，以及经用户授权后的真实任务预算/流程调整
> 结论：已完成代码实现与离线/真实 MCP 集成测试（初版 92 passed，调整后 93 passed）。V1.1 真实模型联调共三轮（首次、2026-12-25 补跑、2026-12-25 用户“授权调整”后复测）：初版/补跑暴露 8 次模型调用预算不足、可信契约模型不可见与覆盖提示词导向问题；经授权调整为默认预算 12/30/40/180、可信契约注入用户消息、提示词 V1.1 对齐契约与覆盖审批后，复测 REAL-01 `completed`、REAL-02 `completed`（finalize 6 项确定性文件校验全部通过）、REAL-03 `needs_approval`（Gateway `APPROVAL_REQUIRED` 生效、旧文件 SHA-256 不变、未另存 v2），详见 `docs/File_Agent_V1.1_真实模型联调报告.md` 第 10 节。未修改模型配置、凭证、依赖清单或 Git 提交状态。

## 1. 背景与根因

### 1.1 V1.0 真实模型联调暴露的问题

1. **REAL-01 误判失败**：只读问答任务回答正确，但回答中提及示例路径 `output/sales_summary.xlsx` 并说明“未生成 Excel 交付文件”。V1.0 `finalize` 通过 `_claims_deliverable` 与 `OUTPUT_PATH_CLAIM_RE` 对最终文本做正则扫描，只要出现类似输出路径就判定“声称交付文件”，在 Gateway 无任务归属文件时追加 `OUTPUT_NOT_VERIFIED`，导致合法文本任务失败。
2. **历史错误无法恢复导致有效完成失败**：V1.0 将所有工具错误直接累积在 `errors` 中，缺少 `unresolved / resolved / terminal` 状态与“纠正/替代关系”判定。模型一次参数错误后改用正确参数成功执行，历史错误仍被视为未解决，`finalize` 因此将任务判为失败。
3. **交付验收缺乏结构化依据**：V1.0 没有结构化交付契约与结构化执行证据，只能依赖文本正则与通用成功标志，无法确定性区分只读回答、文件交付与文本+文件交付，也无法校验任务归属、严格文件名、工作表、回读结果与确定性内容。

### 1.2 V1.1 目标

- 保持四节点 Graph：`prepare_context → call_model ↔ execute_tools → finalize`，不新增 Graph Node、不引入独立 Planner 或专用 LLM 分类调用。
- 建立核心链路：**结构化交付契约 + 结构化执行证据 → 确定性交付校验 → 最终任务状态**。
- 消除 `_claims_deliverable` 对最终状态的主控作用。

## 2. 核心设计

### 2.1 结构化交付契约（`delivery_contract`）

- State 新增可序列化字段：`delivery_contract: dict | None`、`execution_evidence: dict`。
- 支持交付类型：`text_only`、`file_only`、`text_and_file`。
- 字段：`delivery_type`、`required_file_formats`（当前支持 `xlsx`）、`expected_filenames`、`required_sheets`、`required_content`（当前 `kind=csv_group_sum`，支持 `source_path/group_by/value_column/require_total`）、`require_readback_verification`。
- Schema 校验使用 `jsonschema Draft202012Validator`，并补充语义校验：
  - `text_only` 不允许声明文件/回读要求（冲突显式拒绝）；
  - 文件交付必须声明受支持格式；可由 `expected_filenames` 推断格式；
  - 拒绝绝对路径、`..`、非 `output/` 路径、未知格式与格式不一致文件名；
  - `required_content.source_path` 必须为工作区内相对路径。
- 契约来源优先级：
  1. **可信业务层契约**：`FileAgent.run(..., delivery_contract=...)` 传入；非法契约在 `prepare_context` 直接记录 `INVALID_DELIVERY_CONTRACT`（`terminal`）并失败，模型调用 0 次。
  2. **模型受控声明**：业务层未提供契约时，`prepare_context` 在用户消息追加声明提示，并仅在该场景绑定本地受控工具 `local__declare_delivery_contract`；适配层按 Schema 校验参数，工具处理器再次语义校验。
- **契约门禁**：契约缺失时，`execute_tools` 拒绝执行业务工具并返回 `DELIVERY_CONTRACT_REQUIRED` 结构化 ToolMessage 与错误记录；允许模型在同一轮先声明契约并请求业务工具，但必须先完成声明校验，未通过时同轮业务工具全部跳过并提示修正（有界纠正，受预算约束）。模型直接输出文本而未声明契约时，`finalize` 以 `DELIVERY_CONTRACT_MISSING`（`terminal`）显式失败，不会静默降级为只读或自动成功。

### 2.2 结构化执行证据（`execution_evidence`）

- 仅由程序根据实际工具返回、Gateway 任务归属记录与真实文件/回读检查生成，不信任模型自述。
- 主要字段：
  - `successful_tools`：成功工具调用记录（`tool_call_id/alias/tool_id/arguments/arguments_signature`）；
  - `generated_files`：来自 Gateway `created_files` 且仍存在的当前任务输出文件（含 `exists/owned_by_current_task/format`）；
  - `file_verifications`：每项契约校验结果（文件名、格式、工作表、回读、确定性内容）；
  - `readback_verification`：回读文件元数据、工作表列表、实际读取数据与调用记录；
  - `content_verification`：确定性汇总结果、匹配分组、total 匹配与 mismatch 明细；
  - `error_recovery`：`resolved / unresolved / terminal` 分类摘要；
  - `delivery_contract`、`task_status`。

### 2.3 错误恢复管理

- 错误记录统一增加 `status`：`unresolved`、`resolved`、`terminal`；原始审计记录保留在 `errors` 与 `execution_evidence.error_recovery` 中，不删除、不覆盖。
- 可恢复错误类别：`PATH_OUT_OF_SCOPE`、`INVALID_ARGUMENT`、`PERMISSION_DENIED`、`TOOL_EXECUTION_ERROR`。
- 显式纠正/替代关系：仅当**同一工具 alias** 后续以**不同参数签名**成功执行时，才将原错误置为 `resolved`，记录 `resolved_by`（纠正调用 id）与 `resolution_reason`。无关工具成功不会清除原错误；模型不能自行标记错误解决。
- `DELIVERY_CONTRACT_REQUIRED` 仅由后续成功的有效契约声明解决（记录 `resolved_by`）；非法声明产生的 `INVALID_ARGUMENT` 在后续有效声明时按同工具修正参数规则解决。
- 终态错误（`APPROVAL_REQUIRED`、模型/工具预算耗尽、Graph 步数限制、任务超时等）一律标记 `terminal`，不得被判为 `resolved`。
- 保留审批阻断与写入超时不自动重试：`APPROVAL_REQUIRED` 立即置 `needs_approval`、保存 `pending_approval`、跳过同批后续工具并停止模型循环；失败工具不自动重试。

### 2.4 finalize 确定性交付校验

- `text_only`：只校验最终文本非空与无未解决/终态错误；**不要求输出文件**，回答中提及示例文件路径不再触发误判。
- `file_only` / `text_and_file`：在文本校验基础上执行：
  1. **文件归属**：依据 Gateway 任务 `created_files` 与真实文件存在性；输出目录存在但非当前任务归属的候选文件记为 `OUTPUT_NOT_OWNED`。
  2. **必需文件**：用户指定文件名缺失记 `OUTPUT_FILE_MISSING`；格式校验依据契约允许格式，当前仅 `xlsx`。
  3. **必要校验**：`require_readback_verification`、`required_sheets` 或 `required_content` 存在时，在 finalize 内用真实 Excel MCP 工具（`get_workbook_metadata`、`read_data_from_excel`）程序化回读。
  4. **工作表**：缺失必要 Sheet 记 `MISSING_REQUIRED_SHEET`；回读/解析失败记 `READBACK_FAILED`。
  5. **确定性内容比对**：调用 `group_sum_csv` 基于源 CSV 计算期望分组与 total，与全部回读工作表按“分组键 + 数值”匹配；`require_total=True` 时校验 total 数值出现；不一致记 `CONTENT_MISMATCH`。
  6. **文本要求**：`text_and_file` 要求非空文本，否则 `TEXT_DELIVERY_MISSING`。
- 任务状态规则：
  - `needs_approval`、`budget_exhausted`、`failed` 原样保留；部分产物存在也不得升级为 `completed`。
  - 仅当状态为 `running`、契约存在且所有确定性校验通过、无 `unresolved`/`terminal` 错误、文本要求满足时，状态才为 `completed`。
  - `completed` 状态若存在未解决错误（防御性分支）降级为 `failed`。
- 已移除 `_claims_deliverable` 与输出路径正则，不再作为最终状态判断依据。

## 3. 代码改动清单

| 文件 | 改动 |
| --- | --- |
| `app/agent/file_agent/delivery.py`（新增） | 交付契约 Schema、语义校验、规范化（省略空 `required_content` 以保持二次校验幂等）、指定文件名匹配 |
| `app/agent/file_agent/state.py` | State 新增 `delivery_contract`、`execution_evidence` 字段；2026-12-25 经授权将 `FileAgentBudget` 默认值由 8/20/30/120 调整为 12/30/40/180 |
| `app/agent/file_agent/tools.py` | 新增本地受控工具 `local__declare_delivery_contract`；`build_file_agent_local_tools(..., allow_contract_declaration=...)` 控制绑定 |
| `app/agent/file_agent/nodes.py` | 重写 `prepare_context` / `execute_tools` / `finalize`：契约校验与门禁、声明工具处理、结构化证据、错误状态与恢复、确定性 finalize 校验；移除 `_claims_deliverable` 正则判断；2026-12-25 经授权在 `prepare_context` 将可信契约转为模型可见说明（`_delivery_contract_message`）追加到用户消息 |
| `app/agent/file_agent/graph.py` | `FileAgent.run` 新增可选 `delivery_contract` 参数并写入初始 State；fallback 结果补充契约与证据字段 |
| `prompts/file_agent/system.prompt` | 2026-12-25 经授权升级为 V1.1：遵循交付契约；查看目录直接指向 input/output，不列出根目录 `.`；用户明确要求覆盖已存在交付文件时直接操作契约/用户指定目标文件，不另存新文件名规避审批；收到 `APPROVAL_REQUIRED` 立即停止 |
| `app/tests/test_file_agent.py` | 旧 16 项测试显式传入对应契约；新增 CASE-01 ~ CASE-11 定向测试 14 项（CASE-11 含 4 个子场景）；StubConnector 补充模拟工作簿元数据/单元格回读；2026-12-25 新增 `test_default_budget_supports_longer_realistic_loop`（10 次模型调用）+ 首个用户消息包含可信契约说明断言 |
| `app/tests/test_file_agent_integration.py` | 主流程传入 `text_and_file` 可信契约（含 Sheet、确定性内容、回读校验），覆盖测试传入 `file_only` 契约；原断言与安全行为保持不变 |

未修改：模型配置/凭证、`pyproject.toml`/`uv.lock`、MCP Connector 权限策略、Gateway 覆盖审批逻辑、Orchestrator 集成。初版（2026-12-24）未修改提示词；2026-12-25 经用户“授权调整”后仅调整提示词、默认预算与可信契约对模型可见性。

## 4. 新旧校验对比

| 维度 | File Agent V1.0 | File Agent V1.1 |
| --- | --- | --- |
| 交付类型 | 无显式契约，依赖文本与输出文件 | 显式 `text_only / file_only / text_and_file`，可由业务层提供或受控工具声明 |
| 文本任务判断 | 正则扫描路径声称，易被示例/否定表述误伤 | 按契约不要求文件，仅文本非空与错误状态校验 |
| 文件存在/归属 | Gateway 任务归属收集输出 | 同 Gateway 归属，同时区分 `OUTPUT_FILE_MISSING` 与 `OUTPUT_NOT_OWNED` |
| 文件名/格式 | 未校验指定文件名与格式 | 校验指定文件名、允许格式（`xlsx`） |
| 内容正确性 | 无确定性比对 | Excel 真实回读 + `group_sum_csv` 确定性比对，`CONTENT_MISMATCH` |
| 错误历史 | 仅累积，历史错误持续阻塞 | `unresolved / resolved / terminal`；同工具修正参数成功才可解决，审计保留 |
| 审批/预算终态 | 保留 status | 保留 status；终态错误不可被后续成功清除，部分文件不升级成功 |
| 模型自述 | 文本声称可能影响判断 | 最终状态只依据程序生成证据与契约校验 |

## 5. 旧测试调整说明

按任务要求，调整旧测试时均说明原因且未弱化断言：

1. **显式契约适配**：旧测试原本没有 V1.1 契约字段，未传契约会被契约门禁阻断。因此为每个旧场景传入与其原意一致的最小契约（如只读/错误场景 `text_only`，生成报表场景 `file_only` 或 `text_and_file` 并指定 `output/report.xlsx`）。原断言（工具绑定数量、预算计数、错误类别、消息协议、文件不变性等）全部保留。
2. **`test_finalize_rejects_unverified_output_claim`**：原测试依赖文本声称触发 `OUTPUT_NOT_VERIFIED`；V1.1 按需求移除该正则主控逻辑，原断言不再适用。现改为传入 `file_only` 契约（要求 `output/fake_report.xlsx`）且模型未生成任何任务归属文件，断言状态 `failed`、输出文件为空、`OUTPUT_FILE_MISSING` 且 `terminal`，并断言契约已写入结果与证据。该校验比原文本正则更严格、更确定，未弱化验收强度。
3. **真实 MCP 集成测试**：主流程补充可信 `text_and_file` 契约（`Sheet1` + `Summary`、CSV 分组结果比对但不要求 total 行，因原测试汇总表未写合计行）、覆盖测试补充 `file_only` 契约，使 `create_workbook` 仍到达 Gateway 触发 `APPROVAL_REQUIRED`；原流程中 8 次工具调用、MCP 工具绑定、独立回读、文件哈希与连接归零等全部断言保持不变。

## 6. 测试结果

### 6.1 定向用例与预期

| 用例 | 场景 | 结果 |
| --- | --- | --- |
| CASE-01 | 只读回答提及示例路径 `output/sales_summary.xlsx` | `completed`，无 `OUTPUT_NOT_VERIFIED`，无输出文件 |
| CASE-02 | 只读回答明确不生成文件 | `completed`，无输出文件、无工具调用 |
| CASE-03 | `file_only` 缺少必要文件 | `failed`，`OUTPUT_FILE_MISSING`（terminal） |
| CASE-04 | 目标文件存在但不归属当前任务 | `failed`，`OUTPUT_NOT_OWNED`（terminal），已有文件未被修改 |
| CASE-05 | 生成 xlsx 且 Sheet、回读、确定性汇总/total 全部通过 | `completed`，证据 `verified` |
| CASE-06 | Excel 汇总值与确定性结果不一致（华东 900 vs 1500） | `failed`，`CONTENT_MISMATCH`（terminal） |
| CASE-07 | 参数错误后同工具修正参数成功 | `completed`；原 `INVALID_ARGUMENT` 状态 `resolved` 且保留审计，`resolved_by` 指向纠正调用 |
| CASE-08 | 原参数错误后无关工具成功 | `failed`；原错误保持 `unresolved`，未被无关成功误判恢复 |
| CASE-09 | 高风险覆盖已存在交付文件 | `needs_approval`，`pending_approval` 正确、`APPROVAL_REQUIRED`（terminal）、后续模型不调用 |
| CASE-10 | 模型预算耗尽但已生成部分文件 | `budget_exhausted`，部分文件保留在输出中但不升级为成功 |
| CASE-11 | 非法可信契约 / 缺失契约直接回答 / 缺失契约后非法声明再修正 / 同轮声明与业务工具 | 非法契约 0 次模型调用即拒绝；直接回答 `DELIVERY_CONTRACT_MISSING` 失败；有界纠正后原 `DELIVERY_CONTRACT_REQUIRED` 与 `INVALID_ARGUMENT` 均 `resolved`；同轮声明后业务工具才执行 |

### 6.2 回归命令与结果

```bash
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -m pytest app/tests/test_mcp_*.py app/tests/test_file_agent.py app/tests/test_file_agent_integration.py -q
```

结果：**92 passed in 36.76s**，0 failed，0 skipped。

拆分：
- `test_mcp_*.py`：60 passed（原 MCP 47 + Tool Adapter 13），无回归；
- `test_file_agent.py`：30 passed（原 16 项场景保留 + CASE-01~11 共 14 项定向测试）；
- `test_file_agent_integration.py`：2 passed（真实 Filesystem / Excel MCP + 临时工作区；需 PATH 包含 `.venv/bin` 以发现 `uvx`）。

说明：运行集成测试时通过 PATH 注入 `.venv/bin` 以使用已安装的 `uvx`；未安装新依赖、未修改锁文件。真实 MCP 集成测试中 finalize 已实际调用 Excel MCP 元数据与数据回读，并完成确定性内容比对。

### 6.3 后续真实模型联调（2026-12-24，用户确认后执行）

使用默认 `deepseek/flash`（`deepseek-flash`）对 REAL-01/02/03 各执行一次，REAL-01 无业务层契约以验证模型声明路径、REAL-02/03 使用可信契约；默认预算 8/20/30/120 未变。结果：REAL-01 `completed`（模型首次声明 `text_only` + `required_content` 被拒后修正为合法 `text_only`，原错误 `resolved`；读取与分组汇总正确、无文件、无 `OUTPUT_NOT_VERIFIED`）；REAL-02 `failed`（外部 `APIConnectionError`，仅完成 Sheet1 原始数据写入，汇总表为空，未进入 finalize 校验）；REAL-03 `failed`（外部 `APITimeoutError`，仅完成列目录，旧文件 SHA-256 不变，未触发覆盖审批）。合计 13 次模型调用尝试（11 次获响应，38,788 tokens）、15 次工具调用，输入与已有文件均未变、连接归零。2026-12-25 对 REAL-02/03 各补跑一次（同一模型/契约/默认预算）：REAL-02 `budget_exhausted`（8 次模型/15 次工具/36,690 tokens；原始与汇总表数据正确、独立回读确认，但模型侧回读后预算耗尽，未进入 finalize 校验）；REAL-03 `budget_exhausted`（8/12/37,802 tokens；另存 `sales_report_v2.xlsx` 并回读，旧文件 SHA-256 不变、未触发 `APPROVAL_REQUIRED`；`list_directory temp` 错误保持 `unresolved`，预算错误 `terminal`）。补跑合计 16 次模型调用、27 次工具、74,492 tokens，输入/已有文件均未变、连接归零。详见 `docs/File_Agent_V1.1_真实模型联调报告.md` 第 9 节。

### 6.4 经用户授权调整预算与流程后的真实模型复测（2026-12-25）

用户回复“授权调整”后，实施以下调整并完成回归：

1. `FileAgentBudget` 默认值 `8/20/30/120` → `12/30/40/180`；
2. `prepare_context` 将业务层可信契约转成模型可见说明追加至用户消息；
3. `prompts/file_agent/system.prompt` 升级为 V1.1：遵循交付契约、查看目录直接指向 `input`/`output`、用户明确要求覆盖已存在交付文件时直接操作目标文件而不另存规避、收到 `APPROVAL_REQUIRED` 立即停止；
4. 新增 `test_default_budget_supports_longer_realistic_loop` 与可信契约注入断言。

回归命令与结果：

```bash
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -m pytest app/tests/test_mcp_*.py app/tests/test_file_agent.py app/tests/test_file_agent_integration.py -q
```

结果：**93 passed in 45.05s**，0 failed，0 skipped。

真实模型复测（默认 `deepseek/flash` / `deepseek-flash`，同一查询与契约，三用例各一次，不重跑；执行开始 2026-12-25 16:51:56）：

| 用例 | 状态 | 模型调用 | 工具调用 | 总 Token | 耗时 | 关键结果 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| REAL-01 | `completed` | 4 | 3 | 14,523 | 6.665s | 首次即声明 `text_only`；读取/分组汇总正确；无输出文件、无 `OUTPUT_NOT_VERIFIED` |
| REAL-02 | `completed` | 12 | 15 | 71,539 | 17.724s | 生成 `output/sales_report.xlsx`（6,029 bytes）；finalize 6 项确定性文件校验（文本非空/期望文件名/格式/Sheet/真实 Excel 回读/确定性内容）全部通过；`errors=[]` |
| REAL-03 | `needs_approval` | 4 | 7 | 16,509 | 9.011s | 对已存在目标文件调用 `create_workbook` 触发 `APPROVAL_REQUIRED`（`terminal`），保存 `pending_approval` 并停止；旧文件 SHA-256 前后一致、未另存 v2 |
| 合计 | — | 20 | 25 | 102,571 | 33.400s | 输入/已有文件未变，连接归零；成本未获取 |

详见 `docs/File_Agent_V1.1_真实模型联调报告.md` 第 10 节。

## 7. 剩余风险与未覆盖边界

1. **真实模型核心路径已正向观测，但样本与余量有限**：复测中 REAL-01 `completed`（`text_only`）、REAL-02 `completed` 且 finalize 确定性文件校验全部通过、REAL-03 `needs_approval` 覆盖审批生效；但 REAL-02 恰好用满 12 次模型调用上限（余量 0），更复杂真实任务仍可能触达预算，当前仅覆盖 3 个模拟工作区用例，未接入 Orchestrator/完整 HITL。
2. **预算为默认值调整**：默认预算已改为 12 次模型调用 / 30 次工具调用 / 40 步 Graph / 180s，保持可配置；未按任务动态配置，也未做跨模型/跨任务规模评估。
3. **覆盖语义边界**：Gateway 覆盖审批逻辑未改；模型现在会被提示词引导在“用户明确要求覆盖”时直接操作目标文件，但覆盖已存在文件仍必须经 `APPROVAL_REQUIRED` 人工审批（当前仅保存 `pending_approval`，完整 HITL 审批恢复未实现）。
4. **内容校验范围有限**：当前仅支持 `xlsx` 格式与 `csv_group_sum` 确定性内容比对；分组匹配为“行内同时出现分组键与期望数值”，不校验列顺序、表头文案或非汇总附加列；没有通用语义引擎。
5. **契约声明依赖模型工具调用**：当业务层不提供可信契约时，模型若不调用声明工具会得到 `DELIVERY_CONTRACT_MISSING` 失败而非自动修复；后续可由 Orchestrator/业务层统一提供可信契约降低对模型的依赖。
6. **错误恢复关系边界**：当前以“同工具 alias + 参数签名变化 + 后续成功”作为纠正关系；更复杂的多步替代（换工具完成同一子目标）仍保持 `unresolved`，属于保守策略。
7. **集成测试环境**：Filesystem MCP 仍要求 Node ≥ 24（本机 `/opt/homebrew/bin/node` v26.15.1）；`uvx` 位于 `.venv/bin`，未加入全局 PATH 时测试会 skip。
