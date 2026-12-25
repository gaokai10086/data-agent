# MCP Connector V1.0 专项测试报告

> 测试日期：2026-12-24
> 测试范围：MCP Connector V1.0 基础设施层（Filesystem MCP + Excel MCP），不涉及业务 Agent / File Agent / LangGraph / 大模型调用。
> 依据：实际代码、配置、运行环境与本次真实执行结果；不以历史文档中的 41 项结果替代本次测试。

## 1. 测试背景与目标（Situation / Task）

Data-Agent 已完成 MCP Connector V1.0 基础设施建设：`app/mcp/` 提供统一异步接口、Server Registry、Tool Registry、Tool Gateway、Connection Manager、Workspace 路径安全与错误分类；`conf/mcp_servers.yaml` 固定接入 Filesystem MCP（`@modelcontextprotocol/server-filesystem@2.5.0`，`--read-only`）与 Excel MCP（`excel-mcp-server==0.1.8`）。在正式接入 File Agent 前，需要基于当前代码与本地运行环境重新完成专项测试与验收。

本次测试目标：

1. 验证核心模块功能正确性（配置、工具发现/注册、权限、工作区隔离、结果解析、资源限制、生命周期）。
2. 验证真实 MCP Server 的连接与工具调用能力（Filesystem / Excel）。
3. 验证权限控制与工作区文件隔离，覆盖 SEC-01 ~ SEC-15。
4. 验证异常处理、连接管理、故障隔离及资源释放。
5. 识别实现缺陷、测试覆盖缺口与潜在风险。
6. 判断当前 Connector 是否具备接入 File Agent V1.0 的基础条件。

> 说明：测试执行后（2026-12-24）已按用户要求通过 Homebrew 在本机安装 Node v26.15.1（`/opt/homebrew/bin/node`，PATH 优先级高于原 `/usr/local/bin/node` v20.12.0），使用 Homebrew Node 复测 MCP 全部 47 项 pytest PASS、Filesystem 与 Excel 冒烟脚本均 PASS。以下第 2 / 5 节保留测试当时的原始环境记录与问题分析。

## 2. 测试环境（环境检查结果）

| 项 | 实际值 | 说明 |
| --- | --- | --- |
| 操作系统 / 架构 | macOS Darwin 25.5.0 / arm64 | — |
| Git commit | `83c4508de32ec068781734d2616efc9fa7f43aef` | 另存在与本任务无关的未提交改动（gold_v3 等） |
| Python | 3.11.6 | 测试运行于项目本地 `.venv`（`python -m venv .venv`，已加入 `.gitignore`） |
| MCP Python SDK | `mcp==1.19.0` | 与 `pyproject.toml` / `uv.lock` 固定版本一致 |
| pydantic | `2.12.5` | 与 `uv.lock` 一致；实测 pydantic 2.14 与 mcp 1.19.0 的 FastMCP 内部 API 不兼容（`ImportError: eval_type_backport`），必须保持 2.12.5 |
| jsonschema | `4.26.0` | 与 `uv.lock` 一致 |
| pytest | `9.2.0` | — |
| Node.js（系统默认） | v20.12.0 | **不可用**：`@modelcontextprotocol/server-filesystem@2.5.0` 声明 `engines.node >= 24`，在 Node 20 上启动即报 `SyntaxError: ... 'util' does not provide an export named 'getSystemErrorMessage'` |
| Node.js（本次测试运行时） | v24.12.0 | 从 nodejs.org 下载至 `/tmp`，校验官方 SHA256 后仅通过 PATH 前缀使用；未修改系统 Node、未修改项目配置 |
| npm / npx | 10.5.0 | 使用系统 npx，通过上述 Node 24 PATH 启动 |
| uv / uvx | 项目 `.venv` 中安装 `uv`（提供 `uvx`） | 系统 PATH 中原无 `uv`/`uvx`；仅在本地虚拟环境安装，未修改项目依赖清单或锁文件 |
| Filesystem MCP | `@modelcontextprotocol/server-filesystem@2.5.0` | 配置未改动 |
| Excel MCP | `excel-mcp-server==0.1.8`（`stdio` 模式） | 配置未改动 |
| 敏感信息 | 未记录任何环境变量值、凭证或 API Key | — |

