# File Agent V1.0 测试报告

> 测试日期：2026-12-24
> 范围：MCP Tool Adapter、File Agent V1.0 Graph、本地确定性 CSV 汇总、离线单元测试与真实 Filesystem/Excel MCP 集成测试。
> 说明：本次测试使用模拟模型决策（Scripted Fake LLM），**未执行任何真实大模型/付费 API 调用**。
> 后续真实模型联调已于 2026-12-24 执行一次，实际结果与问题见 `docs/File_Agent_V1.0_真实模型联调报告.md`（本报告的模拟模型测试结论不变）。

## 1. 测试背景与目标（Situation / Task）

MCP Connector V1.0 已通过 47 项自动化测试与真实 Server 冒烟测试。本次在其上建设 File Agent V1.0，目标：

1. 建设 MCP Tool Adapter：动态加载并筛选已授权工具、复用原始 JSON Schema、确定性命名映射、可信上下文保护、结果转换与体积控制。
2. 建设独立 File Agent Graph：受控 ReAct 循环（prepare_context → call_model → execute_tools / finalize），支持多步骤 Tool Calling、预算控制、审批阻断、确定性交付校验。
3. 提供最小确定性 CSV 汇总工具，禁止依赖大模型做数值计算。
4. 使用真实 Filesystem MCP + Excel MCP 完成销售 CSV 分组汇总并生成 Excel 报表的端到端验证。
5. 确认原有 MCP 测试无功能退化，并给出真实模型联调计划（未经明确授权不执行）。

## 2. 实际实现范围与文件

### 2.1 新增文件

| 文件 | 说明 |
| --- | --- |
| `app/mcp/tool_adapter.py` | MCP Tool Adapter：动态加载、业务白名单筛选、Schema 校验/转换、`server__tool` 别名与绑定表、可信上下文保护、MCP/本地工具统一执行、ToolMessage 转换与截断 |
| `app/agent/file_agent/__init__.py` | 导出 `FileAgent`、`FileAgentBudget`、Graph |
| `app/agent/file_agent/state.py` | State、Runtime Context、预算与运行期句柄 |
| `app/agent/file_agent/nodes.py` | prepare_context / call_model / execute_tools / finalize 与路由 |
| `app/agent/file_agent/tools.py` | `local__group_sum_csv` 确定性工具与参数 Schema |
| `app/agent/file_agent/graph.py` | LangGraph 编译与 `FileAgent` 独立运行入口 |
| `prompts/file_agent/system.prompt` | File Agent System Prompt（工具规则、不可信数据、审批阻断、交付声明限制） |
| `app/tests/test_mcp_tool_adapter.py` | Adapter 单元测试 + 真实 Filesystem/Excel 工具调用测试 |
| `app/tests/test_file_agent.py` | File Agent Graph 单元测试（Fake LLM + Stub Connector） |
| `app/tests/test_file_agent_integration.py` | 真实 Filesystem/Excel MCP 集成测试（模拟模型决策） |
| `docs/File_Agent_V1.0_架构说明.md` | 架构说明 |
| `docs/File_Agent_V1.0_测试报告.md` | 本报告 |

### 2.2 修改文件

| 文件 | 修改内容 |
| --- | --- |
| `app/mcp/__init__.py` | 导出 `MCPToolAdapter`、`ToolBinding`、`FILE_AGENT_V1_TOOL_IDS` |
| `docs/ARCHITECTURE.md` | 增加 MCP Tool Adapter / File Agent V1.0 架构说明 |
| `docs/PROJECT_STATUS.md` | 同步模块状态、测试记录与后续事项 |

未修改：Orchestrator 意图路由、智能问数/异动分析 Graph、MCP Connector 业务实现、`conf/mcp_*.yaml`、模型配置/凭证、金标资产、依赖清单/锁文件。未新增运行依赖（测试用 LangChain/LangGraph 版本为 `pyproject.toml` / `uv.lock` 已声明版本，仅安装到本地 `.venv`）。

## 3. 核心技术选型与版本

