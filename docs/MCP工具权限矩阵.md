# MCP 工具权限矩阵（V1.0）

配置文件：`conf/mcp_permissions.yaml`

## 1. 默认拒绝原则

- `default_policy: deny`：未在 `servers.<server>.tools` 中配置的工具默认禁止调用。
- 未在 `agents.<agent>.allowed_tools` 中列出的工具，对对应 Agent 默认拒绝。
- 工具注册（Tool Discovery 成功）不代表授权，仍需同时通过工具白名单与 Agent 授权检查。
- `servers.filesystem` 以 `--read-only` 启动，实际只会暴露 10 个只读工具；配置中的 filesystem 写入/删除策略属于防御性白名单，供未来非只读配置及测试夹具使用。

## 2. 权限等级

| 等级 | 含义 | 当前处理 |
| --- | --- | --- |
| L1 | 只读操作，允许访问授权工作区 | 允许；仅幂等只读工具可配置有限重试 |
| L2 | 受限写入：只在当前任务授权范围内创建/编辑新生成文件；当前任务新建的 Excel 工作簿允许多次写入 | 允许，需通过路径归属、文件大小、累计写入量等限制 |
| L3 | 高风险操作：覆盖已有交付文件、删除文件、移动文件、删除类操作 | V1.0 停止执行并返回 `APPROVAL_REQUIRED` |

## 3. 实际发现的工具与权限矩阵

### 3.1 Filesystem MCP（`@modelcontextprotocol/server-filesystem@2.5.0`，实际发现 10 个）

| Server | Tool (`server.tool`) | 等级 | Path Mode | 路径参数 | file_agent | readonly_agent | coding_agent |
| --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | `filesystem.read_file` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.read_text_file` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.read_media_file` | L1 | read | path | ✅ | ✅ | — |
| filesystem | `filesystem.read_multiple_files` | L1 | read | paths | ✅ | ✅ | ✅ |
| filesystem | `filesystem.list_directory` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.list_directory_with_sizes` | L1 | read | path | ✅ | ✅ | — |
| filesystem | `filesystem.directory_tree` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.search_files` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.get_file_info` | L1 | read | path | ✅ | ✅ | ✅ |
| filesystem | `filesystem.list_allowed_directories` | L1 | none | — | ✅ | ✅ | ✅ |

filesystem Server 配置了 `--read-only`，以下写入/删除工具未暴露（配置为防御性策略，实际调用返回 `TOOL_NOT_FOUND`）：

| Server | Tool (`server.tool`) | 等级 | Path Mode | 路径参数 | file_agent | readonly_agent | coding_agent |
| --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | `filesystem.write_file` | L2 | create | path | ✅ | — | ✅ |
| filesystem | `filesystem.append_file` | L2 | create | path | ✅ | — | — |
| filesystem | `filesystem.edit_file` | L2 | modify | path | ✅ | — | ✅ |
| filesystem | `filesystem.create_directory` | L2 | create | path | ✅ | — | ✅ |
| filesystem | `filesystem.copy_file` | L2 | create | source, destination | ✅ | — | — |
| filesystem | `filesystem.move_file` | L3 | none | source, destination | ✅ | — | ✅ |
| filesystem | `filesystem.delete_file` | L3 | none | path | ✅ | — | ✅ |
| filesystem | `filesystem.delete_directory` | L3 | none | path | ✅ | — | — |

### 3.2 Excel MCP（`excel-mcp-server==0.1.8`，实际发现 25 个）

| Server | Tool (`server.tool`) | 等级 | Path Mode | 路径参数 | file_agent | readonly_agent | coding_agent |
| --- | --- | --- | --- | --- | --- | --- | --- |
| excel | `excel.read_data_from_excel` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.get_workbook_metadata` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.get_merged_cells` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.validate_excel_range` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.validate_formula_syntax` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.get_data_validation_info` | L1 | read | filepath | ✅ | ✅ | — |
| excel | `excel.create_workbook` | L2 | create | filepath | ✅ | — | — |
| excel | `excel.write_data_to_excel` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.create_worksheet` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.apply_formula` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.format_range` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.create_chart` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.create_pivot_table` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.create_table` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.copy_worksheet` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.rename_worksheet` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.merge_cells` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.unmerge_cells` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.copy_range` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.insert_rows` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.insert_columns` | L2 | modify | filepath | ✅ | — | — |
| excel | `excel.delete_worksheet` | L3 | none | filepath | ✅ | — | — |
| excel | `excel.delete_range` | L3 | none | filepath | ✅ | — | — |
| excel | `excel.delete_sheet_rows` | L3 | none | filepath | ✅ | — | — |
| excel | `excel.delete_sheet_columns` | L3 | none | filepath | ✅ | — | — |

> 说明：`excel.delete_*` 在配置中归为 L3（破坏性操作），V1.0 返回 `APPROVAL_REQUIRED`；Excel 的 L2 写入仅允许当前任务新建并记录在工作簿归属集合中的文件，其他已有文件一律 `APPROVAL_REQUIRED` 或 `PERMISSION_DENIED`。

## 4. Agent 授权说明

| Agent | 角色 | 授权范围 |
| --- | --- | --- |
| `file_agent` | 文件读取 + Excel 报告生成 | filesystem 全部配置工具 + excel 全部配置工具（L1/L2 可执行；L3 仍返回 `APPROVAL_REQUIRED`） |
| `readonly_agent` | 只读分析 | filesystem 10 个只读工具 + excel 6 个只读工具；任何写入调用返回 `PERMISSION_DENIED` |
| `coding_agent` | 后续 Coding Agent 接入示例 | 仅 filesystem 部分读/写工具，未授权任何 excel 工具 |

未在上述配置中的 Agent（如 `unknown_agent`）没有任何授权工具。

## 5. 资源限制（`limits`）

| 限制 | 默认值 |
| --- | --- |
| `max_calls_per_task` | 200 |
| `max_file_size_bytes` | 52,428,800（50 MB） |
| `max_write_file_size_bytes` | 104,857,600（100 MB） |
| `max_total_written_bytes_per_task` | 209,715,200（200 MB） |
| `max_tool_arguments_bytes` | 1,048,576（1 MB） |
| `max_paths_per_call` | 32 |