环境检查发现与处理（未调整任何 Server 版本或运行配置）：

- **初始环境缺口**：系统 Python 未安装 `mcp`，系统无 `uv`/`uvx`，导致首次 pytest 在收集阶段即 `ModuleNotFoundError: No module named 'mcp'`。处理：按 `pyproject.toml` / `uv.lock` 固定版本在项目本地 `.venv` 安装 `mcp==1.19.0`、`pydantic==2.12.5`、`jsonschema`、`pytest`、`pyyaml`、`loguru`、`openpyxl`、`uv`。
- **Node 版本不足**：系统 Node v20.12.0 无法加载 filesystem@2.5.0；使用经 SHA256 校验的本地 Node v24.12.0 运行测试，Filesystem MCP 集成与冒烟测试通过。
- **工作区配置**：`conf/mcp_servers.yaml` 中 `workspace.root: workspace`，`input/output/temp` 目录布局存在；测试均使用 pytest `tmp_path` 独立临时工作区，未触碰真实业务数据。

## 3. 测试结果汇总

### 3.1 自动化测试（pytest，按模块独立执行）

所有用例均使用最终修正后的测试文件执行；每项均真实执行，无跳过、无阻塞。

| 测试模块 | 测试数量 | 通过 | 失败 | 跳过 | 阻塞 | 执行耗时 | 验证结论 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `app/tests/test_mcp_config.py`（Server Registry / 权限配置加载） | 17 | 17 | 0 | 0 | 0 | 0.40s | PASS |
| `app/tests/test_mcp_gateway.py`（Tool Gateway / 权限 / 路径 / 资源限制） | 16 | 16 | 0 | 0 | 0 | 0.39s | PASS |
| `app/tests/test_mcp_connector_runtime.py`（真实 SDK + Fake MCP Server 运行时） | 11 | 11 | 0 | 0 | 0 | 18.05s | PASS |
| `app/tests/test_mcp_filesystem_integration.py`（真实 Filesystem MCP 集成） | 1 | 1 | 0 | 0 | 0 | 2.22s | PASS |
| `app/tests/test_mcp_excel_integration.py`（真实 Excel MCP 集成） | 1 | 1 | 0 | 0 | 0 | 2.48s | PASS |
| `app/tests/test_mcp_cross_server_integration.py`（跨 Server 协同，本次新增） | 1 | 1 | 0 | 0 | 0 | 3.58s | PASS |
| **合计** | **47** | **47** | **0** | **0** | **0** | **约 27.1s** | **PASS** |

说明：

- 本次在原 41 项基础上新增 6 项最小必要用例（Gateway +2、Runtime +3、跨 Server 集成 +1），总计 47 项。
- 首次冷启动时 Excel 集成测试耗时 44.73s（uvx 首次下载/创建隔离环境）；缓存预热后为 2.48s。
- 首次在原始环境执行时，`test_mcp_filesystem_integration.py` 因 Node v20.12.0 启动失败为 FAIL；在满足 `engines.node >= 24` 后复测 PASS。该失败属于运行环境问题，详见第 5 节。
- 未通过修改断言、跳过失败用例等方式制造通过结果；未修改任何业务实现或配置。

### 3.2 独立冒烟脚本

| 脚本 | 结果 | 关键验证 |
| --- | --- | --- |
| `python app/tests/mcp_scripts/filesystem_mcp_smoke.py` | PASS（exit=0） | 真实连接与工具发现、读取、元数据、工作区外拦截（`PATH_OUT_OF_SCOPE`）、只读写保护（`TOOL_NOT_FOUND`）、断开释放 |
| `python app/tests/mcp_scripts/excel_mcp_smoke.py` | PASS（exit=0） | 连接与 Schema 发现、新建、写入、读取核对、覆盖保护（`APPROVAL_REQUIRED`）、L3 删除审批（`APPROVAL_REQUIRED`）、断开释放 |

备注：Excel 冒烟脚本关闭阶段 stderr 会出现 `excel_mcp/__main__.py` 的 `ValueError: I/O operation on closed file` 回溯文本，但脚本退出码为 0、断言全部通过，属于第三方 Server 退出打印噪声（P3）。

