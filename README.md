# CodeEvolution

代码仓功能演进分析 + 业务知识逆向系统。从代码自动抽取 18 维结构化知识，服务产品经理、架构师、开发、测试、运维五个角色。

## 快速开始

```bash
cd services/codehistory

# 安装
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 构建前端（首次启动 Web 面板前必须执行）
cd web
npm ci
npm run build
cd ..

# 安装 CodeGraph（代码解析引擎）
npm i -g @colbymchenry/codegraph@0.9.x

# 初始化代码图谱
(cd /path/to/your/repo && codegraph init)

# 多仓微服务拓扑
.venv/bin/codeevolution register -n my-svc -r /path/to/repo
# 创建 Graph View 后再查询拓扑：
# .venv/bin/codeevolution topology --view-id <view-id>

# 将多个仓库注册为一个逻辑服务（例如前端 + 后端）
.venv/bin/codeevolution register -n mall -r /path/to/mall -r /path/to/mall-admin-web

# 启动 Web 面板
.venv/bin/codeevolution web --port 8765
# 浏览器访问 http://localhost:8765
```

`codeevolution web` 会从 `web/dist/` 加载前端静态资源。如果修改了 `web/src/`，需要重新运行 `cd web && npm run build` 后再启动服务。前端依赖要求 Node.js 20.19+（20.x 或 22.x）。前端开发时可分别启动后端 `.venv/bin/codeevolution web --port 8765` 和前端 `cd web && npm run dev`，然后访问 `http://localhost:5173`。

