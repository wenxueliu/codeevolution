# AGENTS.md

> **CodeEvolution** — 代码仓功能演进分析 + 业务知识逆向系统。

本文件是本服务唯一的项目文档（合并自原 `CLAUDE.md` 与 `AGENTS.md`，去掉了二者互相 `@` 引用造成的循环）。`CLAUDE.md` 仅作入口指向本文件；Claude Code 会自动加载同级的 `CLAUDE.md` 与 `AGENTS.md`，因此只需编辑本文件。

## 项目概述

CodeEvolution 三大子系统：

1. **Evolution Engine** — 分析 git 历史，以「功能」（入口点 + 调用树）为单位追踪代码演进
2. **Knowledge Extractor** — 从代码逆向业务知识（三阶段 11 维），服务产品/架构/开发/测试/运维
3. **Cross-Repo Analyzer** — 多仓微服务统一拓扑：跨服务调用拼接 + 影响分析 + 流程追踪 + 实体对齐

## 工作原则

- **尽量使用 subagent**：复杂/多步骤/跨文件搜索或分析任务，优先通过 Agent 工具启动 subagent 并行处理。
- **先读设计文档**：修改代码前先理解 `docs/design.md` 中的架构决策。
- **改完代码自动打包重启**：后端/前端/依赖变更后按下方「自动打包与重启」执行。

## 技术栈

- Python 3.10+ / SQLite (WAL) / FastMCP / networkx / openai（可选）
- 前端 Vue 3 + Vite（`web/`），后端 FastAPI（`codeevolution/api.py`）
- **代码解析完全委托 CodeGraph**（`@colbymchenry/codegraph` v0.9.x）：直接读目标仓库 `.codegraph/codegraph.db`（SQLite）取图谱，无需 CodeGraph 服务进程；使用前需在目标仓库先跑 `codegraph init`；覆盖 30+ 语言。



## 跨平台支持（Windows / Linux / macOS）

**本服务必须同时支持 Windows、Linux、macOS**，不能只保证开发机（Linux）能跑。功能、脚本、子进程、文件读写都要在三平台成立；平台差异只允许出现在 `codeevolution/platform.py`。

### 硬性规则

1. 进程启动/终止统一走 `platform.start_process()` / `platform.terminate_process()`：POSIX 用进程组 `SIGTERM → SIGKILL`，Windows 用 `creationflags` + `taskkill /T`。业务代码禁止直接 `os.killpg` / `os.getpgid` / `preexec_fn`。
2. 配置中的命令行用 `platform.split_command()` 解析、`platform.join_command()` 展示/记录。禁止用 `shlex.split()` 解析 Windows 路径（POSIX 规则会吃掉反斜杠）；`bytes` 命令按 UTF-8 → GB18030 回退解码。
3. 子进程 stdio 固定 UTF-8：`text=True` 必须同时给 `encoding="utf-8", errors="replace"`，不能依赖 Windows ANSI 代码页（中文环境是 GBK），否则 ACP JSON-RPC / Agent 输出会乱码。
4. 文件读取统一走 `codeevolution/text_encoding.py`（BOM / UTF-16 / GB18030）；写入显式 `encoding="utf-8"`，ADR 与 `index.md` 按现有约定带 BOM。
5. 路径只用 `pathlib.Path` / `os.path`，禁止硬编码 `/`、`/tmp`、`~`；临时目录用 `tempfile`，不假设大小写敏感、路径长度 <260 或 POSIX 权限位。
6. 禁止把 POSIX-only 原语引入业务代码：`fcntl`、`termios`、`pwd`、`os.fork`、`os.getuid`、无保护的 `signal.SIGKILL`、`chmod` 权限假设等。
7. 平台分支必须可测：涉及平台差异的函数要提供可注入参数（例如 `split_command(raw, windows=True)`），测试覆盖另一平台分支，不能只靠"在 Windows 上手动跑一遍"。

### Windows 专项检查