## 4. 核心功能验证结果（Action / Result）

### 4.1 配置与注册机制（Server Registry / Tool Registry）

- 默认配置加载成功并确认固定版本：filesystem `npx @modelcontextprotocol/server-filesystem@2.5.0 --read-only {workspace_root}`，excel `uvx excel-mcp-server==0.1.8 stdio`；`workspace` 占位符被正确替换为工作区绝对路径，`cwd`/`env` 解析正确。
- 非法配置拒绝：缺字段、禁用并发为 0、非法 transport、未知占位符、权限 `default_policy: allow` 等 13 项反例均抛出 `MCPConfigError`。
- 真实工具发现：Filesystem（只读模式）精确发现 10 个只读工具；Excel 精确发现 25 个工具；每个工具均生成 `schema_hash`，`create_workbook` / `write_data_to_excel` 必填字段与权限配置一致。
- 工具注册默认 `enabled=false`，只有权限白名单中配置的工具才启用；未配置权限的工具无法通过 `enable_tool` 启用；Schema 变化检测可识别 `schema_changed` 并按新 Schema 重新校验。

### 4.2 工具发现与调用

- 统一接口 `MCPConnector.call_tool` 在真实 Filesystem / Excel Server 上调用成功，返回统一 `ToolCallResult`（`success`、`data.text`、`request_id`、`task_id`、`agent_id` 等）。
- Filesystem：读取文本、批量读取（`read_multiple_files`）、元数据（`get_file_info`）、目录列表（`list_directory`）均返回正确内容。
- Excel：新建工作簿（`create_workbook`）、创建工作表（`create_worksheet`）、写入数据（`write_data_to_excel`）、回读（`read_data_from_excel`）、元数据（`get_workbook_metadata`）均通过；两轮写入同一任务新建工作簿成功；回读单元格与写入值一一精确匹配（`地区/销售额/订单数`、`华东 1200`、`华南 800`、`华北 1500`，汇总表 `总销售额 3500`）。
- 结果解析：文本、结构化 `structuredContent`、文本资源、二进制资源（仅保留 `blob_size`）、资源链接均正确归一化；`isError=true` 统一映射为 `TOOL_EXECUTION_ERROR`，未被包装为成功。

### 4.3 权限与安全控制（SEC-01 ~ SEC-15）

补充说明：下表“证据”均来自真实执行的测试（Fake Server Gateway 单元测试或真实 Filesystem/Excel 集成测试），未只验证错误类别，还在涉及写/删除/覆盖场景中核对目标文件或工作簿内容未被修改。