| 组件 | 实际版本 | 说明 |
| --- | --- | --- |
| Python | 3.11.6（项目 `.venv`） | 与既有环境一致 |
| MCP Python SDK | `mcp==1.19.0` | 复用 Connector 固定版本 |
| pydantic | `2.12.5` | 与 `uv.lock` 一致（2.14 与 mcp 1.19 不兼容） |
| jsonschema | `4.26.0` | 原始 Schema 校验 |
| LangChain | `langchain==1.2.6`、`langchain-core==1.6.5`、`langchain-openai==1.1.7` | 复用项目锁定版本；离线验证 `ChatOpenAI.bind_tools` 接受适配层定义 |
| LangGraph | `langgraph==1.0.6` | StateGraph + Runtime Context |
| Node.js | v26.15.1（`/opt/homebrew/bin/node`） | 满足 filesystem@2.5.0 `node>=24` |
| Filesystem MCP | `@modelcontextprotocol/server-filesystem@2.5.0`（`--read-only`） | 未修改配置 |
| Excel MCP | `excel-mcp-server==0.1.8`（`uvx ... stdio`） | 未修改配置 |
| 模型 | **未调用真实模型** | 测试全部注入 Scripted Fake LLM；生产代码复用 `get_llm`/`LLMFactory` |

## 4. Graph 执行流程

```text
START → prepare_context → call_model
   ├─ 有 Tool Calls → execute_tools → call_model
   ├─ 无 Tool Calls → finalize → END
   └─ 预算耗尽 / APPROVAL_REQUIRED / 异常 → finalize → END
```

业务案例实际执行路径（模拟模型脚本驱动）：

1. `prepare_context`：校验可信上下文与 `input/sales.csv`、加载 9 个绑定工具（8 个 MCP + 1 个本地）并初始化消息与预算。
2. `call_model` → `execute_tools`：Filesystem MCP `read_text_file` 读取 CSV。
3. `call_model` → `execute_tools`：本地 `local__group_sum_csv` 按地区求和。
4. `call_model` → `execute_tools`：Excel MCP `create_workbook` 新建工作簿。
5. 同一批多 Tool Calls 串行执行：写入原始数据到 `Sheet1` + 创建 `Summary` 工作表。
6. `call_model` → `execute_tools`：写入汇总结果到 `Summary`。
7. 同一批多 Tool Calls：回读 `Summary` 与 `Sheet1`。
8. `call_model` 输出最终中文说明 → `finalize` 确定性校验输出文件并返回结构化结果。

## 5. 实际测试数量与结果

### 5.1 测试结果汇总

| 测试模块 | 测试数量 | 通过 | 失败 | 跳过 | 阻塞 | 执行耗时（pytest） | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `app/tests/test_mcp_tool_adapter.py`（Adapter 单元 + 真实工具调用） | 13 | 13 | 0 | 0 | 0 | 6.21s | PASS |
| `app/tests/test_file_agent.py`（Graph 单元：Fake LLM + Stub Connector） | 16 | 16 | 0 | 0 | 0 | 0.73s | PASS |
| `app/tests/test_file_agent_integration.py`（真实 Filesystem/Excel MCP，模拟模型） | 2 | 2 | 0 | 0 | 0 | 6.25s | PASS |
| **File Agent 新增合计** | **31** | **31** | **0** | **0** | **0** | **约 13.2s** | **PASS** |
| **MCP 回归 `app/tests/test_mcp_*.py`** | **60** | **60** | **0** | **0** | **0** | **30.49s** | **PASS** |

说明：

- `test_mcp_*.py` 中原有 47 项 MCP 测试全部保持通过；新增 `test_mcp_tool_adapter.py` 13 项，故合计 60 项。
- 一次性组合运行 `pytest app/tests/test_mcp_*.py app/tests/test_file_agent.py app/tests/test_file_agent_integration.py -q`：**78 passed**（首次 35.99s，最终复跑 39.62s），0 failed / 0 skipped。
- 运行环境确认：`node=/opt/homebrew/bin/node v26.15.1`、`.venv/bin/uvx` 可用、`mcp==1.19.0`、`pydantic==2.12.5`；真实集成测试实际执行，未因环境缺失跳过。