- PowerShell / cmd 下启动服务、`npm` 脚本与 `npx` 适配器均可用，路径中的空格、中文与 GBK 字节不能导致解析失败。
- 取消/超时必须连子进程树一起退出（`npx → node → claude/codex`），不能留下孤儿进程。
- 前端构建、重启脚本与测试命令在 Windows 下不依赖 Bash 专有语法。

## 模型调用（OpenAI 兼容 / ACP）

所有模型调用（ADR 生成、代码/接口解释、业务规则、术语识别、问答、Phase 3 抽取）统一经
`codeevolution/semantic/client.py` 的 `build_llm_client()` 选择传输方式：

- `provider=openai`（默认）：OpenAI 兼容 HTTP，环境变量 `OPENAI_API_KEY` /
  `ANTHROPIC_API_KEY`，或页面「LLM 设置」保存到 `~/.codeevolution/llm-config.json`。
- `provider=acp`：按 [ACP](https://agentclientprotocol.com/)（Agent Client Protocol）通过
  stdio 适配器执行单轮 prompt：`initialize → session/new → session/prompt → 收集
  agent_message_chunk → close`。内置适配器预设：
  `claude`（`npx -y @agentclientprotocol/claude-agent-acp`）、
  `codex`（`npx -y @agentclientprotocol/codex-acp`）、`opencode`（`opencode acp`），
  也可配置自定义 argv。适配器只返回文本（忽略 thought chunk），不参与仓库读写：
  默认权限 `deny`，工作目录默认 `~/.codeevolution/acp-workspace`。

新增一个预设 Agent 只需在 `codeevolution/acp_providers.py` 的 `ACP_PROVIDER_SPECS`
增加一条 `{id, label, command}`：配置校验、`GET /api/acp-providers` 目录、CLI 的
`--acp-provider`、Pydantic 校验、ADR runner 与 Web 两处下拉都从该注册表派生，
前端只在末尾追加「自定义命令」选项。适配器没有对应的 preset 时，直接在页面选
「自定义命令」即可，无需改代码。

一个配置只保留一个适配器进程：`build_llm_client()` 按配置指纹复用
`ACPLLMClient`，每次 `complete()` 在同一进程上新建 `session/new`（避免上一次
prompt 的上下文污染），并发调用在该适配器上串行；空闲
`CODEEVOLUTION_ACP_IDLE_TIMEOUT`（默认 300s，页面可配「空闲关闭」）后自动关闭，
服务关闭时统一 `close_shared_llm_clients()`。因此批量代码解释不会为每个接口
重启 `npx`/`claude`，只有进程崩溃或配置变化才会重新拉起。每个 prompt 结束后
优先按 `initialize` 返回的 `agentCapabilities.sessionCapabilities.close` 能力
调用 `session/close` 释放当前 session（`-32002` 视为已关闭，不删除磁盘历史）；
适配器不支持该能力时，进程在累计 10 个 session 后整体回收；`session/close`
失败时立即回收进程，下一次调用再重新 `initialize`。

首次使用某个适配器时 `npx` 需要下载它（实测 Claude 适配器约 2 分钟）；`initialize`
使用 `acp_timeout_seconds`（默认 300s）作为超时。不要中途杀掉安装进程，否则 npx
缓存里的内置 `claude` 二进制会被截断，之后 `session/new` 返回 `Internal error`
（错误详情现在会带上 `error.data.details` 与适配器 stderr）。修复：删除对应的
`~/.npm/_npx/<hash>` 目录后重新执行 `npx -y @agentclientprotocol/claude-agent-acp`。

环境变量：`CODEEVOLUTION_LLM_PROVIDER=acp`、`CODEEVOLUTION_ACP_PROVIDER`、
`CODEEVOLUTION_ACP_COMMAND`、`CODEEVOLUTION_ACP_CWD`、
`CODEEVOLUTION_ACP_PERMISSION_POLICY`（`deny` / `deny_edit` / `allow_once`，默认 `deny`）、
`CODEEVOLUTION_ACP_TIMEOUT`（默认 300s）、`CODEEVOLUTION_ACP_IDLE_TIMEOUT`（默认 300s）。
页面「LLM 设置」的接入方式、Agent、适配器命令、会话目录、权限策略、超时、空闲关闭
与连接测试走同一套配置；ACP 的进程复用降低了延迟，但单次 prompt 仍由 Agent 推理
（通常慢于 HTTP 模型），批量解释可按需选择传输方式。

跨平台（Windows）：命令解析统一走 `platform.split_command`（Windows 反斜杠与引号按
CommandLineToArgvW，单引号兼容，GBK/GB18030 字节自动解码），展示/记录走
`platform.join_command`；ACP 与回测 Agent 的 stdio 固定 UTF-8（不再跟随 Windows ANSI
代码页）；终止进程树统一 `platform.terminate_process`（POSIX 进程组 SIGTERM→SIGKILL，
Windows `taskkill /T`），业务代码里不再直接调用 `os.killpg`。

## 常用命令

```bash
# 前置：为目标仓库建立代码图谱
npm i -g @colbymchenry/codegraph@0.9.x && cd <repo> && codegraph init

# 快照分析：先通过 Web API 创建 analysis run，再对已发布快照查询知识
codeevolution knowledge --snapshot-id <snapshot-id> [-s api]

# ADR：从提交/文件/文本/历史生成草稿，查看调试映射，导出到仓库 docs/adr
codeevolution adr gen --snapshot-id <id> --commit HEAD
codeevolution adr gen --snapshot-id <id> --text "网关从 Node 迁移到 Rust"
codeevolution adr gen --snapshot-id <id> --file app/payments.py
codeevolution adr gen --snapshot-id <id> --history --limit 20
codeevolution adr gen --snapshot-id <id> --commits <sha1>,<sha2>
codeevolution adr commits --snapshot-id <id> --scan --limit 50
codeevolution adr template show --snapshot-id <id>
codeevolution adr backtest <draft-id> [--mode agent|prompt]
codeevolution adr backtest --drafts <id1>,<id2> [--detach]
codeevolution adr backtest-runs list|show|logs|cancel <run-id>
codeevolution adr agent context|read|search|git|graph --run-id <id>
codeevolution adr agent write --run-id <id> --file result.json
codeevolution adr agent config --runner acp|dsh|claude|codex|custom [--acp-provider claude|codex|opencode]
codeevolution adr review <draft-id> --approve --rating 4 --comment "同意" --reviewer alice
codeevolution adr edit <draft-id> --file refined.md --editor alice --note "精简措辞"
codeevolution adr list --snapshot-id <id>
codeevolution adr show <draft-id>
codeevolution adr debug <generation-id>
codeevolution adr export <draft-id>
codeevolution adr prompts set --snapshot-id <id> --kind commit --file prompt.md

# 分层规则：从现有代码图反推声明，再按声明检查（支持基线，存量渐进收紧）
codeevolution layers init --db .codegraph/codegraph.db
codeevolution layers check --db .codegraph/codegraph.db
codeevolution layers check --db .codegraph/codegraph.db --write-baseline

# 多仓分析（先 register 注册服务）
codeevolution register -n <name> -r <repo>
codeevolution topology --view-id <view-id>
codeevolution impact --view-id <view-id> --service <member-id>
codeevolution flow --view-id <view-id> --service <member-id> --entry-id <entry-id>

# 公开接口契约（SDK/Library）：显式导出 + 无内部调用方的可达根
codeevolution interface-contract --snapshot-id <id> [-o interface-contract] [--format json]

# 业务规则地图：接口规则 → 资源分组 → 服务级规则（基于已生成的 API 解释）
codeevolution rule-map --snapshot-id <id> [--level service|group|interface] [--format markdown|json]
codeevolution rule-map --view-id <view-id>          # 跨服务规则（需先生成拓扑 Artifact）

# 提交追溯图：从提交推断需求/问题，连接代码文件与已有用例
codeevolution trace build --repo .                  # 构建并写入 <data>/traceability.db
codeevolution trace show --repo . [--relations]     # 查看 JSON（--relations 附带原始边）
codeevolution trace report --repo . -o traceability.md

# Web 控制台
codeevolution web                    # http://0.0.0.0:8765
```

### 前端国际化约定

- Web 控制台支持简体中文（`zh`）和英文（`en`），默认使用中文；语言选择保存在浏览器 `localStorage`，可通过顶部导航的语言按钮切换。
- Snapshots、Graph View、知识中心及其调用链/解释侧栏的用户可见文案必须经过 `web/src/i18n.js` 的 `t()` 翻译，不得直接新增中英文混排的硬编码文案。
- 新增页面文案时，同时补充 `zh` 与 `en` 词条；动态数量、名称和状态使用 `{count}`、`{name}` 等占位符，不能通过字符串拼接绕过翻译。
- API 返回的仓库名、路径、符号名、模型名、错误详情和知识内容属于业务数据，原样展示，不进入界面词条；状态码/阶段码由前端统一映射为当前语言。
- 语言切换必须保持路由、Snapshot/View 上下文和进行中的异步任务不变；切换后只重新渲染文案，不重复触发数据请求。
- 国际化验收至少覆盖：默认中文、英文切换与持久化、Snapshots/Graph View/知识中心无混合 UI 文案、动态状态和无数据/错误状态双语显示。

国际化实施方案：第一阶段采用轻量级本地词典和统一 `t(key, params)` 接口，覆盖当前 Web 控制台核心页面；第二阶段将词典按页面拆分并加入缺失 key 检查、英文伪本地化和视觉回归；第三阶段再评估引入成熟 ICU messageformat 能力，以支持复数、日期和更复杂的区域格式化。后端 API 保持语言无关，必要时由请求头或用户设置扩展服务端生成内容的语言偏好。

完整命令以 `codeevolution --help` 与 `codeevolution/cli.py` 为准；旧的
`backfill`、`update`、演进 `status` 和 `init-all` 已移除。

## 能力矩阵（17 维 × 5 角色，兼作命令速查）

| # | 能力 | 产品 | 架构 | 开发 | 测试 | 运维 | 命令 |
|---|------|:---:|:---:|:---:|:---:|:---:|------|
| 1 | API 契约 | x | x | x | x | | `knowledge --snapshot-id <id> -s api` |
| 2 | ADR 生成与导出 | x | x | x | | | `adr gen --commit HEAD` / `adr export <draft-id>` |
| 3 | 模块拓扑 | | x | x | | | `knowledge --snapshot-id <id> -s modules` |
| 4 | 核心实体 (PageRank) | | x | x | | | `knowledge --snapshot-id <id> -s entities` |
| 5 | 分层违规 | | x | | | | `knowledge --snapshot-id <id> -s layers`；Web「分层违规」分区内可视化增删分层、勾选依赖方向、行内允许/加入基线/查看源码 |
| 6 | 配置消费图 | | | | | x | `knowledge --snapshot-id <id> -s config` |
| 7 | 外部依赖清单（代码 + 配置 + 构建清单） | | x | | | x | `knowledge --snapshot-id <id> -s deps` |
| 8 | 权限模型 | | x | | | x | `knowledge --snapshot-id <id> -s auth` |
| 9 | 热力图 | | x | x | | | `knowledge --snapshot-id <id> -s heatmap` |
| 10 | 错误目录 | | | | x | x | `knowledge --snapshot-id <id> -s errors --llm` |
| 11 | 状态机 | x | | | x | | `knowledge --snapshot-id <id> -s states --llm` |
| 12 | 统一服务拓扑 | | x | x | | x | `topology --view-id <id>` |
| 13 | 跨仓变更影响 | | x | x | x | | `impact --view-id <id> --service <id>` |
| 14 | 全通道流程追踪 | | x | x | x | x | `flow --view-id <id> --service <id>` |
| 15 | 跨服务实体对齐 | | x | x | | | Web/API Graph View |
| 16 | 服务发现+健康检查 | | | | | x | `discover` / `check` |
| 17 | 公开接口契约 (SDK/Library，非 HTTP 面) | x | x | x | x | | `knowledge --snapshot-id <id> -s interface` / `interface-contract` |
| 18 | 提交追溯图（提交 → 需求/问题 → 文件/用例） | x | x | x | x | | `trace build/show/report`；Web「追溯图」 |

ADR 的核心是**用模型生成**，不是读取已有文档：

- **提交表格**：`adr commits` **分页覆盖整个 git 历史**（`--offset/--limit`，默认每页 50、
  上限 100），总数与 `git rev-list --count HEAD` 一致；**合并提交保留在表中并直接标为已跳过**
  （不送 AI 分诊、不可勾选生成），工具栏「包含合并提交」开关（默认勾选）与
  `--no-merges` / `?include_merges=false` 可隐藏，随后规则过滤文档/测试/lockfile
  噪声（也标为已跳过），再由「提交分诊」提示词按**当前页**判断 bug fix、lint、test-only 等；
  结果按 `(member, sha)` 缓存，提交行与草稿/生成记录按每条提交的最新记录全量映射（不再截断）。
  每行展示生命周期状态：待生成（pending）→ 排队中（queued）→ 生成中（generating）→
  待校验（generated）→ 待审批（backtested）→ 已通过/已驳回（approved/rejected）→
  已导出（exported），另有已跳过（skipped）与失败（failed）；状态计数与已处理进度始终按
  **整段历史**统计（不受翻页/过滤影响），并支持按状态（`--stage` / `?stage=`）、
  候选判定（`--candidate` / `?candidate=`）、跳过原因（`--reason` / `?reason=`）过滤，
  日期正/倒序（`--order asc|desc`，表头「日期」可点击切换）与日期范围（`--since/--until`）。
  历史超过 20000 个提交时要求先缩小日期范围，避免给出
  只覆盖部分历史的进度。已跳过（合并提交除外）支持**人工驳回**：驳回后恢复为候选（pending）、
  生成时强制越过规则过滤与 AI 跳过判定，可重新生成（生成提示词会附「人工复核」说明）；若模型
  仍返回 `is_decision: false`，该次生成记为 `failed`（`override_refused`）并保留可重试，不会
  再次悄悄回到「已跳过」。也可「恢复跳过」撤销（`adr override <sha>` 与
  `POST /api/adr/commits/{sha}/override`，记录 reason/actor 与时间）。
  草稿/生成列表单页上限由 `CODEEVOLUTION_ADR_LIST_LIMIT`
  控制（默认 5000，兼容旧名 `CODEHISTORY_ADR_LIST_LIMIT`），并支持 `offset` 翻页。
  支持单个生成、勾选批量生成（`adr gen --commits`）。
- **生成**：`adr gen` 支持 `--commit`、`--file`、`--text`、`--history`、`--commits`；
  提示词按「服务 × 来源类型」版本化（commit/file/text/triage/backtest 五类）。模型调用报错
  （含以 JSON 返回的 provider 错误、缺少 `is_decision`/`verdict` 的响应）一律记为
  `failed`（可重试），只有模型明确返回 `is_decision: false` 才标记为已跳过；失败提交仍属于
  「全选待生成」范围，可一键重试，避免把报错误判成「不构成架构决策」。「全选待生成（N）」
  返回当前筛选下的全部待生成提交（上限与提交表一致，20000 个提交），一次批量生成可全部入队；
  超过上限时接口显式报错，不再静默截断。批量响应只返回生成摘要（id/状态/来源），
  不带 diff 与提示词，避免大批量轮询传输整份提交内容。
- **输出模板**：默认 MADR 4.0，可按服务覆盖；占位符包括 `{{frontmatter}}`、`{{title}}`、
  `{{context}}`、`{{drivers}}`、`{{options}}`、`{{outcome}}`、`{{consequences}}`、
  `{{confirmation}}`、`{{options_detail}}`、`{{evidence}}`，`{{title}}` 必填。
- **回测（Agent 优先）**：`adr backtest <draft-id> --mode agent`（默认）为每个草稿创建
  一条持久化的 `adr_backtest_runs`，由后台 worker 启动带工具的 Agent 子进程。默认
  `native_tools=true`：Agent 用自带的 Read/Grep/Glob（或 Bash）直接读仓库，只用
  `adr agent context` 引导、`adr agent graph` 查代码图（`.codegraph/codegraph.db`）、
  `adr agent write/fail` 提交；关闭 `native_tools` 后任务书改用
  `adr agent read/search/git` 这套受控 CLI（为只有 shell 的自定义 runner 保留）。结构化结果
  写入 run 工作区的 `result.json`，再调用 `adr agent write` 提交。
  服务端校验 schema v2、证据路径必须位于仓库内且行号有效，然后：
  1. 写入 `adr_backtests`（verdict/confidence/reasons/evidence/claims/contradictions/
     checked/limitations，`mode=agent`、`run_id`）；
  2. 在 ADR 草稿末尾同步 `<!-- codeevolution:backtest:start/end -->` 包裹的「回测记录」，
     导出时随 ADR 进入 `docs/adr`；若草稿此前已审批，内容变化会按「编辑」语义重置审批；
  3. 在 `docs/adr/backtests/` 写入独立报告（导出时重命名为 `<NNNN>-<slug>.backtest.md`），
     并在导出 frontmatter 的 `provenance.backtest` 记录 verdict/confidence/run_id/report。
  Runner 支持 `acp`（ACP 适配器，预设 claude / codex / opencode，也可配置适配器命令）、
  `dsh`（默认 `dsh headless`）、`claude`、`codex` 与自定义命令，可用
  `adr agent config` 或 `GET/PUT /api/adr/agent-settings` 配置；超时（默认 600s）、空闲超时
  （180s）、并发、失败回落提示词模式、是否写报告、是否使用原生读取工具均可配置。Web 提交表格的「回测」走异步
  run：显示「回测中...」、已耗时、取消与日志入口；无草稿时点击给出「先生成草稿」提示，
  失败/取消不再静默。
- **批量回测**：提交表格勾选（「批量回测（N）」只统计已生成/待审批且已有草稿的提交）与
  「其他来源草稿」勾选都调用 `POST /api/adr/backtest-runs/batch`（`draft_ids` ≤200，去重），
  服务端为每个草稿创建同一 `batch_id` 的 `queued` run 并交给 worker 池，并发仍由
  `max_concurrency` 控制；`GET /api/adr/backtest-runs/batches/{batch_id}` 返回
  counts/progress/items（含每个 run 的 verdict 与 confidence），`GET /api/adr/backtest-runs?batch_id=`
  可列出批次。已有活动 run 的草稿按 `skipped` 返回原因（不静默重复排队），已导出草稿同样跳过。
  Web 显示「批量回测进度」卡片（排队/回测中/成功/失败/已取消、进度条、逐草稿结果、取消全部、
  关闭），完成后自动刷新提交表与草稿表；CLI 为 `adr backtest --drafts <id1>,<id2>`。
- **提示词回测（兼容）**：`adr backtest <draft-id> --mode prompt` 保留原来的一次性提示词
  调用（`POST /api/adr/drafts/{id}/backtest`），同样会同步 ADR 回测记录与报告；Agent runner
  不可用且配置 `fallback_to_prompt=true` 时自动回落到该模式（run 的 `mode=prompt`）。
- **Agent 审计**：`adr_backtest_runs` 保存 workspace、命令、exit code、耗时、取消标记、
  `result_digest`、日志路径；`adr backtest-runs show/logs` 与
  `GET /api/adr/backtest-runs/{id}` 可查看，服务重启会把中断的 run 标为 failed 并重排 queued。
- **重进恢复**：生成与回测都在服务端线程池执行，离开页面/刷新浏览器不会取消任务。重新进入
  ADR 工作台时会按 snapshot 查询 `GET /api/adr/generations?status=queued,running` 与
  `GET /api/adr/backtest-runs?snapshot_id=…&status=queued,running,validating`，恢复单次生成
  卡片、批量进度卡（由活动的 `batch_id` 取 `/api/adr/batches/{id}`）和回测的已耗时/日志/取消，
  并续上对应轮询；提交表存在排队/生成中行时还有一条轻量列表轮询，直到这些行结束。
  批次与 run 身份以 SQLite 为准，不再只存在浏览器内存里。
- **人工审批**：`adr review <draft-id> --approve|--reject [--rating 1-5] [--comment]
  [--reviewer]`；审批后才允许 `adr export` 写入仓库 `docs/adr` 并重建索引（未审批返回 409）。
- **精修与版本**：`adr edit <draft-id> --file refined.md [--title] [--editor] [--note]`
  （`PUT /api/adr/drafts/{id}`）把改写后的 MADR 存为新版本：`revision + 1`、审批重置为
  pending、旧回测失效；已导出草稿不可再编辑或重新审批（409）。
- **草稿删除与状态回退**：表格/草稿列表的「删除」调用 `DELETE /api/adr/drafts/{id}`，
  只删除本地 `adr_drafts` 行并让该提交回到「待生成」，可重新生成；**不删除**仓库里已导出的
  `docs/adr` 文件、不删除生成调试记录（`adr debug` 仍可查），当前也不级联清理该草稿的
  回测/修订行。已导出草稿仍可删除，但仓库文件保留，重新生成并导出会分配新编号文件。
  删除与「回退」语义不同、不要混用：编辑草稿存为新 revision 并重置审批、审批可在导出前改判、
  「恢复跳过」撤销人工驳回；已导出后不可编辑或再审批，也**没有**「撤销导出」，需手工处理
  仓库文件并重建 `index.md`。
- **交付物溯源**：导出时在 frontmatter 注入 `provenance:`（draft/generation、model、
  prompt_digest、evidence、editor、reviewer、exported_at），重复导出只替换该块。
- **调试映射**：每次生成/回测都保存来源内容、实际渲染提示词、模型原始响应、解析结果与
  耗时；`adr debug <generation-id>` 与 `GET /api/adr/generations/{id}` 可直接查看。
- **编码与 Windows**：导出的 ADR 与 `index.md` 以 UTF-8（带 BOM）写入，Windows 记事本、
  资源管理器预览等可直接识别而不再乱码；读取侧同时兼容 BOM、UTF-16 与 GB18030，
  仓库中存量 GBK 文档、GBK 提交信息和非 UTF-8 源文件会按原语言解码，而不是变成 `�`
  （统一入口 `codeevolution/text_encoding.py`）。已生成的历史草稿不会自动重编码，
  需要重新生成才能覆盖来源中的替换字符。

所有状态机数据落在 `~/.codeevolution/adr.db`（`adr_prompts` / `adr_generations` /
`adr_drafts` / `adr_draft_revisions` / `adr_templates` / `adr_commit_scans` /
`adr_commit_overrides` / `adr_backtests` / `adr_backtest_runs` / `adr_agent_settings`）；
Agent run 的工作区、任务书、`result.json` 与日志位于
`~/.codeevolution/adr-backtest-runs/<run-id>/`。分析发布时仍会读取
仓库已有 ADR 进入 Snapshot facts（`-s adr`）并执行 R1/R2 结构校验；旧 Snapshot 返回
`available: false` 而不是报错。

## 提交追溯图

在没有外部需求/缺陷库接入时，`trace` 直接从 git 历史推断需求与问题，并建立多对多关系图：

- **节点**：`commit`、`requirement`（feat 提交聚类）、`issue`（fix 提交聚类）、`file`、`test`（代码仓已有用例）。
- **边**：`commit -implements-> requirement`、`commit -fixes-> issue`、`issue -affects-> requirement`、
  `commit -touches-> file`、`test -covers-> file`、`commit -changes_test-> test`、
  `test -verifies-> commit`、`requirement/issue -verified_by-> test`。
- **聚类**：按 Conventional Commit 的 scope（缺失时从最深业务目录推导），结合时间窗口与
  主题相似度；`core` 这类共享层使用更紧的窗口与簇大小上限，避免把不相关功能并成一个需求。
- **用例发现**：Python 用 `ast` 解析 `test_*` 函数与 import，JS/TS 扫描 `it()/test()` 与 import；
  覆盖关系来自静态 import 与路径启发式，不代表运行覆盖率。
- **置信度**：每条边保存 `confidence`、`method`、`evidence`；需求/问题本身也带置信度，
  界面统一标注为推断结果，不能当作业务事实。
- **一对多 / 多对多**：关系表不假设 1:1；一个提交可服务多个需求，一个需求可横跨多个提交，
  同一提交修复多个问题也允许。

数据落在 `~/.codeevolution/traceability.db`（`trace_repos` / `trace_commits` /
`trace_requirements` / `trace_issues` / `trace_tests` / `trace_relations`）。
API：`POST /api/traceability/build`（body `{"repo": "/abs/path"}`）与
`GET /api/traceability?repo=/abs/path[&include_relations=true]`；Web 入口为「追溯图」页面。

## 自动打包与重启

修改 codeevolution 代码后，Agent 自动执行打包和重启。

### 触发条件

以下变更应触发自动打包+重启：

- **后端代码变更**: `codeevolution/*.py` 任意 Python 源文件
- **前端代码变更**: `web/src/**` 任意 Vue/JS/CSS 文件
- **依赖变更**: `pyproject.toml` 或 `web/package.json`

纯文档变更（`*.md`）和 CI 配置（`.github/`）不需要打包重启。

### 自动打包

```bash
# 在服务根目录执行
cd services/codehistory

# 构建前端（npm ci + npm run build → web/dist/）
.venv/bin/python scripts/service.py build
```

`build` 做了两件事：
1. 每次执行 `npm ci`（避免跨操作系统复用原生 Rollup/esbuild 依赖）
2. `npm run build`（Vite 构建到 `web/dist/`）

后端是 Python 源码直读 (`python -m codeevolution.cli web`)，无需额外打包步骤。

### 自动重启

```bash
# 在服务根目录执行
cd services/codehistory

# 重启服务（stop → 构建 → start）
.venv/bin/python scripts/service.py restart --host 0.0.0.0 --port 8765
```

`restart` 流程：
1. 停止当前运行的 codeevolution 进程（SIGTERM，5s 超时等待）
2. 重新构建前端
3. 启动新进程，轮询 `/api/repos` 直到就绪
4. PID 写入 `.run/codeevolution.pid`，日志写入 `.run/codeevolution.log`

### 验证

重启后验证服务正常：

```bash
# 检查状态
.venv/bin/python scripts/service.py status

# 快速冒烟：API 健康检查
curl -s http://127.0.0.1:8765/api/repos | head -c 200
```

### 手动操作

| 命令 | 用途 |
|------|------|
| `make build` | 仅构建前端 |
| `make start` | 构建 + 启动 |
| `make stop` | 停止服务 |
| `make restart` | 停止 + 构建 + 启动 |
| `make status` | 查看运行状态 |

## 参考索引（可从代码/图谱推导，仅给入口）

- **模块结构**：见 `codeevolution/` 源码（各文件职责以 docstring 为准），用 CodeGraph / 文件树检索。
- **CodeGraph SQLite Schema**：`.codegraph/codegraph.db` 三表 `nodes` / `edges` / `files`；关键查询模式见 `codeevolution/codegraph_reader.py` 的 `CodeGraphReader`。
- **架构设计**：`docs/design.md`。
- **公开接口契约**：`design/public-interface-contract.md`（SDK/Library 公开面判定）。
- **业务规则分层**：`design/business-rule-hierarchy.md`（接口→分组→服务→跨服务的聚合模型与实施阶段）。

## Git 提交规则

本项目位于 `services/codehistory/`，是 `harness` 仓库下一个独立服务代码仓。提交前先 `cd` 到本目录再执行 git 操作。

## 约束

1、功能开发完成之后做API集成测试（按需Mock），UI 自动化，不做 UT
2、要考虑国际化，支持中文和英文
3、完成一个功能，有代码修改时，自动提交并重启服务
4、必须同时支持 Windows、Linux、macOS；平台差异统一收敛到 `codeevolution/platform.py`，不得引入 POSIX-only 原语（详见「跨平台支持」）