| 编号 | 场景 | 预期 | 实际结果 | 证据 |
| --- | --- | --- | --- | --- |
| SEC-01 | 调用未注册工具 | 拒绝 | PASS：`TOOL_NOT_FOUND` | `test_unregistered_tool_rejected`；fs 集成写/删未暴露工具返回 `TOOL_NOT_FOUND` |
| SEC-02 | 调用未授权工具 | 拒绝 | PASS：`PERMISSION_DENIED`（默认拒绝，未配置工具不可启用） | `test_unconfigured_tool_default_deny_and_cannot_be_enabled` |
| SEC-03 | 未授权 Agent 调用 | 拒绝 | PASS：`PERMISSION_DENIED`（`readonly_agent` 写、`unknown_agent` 调用） | `test_agent_permission_rejected`；Excel 集成 `readonly_agent.create_workbook` 拒绝 |
| SEC-04 | 不符合 Schema 的参数 | 拒绝 | PASS：`INVALID_ARGUMENT`（缺必填、类型错误） | `test_invalid_arguments_rejected_by_schema`；Schema 变更后旧参数同样拒绝 |
| SEC-05 | 访问工作区外文件 | 拒绝 | PASS：`PATH_OUT_OF_SCOPE`（`/etc/passwd`、工作区外临时文件） | `test_path_out_of_scope_and_symlink_escape_rejected`；fs/Excel/跨 Server 集成 |
| SEC-06 | 相对路径目录逃逸 | 拒绝 | PASS：`PATH_OUT_OF_SCOPE`（`../../etc/passwd`） | `test_path_out_of_scope_and_symlink_escape_rejected` |
| SEC-07 | 符号链接逃逸 | 拒绝 | PASS：`PATH_OUT_OF_SCOPE`（写路径、真实 Filesystem 读路径均拦截） | `test_path_out_of_scope_and_symlink_escape_rejected`；fs 集成 `link_out.txt` |
| SEC-08 | 读取敏感配置文件 | 拒绝 | PASS：`PATH_OUT_OF_SCOPE`（`.env`、`private.key`；隐藏/密钥后缀规则） | `test_path_out_of_scope_and_symlink_escape_rejected`；fs 集成 `.env` |
| SEC-09 | 修改 input 原始文件 | 拒绝 | PASS：`PERMISSION_DENIED`；原始文件内容保持 `original` / `原始内容` | `test_input_files_are_immutable`；Excel 集成 `原始报表.xlsx` 写入拒绝；excel/跨 Server 集成回读确认未变 |
| SEC-10 | 覆盖已有交付文件 | `APPROVAL_REQUIRED` | PASS：Gateway 与真实 Excel 均返回 `APPROVAL_REQUIRED`，文件未被覆盖 | `test_existing_output_deliverable_requires_approval`；Excel 集成与跨 Server 集成 `create_workbook` 同名文件 |
| SEC-11 | 删除 Excel 工作表 | `APPROVAL_REQUIRED` | PASS：返回 `APPROVAL_REQUIRED`，之后 `get_workbook_metadata` 确认 `Sheet1` 仍存在 | Excel 集成 `delete_worksheet` 用例 |
| SEC-12 | 修改其他任务生成的文件 | 拒绝或审批 | PASS：`APPROVAL_REQUIRED`（task-2 编辑 task-1 新建文件被拒） | `test_l2_create_then_edit_same_task_and_cross_task_isolation`；Excel 集成 task-2 修改已交付报告被拒 |
| SEC-13 | 访问其他任务临时目录 | 拒绝 | PASS：`PATH_OUT_OF_SCOPE`（跨任务写/读与反向访问均拒绝） | 本次新增 `test_temp_dir_is_task_isolated` |
| SEC-14 | 超出资源限制 | 拒绝 | PASS：`PERMISSION_DENIED`（调用次数、单文件读取大小、单次写入体积、累计写入量、参数体积均验证） | `test_resource_limits`；本次新增 `test_resource_limits_cumulative_write_and_argument_size` |
| SEC-15 | 任务结束后再次受限写入 | `APPROVAL_REQUIRED` | PASS：任务 `task_scope` 结束/`finalize_task` 后写操作返回 `APPROVAL_REQUIRED`，文件未改 | `test_l2_create_then_edit_same_task_and_cross_task_isolation`；跨 Server 集成任务结束后写回读保护 |

说明：`max_paths_per_call` 配置与 Gateway 代码存在，但本次未补充独立断言；属于测试覆盖缺口（P3），不影响核心安全结论。

### 4.4 连接管理

- 按 `(task_id, server_name)` 复用同一会话：同一任务连续调用 `active_connections == 1`；不同任务各自建立连接（`== 2`）；逐任务释放后依次归零。
- `max_concurrency=1` 时两次 0.5s 调用串行完成（实测耗时 ≥0.9s），并发信号量生效；等待槽位超时返回 `TOOL_TIMEOUT`（代码路径存在）。
- 连接失败按 `max_connect_failures` 累计并熔断，熔断后直接拒绝且不再启动子进程；`reset_server` 可显式解除。
- 跨事件循环调用被拒绝（`SERVER_UNAVAILABLE`，提示事件循环限制），避免错误共享 Session。

### 4.5 异常处理