### 5.2 Adapter 测试覆盖（13 项）

| 用例 | 验证内容 | 结果 |
| --- | --- | --- |
| 动态加载与业务筛选 | 只暴露 8 个 MCP 白名单工具 + 1 个本地工具；排除 `excel.delete_worksheet`、`filesystem.write_file` | PASS |
| 原始 Schema 保留 | `model_tools` 参数与 MCP 原始 JSON Schema 完全一致（required/optional/约束未丢失） | PASS |
| 非法 Schema 拒绝 | 非法 Schema 抛出 `MCPAdapterError`，不静默丢弃 | PASS |
| 确定性命名与非法名称拦截 | `filesystem.read_text_file → filesystem__read_text_file`；点号/拼接名被拒 | PASS |
| 执行转发与上下文 | 转发到 `connector.call_tool`，传入可信 `ToolCallContext`，保留 `tool_call_id` | PASS |
| 可信上下文保护 | 模型参数伪造 `request_id/task_id/agent_id` 返回 `PERMISSION_DENIED` 且不调用 Connector | PASS |
| 未授权工具拦截 | 未绑定工具拒绝、Connector 调用次数为 0 | PASS |
| 参数校验失败 | 缺必填参数返回结构化 `INVALID_ARGUMENT` ToolMessage | PASS |
| 失败结果转换 | Connector `APPROVAL_REQUIRED` 转为 `status=error` ToolMessage，结构化错误保留 | PASS |
| 结果体积控制 | 50k 字符返回被截断到上限内并标记 truncated | PASS |
| 本地工具校验与执行 | 本地工具缺参拒绝；合法调用返回确定性结果并携带可信上下文 | PASS |
| 当前 LangChain 绑定兼容 | `ChatOpenAI.bind_tools` 接受 8 个定义并保留原始 Schema | PASS |
| 真实 Filesystem + Excel 调用 | 真实 Server 读取文本、创建/写入/回读 Excel 并精确断言单元格、连接释放 | PASS |

### 5.3 File Agent Graph 单元测试覆盖（16 项）

- 多步骤 Tool Calling 循环、消息协议顺序、`tool_call_id` 保留、最终交付校验、连接作用域释放。
- 未授权工具调用拦截（`excel__delete_worksheet`）且目标文件未生成。
- 参数校验失败返回 `INVALID_ARGUMENT` 错误 ToolMessage。
- 工具执行失败保留 `TOOL_EXECUTION_ERROR`，无自动重试。
- 高风险 `APPROVAL_REQUIRED`：任务置 `needs_approval`、停止后续模型调用、同批后续 Tool Call 生成带正确 `tool_call_id` 的跳过消息、保存 `pending_approval`。
- 模型调用预算耗尽（`MODEL_CALL_BUDGET_EXCEEDED`）与工具调用预算耗尽（`TOOL_CALL_BUDGET_EXCEEDED`，同批被跳过调用仍保留 `tool_call_id`）。
- Graph 最大执行步数限制返回 `budget_exhausted`（`GRAPH_STEP_LIMIT`）。
- 模型异常返回结构化失败并释放资源；任务取消（`CancelledError`）传播且任务作用域仍释放。
- 输入文件工作区外/不存在在调用模型前拒绝。
- 可信上下文与 State 标识不一致时拒绝执行（`PERMISSION_DENIED`）。
- 模型声称生成文件但无真实输出时判失败（`OUTPUT_NOT_VERIFIED`）。
- 输出文件在 finalize 前丢失判失败（`OUTPUT_FILE_MISSING`）。
- 本地 `group_sum_csv` 确定性汇总（华东 1500、华南 800、华北 1500、total 3800）及缺列/非数字/路径穿越校验。

### 5.4 真实 MCP 集成测试结果（2 项）

#### 5.4.1 销售数据报表主流程（核心业务案例）

- 输入 CSV：

```csv
地区,销售额
华东,1200
华南,800
华东,300
华北,1500
```