Windows 用户请参考 [Windows (PowerShell) 安装与启动](INSTALL.md#windows-powershell)，其中包含虚拟环境路径、前端构建和 CodeGraph 初始化命令。

## 三大子系统

### 1. Knowledge Extractor — 单仓知识提取（11 维）

纯图计算 + 规则匹配 + LLM 语义理解，不需要重新解析代码：

| 阶段 | 维度 | 依赖 |
|------|------|------|
| Phase 1 | API 契约 / 模块拓扑 / 核心实体 / 分层违规 | CodeGraph SQLite + networkx |
| Phase 2 | 配置消费 / 外部依赖 / 权限模型 / 热力图 | CodeGraph SQLite + 规则引擎 |
| Phase 3 | 错误目录 / 状态机 | CodeGraph SQLite + litellm (LLM) |

**ADR 生成**：`adr commits` 分页展示**整个 git 历史**，每个提交都带生命周期状态
（待生成 / 生成中 / 已生成 / 已导出 / 已跳过等），规则过滤与 AI 分诊共同判定候选，
进度按整段历史统计；可单个或勾选批量生成，`--offset` 翻页；`adr gen
--commit/--file/--text/--history/--commits` 让模型
生成 MADR 4.0 草稿（输出模板可按服务自定义），写入 `adr.db`。`adr backtest` 把草稿与
当前代码证据回测，输出置信度、结论与理由；`adr review` 人工审批并打分后，`adr export`
才能写入仓库 `docs/adr` 并重建索引。`adr debug` 查看「来源 → 提示词 → 模型输出 → 回测」
的完整映射。分析发布时仓库已有 ADR 进入 `-s adr` 快照事实并执行 R1/R2 结构校验。

### 2. Cross-Repo Analyzer — 多仓微服务分析（5 维）

跨代码仓拼接服务间调用关系，支持 HTTP + MQ + gRPC 全通道分析：

| 能力 | 命令 |
|------|------|
| 统一服务拓扑 | `topology` |
| 跨服务变更影响 | `impact --view-id <id> --service <member-id>` |
| 全通道流程追踪 | `flow --view-id <id> --service <member-id> --entry-id <entry-id>` |
| 跨服务实体对齐 | Web/API Graph View |
| 服务发现+健康检查 | `discover` / `check` |

### 3. Evolution Engine — 代码演进追踪

沿 git 历史逐 commit 分析，以"功能"为单位追踪代码演变过程。

## 能力矩阵（17 维 × 5 角色）

| # | 能力 | 产品 | 架构 | 开发 | 测试 | 运维 | 命令 |
|---|------|:---:|:---:|:---:|:---:|:---:|------|
| 1 | API 契约 | x | x | x | x | | `knowledge --snapshot-id <id> -s api` |
| 2 | ADR 生成与导出 | x | x | x | | | `adr gen --commit HEAD` / `adr export <draft-id>` |
| 3 | 模块拓扑 | | x | x | | | `knowledge --snapshot-id <id> -s modules` |
| 4 | 核心实体 | | x | x | | | `knowledge --snapshot-id <id> -s entities` |
| 5 | 分层违规 | | x | | | | `knowledge --snapshot-id <id> -s layers`；Web「分层违规」分区内可视化增删分层、勾选依赖方向、行内允许/加入基线/查看源码 |
| 6 | 配置消费图 | | | | | x | `knowledge --snapshot-id <id> -s config` |
| 7 | 外部依赖清单（代码 + 配置 + 构建清单） | | x | | | x | `knowledge --snapshot-id <id> -s deps` |
| 8 | 权限模型 | | x | | | x | `knowledge --snapshot-id <id> -s auth` |
| 9 | 热力图 | | x | x | | | `knowledge --snapshot-id <id> -s heatmap` |
| 10 | 错误目录 | | | | x | x | `knowledge --snapshot-id <id> -s errors --llm` |
| 11 | 状态机 | x | | | x | | `knowledge --snapshot-id <id> -s states --llm` |
| 12 | 统一服务拓扑 | | x | x | | x | `topology` |
| 13 | 跨仓变更影响 | | x | x | x | | `impact --view-id <id> --service <member-id>` |
| 14 | 全通道流程追踪 | | x | x | x | x | `flow --view-id <id> --service <member-id> --entry-id <entry-id>` |
| 15 | 跨服务实体对齐 | | x | x | | | Web/API Graph View |
| 16 | 服务发现+健康检查 | | | | | x | `discover` / `check` |
| 17 | 公开接口契约 (SDK/Library，非 HTTP 面) | x | x | x | x | | `knowledge --snapshot-id <id> -s interface` / `interface-contract` |

## CLI 命令总览

```bash
# 单仓知识提取（针对已发布快照）
codeevolution knowledge --snapshot-id <snapshot-id> [-s <section>]

# 多仓微服务
codeevolution register -n <name> -r <path> [-r <path> ...]  # 注册单仓或多仓逻辑服务
codeevolution discover -d <dir>               # 扫描目录发现 git 仓库
codeevolution check                           # 所有服务健康检查
codeevolution topology --view-id <view-id>    # 统一服务拓扑
codeevolution impact --view-id <view-id> --service <member-id>
codeevolution flow --view-id <view-id> --service <member-id> --entry-id <entry-id>

# 其他
codeevolution serve --transport stdio         # 启动快照 MCP Server
codeevolution web                             # 启动 Web 控制台 (:8765)
```

## 技术栈

- **后端**: Python 3.10+ / SQLite (WAL) / FastAPI / networkx / litellm (可选)
- **代码解析**: 完全委托给 CodeGraph (`@colbymchenry/codegraph` v0.9.x)，直接读其 SQLite
- **前端**: Vue 3 / Vue Router / Mermaid / Vite
- **MCP**: FastMCP
- 所有 30+ 语言自动支持，无需配置

## 模块架构

```
codeevolution/
├── domain/              # 纯领域 DTO
├── ports.py             # CodeGraph Repository / SourceProvider 契约
├── infrastructure/      # SQLite、源码、Registry、版本化缓存 adapter
├── analysis/
│   ├── knowledge/       # 独立知识维度与 report builder
│   └── topology/        # topology / impact / flow / 纯 matcher
├── application/         # Evolution / Knowledge / Topology / Repository 用例
├── delivery/            # renderer 与交付适配边界
├── semantic/            # LLM config / client / JSON parser / models / service
├── engine.py            # 演进引擎
├── walker.py / store.py # Git 遍历 + Evolution SQLite
└── cli.py / api.py / mcp_server.py
```

依赖方向固定为：

```text
delivery → application → analysis/domain/ports ← infrastructure
```

`codegraph_reader.py`、`knowledge.py`、`cross_repo.py`、`p2_advanced.py`、`registry.py` 和 `llm.py` 保留原有公开入口，作为渐进迁移期间的兼容 facade。

## 开发与验证

### 一键构建与启停

```bash
# Python 一键启动（构建前端并在后台启动 :8765）
python start.py

# 也可自定义监听地址和端口
python start.py --host 0.0.0.0 --port 9000

make start    # 首次自动 npm ci，构建前端并后台启动 :8765
make status   # 查看 PID 和日志位置
make restart  # 重新构建并重启
make stop     # 停止服务
```

Windows PowerShell 使用 `\.venv\Scripts\python.exe scripts\service.py start|stop|restart|status`。运行文件保存在 `.run/`，日志为 `.run/codeevolution.log`；`start`/`stop`/`restart` 通过受保护的 PID 元数据和进程树终止，不依赖 detached 进程的 `CTRL_BREAK_EVENT`。

### 代码仓问答与审计

进入任一已注册服务后，可通过页面右侧“代码问答”打开助手。配置 `OPENAI_API_KEY`（以及可选的
`CODEEVOLUTION_LLM_MODEL`、`CODEEVOLUTION_LLM_BASE`）后，大模型会把问题转换为最多三个结构化只读操作；
未配置模型时使用本地意图识别。后端仅执行 CodeGraph 符号/调用查询和演进库功能/事件/统计白名单，
不接受模型生成的任意 SQL。每次成功或失败的操作都会写入
`~/.codeevolution/assistant-audit.db`，可在对话框“审计日志”页或 `GET /api/audit-logs` 查看。

也可以通过页面顶部“LLM 设置”配置模型、API Base 和 API Key，并在保存后测试连接。页面配置默认
保存在 `~/.codeevolution/llm-config.json`（或 `CODEEVOLUTION_DATA_DIR` 指定的目录），文件权限限制为仅当前
用户可读写，API 不会回传密钥。环境变量的优先级高于页面配置，适合部署环境统一管理凭据。

升级自 CodeHistory 时，如果新目录或新环境变量尚未配置，CodeEvolution 会继续使用既有的
`~/.codehistory`、目标仓 `.codehistory` 和 `CODEHISTORY_*` 配置，避免历史数据与密钥失联。

### 外部系统 UI 录制（Phase 1）

进入已注册服务后，在右侧“代码问答 → UI 测试”填写测试名称、目标名称和 HTTP(S) 地址。
CodeEvolution 通过本机 Kimi WebBridge 打开独立标签页并注入录制器，可采集点击、输入、原生下拉选择、
SPA 路由和 `/api/` 网络请求。停止后生成稳定的 role/name 或 `data-testid` DSL，并可直接使用
WebBridge 回放；失败运行会保存截图。目标 origin 必须先登记，密码、Token 等敏感输入只记录为
`<redacted>`。录制数据保存在 `~/.codeevolution/ui-tests.db`，测试标签页不会被自动关闭。
容器或只读 HOME 环境可通过 `CODEEVOLUTION_DATA_DIR` 指定可写的数据目录。

Phase 2 会通过 CDP 为整页刷新预注册录制器，并用受限的 `window.name` 缓冲区承接白名单 origin
之间尚未同步的操作；新标签页、文件选择和 HTML5 拖拽也会写入 DSL。检查点支持可见文本、URL、
接口状态、同源 fixture 请求、上传和拖拽。敏感输入回放时从录制步骤指定的环境变量读取；上传文件
必须位于 `CODEEVOLUTION_UI_UPLOAD_ROOT` 下。Fixture URL 和所有新标签页仍受目标 origin 白名单约束。

```bash
# 静态检查
.venv/bin/ruff check codeevolution tests scripts/check_coverage.py

# 单元与契约测试
.venv/bin/python -m pytest -q

# 核心单元覆盖率门禁（fail-under=60）
.venv/bin/python scripts/check_coverage.py

# Python / Web 构建验证
.venv/bin/python -m build
cd web && npm run build

```

## 设计文档

- [产品需求文档（PRD）](docs/prd.md)
- [用户旅程图](docs/user-journey-map.md)
- [系统设计](docs/design.md)
- [重构规划](docs/refactoring-plan.md)
- [重构实施结果](docs/refactoring-result.md)
- [功能完整性与架构优化审计](docs/architecture-audit.md)