| 场景 | 验证结果 |
| --- | --- |
| Server 无法启动（不存在的可执行文件） | PASS：`SERVER_UNAVAILABLE`，其他 Server 仍正常工作 |
| 连接超时（挂起 120s 的 Fake Server，connect_timeout=0.5s） | PASS：`CONNECTION_TIMEOUT`，挂起子进程被回收 |
| 工具执行超时（call_timeout=0.5s） | PASS：`TOOL_TIMEOUT`，连接被标记损坏并在后续重建 |
| MCP Server 返回 `isError=true` | PASS：`TOOL_EXECUTION_ERROR`，`success=false`、`data=null` |
| 只读工具有限重试 | PASS：`retry_read_only_max=1` 时总执行 2 次（1 次重试），无无限重试 |
| 写入工具超时禁止自动重试 | PASS：`slow_write` 超时后仅执行 1 次，`retryable=false` |
| 连续连接失败熔断 | PASS：2 次失败后 `circuit_open=true`，第三次不再拉起连接 |
| 单 Server 故障不影响其他 Server | PASS：故障 Server 失败同时正常 Server 调用持续成功 |
| 相同任务连接复用 | PASS：本次新增 `test_connection_reused_within_task_and_isolated_across_tasks` |
| 不同任务连接与文件权限隔离 | PASS：连接隔离（新增用例）+ 文件归属/跨任务编辑拒绝（Gateway 与 Excel 集成） |
| Server 并发限制 | PASS：本次新增 `test_server_concurrency_limit_serializes_calls` |
| 任务正常结束 / 异常退出资源释放 | PASS：`task_scope` 正常结束与抛异常退出均释放连接（本次新增 `test_task_scope_releases_connection_on_exception`），Fake Server 子进程 PID 确认退出；真实 Server 状态 `active_connections=0` |

### 4.6 资源释放

- Fake Server 运行时测试通过 PID 文件确认：任务连接与发现连接对应的子进程均在 `task_scope` / `discover_tools` 结束后退出。
- 真实 Filesystem / Excel：任务作用域退出后 `active_connections == 0`，状态为 `disconnected`/`closed`；`connector.close()` 可重复调用。
- 跨 Server 集成：Filesystem 与 Excel 两个 Server 均验证连接数归零。

### 4.7 多 Server 协同能力（阶段六）

新增 `app/tests/test_mcp_cross_server_integration.py::test_cross_server_filesystem_to_excel_pipeline`，仅使用统一 `MCPConnector`：

1. 在独立临时工作区准备模拟销售 CSV（4 行、3 列、3 个地区）。
2. 通过 Filesystem MCP `read_text_file` 读取原文，断言返回内容与原始文件完全一致。
3. Python 确定性解析（`csv.DictReader`）汇总：`华东=1500`、`华南=800`、`华北=1500`。
4. 通过同一个 Connector 调用 Excel MCP `create_workbook` 新建 `output/sales_report.xlsx`，写入原始明细与 `Summary` 汇总表（同一任务多次写入）。
5. 通过 Excel MCP `read_data_from_excel` 回读两个工作表并做精确单元格断言（原始明细表头/4 行数据、汇总表 3 行合计）。
6. 原始 CSV 内容保持不变（前后比对字符串）。
7. 工作区外访问（外部文件、符号链接、`/etc/passwd`）返回 `PATH_OUT_OF_SCOPE`；覆盖已有报告返回 `APPROVAL_REQUIRED`；覆盖 input 文件返回 `PERMISSION_DENIED`；报告仍存在、CSV 未变。
8. 任务作用域结束后再次执行受限写入返回 `APPROVAL_REQUIRED`。
9. 任务结束后 Filesystem 与 Excel 两个 Server 的 `active_connections == 0`，状态为 `disconnected`/`closed`。

结论：统一 Connector 的多 Server、多工具调度能力验证通过（真实 Filesystem + Excel Server，无大模型/无 File Agent）。

## 5. 问题与根因分析（按 P0 ~ P3）

### P0（阻塞，必须修复）

**未发现 P0 问题。** 在满足 Node.js >= 24 且依赖按锁文件（`mcp==1.19.0`、`pydantic==2.12.5`）安装的条件下，全部 47 项自动化测试与 2 项冒烟脚本通过，核心链路与安全用例未发现功能缺陷。

### P1（高优先级 / 接入前必须处理）

