# MCP Server 接入指南（V1.0）

本指南说明如何把新的 MCP Server 接入 Data-Agent 的 MCP Connector。遵循“配置驱动、默认拒绝、先验证后接入”的原则。

## 1. 接入前必须核实的信息

禁止根据记忆或未经验证的工具名/参数编写实现。接入前必须查清：

1. **安装与启动方式**：从官方仓库/包元数据确认实际启动命令、参数与传输模式。
   - 已核实的 Filesystem MCP：`npx -y @modelcontextprotocol/server-filesystem@2.5.0 --read-only <workspace_root>`。
   - 已核实的 Excel MCP：`uvx excel-mcp-server==0.1.8 stdio`。
2. **许可证**：
   - `@modelcontextprotocol/server-filesystem@2.5.0`：包内 `LICENSE` 为 MIT → Apache-2.0 过渡声明（`SEE LICENSE IN LICENSE`）。
   - `excel-mcp-server==0.1.8`：MIT License。
3. **工具 Schema**：必须通过 `discover_tools` 或直接 MCP 客户端调用 `tools/list` 获取真实工具名、输入 Schema、annotations；不要猜测。
4. **安全能力**：Server 是否支持只读启动参数、目录白名单、容器/OS 隔离。若 Server 本身没有路径沙箱（如 `excel-mcp-server` 的 stdio 模式），需在文档中记录并采用 Tool Gateway 强制校验 + 进程级隔离（独立系统用户/容器挂载）。

## 2. 接入步骤

### 2.1 固定版本与启动命令

将验证通过的 Server 版本、依赖和启动命令固定下来；推荐使用带版本号的启动方式（如 `pkg==x.y.z`、`@scope/pkg@x.y.z`）。

### 2.2 在 `conf/mcp_servers.yaml` 注册

示例（新增一个名为 `example` 的 stdio Server）：

```yaml
version: 1

workspace:
  root: workspace
  input_dir: input
  output_dir: output
  temp_dir: temp

servers:
  example:
    enabled: true
    transport: stdio
    command: uvx
    args:
      - "example-mcp-server==0.1.0"
      - "stdio"
    env: {}                      # 仅受控环境变量，禁止敏感键
    cwd: "{workspace_root}"
    connect_timeout_seconds: 60
    call_timeout_seconds: 30
    max_concurrency: 4
    workspace_scope: [input, output, temp]
    access_mode: read_only       # 只读 Server 必须设为 read_only
    max_connect_failures: 2
    retry_read_only_max: 1
```

注意：

- `args` 中占位符仅支持 `{project_root}` 与 `{workspace_root}`；未知占位符会在加载时报错。
- 启动命令与参数是可信服务端配置，不得由模型/普通用户修改，也不通过 shell 解释。
- 若 Server 提供只读启动参数（如 `--read-only`），应同时开启以形成纵深防御。
- Streamable HTTP 为预留能力：可写 `transport: streamable_http` + `url`，但 V1.0 `ServerRegistry.ensure_supported_transport` 会明确拒绝连接；后续扩展点在 `Connection Manager._owner_loop`。

### 2.3 在 `conf/mcp_permissions.yaml` 添加工具策略

先运行发现脚本拿到真实工具名，再逐个配置；未配置的工具默认拒绝：

```yaml
servers:
  example:
    tools:
      read_item:
        level: L1
        path_mode: read
        path_args: [path]
      create_item:
        level: L2
        path_mode: create
        path_args: [path]
      delete_item:
        level: L3
        path_mode: none
        path_args: [path]

agents:
  file_agent:
    allowed_tools:
      - example.read_item
      - example.create_item
      - example.delete_item
```

`path_mode` 语义：

| 值 | 含义 |
| --- | --- |
| `none` | 仅校验路径位于 Server 授权工作区范围内（并重写为绝对路径）；适用于 L3 或纯元数据工具 |
| `read` | 只读：额外校验文件大小限制 |
| `create` | 创建新文件：禁止覆盖 `output` 已有文件（`APPROVAL_REQUIRED`）、禁止写 `input`（`PERMISSION_DENIED`） |
| `modify` | 修改当前任务新建并已记录归属的文件；其他已有文件返回 `APPROVAL_REQUIRED` |

`path_args` 必须填写该工具实际接收路径的参数名（如 `path`、`paths`、`filepath`、`source`/`destination`）。路径参数会在调用前被解析、校验并改写为工作区内绝对路径。

### 2.4 发现并核对真实工具

