# CLI 命令参考

CodeEvolution 的日常操作——注册仓库/逻辑服务、创建分析快照、查看知识维度、生成多仓拓扑、ADR、追溯图等——都可以在 Web 面板中完成。本页汇总用于自动化、脚本和 MCP 集成的命令行用法；完整参数以 `codeevolution --help` 与 `codeevolution/cli.py` 为准。

以下命令默认在 `services/codehistory` 目录执行，并使用虚拟环境中的可执行文件 `.venv/bin/codeevolution`。

## 仓库与服务管理

```bash
# 注册单个代码仓
.venv/bin/codeevolution register -n my-svc -r /path/to/repo

# 将多个仓库注册为一个逻辑服务（例如前端 + 后端）
.venv/bin/codeevolution register -n mall -r /path/to/mall -r /path/to/mall-admin-web

# 扫描目录发现 git 仓库
.venv/bin/codeevolution discover -d <dir>

# 查看已注册服务与健康检查
.venv/bin/codeevolution repos
.venv/bin/codeevolution check
```

## 单仓知识提取

针对已发布快照查询 17 维知识：

```bash
.venv/bin/codeevolution knowledge --snapshot-id <snapshot-id> [-s <section>]
```

常用 section：`api`、`modules`、`entities`、`layers`、`config`、`deps`、`auth`、`heatmap`、`errors`（需 `--llm`）、`states`（需 `--llm`）、`interface`、`interface-contract`、`adr`。

相关命令：

```bash
# 公开接口契约（SDK/Library）：显式导出 + 无内部调用方的可达根
.venv/bin/codeevolution interface-contract --snapshot-id <id> [-o interface-contract] [--format json]

# 业务规则地图：接口规则 → 资源分组 → 服务级规则（基于已生成的 API 解释）
.venv/bin/codeevolution rule-map --snapshot-id <id> [--level service|group|interface] [--format markdown|json]
.venv/bin/codeevolution rule-map --view-id <view-id>   # 跨服务规则（需先生成拓扑 Artifact）

# 分层规则：从现有代码图反推声明，再按声明检查（支持基线，存量渐进收紧）
.venv/bin/codeevolution layers init --db .codegraph/codegraph.db
.venv/bin/codeevolution layers check --db .codegraph/codegraph.db
.venv/bin/codeevolution layers check --db .codegraph/codegraph.db --write-baseline
```

## ADR

```bash
# 生成 MADR 4.0 草稿
.venv/bin/codeevolution adr gen --snapshot-id <id> --commit HEAD
.venv/bin/codeevolution adr gen --snapshot-id <id> --text "网关从 Node 迁移到 Rust"
.venv/bin/codeevolution adr gen --snapshot-id <id> --file app/payments.py
.venv/bin/codeevolution adr gen --snapshot-id <id> --history --limit 20
.venv/bin/codeevolution adr gen --snapshot-id <id> --commits <sha1>,<sha2>

# 提交表格：分页覆盖整个 git 历史，未给出的跳过原因可人工核对
.venv/bin/codeevolution adr commits --snapshot-id <id> --scan --limit 50
.venv/bin/codeevolution adr override <sha> --snapshot-id <id>

# 输出模板与提示词
.venv/bin/codeevolution adr template show --snapshot-id <id>
.venv/bin/codeevolution adr prompts set --snapshot-id <id> --kind commit --file prompt.md

# 回测（Agent 或提示词）
.venv/bin/codeevolution adr backtest <draft-id> [--mode agent|prompt]
.venv/bin/codeevolution adr backtest --drafts <id1>,<id2> [--detach]
.venv/bin/codeevolution adr backtest-runs list|show|logs|cancel <run-id>

# Agent 回测任务的控制接口
.venv/bin/codeevolution adr agent context|read|search|git|graph --run-id <id>
.venv/bin/codeevolution adr agent write --run-id <id> --file result.json
.venv/bin/codeevolution adr agent config --runner acp|dsh|claude|codex|custom [--acp-provider claude|codex|opencode]

# 人工审批、精修与导出
.venv/bin/codeevolution adr review <draft-id> --approve --rating 4 --comment "同意" --reviewer alice
.venv/bin/codeevolution adr edit <draft-id> --file refined.md --editor alice --note "精简措辞"
.venv/bin/codeevolution adr list --snapshot-id <id>
.venv/bin/codeevolution adr show <draft-id>
.venv/bin/codeevolution adr debug <generation-id>
.venv/bin/codeevolution adr export <draft-id>
```

ADR 的提交表格分页、生命周期状态、AI 分诊、审批与交付溯源等完整语义见 [AGENTS.md](../AGENTS.md) 的「ADR」相关小节。

## 多仓微服务

```bash
# 先 register 注册服务，并在页面/API 创建 Graph View
.venv/bin/codeevolution topology --view-id <view-id>    # 统一服务拓扑
.venv/bin/codeevolution impact --view-id <view-id> --service <member-id>
.venv/bin/codeevolution flow --view-id <view-id> --service <member-id> --entry-id <entry-id>
```

## 提交追溯图

```bash
# 从 git 历史推断需求/问题，连接代码文件与已有用例
.venv/bin/codeevolution trace build --repo .                  # 构建并写入 <data>/traceability.db
.venv/bin/codeevolution trace show --repo . [--relations]     # 查看 JSON（--relations 附带原始边）
.venv/bin/codeevolution trace report --repo . -o traceability.md
```

## Web 面板与 MCP

```bash
.venv/bin/codeevolution web --port 8765              # 启动 Web 控制台
.venv/bin/codeevolution serve --transport stdio      # 启动快照 MCP Server
```

## 能力与命令对应

| # | 能力 | CLI 命令 |
|---|------|------|
| 1 | API 契约 | `knowledge --snapshot-id <id> -s api` |
| 2 | ADR 生成与导出 | `adr gen --commit HEAD` / `adr export <draft-id>` |
| 3 | 模块拓扑 | `knowledge --snapshot-id <id> -s modules` |
| 4 | 核心实体 | `knowledge --snapshot-id <id> -s entities` |
| 5 | 分层违规 | `knowledge --snapshot-id <id> -s layers`；Web「分层违规」分区内可视化增删分层、勾选依赖方向、行内允许/加入基线/查看源码 |
| 6 | 配置消费图 | `knowledge --snapshot-id <id> -s config` |
| 7 | 外部依赖清单（代码 + 配置 + 构建清单） | `knowledge --snapshot-id <id> -s deps` |
| 8 | 权限模型 | `knowledge --snapshot-id <id> -s auth` |
| 9 | 热力图 | `knowledge --snapshot-id <id> -s heatmap` |
| 10 | 错误目录 | `knowledge --snapshot-id <id> -s errors --llm` |
| 11 | 状态机 | `knowledge --snapshot-id <id> -s states --llm` |
| 12 | 统一服务拓扑 | `topology` |
| 13 | 跨仓变更影响 | `impact --view-id <id> --service <member-id>` |
| 14 | 全通道流程追踪 | `flow --view-id <id> --service <member-id> --entry-id <entry-id>` |
| 15 | 跨服务实体对齐 | Web/API Graph View |
| 16 | 服务发现+健康检查 | `discover` / `check` |
| 17 | 公开接口契约 (SDK/Library，非 HTTP 面) | `knowledge --snapshot-id <id> -s interface` / `interface-contract` |