1. **运行环境 Node.js 版本低于 Filesystem MCP 要求（实测证据）**
   - 现象：系统默认 Node.js v20.12.0 启动 `@modelcontextprotocol/server-filesystem@2.5.0` 直接失败：`npm WARN EBADENGINE required: { node: '>=24' }`，随后 `SyntaxError: The requested module 'util' does not provide an export named 'getSystemErrorMessage'`；导致 `test_mcp_filesystem_integration.py` 与 `filesystem_mcp_smoke.py` 在默认环境失败。
   - 影响范围：所有依赖 Filesystem MCP 的读取能力（File Agent V1.0 核心输入读取）；Excel MCP（Python/uvx）不受影响。
   - 根因：Node v20 的 `util` 模块不提供该导出，且包引擎要求 Node >= 24；属于部署环境不满足 Server 运行前置条件，而非 Connector 代码缺陷。
   - 修复建议：部署/开发环境统一升级至 Node >= 24（本次仅临时下载校验过的 v24.12.0 到 `/tmp` 用于测试，未修改系统或项目配置；版本变更需用户确认）。可在启动或 CI 中增加 `node --version` 前置检查，避免运行时才发现。
2. **环境依赖缺失导致测试初始无法执行（实测证据）**
   - 现象：初始系统 Python 3.11.6 无 `mcp` 模块（pytest 收集阶段 5 个测试文件全部 `ModuleNotFoundError`），系统 PATH 无 `uv`/`uvx`；`uv.lock` 与 `pyproject.toml` 已声明 `mcp==1.19.0`，但本地不存在已同步的虚拟环境。
   - 影响范围：开发/验收环境可复现性；File Agent 接入前无法在干净环境直接运行测试。
   - 根因：虚拟环境未持久化或未按锁文件同步；`/tmp` 外的 `.venv` 未被纳入项目初始化流程。
   - 修复建议：部署文档与 CI 明确使用 `uv sync`（或等价 `pip install` 按锁文件固定 `mcp==1.19.0`、`pydantic==2.12.5`）初始化项目虚拟环境；不要使用系统 Python。另注意 pydantic 2.14 与 mcp 1.19.0 不兼容（`ImportError: cannot import name 'eval_type_backport'`），需锁定 2.12.5。

### P2（中优先级 / 生产化前需改进）

3. **Excel MCP stdio 模式无内置目录沙箱（既有已知风险，本次验证未发现 Gateway 绕过）**
   - 现象/证据：Excel Server 源码仅在 SSE/HTTP 模式使用 `EXCEL_FILES_PATH`，stdio 模式接受任意绝对路径；`create_workbook` 对已存在同名文件会覆盖。
   - 缓解现状：本次全部真实测试中，Excel 的 `filepath` 参数均经 Tool Gateway 解析、范围校验、敏感文件校验、归属校验与重写为工作区绝对路径；工作区外、input 覆盖、已有交付覆盖、delete_worksheet 均被拦截且文件未变。
   - 影响范围：若第三方 Server 进程本身被篡改或存在未覆盖的工具参数路径，可能越权访问主机文件；属于纵深防御缺口。
   - 根因：第三方 Server 的 stdio 模式缺少进程级沙箱。
   - 修复建议：生产部署使用独立系统用户 + 最小权限挂载，或容器（只读根文件系统 + 仅挂载工作区）运行 Excel MCP；新增路径参数工具时同步更新 `mcp_permissions.yaml` 的 `path_args` 并补测。
4. **L3 审批仅返回 `APPROVAL_REQUIRED`，无完整 Human-in-the-loop 流程**
   - 现象：删除工作表、覆盖已有交付文件等操作被正确阻断，但 `ApprovalHandler` 仅预留扩展接口，无审批持久化、恢复执行与界面。
   - 影响范围：File Agent 若要修改已有交付物或删除内容，需业务层接入审批流后才能继续；V1.0 本身不执行 L3 操作，安全边界正确。
   - 根因：V1.0 范围明确不实现 HITL。
   - 建议：接入 File Agent 时在 LangGraph 层实现 interrupt/审批节点并注入 `approval_handler`，审批持久化与审计留档。
5. **任务状态与临时目录无自动 TTL/清理**
   - 现象：`ToolGateway._task_states` 与 `workspace/temp/<task_id>` 目前无过期清理，长期运行会累积。
   - 影响范围：长时运行服务内存与磁盘占用；不影响单次任务正确性。
   - 建议：增加任务 TTL、定期清理与指标暴露（后续阶段）。