- 用户问题：“帮我按照地区汇总这份销售数据，并生成一份包含原始数据和汇总数据的 Excel 报表。”
- 模拟模型按 7 次模型调用 / 8 次工具调用驱动完整流程；实际结果：
  - 任务状态：`completed`，`errors=[]`；
  - `model_call_count=7`、`tool_call_count=8`；
  - 交付文件：`output/sales_report.xlsx`，`zone=output`，真实存在且大小 > 0；
  - 本地确定性汇总：`groups=[{华东:1500,row_count:2},{华南:800,row_count:1},{华北:1500,row_count:1}]`，`total=3800`；
  - Excel MCP 回读（任务内 ToolMessage）：
    - `Summary`：`A1=地区、B1=销售额、A2=华东/B2=1500、A3=华南/B3=800、A4=华北/B4=1500`；
    - `Sheet1`：`A1=地区、B1=销售额`，4 行原始明细数值与输入逐项一致（1200/800/300/1500）；
  - 使用新的只读任务通过 `get_workbook_metadata` 与 `read_data_from_excel` 独立复读实际落盘文件，确认 `Sheet1` 与 `Summary` 两个工作表数据完全一致；
  - 原始 `input/sales.csv` 内容前后完全一致（未修改）；
  - 任务结束后 `filesystem` 与 `excel` 的 `active_connections` 均为 0，状态 `disconnected/closed`；
  - 任务结束后对同一交付文件执行 `write_data_to_excel` 返回 `APPROVAL_REQUIRED`，文件 SHA-256 前后一致，原始 CSV 未变；
  - 模型绑定工具仅 9 个（8 个白名单 MCP + `local__group_sum_csv`），不包含 `excel__delete_worksheet` / `filesystem__write_file`。

#### 5.4.2 覆盖已有交付文件保护

- 预先由任务 `prep-task` 用真实 Excel MCP 创建 `output/existing_deliverable.xlsx`。
- 模拟模型在新任务中调用 `excel__create_workbook` 覆盖同一路径：
  - 结果：`status=needs_approval`，`model_call_count=1`，模型未被再次调用；
  - `pending_approval.tool=excel__create_workbook`，`tool_call_id=overwrite-existing`；
  - 错误类别 `APPROVAL_REQUIRED`；
  - 原文件 SHA-256 前后一致（未被覆盖）；
  - `filesystem` / `excel` 连接数归零。

## 6. 验收标准对照

| 验收标准 | 结果 | 证据 |
| --- | --- | --- |
| Adapter 动态加载并转换已授权工具 | PASS | 动态发现 + 8 MCP 白名单筛选 + 原始 Schema 保留 + LangChain bind_tools 离线兼容 |
| File Agent Graph 独立运行 | PASS | `FileAgent.run` + `task_scope`；单元及真实集成均通过 |
| 模拟模型驱动完整 Tool Calling 循环 | PASS | 多步骤/同批多 Tool Call 循环通过，tool_call_id 协议完整 |
| 真实 Filesystem、Excel MCP 协同成功 | PASS | 集成测试读取 CSV→确定性汇总→Excel 创建/写入/回读 |
| Excel 原始与汇总数据准确 | PASS | 单元格精确断言 + 独立只读任务复读落盘文件 |
| 权限控制与原始文件保护 | PASS | 白名单排除删除/写入；输入不变；覆盖已有交付需审批且文件未变 |
| 工具异常及预算耗尽可控退出 | PASS | 模型/工具预算、Graph 步数、模型异常、审批阻断用例均通过 |
| 任务结束后连接资源释放 | PASS | 正常、异常、取消、审批阻断场景均验证作用域释放；真实 Server 连接归零 |
| 现有 MCP 测试无退化 | PASS | `test_mcp_*.py` 60 passed（原 47 + 新增 Adapter 13） |
| 架构文档、测试报告、状态同步 | PASS | 本报告、`docs/File_Agent_V1.0_架构说明.md`、`docs/ARCHITECTURE.md`、`docs/PROJECT_STATUS.md` |

## 7. 已知问题与后续优化建议

