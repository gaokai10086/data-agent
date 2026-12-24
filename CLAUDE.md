# CLAUDE.md（Claude Code 适配入口）

本项目的统一规则、上下文加载顺序与修改红线全部维护在 [AGENTS.md](AGENTS.md)。在 Claude Code 中工作时，**先读取 `AGENTS.md` 并遵守其中规则**，本文件只补充客户端使用约定，不重复业务规则。

## Claude Code 使用约定

1. 默认只读取与本任务直接相关的上下文层级（见 `AGENTS.md` 第 2 节），避免一次加载全部历史文档。
2. 历史文档（如 `docs/anomaly_react_architecture.md`、`docs/项目结构说明.md`）顶部已标注状态，不要将其中的旧路径当作当前实现。
3. 项目中可能同时存在未提交改动（如当前上下文文档、README 与既有文档同步修改）。不要用 `git checkout/reset/clean` 等操作覆盖或清理它们；MCP 与 gold_v1/v2 已于 `025512b` 自动同步提交。
4. 未经明确要求，不执行 `git commit`、`git push`、正式评测运行或大规模模型调用。
5. 修改代码前先确认真实文件路径（当前为 `app/agent/...`，不是旧文档中的 `app/data_agent/`）。
6. 完成后如涉及架构、口径、状态或交接变化，按 `AGENTS.md` 第 6 节更新对应文档。