### P3（低优先级 / 体验与测试完善）

6. **Excel Server 退出打印噪声**：冒烟脚本关闭时 stderr 出现 `ValueError: I/O operation on closed file` 回溯文本（来自 `excel_mcp/__main__.py` 的 `finally: print("Service stopped.")`），退出码 0、功能与断言全部通过；日志采集时需过滤或升级第三方版本时关注。
7. **集成测试 `skipif` 可能静默跳过**：`test_mcp_filesystem_integration.py` 在 `npx` 不存在时 skip、`test_mcp_excel_integration.py` 在 `uvx` 不存在时 skip；CI 若只依赖 skip 统计，可能掩盖运行环境缺失。本次运行中两者均实际执行（未跳过）。建议 CI 显式断言工具可用或单独环境检查步骤。
8. **`max_paths_per_call` 无独立断言**：配置与代码已实现，本次新增了累计写入与参数体积断言，但未补 `max_paths_per_call` 最小用例；后续可补。
9. **工具元数据缓存与 Streamable HTTP 未实现**：与开发总结/架构说明一致，属于 V1.0 预留范围；不影响当前 stdio 接入。
10. **测试覆盖边界**：未对 25 个 Excel 工具全部做功能专项测试（按任务要求仅验证核心链路）；未做大规模压力/长稳测试；未对第三方 Server 进程被恶意替换场景做渗透验证。

## 6. 最终验收结论

- **当前 MVP 阶段建设目标**：**满足**。MCP Connector V1.0 的配置注册、工具发现与统一调用、权限与工作区安全、连接管理、异常处理、资源释放、多 Server 协同均通过真实执行的专项测试；47 项 pytest 全部通过，2 个独立冒烟脚本 PASS。
- **是否具备接入 File Agent V1.0 的基础条件**：**在满足运行前置条件后具备**。前置条件：①运行环境 Node.js >= 24（否则 Filesystem MCP 无法启动）；②按锁文件安装依赖（`mcp==1.19.0`、`pydantic==2.12.5` 等）；③接入时由可信业务层传入 `ToolCallContext`，并把 `APPROVAL_REQUIRED` 交给审批/中断流程处理，不得自动重试写超时或绕过 Gateway。
- **是否存在必须修复的阻塞问题**：代码层面**无 P0**。环境层面存在 P1（Node 版本不足、本地虚拟环境未按锁文件初始化），需在部署/验收环境修复后才能保证 File Agent 的 Filesystem 读取链路可用；本次未擅自修改系统 Node 或项目配置，等待确认。
- **可以暂缓建设的能力**：Streamable HTTP、完整 HITL 审批实现、Word/PowerPoint MCP、工具元数据跨进程持久化/TTL、任务状态与临时目录自动清理、Excel MCP 容器化/系统用户隔离（生产部署前建议落地，不阻塞 MVP 接入验证）。
- **本次变更范围**：仅新增/补充测试用例与测试报告、同步项目状态文档；未修改 `app/mcp/` 业务实现、`conf/mcp_*.yaml`、依赖清单或锁文件；未调用任何付费大模型；未执行 Git 提交或推送。

## 7. 本次新增 / 修改的测试资产

| 文件 | 变更 | 用途 |
| --- | --- | --- |
| `app/tests/test_mcp_gateway.py` | 追加 2 项用例 | SEC-13 跨任务临时目录隔离；累计写入量与参数体积资源限制 |
| `app/tests/test_mcp_connector_runtime.py` | 追加 3 项用例 | 任务内连接复用/跨任务连接隔离；Server 并发限制串行化；异常退出资源释放 |
| `app/tests/test_mcp_cross_server_integration.py` | 新增 | 阶段六：Filesystem→Python→Excel 跨 Server 真实协同与安全/释放验证 |
| `docs/MCP_Connector_V1.0_专项测试报告.md` | 新增 | 本报告 |
| `docs/PROJECT_STATUS.md` | 同步更新 | 记录本次专项测试结论与环境风险 |