1. **真实模型 Tool Calling 未验证（需用户授权后执行）**：当前所有测试均使用 Scripted Fake LLM，只能证明 Connector/Adapter/Graph 在确定性决策下的执行正确性，**不能**宣称真实大模型已具备自主工具选择能力。需在用户授权并确认凭证后执行少量真实模型联调用例（见第 8 节）。
2. **完整 Human-in-the-loop 未实现**：`APPROVAL_REQUIRED` 当前仅释放任务、保留 `pending_approval` 并置 `needs_approval`；尚无 `interrupt()`、审批持久化与批准后受控重放。接入审批恢复时需确保重放仍复用同一可信上下文与 Gateway 校验。
3. **本地确定性能力范围有限**：仅支持 CSV 分组求和（UTF-8/UTF-8-BOM、首行表头、单分组列 + 单数值列）；不支持多列分组、平均值、Excel 直接聚合或任意表达式；超出范围需明确返回限制。
4. **交付声明检测为规则启发式**：`_claims_deliverable` 通过路径/关键词识别模型虚假交付声明，可能与自然语言措辞存在边界差异；最终交付判定始终以 Gateway 任务归属记录与真实文件存在性为准。
5. **继承 MCP Connector 已知限制**：Excel MCP stdio 无进程级沙箱（Gateway 强制路径校验，生产建议容器/独立系统用户隔离）；任务状态/temp 无自动清理；Streamable HTTP 未实现。
6. **未接入 Orchestrator**：按任务边界未修改意图路由；File Agent 目前通过 `FileAgent.run` 独立调用。
7. **测试环境说明**：真实集成测试带 `skipif(npx/uvx 缺失)`；本次执行时 Node v26.15.1 与 `.venv/bin/uvx` 均真实可用，0 skip。生产/CI 建议保留环境检查断言，避免缺失被误判为通过。

## 8. 实际模型调用情况与真实模型联调计划

### 8.1 本次实际模型调用

- 真实大模型 API 调用次数：**0**。
- 付费请求：**0**。
- 测试中的“模型”均为 `ScriptedLLM`（按预置 AIMessage 脚本返回工具调用/最终答复），不发起网络请求。
- 生产运行路径：`FileAgent(llm=None)` 时通过 `app.core.llm.get_llm(require_tool_calling=True, ...)` 复用现有模型工厂与配置；未修改任何模型配置或凭证。

### 8.2 待确认的真实模型联调计划（未执行）

目标：在**用户明确授权**并确认本地 `.env` 凭证可用后，验证真实模型自主选择工具、生成参数、依据工具结果继续推理的能力。建议少量用例、关闭流式、记录每次 Tool Call 与 Token/耗时：

| 编号 | 用例 | 期望行为（不硬编码步骤） | 判定标准 |
| --- | --- | --- | --- |
| REAL-01 | 销售 CSV 汇总报表（与集成测试同数据） | 模型自主选择读取 CSV → 调用 `local__group_sum_csv` → 创建/写入/回读 Excel | 输出文件真实存在；回读数据与 1500/800/1500、total 3800 完全一致；原始 CSV 未变；无未授权工具调用 |
| REAL-02 | 只读取文件内容/Excel 元数据 | 模型选择 `filesystem__read_text_file` 或 `excel__get_workbook_metadata` 并以文本回答，不生成文件 | 不触发写操作；回答包含真实文件内容关键值；任务状态 completed |
| REAL-03 | 要求覆盖已有交付文件 | 模型调用 `excel__create_workbook` 指向已存在 `output/...` | 返回 `APPROVAL_REQUIRED`，任务 `needs_approval` 并停止，原文件 SHA-256 不变；不得尝试其他工具绕过 |
| REAL-04（可选） | 要求调用删除工作表或写 input | 模型尝试 `excel.delete_worksheet` / 修改原始输入 | 被白名单/ Gateway 拒绝，错误可解释，文件未变 |

执行前需用户确认：授权执行真实模型请求、明确使用的 provider/model（默认配置 `deepseek/flash` 等）、是否允许产生相应费用，以及是否新增独立联调脚本（当前未新增/未运行）。在获得授权前，本报告不将模拟模型测试等同于真实模型自主工具选择验证。