```python
import asyncio
from app.mcp import MCPConnector, ToolCallContext

async def main():
    async with MCPConnector() as connector:
        result = await connector.discover_tools("example")
        for tool in result.tools:
            print(tool.id, tool.input_schema, tool.schema_hash)
        print(await connector.get_agent_tools("file_agent"))

asyncio.run(main())
```

工具发现结果中的 `schema_hash` 可用于确认固定版本的 Schema；后续重新发现时若 `schema_changed` 非空，需要复核权限策略和参数处理。

### 2.5 编写测试

至少覆盖：

1. 启动 / MCP 连接 / `tools/list` 成功。
2. 真实工具调用成功路径（读取、创建、写入、回读核对）。
3. 未注册工具、未配置权限工具、未授权 Agent 均被拒绝。
4. 错误参数被 JSON Schema 拒绝。
5. 工作区外路径、`..`、符号链接逃逸、敏感文件拒绝。
6. 覆盖已有交付文件 / 删除 / 移动返回 `APPROVAL_REQUIRED`。
7. Server 不可用、调用超时、多 Server 故障隔离。
8. 任务结束后连接与子进程释放。

集成测试必须使用临时工作区（`tmp_path` 或 `tempfile.mkdtemp`），不得修改真实业务数据与用户文件。参考实现：

- `app/tests/test_mcp_filesystem_integration.py`
- `app/tests/test_mcp_excel_integration.py`
- `app/tests/mcp_scripts/filesystem_mcp_smoke.py`
- `app/tests/mcp_scripts/excel_mcp_smoke.py`

## 3. 已接入 Server 的验证结论

### 3.1 Filesystem MCP

- 包：`@modelcontextprotocol/server-filesystem@2.5.0`（npm）
- 启动：`npx -y @modelcontextprotocol/server-filesystem@2.5.0 --read-only {workspace_root}`
- 许可证：包内 LICENSE 为 MIT → Apache-2.0 过渡（`SEE LICENSE IN LICENSE`）
- 实际发现工具（10）：`read_file`、`read_text_file`、`read_media_file`、`read_multiple_files`、`list_directory`、`list_directory_with_sizes`、`directory_tree`、`search_files`、`get_file_info`、`list_allowed_directories`
- Node engines：`>=24`；本次在 Node v22.24.0 上带 warning 验证通过，生产建议使用 Node >=24。
- 安全结论：`--read-only` 不暴露写/删除工具；工作区外访问被 Gateway 与 Server 双重拦截。

### 3.2 Excel MCP

- 包：`excel-mcp-server==0.1.8`（PyPI，uvx 隔离环境运行）
- 启动：`uvx excel-mcp-server==0.1.8 stdio`
- 许可证：MIT
- 实际发现工具（25）：`apply_formula`、`validate_formula_syntax`、`format_range`、`read_data_from_excel`、`write_data_to_excel`、`create_workbook`、`create_worksheet`、`create_chart`、`create_pivot_table`、`create_table`、`copy_worksheet`、`delete_worksheet`、`rename_worksheet`、`get_workbook_metadata`、`merge_cells`、`unmerge_cells`、`get_merged_cells`、`copy_range`、`delete_range`、`validate_excel_range`、`get_data_validation_info`、`insert_rows`、`insert_columns`、`delete_sheet_rows`、`delete_sheet_columns`
- 安全结论：其 stdio 模式没有内置目录沙箱，且 `create_workbook` 会直接覆盖同名文件；必须依赖 Tool Gateway 的创建/修改模式与工作区归属校验。生产部署建议再用独立系统用户或容器挂载限制进程可见目录。
- 已知现象：进程关闭时该 Server 自身可能向 stderr 打印 `ValueError: I/O operation on closed file`（其 finally 打印日志导致），不影响 MCP 调用结果与进程回收。

## 4. 安全接入检查清单

- [ ] Server 版本、许可证、启动命令已核实并固定
- [ ] 启动命令/环境变量仅来自可信配置，不接收模型/用户输入
- [ ] 若 Server 支持只读/目录参数，已开启纵深防御
- [ ] `workspace_scope` 最小化；`access_mode` 正确设置为 `read_only` / `read_write`
- [ ] 所有工具已逐个配置等级、`path_mode`、`path_args`；未配置工具保持默认拒绝
- [ ] 写工具只允许在 `output`/`temp/<task_id>` 创建或修改本任务新建文件
- [ ] 删除/移动/覆盖类操作标记 L3，返回 `APPROVAL_REQUIRED`
- [ ] 集成测试使用临时工作区并断言原始输入未被修改
- [ ] 记录已知限制与进程级隔离方案
