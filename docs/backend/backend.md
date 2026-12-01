# 后端功能现状

> **这份文档是什么**：后端**现在是什么样**——有哪些能力、每个能力怎么实现的、为什么这么
> 实现、有哪些硬约束和踩过的坑。
> 它**不记录开发过程**：哪一期做了什么、当时排除了什么、当时踩的什么，都不在这里。
>
> - 核对时间：2026-11-01，代码基线 `8bcef2e`
> - 后端：`stupid_code/`（Python 6221 行）　前端：`web/src/`（TS/TSX 8686 行）
> - 依赖版本：`deepagents 0.7.28` / `langchain 1.4.6` / `langgraph 1.2.16` /
>   `langgraph-cli 0.4.36` / `langchain-anthropic 1.7.6` / `langchain-openai 1.7.2` /
>   `langchain-mcp-adapters 0.3.2`
> - **以代码为准**。本文记录的是当前实现的实际形态，不是设计意图。
>   目标架构见 [`docs/overall-design.md`](../overall-design.md)，
>   前后端 HTTP 契约见 [`stupid_code/API.md`](../../stupid_code/API.md)。
>
> 改代码时顺手更新对应段落。新内容往哪写见 §10。

---

## 0. 速查表：AGENTS.md 的硬约束 → 本文对应小节

[`AGENTS.md`](../../AGENTS.md) 是**硬约束清单**（每条一句结论 + 一句原因）。本文是它的**展开**：
机制细节、框架源码细节、实测数据都在下面这些小节里。改代码前先查对应小节，别凭印象改。

| AGENTS.md | 主题 | 本文小节 |
|---|---|---|
| 1 | 参考资料要先装 | [`README.md`](../../README.md) 的「1. 装 skills」 |
| 2 | 别传 `checkpointer` | §3.1 · §2.2 |
| 3 | 三个文件、四条 path + `__file__` 层数 | §2.2 |
| 4 | `.langgraph_api/` 要留着 | §4.2 |
| 5 | `GET /assistants` 返回 405 | §8.1 |
| 6 | 前端契约先行 | §4.5 |
| 7 | SSE 不用 EventSource | §3.1 |
| 8 | 任务级参数 | §4.4 |
| 9 | 没有内置系统提示词 | §4.3 |
| 10 | 长期记忆的挂法与边界 | §3.6 |
| 11 | 端口锁死 2024 | §3.8 · §9 |
| 12 | 真实 backend 与子 agent 权限 | §3.7 · §3.13 |
| 13 | 运行期切模型 | §3.10 |
| 14 | 手动压缩历史 | §3.11 |
| 15 | 容器里的三个坑 | §3.12 |
| 16 | MCP | §3.13 |
| 17 | 工作空间是运行期参数 | §3.14 |
| 18 | 中间产物收在 `.scode/` | §3.7 |
| 19 | 记忆两个作用域 + 写记忆走人工确认 | §3.6 |
| 19b | 记忆折叠（`/compact-memory`） | §3.26 |
| 20 | skill 两个作用域 | §3.15 |
| 21 | 思考预算 + 供应商私有字段 + 流式档位 | §3.18 |
| 22 | 子 agent 会话 transcript（子 agent 的独立会话页） | §3.19 |
| 23 | 问用户（ask_user 中间件） | §3.21 |
| 24 | 任务清单（write_todos） | §3.22 |
| 25 | execute 默认超时 600 秒 | §3.23 |
| 26 | 验收标准进主 agent 上下文 | §3.24 |
| 27 | `/goal` 四段式流程 | §3.25 |
| 28 | 输出额度 ≠ 思考预算（共用 max_tokens） | §3.18 |
| 29 | 回合被截断要续跑 | §3.18 |
| 30 | 历史里的思考块发模型前剥掉 | §3.18 |
| 31 | 流式增量要合并 | §3.18 |
| 32 | 上下文预算与阶梯回收 | §3.27 |
| Security | 安全姿态总表 | §5 |
| Security | 每条姿态的理由 | §5.1 |
| Security | 已知缺口（都是「已知的边界」） | §6 |
| Security | 常见问题与排查 | §9 |

---

## 1. 总览

### 1.1 一句话

**后端 Agent Server 已跑通，前端已连真后端完成整轮对话，agent 能改真实文件、跑本机 shell、派子 agent、存长期记忆，执行命令前有人工确认关卡。子 agent 的内部过程（思考、工具调用、结果）也能看到了——折叠在主会话的 `task` 卡片里，左侧栏多一层子 agent 条目。**

### 1.2 能力清单

| 能力 | 代码落在哪 | 详见 |
|---|---|---|
| Agent Server 启动框架 | `stupid_code/launcher.py` + `langgraph.json` | §3.1 |
| 模型配置（多供应商） | `stupid_code/config/model.py` | §3.2 |
| 模型配置管理接口 | `stupid_code/admin/app.py` + `admin/models.py` | §3.3 |
| 子 agent 配置 | `stupid_code/config/subagent.py` | §3.4 |
| 后端包结构 | `stupid_code/{graph,config,admin}/` | §3.5 |
| 长期记忆（项目级 + 用户级） | `stupid_code/graph/memory.py` + `graph/paths.py` | §3.6 |
| 真实 backend（磁盘 + shell） | `stupid_code/graph/backend.py` | §3.7 |
| launcher 端口与关停 | `stupid_code/launcher.py` | §3.8 |
| 人工确认（HITL） | `stupid_code/graph/permissions.py` + 前端 `ApprovalCard.tsx` | §3.9 |
| 运行期切换对话模型 | `stupid_code/graph/model_switch.py` + 前端模型下拉框 | §3.10 |
| 手动压缩对话历史 | `stupid_code/graph/compaction.py` + 前端斜杠命令菜单 | §3.11 |
| Docker 运行 | `Dockerfile` + `web/Dockerfile` + `docker-compose.yml` | §3.12 |
| MCP 支持（http + stdio） | `stupid_code/config/mcp.py` + `graph/mcp.py` | §3.13 |
| 工作空间按任务生效 + 系统目录选择框 | `stupid_code/graph/workspace.py` + `admin/workspaces.py` | §3.14 |
| skill（全局 + 项目级） | `stupid_code/graph/skills.py` + `admin/skills.py` + 前端 `lib/skills.ts` | §3.15 |
| 重复调用拦截 | `stupid_code/graph/repeated_calls.py` | §3.16 |
| 任务参数（`context_schema`） | `stupid_code/graph/run_context.py` + `graph/agent.py` | §3.17 |
| 思考与流式档位 | `stupid_code/config/model.py` + 前端 `events.ts` | §3.18 |
| 子 agent 会话 transcript | `stupid_code/graph/subagent_trace.py` + 前端 `SubagentSessionPanel.tsx` | §3.19 |
| 验收闭环（rubric） | `graph/agent.py` 的 `RubricMiddleware`（deepagents 自带）+ `/goal` 流程（§3.25） | §3.20 |
| `/goal` 目标模式（起草 → 审阅 → 干活 → 打分返工） | `graph/goal_flow.py` + `graph/goal_scout.py` + 前端 `GoalReviewCard.tsx` | §3.25 |

### 1.3 前端完成度

按 [`docs/frontend-design.md`](../frontend-design.md) 实现，**功能上已完成**。
逐条能力对照（✅/❌ 清单）见同文档 §12「实现现状」——那里是前端能力清单的**单一事实源**，
本文不复刻。

与后端耦合最深的几条（**改后端时先看这几条**）：

- **工作空间选择器**（点按钮弹系统原生目录选择框；下拉里还有「最近用过的项目」
  和手动输入路径）→ `POST /workspaces/pick`
- **权限档位选择器**（`manual` / `normal` / `auto`）+ **人工确认卡片**
  （显示命令 + 为什么被拦，批准 / 拒绝 / 改后执行）→ `context.permissions`
  + `interrupt_on`
- **对话模型切换**（侧边栏下拉框，选中即生效，不用重启后端）
  → `context.model`
- **斜杠命令菜单**（输入 `/` 弹列表，`/compaction` 手动压缩对话历史）
- **skill 勾选**（同一个斜杠菜单里混排 skill，勾中的 `SKILL.md` 全文钉进上下文）
  → `context.skills`
- **记忆面板**（输入区「记忆」按钮，查看/编辑用户级 + 项目级两份记忆）
  → `GET`/`PUT /admin/memory`
- **子 agent 会话页**（主会话的 `task` 卡片里内嵌一份子 agent 的 transcript；
  左侧栏按「工作空间 → 主会话 → 子 agent」三层收纳）
  → 图状态通道 `values.scode_subagent_sessions`，见 §3.19
- 模型管理界面（直连 `/admin/models`）、会话列表 / 建会话 / 删会话 / 标题
  （存平台的 `metadata.title`）、流式对话、工具调用可视化、Diff 渲染、Todo 同步
  （仅 mock；真实后端未注册 `write_todos`，见 §6）
- mock 模式（`VITE_USE_MOCK=true`；mock 在真实 API 函数内部按 `isMockMode` 分支，
  同名同用途的主要接口签名一致。例外：`cancelRun` 没有 mock 分支，`listRuns` 在
  mock 下返回 `[]`）

### 1.4 验证方式

**全仓库没有自动化测试、没有 CI。** 验证靠本文 §7 的手工步骤；各能力实测出来的结论
收在 §3 对应小节末尾的「已验证的事实」里，平台层的在 §8。

---

## 2. 当前系统结构

### 2.1 目录树

```
stupid-code/
├── README.md                   # 入口：这是什么 / 怎么跑 / 注意事项
├── AGENTS.md                   # 编码 Agent 的硬约束清单
├── LICENSE
├── Dockerfile                  # 后端镜像（/app 与 /workspace 分开）
├── docker-compose.yml          # 后端 + 前端编排
├── pyproject.toml              # 后端依赖与 scode 入口
├── uv.lock
├── docs/
│   ├── overall-design.md      # 目标架构与前后端契约
│   ├── frontend-design.md     # 前端交互设计
│   ├── learning-path.md       # 框架背景与学习路线
│   └── backend/backend.md      # 本文档
├── conf/                       # 配置数据（代码在 stupid_code/config/，数据在这里）
│   ├── config.toml             # 模型供应商配置 —— 不入库（gitignore）
│   ├── config.example.toml     # 模板 —— 入库
│   ├── subagents.toml          # 子 agent 声明 —— 入库（不含密钥）
│   ├── mcp.json                # MCP 服务器配置 —— 不入库（gitignore）
│   └── mcp.example.json        # MCP 配置模板 —— 入库
├── stupid_code/               # 后端 Python 包
│   ├── __init__.py             # scode 命令入口（start()）
│   ├── launcher.py             # 起停 langgraph dev、就绪探测、优雅关停
│   ├── langgraph.json          # 框架读的配置
│   ├── API.md                  # 后端 HTTP 契约
│   ├── README.md               # 后端模块速查
│   ├── graph/
│   │   ├── __init__.py         # 子包入口
│   │   ├── agent.py            # create_deep_agent()，导出 graph
│   │   ├── backend.py          # 真实磁盘 + shell 的 backend
│   │   ├── subagent_policy.py  # 子 agent 的权限/HITL/工具策略
│   │   ├── subagent_trace.py   # 子 agent 会话 transcript：捕获 + 编组 + 状态通道
│   │   ├── run_context.py      # 任务参数的结构化 context（context_schema）
│   │   ├── workspace.py        # 工作空间：解析 context.workspace + 校验 + 写进系统提示词
│   │   ├── compaction.py       # /compaction 手动压缩 + 摘要用当前模型
│   │   ├── memory.py           # 长期记忆中间件（用户级 + 项目级两个来源）
│   │   ├── paths.py            # 记忆/skill 的路径常量（$SCODE_HOME）
│   │   ├── model_switch.py     # 运行期切换对话模型的中间件
│   │   ├── permissions.py      # 人工确认的档位与危险判定
│   │   ├── skills.py           # skill 发现（全局 + 项目级）+ 运行期源 + pin
│   │   ├── repeated_calls.py   # 拦截同参数反复失败的调用
│   │   ├── ask_user.py         # 问用户（ask_user 工具 + 中断）
│   │   ├── todo.py             # 任务清单（write_todos）+ .scode/todos.json 镜像
│   │   ├── goal.py             # 目标与验收标准：命令字面量、载荷、上下文注入
│   │   ├── goal_scout.py       # 只读侦察 agent（起草验收标准用）
│   │   ├── goal_flow.py        # /goal 流程：起草 + 审阅两个 before_agent 中间件
│   │   ├── mcp.py              # MCP 工具加载 + 长会话
│   │   └── persistence.py      # SQLite 工厂：checkpoint/store → ../data/langgraph.db
│   ├── config/
│   │   ├── __init__.py         # 子包入口
│   │   ├── model.py            # conf/config.toml → 模型实例 + CRUD
│   │   ├── subagent.py         # conf/subagents.toml → SubAgent 规格
│   │   ├── mcp.py              # conf/mcp.json → MCP 连接参数
│   │   └── prompts.py          # 主 agent 的系统提示词
│   ├── admin/
│   │   ├── __init__.py         # 子包入口
│   │   ├── app.py              # Starlette 子应用与路由表
│   │   ├── common.py           # 路由共用：解析 ?workspace= + 统一 400 响应
│   │   ├── memory.py           # /admin/memory 两个端点（记忆读写）
│   │   ├── models.py           # /admin/models 五个端点
│   │   ├── skills.py           # GET /admin/skills（skill 清单）
│   │   ├── threads.py          # DELETE /admin/threads/{id}（转发平台删除，把 204 转 200）
│   │   └── workspaces.py       # POST /workspaces/pick（系统目录选择框）
│   └── data/                   # SQLite 数据库目录（gitignore）
│       └── langgraph.db        # checkpoint + store（见 §8.2）
├── .langgraph_api/             # 运行时目录：落在【工作空间根】，不是代码目录（gitignore）
│   ├── .langgraph_ops.pckl     #   会话清单 + run/assistant 记录（唯一有内容的）
│   ├── .langgraph_checkpoint.N.pckl  #   空壳（checkpoint 已改走 SQLite）
│   ├── store.pckl              #   空壳（store 已改走 SQLite）
│   └── store.vectors.pckl      #   空壳
├── web/                       # 前端（独立 pnpm 项目，不参与 uv 依赖管理）
├── assets/                    # README 用的图片
├── examples/                  # 示例（MCP stdio 服务器）
└── skills-lock.json           # langchain-skills 安装记录
```

**会话存储分层（谁负责什么）**

历史对话数据分三段，各由不同的包负责——这是读懂「点了会话却读不出来」的前提：

| 层 | 包 | 管什么 | 落在哪 |
|---|---|---|---|
| 库层 | `langgraph` 1.2.16 | 机制：`aget_state` 重建状态、`pending_writes` 定义 checkpoint+writes 两段式、`AsyncSqliteSaver` 的存取 | 不直接碰文件 |
| 运行时层 | `langgraph_runtime_inmem` | **会话清单**：有哪些 thread、metadata、run/assistant 记录 | `<工作空间>/.langgraph_api/*.pckl` |
| 平台层 | `langgraph_api` 0.16.1 | HTTP 门面：`POST /threads/search`、`GET /threads/{id}/state`、`DELETE /threads/{id}` | — |
| 消息存储 | 我们配的 checkpointer | 消息本体 | `stupid_code/data/langgraph.db` |

我们在这件事上只写了一个文件：`graph/persistence.py`——把 checkpointer 和 store 从默认的
pickle 换成 SQLite，路径由 `__file__` 算（与 CWD 解耦）。`deepagents` 完全不参与持久化。

**关键推论：会话清单那一层没有配置项能替换。** 消息本体可以换存储实现（我们换成了
SQLite），但「有哪些会话」只存在那个 pickle 里——删掉 `.langgraph_api/` 后平台认不出
这些 thread（`GET /threads/{id}/state` 报 404），哪怕 checkpoint 完好。

`.langgraph_api/` 里的文件名是平台写死的（实测平台 0.16.1 写的是
`.langgraph_ops.pckl`、`.langgraph_checkpoint.N.pckl`、`store.pckl`），**路径跟着启动
目录走**——换工作空间就换一份清单。

### 2.2 `langgraph.json` 里的硬编码路径（三个文件、四条 path）

```json
{
  "dependencies": ["."],
  "graphs":       {"code_agent": "./graph/agent.py:graph"},
  "http":         {"app": "./admin/app.py:app"},
  "checkpointer": {"path": "./graph/persistence.py:checkpointer"},
  "store":        {"path": "./graph/persistence.py:store"}
}
```

**挪这三个文件必须同步改这里**，否则启动报找不到模块。`graph/persistence.py` 被引用了**两次**
（`:checkpointer` 和 `:store`），挪它的时候两条 path 都要改。

另有几个模块用 `__file__` 定位目录，**层数跟包结构绑死**：

| 模块 | 定位目标 | 写法 |
|---|---|---|
| `config/model.py`、`config/subagent.py`、`config/mcp.py` | 项目根的 `conf/` | `Path(__file__).resolve().parents[2] / "conf"` |
| `graph/persistence.py` | 包根的 `data/` | `os.path.dirname(os.path.dirname(os.path.abspath(__file__)))` |
| `launcher.py` | 本包目录（langgraph.json 所在处） | `Path(__file__).resolve().parent` |

`scode` 启动时会把 langgraph.json 里的相对路径**绝对化**后写进 `$TMPDIR/scode-config-*`，
所以**作者视角的路径仍相对 `stupid_code/` 写**。

### 2.3 启动方式

```bash
# 后端 —— 在哪个目录运行，那个目录就是 agent 的工作空间
cd /path/to/workspace
uv run scode

# 前端
cd web && pnpm dev     # 5173，Vite 把 /api/* 代理到 VITE_LANGGRAPH_URL（默认 http://localhost:2024）
```

后端没起来时：`VITE_USE_MOCK=true pnpm dev`（mock 默认**关闭**，不设即 false）。

其他命令：

```bash
uv sync                                                    # 装依赖
uv run langgraph validate --config stupid_code/langgraph.json   # 校验配置
```

---

## 3. 能力详解

### 3.1 Agent Server 启动框架

**是什么**：用 `create_deep_agent()` 建一张图，由 `langgraph dev` 提供 Agent Server，前端连它完成一轮对话。

**关键取舍**

- **不要给 `create_deep_agent()` 传 `checkpointer`**。`langgraph dev` 直接抛
  `ValueError`（persistence 由平台自动处理）。持久化在 `langgraph.json` 里配
  `checkpointer` / `store` 指向 `graph/persistence.py` 的 SQLite 工厂。
- **SSE 一律用 fetch + 手动解析，不用 `EventSource`**（已定事项，别改回去）。
- `scode` 固定传 `--no-reload`：reload 监视 cwd，而 cwd 是用户的真实项目目录，
  agent 写文件会自我触发重启。**改后端代码统一重启 scode**。

**踩过的坑**

- `langgraph dev` 的相对路径以**启动 cwd** 为基准。cwd 现在是用户工作空间（任意目录），
  所以 launcher 必须把 langgraph.json 派生一份**路径绝对化**的副本到
  `$TMPDIR/scode-config-*`，用 `--config` 指向它。
- **SIGINT 必须显式 `signal.signal` 接管**：非交互环境（IDE 任务、shell 后台作业）
  可能继承 SIGINT=IGN，仅靠 Python 默认的 KeyboardInterrupt 注入不触发清理。

**已验证的事实**

- `langgraph validate --config stupid_code/langgraph.json` 输出 `1 graph found`

### 3.2 模型配置（`conf/config.toml`）

**是什么**：模型配置（含 api_key）统一放项目根 `conf/config.toml`，支持多供应商、
anthropic / openai 两种协议。**不用 `.env`**。

**配置语义**

| 字段 | 位置 | 必填 | 说明 |
|---|---|---|---|
| `default` | `[models]` | 与 `recent` 至少一个 | 启动时优先使用的模型，`"供应商名:模型名"` |
| `recent` | `[models]` | 同上 | `default` 缺省时的回退；**目前只读**，没有写回逻辑 |
| `protocol` | `[models.providers.<name>]` | 是 | 只接受 `anthropic` / `openai` |
| `display_name` | `[models.providers.<name>]` | 否 | 展示名 |
| `base_url` | `[models.providers.<name>]` | 否 | 不填则用协议官方端点 |
| `api_key` | `[models.providers.<name>]` | 是 | 明文，写在 `conf/config.toml`（已 gitignore） |
| `models` | `[models.providers.<name>]` | 是 | 该供应商可用模型名白名单，不在列表里的模型直接报错 |
| `thinking` | `[models.thinking]` | 否 | 按 `"供应商名:模型名"` 配的思考预算（token），缺省 = 不开；只有 anthropic 协议支持（详见 §3.18） |
| `extra_body` | `[models.providers.<name>]` | 否 | 供应商私有的请求体字段，原样透传进请求 body（详见 §3.18） |

**关键取舍**

- TOML 解析用标准库 `tomllib`（requires-python ≥ 3.12 已满足），不引新依赖。
- 模型构建走 `init_chat_model(model, model_provider=protocol)` 而非直接 import
  `ChatAnthropic` / `ChatOpenAI`：protocol 是配置字符串，需要"字符串→类"的官方分发器；
  且它**懒加载**集成包——只配 anthropic 协议的环境不会加载 langchain-openai。
- **校验从严**：模型不在 `models` 白名单里直接报错（防拼写错误），错误信息带修复提示。
- **启动时的默认模型**在 `graph/agent.py` 导入时构建一次，改 `[models].default` / `recent`
  必须重启 scode。运行期切换模型走 `graph/model_switch.py`，那条路径每次调用都重新读
  `config.toml`——新增模型、改 `base_url` / `api_key` 不用重启（详见 §3.10）。

**踩过的坑**

- 官方 OpenAI 集成包是 **`langchain-openai`**。PyPI 上的 `langchain-openapi` 是第三方包
  （作者 zbmain，非官方、无文档说明），**不是同一个东西**，装错会在构建 openai 协议
  模型时 `ImportError`。
- gitignore 只防未来提交，不洗历史——若 key 曾被提交过，删除文件后应到供应商后台**换新 key**。

### 3.3 模型配置管理接口

**是什么**：一组管理 `conf/config.toml` 的 HTTP 接口，
利用 langgraph_cli 原生的 `http.app` 挂载机制挂一个自写的 Starlette 子应用。

**接口（当前实现是「模型」粒度，不是「供应商」粒度）**

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/admin/models` | 列出全部模型，扁平数组，key 默认脱敏 |
| GET | `/admin/models/{id}` | 单个模型详情，`id` 形如 `provider:model` |
| POST | `/admin/models` | 新增模型（provider 不存在则自动建供应商段） |
| PUT | `/admin/models/{id}` | 改模型属性 |
| DELETE | `/admin/models/{id}` | 删除模型（供应商变空则自动删整段） |

**关键取舍**

- **用 Starlette 不用 FastAPI**：CRUD 不依赖 Pydantic 验体，FastAPI 是冗余依赖。
- **路径前缀 `/admin`**：避开 langgraph 内置的 `/ok`、`/assistants`、`/threads`、
  `/runs`、`/store`、`/cron`、`/info`、`/metrics`。
- **TOML 写回**用 `tomli_w`（保留类型，不保留注释），写临时文件 + `os.replace` 原子替换。
- **key 脱敏**：默认返回 `***XXXX`（末 4 位），`?reveal=true` 才给明文。
- **不缓存**：每个请求实时读盘。**写操作的响应都带 `restart_required: true`**：
  它指的是「启动时建好的默认模型实例」这一份。运行期切换模型（`context.model`）那条路径
  每次调用都重读配置，新增模型 / 改 `base_url` / `api_key` 下一次运行就生效（见 §3.10）。

**踩过的坑**

- **langgraph dev 装了 blockbuster**，async 函数里直接调同步阻塞 IO
  （`os.mkdir` / `open` / `os.replace`）会被拦截报 500。
  `admin/models.py` 里所有同步 IO 都用 `asyncio.to_thread` 包到线程里跑。
- 接口层是**模型**粒度、toml 内部按**供应商**分组，两者不是一回事：
  `protocol` / `base_url` / `api_key` / `display_name` 实际属于整个供应商段，
  所以改一个模型会影响同供应商下所有模型——响应里的 `co_affected` 就是这个意思。
- `tomli_w` 写回会**丢掉注释**。手写的注释在一次 PUT 之后就消失。

### 3.4 子 agent 配置（`conf/subagents.toml`）

**是什么**：子 agent 声明放配置文件，主 agent 通过 `task` 工具派活。

**当前 `conf/subagents.toml` 里的三个子 agent**

| 名字 | 演示的字段 |
|---|---|
| `reviewer` | `system_prompt` + `permissions`（只读：所有写操作 deny） |
| `fixer` | `interrupt_on`（`write_file` / `edit_file` 要人工确认） |
| `summarizer` | `response_format`（结构化输出 JSON schema） |

**关键取舍**

- **文件入库**（不像 `config.toml`）：里面只有子 agent 声明，没有密钥。
- **文件不存在 = 不配置任何子 agent**，返回空列表而不是报错——deepagents 自带的
  `general-purpose` 子 agent 照常可用。
- **内容写错就报错**：字段名打错（比如 `system_promt`）要立刻报出来，
  否则会以为配上了其实没生效。
- **`model` 必填**：deepagents 的 `SubAgent` 允许不写 model（继承父 agent 的），
  但这里要求每个子 agent 都显式指定，免得"看着配了其实用的是主模型"。
- **`model` 传实例，不传字符串**：deepagents 内部 `resolve_model(spec["model"])` 收到
  `"provider:model"` 字符串会去调 langchain 的 `init_chat_model()`，而它不认识本项目
  自定义的供应商名（`minimax`、`deepseek`），会直接抛错。所以在这里就换成实例。
- **`permissions` 传对象，不传 dict**：deepagents 要的是 `FilesystemPermission` 数据类，
  它的 `__post_init__` 会校验路径（必须以 `/` 开头、不能有 `..`、不能有 `~`），
  这里把 `ValueError` 包成 `ConfigError` 再抛。

**子 agent 的模型复用 `config.toml` 的连接信息**——`base_url` / `api_key` 不在
subagent 配置里重复写。

**不支持的字段**：`middleware`（要 Python 对象，TOML 表达不了）。

**已验证的事实**

- `reviewer` 的工具集里**没有 execute**；调它的 `write_file` 返回
  `Error: permission denied for write on /should-not-exist.txt`，文件没有被创建
- 框架确实在「backend 支持 execute + 有 permissions」时抛 `NotImplementedError`
  （`deepagents/middleware/filesystem.py`）
- `task` 工具的描述里正确列出 `general-purpose`（deepagents 自带）+ 配置的三个子 agent
- `summarizer` 真实跑通：返回的 JSON 严格符合 `response_format` 定的 schema
- `fixer` 的 `interrupt_on` 生效：写文件调用被挂起，线程状态里 `next = ["tools"]`
  且 `interrupts` 里带着 `allowed_decisions`，文件没有执行
- approve 恢复可用：之后子 agent 继续执行并返回结果

**已验证的事实**

用 MiniMax-M3 + 本项目 subagent 配置做的对照实验：

| 组 | 提示词 | 用户请求 | 结果 |
|---|---|---|---|
| A | 旧（一句话） | "结构化摘要…" | 不委派，自己做 |
| B | 新（只有策略） | "审查 stupid_code/…" | 不委派，自己做 |
| C | 新 + 名单 | 同上 | 不委派，自己做 |
| D | 新 + 名单 | "**用 task 工具委派**，审查 conf/subagents.toml" | 委派 → `reviewer` ✅ |
| E | 新（只有策略） | 同上 | 委派 → `reviewer` ✅ |

两个结论：

1. **提示词里点不点名，模型选子 agent 的结果没有差别**（E 和 D 都选对 `reviewer`，
   B 和 C 都自己干了）。工具描述里那份名单够用，提示词里不用再抄一遍。
2. **真正决定委派与否的是用户请求**。明说"用 task 工具委派"就委派，不说就自己干
   ——A/B/C 三组提示词都没能改变这一点。

### 3.5 后端包结构

**是什么**：`stupid_code/` 里平铺在一级目录的模块按**职责**收进子包，
顶层只留"进程入口"和"框架读的配置"。

**关键取舍**

- **按"职责"分包，不按"技术类型"分包**。`config/` 里 `model.py` / `subagent.py` / `mcp.py`
  三个是「读配置产出东西」的（外加 `prompts.py` 放系统提示词），`graph/` 里都是
  「图怎么建、状态存哪」——比 tools/prompts/utils 这种技术分类好找。
- **`config/`（包） vs `conf/`（目录）** 是两个东西：前者是代码，后者是数据。
- **`graph/` 而不是 `app/`**：`admin/app.py` 已经占了 app 这个名字。
- **`data/` 留在包根**（`stupid_code/data/`），它是"整个后端的持久产物"，
  不是"图的私有数据"。

### 3.6 长期记忆

**是什么**：每次新会话开始时，把**两份**长期记忆读进系统提示词——

| 作用域 | 文件 | 跟着谁走 |
|---|---|---|
| 项目级 | `<工作空间>/AGENTS.md` | 项目 |
| 用户级 | `~/.scode/AGENTS.md`（目录由 `$SCODE_HOME` 决定） | 用户，跨所有工作空间 |

文件不存在就当没记忆（**中间件不会自动创建**）。项目级那份通常已经存在——
它就是项目自己的 `AGENTS.md`。

**关键取舍**

- **用 `middleware=` 挂 `MemoryMiddleware`，别用 `create_deep_agent(memory=...)`**。
  两者是同一个中间件，但 `memory=` 只能拿框架那份默认行为：英文通用模板、**不截断**、
  **换工作空间不重读**。自己挂才能用本项目的中文模板、加 `MEMORY_MAX_CHARS` 上限、
  并在工作空间变化时重读。
  ⚠️ 差别**不在"读不读得到磁盘"**——`memory=` 用的是你传给 `create_deep_agent`
  的同一个 backend（不传 backend 才回落 StateBackend），实测两者是同一实例。
- **同一工作空间内记忆只在会话开始时读一次**。`MemoryMiddleware.before_agent` 见到
  state 里已有 `memory_contents` 就不重复读——这是框架的设计（记忆块要参与 prompt
  缓存）。代价是**改完 `AGENTS.md` 要开新会话才生效**。
  `WorkspaceMemoryMiddleware` 在 state 里记了"上次读的是哪个工作空间"，**换工作空间
  会把 `memory_contents` 摘掉逼框架重读**，否则会拿 A 项目的记忆指导 B 项目的活。
- **记忆文件叫 `AGENTS.md`**——跟主流一致（框架 `MemoryMiddleware` 的默认示例、
  AGENTS.md 规范都用这个名）。项目级是 `<工作空间>/AGENTS.md`，用户级是
  `~/.scode/AGENTS.md`。
  ⚠️ **代价：项目级那个文件通常已经存在**——它就是项目开发者写的 `AGENTS.md`
  （本项目根目录那份就是「硬约束清单」）。agent 的长期记忆跟它是**同一个文件**
  （跟 Claude Code 的 `CLAUDE.md` 一个路子），所以：
  - 写之前必须**先读、保留已有内容**，不能整份覆盖（模板里写死了这条）；
  - HITL 的确认卡片会专门提醒「这个文件里可能有别人写的项目说明」；
  - 作用域判定**按工作空间根匹配**，不是按文件名——`docs/AGENTS.md` 这种
    子目录里的 `AGENTS.md` 不是记忆，不拦。
  旧版的文件名（`.scode-memory.md` / `~/.scode/memory.md`）作为**只读兼容源**
  保留在 `sources` 里：磁盘上真有旧文件时它也会被注入，不会丢已经攒下的记忆；
  文件不存在时框架直接跳过，提示词里没有任何痕迹。
- **工作空间 = 运行期选中 / 默认目录**：按 `context.workspace` 动态解析，见 §3.14。

**记忆块用本项目自己的模板 + 有长度上限**

框架自带的 `MEMORY_SYSTEM_PROMPT`（英文通用模板）有两个问题，所以换成自己的：

- **它教模型用错工具**。框架那段写的是 "you can save new knowledge by calling the
  `edit_file` tool"，但本项目的记忆文件**可能根本不存在**（可选、不自动创建），
  `edit_file` 打在不存在的文件上会直接返回 error。模型每个新工作空间都要白白浪费
  一轮失败的工具调用，才读到我们另外追加的中文说明。
- **它跟本项目的真实语义对不上**，也没说"可选 / 每个工作空间一份 / 一次会话读一次"，
  而且整段英文跟项目的中文系统提示词不一致。

现在 `build_memory_middleware()` 通过框架公开的 `system_prompt=` 扩展点换成
`memory.py` 里的 `_MEMORY_TEMPLATE`（中文），把上面三件事写进去，并明确
**第一次用 `write_file`、之后才 `edit_file`**。同时覆盖 `_format_agent_memory()`：
框架那份在记忆为空时填英文的 `(No memory loaded)`，现在改成模板自己的说法
（"为空表示还没有记忆"）；顺带让「剥 HTML 注释 / 跳过空段」的行为跟框架一致——
不然会出现"框架说没记忆、我们说有记忆"的自相矛盾（实测：记忆文件里只有一行
`<!-- 注释 -->` 就会踩到）。

**记忆文件加了长度上限**（`MEMORY_MAX_CHARS = 8000`）：框架把记忆文件**整个**读进
系统提示词，不截断。记忆文件是 agent 自己写的（`edit_file` 追加），会一直涨——
实测一个 20 万字符的记忆文件能把系统提示词撑到 20 万字符，直接顶爆上下文窗口，
这一轮 run 就废了。超限时**保留头尾、中间省略**（头是 `write_file` 整体重写时整理过的
核心，尾是 `edit_file` 追加的最新记录），并插一行说明。截断只影响注入提示词的内容，
磁盘上的文件不动。

**记忆文件是谁创建的：只有 agent 调 `write_file`**

中间件**只读不写**——`before_agent` 走 `download_files`，读不到就是「没记忆」，
不建文件（刻意的：别往用户选的项目里凭空塞文件）。实测：

| agent 的动作 | 结果 |
|---|---|
| `edit_file` 写记忆（文件还不存在） | `Error: File '/AGENTS.md' not found` —— **不创建** |
| `write_file` 写记忆（文件还不存在） | `Updated file /AGENTS.md` —— **创建** |

所以「模型会不会用错工具」直接决定记忆能不能存下来。框架默认那份英文模板教的是
`edit_file`，在本项目会白白失败一轮；换成项目自己的模板后第一个动作就是
`write_file`（模板里写明「`edit_file` 要求文件已经存在，对不存在的文件会直接报错」）。

⚠️ **但项目级 `AGENTS.md` 通常已经存在**（项目开发者写的说明文件），所以常见的
是 `edit_file` 追加而不是 `write_file` 整份重写。模板里两条都教了：文件不存在
才用 `write_file`，存在就用 `edit_file` 追加或融合，**别整份覆盖别人的内容**。

**绝对路径写记忆会落进嵌套目录**

工作空间根是**软链展开后**的真实路径（`resolved`），但模型手里的绝对路径可能是
用户手打的那条（`given`，没展开软链）——macOS 上 `/tmp` → `/private/tmp` 就是这种。
只拿 `resolved` 去剥前缀，`relative_to` 直接失配 → 前缀剥不掉 → 框架把绝对路径
当虚拟路径 → 文件落到 `<工作空间>/tmp/x/AGENTS.md` 这种嵌套目录里，
**还不报错**（这里只修了一半：软链形态一致时是好的）。

现在 `graph/workspace.py` 的 `WorkspacePaths` 同时记两种形态，解析时一起算好缓存
（热路径只读缓存，不碰文件系统）；`graph/backend.py` 的
`_WorkspaceCwdMixin._resolve_path()` 对两种形态各试一次。实测（工作空间 `/tmp/scode-sym-xxx`）：

| 模型传的路径 | 落点 |
|---|---|
| `/tmp/scode-sym-xxx/AGENTS.md`（软链形态） | `<工作空间>/AGENTS.md` ✔ |
| `/private/tmp/scode-sym-xxx/AGENTS.md`（真实形态） | `<工作空间>/AGENTS.md` ✔ |
| `/AGENTS.md`（虚拟路径） | `<工作空间>/AGENTS.md` ✔ |

**长期记忆分两个作用域 + 前端记忆面板**

两份都有：项目级 `<工作空间>/AGENTS.md`
（跟着项目走）、用户级 `~/.scode/AGENTS.md`（跟着用户走，跨所有工作空间共用）。

**框架本来就支持多来源**——`MemoryMiddleware(sources=[...])` 的 `sources` 是 list，
框架自己的示例就是 `["~/.deepagents/AGENTS.md", "./.deepagents/AGENTS.md"]`：
一条用户级、一条项目级。本项目就是这两条，**不是自己另造一套机制**——另外
挂了两条**旧版路径的只读兼容源**（`/.scode-memory.md`、`/user-memory/memory.md`）。

具体怎么接的：

- **中间件的 backend 是一层 `CompositeBackend`**（`graph/memory.py`）：
  - 默认 → `WorkspaceFilesBackend`，根目录跟着**运行期**工作空间走（`cwd` 是
    property），所以这一轮选了哪个项目目录，项目级记忆就从哪个目录读；
  - 路由 `/user-memory/` → `FilesystemBackend`，根固定在 `~/.scode/`。
  - `CompositeBackend.download_files()` 会按路径分批路由，各条来源各自落到自己的
    backend 上——这正是框架多来源机制的设计用途。
- **主 backend 上也有同一条 `/user-memory/` 路由**（`graph/backend.py`），所以 agent
  能用 `write_file("/user-memory/AGENTS.md", ...)` 写用户级记忆，**跟写项目级记忆
  用同一个工具**，不用额外教一套。
- **顺序：legacy 在前、新的在后；用户级在前、项目级在后**。框架按 `sources` 顺序
  拼接，后面的在提示词里更靠后、冲突时优先被读到——项目级更具体，理应压过用户级；
  新文件理应压过旧文件。
- **记忆模板**（`_MEMORY_TEMPLATE`）讲两个作用域的分工：用户级记"跟具体项目
  无关的东西"（角色、偏好、沟通方式、工具链），项目级记"这个项目的约定"。
  还加了一句"分不清放哪就放项目级"——用户级写错了会跟着你到每一个项目。
- **两份都不自动创建**，agent 第一次写时自己用 `write_file` 建（`~/.scode/` 目录
  也是那时才出现，跟项目级记忆同一个态度：不往用户主目录里凭空塞东西）。
  ⚠️ 项目级那份**通常已经存在**（项目自己的 `AGENTS.md`），所以常态是
  `edit_file` 追加而不是 `write_file` 重建。
- **用户级记忆落在用户主目录**——容器里 `~` 是容器用户的家目录，容器一重建就
  空了。要跨容器存活得挂一个宿主目录进去、把 `SCODE_HOME` 指过去
  （见 `docker-compose.yml` 的 `SCODE_HOME` 卷）。

**为什么不用 LangGraph store**（store 早就在 `langgraph.json` 里配好了，实测也
能用——`stupid_code/data/langgraph.db` 的 `store` 表第一次写时才建）：

- 会变成"项目级是文件、用户级是数据库"两套介质两套排查方式；
- store 的 value 格式由 `StoreBackend` 自己产生（手写 `{"content": ...}` 读不出来），
  而且**人没法直接看**——记忆是给人看、给人手改的东西。

**新增两个端点 + 前端记忆面板**

`GET /admin/memory` / `PUT /admin/memory`（`stupid_code/admin/memory.py`）把磁盘上
那两份记忆直接暴露出来，前端 `components/memory/MemoryPanel.tsx` 拿来显示和编辑。

- **为什么要有**：记忆是磁盘上的 markdown，但网页版用户看不见它——想看一眼或改
  一个字都得开终端翻工作空间。
- **面板放在输入区那一行**（工作空间/权限选择器旁）。项目级记忆是**任务级**的，
  跟着当前 taskStore 的工作空间走；没选工作空间时后端退回它自己的默认工作空间
  （跟 agent 的行为一致）。
- 两个 textarea，各自一个保存按钮；**写空内容 = 清空文件**（文件留在原地，只是
  没内容了），不是删文件。
- **改完不立刻生效**：记忆是会话开始时读一次的（框架机制），要开新会话。这句话
  直接写在面板底部，免得用户以为没保存成功。
- **两边同时改会互相覆盖**（后写的赢）：agent 用 `write_file` 写、面板也直接写
  文件，两边都是普通写者。这句话也写在面板底部。

**写记忆走人工确认**

写记忆是**最需要拦的一条「影响未来所有会话」的写路径**。它**不是唯一**——`/user-skills/`
等全局 skill 路径同样影响后续会话，但目前不在 HITL 判定里（见 §5 / §6）。对比一下别的写路径：

| 写路径 | 影响 | 有人管吗 |
|---|---|---|
| `write_file` 改代码 | 局部，可回滚，git 能看 | ❌ 不拦（是 code agent 的日常） |
| `execute` 跑命令 | 跑命令 | ✅ `normal` 拦危险模式，`manual` 全拦 |
| `delete` 删文件 | 递归删 | ✅ `manual` 档拦 |
| MCP 工具 | 副作用在服务器上 | ✅ `manual` 档拦非只读 |
| **写记忆** | **持久 + 可能跨项目 + 隐蔽 + 会自我强化** | **拦** |

记忆写错了的后果跟改错代码完全不是一个量级：代码写错了当场就能看出来，
记忆写错了会**一直影响后面每一个会话**（用户级那条还会跟着你到每一个项目），
而且**没人会知道它是什么时候、为什么写错的**——agent 写完记忆，界面上什么
都不会显示。错误记忆还有个自增强效应：agent 基于错记忆做出错决策，还可能把
「错上加错」的结论再写一条记忆。

所以 `write_file` / `edit_file` 也进了 `interrupt_on`（`graph/permissions.py`）：

- **判据只看路径**：`is_memory_path()` 认出「目标是记忆文件」的那次调用，其余
  一律不拦——**写代码完全不受影响**。
- **档位**：`normal` 和 `manual` 都拦，`auto` 不拦（`auto` 的语义是「不要打断
  我」）。记忆写入不像 `execute` 那样频繁，代价可以接受。
- **只给 `approve` / `reject`，不给 `edit`**：前端能改的只是 `file_path`
  （路径），改路径不等于改内容——用户改完路径，写进去的还是原来那段内容，
  纯误导。要改内容就拒绝，然后在对话里说清楚，让模型重写。
- **判据是纯字符串操作，不碰文件系统**：`when` 谓词跑在工具调用链上，而
  `langgraph dev` 装了 blockbuster——事件循环里的同步 FS 调用（`os.stat` /
  `os.readlink`）会把整轮 run 带崩。所以只用 `os.path.basename` /
  `os.path.expanduser` 这类纯字符串操作。

认的路径写法（实测）：

| 模型传的路径 | 作用域 | 拦不拦 |
|---|---|---|
| `/AGENTS.md` | 项目级 | ✔ |
| `/user-memory/AGENTS.md` | 用户级 | ✔ |
| `<工作空间>/AGENTS.md`（绝对路径，软链形态 / 真实形态都认） | 项目级 | ✔ |
| `~/.scode/AGENTS.md` | 用户级 | ✔ |
| `<工作空间>/docs/AGENTS.md`（**子目录**里的） | **不是记忆** | ✘ |
| `<工作空间>/src/main.py` | 不是记忆 | ✘ |
| `<工作空间>/memory.md`（项目里普通的 memory.md） | **不是记忆** | ✘ |

项目级**按工作空间根匹配，不按文件名**：`AGENTS.md` 这个名字在项目里到处都是
（`docs/AGENTS.md`、`packages/x/AGENTS.md`……），按 basename 判会把一堆普通文件
误当成记忆。用户级只认**精确等于** `$SCODE_HOME/AGENTS.md` 的那个。

拿不到工作空间时（解析失败等异常情况）走**保守兜底**：basename 是 `AGENTS.md`
就当记忆——宁可多拦一次，也不能让记忆写入绕过人工确认。

**补救流程（记忆写错了怎么办）**

1. **前端「记忆」按钮** → 改对应的那个 textarea → 保存。
   - 用户级错了改 `~/.scode/AGENTS.md`（影响**所有**项目）
   - 项目级错了改 `<工作空间>/AGENTS.md`（只影响这个项目）
   - **必须开新会话**才生效——当前会话读的是会话开始时的快照
2. **面板打不开就改磁盘**：`$EDITOR ~/.scode/AGENTS.md`
3. **不知道哪条错了就整体清空**：`: > ~/.scode/AGENTS.md`
   （实测：清空和删文件对注入效果**完全等价**，正文都是空；记忆块本身还在，
   里面是模板和「怎么用这份记忆」的规则）
4. **当前会话里的临时纠正**：直接告诉 agent「那条记忆是错的」——这进对话历史，
   本会话有效，但**文件里那条还在**，下个会话又冒出来，所以还得改文件

**已验证的事实**

- agent 的 `write_file` 写进 `/AGENTS.md` 后，磁盘上那个文件的内容真的变了
- 记忆文件**不会被中间件自动创建**：开跑和启动都不往工作空间写文件；
  agent 第一次用 `write_file` 写记忆时才建（记忆块里说明了这一点）
- 用假模型抓 `request.system_message`：记忆内容确实在系统提示词的长期记忆块里
  （用的是项目自己的中文模板，不是框架的 `<agent_memory>` 英文块）
- 记忆读的是**选中工作空间**根目录那份：同一 thread 换工作空间会重读，
  换 thread 各自独立读 ✔
- 真实服务里模型能原样念出记忆文件里的内容
- 服务端的图节点列表出现 `WorkspaceMemoryMiddleware.before_agent`（框架 `MemoryMiddleware`
  的子类）；不传 `memory=` 参数时
  框架不会自己挂这个中间件——本项目是自己挂的
- `create_agent` 会把中间件的 `state_schema`（`MemoryState`）合并进图的状态 schema，
  所以 `memory_contents` 这个 channel 存在，私有状态不进入输出 state

**已验证的事实**

**两个作用域**

- **两份记忆都进了系统提示词**，顺序是**用户级在前、项目级在后** ✔
- **agent 能用同一个 `write_file` 工具写两份**：
  `write_file("/user-memory/AGENTS.md", ...)` 写到 `~/.scode/AGENTS.md`，
  `write_file("/AGENTS.md", ...)` 写到 `<工作空间>/AGENTS.md` ✔
- **写用户级记忆不会在工作空间里多出 `user-memory/` 目录** ✔（路由生效了，
  文件真的落在 `~/.scode/` 下）
- **换工作空间，项目级记忆跟着换**（用户级不变）✔
- **`ls("/")` 会多出一个挂载点**：框架的「Shell paths vs. virtual paths」段里
  会出现 `- /user-memory/ -> /Users/1token/.scode/`——**把真实宿主路径暴露给
  模型**了。这是框架自己的路由说明格式（route 有宿主目录就会列出来），不是 bug，
  但要知道模型看得见这个路径 ✔
- **两份都不自动创建**：`~/.scode/` 目录也是 agent 第一次写的时候才出现 ✔

**⚠️ 换成 `AGENTS.md` 之后待实测的项**

文件名从 `.scode-memory.md` / `~/.scode/memory.md` 换成了 `AGENTS.md` /
`~/.scode/AGENTS.md`（跟主流一致）。**下面这些条目的行为没变**（读盘、注入、
换工作空间重读、路由落点都是同一套机制，只换了路径常量），但**端到端的实测
要重跑一遍**：

- [ ] 真实服务里 `write_file("/AGENTS.md", ...)` 落在 `<工作空间>/AGENTS.md`
- [ ] 真实服务里 `write_file("/user-memory/AGENTS.md", ...)` 落在
      `~/.scode/AGENTS.md`
- [ ] 写 `<工作空间>/AGENTS.md` → HITL 挂起 → 卡片上出现「这个文件就是项目
      自己的 AGENTS.md，整份覆盖会冲掉已有内容」的提醒
- [ ] 写 `<工作空间>/docs/AGENTS.md` → **不挂起**（不是工作空间根那份）
- [ ] 旧文件 `<工作空间>/.scode-memory.md` 存在时，它的内容仍会被注入
      （只读兼容源）

**记忆块的位置**

- 记忆块在系统提示词的**最后一块** ✔
- prompt-caching 的断点 `cache_control={'type': 'ephemeral', 'ttl': '5m'}` 落在
  **最后一块**（也就是记忆块）✔ —— 记忆内容变了也不会把整个前缀缓存打穿
- ⚠️ **这个断点只对 `ChatAnthropic` 生效**。`conf/config.toml` 现在是
  `protocol = "anthropic"`，所以有效；**切成 openai 协议会静默失效**（框架的
  `add_cache_control` 只在 anthropic 协议下挂得上）

**接口**

- `GET /admin/memory?workspace=<绝对路径>` → 两份记忆的内容、路径、是否存在 ✔
  - `workspace` 可以不给 → 用后端默认工作空间
  - 返回的 `workspace` 是**软链展开后**的（macOS 上 `/tmp/x` → `/private/tmp/x`），
    跟 agent 看到的工作空间是同一个
  - 文件不存在不是错误：`exists: false` + 空内容
- `PUT /admin/memory` body `{scope, content, workspace}` → 写一份 ✔
  - `scope` 只能是 `user` / `project`，别的值 400
  - `content` 必须是字符串，别的类型 400
  - **写空字符串 = 清空文件**（文件留在原地）
  - 父目录不存在会建（`~/.scode/` 平时是空的）
- **工作空间不合法 → 400**，消息是 `工作空间不存在：/definitely/not/here` ✔
- **所有文件系统操作都走了 `asyncio.to_thread`**（blockbuster 会拦事件循环里的
  同步 FS）✔

**前端（真实浏览器实测）**

- 输入区「记忆」按钮 → 面板正常渲染：用户级 / 项目级两段、各自的路径、
  两个 textarea、各自的保存按钮、底部的「会话开始时读一次」提示 ✔
- 填入项目级内容点保存 → 磁盘上 `<workspace>/AGENTS.md` 内容正确 ✔，
  `~/.scode/AGENTS.md` 也正确 ✔，「已保存」提示出现 ✔
- **真实图（真模型 + 真 backend）里记忆块同时含两份内容** ✔

**写记忆走人工确认**

- **`normal` 档写记忆 → 挂起**，待确认的是 `write_file` ✔，
  `allowed_decisions` 是 `approve` / `reject` ✔，卡片说明带了作用域、影响范围
  和内容预览 ✔
- **`normal` 档写普通文件 → 不挂起**，文件真的写了 ✔（写代码不受影响）
- **`auto` 档写记忆 → 不挂起**，文件写了 ✔
- **`manual` 档写记忆 → 挂起** ✔
- **恢复时把档位故意翻成 `auto` → 被拒绝的写入仍然没有执行** ✔
  （谓词读的是 state 里记的那一档，不是客户端回传的值）
- **`edit_file` 写记忆 → 挂起**，内容没变 ✔
- **绝对路径写记忆 → 挂起** ✔
- **用户级记忆（`/user-memory/AGENTS.md`）→ 挂起**，卡片说明标了「用户级」 ✔
- **批准后真的落盘**，内容对得上 ✔
- **子 agent 继承**：声明式子 agent（`reviewer` / `summarizer`）继承了父级的
  记忆规则（带 `when` 谓词，只拦记忆文件）✔；`fixer` 自己声明了
  `write_file` 的确认规则（无 `when`）→ **每条写文件都拦**，比父级更严格 ✔；
  `reviewer` 是只读的（backend 层 deny），写不了记忆 ✔
- **framework 自带的 general-purpose 子 agent 也继承顶层 `interrupt_on`**
  （deepagents `graph.py` 里 `_merge_fs_interrupt_on(fs, interrupt_on)`）✔
  ——但它**没有**我们的 `PermissionLevelMiddleware`（继承靠 `.name` 匹配，
  我们那个名字不在它的默认栈里），所以它的档位来自 `runtime.context`，见已知缺口

### 3.7 真实 backend（磁盘 + shell）

**是什么**：agent 的文件操作落在工作空间的**真实磁盘**上，并拿到 `execute`（本机 shell）。

backend 不能用 deepagents 默认的 `StateBackend`——虚拟文件系统，`write_file` /
`edit_file` 写的是内存副本，落不了盘，长期记忆文件存不下来，agent 也不会跑命令
改完代码没法验证。

**当前实现**（`graph/backend.py` 的 `build_backend()`）

```python
CompositeBackend(
    default=WorkspaceShellBackend(       # LocalShellBackend + 根目录跟着工作空间走
        root_dir=default_workspace(),
        virtual_mode=True,                # 文件操作锁在工作空间内（shell 不受限）
        inherit_env=True,                 # shell 继承当前环境，否则 PATH 是空的
    ),
    routes={
        USER_MEMORY_ROUTE:  FilesystemBackend(root_dir=user_memory_dir(), virtual_mode=True),    # ~/.scode/
        GLOBAL_SKILLS_ROUTE: FilesystemBackend(root_dir=global_skills_dir(), virtual_mode=True),  # ~/.scode/.agents/skills/
    },
    artifacts_root=ARTIFACTS_ROOT,        # = "/.scode"，agent 自己的中间产物
)
```

**虚拟路由只有两条，而且是刻意的**：路由按虚拟前缀匹配，所以路由名必须是**磁盘上
不存在的名字**——`/user-memory/` 和 `/user-skills/` 在真实路径里不会出现这两个前缀。
真实目录不能拿来当路由名：`/tmp` 在 macOS 上是 `/private/tmp` 的软链，Linux 上
`mktemp -d` 默认就落在那儿，**工作空间本身完全可能在 `/tmp/...` 下**，路由会把工作空间
自己的绝对路径当成虚拟路径吞掉（不落盘、还报成功）。

**注意这两条路由都是可写的**：`FilesystemBackend` 没有只读开关，`/user-skills/`
本来的意图是给 agent 读全局 skill，实际 `write_file` 也能写进去；`/user-memory/`
指向的是整个 `~/.scode/`，`.agents/skills/` 就在里面。详见 §5。

**agent 自己的产物收拢到 `.scode/`**

deepagents 会往 backend 里写三样东西，落点由 `CompositeBackend.artifacts_root`
决定（默认 `/`，也就是工作空间根目录）：

| 内容 | 默认路径 | 本项目路径 |
|---|---|---|
| 被压缩掉的对话历史 | `/conversation_history/<session_id>.md` | `<工作空间>/.scode/conversation_history/<session_id>.md` |
| 超大的工具结果（eviction） | `/large_tool_results/<tool_call_id>` | `<工作空间>/.scode/large_tool_results/<tool_call_id>` |
| 二进制内容块（默认关着） | `/blobs/<sha256>` | `<工作空间>/.scode/blobs/<sha256>` |

**问题**：默认路径全在工作空间根目录，用户的项目里会冒出三个顶层目录；而
这三个路径**必须进 `.gitignore`**——实测一次 120KB 的工具结果 eviction 就会在
工作空间里留下一个未忽略的临时文件。

**做法**：`artifacts_root` 设成 `/.scode`，三个子目录跟着前缀走。理由：

- 一个隐藏目录、一条 gitignore 规则，不跟项目文件混在一起。
- **产物必须在工作空间里**：工具消息里就是这么告诉 agent 的「结果太大，存到这个
  路径，你可以 `read_file` 读回来」。路径出了 `virtual_mode` 的边界就读不回来，
  eviction 会退化成「存了但读不到」。
- **受限子 agent 也套一层没有路由的 CompositeBackend**（`graph/backend.py` 的
  `build_restricted_backend()`）：框架读 `artifacts_root` 的条件是
  `isinstance(backend, CompositeBackend)`，裸 backend 拿不到这个属性，产物就会
  退回 `/` 根目录，跟主 agent 分叉。没有路由 = 行为跟裸 FilesystemBackend 完全
  一致，框架的权限判定路径（`_resolve_real_path`）也显式认 CompositeBackend。

**代价**：在途对话里旧的摘要记着 `conversation_history/...` 旧路径，读不到了。
判断为可接受——那是 scratch 文件，agent 读不到就当没有。

**关键取舍**

- **用 `CompositeBackend` 包一层，而不是直接用 `LocalShellBackend`**：把"哪部分路径
  走哪种存储"变成配置而不是散落在代码里。以后要加"某个目录走 langgraph store 跨会话
  持久化"之类的规则，加一条 route 就行。
- **虚拟路由只留两条**，且都是**真实目录**（`~/.scode/` 和 `~/.scode/.agents/skills/`）。
  框架会自动为 CompositeBackend 生成一段"虚拟路径 ↔ shell 路径"的提示——剩下的两条
  路由都带真实宿主路径映射，比"shell 访问不到"的条目清楚。
- **`inherit_env=True`**：`LocalShellBackend` 默认 `inherit_env=False`，shell 拿到的是
  **空环境**——PATH 是空的，`uv` / `python` / `node` 全都找不到。
- **声明了 `permissions` 的子 agent 要换一套 backend**。框架有条硬限制：backend
  支持命令执行时，`FilesystemMiddleware` 不接受 `permissions`，直接抛
  `NotImplementedError`。理由站得住——`execute` 能用 shell 绕过任何文件权限
  （`echo x > file`）。处理办法：给这类子 agent 单独一个**没有 shell** 的
  `FilesystemBackend`（真实磁盘，路径同样锁在工作空间内），权限就真的拦得住。
  实现见 `graph/subagent_policy.py` 的 `apply_subagent_policies()`。
- **长期记忆中间件不共用这个 CompositeBackend**：它自己构造一份
  `CompositeBackend(default=WorkspaceFilesBackend, routes={/user-memory/})`（见 §3.6 /
  `graph/memory.py`），把项目级和用户级两条来源分开。两者解析出来的真实路径是同一个，
  所以 agent 写进去的内容下次开新会话照样会被读进来。

**已验证的事实**

- 主 agent 的文件工具集是 `ls / read_file / write_file / edit_file / delete / glob /
  grep / execute`
- `execute` 真能跑本机命令：cwd = 工作空间，`$HOME` 等环境变量继承得到
- `supports_execution()` 对 CompositeBackend 查的是 `backend.default`
  （`isinstance(backend.default, SandboxBackendProtocol)`）
- `LocalShellBackend` 默认 `inherit_env=False`，shell 拿到的是空环境

**已验证的事实**

**产物落点**

- **`CompositeBackend.artifacts_root` 是唯一的开关**，同时决定三类产物的路径前缀：
  `FilesystemMiddleware` 和 `SummarizationMiddleware` 都从它读
  （`isinstance(backend, CompositeBackend)` 才认，否则退回 `/`）。
- 本项目设成 `/.scode`，实测三类前缀分别是 `/.scode/large_tool_results`、
  `/.scode/conversation_history`、`/.scode/blobs` ✔
- eviction 的落盘发生在**工具执行之后**：结果超过
  `tool_token_limit_before_evict`（默认 20000 tokens）就写进
  `large_tool_results/<tool_call_id>`，工具消息换成
  「Tool result too large, the result of this tool call c1 was saved in the
  filesystem at this path: /.scode/large_tool_results/c1」 ✔
- 实测 120000 字节的工具结果 → `<工作空间>/.scode/large_tool_results/c1`
  （120000 字节）落盘，`<工作空间>/large_tool_results/` 不存在，工作空间根目录
  只多出 `.scode` 一个条目 ✔
- **agent 能把落盘的结果读回来**：下一轮 `read_file("/.scode/large_tool_results/c1")`
  读到了内容（会被 read_file 自己的输出上限截断，但路径是通的）✔
- 对话历史：`SummarizationMiddleware._get_history_path()` 给出
  `/.scode/conversation_history/<session_id>.md`，按这个路径写就落在
  `<工作空间>/.scode/conversation_history/` ✔
- **`blobs/` 默认不生成**：二进制内容块要开 `offload_binary_content` 才有 ✔

**受限子 agent**

- 换成 `CompositeBackend`（没有路由）之后，**只读权限照样拦得住**：实测
  `write_file("/evil.txt")` 返回 `Error: permission denied for write on /evil.txt`，
  文件没被写出来 ✔
- 框架的权限判定路径（`deepagents/middleware/filesystem.py` 的
  `_resolve_real_path()`）显式认 `CompositeBackend`——先路由再解析软链——
  所以套一层 composite 不影响 `interrupt_on` 谓词的软链解析 ✔

**一个容易踩的点**

- `artifacts_root` **必须留在工作空间里**：工具消息让 agent `read_file` 那个路径，
  出了 `virtual_mode` 的边界就读不回来，eviction 会退化成「存了但读不到」。
- 产物路径是**虚拟路径**（以 `/` 开头，相对工作空间根），不是宿主绝对路径。
  宿主绝对路径会走 `graph/backend.py` 的 `_WorkspaceCwdMixin._resolve_path()` 剥前缀。

### 3.8 launcher 的端口与关停行为

**是什么**：launcher 负责起停 `langgraph dev`、探测就绪、优雅关停。两个关键行为：
端口被占时**立刻报错**（不误报"已就绪"）、启动途中 Ctrl+C 不留孤儿进程。

**关键取舍**

- **端口锁死 2024，占用就失败**，而不是"自动换一个"。两个理由：
  1. `langgraph dev` 在端口被占时会自己换一个（日志里写
     `Port 2024 is already in use, using port NNNNN instead`），而 launcher 的就绪检查
     只轮询 2024——不锁定端口的话，就绪检查打到的是**占着 2024 的旧服务**，
     它当然"已就绪"，但跑的是旧代码，看起来就像"改了没生效"。
  2. 前端默认连 2024（`VITE_LANGGRAPH_URL`）。自动换端口的话前端得跟着改，一改就漏；
     而且旧服务还占着 2024，改了也是错的。
- **启动前先探端口**（`socket.bind` 试一下），而不是等就绪超时。占用时立刻报错，
  用户不用干等 60 秒。
- **整个生命周期只有一个 `finally`**：把"启动 + 等待就绪 + 等待退出"整段包在一个
  `try/finally` 里，任何路径都会收掉子进程组。注意 `KeyboardInterrupt` 继承自
  `BaseException`，`except Exception` 抓不住——异常穿透出去的话，负责清理的 `finally`
  根本没机会执行。

### 3.9 人工确认（HITL）

**是什么**：agent 的 `execute` 工具在本机跑命令之前，按运行期传来的权限档位决定
拦不拦；拦下时图挂起，前端弹确认卡片，用户批准或拒绝后图才继续。

**三档行为**

| 档位 | 行为 |
|---|---|
| `auto` | 不确认，直接执行（用户明确选择了不被打断） |
| `manual` | **每一条**执行命令、每一次删文件都确认 |
| `normal` | 只有命中「危险模式」的命令才确认（**默认档**） |

档位随运行请求走 `context.permissions`，**不存全局**——和 `workspace`
一样是任务级参数。

**危险模式清单**（`graph/permissions.py` 的 `DANGEROUS_PATTERNS`，命中就认为这条命令
不可逆 / 影响系统 / 会拉远程代码执行）：

`rm` 带 r/f · `dd if=` · `mkfs`/`fdisk`/`diskutil` · fork 炸弹 · `shutdown`/`reboot`/`halt` ·
`sudo`/`su -` · `chmod 777` · `chown ... root` · `git push --force` · `git reset --hard` ·
`git clean -f` · `curl`/`wget` 管道到 sh · 重定向到系统目录 · `kill -9`/`killall` ·
`history -c`

**关键取舍**

- **只拦 shell 类的写操作**。框架有条硬限制：backend 支持命令执行时 `FilesystemMiddleware`
  不接受 `permissions`（抛 `NotImplementedError`），所以文件权限和 shell 不能共存。
  这里绕开这个矛盾：只拦 shell，文件工具靠真实磁盘 + 提示词，不做工具层强制。
- **危险判定用固定正则，不用 AI**。让 AI 判断这次操作是否危险要额外一次模型调用，
  判断标准也没法复现，出了问题说不清是谁该负责。固定规则命中就是命中、不命中就不命中，
  行为可预期。**代价是宁可漏拦也不误拦**
  （`rm --recursive --force` 这类等价写法匹配不上）。**`normal` 是过滤器，不是安全边界**：
  它只看命令字符串，`find -delete`、`python -c "shutil.rmtree(...)"`、先 `write_file`
  写个脚本再 `execute` 它，都绕得开。要确定性就切 `manual`。
- **子 agent 默认继承顶层 `interrupt_on`**（deepagents 的合并规则：
  `spec.get("interrupt_on", interrupt_on)`）。所以没声明 `permissions` 的子 agent
  （如 `fixer`）执行命令也会走 HITL；声明了 `permissions` 的子 agent（`reviewer`）
  被换成无 shell 的 backend，压根没有 `execute` 工具，不受影响。

**三个真问题**

*一、`delete` 工具没人管*

`delete` 是文件工具、不走 `execute`，所以一直没被拦。但它的工具说明写得很清楚：
「Deleting a directory removes it and everything inside it, recursively」——**删目录是
递归的，跟 `rm -rf` 等价**。于是模型换个工具就把确认绕过去了：用户看到「rm -rf 会
问我」，但 agent 用 `delete` 删目录时一声不吭。

现在 `delete` 也进 `interrupt_on`，**只在 `manual` 档拦**（删文件是 code agent 的
日常，`normal` 档拦它太吵）。确认卡片上写明删的是什么、不可撤销。

*二、恢复时档位变了 → 被拒绝的命令照样执行*

框架的 `when` 谓词**在恢复时会再跑一次**，而且明确要求「同一次调用必须给出同样的
答案」。档位只从运行配置里读的话，恢复时前端回传的值一变，结论就变：

- 变成 `auto` → 谓词返回 False → 用户的「拒绝」被跳过，**被拒绝的命令照样执行**
  （框架文档原话：the reviewer's answer is skipped and the tool runs, even if they
  rejected it）
- 变成 `manual` → 多出/少掉待确认的调用 → decisions 数量对不上 → 框架抛
  `ValueError`，整轮跑挂

实测复现（2026-10-26）：`normal` 档挂起 → 用户拒绝 → 恢复时回传 `auto` → **文件
被删了**。

修法：`PermissionLevelMiddleware` 在**开跑前**把档位写进图状态（checkpoint 里的私有
字段），`when` 谓词优先读它。恢复时 `before_agent` 不会重跑（实测），state 里留的就是
发起那轮运行时的那一档。**不信任客户端回传的值**。子 agent 的谓词读的是子 agent
自己的 state，所以每个子 agent 也挂一份这个中间件。

*三、前端竞态：metadata 还没落盘就开跑*

工作空间和档位除了在内存里，还写进 thread metadata（刷新页面靠它回填）。PATCH 必须
先 `await` 完成再开跑（写失败不阻塞主流程）——否则 **run 已经挂起、metadata 还没写进去**
的话，刷新页面回填成默认档位，恢复时的判定就跟发起时对不上。

**`edit` 决策（改完命令再执行）**

框架的 HITL 支持 `edit`：用户可以改完命令再批准，不用「拒绝 → 模型重写 → 再问」地
绕一圈。现在 `execute` 的 `allowed_decisions` 是 `["approve", "edit", "reject"]`，
`delete` 是 `["approve", "reject"]`（改路径意义不大）。

前端相应地：审批卡片每条动作可以**单独**选批准 / 拒绝 / 改后执行，命令是可编辑的
文本框；拒绝时可以填理由（作为 `message` 传给模型，模型能知道为什么被拒）；卡片上
还显示工作目录（相对路径的命令在哪执行，用户得知道）。

**改完的命令不会再过一遍危险模式判定**——那是用户自己敲的，他比你清楚。框架会在
工具结果前面加一句「a human reviewer replaced this tool call」告诉模型命令被改过。

**已验证的事实**

- 平台把 interrupt 以 **`updates` 事件**下发，键是 `__interrupt__`，值是
  `[{value: {action_requests, review_configs}}]`。`action_requests` 里**没有工具调用 id**，
  只有名字和参数
- `context.permissions` 能到达后端的 `when` 谓词：三档行为在真实服务上可区分
- `command.resume` 能让图从挂起点继续：批准后命令真的执行，拒绝后命令不执行，
  模型收到 `User rejected the tool call for 'execute' with reason: ...`
- **reject 的理由字段叫 `message`，不叫 `feedback`**（框架 `RejectDecision` 的定义）。
  叫错的话理由被静默丢掉，模型只看到"用户拒绝了这次工具调用"。
- **一次 interrupt 可能含多个 `action_request`**（模型一轮里发了多条命令）。
  框架在 `HumanInTheLoopMiddleware.after_model` 里校验
  `len(decisions) == len(action_requests)`，对不上直接抛
  `Number of human decisions (N) does not match number of hanging tool calls (M)`，
  整个运行报错。
- **`2>/dev/null` 不能算「写入系统目录」**。正则 `>\s*/(etc|usr|...|dev)`
  会匹配 `2>/dev/null`，而这种写法满地都是——等于几乎每条命令都被拦，拦截就失去意义。
  用负向前瞻排除 `/dev/null`、`/dev/stdout`、`/dev/stderr`、`/dev/fd/*`
- 平台的后端工具在 `execute` 之外还有 `ls` / `read_file` / `write_file` / `edit_file` /
  `delete` / `glob` / `grep`；也拦 `delete`（只在 `manual` 档）

**对 `interrupt_on` 的复测（2026-10-26，用假模型 + 真实图）**

- **`delete` 和 `execute("rm -rf ...")` 语义等价，但前者不走 `execute`**，所以要单独
  进 `interrupt_on`：`manual` 档挂起 ✔、`normal` 档不挂起 ✔、`auto` 档不挂起 ✔
- **恢复时档位翻转 → 被拒绝的命令照样执行**（实测复现）：`normal` 档挂起 → 用户
  拒绝 → 恢复时回传 `auto` → **文件被删了**。框架文档也明说了：the reviewer's
  answer is skipped and the tool runs, even if they rejected it。
  **现在不会了**：档位记在图状态里，恢复时读的是发起那轮运行时的那一档，
  实测同样场景下文件还在 ✔
- **`before_agent` 在恢复时不会重跑**（实测：整个恢复过程只打印了一次
  `before_agent`）——这是「把档位记进 state」这个修法成立的前提
- **`edit` 决策可用**：改完的命令真的执行了，模型收到
  `Note: a human reviewer replaced this tool call before it ran.` ✔
- **`reject` 的 `message` 会传给模型**：
  `User rejected the tool call for 'execute' with reason: 那个文件我还要用` ✔
- **`review_configs` 跟 `action_requests` 一一对应、顺序一致**（前端靠它渲染每条
  动作允许哪些决定）：`execute` → `["approve","edit","reject"]`、
  `delete` → `["approve","reject"]` ✔
- **前端在 store 里先拦了一道**，decisions 数量对不上时根本发不出去 ✔

### 3.10 运行期切换对话模型

**是什么**：侧边栏下拉框换一个模型，**下一条消息就用新供应商的 base_url / api_key /
protocol**，不用重启后端。

**为什么不能只靠改 config.toml 的 `default`**：启动时的默认模型实例在建图时定死，
改 `[models].default` 就得重启服务——而重启会丢掉正在跑的东西。运行期切换需要
绕过这条路径，所以中间件按 `context.model` 每次现查配置、现建模型。

**为什么是中间件**：deepagents 把模型实例交给 `create_agent()` 之后就不管了，但框架在
**每次**模型调用前都会组装一个 `ModelRequest`，其中 `request.model` 就是那次要用的模型。
中间件的 `wrap_model_call` / `awrap_model_call` 拿到它，`request.override(model=...)`
换掉——而框架最终是拿 `request.model.bind_tools(...)` 去发请求的
（`langchain/agents/factory.py` 的 `_get_bound_model`），所以换了就是真换了。

**数据流**

```
侧边栏下拉框（localStorage）
  → 每次发消息时随 context 一起发：context.model = "供应商名:模型名"
  → 后端 graph/model_switch.py 读 request.runtime.context.model
  → 重新读 conf/config.toml，按该 id 建模型实例（base_url / api_key / protocol）
  → request.override(model=那个实例) → 框架用它发请求
```

**关键取舍**

- **每次调用都重新读 `config.toml`**：新增模型、改 base_url、改 api_key 都立刻生效，
  不用重启。这条路径和「启动时建默认模型」是两条独立的路。
- **模型实例按连接信息缓存**（`config/model.py` 的 `_MODEL_CACHE`，键含 api_key），
  避免每次调用新建 HTTP 客户端；改了 key 键就变了，缓存自然失效。
- **取不到就退回默认模型**：选了一个不存在的模型时记 warning、继续用默认模型，
  而不是让整个对话挂掉。**模型调用阶段的失败不兜底**（401、限流、上下文超长
  直接抛给用户看）——那是真实错误，不该藏。
- **模型是全局偏好，不是任务级参数**：`workspace` / `permissions` 按 `threadId` 存，
  因为同任务内前后两条消息可能针对不同目录；模型没有这种语义，选了就是全局切。
  选中值存 localStorage，每次运行都随请求带过去，所以刷新页面、后端重启都还在。
- **只切主 agent，子 agent 不跟着切**。子 agent 用哪个模型是**配置**出来的——
  本项目 `reviewer` / `summarizer` 刻意用便宜的 `MiniMax-M3.1-Flash`，
  主 agent 用 `MiniMax-M3`，「主对话用强模型、委派出去用便宜模型」是这个结构
  的一部分。用户在下拉框选模型，意图是「**这段对话**用这个模型」。
  让子 agent 跟着切，等于把委派出去的活偷偷挪到新选（可能很贵）的模型上，
  把配置好的成本结构打乱。
  - `conf/subagents.toml` 里声明了 model 的子 agent：一律用它自己写的那个
  - deepagents 自动加的 `general-purpose`：用建图时继承来的那个（即启动时的默认模型）
  - `mode="fork"` 的子 agent：**默认会跟着切**——它继承父级全部 middleware，
    `agent.py` 用 `apply_model_switch_policy()` 给它的规格塞一个同名但 `enabled=False`
    的切换中间件顶掉继承来的那个，保证它用 `subagents.toml` 里配的模型。新增 fork
    入口时别漏掉这一步。
  - 要改某个子 agent 用哪个模型，去 `conf/subagents.toml` 写死——那才是「显式配置」该待的地方

  （框架层面做得到：子 agent 的中间件也能拿到父图的 `configurable`。这里选择不用。）
- **中间件的顺序有意义**：切换中间件放在 `middleware=` 列表最前 → 在最终栈里位于
  core 中间件之后、prompt-caching / memory / HITL 这些尾部之前，也就是**比它们更外层**。
  这样 `AnthropicPromptCachingMiddleware` 和 `MemoryMiddleware` 看到的是换过的模型，
  缓存断点才会按新模型决定加不加。

**已知边界**（不重启后端换模型的固有代价）

| 边界 | 说明 |
|---|---|
| harness profile 不跟着换 | deepagents 按**启动时**的模型决定系统提示词附加内容、工具描述改写、排除哪些工具 |
| 摘要阈值不跟着换 | ~~压缩历史的触发阈值按启动时模型的上下文窗口算~~ | **已修**：覆写 `_get_profile_limits()`，阈值按「当前选中模型」的窗口算（见 §3.27） |
| ~~摘要用的还是旧模型~~ | 摘要改用当前选中的模型，见 §3.11 |
| 子 agent 不跟着换 | 子 agent 用哪个模型是**配置**出来的（`conf/subagents.toml`），切换只影响主对话；fork 继承的切换中间件已用 `enabled=False` 的同名实例顶掉 |
| 选了不存在的模型 | 静默退回默认模型（后端有 warning 日志，界面上看不出来） |

**已验证的事实**

- **`request.override(model=...)` 真的换模型**。框架最终是拿
  `request.model.bind_tools(...)` 去发请求的（`langchain/agents/factory.py` 的
  `_get_bound_model`），不是拿建图时那个实例。换完就是真换
- **`ModelRequest.runtime` 是 `Runtime`，没有 `.config` 属性**（`ToolCallRequest.runtime`
  才有）。切模型直接读 `request.runtime.context.model`——**别去找
  `request.runtime.config`**，也别用 `langgraph.config.get_config()`（那条只给拿不到
  Runtime 的摘要路径用）
- **子 agent 的中间件也能拿到父图的 `configurable`**（子图继承父图的 config）。
  框架上做得到「子 agent 也跟着换」——**但本项目有意不用**：子 agent 的模型是
  `conf/subagents.toml` 配置出来的，切换只该影响主对话（见 §3.10 的取舍）
- **`context.model` 能穿过 `langgraph dev` 的 run 请求体**到达图的中间件，
  实测 `response_metadata.model_name` 从 `MiniMax-M3` 变成 `MiniMax-M3.1-Flash`，
  **后端没重启**
- **HITL 挂起后恢复，模型也保持**：恢复请求带上同一个 `context.model`，
  挂起前后两条 AI 消息的 `model_name` 一致
- **`AnthropicPromptCachingMiddleware` / `UnsupportedContentMiddleware` /
  `MemoryMiddleware(add_cache_control=True)` 都是看 `request.model` 决定行为**，
  所以它们会跟着切换后的模型走——前提是切换中间件比它们更外层
  （deepagents 把新的用户中间件放在 core 之后、尾部之前，天然满足）
- **`create_deep_agent` 的 `middleware=` 列表里，新中间件按名字落位**：
  名字撞上已有槽位就**原地替换**，不撞就插在 core 之后、尾部之前。
  想让自定义中间件在尾部那些（prompt-caching / memory / HITL）更外层，
  把它放列表靠前的位置即可
- **显式声明 `general-purpose` 子 agent 能顶掉自动添加的那份**
  （`any(spec["name"] == "general-purpose" for spec in inline_subagents)` 为真时
  不再自动加），其余字段（tools / interrupt_on / permissions）不写就继承主 agent。
  **本项目没有用它**——见上面那条，子 agent 的模型该由配置决定
- **模型实例按连接信息缓存是安全的**：键里带 api_key 和 base_url，
  改了 key 缓存自然失效，不会拿着旧 key 去请求
- **协议跟着供应商一起换**，不是只换模型名：切到 `protocol = "openai"` 的供应商时，
  请求真的按 OpenAI 的报文格式发出去（实测 anthropic → openai → anthropic 三次切换，
  每次都打到对应协议的服务上）

### 3.11 手动压缩对话历史（`/compaction`）

**是什么**：输入框敲 `/` 弹出命令菜单，选「压缩对话历史」→ 后端把之前的对话
总结成一段摘要，释放上下文窗口；旧的对话落成文件，agent 需要时能 `read_file` 读回来。

**框架自带的两层**（deepagents `middleware/summarization.py`）

| 层 | 干什么 | 怎么触发 |
|---|---|---|
| `SummarizationMiddleware` | 自动：对话超阈值时压缩 | 框架自己判断 |
| `SummarizationToolMiddleware` | 手动：注册 `compact_conversation` 工具 | 模型调用那个工具 |

两层共用 `_summarization_event` 这个私有 state key，状态才对得上。

**关键发现一：摘要的模型是建图时定死的**

`langchain` 的 `SummarizationMiddleware.__init__` 里有：

```python
self._summary_chat_model = self.model     # 构造那一刻就固定了
```

摘要调用走 `self._summary_model.invoke(...)`，**不是** `request.model`。
所以「切到新供应商之后，压缩历史还在烧旧供应商」是框架的默认行为。

这跟「这段对话用这个模型」的意图对不上：用户特意切过去图省钱，压缩却按旧价结算。
框架留了公开扩展点——`summarizer` 参数（一个 Runnable，接管摘要调用）。
本项目用它，在**每次调用时**解析 `configurable.model`，摘要也用当前选中的模型。

**关键发现二：要让 `/compaction` 生效，得顶掉自带的那份**

deepagents 按中间件的 `.name` 合并：**名字撞上已有槽位就原地替换，不撞就多一份**。
自带那份的 `.name` 对「正好是它自己」返回公开别名、对子类返回类名
（子类必须显式覆盖）。所以 `CompactionMiddleware.name` 报同样的名字 → 原地替换。
两份摘要中间件同时跑会重复压缩、互相打架。

**别名不要写死字面量**：框架升级改了公开别名，写死的字符串就对不上了 → 静默变成
两份摘要中间件。本项目的做法是**从框架那里取**（`compaction.py` 的
`_framework_summary_name()`）：取框架写在 `name` property 旁边的 ClassVar
`SummarizationMiddleware.serialized_name`。

**别直接 `return SummarizationMiddleware.name`**：property 访问类属性拿到的是
**property 对象本身**，不是字符串。合并键变成一个永远对不上的对象 → 静默变成两份
摘要中间件（实测过：最终栈 2 份，一份框架的、一份我们的）。

**关键发现三：判断「要不要压缩」的地方就是 `_should_summarize()`**

子类覆盖它：这一轮用户发的是 `/compaction` 就返回 True，剩下的活全部交给框架
原有 machinery（切分 → 总结 → 落盘 → 生成 summary event）。

**只看最后一条用户消息**：`/compaction` 这条消息会留在对话里（模型要看到它才知道
发生了什么），如果判断成「出现过就行」，下一轮又会误判一次，历史被反复压缩。

**压缩了什么**：框架默认把被摘走的旧消息写到 backend 的
`conversation_history/<session_id>.md`，摘要里带着那个路径，agent 之后可以
`read_file` 读回来。所以压缩不是「丢历史」，是「把历史挪进文件」。
（这个目录已经加进 `.gitignore`——它是工作空间本地状态，不进版本库。
注意：项目级长期记忆现在就是 `AGENTS.md`，那是**项目文件**，跟主流一样进版本库。）

**关键发现四：压缩之后模型就看不见任务清单了**

`write_todos` 的工具返回是**一条消息**（`ToolMessage("Updated todo list to [...]")`）。
框架的 `TodoListMiddleware` 往系统提示词里追加的只是**静态用法说明**，不含清单内容
（`langchain/agents/middleware/todo.py:231-256`）——所以清单给模型的唯一途径就是
那条消息。压缩把它折进摘要，模型就不知道自己规划过什么、做到哪一步。

**清单的权威副本在图状态 `state["todos"]`**，而框架的压缩**不碰它**（只重写
`messages`）。本项目在压缩时把当前清单**确定性地拼到摘要文本末尾**——不经 LLM：
摘要模型自由发挥就可能漏条目，而清单漏一条等于那条活儿人间蒸发。

**为什么不放系统提示词**：清单是「这次任务」的进度，属于任务的历史，不该占常驻
提示词；而且清单每次 `write_todos` 都变，放系统提示词里等于每轮都在破坏 prompt
缓存前缀，放摘要里则「几次压缩才动一次」。

**为什么不从消息里解析清单**：那条工具返回**只在第一次压缩前**存在于消息里，
第一次压缩后就被折进摘要、再也找不到了——长任务恰恰会压缩好几次。

**怎么把状态传给摘要器**：框架的摘要器只拿到「待总结的消息」，拿不到图状态。
中间件入口（`wrap_model_call` / `awrap_model_call`，以及 `compact_conversation`
工具的 `wrap_tool_call`）把 `request.state["todos"]` 放进一个 **contextvar**，
摘要器读出来拼上去。用 contextvar 而不是实例属性：同一个中间件实例被所有会话
并发使用，实例属性会串（A 会话的清单漏进 B 会话的摘要）。

**关键发现五：摘要正文会流进 `messages` 档，前端把它当成了模型发言**

平台的 `messages` 档推的是**图里每一次模型调用**的输出，不只主 agent 那次。
摘要是在中间件里调的模型，同样在图里——于是摘要正文被推成 `messages/partial`，
前端归一化层把它当成 assistant 的正文流出去。

用户看到的现象是：发一条 `/compaction`，屏幕上冒出来一整段
「## SESSION INTENT / ## SUMMARY / ## ARTIFACTS / ## NEXT STEPS」格式的摘要。

**它还顺带吃掉了真正的回复**：平台的 `messages` 档给的是**累计快照**，前端靠
「新文本要以旧文本为前缀」算增量。摘要文本占了先，模型真正的回复接不上，
增量判定失败 → **那句「已压缩上下文」根本不会显示**。

框架给的开关是 `langgraph.constants.TAG_NOSTREAM`（值就是 `"nostream"`）：
带这个标签的模型调用不进 `messages` 档（见 `langgraph/pregel/_messages.py` 的
`on_chat_model_start`）。摘要那次调用打上这个标签就干净了。

实测（同一份代码，只改这一处）：`/compaction` 的 SSE 事件数从 39 降到 21，
摘要正文不再出现，模型回复「好的，已压缩对话历史。」正常流出来。

**关键发现六：摘要长得像用户在说话，模型就当用户在说话**

框架把摘要写成一条 `HumanMessage`，内容是英文模板
`You are in the middle of a conversation that has been summarized...`。
它以「用户发言」的形态进模型上下文，模型就当成用户刚说的话去回应。

覆盖 `_build_new_messages_with_path` 换成中文并标注
「[系统插入 · 历史对话摘要]」——**摘要正文一字不改**（它仍是模型后续唯一的
上下文来源，压缩后用户问「我们之前聊了什么」，模型要能引用它），只改外壳。

**关键发现七：框架那个压缩事件是私有的，前端读不到**

框架把压缩事件写进 `_summarization_event`，那是 `PrivateStateAttr`
（`OmitFromSchema(input=True, output=True)`）——被排除在图的**输出 schema** 之外。
后果：

- `updates` 流里**没有**这个键（实测：整条流的原文里搜不到 `_summarization_event`）
- `/threads/{id}/state` 的原始 `values` 里**有**（读的是 checkpoint，不是输出 schema）

所以只靠它，前端没法在运行中知道「压缩发生了」——只能刷新后从 state 里翻。

本项目另开一个**公开**通道 `scode_compaction`（`graph/compaction.py` 的
`COMPACTION_STATE_KEY`），内容 `{"cutoff_index", "file_path"}`，**不带摘要正文**。
它跟 `scode_subagent_sessions` 是同一套路：普通字段，不是私有字段。

写在哪：中间件把自己的 `Command.update` 就地补一个键（`ExtendedModelResponse`
不是 frozen dataclass，`Command.update` 也是普通 dict）。同一个 update 一起写进
图状态，不用额外的节点。**两条入口都补**：中间件路径（`/compaction` 与阈值自动
压缩）和 `compact_conversation` 工具路径。

实测：`updates` 流的 model 节点上带着
`"scode_compaction":{"cutoff_index":3,"file_path":"/.scode/conversation_history/session_….md"}`，
`/threads/{id}/state` 的 `values.scode_compaction` 里也有同一份。

**cutoff_index 是「被压缩掉多少条」**：它是 `state["messages"]` 里的绝对下标，
`[0, cutoff_index)` 这些消息被摘要换掉了。多次压缩时是**累计**的
（框架的 `_compute_state_cutoff` 把上一次的 cutoff 加起来）。

**前端**

- `web/src/lib/commands.ts`：命令表。加新命令不用改接口——命令就是一条普通消息，
  后端认出就执行
- `web/src/components/chat/InputBar.tsx`：开头敲 `/` 弹菜单，↑↓ 选、回车/Tab 确认、
  Esc 关闭。只在**开头**是 `/` 且还没打空格时才弹（`/usr/local/bin` 这种路径不误弹）
- `web/src/components/chat/UserMessage.tsx`：命令渲染成「命令气泡」，
  `/compaction` 显示成一句普通聊天看着像在说胡话
- 系统提示词里加了一段，告诉模型收到 `/compaction` 时简短确认就行，
  不要复述摘要、也不要接着上次的活往下做。**「别复述」只管发 `/compaction`
  的那一轮**——之后正常轮次该引用摘要就引用
- `web/src/api/events.ts`：从 `updates` 流里认出 `scode_compaction`，产出
  `compaction` 事件（`{cutoffIndex, filePath}`）
- `web/src/api/thread.ts`：`loadThreadSnapshot` 从 `values.scode_compaction` 读出
  同一份信息，刷新页面后提示还在
- `web/src/store/conversationStore.ts`：`compacting` 状态（发命令时置 true，
  收到压缩事件或运行结束时清掉）+ 按会话存的 `compactions`
- `web/src/components/chat/CompactionNotice.tsx`：「已压缩 N 条消息，原文在 …」
  这条提示。**摘要本身不显示**——它不在 `values.messages` 里，渲染路径上从没有它
- `web/src/components/chat/MessageList.tsx`：压缩期间显示「正在压缩对话历史…」
  而不是「正在思考…」（摘要是在后端生成的，那一轮收不到任何 token）

**关键取舍**

- **摘要用当前选中的模型**：用 `summarizer` 这个公开扩展点接管，没去改框架私有属性
  （改 `self._summary_model` 是共享可变状态，并发跑会串）。
- **自己实现 Runnable 而不是用 `RunnableLambda`**：框架的摘要调用有同步
  `invoke` 和异步 `ainvoke` 两条路。`RunnableLambda` 包同步函数的话，异步路径会
  把它丢进线程池——而 `get_config()` 依赖 contextvar，跨线程不一定拿得到
  `configurable`，就会静默退回默认模型。自己实现 `invoke`/`ainvoke` 就没这个问题。
- **`/compaction` 是普通消息**：不在前端做特殊拦截，后端按消息内容认出命令。
  加新命令不用改接口。

**已验证的事实**

- **摘要的模型在构造时就定死了**：`langchain` 的 `SummarizationMiddleware.__init__`
  里 `self._summary_chat_model = self.model`，摘要调用走 `self._summary_model.invoke(...)`，
  **不是** `request.model`。**框架默认**切了模型之后自动压缩仍然用建图时那个实例
  （本项目已用 `summarizer=` 接管，摘要改用当前选中的模型——见 §3.11）
- **deepagents 的摘要中间件不覆写 `before_model`**：自动压缩整个做在
  `wrap_model_call` 里。它内部用一个 langchain 的 `SummarizationMiddleware`
  当 `_lc_helper`，大部分方法转发过去
- **中间件按 `.name` 合并**：名字撞上已有槽位就原地替换，不撞就追加一份。
  自带的摘要中间件 `.name` 是 `SummarizationMiddleware`（子类默认报自己的类名，
  要替换必须显式覆盖 `name` 属性）
- **`SummarizationMiddleware.name` 是 property 对象，不是字符串**：
  `SummarizationMiddleware.name` 拿到的是 `<property object>`，直接返回它会让
  合并键永远对不上 → 静默变成两份摘要中间件。框架同时把这个公开别名写在
  ClassVar `serialized_name` 上，取那个才是字符串
- **框架的 `name` property 对「正好是它自己」返回公开别名、对子类返回类名**
  （`type(self) is _DeepAgentsSummarizationMiddleware` 是精确类型比较），
  所以 `super().name` 拿到的是子类名，不是别名
- **`summarizer` 是公开扩展点**：传一个 Runnable 就接管摘要调用（收到的是待总结的
  消息，摘要提示词要自己拼）。用来换摘要模型比改私有属性安全
- **`RunnableLambda` 包同步函数会丢 contextvar**：异步路径 `ainvoke` 会把同步函数
  丢进线程池执行，而 `get_config()` 依赖 contextvar——跨线程拿不到 `configurable`，
  会静默退回默认模型。要在异步路径里读运行配置，得自己实现 `invoke`/`ainvoke`
- **deepagents 的压缩不改 `state["messages"]`**：摘走的旧消息原样留在状态里，
  压缩通过私有的 `_summarization_event` 在模型调用时生效（LangChain 原生那个
  是用 `RemoveMessage(id=REMOVE_ALL_MESSAGES)` 直接改状态）
- **被摘走的旧消息会落到 backend 的文件里**：`conversation_history/<session_id>.md`，
  摘要里带着那个路径，agent 可以 `read_file` 读回来。压缩不是丢历史
- **`_summarization_event` 能在 `/threads/{id}/state` 里看到**：`cutoff_index` 和
  `summary_message` 都在——这是判断「压缩到底有没有发生」最直接的证据
- **改动前本项目模型的摘要默认值**：MiniMax-M3（走 ChatAnthropic）**没有 profile**，
  所以 `compute_summarization_defaults` 给的是固定值：
  `trigger=("tokens", 170000)`、`keep=("messages", 6)`。
  **现在窗口由 `config/model.py` 注入 profile**，阈值改成按窗口的比例算
  （`("fraction", 0.85)` / `("fraction", 0.10)`）——详见 §3.27
- **主 agent 的最终中间件顺序**（实测打印）：
  `Filesystem → SubAgent → _ParentNotifier → Summarization(我们的) → PatchToolCalls
  → ChatModelSwitch → SummarizationTool → Memory → AnthropicPromptCaching
  → HumanInTheLoop → UnsupportedContent`
  框架把自定义中间件**按名字合并进基础栈**：撞名原地替换、不撞就追加到 core 之后。
  所以压缩中间件（替换自带那份）留在 core 段，**位于切换中间件外层**——
  它内部读 `request.model` 看到的仍是启动时的模型。摘要本身不受影响
  （`_RuntimeSummaryRunnable` 自己按 `configurable` 解析模型）；
  **压缩阈值和保留量也不受影响了**——覆写 `_get_profile_limits()` 让它们读
  「当前选中模型」的窗口（见 §3.27）
- **`/compaction` 只在「最后一条用户消息」是命令时才触发**：命令消息会留在对话里
  （模型要看到它），判断成「出现过就行」会导致下一轮又压一次
- **压缩后模型看到的历史 = `[摘要消息] + 原始消息[cutoff:]`**（deepagents
  `middleware/summarization.py:861` 的 `_apply_event_to_messages`）。原始消息**一条
  没删**，还在 `state["messages"]` 里；压缩靠私有 `_summarization_event` 表达。
  所以摘要消息是模型压缩后看到的**第一条**——任务清单放这里最合适
- **摘要消息不在 `values["messages"]` 里**，只在 `_summarization_event.summary_message`
  里 → 前端渲染的是原始全量历史，**不会多出一个奇怪的用户气泡**
- **压缩两次之后 agent 仍完整记得清单**（真实后端 + 真实模型 MiniMax-M3 实测）：
  列清单 → **删掉 `.scode/todos.json` 镜像** → `/compaction` → 再聊一轮 →
  `/compaction` → 「照抄你的任务清单，不要读文件」→ agent 逐条答出三条（含状态），
  并自述「凭上文摘要中的记录复述，未读取文件」。
  **删镜像这步是必须的**：不删的话 agent 会去读那个文件，测出来「记得住」但证明不了
  是摘要里的
- **直接看摘要消息的原文**：`GET /threads/{id}/state` 的
  `values._summarization_event.summary_message.content` 里能看到我们拼的那节
  （`## 当前任务清单` + 每行 `- [状态] 内容`），落在 `<summary>` 标签内
- **摘要正文会流进 `messages` 档**（实测）：`/compaction` 的 SSE 里，
  摘要模型的输出是一串 `messages/partial`，内容就是
  「## SESSION INTENT / ## SUMMARY / ## ARTIFACTS / ## NEXT STEPS」。
  前端把它当 assistant 正文显示——这就是「页面显示总结后的消息」的来源。
  摘要那次调用打上 `TAG_NOSTREAM` 之后不再出现
- **`TAG_NOSTREAM` 的位置**：`langgraph/constants.py` 里值是 `"nostream"`；
  判定在 `langgraph/pregel/_messages.py` 的 `on_chat_model_start`
  （`metadata and (not tags or TAG_NOSTREAM not in tags)`）
- **打标签要保留原有 tags**：`ensure_config` 是**整体替换** `tags`（不是追加），
  直接传 `{"tags": ["nostream"]}` 会把节点标签弄丢。做法是取当前 config 的 tags
  再加一个（`langgraph.config.get_config()`）
- **`_summarization_event` 不在 `updates` 流里**（实测）：整条 SSE 原文搜不到这个键。
  它是 `PrivateStateAttr`，被排除在图的输出 schema 之外
- **`scode_compaction` 在 `updates` 流和 `/state` 里都有**（实测）：前者是 model
  节点更新里的一个平级键，后者是 `values.scode_compaction`
- **`cutoff_index` 是被压缩掉的条数**（实测）：8 条消息的线程压完是 3，
  141 条的线程是 132；压缩后 `state["messages"]` 里的原始消息**一条没删**
- **端到端跑通**（真实后端 + 真实模型 MiniMax-M3，隔离工作空间 `/tmp`）：
  `POST /threads/{id}/state` 灌 8 条消息 → 发 `/compaction` →
  SSE 里有 `scode_compaction`、没有摘要正文、模型回复正常 →
  `GET /threads/{id}/state` 的 `values.scode_compaction` 一致

### 3.12 Docker 运行（后端 + 前端）

**涉及的文件**：

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 后端镜像（python:3.12-slim + uv） |
| `web/Dockerfile` | 前端镜像（node 构建 → nginx 托管） |
| `web/nginx.conf` | 静态托管 + `/api` 反代 + SSE 参数 |
| `docker-compose.yml` | 串起两个服务 |
| `.dockerignore` / `web/.dockerignore` | 构建上下文排除（含 api_key） |
| `stupid_code/launcher.py` | 新增 `SCODE_BIND_HOST`（见下） |

**关键取舍一：后端仍用 `scode` 启动，不用 `langgraph dev` 直接跑**

`langgraph dev` 在容器里有个坑：`langgraph.json` 里 `dependencies: ["."]`
会被框架解读成"把 cwd 加进 sys.path"，而 cwd 是 agent 的工作空间——那会把
工作空间里一个叫 `stupid_code` 的目录当成后端包导入。

更根本的是：`scode` 负责派生配置（把 langgraph.json 里的相对路径绝对化）、
就绪校验（`/ok` + 图注册都通过才算启动成功）、端口锁定、优雅关停。
这些逻辑在 launcher 里已经踩过坑了，容器里重新实现一遍必然踩第二遍。
所以容器入口直接是 `/opt/venv/bin/scode`，复用同一套逻辑。

**关键取舍二：app 根和 agent 工作空间必须分开**

容器里有两个"目录"，性质不同：

| 目录 | 内容 | 位置能变吗 |
|---|---|---|
| `/app` | stupid-code 本体：源码 + `conf/` + `data/` | **不能** —— 框架按 `__file__` 定位这些目录 |
| `/workspace` | agent 干活的目录（用户指定） | 能，随时指向别的项目 |

框架那四处 `__file__` 定位（见上）决定了 `/app` 的位置是约定死的，
所以后端**代码来自镜像**，只有**配置和持久化**来自宿主：

```yaml
volumes:
  - "./conf:/app/conf"                    # 供应商配置（含明文 api_key）
  - "./stupid_code/data:/app/stupid_code/data"  # SQLite checkpoint / store
  - "${SCODE_WORKSPACE:-.}:/workspace"    # agent 的工作空间
  - "${SCODE_USER_MEMORY_DIR:-./stupid_code/data/user-memory}:/root/.scode"  # 用户级记忆 + 全局 skill
```

**踩过一次的坑：合并成一个目录会直接崩**

早先一版把源码和 workspace 合在 `/workspace`（venv 移到 `/opt/venv` 规避遮挡）。
默认跑（workspace = 仓库）一切正常，但一旦 `SCODE_WORKSPACE` 指向别处，
挂载就把 `/workspace` 整个盖住 —— 镜像里的源码没了：

```
ModuleNotFoundError: No module named 'stupid_code'
```

根因是 editable 安装的 `.pth` 硬编码了项目根：

```
/opt/venv/lib/python3.12/site-packages/_editable_impl_stupid_code.pth
→ /workspace
```

**这类"默认能跑、换个参数就崩"的 bug 最难查** —— 默认路径测不出来，
必须显式测一次 `SCODE_WORKSPACE` 指向外部目录。

**关键取舍三：必须用 editable 安装**

`uv sync` 默认把根项目装成 editable，`stupid_code` 解析到 `/app/stupid_code`
而不是 site-packages。装成非 editable 的话那几处 `__file__` 定位全落到
site-packages 里，直接找不到文件 —— `config.toml` 读不到，graph 加载失败。

**坑一：nginx 的 `set` 必须写在 `rewrite` 前面**

反代要剥掉 `/api` 前缀（和 vite dev 代理的 rewrite 一致），而用变量形式的
`proxy_pass` 才能在后端容器重建换 IP 后重新解析域名：

```nginx
set $api_upstream http://backend:2024;
rewrite ^/api/(.*)$ /$1 break;
proxy_pass $api_upstream;
```

`set` 写在 `rewrite` 后面会 500。原因是 nginx 的 rewrite 模块**按配置顺序**
执行指令，而 `rewrite ... break` 会终止本模块后续指令的执行 ——
`set` 根本没轮到执行，`$api_upstream` 是未初始化状态：

```
[warn] using uninitialized "api_upstream" variable
[error] invalid URL prefix in ""
```

实测：`/api/ok` 返回 500，`/api/admin/models` 同样 500，但直接打后端
`http://127.0.0.1:2024/ok` 是 200 —— 很容易误判成"后端没起来"。

**坑二：SSE 必须关掉 nginx 的缓冲**

`POST /threads/{id}/runs/stream` 是长连接流式响应。nginx 默认会缓冲，
攒够一块才吐给前端，界面上"逐字输出"就没了（看起来像一次性刷出来）。
所以 `/api/` 那个 location 里要：

```nginx
proxy_buffering off;
proxy_cache off;
gzip off;
proxy_read_timeout 3600s;   # 默认 60s，agent 跑几分钟是常事
```

**坑三：`SCODE_BIND_HOST` —— 容器里必须绑 0.0.0.0**

监听地址读环境变量 `SCODE_BIND_HOST`，默认仍是 `127.0.0.1`（**原生跑法行为不变**）。
容器里必须设成 `0.0.0.0`——写死 `127.0.0.1` 的话，服务在容器外完全不可达
（前端容器连不上，宿主 `ports` 映射也打不通）。

但这不违反 AGENTS.md 的"绝不要绑 0.0.0.0"：那条约束针对的是**宿主暴露面**。
容器有独立的网络命名空间，容器内绑全网卡 ≠ 宿主上能访问 ——
宿主侧的端口映射仍然只绑 `127.0.0.1`：

```yaml
ports:
  - "127.0.0.1:2024:2024"
```

顺带把就绪探测和监听地址拆开了：探测永远打 `127.0.0.1`（`PROBE_HOST`），
绑 `0.0.0.0` 时也连得上，而拿 `0.0.0.0` 当连接目标在不同平台上行为不一致。

**坑四：api_key 不能进镜像层**

`conf/config.toml` 里有明文 api_key，`.dockerignore` 里必须排除它 ——
打进镜像等于把密钥固化进镜像层，`docker history` 就能翻出来。
运行时靠 volume 把宿主的 `conf/` 挂进去。

同理前端镜像的构建参数也**不能依赖宿主的 `.env.local`**（不在版本库里，
而且 mock 开着的话容器里跑的是假数据，看着像"后端没连上"）。
`web/Dockerfile` 里显式注入 `VITE_USE_MOCK=false` 等变量。

**这条的直接后果：启动前必须先有 `conf/config.toml`，否则容器起不来**

密钥不进镜像是有代价的——**新克隆的仓库没有这个文件**（已 gitignore），
直接 `docker compose up` 会失败：

```
ConfigError: 找不到 /app/conf/config.toml。请复制 conf/config.example.toml 为 conf/config.toml 并填入供应商信息。
GraphLoadError: Failed to load graph 'code_agent' from /app/stupid_code/graph/agent.py: ...
Application startup failed. Exiting.
```

现象值得记一下，因为**它不直观**：

- 后端容器进入 `Restarting` 循环（`restart: unless-stopped` 配的）；
- 前端因为 `depends_on: {condition: service_healthy}` 一直**等**着不起来；
- 界面上什么都看不到，连后端直连 `http://127.0.0.1:2024/ok` 也不通。

第一反应容易是「Docker 配错了」，其实只是配置文件没准备。
**排查先看 `docker compose logs backend`**。

想在容器外先验证配置对不对（不起服务，最快暴露配置错误）：

```bash
uv run python -c "from stupid_code.config.model import load_config; load_config(); print('config OK')"
```

**当前的边界**

- 不支持多副本 / 集群（inmem 运行时本就是单进程开发态）
- 镜像没做生产级优化（没压 `uv` / `pnpm` 缓存层体积，没做 distroless）
- 前端 dev 模式不进容器（`pnpm dev` + 热重载建议在宿主跑，
  后端用 `docker compose up backend` 即可）

### 3.13 MCP 支持（`conf/mcp.json`）

**涉及的文件**：

| 文件 | 作用 |
|---|---|
| `conf/mcp.example.json` | MCP 配置模板（`conf/mcp.json` 不入库，按需复制；格式跟 Claude Code / Cursor 一致） |
| `stupid_code/config/mcp.py` | 配置的加载与校验（pydantic 声明字段）、`${VAR}` 展开、连接参数构建 |
| `stupid_code/graph/mcp.py` | 工具加载：连服务器、取工具、改名、重名检测、`tool_interceptors` 兜错 + 调用期重试 |
| `stupid_code/graph/agent.py` | `tools=load_mcp_tools()` |
| `examples/mcp_stdio_server.py` | 一个能直接跑的 stdio MCP 服务器（零新依赖），用来验 stdio 传输 |
| `pyproject.toml` | 新增依赖 `langchain-mcp-adapters>=0.3.2`（连带官方 SDK `mcp`） |

**依赖说明**：MCP 协议**一行都没手写**。`langchain-mcp-adapters` 负责连服务器、
取工具清单、把 MCP 工具转成 LangChain 工具；底层是官方 Python SDK `mcp`
（stdio 管道、streamable-http 握手、会话初始化都在它那里）。

`fastmcp`（另一个 PyPI 包）**不用装**——FastMCP 是官方 `mcp` 包自带的
（`from mcp.server.fastmcp import FastMCP`），`examples/mcp_stdio_server.py`
就是这么写的。

**配置格式**

```json
{
  "mcpServers": {
    "docs-langchain": {"type": "http", "url": "https://docs.langchain.com/mcp"},
    "local-fs": {
      "type": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]
    }
  }
}
```

| 字段 | 适用传输 | 说明 |
|---|---|---|
| `type`（或 `transport`） | 全部 | `http` / `stdio` / `sse` / `websocket`；写 `streamable_http` 也认。**不写能推断**：有 `command` 当 stdio，有 `url` 当 http |
| `url` | http / sse / websocket | 必填，必须以 `http://` / `https://` 开头（websocket 要 `ws://` / `wss://`） |
| `command` + `args` | stdio | `command` 必填；`args` 可省（默认空数组） |
| `env` / `cwd` | stdio | 子进程的环境变量 / 工作目录 |
| `headers` | http / sse | 请求头，值里可写 `${VAR}` |
| `timeout` / `sse_read_timeout` / `terminate_on_close` | http / sse | 超时与收尾选项。不写 `timeout` 时默认 8 秒（不是 adapter 的 30 秒，见下） |
| `description` | 全部 | 给界面看的元信息（Claude Desktop / VS Code 那种配置里常见）。**认了但忽略**——agent 看不到它 |

**密钥不写死在文件里**：`env` 和 `headers` 的值里可以写 `${VAR}`，
加载时从**进程环境**展开；变量不存在时**原样保留** `${VAR}`
（宁可留个能看懂的占位符，也不要悄悄变成空字符串）。

**逐个服务器校验**：某一个写错了只跳它自己，其余照常（跳过的那个在日志里
报一句为什么）。早先是一把梭——**一个服务器配错，整个 MCP 都没了**，
连能用的那几个也一起废掉，界面上还看不出来。

**关键取舍一：静态注册，不是运行期注入**

工具在建图时取一次，交给 `create_deep_agent(tools=[...])`。这样它们就是
**普通工具**——注册在框架的 ToolNode 里，模型调用时框架自己执行，
不需要额外的中间件。

框架其实也支持运行期注入（中间件在 `wrap_model_call` 里往 `request.tools`
追加工具，再在 `wrap_tool_call` 里用 `request.override(tool=...)` 执行它们，
见 `langchain/agents/factory.py` 的 `DYNAMIC_TOOL_ERROR_TEMPLATE` →
"Option 2: Handle dynamic tools in middleware"）。**本项目试过，然后放弃了**：

| | 运行期注入 | 静态注册（现方案） |
|---|---|---|
| 代码量 | 多一个中间件（442 行）+ 两套钩子 | 一个 `load_mcp_tools()` |
| 改 `conf/mcp.json` | 不用重启 | **要重启**（跟 `conf/subagents.toml` 一样） |
| 服务器启动时挂着 | 别的服务器照常，它 60 秒后自动恢复 | 别的服务器照常，它要等重启 |
| 理解成本 | 要理解「注入 + 覆盖」两套机制 | 就是普通工具 |

这个项目是**学习项目**，标准是「能跑、能看懂、能改」（见 AGENTS.md）。
多一套钩子换「改配置不用重启」，不划算——`conf/subagents.toml` 本来也是
改完要重启的。所以选了简单的那条。

**关键取舍二：工具名用 `mcp__{服务器}__{工具}`**

这是 Claude Code 那套约定。**理由是项目自带的参考资料就是这么写的**——
`.agents/skills/ecosystem-primer/SKILL.md` 里有一句：

> If the LangChain Docs MCP server is connected
> (`mcp__docs-langchain__*` tools are available), query it directly

agent 读的就是这份说明。名字对不上，agent 会以为 MCP 没接上——**实测过**：
它转而自己拿 `execute` 去 curl MCP 端点（能 work，但绕了一大圈，
还多烧了一堆 token）。按 `mcp__{服务器}__{工具}` 命名，agent 直接就调了。

顺带解决了两件事：跟内置工具（`read_file` / `execute` / `task`…）不重名；
双下划线分隔也不会跟工具名里本来就有的单下划线混淆。名字长度上限 64
（Anthropic 的限制），超了截断。

**关键取舍三：容错分三层**

1. **加载时**：逐个服务器取工具（不用 `client.get_tools()`——它内部是 gather，
   一个失败整批都炸），**并行**加载（互不依赖，串行的话 N 个服务器要花 N 倍时间），
   失败重试 2 次（**只在非超时失败上重试**：超时重试没有意义），彻底连不上就
   跳过它，其余服务器照常。
2. **调用时**：用 adapter 公开的 `tool_interceptors` 扩展点接住传输层失败
   （服务器挂了 / 网络抖）：瞬时失败重试一次，最终失败构造一个
   `CallToolResult(isError=True)`——adapter 会把它变成 `status="error"` 的
   ToolMessage，**模型看得见「这个工具没调通」**，可以换个工具重试，整轮对话不崩。
   （框架的 ToolNode 默认 `_default_handle_tool_errors` 只放过
   `ToolInvocationError`，其余一律重抛，一次网络抖动整个 run 就变 internal error。）
3. **限时**：建图时加载是**同步阻塞**的（`graph/agent.py` 导入时就在连服务器），
   所以每服务器**总共** 12 秒（`_LOAD_TIMEOUT`，重试和退避都算在里面）。
   因为服务器是并行加载的，总耗时 ≈ 单个服务器的预算，不是各预算之和；
   死服务器拖不过 launcher 的 60 秒就绪超时。

**关键取舍四：只补 SDK 不做的两件事**

`langchain-mcp-adapters` 已经做掉了绝大部分工作，剩下两件得自己来：

| 要补的 | 为什么 SDK 没做 |
|---|---|
| 改名 `mcp__{服务器}__{工具}` | adapter 的 `tool_name_prefix` 拼的是 `{服务器}_{工具}`（单下划线），跟项目 skill 里的 `mcp__docs-langchain__*` 对不上 |
| 兜传输层失败 + 调用期重试 | adapter 文档写明：传输层失败「always raise regardless of this setting」，只有 MCP 自己的执行错误（`isError=True`）才变 ToolMessage；`tool_interceptors` 是它留的公开扩展点 |

补法是**只原地改 `name`**：adapter 的工具对象上已经配好了 `args_schema`、
`response_format`、`handle_tool_error`（MCP 自己报的错要保留图片等内容块），
重建一个 `StructuredTool` 等于把这些都丢掉。改 `name` 是安全的：
`BaseTool.__setattr__` 在 `name` 被重新赋值时会清掉缓存的 `tool_call_schema`，
下次用会按新名字重建。改名前还会做重名检测——字符替换和截断可能把两个名字
撞成一个，撞了跳过后来者并 warning。

**配置校验交给 pydantic**（项目本来就有这个依赖）。每种传输一个模型，
字段集照着 adapter 的连接参数字典写（`langchain_mcp_adapters/sessions.py`
里的 `StdioConnection` / `StreamableHttpConnection` / …），`extra="forbid"`
让写错的字段当场报出来。错误消息翻成中文：

```
mcp.json 的服务器 'x' 配置不合法：typo：不认识的字段
mcp.json 的服务器 'x' 配置不合法：url 必须以 http:// 或 https:// 开头，当前是 'ftp://x.com'
```

**踩过的坑**

- **一个服务器配错，不能把整个 MCP 都带走**。配置校验如果一把梭抛 `ConfigError`，
  上层会直接返回空工具列表——连能用的那几个 http 服务器也一起没了，界面上完全
  看不出来（界面上本来就不显示 MCP 工具）。所以**逐个服务器校验**：写错的只跳它自己，
  其余照常，日志里报一句为什么。`description` 这种字段也认（给界面看的元信息，
  agent 用不上）。
- **建图时不能直接 `asyncio.run`**。`langgraph dev` 是在**它自己的事件循环里**
  导入图模块的（后端日志里能看到 `thread_name=uvloop_1`），
  `asyncio.run` 会抛 "cannot be called from a running event loop"。
  现在 MCP 的异步工作全部提交到专用 MCP 线程：建图时
  `_MCPThread.run()` 从主线程 `future.result(timeout)` 等结果；工具调用走
  `run_coroutine_threadsafe`。**别在 MCP 线程自己里调 `run()`**，会堵死它自己的循环。
- **MCP 工具只有异步实现**。adapter 造的 `StructuredTool` 只填了 `coroutine`
  （`func` 是 None），同步执行路径（`tool.invoke()`）会抛 `NotImplementedError`
  ——本地脚本用 `graph.invoke()` 就会撞上。本项目没有同步调用场景，不补 `func`。
- **「限时」必须真的掐断**。只在「两次重试之间」看一眼时间戳是不够的——一个挂死的
  服务器（连上了但不回话）照样能把启动拖过 launcher 的 60 秒就绪超时。用
  `asyncio.wait_for` 真的掐断，**12 秒是含重试的总预算**，并且**各服务器并行加载**，
  总耗时 ≈ 单个服务器的预算。超时直接放弃，不重试——否则 1 秒预算实测能跑出 3.31 秒。
- **别用 `asyncio.Lock` 给加载加锁**。`asyncio.Lock` 会把实例绑死在第一个用到它的
  事件循环上，langgraph dev 的运行循环不一定只有一个，绑死了在别的事件循环里
  直接抛 `RuntimeError`。
- **公网 MCP 端点会抖**。`docs.langchain.com/mcp` 实测 10 次连接失败 1 次，
  报 `httpx.ConnectError(EndOfStream())`——**用纯 httpx 打同一个地址也一样**，
  所以跟 SDK 无关，是 CDN 在 TLS 握手阶段直接掐连接。加载重试就是为它准备的
  （重试 2 次，退避 0.5 秒 / 1 秒）。

**补充（2026-10-26）**

对着 adapter 0.3.2 的源码核过一遍，有三条约定：

**① 每个服务器一条长会话**

`MultiServerMCPClient.get_tools()` 造出来的工具，**每次调用都会新建会话**（adapter
文档原话："A new session will be created for each tool call"）：stdio 每次
fork 一个子进程，http 每次重新握手。对文档搜索这种无状态服务器只是慢一点；
对有状态服务器（`server-memory` 的知识图谱、浏览器、REPL）等于每次调用重置。

现在 `graph/mcp.py`：

- 建图时只开一个**临时会话**列工具清单（拿 schema / 描述），列完就关
- 工具对象绑到 `_SessionProxy`（鸭子类型的 `ClientSession`，adapter 只调用它的
  `call_tool()`），schema / 结果转换 / 错误处理全都还是 adapter 的
- 第一次真正调用时才建持久会话，之后一直复用
- 每个服务器一个 `_ServerWorker` 任务 + 队列，**同一服务器的调用串行**；
  transport 层失败会话退出，下一次调用（或 retry）自动重连
- 会话跑在**专用 MCP 线程**（daemon，`_MCPThread`）的循环里：MCP SDK 的 stdio
  会话内部是 anyio TaskGroup，cancel scope 必须由建立它的任务退出。最早把会话
  放在主循环上，`asyncio.run()` 收尾会并发取消内部任务，进程**直接卡死**（实测）；
  独立线程之后主循环怎么关都碰不到它
- 应用关停由 `admin/app.py` 的 lifespan 调 `close_mcp_sessions()`：取消 worker
  任务、等 `async with` 退出、停线程。实测停服务后 `server-memory` 子进程
  和 langgraph 进程都没有残留
- **建图时的工具清单加载也走这条线程**：`load_mcp_tools()` 把 `_load_servers()`
  提交到 MCP 线程，主线程用 `future.result(_LOAD_TIMEOUT + 5)` 等结果；
  MCP 的异步工作只有一条线程、一个入口，没有别的临时线程/loop

**② MCP 工具也走 HITL（manual 档）**

`build_interrupt_on(mcp_tools=...)` 把**非只读**的 MCP 工具登记进 `interrupt_on`：

- `manual` 档下每次 MCP 调用都挂起等确认；`normal` / `auto` 不拦
  （`normal` 是「已知危险模式」过滤器，MCP 行为由服务器定义，没有可复现的模式）
- `readOnlyHint is True` 的工具跳过（docs 的两个搜索、memory 的 `read_graph` /
  `search_nodes` / `open_nodes` 都带这个标注）；**这是服务器自报的，不是安全边界**，
  没声明就按有副作用处理
- 确认卡片显示服务器名 + 完整参数（`_describe_mcp`），只给 approve / reject，
  **不给 edit**——参数结构由服务器 schema 管，改错一个字段可能比拒绝更糟
- `graph/mcp.py` 加载时把 `mcp_server` 写进工具 `metadata`，权限层靠它生成卡片
- 只读子 agent 本来就不继承 MCP 工具，不受影响；其他子 agent 继承同一份
  `interrupt_on`（`apply_subagent_policies` 已经做了合并，见 `graph/subagent_policy.py`）

**③ 配置字段与重试分类**

- `config/mcp.py` 补了 stdio 的 `encoding` / `encoding_error_handler`（adapter
  支持、JSON 能表达）。`auth` / `httpx_client_factory` / `session_kwargs` 是
  Python 对象，JSON 表达不了，**故意不认**——需要 OAuth 得改代码
- `_retryable()` 现在不重试超时，也**不重试 4xx**（鉴权失败 / 路径写错重试没意义），
  只重试 5xx / 429 / 连接类错误
- `_load_one` 预算在第一次尝试前就耗尽时抛明确的 `TimeoutError`，不再依赖 `assert`

**验证步骤**

```bash
# 1. 有状态工具：连续调两次 mcp__demo__count，返回值必须递增
#    把 examples/mcp_stdio_server.py 配进 conf/mcp.json（见上面 stdio 那节），
#    重启后端，然后让 agent 连续调两次 count（或直接写脚本调 tool.ainvoke）
#    预期：1 → 2
#    （旧实现每次调用新建子进程，两次都会是 1）

# 2. 真实服务：14 个工具 / 3 个服务器（docs、reference、memory）
#    让 agent 调 mcp__memory__create_entities 建一个实体，再调 read_graph
#    预期：read_graph 能看到刚建的实体；ps 里 server-memory 的 PID 前后不变

# 3. manual 档：让 agent 调非只读的 MCP 工具
#    预期：SSE 的 __interrupt__ 里 action_requests[0].name 是
#    mcp__memory__create_entities，description 带服务器名和参数，
#    allowed_decisions 只有 approve / reject；command.resume 批准后工具执行

# 4. 停服务后检查残留
ps -axo pid,command | grep -E "server-memory|langgraph dev"
#    预期：没有输出
```

**已验证的事实**（2026-10-26 真实服务 + 本地 stdio 测试）

- 有状态 stdio 服务器：bump 1 → 2，read 2；会话跨调用保留 ✔
- 真实服务加载 14 个工具 / 3 个服务器（含 `npx` 的 memory）✔
- `mcp__memory__create_entities` 写入后，`mcp__memory__read_graph` 能看到；
  前后 `server-memory` 的 PID 不变（一条长会话）✔
- `manual` 档下 `mcp__memory__create_entities` 触发 HITL，卡片描述带服务器名和
  参数；approve 后 tool 消息正常返回 ✔
- `security`：`readOnlyHint=True` 的 docs 搜索 / memory 读取工具不进 `interrupt_on`；
  reference 的两个工具没有标注，按有副作用登记 ✔
- 停服务后没有 `server-memory` / `langgraph dev` 残留 ✔
- 专用 MCP 线程下，`asyncio.run(script)` 不再卡在 `_cancel_all_tasks` ✔

---

**已验证的事实**

- **框架支持运行期注入动态工具**，但本项目**没用**：`langchain/agents/factory.py`
  的 `DYNAMIC_TOOL_ERROR_TEMPLATE` 写着 "Option 2: Handle dynamic tools in
  middleware"——中间件在 `wrap_model_call` 里改 `request.tools`、在 `wrap_tool_call`
  里 `request.override(tool=...)` 执行。`langgraph/prebuilt/tool_node.py` 的注释也
  说得很清楚："Validation is deferred to _execute_tool_sync to allow interceptors
  to short-circuit requests for unregistered tools"。**代价**：多一个中间件 +
  两套钩子 + 名字覆盖语义，换来「改配置不用重启」。这个项目是学习项目，
  标准是「能看懂」，所以选了静态注册（`create_deep_agent(tools=[...])`）
- **静态注册之后，工具就是普通工具**：注册在框架的 ToolNode 里，模型调用时
  框架自己执行。`request.tools` 里有没有它、bind_tools 绑没绑上，都是框架的事
- **`ToolNode` 默认把工具异常往上抛**：默认的 `_handle_tool_errors` 是
  `_default_handle_tool_errors`，它只放过 `ToolInvocationError`，其余一律重抛。
  一次网络抖动就会让整个 run 变成 internal error（实测过：
  `anyio.BrokenResourceError`）。要兜住得自己把异常转成 `ToolException`
  （langchain_core 会把它变成 `status="error"` 的 ToolMessage）
- **`MultiServerMCPClient.get_tools()` 不能整体用**：它内部是
  `asyncio.gather(*tasks)`（**没有** `return_exceptions=True`），
  一个服务器失败整批都炸。要「一个挂掉不影响其他」就得逐个服务器调
  `get_tools(server_name=...)` 自己兜
- **adapter 的 `handle_tool_errors=True` 只管 MCP 的执行错误**
  （`CallToolResult.isError=True`），**传输层失败照样抛**——
  文档里写明了："Transport/session failures ... always raise regardless of
  this setting"。adapter 0.3.2 为此留了公开的 `tool_interceptors` 扩展点
  （handler 可以重复调用），兜传输层失败和调用期重试就该在这里做
- **MCP 工具只有异步实现**：`convert_mcp_tool_to_langchain_tool` 造的
  `StructuredTool` 只填了 `coroutine`，`func` 是 None。框架的同步执行路径
  （`tool.invoke()` / `graph.invoke()`）会抛 `NotImplementedError`。
  本项目没有同步调用场景，**不补 `func`**；Agent Server 全程异步，没问题
- **`response_format="content_and_artifact"` 要求工具返回二元组**：
  langchain_core 的 `run()` 和 `arun()` 都会检查 `isinstance(response, tuple)`，
  不是二元组直接抛 ValueError。adapter 的 coroutine 本来就返回二元组
- **工具名约定会影响 agent 的行为**（实测）：项目自带的
  `.agents/skills/ecosystem-primer/SKILL.md` 里写着 MCP 工具叫
  `mcp__docs-langchain__*`。名字对不上时，agent 以为 MCP 没接上，
  转而自己拿 `execute` 去 curl MCP 端点（能 work，但绕一大圈、多烧 token）。
  按 `mcp__{服务器}__{工具}` 命名，agent 直接就调了
- **失败兜住之后，agent 会重试并如实告诉用户**（实测）：MCP 服务器全挂时，
  工具调用返回 `status="error"` 的 ToolMessage，agent 重试了 6 次，最后回答
  「MCP 的 reference-langchain 工具现在完全不可用：每次调用都返回
  `ExceptionGroup: unhandled errors in a TaskGroup`」。**整轮对话没有崩**
- **图是在 langgraph dev 自己的事件循环里导入的**（实测）：后端日志里加载
  MCP 工具那行是 `thread_name=uvloop_1`。所以建图时同步加载 MCP 服务器
  **不能直接 `asyncio.run`**（会抛 "cannot be called from a running event loop"），
  得检测到有循环就换线程跑
- **stdio 传输每次工具调用都重新拉起子进程**：adapter 默认无状态，
  每次调用新建一个 MCP 会话。慢，但不用管进程生死
- **`asyncio.Lock` 不能随便用来给异步加载加锁**：它会把实例绑死在第一个用到它的
  事件循环上（`asyncio.mixins._LoopBoundMixin`），langgraph dev 的运行循环不一定
  只有一个，绑死了在别的事件循环里直接抛 `RuntimeError`。
  加载本身幂等的话，不加锁最坏只是多连一次服务器
- **FastMCP 是官方 `mcp` 包自带的**（`mcp.server.fastmcp`），不用另外装
  `fastmcp`（那是另一个 PyPI 包）。`examples/mcp_stdio_server.py` 就是这么写的，
  零新依赖。`mcp` 包是 `langchain-mcp-adapters` 的依赖，跟着装上了
- **adapter 自带的 `tool_name_prefix` 拼的是 `{服务器}_{工具}`**（单下划线），
  跟项目 skill 里写的 `mcp__docs-langchain__*` 对不上，所以前缀还是得自己加。
  改 `tool.name` 是安全的：`BaseTool.__setattr__` 在 `name` 被重新赋值时会
  清掉缓存的 `tool_call_schema`（langchain_core/tools/base.py 的
  `_TOOL_CALL_SCHEMA_FIELDS`）
- **可以原地改 adapter 的工具，不用重建 `StructuredTool`**：重建会把 adapter
  已经配好的 `handle_tool_error` 丢掉——那个 handler 负责让 MCP 自己报的错
  （`isError=True`）保留图片等内容块，不该被拍平成一句话。本项目只改 `name`
- **子 agent 默认继承 MCP 工具，但只读子 agent 不能继承**（实测 + 收紧）：
  deepagents `graph.py` 里 `raw_subagent_tools = spec.get("tools") if "tools" in spec else tools`，
  `conf/subagents.toml` 里的子 agent 没写 `tools` 就继承主 agent 的。
  实测 general-purpose 子 agent 调通了 `mcp__demo__echo`，返回 `echo: sub-agent-test`。
  **但声明了 `permissions` 的 `reviewer` 必须例外**：它的只读靠无 shell 的
  `FilesystemBackend` 保证，MCP 工具不经过那层——`apply_subagent_policies()`（`graph/subagent_policy.py`）
  会把这类子 agent 的 `tools` 置空。另外子 agent 自己写 `interrupt_on` 会**整体
  替换**父级的（`fixer` 因此丢了 `execute` 的确认），这个函数也做了合并
- **调用期失败由 `tool_interceptors` 兜底**（实测）：拦截器重试一次后返回
  `CallToolResult(isError=True)`，adapter 转成 `status="error"` 的 ToolMessage。
  实测把加载成功的 stdio 脚本删掉再调工具，`ainvoke` 返回的是
  `ToolMessage(status="error")`，内容里有工具名、服务器名和根因（`McpError: Connection closed`），
  整轮 run 不会崩。**超时不重试**（`httpx.TimeoutException` / `TimeoutError`
  直接失败）：时间预算已经烧掉了，再等一次只会更慢
- **stdio 传输端到端跑通**（实测）：`conf/mcp.json` 里配一个 stdio 服务器
  （`command` + `args` 指到 `examples/mcp_stdio_server.py`），重启后端后
  agent 调 `mcp__demo__echo` 返回 `echo: hello-stdio`。http 和 stdio 是两条
  不同的路径（一个走 streamable-http，一个拉起子进程走 stdin/stdout），
  http 通了不代表 stdio 通了
- **早先那版的「限时」是假的**（实测后改的）：当时只在两次重试之间看时间戳，
  一个挂死的服务器（`command` 指到一个 `time.sleep(999)` 的脚本）照样能把
  加载拖住。现在用 `asyncio.wait_for` 真的掐断——挂死服务器实测被 12 秒
  **总预算**掐掉、只少它自己的工具，其余照常。**超时不再重试**：
  早先超时也进重试循环，1 秒预算实测跑出 3.31 秒（3 次尝试）
- **anyio 的 TaskGroup 会把真实异常包进 `ExceptionGroup`**：直接打印只看得到
  「unhandled errors in a TaskGroup (1 sub-exception)」，看不出是网络问题、
  超时还是 401。要一层层剥到最里层，日志里才看得到
  `ConnectError: All connection attempts failed`
- **pydantic 的宽松模式会悄悄改类型**：`timeout: true` → 1.0（= 1 秒超时！）、
  `timeout: "8"` → 8.0。两种都不是用户想写的意思，得在 `mode="before"` 拦下来
- **服务器并行加载，总耗时 ≈ 单个服务器的预算**（不是各预算之和），
  所以「配了十个服务器九个全挂」也不会把启动拖过 launcher 的 60 秒就绪超时。
  注意 12 秒是**含重试的总预算**，不是每次尝试的预算
- **配置校验要逐个服务器做**（实测踩到）：一把梭抛错会让**整个 MCP 都没了**——
  连能用的那几个服务器也一起废掉，界面上完全看不出来。真实配置里带
  `description` 字段（Claude Desktop / VS Code 那种格式常见）就能触发。
  逐个服务器校验，写错的只跳它自己；`description` 也认了（认了但忽略）
- **npx 起的 MCP 服务器也能用**（实测）：`npx -y @modelcontextprotocol/server-memory`
  这种首次要现下载包的，第一次加载会慢一点（在 12 秒预算内没超），之后走缓存很快。
  实测 agent 调通了 `mcp__memory__create_entities` / `mcp__memory__create_relations`。
  **冷缓存 + 慢网络仍可能超过 12 秒预算**——那台服务器就等下次重启，这是有意的取舍
- **`conf/mcp.json` 不入库**：仓库只提供 `conf/mcp.example.json`
  （两个只读公网服务器）。它是机器相关的；更重要的是**配 MCP 等于引入一段启动时
  执行的第三方代码**（stdio 的 `command` 在建图时直接拉起），服务器给的工具有
  副作用、工具描述会进模型上下文。`.gitignore` 和 `.dockerignore` 都已排除它

---

### 3.14 工作空间按任务生效 + 系统目录选择框

**关键取舍**

**一、选目录靠系统弹窗，不靠后端列目录**

浏览器的目录选择 API（File System Access API 的 `showDirectoryPicker()`、
`<input webkitdirectory>`）**故意不暴露绝对路径**——只给目录名 / 相对路径，
这是浏览器的安全设计，绕不过去。而工作空间要的恰恰是绝对路径。

于是有两条路：

- 后端列目录（`GET /directories?path=...`）：前端点着走，后端返回绝对路径。
  **代价是后端把文件系统目录树开放成一个 HTTP 接口**，得配白名单、403 语义、
  一堆安全说明。
- **后端弹系统原生窗口**（现在选的）：`POST /workspaces/pick` → 后端起
  `osascript -e 'choose folder'` / `zenity --file-selection --directory` /
  PowerShell 的 `FolderBrowserDialog` → 用户在系统窗口里选 → 拿到绝对路径。

后端跑在用户自己机器上，弹窗就弹在用户眼前，绝对路径也是真的。后端不需要
「知道有哪些目录」，用户也不需要手打路径。

同一时刻只允许一个弹窗：弹窗占着默认 executor 线程最多 600 秒，和文件工具 /
记忆读写共用一个池，并发请求会弹多个窗口并耗尽线程池。重复请求返回 409。

**二、根目录做成运行期属性，不是建图时常量**

框架把 backend 的根目录存在 `self.cwd` 里，所有路径解析都从它出发
（`FilesystemBackend._resolve_path`、glob/grep 的搜索根、
`LocalShellBackend.execute` 的 cwd）。所以只要改这一个属性，全对。

做法是把它做成 property（`graph/backend.py` 的 `_WorkspaceCwdMixin`）：取值时读当前
运行的工作空间——`before_agent` 从 `runtime.context.workspace` 解析并校验，
工具热路径 `current_workspace_paths()` 读平台镜像进 `configurable` 的那一份。
为什么不是「运行期换 backend 实例」：

- backend 实例在建图时就注册进框架的工具里了，运行期换不了
- 同一时刻可能有多个对话在跑（不同 thread、不同工作空间）。property 背后是
  contextvar，天然按运行隔离；改共享实例的属性则会串目录

**三、工作空间不合法就失败，不静默退回默认目录**

前端选了 `/a/b`，这个目录后来被删了——这时候 agent 的写操作落哪儿？

- 退回默认工作空间：等于把代码写到用户**没选过**的目录里，比报错危险得多
- 报 WorkspaceError：这一轮直接失败，错误信息「工作空间不存在：/a/b」

选后者。中间件在**每轮开跑前**（`WorkspaceMiddleware.before_agent`）都重新
校验一次（`_resolved_cache` 只是给热路径读的，不能拿它当"校验过就不用再校验"），
不用等 agent 写文件时才炸。运行中途目录被删不会每次工具调用都重新 stat。

**四、没选工作空间 = 用后端默认工作空间**

不是「拒绝一切文件操作」。原生跑法（`cd /path/to/project && uv run scode`）
里用户根本没有前端可选，后端自己的工作空间就是那个项目目录，拒绝等于什么都
干不了。前端按钮上的提示也是这么写的（「未选择工作空间，Agent 将使用后端
默认目录」）。

**五、文件工具同时认「虚拟路径」和「绝对路径」**

框架的 `virtual_mode` 语义：`/foo` → `<工作空间>/foo`，**绝对路径也按虚拟路径
处理**。但系统提示词里写了工作空间的绝对路径之后，模型有时会直接拿那个绝对
路径去调 `write_file`——框架会把它当虚拟路径，于是文件落到
`<工作空间>/Users/me/proj/src/x.py` 这种地方，**还不报错**（实测踩到：模型
调 `write_file("/private/var/.../hello.txt")`，文件跑到了工作空间里的
`private/var/.../` 嵌套目录）。

所以 `_WorkspaceCwdMixin._resolve_path()` 先把「以工作空间绝对路径开头」的写法剥掉
前缀，两种写法指向同一个文件。剥不掉的（工作空间之外的绝对路径）交回框架按
虚拟路径处理——它出不去工作空间，只是落到工作空间内的同名子目录里。

**六、文件系统操作必须走线程（blockbuster）**

`langgraph dev` 装了 **blockbuster**：事件循环里直接调同步 FS（`os.readlink` /
`os.stat`）会抛 `BlockingError`，整个 run 挂掉。踩过一次，报错点还比较隐蔽：

```
Blocking call to os.readlink
During task with name 'WorkspaceMiddleware.before_agent'
```

所以：

- 解析路径（`resolve()` 展开软链、`exists()` / `is_dir()` 校验）→ 中间件的
  `abefore_agent` 里 `await asyncio.to_thread(...)`
- **热路径**（backend 取根目录）不能读文件系统 → 解析结果缓存在
  `graph/workspace.py` 的 `_resolved_cache` 里；**每轮开跑前重新校验一次并
  刷新缓存**，运行中的模型调用 / 工具调用只读缓存。HITL 恢复不经过
  `before_agent`，`awrap_model_call` 在缓存未命中时会补一次线程解析

框架自己的 backend 也没这个问题：`BackendProtocol` 的异步方法全是
`asyncio.to_thread(self.<同步方法>, ...)`，FS 调用都发生在工作线程里。

**七、任务参数跟 thread 走（前端）**

`taskStore` 只在内存里，刷新页面就丢。前端发消息时把 `workspace` / `permissions`
一并写进 thread 的 `metadata`（`PATCH /threads/{id}` 是合并语义），
`loadThreads` / `selectThread` 时回填；审批卡片挂着时两个选择器禁用——恢复请求
会原样带回这两个值，否则会出现「批准的是 A 目录的命令，却在 B 目录执行」。

**八、工作空间自己的绝对路径不能被路由吃掉**

路由按虚拟前缀匹配。工作空间在 `/tmp/...` 下时（Linux 的 `mktemp -d` 默认就在那儿），
模型传的宿主绝对路径 `/tmp/ws/x` 如果被路由当成虚拟路径，就会落进虚拟 FS——
不落盘、还报成功。所以虚拟路由只用磁盘上不存在的名字（`/user-memory/`、
`/user-skills/`），并且 `_resolve_path()` 会把「以工作空间绝对路径开头」的 key 剥成
相对路径再交给 default backend，见 §3.7。

**九、记忆文件不自动创建**

记忆文件是**可选的**：不存在就当没记忆，**启动和开跑都不会凭空创建**
（不然用户选中一个项目就会多出一个文件，还会进 git status）。记忆块
（`memory.py` 的 `_MEMORY_TEMPLATE`）里写明文件可选、告诉模型不存在时先用
`write_file` 创建、之后再 `edit_file`。第一次写记忆是 agent 的主动行为，不是框架的副作用。

**补充（2026-10-26，review 修复后）**

- 每轮开跑前重新校验：解析成功 → 删除目录 → 下一轮 `before_agent` 抛
  `WorkspaceError`（缓存被刷新），不再沿用旧缓存路径 ✔
- 同一 thread 换工作空间：`WorkspaceMemoryMiddleware` 会重读新目录的
  `AGENTS.md`；同一工作空间内仍只读一次 ✔
- HITL 恢复不经过 `before_agent`：`awrap_model_call` 在缓存未命中时补一次
  线程解析，避免 `Path.resolve()` 在事件循环里撞 blockbuster ✔
- 工作空间在 `/tmp` 下时，宿主绝对路径不会被路由吞掉：没有 `/tmp/` 路由可吃，
  `_resolve_path()` 剥掉工作空间前缀后交给 default backend，文件真的落盘 ✔
- 普通跑一轮不会创建 `AGENTS.md`；模型自己调 `write_file` 写记忆时才创建 ✔
- 2026-10-26 对真实服务（MiniMax 真模型）实测：`/tmp/scode-real-a` → 记忆读入
  A；同一 thread 切到 `/tmp/scode-real-b` → `memory_contents` 换成 B；
  空目录 C 跑完不出现 `AGENTS.md`；删掉 A 后新开一轮 → SSE `error`
  事件带「工作空间不存在：/private/tmp/scode-real-a」✔
- **平台只透传内置异常的 message**：`langgraph_api/serde.py` 的 `_orjson_default`
  只对 `ValueError` / `TypeError` / `RuntimeError` 等内置类型返回 `str(exc)`，
  其余一律 `"An internal error occurred"`。所以 `WorkspaceError` **必须继承
  `ValueError`**——继承裸 `Exception` 的话真实服务上只看到一句内部错误，带不出
  具体路径（`graph/backend.py` 里那个 `except ValueError` 也因此收窄，避免
  把 WorkspaceError 当成「路径不在工作空间下」吞掉）✔
- 记忆块用本项目自己的中文模板：里面写明「文件可选、不会自动创建、
  第一次用 `write_file`、之后用 `edit_file`、每个工作空间一份、一次会话读一次」。
  不再出现框架的英文 `(No memory loaded)` ✔
- 记忆文件超 `MEMORY_MAX_CHARS`（8000 字）时保留头尾、中间省略并插一行说明；
  磁盘上的文件不动 ✔（实测：20 万字符的记忆文件 → 系统提示词 9212 字符）
- **作用域判定改成「按工作空间根匹配」**（因为 `AGENTS.md` 这个名字太通用，
  按 basename 判会把 `docs/AGENTS.md` 也当成记忆）。离线实测的判定矩阵：

  | 模型传的路径 | 作用域 |
  |---|---|
  | `/AGENTS.md` | 项目级 ✔ |
  | `/user-memory/AGENTS.md` | 用户级 ✔ |
  | `<工作空间>/AGENTS.md`（软链形态 / 真实形态） | 项目级 ✔ |
  | `~/.scode/AGENTS.md` | 用户级 ✔ |
  | `<工作空间>/docs/AGENTS.md` | **不是记忆** ✔ |
  | `<工作空间>/src/main.py` | 不是记忆 ✔ |

  拿不到工作空间时走保守兜底（basename 是 `AGENTS.md` 就当记忆）——
  宁可多拦，也不能让记忆写入绕过人工确认。

---

**已验证的事实**

- **`context.workspace` 真的决定文件落点**：`write_file("/hello.txt")`
  落在该目录；`execute` 的 `pwd` 也是该目录 ✔
- **`AGENTS.md` 跟着工作空间走，但不会被中间件自动创建**：agent 真的保存记忆时
  才在对应目录里出现 ✔（每个项目一份记忆——不同项目的约定不该混在一起；
  ⚠️ 工作空间正好是项目根时，那份 `AGENTS.md` 通常本来就在，是项目自己的说明文件）
- **不传 workspace → 落在 `Path.cwd()`**（后端默认工作空间）✔
- **传了不存在的目录**：不会静默换到默认目录。`execute` 返回
  `Error executing command (WorkspaceError): 工作空间不存在：/definitely/not/here`
  ——注意这个措辞来自框架：`LocalShellBackend.execute` 有个宽泛的
  `except Exception`，把异常转成了命令错误输出（退出码 1）而不是抛出去 ✔
- **中间件在开跑前就拦住坏工作空间**：不用等 agent 真的写文件才炸 ✔
- **系统提示词里带上了工作空间绝对路径**（`WorkspaceMiddleware` 追加一段）✔
- **`POST /workspaces/pick` 三条分支都对**：选中了 / 取消了 / 弹不出来（503）✔
- **macOS 上 `osascript` 真的弹出了系统目录选择框**（阻塞到被信号杀掉，
  后端日志里能看到 `POST /workspaces/pick 503 60032ms`）✔
- **blockbuster 会拦事件循环里的同步 FS 调用**：报
  `BlockingError: Blocking call to os.readlink`（`Path.resolve()` 展开软链时），
  报错行是 `During task with name 'WorkspaceMiddleware.before_agent'`。
  **凡是路径解析、stat、建文件，都得 `asyncio.to_thread`** ✔
- **GET 打 POST-only 的自定义路由会拿到 404 而不是 405**：langgraph 的兜底
  Mount（`Mount("")`）会把"路径匹配但方法不匹配"吃掉。排查自定义端点时别被
  404 误导，先确认方法对不对 ✔
- **`POSIX path of` 转出来的目录路径带结尾斜杠**（"/private/tmp/"），
  后端统一去掉了（根目录除外）✔
- **模型把绝对路径传给文件工具时，文件会落到 `<工作空间>/<绝对路径>` 的嵌套
  目录里**（框架 `virtual_mode` 的语义，绝对路径也按虚拟路径处理），而且
  **不报错**。实测模型调 `write_file("/private/var/.../hello.txt")`，文件跑到了
  工作空间里的 `private/var/.../`。现在 `_resolve_path()` 会先剥掉工作空间
  前缀，两种写法指向同一个文件 ✔

### 3.15 skill

**是什么**：skill 是**按需加载的说明书**——agent 平时只看到 skill 的名字和
一句话描述，判定相关了才去读 `SKILL.md` 全文（渐进式披露）。用户也可以在前端斜杠菜单里
勾选，勾中的全文直接钉进对话上下文，不用等 agent 自己决定。

两个作用域：**全局** `~/.scode/.agents/skills/`（跟着用户走，跨所有工作空间共用）和
**项目级** `<工作空间>/.agents/skills/`（跟着项目走）。目录名是 `.agents` 不是 `.skills`。

**已验证的事实**

**两个作用域的发现**

- 全局（`$SCODE_HOME/.agents/skills/`）与项目级（`<工作空间>/.agents/skills/`）
  都被发现，描述都进了系统提示词的 skill 列表 ✔
- **同名时项目级覆盖全局**（框架按源顺序读，后面的覆盖前面的）✔
- **全局 skill 跨工作空间可见**，项目级 skill 跟着工作空间换 ✔
- 换工作空间会**重读** skill 列表（新 skill 出现、旧 skill 消失、全局 skill 保留）✔
- 工作空间里没有 `.agents/` 时，**提示词里不出现 `path_not_found` 警告** ✔
  （框架自己打的日志 warning 仍在，见已知缺口）

**skill 块的位置**

- 系统提示词里**只有一块** skill 列表（我们的中间件顶掉了框架自带那份，没有两块）✔
- **顶掉靠 `.name` 报成框架自带那一份的公开别名**（`SkillsMiddleware.__name__`）——
  **从框架那里问出来，不写死字面量**：框架升级改了公开别名，写死的字符串就对不上 →
  静默变成两份 skill 中间件同时跑 ✔
- **skill 块排在记忆块之后**——⚠️ 真实块序（2026-11-23 在真实图上抓
  `ChatAnthropic.invoke` 的入参拿到）：
  `作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 长期记忆 → 技能库`。
  机制：**不给 `create_deep_agent(skills=...)` 并不能躲开 core 槽位**——deepagents
  0.7.28 的 `_passed_skills_sources` 会从我们传进去的中间件里认出
  `SkillsMiddleware`（`isinstance` + `.name` 都对得上），**自己推断出 `skills`**，
  在 core 栈的 skills 槽位放一份框架自带的 `SkillsMiddleware`；我们那份按 `.name`
  原地替换掉它，而自定义中间件整块是**插在那个槽位上**的——替换完的 skill
  中间件被推到自定义块的末尾。
  **代价**：记忆块不再是最后一块，技能块落在 prompt-caching 断点之外，每轮不进缓存
  （断点本身仍然落在记忆块上，MemoryMiddleware 往它当时看到的最后一块加
  `cache_control`）。
  **为什么维持现状**：要让 skill 块回到记忆块前面，只能让它不进 core 槽位——那要改
  `.name`；而 `_passed_skills_sources` 正是靠 `.name == "SkillsMiddleware"` 认出它、
  并把 skill 源传给 general-purpose 子 agent 的。改了 `.name`，子 agent 就失去 skill。
  取舍留到专门改这块时再定。

**pin（勾选的 skill 钉进上下文）**

- 勾选的项目级 skill，正文作为一条 `HumanMessage` 进对话历史 ✔
- 勾选的全局 skill 同样能钉 ✔（路径是虚拟的 `/user-skills/<name>/SKILL.md`）
- **没勾选的不会进** ✔
- **第二轮不重复 pin**：同一个 thread 里正文只出现 1 次 ✔
  框架的 `pinned_skills` reducer 是**累加**，消费时用 `Overwrite([])` 清空；
  本项目只在**重读**时写它，而重读只有三种情况：首次运行、换选择、换工作空间。
  所以「同一工作空间 + 同一选择」不会重复 pin ✔——但**换工作空间（选择没变）
  也会重新 pin 一遍**。
  pin 的消息会进对话历史、之后每轮都跟着重发，每轮都 pin 会把上下文撑爆
- **取消勾选不会把已钉进去的内容拿掉**（框架语义是追加，见已知缺口）

**agent 自主读取（渐进式披露）**

- `read_file("/user-skills/<name>/SKILL.md")` → 读到全局 skill 全文 ✔
- `read_file("/.agents/skills/<name>/SKILL.md")` → 读到项目级 skill 全文 ✔
- 读不存在的 → 报错（`Error: File '.../SKILL.md' not found`），不静默 ✔

**接口**

- `GET /admin/skills?workspace=<绝对路径>` → `{workspace, skills:[{name, description, scope, source, path}]}` ✔
  - `workspace` 可以不给 → 用后端默认工作空间
  - `scope` 是 `user`（全局）/ `project`（项目级）
  - `path` 是**虚拟路径**（`/user-skills/...` 或 `/.agents/skills/...`），不是宿主绝对路径
  - 工作空间不合法 → 400
  - ⚠️ **backend 的构造必须走 `asyncio.to_thread`**：`FilesystemBackend.__init__` 里有
    `Path(root_dir).resolve()`，在事件循环里直接调会被 blockbuster 拦下来
    （`BlockingError: Blocking call to os.readlink`），整个请求 500

**前端（真实浏览器实测）**

- 输入框敲 `/` → 菜单里**混排**命令和 skill ✔
- skill 行标了作用域（**全局** / **项目**）✔
- 勾选后输入框上方出现 chip（带 × 删除），**输入框清空、菜单关闭** ✔
- 已勾选的 skill 在菜单里标「已选」✔
- **支持多选**：连着勾两个，chip 并排显示 ✔
- **键盘可用**：↑↓ 移动高亮、回车选中、Esc 关闭 ✔
- 勾选 skill **不发送消息**（skill 不是命令）✔
- **勾选的 skill 真的随请求发给了后端**：thread 的 `metadata.skills` 是
  `["hello-global", "hello-project"]` ✔
- **对话历史里两个 skill 的全文都在**，模型明确回复「已按两个 skill 的指示执行」✔

---

### 3.16 重复调用拦截

**是什么**：一个中间件（`graph/repeated_calls.py`）——同一个 tool 用同一组参数连续失败
到阈值就不再执行，返回一条错误消息告诉模型「换个思路」。

**要解决什么**：模型调 `edit_file` 对不上字符串，调了 8 次，每次参数一模一样，每次都失败。
它不是在推进，是在原地转圈——每一轮都烧掉一次真实的工具执行和一次模型往返。

**原本没有任何机制管这件事**（逐条查过）：

| 层次 | 有什么 | 对「重复调用」的效果 |
|---|---|---|
| LangGraph | `recursion_limit`（默认 10007） | 只管**总步数**，管不了重复 |
| deepagents | 压缩中间件 | 管上下文长度，不管重复 |
| deepagents 内建提示词 | 「If something fails repeatedly, stop and analyze *why*」 | **本项目用不上**——内建提示词 0.7.0 就废弃了，`config/prompts.py` 自己写全了系统提示词，这句没被继承到 |

**判定：签名 + 连续性**

签名 = tool 名 + 参数的稳定序列化（`json.dumps(args, sort_keys=True)`）。`sort_keys=True`
必须有——否则 `{"a":1,"b":2}` 和 `{"b":2,"a":1}` 是两次不同的调用，模型改一下参数顺序就绕过去了。

**只数「紧邻的」同签名失败**：失败之后换个参数再试是正常的（模型换了思路），不该连坐。
中间夹了别的调用、或遇到一次成功，计数就清零。

**失败怎么判定**：`ToolMessage.status == "error"`。框架统一用这个标记表示失败——

- 工具抛异常 → deepagents 在**工具边界**把它转成 `status="error"` 的 ToolMessage
  （`deepagents/middleware/filesystem.py`，注释写明 "never let them escape"），异常不穿透
- **参数校验错误**也是这个状态（工具压根没跑，但消息已经是 error）

两种形态统一处理。但有两条例外：

- **HITL 拒绝**也产生 `status="error"`（`human_in_the_loop.py` 的 `_answer_message`）——
  那是**用户的决策**不是模型重试，按 content 前缀排除
- **本中间件自己发的拦截消息**也是 error——不排除的话它会把自己算成失败，计数滚雪球
  （实测：拦一次之后每次都拦，提示里的次数一直涨）。排除后次数稳定

**`execute` 的命令失败（exit code ≠ 0）返回 `status="success"`**，所以 `pytest` 跑不过
不会被拦——那不是工具失败，是命令的退出码。被拦的是「工具本身用不了」：路径不存在、
`edit_file` 对不上字符串、权限拒绝。

**计数从消息历史来，不是 state**

扫 `request.state["messages"]`，不维护自己的计数器。两条理由：

1. **工具结果在执行之后才写回 state**（实测：`wrap_tool_call` 里看到的 messages 只到当前
   这条 AI 消息，上一次迭代的工具结果已经在里面了）——「上一次失败」看得见，够判连续失败
2. **不需要额外 state 字段**。自己维护计数器就得处理「什么时候清零」，而「连续性」的
   语义（中间夹了别的调用就清零）从消息历史扫更准

时序上唯一的例外：**同一批并行发出的 tool call 互相看不到对方的结果**——这是对的，
并行不是重试。

**消息历史会被压缩**：对话长了被 `SummarizationMiddleware` 压缩，老消息被摘要替换，
「连续失败」的证据就没了——判定会漏。可接受：压缩说明上下文已经很长了，模型自己都记不清
前面失败了什么，这时候拦住它意义不大。宁可漏判不可误判。

**关键取舍**

- **拦下后返回消息，而不是抛异常**：抛异常会中断整轮运行——但模型可能只需要换个参数就能过。
  返回一条错误消息让它自己调整更温和
- **阈值 3（允许试 2 次）**：参数写错一两次很正常，第 3 次还没成功基本可以断定它在原地转圈
- **跟 HITL 的相对顺序有讲究，但恰好是对的**：deepagents 把 `HumanInTheLoopMiddleware` 放在
  core 栈，自定义 middleware 在它之后；按 langchain 的「先定义 = 最外层」，**HITL 在外层**
  ——HITL 拒绝发生在本中间件**之前**，所以本中间件能看到那条拒绝消息（然后排除它）
- **`isolated` 子 agent 不继承**：子 agent 是独立 `create_agent()` 建的图，父级的
  `middleware=` 不会传下去（`PermissionLevelMiddleware` 由 `apply_subagent_policies()` 显式补上）。
  `mode="fork"` 是例外——它继承父级全部 middleware（见 §3.10），所以会带上这个拦截器；
  当前 `conf/subagents.toml` 没有启用 fork。主 agent 的重复调用是主要问题，子 agent 先不管
- **提示词也补了一条**：deepagents 内建提示词里那句「失败别重试」本项目没继承到，
  `config/prompts.py` 补了一条对应的中文。它是软引导，中间件才是硬约束

**验证**

`/tmp/scode_repeated_test.py`：单元层测 `call_signature` / `consecutive_failures` 的判定，
端到端用 **deepagents 真实的 `FilesystemMiddleware` 工具**跑（不是 langchain 的 `@tool`——
后者失败时抛异常不返回 error ToolMessage，形态不一样，拿它测会得出错误结论）。

| 场景 | 结果 |
|---|---|
| 连续 2 次同签名失败 | 判定为 2 ✔ |
| 中间换了别的 tool | 不连续（0）✔ |
| 成功过 | 清零（0）✔ |
| HITL 拒绝 | 不计入（0）✔ |
| 参数顺序不同但内容相同 | 算连续（2）✔ |
| 找不到对应参数 | 0（宁可漏判不可误判）✔ |
| `threshold=1` | 构造时抛 ValueError ✔ |
| **端到端：4 次同样失败调用** | **工具只真跑了 2 次，第 3、4 次被拦** ✔ |
| 端到端：换参数 | 无拦截 ✔ |
| 端到端：阈值 2 | 第 2 次就拦 ✔ |
| 端到端：成功的重复调用 | 无拦截 ✔ |
| 拦截消息里的次数 | 稳定在 3，不滚雪球 ✔ |

另外用**项目真实的 backend** 复验了一遍：前 2 次真失败（`Error: File '/a.py' not found`），
第 3、4 次返回拦截消息，工具不再执行。

- `uv run langgraph validate --config stupid_code/langgraph.json` → `1 graph found`
- `uv run python -c "import stupid_code.graph.agent"` → 图建起来（`CompiledStateGraph`）
- 全仓零未使用 import

**踩过的坑（留给下一个人）**

- **框架只注入它认识的关键字**：`before_agent` / `wrap_tool_call` 的参数是按签名注入的，
  `config` 只有在注解是 `RunnableConfig` / `RunnableConfig | None` 时才注入——注解写 `Any`
  会被静默跳过，然后报「missing 1 required positional argument」
- **同步异步两个钩子都要实现**：只实现 `wrap_tool_call` 在异步路径下会抛
  `NotImplementedError`（框架明确要求两个都实现）
- **`wrap_tool_call` 不生成图节点**：`get_graph().nodes` 里看不到它——它在 `tools` 节点内部
  生效。想确认它挂上了，要么看源码，要么跑一次真实调用看是否触发

### 3.17 任务参数（`context_schema`）

**涉及的文件**

| 位置 | 内容 |
|---|---|
| `graph/run_context.py` | `RunContext`（dataclass）+ `run_context_of(runtime)`（归一 context；子 agent 拿到的也是同一个实例，dict 分支只是兜底） |
| `graph/agent.py` | `create_deep_agent(..., context_schema=RunContext)` |
| `web/src/api/run.ts` | 普通运行 / HITL 恢复两处 payload 走 `context` |
| `graph/workspace.py` | 工作空间从 `runtime.context` 读；校验、缓存兜底都不依赖 `config` 参数 |
| `graph/permissions.py` | 权限档位从 `runtime.context.permissions` 读（`permission_level()` 接收原始字符串） |
| skill 勾选从 `runtime.context.skills` 读 | `graph/skills.py` |
| 记忆中间件的工作空间从 `runtime.context` 读 | `graph/memory.py` |
| 模型切换读 `request.runtime.context.model`；摘要仍走 `configurable` 镜像 | `graph/model_switch.py` |

**关键取舍**

- **工具热路径仍读 `configurable`**：`current_workspace_paths()` 没有 Runtime 参数，
  而 Agent Server 会把 run 的 `context` 复制进 `configurable`（`langgraph_api/models/run.py`）。
  这份镜像让 backend 的 `cwd`、路径前缀剥离、HITL 的危险模式判定都能继续工作。
  要彻底去掉镜像依赖，需要再加一层 ContextVar。
- **摘要模型也走镜像**：`CompactionMiddleware` 的 summarizer 拿不到 Runtime，
  继续用 `selected_model_spec()` 从 `configurable` 取——平台镜像里有同一个值。
- **用 dataclass，不用 pydantic**：平台只按 JSON Schema 过滤 key，不校验值；
  `_coerce_context` 会把 dict 构造成 dataclass。字段类型由各模块自己兜底
  （`isinstance` 检查），跟迁移前一致。
- **schema 要列全**：context 里未声明的 key 会被平台丢掉，连镜像进 `configurable`
  的对应值也会被移除。新增任务参数时必须同步改 `RunContext`。
- **`context` 和 `config.configurable` 不能同时非空**：同一请求两者并存会 400。
  `thread_id` 不在 context 里，仍由平台放在 `configurable` / URL 中。

**请求进入 Agent Server 后发生了什么**

这条链路解释了「为什么调用方不能同时传 `configurable` 和 `context`，但运行时两个都有」：

1. **取调用方输入**：`config = payload.get("config") or {}`，
   `context = payload.get("context") or {}`，
   `configurable = config.setdefault("configurable", {})`。
2. **校验**：`configurable` 和 `context` **都非空**就返回 400
   （`Cannot specify both configurable and context...`）。这一步只看调用方传的
   内容，平台自己的 key 还没写进去。
3. **内部统一**（`langgraph_api/models/run.py`）：
   - 只传 `context` → `configurable = context.copy()`，
     `config["configurable"] = configurable`，并标记 `__context_provided__`；
   - 只传 `configurable` → 沿用调用方的；
   - 都没传 → 建一个空 `configurable`。
4. **平台追加内部键**：`thread_id`（来自 URL）、鉴权用户、`run_id`、请求 id、
   checkpoint 坐标等都会写进 `configurable`。这些内部键不会触发第 2 步的 400，
   因为校验已经过了。
5. **执行前处理**（`langgraph_api/stream.py`）：worker 摘掉 `__context_provided__`，
   按 `context_schema` 过滤 `context`；如果调用方传的是 `context`，被过滤掉的
   key 也会从镜像的 `configurable` 里删掉。
6. **调图**：`graph.astream(input, config, context=context)`。所以图运行时
   `config["configurable"]` 和 `Runtime.context` **同时存在**——前者是平台配置 +
   镜像值，后者是 `RunContext` 实例。

**验证（2026-10-28 对真实服务）**

| 验证项 | 结果 |
|---|---|
| `GET /assistants/{id}/schemas` | 返回 `context_schema`，含 workspace / permissions / model / skills 四个属性 ✔ |
| `context.workspace=/tmp/scode-ctx-ws` + 让 agent `read_file hello.txt` | 读到 `hello-from-workspace` ✔ |
| `context.permissions=manual` + 让 agent `execute echo hi` | `__interrupt__` 出现，`action_requests` 里的工作目录是 `/private/tmp/scode-ctx-ws` ✔ |
| 用 `context` 恢复并 approve | `echo hi` 真的执行，模型收到 `hi` ✔ |
| `context.skills=["ctx-check"]` | 线程状态里出现该 `SKILL.md` 的固定标记 ✔ |
| 同一请求带 `context` + `config.configurable` | `400 Cannot specify both configurable and context...` ✔ |
| 单测：`run_context_of` 的 dict fallback、`selected_skills` 去重、`raw_workspace_of`、`permission_level`、`_select_model` | 全部通过 ✔ |

`uv run langgraph validate --config stupid_code/langgraph.json` → `1 graph found`；
`uv run python -c "import stupid_code.graph.agent"` → 图建起来；
`pnpm build`（web）→ 通过；`git diff --check` → 无问题。

**已验证的事实 / 踩坑**

- **`GET /assistants/{id}` 里的 `context_schema` 是 `null` 不代表图没声明**：
  那个字段是 assistant 自己的静态 context；图的 schema 要看
  `GET /assistants/{id}/schemas`（`langgraph_api/api/assistants.py` 的 `get_schemas`）。
- **平台会镜像 context → configurable**：run 创建时 `configurable = context.copy()`
  （`models/run.py`）。旧读取路径能继续工作，但这是内部兼容逻辑；新代码优先
  `runtime.context`。
- **子 agent 里的 `runtime.context` 是父 agent 的同一个实例**：子图自己没有
  `context_schema`，但 langgraph 会把父 runtime 合并进来
  （`Runtime.merge` 里 `other.context or self.context`，子图自己没值就回落到
  父的）——实测 isolated 和 fork 两种子 agent 都拿到同一个 `RunContext` 实例。
  `run_context_of()` 的 dict 分支是兜底，不是常态。
- **恢复不经过 `before_agent`**：`WorkspaceMiddleware.wrap_model_call` /
  `awrap_model_call` 仍要从 `request.runtime` 读 context，补一次缓存兜底。

### 3.18 思考（reasoning）与流式事件档位

**是什么**：两件事，都跟「在网页上看到 agent 干活的过程」有关。

1. **模型思考**：按模型配一个「思考预算」，请求带上 anthropic 协议的 `thinking` 参数，
   模型就会在回答前先想一遍，把思考内容作为 `thinking` 块返回。前端把它渲染成
   「思考过程」折叠块。
2. **流式档位**：run 的 `stream_mode` 从只订阅 `updates` 改成同时订阅 `messages`，
   于是正文和思考是**逐块**流出来的，不再是「节点跑完一次性出现」。

**配置**

```toml
# conf/config.toml
[models.thinking]
# 键是 "供应商名:模型名"。值有两种写法：
#   "供应商名:模型名" = 1024                                  # 只给思考预算
#   "供应商名:模型名" = { budget = 1024, max_tokens = 16384 }  # 预算 + 输出上限
"minimax:MiniMax-M3" = 1024

[models.providers.minimax.extra_body]
# 供应商私有的请求体字段，原样透传进请求 body
interleaved_thinking = true
```

代码位置：`config/model.py` 的 `_thinking_config()` / `_apply_thinking()` / `_extra_body()`，
都在 `build_model_by_spec()` 里生效。思考预算、输出上限和 extra_body 都进了模型缓存键，
改配置不用重启后端（运行期切模型那条路径每次都重读 config.toml，见 §3.10）。

**输出上限为什么要单独配**

anthropic 协议下 `max_tokens` 是「**思考 + 正文**共用」的一份额度：思考花掉多少，
正文就少多少。合成一档时模型很容易思考到把额度用光，响应以
`stop_reason=max_tokens` 收尾——正文一个字没有，工具调用也没有。

而 agent 循环的终止条件是「模型这一轮没有工具调用」：这一轮被截断，循环就没有
下一步，**整轮运行就在这里结束**。界面上表现为「思考块还在长，然后突然就结束了」。

只给预算时，输出上限按 `max(预算 + 8192, 4096)` 算——思考之外至少给正文留够位置。

**关键取舍**

- **预算按模型配，不按供应商**。`[models.providers.*].models` 是一个字符串列表，
  在里面插一张「模型 → 参数」的表就得改掉列表结构，模型管理接口（add / update / list）
  全得跟着改。单独开 `[models.thinking]` 一段，两边互不干扰。
- **extra_body 按供应商配**。官方 Anthropic API 对未知字段是严格校验的（多余字段直接 400），
  所以「要不要带某个私有开关」只能由供应商自己声明，不能一股脑全带上。
  它走模型客户端的 `extra_body` 选项（anthropic / openai SDK 都认），字段会并进 JSON body。
- **openai 协议配了思考预算直接报错**，不静默忽略。官方是 `reasoning_effort`（枚举档位），
  第三方端点又是各自的私有字段，这里不猜——配了就告诉用户这个预算对这个模型不生效。
- **同时订阅 `updates` 和 `messages` 的代价是同一段文本会来两遍**：
  `updates` 给的是完整正文，`messages` 给的是逐块增量。前端归一化层负责去重
  （见前端 `web/src/api/events.ts` 的 `sawLiveText`）。

**回合被截断时的续跑**（`graph/truncated_turn.py`）

`TruncatedTurnMiddleware` 挂在 middleware 列表的**最里层**：模型这一轮被输出上限
截断时，把被截断的那一轮**原样当上下文喂回去**、额度翻倍，让模型**接着想下去**。

```
第 1 次: 额度 9216  stop=max_tokens  in=247   out=9216   ← 思考吃光额度
第 2 次: 额度 18432 stop=end_turn    in=9469  out=2318   ← 接着想完，正常收尾
```

比重跑一次划算得多：重跑要从头再想一遍，续跑只补上没想完的那部分。

- **带工具调用的回合不喂**：assistant 回合里的 tool_use 后面缺 tool_result，API 直接 400
  （实测：MiniMax 端点报 `tool result's tool id(c1) not found`）。这种情况只放大额度重发。
- **续跑失败退回被截断的那次响应**，不炸掉整轮。
- 最多续跑 2 次，额度每次翻倍，上限是初始额度的 4 倍。

**历史里的思考块在发模型前被剥掉**（`graph/thinking_history.py`）

`ThinkingHistoryMiddleware` 把历史里（除最后一条 assistant 消息外）的 thinking /
reasoning 块剥掉，**只影响发给模型的请求**。

- **最后一条 assistant 消息的思考块保留**：anthropic 协议要求带工具调用的那一轮
  思考块原样回传（带签名，改了会报错）。更早的回合不需要——旧回合的思考块会被忽略。
- **图状态里的原始消息不动**：思考块照样留在 checkpoint 里，前端刷新页面照样能还原
  「思考过程」给人看。这只是不让模型读自己的旧内心戏。
- **压缩阈值按剥完的规模算**（`CompactionMiddleware._should_summarize` 里重算 token 数），
  不然阈值按含思考的虚高数字算，等于凭空少一半。

**摘要那一步关掉思考**（`graph/compaction.py`）

摘要模型是开着思考的，而 MiniMax 那类不执行 `budget_tokens` 的端点会把输出额度全花在
思考上——实测思考 9,785 token 才轮得到正文，额度 4,096 时摘要一个字都没有。
**历史被替换成残缺的摘要，后面的对话等于失忆**。所以摘要用一个 `thinking` 置空的
模型副本，并单独给 8,192 的输出额度。

**SSE 三档事件（实测）**

| 档位 | 事件名 | 内容 | 前端用不用 |
|---|---|---|---|
| `updates` | `updates` | 节点级快照：`{节点名: {"messages": [...]}}`；节点跑完推一次 | 用：工具调用、工具结果、人工确认、todo |
| `messages` | `messages/partial` / `messages/metadata` / `messages/complete` | 模型层的流：文本和思考按块出来 | 用：实时文本 + 思考 |
| `events` | `events` | 最细：`on_chat_model_stream` / `on_tool_start` / `on_tool_end` | 不用（噪音大，`updates` 已够） |

**踩过的坑**

- **`messages` 模式给的是累计快照，不是增量**。同一个块的内容每来一次都是
  「到目前为止的全文」——直接追加会把同一段话重复 N 遍。前端要自己跟上一份比、
  算出真正的增量。
- **`max_tokens` 和思考预算是共用的一份额度**，思考写完就没正文了。见上面「输出上限
  为什么要单独配」。
- **别指望 `budget_tokens` 能限制思考量**：实测 MiniMax 的 Anthropic 兼容端点
  **不执行**它——配 1024，模型照样思考上万 token，`max_tokens` 才是它真正的天花板。
  同一个问题实测：`max_tokens=4096` → 思考 18,078 字符后被截断；`max_tokens=32768`
  → 思考 65,825 字符后正常出正文。
- **MiniMax 带工具时不给 `interleaved_thinking`，思考会被静默丢掉**：
  不报错、请求 200、响应里就是没有 thinking 块。带工具时不给这个字段，
  `thinking` 参数形同虚设；给了才有。**排查「开了思考却看不到思考」先看这里。**
- **`model_kwargs={"interleaved_thinking": True}` 会让 SDK 报 TypeError**
  （`Messages.create() got an unexpected keyword argument`）。
  正确写法是 `model_kwargs={"extra_body": {"interleaved_thinking": True}}`。
- **思考在 content 块里，不在 `additional_kwargs`**。langchain-anthropic 1.7.6 把
  `{"type":"thinking","thinking":"...","signature":"..."}` 直接放进 `AIMessage.content`；
  langchain 标准 content_blocks 那一面叫 `{"type":"reasoning","reasoning":"..."}`。
  两种形态前端都认。
  ⚠️ **但 content 的形状不固定**：响应里只有一段文本时 `content` 是**字符串**，
  有 thinking / tool_use 块时才是**块列表**——解析时两种都要认。
- **模型自己决定要不要思考**。MiniMax-M3 带工具时同一请求连发多次，可能这次想、下次不想
  （实测 4 次里 1 次有思考）。这是模型行为，不是配置没生效——
  没开思考预算时**一次都没有**。所以界面上「有时有思考块、有时没有」是正常的。
- **前端一个分片一次 setState 会打满主线程**。累计快照 + 上千个分片 = 每次
  setState 都重渲染整条消息列表（历史消息的 markdown 全量重解析）。前端按 ~50ms
  合并一批再落 `pendingMessage`，历史消息组件上 `React.memo`。

**已验证的事实（2026-11-01 对真实服务 + MiniMax-M3）**

| 验证项 | 结果 |
|---|---|
| 请求体里 `thinking` / `interleaved_thinking` 都带上 | ✔（本地代理抓包确认） |
| 不带 `interleaved_thinking` + 带工具 | 200，但响应里没有 thinking 块（静默丢弃） |
| 带 `interleaved_thinking` + 带工具 | 响应含 `["thinking", "tool_use"]` ✔ |
| `messages/partial` 里的 thinking 分片 | 有，**累计快照**（每片都是到目前为止的全文） |
| `updates` 里 model 节点的 AI 消息 | 含 `thinking` 块 ✔（思考也落进 checkpoint，历史可还原） |
| 前端渲染 | 每个模型回合一个「思考过程 N 字」折叠块，点开是模型的原始推理 ✔ |
| 前端正文 | 逐块流式出现，不再整段到达 ✔ |
| 开思考会不会影响多轮工具调用 | 不影响（开 / 关两种配置下多轮行为一致） |
| `openai` 协议配了思考预算 | 构建模型时抛 `ConfigError`，提示该协议不支持 ✔ |

**已验证的事实（2026-11-26 对真实端点 + MiniMax-M3）**

| 验证项 | 结果 |
|---|---|
| 端点接受的 `max_tokens` 上限 | 4096 / 8192 / 9216 / 16384 / 32768 / 65536 全部 200 ✔ |
| 端点认不认 `budget_tokens` | **不认**：配 1024，`max_tokens=4096` 时思考了 4,095 token 照样被截断 |
| 被截断的回合能不能当上下文喂回去 | 能 ✔：第二轮 `end_turn`，思考 9,785 token + 正文 9,563 字 |
| 截断续跑（`TruncatedTurnMiddleware`） | 第 1 次 `max_tokens` 截断 → 第 2 次 `end_turn`，整轮不再中断 ✔ |
| 带工具调用的被截断回合能不能喂回去 | **不能**：API 报 `tool result's tool id(c1) not found`（400） |
| 剥掉历史里的思考块 | 更早的回合剥空、最后一条保留；**图状态里的原消息不受影响** ✔ |
| 思考在历史里的占比 | 实测一条会话 113 条消息：思考 154,354 字符 / 正文 87,748 字符（**63.8%**） |
| 剥掉之后输入 token | 同一条会话的 `in_tokens` 从 24,262 涨到 80,543（不剥的话每轮都在涨） |
| 前端渲染开销（实测，26 秒的流式输出） | 修复前：96 个长任务、最长 261ms、DOM 里 135,608 字符的思考文本全展开；<br>修复后：40 个、最长 90ms、思考文本收起（详见前端设计文档 §7.1.1） |

### 3.19 子 agent 会话 transcript（子 agent 的独立会话页）

**是什么**：主 agent 用 `task` 委派出去之后，子 agent 内部想了什么、跑了什么命令、
读了什么文件——以前界面上**一个字都看不到**，只有它最后那句汇报。现在这段过程被
抓下来写进主 agent 的图状态，前端渲染成两处：

- **内嵌折叠面板**：主会话里那条 `task` 工具卡片展开后，底下挂一个「子 agent：<名字>」
  的折叠块，点开就是完整 transcript（任务描述 / 思考 / 工具调用 / 工具结果）。
- **左侧栏第三层**：工作空间 → 主会话 → 子 agent，点它跳到那条 task 卡片并展开它。

两处指向**同一份 transcript**，不是各存一份。

**涉及的文件**

| 位置 | 内容 |
|---|---|
| `graph/subagent_trace.py` | `SubagentSessionState`（状态通道声明）+ `SubagentTranscriptMiddleware`（子 agent 侧写）+ `SubagentSessionBinder`（父图侧编组） |
| `graph/subagent_policy.py` | 给每个子 agent 的规格挂上 `SubagentTranscriptMiddleware` |
| `graph/agent.py` | `create_deep_agent(state_schema=SubagentSessionState)`；主 agent 中间件栈里加 `SubagentSessionBinder()` |
| 前端 `web/src/api/{types,events,thread,run}.ts` | 归一化 `scode_subagent_sessions` 通道 |
| 前端 `web/src/store/{conversationStore,uiStore}.ts` | 存 / 还原子 agent 会话 |
| 前端 `web/src/components/chat/tools/SubagentSessionPanel.tsx` | 内嵌折叠面板 |
| 前端 `web/src/components/sidebar/SubagentItem.tsx` | 左侧栏第三层条目 |

**关键取舍**

- **放弃流式转发，改走状态回传**。deepagents 0.7.28 的 `task` 工具内部用
  `subagent.invoke()` 调子 agent，而 **`invoke()` 不产生流**——子 agent 侧用
  `get_stream_writer()` 或 `runtime.stream_writer` 都能写成功，但父图**收不到任何
  custom 事件**（实测：父图 writer 地址 `0x111eb9760` ≠ 子 agent writer
  `0x111ebaf20`），`subgraphs: true` 也无效。自己包一层 task 工具就得复制框架整套
  fork / response_format / interrupt 语义，框架一升级就跟着坏。**状态回传是框架官方
  支持的路子**，不碰框架私有实现。
- **transcript 存父图 state 通道，不新建存储层**。通道名 `scode_subagent_sessions`，
  随 checkpoint 持久化 → 刷新页面不丢，也不用加管理端点。
- **关联键分两步**。子 agent 侧拿不到父图的 tool_call_id（隔离模式下它只看得到父图的
  `messages`），所以先写**临时键** `__pending__`；父图的 `SubagentSessionBinder` 在
  `wrap_tool_call` 里拦截 task 的返回值，从 `Command.update` 里把这份 transcript 捞出来，
  **用父图那条工具调用的 id 重新编组**再交回状态。
- **用 `after_agent` 而不是 `after_model`**。前者整轮只触发一次、写完整历史；
  后者每轮触发，会写出半截历史还得自己去重。
- **自定义字段不用 `PrivateStateAttr`**。那个标记会让字段被 `OmitFromSchema` 排除，
  不进平台输出的 state，前端读不到。
- **保留框架原生 task 工具**。不注册同名工具（会触发 `Unknown tools` 报错），
  改成用 `wrap_tool_call` 拦截它的返回值。
- **transcript 截断保留最后 200 条**。transcript 进 checkpoint，不设限会撑大状态；
  结论在末尾，开头的铺垫价值最低。

**数据形状**

```jsonc
// 图状态 values.scode_subagent_sessions
{
  "call_xxx": {
    "agent": "reviewer",
    "tool_call_id": "call_xxx",
    "description": "请审查当前工作目录……",   // 子 agent 收到的第一条人类消息
    "messages": [
      { "role": "user", "content": "请审查当前工作目录……" },
      { "role": "ai", "content": "……", "thinking": "……",
        "tool_calls": [{ "id": "call_yyy", "name": "ls", "args": {} }] },
      { "role": "tool", "name": "ls", "tool_call_id": "call_yyy", "content": "……" }
    ]
  }
}
```

**踩过的坑**

- **`Annotated` 必须在运行时可导入**。`SubagentSessionState` 里用了
  `Annotated[dict[str, Any], _merge_sessions]`；只把它放进 `TYPE_CHECKING` 块
  （或 `from __future__ import annotations` 之后只当类型用），建图时会
  `NameError: name 'Annotated' is not defined`。
- **`Command` 从 `langgraph.types` 导入**，不是 `langgraph.graph`。
- **中间件钩子靠类级别覆盖才生效**：框架判定某个钩子是否被接管，用的是
  `m.__class__.X is not AgentMiddleware.X`——所以 `wrap_tool_call` / `after_agent`
  必须是**实例方法**（不能写成 `staticmethod` / `classmethod`）。
- **`after_agent` 的节点名是 `{middleware.name}.after_agent`**，调试时按这个名字找节点。
- **平台原生支持 custom 流**（`langgraph_api` 的 `SUPPORTED_CHANNELS` 含 `custom`，
  SSE 事件名 `event: custom`）——但这条在 task 工具这里用不上（见上面的 invoke 吞流）。

**已验证的事实（2026-11-01 对真实服务 + MiniMax-M3）**

| 验证项 | 结果 |
|---|---|
| 真实委派后 `GET /threads/{id}/state` 的 `values.scode_subagent_sessions` | 含键 `call_ldowvXxRUjP3CsUIt6dIDs2A`，内容是 reviewer 的完整 transcript（55 条）✔ |
| 键是否等于父图那条 task 工具调用的 id | 是（与 `messages[].tool_calls[].id` 一致）✔ |
| transcript 内容 | 任务描述 + AI 思考 + 工具调用（`ls` / `glob` / `grep` / `read_file`）+ 工具结果 ✔ |
| 前端内嵌面板 | task 卡片展开后出现「子 agent：reviewer · 55 条」，点开是完整 transcript ✔ |
| 前端左侧栏 | 三层树：工作空间 → 主会话 → 子 agent ✔ |
| 刷新页面后子 agent 会话还在 | ✔（通道随 checkpoint 持久化，`/state` 的 `values` 里能读回来） |
| 同一请求同时带 `context` + `config.configurable` | 仍 400（没碰这条链路）✔ |

### 3.20 验收闭环（RubricMiddleware，beta API）

**是什么**：deepagents 自带的自我验收中间件。图状态里有 `rubric`（描述「什么算干完」）
时激活——agent 每次要收尾（模型不再调工具）时，由一个**独立的 grader 子 agent**（内部
`create_agent` + `response_format=GraderResponse` 结构化输出）按 rubric 逐条验收本次 transcript，
`needs_revision` 就把 gap 清单作为 `HumanMessage` 注入并 `jump_to="model"` 返工，最多
`max_iterations`（本项目配 3）轮；`satisfied` / 超限 / `failed` / `grader_error` 则正常结束，
最后一次回答原样返回。**没有 rubric 时两个钩子都直接返回，等于不存在**——所以可以
无条件挂载、按需激活。

**关键取舍**：

- **走 input 而不是 context**：rubric 是框架的公开 state key（`RubricState.rubric`），**按
  thread 粘滞**。与 workspace / skills 那类「每次 run 都随请求走」的任务参数是两套通道。
- **唯一的写者是 `/goal` 流程**（§3.25）：审阅通过时由 `graph/goal_flow.py` 写进图状态。
  **前端不再随 run 送 `rubric` 键**——框架那套「非空=设置、null=清除、省略=不碰」的
  input 语义依然成立（实测：不带这个键 → 状态里的 rubric 原样保留；带 `rubric: null`
  → 被清成 None），但本项目里前端**只用得上「省略」这一种**。
- **grader 模型建图时固定**：`ChatModelSwitchMiddleware` 只换主 agent 的 `request.model`，
  管不到 grader 子 agent——给它 `default_model`，运行期切模型不影响它。
- **换 rubric = 新的验收轮**：框架检测到字符串变了会重置迭代预算并重新分解 criterion
  （替换，不是叠加；不回溯已验收的产出）。
- **位置不敏感**：只有 `before_agent`（重置簿记）/ `after_agent`（评审 + 跳转）两个钩子，
  不碰提示词不碰模型；挂在 middleware 列表最后。

**踩过的坑**：

- 验收状态 `_rubric_status` 是 `PrivateStateAttr`——**不在 run 的输出里**，要从
  `GET /threads/{id}/state` 的 values 读，或订阅 `rubric_evaluation_start/end` 流事件。
- 直接 `graph.invoke` 验证时 input.rubric 照常生效，但要读验收状态得给图挂 checkpointer
  再 `get_state()`（生产环境走平台没有这个问题）。

**已验证的事实**（deepagents 0.7.28，镜像建图 + 假主模型 + 真 grader 实测）：

- rubric 进 input 后 grader 真实评审，`needs_revision` 反馈消息进历史且带
  `lc_source="rubric_grader"` 标记；3 轮耗尽后 `_rubric_status=max_iterations_reached`，
  `_rubric_evaluations` 记满 3 条。
- `rubric: null` 清除后中间件恢复休眠。
- 不带 rubric 的 run 两个钩子零开销直接返回。

### 3.21 向用户提问（`ask_user`）

**是什么**：agent 遇到「必须由用户拍板」的地方时调用 `ask_user` 工具把问题抛给用户：
图挂起，前端弹卡片，用户回答后 `command.resume` 把答案送回去，图从提问那个点继续跑。

工具的三种题型：`text`（自由文本）、`single`（单选）、`multiple`（多选）。题目 id
（`q1`、`q2`……）由**后端**按顺序生成——模型给不出稳定标识，而恢复时 `after_model`
会重跑、必须算出同一套 id，所以生成规则只能依赖遍历顺序。**一轮里可能有多个
`ask_user` 调用**（模型并行发工具调用）：各自的题目先各自归一，**合并之后再统一
重排**——直接接起来会撞 id（两个 `q1`），而前端按 id 存答案，撞了就有一道题的
答案被后写的那份覆盖掉，且全程不报错。

**载荷形状**（与 HITL 完全不同的两套）：

| | 挂起（`__interrupt__`） | 恢复（`command.resume`） |
|---|---|---|
| HITL 审批 | `{"action_requests": [...], "review_configs": [...]}` | `{"decisions": [{"type": "approve"}]}` |
| 问用户 | `{"type": "ask_user", "questions": [...]}` | `{"type": "ask_user", "answers": {"q1": ...}}` |

前端靠 `value.type === "ask_user"` 区分两者（`web/src/api/events.ts`）。**两种挂起不会同时
出现**：后端的挂起点是串行的（先审批后提问，或反过来），一次只挂一种。

**关键取舍**：

- **在 `after_model` 里挂起，不在工具里挂起**。框架自己的 HITL（`HumanInTheLoopMiddleware`）
  也是这么做的：模型这一轮的工具调用**一个都还没执行**，恢复时只有那个节点重跑。
  如果把中断放进工具体里，同一轮里跟 `ask_user` 并排的其它工具**已经跑掉了**；恢复时
  工具节点整体重跑，那些工具会被执行**第二次**——`execute` 会真的在本机再跑一遍命令。
- **保留 AIMessage 里的 `ask_user` 调用，不摘掉**。框架的路由（`langchain/agents/factory.py`）
  挑「待执行的工具调用」时会**排除已经有 ToolMessage 的调用**，所以 `ask_user` 不会被执行
  第二次；而 AIMessage 里还留着 tool_calls，路由就不会结束循环，会跳回模型节点——
  **模型带着用户的答案继续干活**。摘掉反而会让循环当场结束：模型问完就再也不会被调用，
  答案躺在工具结果里没人看。
- **工具本身仍然注册**（作为**中间件的工具**，不是 `create_deep_agent(tools=)`）。
  deepagents 的 `_tools` 只来自 `tools=` 参数，所以 **isolated 子 agent 不会继承到
  `ask_user`**——问用户是主 agent 的活，子 agent 的会话过程走的是另一条通道（§3.19），
  在那条通道上挂起没有对应的回传路径。工具实现是这条路径的兜底（万一 `after_model`
  没处理掉，它自己挂起，载荷形状完全一致）。
  **例外**：`mode="fork"` 的子 agent 会继承父级的**全部 middleware**（AGENTS.md 第 13 条），
  会在**子图里**挂起，而子图的中断没有回到主 agent 的路径。`conf/subagents.toml` 里的
  fork 子 agent 目前是注释掉的，启用前得先把这条解决掉。
- **中间件排在记忆中间件前面**：它往系统提示词里追加一段「什么时候该问用户」的说明，
  排在后面会把记忆块挤到最后一块之外，而记忆块的位置是 prompt-caching 断点落的地方。
- **一轮里多个 `ask_user` 调用的题目合并成一次提问**（用户一次答完），但每个工具调用仍各自
  有一条 ToolMessage——LangGraph 要求每个 tool_call 都有对应的结果。合并后统一重排 id。
- **空问题（模型发了 `questions: []`）不在中间件里拦，交给工具去报错**。中间件自己回一条
  「成功」的消息，模型会看到「调用没问题」而用同样的空参数再调一次——实测能无限重试
  （13 次不停），全程没有卡片、用户什么也看不到，只烧 token。走工具路径后错误消息带
  `status="error"`，`RepeatedCallMiddleware`（§3.16）的 `wrap_tool_call` 就能数到连续的
  失败，第三次同样的空调用会被拦下。

**踩过的坑**：

- **恢复载荷形状发错不会报错**。后端把没匹配的题当成「用户没回答」，在工具结果里如实
  告诉模型。误发 HITL 的 `decisions` 也一样——不崩，但模型拿到的是「用户没回答」。
- **题目 id 对不上 = 这题没答**。前端必须原样回传后端给的 id，不能自己重新编号。
- **多个 `ask_user` 调用时题目 id 必须跨调用重排**。各自归一时都从 `q1` 开始，直接接起来
  会撞 id；前端按 id 存答案，撞了就有一道题的答案被覆盖掉，而且**全程不报错**——
  模型会拿到一份张冠李戴的答案继续干活。
- **模型自发地把问题写长**（会补背景说明）。这是提示词引导的结果，不是 bug——但意味着
  卡片上的题干可能比模型给的长。

**已验证的事实**（2026-11-17，假模型脚本 + 真实服务端到端 + 浏览器 UI 三层都验过）：

- 模型调 `ask_user` → 图挂起，平台以 `updates` 事件下发 `__interrupt__`，载荷里
  `value.type == "ask_user"`、题目带 `id` / `kind` / `options` / `required`。
- 恢复后答案作为 ToolMessage 进消息历史，**模型被再调用一次**并带着答案继续干活。
- **同一轮里跟 `ask_user` 并排的其它工具只执行一次**（挂起时零执行，恢复后恰好一次）。
- 空问题（模型发了 `questions: []`）不挂起，给模型一条能纠正的错误消息（`status="error"`），
  连续 3 次同样调用被 `RepeatedCallMiddleware` 拦下。
- 恢复载荷发错形状 → 工具结果是「用户没有回答这些问题。」，run 不崩。
- 恢复时答案的 key 对不上 → 同样当成「用户没回答」，run 不崩。
- **一轮里两个 `ask_user` 调用**：题目合并成一次提问，id 跨调用重排成 `q1`/`q2`/`q3`
  （不重排会撞成 `q1`/`q1`/`q2`），恢复后每个 tool_call 各拿自己那几条题的答案。
- **HITL 审批 + `ask_user` 同一轮**：两个中断串行（先审批，批完才轮到提问），
  副作用工具仍然只执行一次。
- 模型拿到答案后**再次提问**：第二次中断正常产生，题目 id 重新从 `q1` 开始
  （前端换掉 pendingAskUser，不与上一轮串）。
- 前端卡片：选择题渲染成按钮组、文本题渲染成输入框；必答题没答完时「提交回答」不可点，
  答完才变可点；「让它自己决定」发空答案表，后端如实告诉模型用户没回答。

### 3.22 任务清单（`write_todos`）

**是什么**：一个中间件（`graph/todo.py` 的 `TodoFileMirrorMiddleware`）——模型用
`write_todos` 工具把一份任务清单写进图状态，用来规划长任务、跟踪进度。前端侧边栏
「待办」那一栏就是这份清单。

**要解决什么**：没有清单的时候，长任务的进度只存在于模型脑子里——它做完哪一步、
卡在哪一步，模型自己知道，用户看不到，**运行一崩更是全没了**。

**deepagents 0.7.28 不默认带它**。框架只有 `openai:gpt-5.x-codex` 那一个 harness
profile 会自己挂 `TodoListMiddleware`（`deepagents/profiles/harness/_openai_codex.py`，
它带的原因是 Codex 的系统提示词里引用了 `write_todos`），本项目的模型命不中这个
profile，所以**必须显式加**——忘了加，模型就没有 `write_todos` 这个工具。

`.name` 报成框架那份的公开别名（`TodoListMiddleware.__name__`，从框架问出来的），
靠 deepagents「同名原地替换」的合并规则顶掉框架自己那份。两份清单中间件同时跑会
注册**两个 `write_todos` 工具**，模型的工具 schema 里出现重名项。

**清单存在哪：两处**

| 落点 | 作用 | 谁是真相 |
|---|---|---|
| 图状态的 `todos` 键 | 跟会话一起进平台的 checkpointer（§4.2 的 SQLite），前端从 `/threads/{id}/state` 的 `values.todos` 读 | ✅ |
| `<工作空间>/.scode/todos.json` | 兜底镜像：会话删了也在，可以拿去新会话接着做；agent 自己能 `read_file("/.scode/todos.json")` 读回来 | ❌ 快照 |

镜像写失败**不许打断运行**——它是便利网，不是关键路径（清单的权威副本已经进
checkpoint 了）。异步路径的文件操作必须 `asyncio.to_thread`：langgraph dev 装了
blockbuster，事件循环里直接写文件会抛 BlockingError，整个 run 挂掉。

镜像的粒度是**工作空间**，不是会话：同一个工作空间开两个会话，清单文件会被后写的
那份盖掉。图状态那份不受影响（按 thread 存）。

**挂在 `wrap_tool_call` 上而不是 `after_model`**：清单是在工具节点里更新的，
`after_model` 要等下一轮模型调用才看得到新值——那正好错过「写完清单就崩」的场景。

**位置**：排在记忆中间件**前面**。它靠 `wrap_model_call` 往系统提示词追加一块说明，
放记忆后面就落到 prompt-caching 断点之外、每轮不进缓存。它**不进** core 栈的固定
槽位，所以列表里的位置就是它的最终位置（跟 skill 中间件不一样，见 §3.15）。

**压缩之后模型还看得见清单吗**：看得见——**压缩时会把当前清单拼进摘要**
（§3.11 的「关键发现四」）。框架本身做不到这件事：`write_todos` 的工具返回是一条
消息，压缩就把它折进摘要了；清单的权威副本在图状态 `state["todos"]`，由压缩中间件
从那里取、拼到摘要末尾。

**踩过的坑**：

- **`get_output_schema()` 会抛 `PydanticForbiddenQualifier`**。框架的 `PlanningState`
  把 `todos` 标成 `Annotated[NotRequired[list[Todo]], OmitFromInput]`，pydantic 建
  模型时不容许 `NotRequired`。这是**框架自带的问题**，本项目在加清单之前就撞过
  （`SubagentSessionState` 的字段同样带 `NotRequired`）。**不影响运行**——平台的
  Python 侧根本不调 `get_output_schema()`（只有 `langgraph_api/js/remote.py` 那个
  JS 客户端调），`/threads/{id}/state` 直接返回 checkpoint 的原始 values。
- **`OmitFromInput` 不影响前端**：它只排除输入 schema，输出 schema 里有 `todos`，
  所以 `values.todos` 拿得到。

**已验证的事实**（2026-11-23，假模型脚本 + 真实图抓取）：

- 真实图上 `write_todos` 工具**只注册一个**（26 个工具里数出来的）。
- 清单进了图状态：`invoke` 返回的 `result["todos"]` 就是新清单。
- 真实图上的系统提示词块序（抓 `ChatAnthropic.invoke` 的入参拿到）：
  `作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 长期记忆 → 技能库`
  ——清单块在记忆块前面（断点之内）✅。
- 镜像文件写到 `<工作空间>/.scode/todos.json`，内容跟图状态一致，带 `updated_at`
  和 `thread_id`。
- 平台 `/threads/{id}/state` 的 `values.todos` 能拿到清单（`langgraph_api/state.py`
  直接回 `state.values`，不按 schema 过滤）。

### 3.23 `execute` 的默认超时（600 秒）

**是什么**：`graph/backend.py` 的 `EXECUTE_TIMEOUT_SECONDS = 600`，传给
`LocalShellBackend(timeout=...)`。

**要解决什么**：deepagents 的 `LocalShellBackend` 默认只给 **120 秒**
（`deepagents/backends/local_shell.py` 的 `DEFAULT_EXECUTE_TIMEOUT`），本项目原来
没覆盖它。于是 `pnpm build` / `uv sync` / `pytest` / `docker build` 这类命令两分钟
就被 `subprocess.run(timeout=...)` 杀掉，agent 拿到一条**没有线索的 tool error**——
它不知道是命令跑太久被杀了，只能重试或者放弃。**长任务在这里断掉**，而且报错信息
完全指不到真正的原因。

这个值是**默认值**，不是上限：模型可以在 `execute` 的 `timeout` 参数里单独覆盖
（上限 3600 秒，见 `FilesystemMiddleware` 的 `max_execute_timeout`）。系统提示词里
也教了模型一句「耗时的命令自己给 timeout」。

**排查长任务失败时的顺序**：先看是不是 shell 命令超时（tool error 里有没有超时
字样、命令本身是不是构建/装包/跑测试），再看上下文窗口、最后看模型侧的报错。

### 3.24 验收标准进主 agent 的上下文

**是什么**：`graph/goal.py` 的 `GoalContextMiddleware`——把图状态里的 `rubric`
（验收标准，由 `/goal` 流程写入，见 §3.25）追加一块到**主 agent 的系统提示词**。

**要解决什么**：框架的 `RubricMiddleware`（§3.20）负责**打分**——agent 要收尾时，
由独立的 grader 子 agent 按 rubric 逐条验收，不通过就返工。但框架那份**只把 rubric
喂给 grader**，主 agent 在干活的时候**看不到验收标准**。

结果是：agent 凭自己的理解干完活，grader 再拿用户的标准逐条挑毛病。**同一件事两套
口径**——提示词说「建议」，评分按「判据」，agent 觉得被冤枉是必然的。

**框架没提供入口**：它的两个钩子（`before_agent` 重置簿记、`after_agent` 评审加跳转）
**都不碰提示词**。所以「把 rubric 送进主 agent 上下文」只能自己写中间件。

**两个中间件是互补的，不是重复**：

| | `GoalContextMiddleware`（本项目） | `RubricMiddleware`（框架） |
|---|---|---|
| 干什么 | 让 agent **知道**要满足什么 | 判断**满不满足** |
| 在哪生效 | 主 agent 的系统提示词 | 独立的 grader 子 agent |
| 缺了会怎样 | agent 瞎干，最后被 grader 打回 | 没人打分 |

**rubric 从哪读**：`state["rubric"]`——框架的**公开 state key**，按 thread 粘滞。
**唯一的写者是 `/goal` 流程**（§3.25）：审阅通过时由 `graph/goal_flow.py` 写进
图状态。本中间件**只读不写**：它只负责把标准读出来送进上下文。

**踩过的坑**：

- **`rubric` 键能进图状态，依赖的是 `RubricMiddleware.state_schema`**。框架的
  `RubricState` 声明了 `rubric: NotRequired[str]`，`create_agent` 把所有中间件的
  `state_schema` 合并进图状态（`langchain/agents/factory.py:1232`）。**没挂
  `RubricMiddleware` 的图里，`state` 里就没有 `rubric` 这个键**，goal 中间件读到
  `None`，等于不存在。实测：同一个探针中间件，挂上 `RubricMiddleware` 时读到
  `'1. 所有公开函数有类型注解'`，不挂时读到 `None`。**两个必须都挂**（scode 真实图
  两个都挂了）。
- **追加而不是覆盖**：保留 `system_message.content_blocks` 里已有的块，在后面追加一块。
  重写整个系统提示词会打掉别的中间件（记忆、任务清单、技能）已经追加的块。

**位置**：排在**记忆中间件前面**——跟任务清单中间件同一个理由：它靠 `wrap_model_call`
追加提示词块，放记忆后面就落到 prompt-caching 断点之外、每轮不进缓存。

**已验证的事实**（真实图 + 真实模型 MiniMax-M3，抓 `ChatAnthropic` 的入参）：

系统提示词的块序（`content_blocks`）：

```
[0] 作者提示词
[1] Shell paths vs. virtual paths
[2] 当前工作空间
[3] 需要用户拍板时
[4] ## 任务清单
[5] ## 验收标准      ← 本中间件追加的
[6] ## 长期记忆      ← cache_control 在这块
[7] ## 技能库        ← cache_control 也在这块
```

验收标准块紧邻记忆块，**在缓存断点之内** ✅。

**没有 rubric 时零开销**：不追加任何块，原样返回请求（实测返回的是**同一个对象**）。

### 3.25 `/goal` 四段式流程

**是什么**：用户发一条 `/goal <目标>`，agent 自己起草验收标准 → 人审阅 → 主 agent
照标准干活 → 独立 grader 按标准打分，不通过打回返工。

```
/goal <目标>
 │
 ├─ ① 起草：只读侦察 agent（只读仓库，不许动手实现）
 │      产出 { objective, criteria }，写进图状态
 │
 ├─ ② 审阅：图挂起，前端弹卡片——接受 / 改 / 打回重写
 │      通过后写 rubric（框架的公开 state key）
 │
 ├─ ③ 执行：主 agent 带着目标 + 验收标准干活
 │      （验收标准经 GoalContextMiddleware 进主 agent 的上下文）
 │
 └─ ④ 打分：框架的 RubricMiddleware 按标准逐条验收，不通过打回返工
```

①② 是 `graph/goal_flow.py` 的职责；③④ 是框架提供的（§3.24 补上了主 agent 那一段）。

**涉及的文件**

| 文件 | 角色 |
|---|---|
| `graph/goal_flow.py` | `GoalDraftMiddleware`（①）+ `GoalReviewMiddleware`（②） |
| `graph/goal_scout.py` | 只读侦察 agent（①的工具与提示词） |
| `graph/goal.py` | 命令字面量、载荷形状、上下文注入（§3.24） |
| `web/src/components/chat/GoalReviewCard.tsx` | 审阅卡片 |

#### 为什么起草和审阅要拆成两个中间件

框架把每个中间件的 `before_agent` 都做成**独立的图节点**
（`langchain/agents/factory.py` 里 `f"{m.name}.before_agent"`），前一个节点的返回值
会先写进图状态，后一个节点才拿得到。

于是：起草节点把草稿写进状态 → 审阅节点读得到 → 审阅节点挂起时草稿已经落在
checkpoint 里，**恢复时不用重新起草**。

合成一个节点的话，挂起时那个节点的返回值根本没写进状态（`interrupt()` 直接抛
`GraphInterrupt`，节点没有返回值），恢复时节点从头重跑，只能重新起草一遍——
**用户审的是第一版，最后定稿的却是第二版**。

**顺序**：起草 → 审阅，且两者都排在框架的 `RubricMiddleware` 前面——审阅节点写完
rubric 之后框架那个 `before_agent` 才跑，它要看到新 rubric 才会重置评分簿记
（`_reset_for_new_rubric`）。真实图的节点链：

```
__start__ → PatchToolCalls → Workspace → PermissionLevel
           → GoalDraft → GoalReview → WorkspaceMemory
           → Rubric → Skills → model
```

#### 打回重写：一个节点里多次 `interrupt()`

框架支持一个节点里调多次 `interrupt()`，**按调用顺序匹配恢复值**。于是审阅节点内部
是个循环：

```python
while True:
    answer = interrupt(payload)      # 第 1 次：把草稿给用户看
    if 不是打回: break
    draft = 重新起草(反馈)
    # 循环回上面：第 2 次 interrupt 把新草稿给用户看
```

**恢复时节点从头重跑，循环会把上一次的恢复值重放一遍**：第一次 `interrupt()` 拿到
上次的「打回」，重新起草，第二次 `interrupt()` 拿到这次的「接受」。

**踩过的坑**：

- **重放会多起草一次**。恢复时的重放会把「打回 → 重新起草」再跑一遍，同一份反馈
  起草两次（一次模型调用 + 几次读文件）。用**实例级缓存按 (目标, 反馈) 复用**解决，
  顺带让重放时起草出的版本跟用户当时看到的那版一致。
- **接受/修改时前端必须回传 `criteria`**。重放会重新起草，后端那版可能跟用户看到的
  不一样——不回传就等于「用户审的是 A，最后定稿的是 B」。
- **轮数上限要在两处一致**。后端 `MAX_REDRAFT_ROUNDS = 3`，前端按载荷里的
  `max_rounds` 在最后一轮禁用「打回重写」；后端再多一层兜底：轮数用尽就**不设
  rubric**（用户已经明确否掉那版标准，硬按其中一版往下走等于替他做决定），这轮按
  「没有验收标准」继续干活。
- **普通消息不能触发**。`/goal` 只看**最近一条**用户消息；`/goal` 后面没跟内容
  （空目标）也当普通消息处理——起草 agent 没法凭空猜出目标该是什么。

#### 侦察 agent（只读）

`graph/goal_scout.py`。用 `create_agent`（不是 `create_deep_agent`）——深 agent 那套
带子 agent、任务清单、记忆、压缩，对「读几个文件起草几条标准」太重。

**工具白名单**：`FilesystemMiddleware(tools=["ls", "read_file", "glob", "grep"])`——
**写工具根本不注册**，模型看不到就不会调（比「调了被拒」少一轮往返）。

**没有 shell**：backend 用 `build_restricted_backend()`（真实磁盘 + 无 shell）。
框架在 backend 支持命令执行时拒绝 `permissions`（`NotImplementedError`），而
`permissions` 才是「写被拒」的真正执行者——所以只读 agent 必须用无 shell backend。

**输出**：结构化输出 `{ objective, criteria[] }`，落在返回值的 `structured_response`
上（`create_agent` 的约定）。

#### 状态键

| 键 | 谁写 | 谁读 | 说明 |
|---|---|---|---|
| `scode_goal_draft` | 起草节点 | 审阅节点 | `{goal, objective, criteria}` |
| `scode_goal_reviewed` | 审阅节点 | 两个节点 | 已经审过就别再挂起 |
| `scode_goal_rounds` | 审阅节点 | — | 打回了几轮 |
| `rubric` | 审阅节点 | 框架 grader + `GoalContextMiddleware` | 最终的验收标准 |

前三个是**公开 state key**（不是 `PrivateStateAttr`），前端能从 `/threads/{id}/state`
读到最后一条消息里 `scode_goal_draft` 是什么。

**rubric 的粘滞**：标准写进图状态就**按 thread 一直在**——前端**不再随 run 送
`rubric` 键**（见 §3.24 ⑤），后续每一条消息都会带着它跑，交付前逐条核验。

**为什么前端不能送这个键**（实测，LangGraph 的 input 语义）：

| input 里 | 状态里的 rubric |
|---|---|
| 不带 `rubric` 键 | **原样保留** ✅ |
| 带 `rubric: null` | **被清成 None** ❌ |

前端曾经按「非空=设置、空串=清除」的语义每次都送 `rubric`（空值送 `null`）——
那等于每条消息都把验收关一次，用户刚点完头、下一轮就没验收了。现在前端**省略
这个键**，「不碰」和「清除」不再是一回事。

#### 中断载荷与恢复载荷

中断（前端从 `__interrupt__` 里读）：

```json
{"type": "goal_review", "goal": "...", "objective": "...",
 "criteria": ["..."], "round": 1, "max_rounds": 3, "feedback": ""}
```

恢复（前端从 `command.resume` 发）：

```json
{"type": "goal_review", "action": "accept", "criteria": ["..."]}
{"type": "goal_review", "action": "edit",   "criteria": ["..."]}
{"type": "goal_review", "action": "reject", "feedback": "..."}
```

**这是第三套恢复载荷**（另两套是 HITL 的 `decisions` 和 ask_user 的 `answers`），
靠 `type` 区分。

#### 已验证的事实

真实后端 + 真实模型 MiniMax-M3，`/goal 给 src/calc.py 加上 divide 函数（整数除法，
除零抛 ValueError），并给它写测试`：

- 侦察 agent 读完仓库起草出 **5 条**可核验的标准（点名了具体函数、具体行为、具体
  测试文件），第 2 轮（打回反馈「没提除零行为和测试」）重写后仍然具体。
- 定稿后主 agent 写出 `divide`（整数除法 + `ValueError("除数不能为零")`）和
  `tests/test_calc.py`（5 个用例）+ `conftest.py`，`pytest` 实跑 **5 passed**。
- grader 按那 5 条验收，`_rubric_status = satisfied`。
- **标准互相矛盾时 grader 会明说**：`result = failed`，explanation 是
  「The rubric is internally contradictory: criterion 2 requires `divide(7, 0)` to
  not raise and return None, while criterion 3 requires the same call to raise
  ValueError」——证明 grader 确实在逐条读我们写的标准，不是走过场。
- **跨轮次粘滞**：定稿后再发两条普通消息（input 不带 rubric 键），rubric 一直
  在图状态里，grader 每轮都跑了（`_rubric_status = satisfied`）。
  唯一一次没打分的轮次是 **agent 自己调了 `ask_user` 挂起等人回答**——那一轮
  agent 还没干完活，不该验收。

### 3.26 记忆折叠（`/compact-memory`）

**是什么**：用户手动触发，把用户级长期记忆里**较早的条目合并成摘要**，最近的
保留原文，总量降下来。治的是「记忆只增不减」这件事——它是唯一真正**减少
总量**的手段（截断只是藏起来，检索只是绕开）。

```
用户级 ~/.scode/AGENTS.md
   │  按 `## ` 标题分节，节内按顶层列表项分条目
   ├─ 每节保留最近 K 条原文（K = min(5, 12 // 节数)）
   └─ 其余条目 → LLM 摘要成 1-2 条
                     ↓
              HITL 卡片：原来 N 条 → 折叠后 M 条 + 折叠后全文
                     ↓ 批准
              备份到 ~/.scode/.memory-backups/ → 写回 AGENTS.md
```

**关键取舍**

- **用户手动触发，模型平时看不到这个工具**。`MemoryCompactionMiddleware` 把
  `compact_memory` 注册成**中间件的工具**（子 agent 不继承），并且**每一轮都
  把它从请求的工具表里摘掉**——只有用户发了 `/compact-memory` 的那一轮才
  暴露。模型不会自作主张去改用户的长期记忆。
- **只折用户级**。用户级（`~/.scode/AGENTS.md`）是纯 agent 写的，折了不伤人；
  项目级（`<工作空间>/AGENTS.md`）是**项目自己的文件**，里面可能混着别人写的
  项目说明，自动摘要会把那些说明一起压掉。**项目级一律不折。**
- **内容不多就直接返回**：文件 ≤ 2000 字**且** ≤ 15 条 → 不调模型、不挂起、
  不写盘，只回一句「记忆内容不多，暂时不需要整理」。字数和条数**任一**超标
  才值得折——几十条一行的那种条目也把约定淹掉，光看字数看不出来。
- **可折条目 < 4 条就不折**：折 1、2 条换来一条摘要，摘要往往比原文还长。
- **拆成「算」和「写」两段**（`graph/memory_compact.py`）：
  - **算**在 `before_agent`（模型节点之外）：读文件 → 算折叠计划 → 调 LLM 摘要
    → 折好的全文写进**图状态**（`memory_compaction` 键，私有字段）。
  - **写**在 `compact_memory` **工具函数**里（备份 → 写），**不放中间件的
    `wrap_tool_call`**——见下面「写入为什么必须在工具函数里」。
  - 拆开的理由是**审核**：HITL 的卡片说明函数拿得到图状态，所以卡片上能显示
    「原来 N 条 → 折叠后 M 条」和折叠后的**全文**。如果让模型自己把摘要转述
    给 `write_file`，摘要会**再失真一次**（模型可能截断、改写几千字）。
- **写入为什么必须在工具函数里**（踩过的坑）：deepagents 的
  `_apply_custom_middleware` 把自定义中间件插在 **HITL 之前**——自定义中间件在
  HITL **外层**（实测中间件链：折叠在第 16 位，HITL 在第 23 位，越靠前越外层）。
  外层的 `wrap_tool_call` **先跑**，写在里面的落盘会在用户批准之前就发生。
  框架的 HITL 中断（batched 模式在 `after_model`、per_call 模式在它自己的
  `wrap_tool_call` 里）**都在工具执行之前**，所以**工具函数里的代码一定在批准
  之后**——写在那里才安全。
- **走 HITL**（`normal` / `manual` 拦，`auto` 不拦——跟写记忆同一个档位规则）。
  折叠是**机器改记忆**，摘要可能失真，而且错了没人知道（记忆会一直影响后面
  每个会话）。所以要让人在卡片上看到前后对比再决定。写之前先备份到
  `~/.scode/.memory-backups/AGENTS.md.<时间戳>`（留最近 5 份）。
- **每节保留多少条**：`min(5, 12 // 节数)`。固定的「每节留 5 条」在 10 节的文件
  上会留下 50 条，等于没折。
- **摘要失败不写**：某节的摘要模型没给出可用条目时，**那一节原样保留**——
  宁可文件长一点，也不因为摘要失败丢内容。
- **位置在记忆中间件前面**（`graph/agent.py`）：它也往系统提示词里追加一块，
  排在后面会把记忆块挤到最后一块之外——记忆块的位置是 prompt-caching 断点
  落的地方（见 AGENTS.md 第 9、21 条）。
- **摘要用当前选中的模型**（`resolve_runtime_model`），并且**关掉思考**——跟
  `graph/compaction.py` 同一个理由：MiniMax 那类不执行 `budget_tokens` 的端点
  会把输出额度全花在思考上，摘要本身被截断。

**跟「截断」的关系**

| | 截断（`MEMORY_MAX_CHARS`） | 折叠（`/compact-memory`） |
|---|---|---|
| 作用在 | 注入提示词的那一份 | **磁盘上的文件本身** |
| 丢什么 | 中间一段字符 | 较早的条目（合并成摘要） |
| 磁盘文件 | 不动 | **被改写**（先备份） |
| 触发 | 自动（超预算就截） | 手动（用户发命令） |
| 审核 | 无 | HITL 卡片给前后对比 |

折叠是治本的，截断只是防住「一个失控的文件把上下文顶爆」。

**已验证的事实**

- **整条链路跑通**（真实服务：端口 2024 + 真模型 `minimax:MiniMax-M3`）：
  - `/compact-memory` → HITL **挂起**，卡片上打出「原来：17 条 / 753 字 →
    折叠后：16 条 / 720 字（5 条被合并成 4 条摘要）」+ 折叠后全文 ✔
  - **批准前**文件没动、也没有备份目录 ✔
  - **批准** → 文件被改写（753 → 704 字），备份落在
    `.memory-backups/AGENTS.md.<时间戳>`，**备份内容 == 原文件** ✔
  - **拒绝** → 文件**没有**被改、没有备份，模型回「好，先不整理记忆文件，
    现状保持不变」✔
  - 内容不多（21 字 / 1 条）→ **不挂起、不写盘**，模型回「记忆内容不多，
    暂时不需要整理」✔
  - 普通消息 → 不挂起、模型**没有**调 `compact_memory`、记忆文件没动 ✔
- **整条链路跑通**（离线集成实测：真的 `create_agent` 图 + `HumanInTheLoopMiddleware`
  + `InMemorySaver` + 假模型 + 假 backend，`SCODE_HOME` 指到临时目录）：
  - 普通消息 → 不介入、不挂起、状态里没有折叠结果 ✔
  - `/compact-memory` + 20 条 / 974 字 → HITL **挂起**，卡片上打出「原来 20 条 /
    974 字 → 折叠后 6 条 / 279 字（15 条被合并成 1 条摘要）」+ 折叠后全文 ✔
  - **批准** → 工具执行 → `~/.scode/AGENTS.md` 被改写（975 → 279 字），
    备份落在 `.memory-backups/AGENTS.md.<时间戳>`，工具结果里带备份路径 ✔
  - **拒绝** → 文件**没有**被改，工具结果告诉模型「用户拒绝了，别重试」 ✔
  - 内容不多（7 字 / 1 条）→ **不挂起、不写盘**，模型直接回「不需要整理」 ✔
  - **模型平时看不到 `compact_memory` 工具**（普通消息的工具表里没有它），
    触发那一轮才出现 ✔
  - `auto` 档 → **不挂起**，直接写入 ✔
- **私有状态跨节点可见**：`memory_compaction` 标了 `PrivateStateAttr`，
  但 HITL 的卡片说明函数（`description` 传 callable）拿得到它——框架的
  `OmitFromSchema` 只在 `create_agent` 解析**输入/输出 schema** 时生效，
  节点之间读的是图状态本身 ✔
- 判定矩阵（离线实测）：
  - 普通消息 → `before_agent` 返回 `None`，中间件等于不存在 ✔
  - 内容不多 → `status=skipped`，**不调模型、不写盘** ✔
  - `ready` 时工具**保留**在请求里、提示词追加「整理长期记忆」块 ✔
  - `skipped` 时工具**被摘掉**（模型看得见也就调不了）、提示词说「内容不多，
    不需要整理」 ✔
- `build_interrupt_on()` 里注册了 `compact_memory` 规则：`allowed_decisions`
  是 `['approve', 'reject']`（不给 `edit`——改的是文件内容，不是参数）✔
- **没有待写结果时不弹卡**：谓词先看状态里有没有 `status=ready`，没有就直接
  放行——模型硬调这个工具也弹不出空卡 ✔
- 中间件链位置（实测）：折叠在**记忆中间件前面**（第 16 位 vs 第 17 位）、
  在 **HITL 外层**（第 16 位 vs 第 23 位）✔
- ⚠️ **折叠省多少字取决于条目本身有多长**：实测一份 17 条 / 753 字的文件折完
  是 16 条 / 704 字——**只省了 6%**。原因是每条原文本来就短（一条一句），
  摘要条目跟原文差不多长。**条目越长、条数越多，折叠的收益越明显**；刚过
  阈值（> 15 条）就折是没什么意义的。`MIN_COMPACTABLE_ENTRIES = 4` 那条门槛
  挡的是「只折 1、2 条」，挡不住「折了但没省下多少」。

**待实测**

- [ ] 真模型的摘要质量：长记忆（几十条）折出来的摘要有没有丢关键约定
- [ ] 前端面板上点「批准 / 拒绝」的按钮走一遍（上面是用 API 直接恢复的，
      没验证前端按钮的交互）

### 3.27 上下文预算与阶梯回收

**是什么**：给「上下文窗口是多大、什么时候动手回收、回收哪一档」一套统一
的账本。回收分三档，从零损失到高损失：

| 档 | 触发点 | 动作 | 损失 | 可恢复 |
|---|---|---|---|---|
| T1 | 窗口 × 60% | 把旧的工具结果**落盘**后换成预览 | 零 | `read_file` 落盘路径读回 |
| T2 | 窗口 × 75% | 微压缩（被取代的旧回合） | 低 | 摘要里保留要点 |
| T3 | 窗口 × 85% | 整体摘要（`/compaction`） | 高 | 原文落 `conversation_history/` |

当前实现了 T1 和 T3，T2 留到数据证明需要时再做。

**涉及的文件**

| 文件 | 作用 |
|---|---|
| `config/model.py` | `[models.context]` 段读窗口 → 注入模型的 `profile["max_input_tokens"]` |
| `graph/context_budget.py` | 预算模型（窗口 + 三档阈值）+ 中文感知的 token 估算器 |
| `graph/context_editing.py` | T1：清理旧的工具结果（纯函数） |
| `graph/compaction.py` | 动态预算 + T1 的调用点 + 新的摘要提示词 |

**窗口是唯一真相源，写在模型 profile 里**

`config/model.py` 的 `build_model_by_spec()` 给每个模型注入：

```python
kwargs["profile"] = {"max_input_tokens": window}
```

框架的 `compute_summarization_defaults()` 在 profile 非空时给「窗口 × 0.85」
的比例阈值，为空时给**写死的 170,000 token**。第三方端点（MiniMax 等）本来
就没有 profile——所以改动前压缩阈值恒为 170,000，跟模型实际窗口无关。

**为什么写死 170,000 是个大浪费**：MiniMax-M3 官方窗口是 1,000,000 token
（官方保证至少 512K）。写死 170,000 等于**在窗口的 17% 就把历史压成摘要**。

配了 `[models.context]` 之后：

```toml
[models.context]
"minimax:MiniMax-M3" = 1000000
```

阈值变成 850,000。**没配时用缺省 200,000**——乘 0.85 正好是 170,000，
**缺省行为跟改动前完全一致**，配了真实窗口才解锁大窗口。

**阈值跟着「当前选中的模型」走**

压缩中间件在 deepagents 的 **core 栈**里（靠 `.name` 原地替换框架自带那一份，
位置在第 3 位），切模型的中间件在自定义块里——core 栈是**外层**，所以压缩
这里读 `request.model` 拿到的还是**建图时**的模型。

解法是覆写 `_get_profile_limits()`：它是框架读窗口的**唯一入口**（压缩阈值
和压缩后保留量都从这里取分母），覆写它 → 两个阈值都跟着当前模型走。

```python
def _get_profile_limits(self) -> int | None:
    budget = CURRENT_BUDGET.get()      # contextvar，每轮 set
    if budget is not None:
        return budget.window
    return super()._get_profile_limits()
```

`CURRENT_BUDGET` 用 contextvar 而不是实例属性：压缩中间件建图时创建一次、
所有会话共用，实例属性会串（跟 `CURRENT_TODOS` 同一个道理）。

**T1 为什么是纯函数而不是中间件**

T1 必须在「要不要摘要」的判断**之前**跑——否则本该无损回收的情况会被误判
成「该整体摘要了」，白白丢掉细节。

而这个位置拿不到：压缩中间件在 core 栈（外层），所有**自定义**中间件都排在
它**内侧**（`_apply_custom_middleware` 把自定义块插在最后一个 core 成员之后）。
一个独立挂载的清理中间件，必然跑在压缩判断**之后**。

所以 T1 的逻辑放在 `graph/context_editing.py`（纯函数），由压缩中间件在
`wrap_model_call` 里、`super()` **之前**调用：

```python
def wrap_model_call(self, request, handler):
    ...
    request = self._cleared_request(request, budget)   # ← T1 在这里
    response = super().wrap_model_call(request, handler)  # ← 框架在这里判断摘要
```

deepagents 的压缩流程正好是「算 token → 裁工具参数 → 判断要不要摘要」，
T1 插在判断之前，压缩看到的规模就是清理后的规模。

**T1 是「落盘 + 预览」，不是「换成占位符」**

清掉的内容必须还能拿回来，所以走的是 deepagents 已有的 eviction 机制，
不是自己写一句占位符：

1. 完整内容写到 `<工作空间>/.scode/large_tool_results/<tool_call_id>`
2. 发给模型的消息换成「路径 + 头尾预览」
3. 模型 `read_file` 那个路径就能读回全文

落盘和预览的格式**直接复用框架的实现**
（`deepagents/middleware/_message_eviction.py` 的
`_offload_tool_message_content` / `_aoffload_tool_message_content`），
不自己重写——重写就得自己维护预览的截断规则、路径命名、写入失败时的回退，
每一处都可能跟框架对不上。

框架自己也有这套机制，但它只在**单条结果超 20,000 token** 时触发
（`FilesystemMiddleware` 的 `tool_token_limit_before_evict`）。T1 管的是另一档：
**每条都不大，但累积起来占了大头**。

**写回 state：避免每轮重复落盘**

框架对**新产生**的工具结果是在「结果进 state 之前」落盘的，所以 state 里存的
本来就是预览，不会重复落盘。

但 T1 面对的是**历史里已经攒下的**结果——它们当年没超 20,000 token，所以 state
里存的是原文。如果只换发给模型的那份、state 不动，每轮都会重新落盘一遍同样的
内容（长会话里每轮几 MB 的写 IO，而且文件被反复覆盖）。

所以预览消息**连同原 id 一起写回 state**：`add_messages` reducer 遇到相同 id 会
原地替换，state 里那条从此也是预览——下一轮它不再够大，不会被重复选中。跟框架
的处理方式一致。

写回走 `ExtendedModelResponse`（`command.update["messages"]`）；**已经发生压缩
时不写回**（历史被摘要接管了，再塞旧预览是冗余），**没有 id 的不写回**（reducer
会当成新消息追加，历史里会多一条重复）。

**T1 清哪些、不清哪些**

只清「读」类工具的返回值：`read_file` / `ls` / `glob` / `grep` / `execute`。

- `write_file` / `edit_file` / `delete` **不清**：结果虽然短（清不出什么），
  但重跑有副作用——模型看到「结果被清了」再跑一遍 `delete`，就把事做重了
- `task` **不清**：子 agent 的结论是主 agent 唯一拿得到的那份，重来不了
- MCP 工具（`mcp__*`）**不清**：行为由服务器定义，副作用不可知

execute 在列表里，是因为清掉的是**观察结果**（stdout），不是**已经发生的
副作用**。而且 assistant 消息里的 `tool_calls`（含完整命令）不动——模型仍然
知道自己跑过什么，重跑是有意识的决定。

另外两个约束：**保护最近 3 条工具结果**（刚跑出来的模型马上就要用），和
**单条小于 2000 token 不清**（清一条几百 token 的省不下什么，却让模型平白
丢信息）。

**T1 不动什么**

- assistant 消息的 `tool_calls` 原样保留
- ToolMessage 的 `tool_call_id` 原样保留

前两条是硬要求：工具调用与结果的配对缺一个，API 直接 400。

**token 估算用自己写的**

框架的 `count_tokens_approximately` 一律按 4 字符/token 算，对中文严重
偏低（中文 1 字 ≈ 1 token）。本项目一半以上内容是中文，**估小了阈值就
触发得晚**。

`graph/context_budget.py` 的 `estimate_tokens()`：CJK 字符按 1 字 1 token，
ASCII 按 4 字符 1 token。这个计数器同时喂给 T1 和压缩的阈值判断——**两边
必须是同一把尺子**，否则一个说「该清了」另一个说「还不用」。

**新的摘要提示词**

不用框架那份英文的 `DEEPAGENTS_DEFAULT_SUMMARY_PROMPT`——它只让模型
「总结这段对话」，没要求写出**会话意图**和**下一步**。

LangChain 的实测结论：摘要里加上显式的 intent / next-steps 字段，任务在
压缩后继续推进的成功率明显提高；缺了这两项，常见的失败是模型压缩完就问
「接下来要做什么」，或者把任务误判成已完成。

现在的 `SUMMARY_PROMPT` 要求写五个小节：**会话意图 / 已完成 / 当前状态 /
下一步 / 关键引用**。框架那份模板里关于媒体引用的说明保留在开头（历史里
可能有 `<image url=...>` 标签，摘要模型要知道那是什么）。

**已验证的事实**

- **窗口注入生效**：`load_model().profile` = `{'max_input_tokens': 1000000}`
  （配了 `[models.context]` 之后）；没配时是 200000
- **缺省行为不变**：200,000 × 0.85 = 170,000，跟改动前的固定阈值一致
- **动态阈值生效**：`CURRENT_BUDGET` 设为 1M 后，`_get_profile_limits()`
  返回 1000000；预算外退回框架原样
- **T1 在 T3 之前接管**（离线实测）：原始规模 21,052 token 超了 T3 阈值
  17,000，T1 先清掉 2 条 → 12,770，**低于 T3 阈值，没有触发摘要**；
  checkpoint 里的原始消息一条没动
- **T1 的选择符合预期**：清的全是够大的可清工具结果，最近 3 条工具结果
  和 `write_file` 都保留着；`tool_call_id` 与 `tool_calls` 完整
- **T1 落盘后内容一字不丢**（离线实测，临时工作空间）：清掉的 2 条写到了
  `<工作空间>/.scode/large_tool_results/<tool_call_id>`，
  `backend.read()` 读回来的 `file_data["content"]` 与原文**完全一致**
  （4800 字符逐字相同）
- **不重复落盘**（离线实测）：第一轮清 2 条并落盘，把预览版再喂一次，
  第二轮清 **0** 条——预览不再够大，不会反复写文件
- **写回 state**：`_attach_cleared_messages` 产出 `ExtendedModelResponse`，
  `command.update["messages"]` 带着 2 条预览消息、**id 与原消息一致**
  （`add_messages` reducer 能原地替换）
- **新摘要提示词的产出**（真实模型 MiniMax-M3）：五个小节齐全，函数签名、
  命令、报错原文都逐字保留（`AssertionError: expected 85.0 got 100.0`）

**待实测**

- [ ] 端到端：真实后端跑一轮长任务，看 T1 的日志和上下文规模变化
- [ ] 压缩后 agent 能不能用 `read_file` 把被清掉的工具结果读回来（可恢复性的命门；
      落盘和读回已在离线层面验证，缺的是真实运行里模型会不会主动去读）

## 4. 关键机制速查

### 4.1 图的构建（`graph/agent.py`）

```python
backend = build_backend()
default_model = load_model()
compaction = build_compaction_middleware(default_model, backend)
mcp_tools = load_mcp_tools()
interrupt_on = build_interrupt_on(mcp_tools=mcp_tools)
# 验收闭环：input 带 rubric 时激活，见 §3.20
rubric = RubricMiddleware(model=default_model, max_iterations=3)

graph = create_deep_agent(
    model=default_model,
    system_prompt=SYSTEM_PROMPT,
    subagents=[
        apply_goal_flow_policy(
            apply_model_switch_policy(
                apply_subagent_policies(spec, default_interrupt_on=interrupt_on)
            )
        )
        for spec in load_subagents()
    ],
    tools=mcp_tools,
    backend=backend,
    # 一次 run 的任务参数：workspace / permissions / model / skills
    context_schema=RunContext,
    # 图状态里多一个通道存子 agent 的会话过程（见 §3.19）
    state_schema=SubagentSessionState,
    # 切换中间件放最前 → 在最终栈里比 prompt-caching / memory 更外层
    middleware=[
        ChatModelSwitchMiddleware(),
        WorkspaceMiddleware(),
        PermissionLevelMiddleware(),
        # 把子 agent 的 transcript 跟父图的工具调用对上号（见 §3.19）
        SubagentSessionBinder(),
        # 名字叫 SummarizationMiddleware → 顶掉 create_deep_agent 自带的那份
        compaction,
        # compact_conversation 工具：模型自己也能压缩
        build_compaction_tool_middleware(compaction),
        build_skills_middleware(backend),
        # 问用户：模型调 ask_user 时在这里挂起等回答（见 §3.21）
        AskUserMiddleware(),
        # 任务清单：必须在记忆中间件前面（见 §3.22）
        build_todo_middleware(),
        # 验收标准进主 agent 上下文：同样在记忆中间件前面（见 §3.24）
        build_goal_middleware(),
        # /goal 四段式：起草 → 审阅（两个 before_agent 节点，顺序不能换，
        # 也必须排在 rubric 前面——见 §3.25）
        *build_goal_flow_middlewares(default_model),
        # 整理长期记忆：用户发 /compact-memory 时折用户级记忆（见 §3.26）
        # 位置同样在记忆中间件前面
        build_memory_compaction_middleware(backend, default_model),
        build_memory_middleware(),
        RepeatedCallMiddleware(),
        # 验收闭环（after_agent 钩子，位置不敏感）——见 §3.20
        rubric,
    ],
    interrupt_on=interrupt_on,
)
```

### 4.2 持久化分两处，缺一不可

| 东西 | 落在哪 | 删掉的后果 |
|---|---|---|
| checkpoint（线程状态快照） | `stupid_code/data/langgraph.db`（经 `graph/persistence.py`） | 历史消息没了 |
| thread 索引（会话列表、metadata、status） | 工作空间的 `.langgraph_api/.langgraph_ops.pckl` | `POST /threads/search` 返回空、`GET /threads/{id}/state` 404——**数据还在 SQLite 里，但平台认不出这些 thread 了** |

`.langgraph_api/` 由 inmem 运行时硬编码生成在 cwd 下，**无法配置改位**。
**别删它**——scode 已经不再清理它。

### 4.3 提示词基本就是模型看到的全部（harness profile 后缀除外）

deepagents 0.7.28 **不再提供内置的基础提示词**：`BASE_AGENT_PROMPT` 在 0.7.0 废弃
（0.9.0 移除，框架源码里的 `deprecated(..., removal="0.9.0")`），
`HarnessProfile.base_system_prompt` 默认 `None`，内置的几个 claude profile
也没设。所以 `create_deep_agent(system_prompt=...)` 传进去的**基本就是全部**。

⚠️ **唯一的例外是 harness profile 的 `system_prompt_suffix`**：框架会按**模型规格**自动
选 profile，命中带后缀的 profile 时会在作者提示词**后面**再追加一段。实测本项目配的
minimax / deepseek 规格都不命中（最终提示词 == 作者提示词）；但裸模型名
`claude-sonnet-4-6` 这类会命中 claude profile，末尾多一段 `<use_parallel_tool_calls>`。
后缀不覆盖作者提示词，所以"行为准则要自己写全"这条结论不变。

提示词里**不写子 agent 名单**——名单由 deepagents 自动写进 `task` 工具的 description，
再抄一份就是两份真相。想提高委派率，去改 `conf/subagents.toml` 里的 `description`。

**提示词里的措辞会直接决定模型的行为**

deepagents 不提供内置提示词（见上），`config/prompts.py` 写什么就是模型看到什么。
**一句话的措辞能改变模型对问题的解读方向**，有两处必须写准：

- **`.scode/conversation_history/` 要标明「只有发生过压缩时才会有这个目录」**。
  少了这半句，模型会认定「对话历史归档在这个目录」，用户问「你之前干了什么」时它
  就去查那个目录——没压缩过就不存在——于是判定「我没有上一轮对话的记录」，转而用
  `git log` 反推，回答听起来像失忆。**对话原文一直在模型上下文里**。
- **「你之前做了什么」这类含糊问法要先按对话来答**：复述上下文里的原话，必要时再补
  一句工作区进度。只有明确问「改过哪些代码 / 提交了什么」才去看 git。否则模型会把
  「干了什么」一律理解成「工作区里改过什么」，即使上下文里就有前几轮对话也不引用。

**教训**：改 `config/prompts.py` 的措辞等于改模型的行为，不是改文案。加一条「去查 X」
的指示，模型就会去查 X——哪怕 X 根本不是答案的来源。

### 4.4 运行参数（run 的 `context`）

后端用 `create_deep_agent(context_schema=RunContext)` 声明结构
（`stupid_code/graph/run_context.py`），Agent Server 按 schema 过滤 context，
中间件通过 `runtime.context` 读字段。

| 字段 | 前端常量 | 语义 | 后端读取情况 |
|---|---|---|---|
| `workspace` | `WORKSPACE_KEY` | 工作空间绝对路径 | `graph/workspace.py`：文件工具和 `execute` 的 cwd 都跟着它走 |
| `permissions` | `PERMISSIONS_KEY` | 确认档位 manual/normal/auto | `graph/permissions.py` |
| `model` | `MODEL_KEY`（`web/src/lib/model.ts`） | 对话模型 id `供应商名:模型名` | `graph/model_switch.py` |
| `skills` | `SKILLS_KEY`（`web/src/lib/skills.ts`） | 本次对话勾选的 skill 名字列表 | `graph/skills.py`：勾选的 `SKILL.md` 全文钉进对话历史 |

`workspace` / `permissions` / `skills` **按 `threadId` 存而非全局**——同任务内前后两条消息可能针对
不同目录、不同 skill。另有 `draft` 副本供新任务用，`createThread()` 时 `adoptDraft()` 固化并重置。

`skills` 之所以也是任务级：项目级 skill 在**工作空间里**（`<工作空间>/.agents/skills/`），
而工作空间是运行期参数——skill 选择不能建图时定死，只能每次运行带过去。

`model` 是**全局偏好**（localStorage），但每次运行都随 context 带过去，所以刷新页面、
后端重启都还在。**恢复挂起的运行时也要原样带回去**：恢复时后端同样按
`context.model` 换模型，带空了就退回默认模型，跟批准前用的不是同一个模型。
`skills` 同理——恢复那一轮不该跟批准前不是同一组 skill。

**两条平台硬约束**：

1. 同一请求里 `context` 和 `config.configurable` **不能同时非空**——两者并存会 400。
   `thread_id` 不在 context 里，仍由平台放在 `configurable` / URL 中。
2. context 会被 schema 过滤：schema 之外的 key 会被丢掉，连镜像进 `configurable`
   的对应值也会被移除。新增任务参数时要同步改 `RunContext`。

**工具热路径仍读 `configurable`**：`current_workspace_paths()` 没有 Runtime 参数，
依赖平台把 context 镜像进 configurable（`langgraph_api/models/run.py`）。摘要模型
（`compaction.py`）也走同一份镜像，见 `model_switch.py` 的 `selected_model_spec()`。

### 4.5 端点速查

平台内置（`langgraph dev` 直接提供）：`/ok`、`/assistants/search`、
`/assistants/{id}/graph`、`/threads`、`/threads/search`、`/threads/{id}`（GET/PATCH/DELETE）、
`/threads/{id}/state`、`/threads/{id}/runs/stream`、`/threads/{id}/runs`（列 run）、
`/threads/{id}/runs/{runId}/stream`、`/threads/{id}/runs/{runId}/cancel`。

自定义：`/admin/models` 五个端点 + `POST /workspaces/pick`（弹系统目录选择框）
+ `/admin/memory` 两个端点（GET 读两份记忆 / PUT 写一份）
+ `GET /admin/skills`（列 skill 清单）
+ `DELETE /admin/threads/{id}`（转发平台删会话，把 204 换成 200 + JSON，见 §8.1）。

完整清单与请求/响应示例见 [`stupid_code/API.md`](../../stupid_code/API.md)。

---

## 5. 安全姿态

| 边界 | 现状 |
|---|---|
| 监听地址 | **只监听 `127.0.0.1`**。绝不要绑 `0.0.0.0` |
| API key | 只走 `conf/config.toml`（gitignore），不进 `.env`、不入库 |
| shell 执行 | 有人工确认关卡，`normal` 档只拦命中危险模式的命令 |
| 删文件 | 有人工确认关卡，但只有 `manual` 档拦；`normal` 档不拦 |
| 文件写入 | **不拦**（`write_file`/`edit_file`）——那是 code agent 的日常。**例外：写记忆文件要拦**，`normal` 和 `manual` 档都拦 |
| 文件路径 | 文件工具锁在工作空间内（`virtual_mode=True`），**shell 不受此限** |
| 工作空间之外的读路径 | **两条**：`/user-memory/` 路由指向整个 `~/.scode/`，`/user-skills/` 路由指向 `~/.scode/.agents/skills/`；agent 能用 `read_file` 读这两处 |
| 工作空间之外的写路径 | **两条，都可写**：`/user-memory/` 路由指向整个 `~/.scode/`，`/user-skills/` 路由指向 `~/.scode/.agents/skills/`。deepagents 的 `FilesystemBackend` **没有只读开关**，所以 `write_file("/user-skills/...")` 直接落盘；`/user-memory/` 指向的是整个 `~/.scode/`，`write_file("/user-memory/.agents/skills/...")` 同样能写到全局 skill 目录。这两条路由下**只有 `/user-memory/AGENTS.md` 在 `is_memory_path()` 的判定里**（会被 HITL 拦），其余路径**都不受 HITL 覆盖**。范围限于这两个目录——**跟"文件工具锁在工作空间内"不矛盾**，工作空间内的路径依然出不去 |
| 读取范围 | agent 能读工作空间里的任何文件，**包括 `conf/config.toml` 里的 api_key**——这块没被 HITL 覆盖 |
| 子 agent 权限 | 只有声明了 `permissions` 的子 agent 才是硬约束；没声明的拿的是主 agent 那套带 shell 的 backend |
| 危险判定 | 正则匹配，不是语义分析。**宁可漏拦也不误拦** |

### 5.1 每条姿态的理由

`AGENTS.md` 的 Security 一节只留结论；理由在这里，改姿态前先看这些。

| 姿态 | 为什么这么定 |
|---|---|
| API key 只走 `conf/config.toml` | 明文 key 一旦进了 `.env`、镜像层或仓库就等于公开——`conf/config.toml` 至少是 gitignore 的 |
| 后端只监听 `127.0.0.1` | 这 agent 天生带 shell 执行和文件写权限，绑 `0.0.0.0` 等于把整台机器交出去 |
| 边界在工具层强制，不靠模型自觉 | deepagents 是 "trust the LLM" 模型：agent **不会自我约束**，边界必须在工具层/沙箱层强制执行 |
| 危险操作走人工确认，**边界条件必须落盘持久化、不能重算** | 重算 = 恢复时算出来的档位可能和挂起时不一致，被用户拒绝的命令会照样执行。档位要钉进图状态（checkpoint） |
| HITL 判据记在图状态里，**不读客户端回传的值** | 框架的 `when` 谓词在恢复时会再跑一次；只从运行配置读档位的话，恢复那轮会绕过上次的拒绝 |
| 工作空间不要包含后端仓库 | agent 能改 `conf/mcp.json`（里面可以写 stdio `command`）和后端源码，下次启动时执行，等于绕开 `execute` 的人工确认 |
| MCP 是新的执行/注入面 | stdio 服务器会在建图时和首次调用时拉起命令，服务器给的工具有副作用、工具描述会进模型上下文 |
| 两条工作空间之外的路径 | `/user-memory/`（`~/.scode/`，**可写**）和 `/user-skills/`（`~/.scode/.agents/skills/`）各覆盖一个目录。**两条都可写**——`/user-skills/` 本来的意图是只读入口，但 `FilesystemBackend` 没有只读开关；`/user-memory/` 又指向整个 `~/.scode/`，连 `.agents/skills/` 也在内。其中只有 `/user-memory/AGENTS.md` 受 HITL 覆盖，其余路径不受。agent 仍能读工作空间里任何文件（包括 `conf/config.toml` 里的 api_key），**这块没被 HITL 覆盖** |
| 目录选择靠系统原生弹窗 | 后端不提供「列目录」接口——那等于把文件系统目录树开放成 HTTP 接口。该端点会阻塞到用户选完，后端仍只监听 `127.0.0.1` |

**恢复挂起的运行还有两个硬约束**：请求体要带同一个 `context.permissions`；`command.resume.decisions` 的个数必须和挂起时的
`action_requests` 一样多。**框架的 reject 理由字段叫 `message`，不叫 `feedback`**。

---

## 6. 已知缺口

| 缺口 | 影响 | 备注 |
|---|---|---|
| shell 不受路径限制 | `execute` 能访问工作空间外的任何路径 | 设计如此，但和"文件工具锁在工作空间内"不一致 |
| 工作空间不是沙箱 | agent 有 shell 就能碰整个文件系统，选工作空间只是"默认在哪干活" | deepagents 是 trust the LLM 模型，这是既定前提 |
| 无图形界面时弹不出目录框 | 后端在 Docker / 纯 SSH 环境下只能手打路径 | 前端下拉里有手动输入兜底 |
| 危险判定是正则 | `rm --recursive --force` 这类等价写法匹配不上 | `normal` 档的固有局限；`normal` 是过滤器不是安全边界，要确定性用 `manual` |
| `delete` 在 `normal` 档不拦 | 删文件/删目录（递归）不弹确认 | `manual` 档会拦；`normal` 档拦它太吵 |
| 改完的命令不再过危险判定 | 用户在卡片上把 `rm -rf x` 改成 `rm -rf /`，直接执行 | `edit` 决策的取舍：那是用户自己敲的 |
| 子 agent 也会触发确认 | `fixer` 这类没声明 `permissions` 的子 agent 执行命令同样挂起 | 要不要默认放行是个待定的产品决策 |
| 同一工作空间内记忆只在会话开始时读一次 | 改完 `AGENTS.md` 要开新会话才生效；换工作空间会重读 | 框架设计（记忆块参与 prompt 缓存） |
| 记忆面板改完也不立刻生效 | 面板里改完记忆，当前会话里的 agent 读到的还是旧内容 | 同一个框架机制；面板底部写了这句话 |
| 用户级记忆是全局的，不按项目隔离 | 写错的用户级记忆会跟着你到**每一个**项目 | 有意为之：用户级就是跨项目的；模板里提示"分不清放哪就放项目级" |
| agent 能读写 `~/.scode/` 整个目录 | `/user-memory/` 那条路由覆盖整个目录，不只是 `memory.md` | 只覆盖这一个目录；这是"用户级记忆"这个功能要求的权限面 |
| 记忆面板和 agent 同时改会互相覆盖 | 后写的赢，可能吃掉对方刚写的内容 | 两边都是普通文件写者；面板底部写了这句话 |
| 取消勾选不会把已钉进上下文的 skill 拿掉 | 那个 `SKILL.md` 全文还留在对话历史里，每轮都会重发 | 框架的 pin 语义是追加（`Overwrite([])` 清 `pinned_skills` + 追加消息），改不了 |
| 目录不存在时框架会打一条 warning 日志 | 后端日志里有 `Cannot load skills from '/.agents/skills/': path_not_found` | **提示词里已过滤掉**（不留噪音），但**日志里仍会出现**——框架自己打的，控制不了 |
| skill 的 `SKILL.md` 正文没有长度上限 | 一个巨大的 `SKILL.md` 会整篇进上下文 | 框架只限制文件大小（10MB），不限注入长度；记忆那块有 8000 字上限，skill 这边没有 |
| langgraph store 配了但没用上 | `langgraph.json` 里的 `store` 至今零调用，`data/langgraph.db` 的 `store` 表是空的 | 有意为之：记忆走文件（人能看、人能手改）；留着的 store 以后给别的用途 |
| general-purpose 子 agent 的档位来自 `runtime.context` | 它是框架自动加的，我们没机会给它挂 `PermissionLevelMiddleware`（它的中间件继承靠 `.name` 匹配，我们那个名字不在它的默认栈里）。所以它 state 里没有档位记录，谓词退回读 `runtime.context.permissions`（子图继承父图 context） | 真实使用中没问题：前端恢复时原样带回发起那轮的档位（审批挂起期间选择器禁用）。客户端**不**原样带回就会翻转 |
| 记忆文件只增不减 | `edit_file` 追加，老的、错的条目一直躺在文件里（8000 字上限只管**注入**，不管磁盘上的文件） | 靠前端记忆面板手动清理 |
| 切模型不换 harness profile | 系统提示词附加内容、工具描述改写、排除的工具都按启动时的模型定死 | 建图时决定的，跑起来改不了 |
| 切模型不换摘要阈值 | ~~压缩历史的触发阈值按启动时模型的上下文窗口算~~ | **已修**：阈值按「当前选中模型」的窗口算（覆写 `_get_profile_limits`，见 §3.27） |
| 切模型不换「超预算」兜底的预算 | 压缩中间件在最终栈里位于切换中间件**外层**，它内部读 `request.model.profile` 时看到的还是启动时的模型 | **已修**：同上，`CURRENT_BUDGET` contextvar 每轮 set 当前模型算出的预算；本项目模型无 profile，这条兜底本来恒不触发 |
| 选了不存在的模型会静默退回 | 界面上看不出切换没生效，只有后端日志有 warning | 有意为之：不让整个对话挂掉 |
| MCP 工具在 `normal` / `auto` 档不经过人工确认 | `manual` 档已经拦非只读工具；`normal` / `auto` 下 MCP 工具直接执行 | `normal` 是「已知危险模式」过滤器，MCP 行为由服务器定义；要确定性就切 `manual` |
| `readOnlyHint` 是服务器自报的 | 服务器可以谎报只读，从而跳过 `manual` 档的确认 | 只用它决定「要不要打扰用户」，不当安全边界；不信任服务器就别配它 |
| 工作空间是仓库根时能改启动配置 | agent 能写 `conf/mcp.json` 和后端源码，下次启动时执行——绕开 `execute` 的人工确认 | 已加启动警告；推荐用 `SCODE_WORKSPACE` 指向单独目录 |
| 改 `conf/mcp.json` 要重启后端 | 加服务器 / 改地址之后得重启才生效 | 有意为之（静态注册换简单，见 §3.13「关键取舍一」） |
| 服务器启动时挂着，得等重启 | 该服务器的工具整个会话都没有 | 加载时重试过；仍失败就等下次重启 |
| MCP 长会话是进程级共享的 | 不同对话看到同一个服务器状态（浏览器页面、REPL 变量） | 单用户项目够用；要按 thread 隔离得把 thread_id 送进 MCP 线程 |
| MCP 连接失败只少几个工具 | 连不上的服务器的工具不会出现在模型面前（界面看不出来） | 有意为之：不让一个外部服务拖垮整轮对话 |
| MCP 配置写错的服务器只跳它自己 | 那几个工具整个会话都没有，界面上也看不出来 | 日志里会报一句为什么；其余服务器照常 |
| TodoList 未接线 | 真实后端没有注册 `write_todos`（`agent.py` 的中间件栈里没有 `TodoListMiddleware`，0.7.28 的默认栈也不带），待办只在 mock 模式可见 | 前端消费链路已实现；要启用得显式加 `TodoListMiddleware`，并把 `write_todos` 纳入提示词的工具清单 |
| 流式回复是整段到达 | 不是 token 级增量 | 已修：run 同时订阅 `updates` + `messages`，正文和思考逐块流出来（详见 §3.18） |
| 子 agent 的过程不是流式的 | 子 agent 的 transcript 要等它**整轮跑完**才一次性出现，不能像主 agent 的正文那样逐块流出来 | `task` 工具用 `subagent.invoke()` 执行，**没有流式**（deepagents 0.7.28 的实现）；`subgraphs: true` 也救不了（实测）。内容本身已用「状态回传」补上（见 §3.19），但逐块流拿不到 |
| 模型不一定思考 | MiniMax-M3 带工具时有些回合不返回 thinking 块，界面上就没有「思考过程」 | 模型自己决定的（实测同一请求 4 次里 1 次有思考）；不是配置没生效——没开预算时一次都没有 |
| 没有自动化测试、没有 CI | 验证全靠手工 | 本项目是有意如此（学习项目） |

---

## 7. 手工验证流程

### 步骤 0：配置冒烟（不起服务，最快暴露配置错误）

```bash
cd /path/to/stupid-code
uv run python -c "
from stupid_code.config.model import load_model
m = load_model()
print(type(m).__module__, type(m).__name__)
"
```

期望输出包含 `ChatAnthropic`（或 `ChatOpenAI`）。配置有错时这一步直接抛 `ConfigError`。

### 步骤 1：配置校验

```bash
uv run langgraph validate --config stupid_code/langgraph.json
```

### 步骤 2：启动

```bash
cd $(mktemp -d)     # 工作空间 = 这个临时目录
uv run --project /path/to/stupid-code python -c "import stupid_code; stupid_code.start()"
```

看到两条就绪提示（`/ok` + 图可加载）即通过。**在哪个目录运行，那个目录就是工作空间。**

### 步骤 3：端点抽查

```bash
curl -s http://127.0.0.1:2024/ok
curl -s -X POST http://127.0.0.1:2024/assistants/search -H 'Content-Type: application/json' -d '{}'
curl -s http://127.0.0.1:2024/admin/models | python3 -m json.tool
```

### 步骤 4：HITL 挂起 + 恢复

```bash
TID=$(curl -s -X POST http://127.0.0.1:2024/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['thread_id'])")

curl -N -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' \
  -d '{"assistant_id":"code_agent",
       "input":{"messages":[{"role":"user","content":"请执行命令：echo hello"}]},
       "stream_mode":["updates"],
       "context":{"permissions":"manual"}}'
```

期望 SSE 里出现：

```json
{"__interrupt__": [{"value": {"action_requests": [{"name": "execute",
  "args": {"command": "echo hello"}, "description": "..."}],
  "review_configs": [{"action_name": "execute",
                       "allowed_decisions": ["approve", "edit", "reject"]}]}}]}
```

恢复：

```bash
curl -N -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' \
  -d '{"assistant_id":"code_agent",
       "command":{"resume":{"decisions":[{"type":"approve"}]}},
       "stream_mode":["updates"],
       "context":{"permissions":"manual"}}'
```

⚠️ 两个硬约束：

- `decisions` 的个数**必须**和挂起时的 `action_requests` 一样多，否则框架抛
  `Number of human decisions (N) does not match number of hanging tool calls (M)`。
- `configurable.permissions` **必须原样带回同一个档位**（现在是 `context.permissions`）。

### 步骤 5：切换对话模型

先记下 `config.toml` 里 `default` 指向的那个模型名，然后：

```bash
TID=$(curl -s -X POST http://127.0.0.1:2024/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["thread_id"])')

# 不带 context.model → 用启动时的默认模型
curl -N -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' \
  -d '{"assistant_id":"code_agent",
       "input":{"messages":[{"role":"user","content":"只回复两个字：收到"}]},
       "stream_mode":["updates"],
       "context":{"permissions":"auto"}}'

# 带 context.model → 换成选中的那个（id 格式 "供应商名:模型名"）
curl -N -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' \
  -d '{"assistant_id":"code_agent",
       "input":{"messages":[{"role":"user","content":"只回复两个字：收到"}]},
       "stream_mode":["updates"],
       "context":{"permissions":"auto","model":"minimax:MiniMax-M3.1-Flash"}}'
```

看两次分别用了哪个模型——**不用猜**，消息里的 `response_metadata.model_name` 就是
实际调用的模型：

```bash
curl -s "http://127.0.0.1:2024/threads/$TID/state" | python3 -c '
import sys, json
st = json.load(sys.stdin)
for m in st.get("values", {}).get("messages", []):
    if m.get("type") == "ai":
        md = m.get("response_metadata") or {}
        print(md.get("model_name"), "|", repr(str(m.get("content"))[:30]))
'
```

期望：第一行是 `default` 那个模型，第二行是 `MiniMax-M3.1-Flash`。

顺手验一下**选错会退回默认**（后端记 warning，不报错）：

```bash
# 把 model 改成 "不存在的供应商:不存在" → 请求正常完成，但用的是默认模型
```

### 步骤 6：前端

```bash
cd web && pnpm dev
```

打开 http://localhost:5173，发一句"你好"，能收到回复即通过。

侧边栏左下角换模型 → 再发一句 → 回复正常即通过（**不用重启后端**）。
在设置页把模型删掉 → 侧边栏下拉框刷新后应回落到后端默认模型。

输入框敲 `/` → 弹出命令菜单 → 选「压缩对话历史」→ 模型简短确认即通过。
查状态确认压缩真的发生了：

```bash
curl -s "http://127.0.0.1:2024/threads/$TID/state" | python3 -c '
import sys, json
vals = json.load(sys.stdin).get("values", {})
ev = vals.get("_summarization_event") or {}
print("cutoff_index =", ev.get("cutoff_index"), "| 有摘要:", bool(ev.get("summary_message")))
'
```

`cutoff_index` 不是 None 就说明压过。工作空间里还会多出
`conversation_history/<session_id>.md`（被摘走的旧对话，已 gitignore）。

### 步骤 7：MCP 工具

```bash
# 0. 没有配置的话先复制示例（conf/mcp.json 不入库）
cd /path/to/stupid-code
cp conf/mcp.example.json conf/mcp.json

# 1. 先看配置对不对（不起服务，最快暴露语法/字段错误）
uv run python -c "
from stupid_code.config.mcp import load_connections
import json
print(json.dumps(load_connections(), indent=2, ensure_ascii=False))
"
```

期望输出形如：

```json
{
  "docs-langchain": {"transport": "http", "url": "https://docs.langchain.com/mcp",
                      "timeout": 8.0}
}
```

**单个**服务器配置写错时这一步**不抛异常**——它只跳过那一个，其余照常返回，
错误信息进日志：

```
WARNING MCP 服务器 'x' 配置不合法，跳过它：mcp.json 的服务器 'x' 的 type 'stio' 不支持，只支持 http / sse / stdio / streamable-http / streamable_http / websocket
```

只有**顶层**配置坏了才真的抛 `ConfigError`（`conf/mcp.json` 不是对象、或缺 `mcpServers` 段）。

```bash
# 2. 起服务后看工具挂上没有（后端日志）
#    预期：MCP 工具已加载：5 个（来自 2 个服务器）
#    某个服务器连不上时：MCP 服务器 'xxx' 连不上，跳过它的工具：ConnectError: ...

# 3. 跑一轮对话，确认 agent 真的调了 MCP 工具
TID=$(curl -s -X POST http://127.0.0.1:2024/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['thread_id'])")

curl -s -N -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  -d '{"assistant_id":"code_agent",
       "input":{"messages":[{"role":"user","content":"用 MCP 的文档搜索工具查一下 create_deep_agent 是什么，一句话总结。"}]},
       "stream_mode":["updates"],"on_disconnect":"continue",
       "context":{"workspace":"/abs/path","permissions":"auto"}}}'
```

在 SSE 的 `updates` 事件里应能看到 `mcp__docs-langchain__search_docs_by_lang_chain`
这样的工具调用和它的返回内容。

```bash
# 4. stdio 传输单独验一遍（http 通了不代表 stdio 通了）
#    在 conf/mcp.json 里加：
#      "demo": {"type": "stdio", "command": "<项目>/.venv/bin/python",
#               "args": ["<项目>/examples/mcp_stdio_server.py"]}
#    重启后端 → 日志应显示 3 个服务器都加载上了
#    再跑一轮对话让它调 echo：
#      "用 MCP 的 demo 服务器（stdio 那个）调用 echo 工具，传入文字 hello-stdio"
#    预期 SSE 里有 "name":"mcp__demo__echo"，返回内容是 "echo: hello-stdio"
```

**改配置要重启**：改完 `conf/mcp.json` 重启 `scode`，新服务器的工具才出现
（工具是建图时静态注册的，见 §3.13「关键取舍一」）。

### 步骤 8：关停

`Ctrl+C` 后检查没有残留进程：

```bash
lsof -nP -iTCP:2024 -sTCP:LISTEN   # 应该没有输出
pgrep -f "langgraph_cli dev"        # 应该没有输出
```

---

### 步骤 9：Docker

```bash
# 0. 前提：仓库根下已有 conf/config.toml
docker compose up --build -d

# 1. 两个容器都 healthy（前端要等后端 /ok 通过才起）
docker compose ps

# 2. 后端就绪
curl -s http://127.0.0.1:2024/ok
# → {"ok":true,"services":{}}

# 3. 前端静态页
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5173/
# → 200

# 4. 反代生效（剥掉 /api 后打到后端）
curl -s http://127.0.0.1:5173/api/ok
# → {"ok":true,"services":{}}

# 5. 图注册成功
AID=$(curl -s -X POST http://127.0.0.1:5173/api/assistants/search \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import json,sys; print([a for a in json.load(sys.stdin) if a['graph_id']=='code_agent'][0]['assistant_id'])")
curl -s http://127.0.0.1:5173/api/assistants/$AID/graph \
  | python3 -c "import json,sys; print([n['id'] for n in json.load(sys.stdin)['nodes']])"

# 6. SSE 真跑一轮（会消耗 token）
TID=$(curl -s -X POST http://127.0.0.1:5173/api/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['thread_id'])")
curl -sN -X POST "http://127.0.0.1:5173/api/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  -d '{"assistant_id":"code_agent","input":{"messages":[{"role":"user","content":"只回复两个字：你好"}]},"stream_mode":["updates"],"on_disconnect":"continue","context":{"permissions":"auto","model":"minimax:MiniMax-M3"}}'

# 7. 持久化：重启后历史还在
docker compose restart backend
curl -s -X POST http://127.0.0.1:5173/api/threads/search \
  -H 'Content-Type: application/json' -d '{"limit":10}'

# 8. 换个工作空间（务必测这条：默认路径测不出 workspace 相关的崩）
mkdir -p /tmp/other-ws && SCODE_WORKSPACE=/tmp/other-ws docker compose up -d --force-recreate backend
docker compose ps backend   # 期望 healthy，而不是 CrashLoopBackOff
```

**已验证的事实**（2026-10-25 实测，Docker 29.9.2 / Compose v5.6.1）

- 两个容器都起来且 `healthy`；`/ok` 200、`/` 200、`/api/ok` 200
- `code_agent` 图注册成功（节点名形如 `__start__` / `model` / `tools` /
  各中间件的 `before_agent` / `after_model` 钩子 / `__end__`；
  **节点数随框架迭代变化，以启动时 launcher 打印的「N 个节点」为准**）
- SSE 端到端跑通，模型真实返回内容（`你好`）
- agent 的 `write_file` 在**宿主**仓库里落地（容器写 → volume → 宿主可见），
  `execute` 也能跑
- `docker compose stop` 退出码 0，宿主无残留 `langgraph_cli` 进程
- 重启容器后 thread 索引与 checkpoint 都在，历史消息（含工具调用）完整读回
- 容器内路径解析全部正确：`stupid_code` → `/app/stupid_code`、
  conf → `/app/conf`、db → `/app/stupid_code/data/langgraph.db`
- **`SCODE_WORKSPACE` 指向外部目录**（`/tmp/sc-ws-test`）时同样正常：
  容器 healthy、图加载成功、agent 的 `write_file` 落在**那个外部目录**里，
  与宿主仓库互不干扰

### 步骤 10：工作空间

```bash
# 1. 起服务
cd /path/to/repo && uv run scode
#    预期：Agent Server 已就绪；图 code_agent 已注册并可加载（节点数以实际打印为准）

# 2. 弹系统目录选择框（会阻塞到你在窗口里选完）
curl -s -X POST http://127.0.0.1:2024/workspaces/pick -H 'Content-Type: application/json' -d '{}'
#    选中了：{"path":"/Users/you/projects/demo"}
#    取消了：{"path":null,"cancelled":true}
#    弹不出来（无图形界面）：503 {"error":"..."}

# 3. 起一轮对话，把工作空间指到临时目录，看 agent 的写操作落在哪
WS=$(mktemp -d)
TID=$(curl -s -X POST http://127.0.0.1:2024/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['thread_id'])")

curl -sN -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  -d "{\"assistant_id\":\"code_agent\",
       \"input\":{\"messages\":[{\"role\":\"user\",\"content\":\"在工作空间里创建 hello.txt，内容写 hello world。\"}]},
       \"stream_mode\":[\"updates\"],\"on_disconnect\":\"continue\",
       \"context\":{\"workspace\":\"$WS\",\"permissions\":\"auto\"}}"

#    预期：SSE 里有 write_file 调用；然后
ls -la "$WS"
#    预期：hello.txt 在这个目录里；AGENTS.md **不会**凭空出现
#    （只有 agent 真的写了记忆才会创建）

# 4. 工作空间不存在 → 这一轮直接失败
#    （把上面的 workspace 换成 /definitely/not/here）
#    预期：SSE 里是 error 事件，message 是「工作空间不存在：/definitely/not/here」
#    （WorkspaceError 必须继承 ValueError，平台才透传 str(exc)，见下方补充）
```

### 步骤 11：子 agent 会话 transcript

```bash
# 1. 起服务，让主 agent 真的委派一次（子 agent 名见 conf/subagents.toml）
cd /path/to/repo && uv run scode

TID=$(curl -s -X POST http://127.0.0.1:2024/threads \
  -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['thread_id'])")

curl -sN -X POST "http://127.0.0.1:2024/threads/$TID/runs/stream" \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  -d '{"assistant_id":"code_agent",
       "input":{"messages":[{"role":"user","content":"请调用 task 工具委派给 reviewer，让它读一下当前目录。"}]},
       "stream_mode":["updates"],"on_disconnect":"continue",
       "context":{"permissions":"auto"}}'

# 2. 查状态：子 agent 的 transcript 在 values.scode_subagent_sessions 里
curl -s "http://127.0.0.1:2024/threads/$TID/state" | python3 -c '
import sys, json
vals = json.load(sys.stdin).get("values", {})
sess = vals.get("scode_subagent_sessions") or {}
for k, v in sess.items():
    print(k, "| agent =", v.get("agent"), "| messages =", len(v.get("messages", [])))
'
#    预期：键就是父图那条 task 工具调用的 id，
#          agent 是子 agent 的名字，messages 里有它的完整过程

# 3. 核对键确实是父图的 tool_call_id
curl -s "http://127.0.0.1:2024/threads/$TID/state" | python3 -c '
import sys, json
vals = json.load(sys.stdin).get("values", {})
ids = [tc["id"] for m in vals.get("messages", []) for tc in (m.get("tool_calls") or [])]
print("父图 tool_call id:", ids)
print("子 agent 会话键:", list(vals.get("scode_subagent_sessions") or {}))
'
#    预期：task 那条调用的 id 出现在子 agent 会话的键里
```

前端：打开该会话 → 左侧栏应出现三层树（工作空间 → 主会话 → 子 agent）；
展开主会话里那条 `task` 卡片 → 底下有「子 agent：<名字>」折叠块，点开是完整 transcript；
**刷新页面后仍在**（通道随 checkpoint 持久化）。

## 8. 平台与框架的实测结论

> 下面是对着真服务 / 真框架实测过的**平台层**结论。每条都注明了验证时间——
> 框架在 0.x 迭代快，隔段时间要重新核。
> **各能力自己的实测结论在 §3 对应小节里。**

### 8.1 平台与框架（2026-10-17 ~ 10-22 实测）

- `langgraph dev` 默认监听 127.0.0.1
- `langgraph dev` **拒绝自带 checkpointer 的图**
- `GET /assistants` 返回 **405**，列 assistant 要用 `POST /assistants/search`
- `assistant_id` 是 UUID，需先 search 获取；传 graph_id（`code_agent`）也能跑，
  平台会自己解析
- `POST /threads` 的 body **必填**，空 body → 422 `Invalid JSON in request body`
- `GET /threads` → **405**（`allow: POST`）；列表走 `POST /threads/search`
- Thread **没有 title 字段**，标题要自己存 `metadata.title`，用 `PATCH /threads/{id}` 写
- 平台错误体字段是 `{"detail": "..."}`，我们 `/admin/*` 用的是 `{"error": "..."}`——前端两种都认
- run 结束（尤其出错）时服务端直接关连接，浏览器记成 `net::ERR_ABORTED`——
  **这是正常收尾，不是前端 bug**
- **删会话时的 `net::ERR_ABORTED` 是 204 造成的，不是传输中断**（2026-11-14 实测）：
  平台的 `DELETE /threads/{id}` 返回 `204 No Content`，而 Chromium 收到「无 body 的
  状态码」时会把这次请求的网络事务标成 aborted——DevTools 里显示
  `status: 204 No Content` 但 `outcome: failed`。三条对照都指向浏览器本身：
  ① 绕过 Vite 代理直连后端，一样；② 把浏览器导航到一个只返回 204 的最小 HTTP
  服务，同样报 `net::ERR_ABORTED`；③ 同一个服务返回 200 就正常。
  **删除其实成功了**（会话确实从库里没了，GET 报 404）。
  前端为此加了 `DELETE /admin/threads/{id}` 转发端点，把 204 包成 200 + JSON，
  红字才消失（见 `stupid_code/admin/threads.py`）
- 平台 `error` 事件是 `{"error": "AnthropicAuthenticationError", "message": "..."}`，
  只显示 message 等于什么都没说，两个字段要合起来给用户看
- `langgraph.json` 的 `http.app` 由 `langgraph_api.api.load_custom_app()` 解析，
  变量必须是 `Starlette` 或 `FastAPI` 实例
- starlette 通过 langgraph_api 间接安装，无需在 pyproject 显式声明

### 8.2 持久化与目录（2026-10-19 ~ 11-14 实测）

- **重启后 thread 会整体"消失"，除非保留 `.langgraph_api/`**：checkpoint 快照确实持久化在
  `stupid_code/data/langgraph.db`（`checkpoints` / `writes` 两张表），但 **thread 索引**
  存在工作空间的 `.langgraph_api/.langgraph_ops.pckl` 里。删掉该目录再重启，
  `POST /threads/search` 返回空数组、`GET /threads/{id}/state` 报 404
  `Thread or assistant not found.`——数据还躺在 SQLite 里，平台却认不出这些 thread 了。
  保留该目录后，两者都恢复正常（同名 `.langgraph_checkpoint.*.pckl` 是空的，
  说明 checkpoint 确实只走 SQLite）
- 附带结论：**thread 索引按工作空间分**（跟着 cwd 走），**checkpoint 按代码文件定位**
  （全局一份）。两者不在同一个工作空间时索引会与 checkpoint 失配
- **`.langgraph_ops.pckl` 的实际结构**（2026-11-14 反序列化实测）：顶层是一个 dict，
  5 个键 —— `runs` / `threads` / `assistants` / `assistant_versions` / `crons`。
  其中 `threads` 是 **list**（不是 dict），每条一个 dict，10 个字段：
  `thread_id` / `created_at` / `updated_at` / `state_updated_at` / `metadata` /
  `status` / `config` / `values` / `error` / `interrupts`
- **会话标题物理上存在 `metadata.title`**：平台的 Thread 结构里没有 `title` 字段，
  标题是自己往 `metadata` 里存的一份。同一份 `metadata` 还带着这轮任务的全部参数
  （`graph_id` / `assistant_id` / `workspace` / `permissions` / `skills` / `rubric`），
  与「任务级参数按 thread 存」对得上
- **`values` 字段是图状态的一份冗余快照**：实测 33 条里有 30 条的 `values` 非空，
  里面是完整的图状态（`messages` 加上 `scode_permission_level` / `pinned_skills` /
  `scode_subagent_sessions` 这些图自己的键）；剩下 3 条是建了但没跑过一轮的会话，
  `values` 为 None。消息的**权威副本仍在 SQLite**（`checkpoints` / `writes`），
  索引里这份只是跟着索引一起落盘的快照
- **checkpoint 库是 SQLite，四张表**：`checkpoints` / `writes` / `store` /
  `store_migrations`
- 同目录下的 `.langgraph_checkpoint.1~3.pckl` / `store.pckl` / `store.vectors.pckl`
  **全是 6 字节的空文件**——checkpoint 与 store 都已由 SQLite 接管，这些是平台留下的空壳
- **`.langgraph_api/` 只出现在工作空间根目录**：本仓库里就是仓库根（默认工作空间
  就是仓库根），`.gitignore` 已忽略它。换个工作空间 = 换一份索引和一份历史会话，
  原目录的会话不会跟过去
- **索引落盘与运行时状态之间有短暂窗口**：`.langgraph_ops.pckl` 是刷盘后的快照，
  `POST /threads/search` 返回的是运行时状态。实测见过 pickle 33 条 / API 返回 34 条，
  过一会儿自动对齐（最终两边都是 33）。这不是数据不一致，不用修
- **删会话会连带删掉 checkpoint**（2026-11-14 实测）：平台的 `Threads.delete`
  （`langgraph_api/grpc/ops/threads.py:648-650`）在用自定义 checkpointer 时会补一句
  `checkpointer.adelete_thread()`，把 SQLite 里该 thread 的 checkpoint 一起清掉。
  实测：界面上连删 5 个会话，`POST /threads/search` 从 33 → 28，SQLite 里的 thread 数
  从 102 → 98，**没有产生新的孤儿**

**状态读取链路（点开历史会话时消息从哪来）**

```
前端点会话 → store.selectThread(id)
  → GET /threads/{id}/state
  → langgraph_api/api/threads.py:223        get_thread_state
  → langgraph_api/grpc/ops/threads.py:1012  Threads.State.get
        ├── Threads.get(conn, tid)         → 索引：会话在不在 + metadata + config + graph_id
        └── checkpointer.aget_iter(config) → SQLite：checkpoint
  → graph.aget_state(config)  → 最新 checkpoint + 未合入的 writes 拼回完整 state
  → 前端 restoreMessages()   → 摊平成可渲染结构
```

- **分工**：索引只回答「这个会话存在吗」，消息本体一律走 checkpointer（= 我们的 SQLite）。
  索引里的 `values.messages` 是**冗余副本**，不参与这条读取路径
- **checkpoint + writes 是两段式**（`langgraph/checkpoint/base/__init__.py:147`
  的 `pending_writes`）：`checkpoints` 表存「已提交的状态快照」，`writes` 表存快照之后
  每个节点新写入的 channel 值，`aget_state` 把两者拼起来。实测全库 1321 个 checkpoint
  里只有 140 个的 `channel_values` 带 `messages`——**不是消息没存，是大部分消息还挂在
  writes 上**。某会话 63 个 checkpoint 全都没有 messages，writes 里有 18 条消息写入，
  API 照样返回这 18 条
- **实测对账**：拿某会话比对 API 返回与 SQLite `writes` 里的消息 id，**18 条逐条对齐、
  顺序一致**
- **子 agent 的对话另存一格**：`checkpoints` 有 `checkpoint_ns` 列，主图是 `''`，
  子 agent 是 `tools:<uuid>`（实测 76 个 checkpoint 落在 `tools:` 命名空间）

**孤儿 checkpoint（索引没了、checkpoint 还在）**

- **现象**：实测 SQLite 里有 98 个 thread 的 checkpoint，索引里只有 28 个——
  **76 个 thread 的内容完好、平台却 404 认不出**（`GET /threads/{id}/state` 报
  `Thread or assistant not found.`）。界面上看不到、也读不出来，但**占着磁盘**
- **成因**：后端启动时若 ops pickle 加载失败，平台**直接删掉重建**——
  `langgraph_runtime_inmem/database.py:167-184` 里 `GLOBAL_STORE.load()` 抛异常就
  `os.remove(OPS_FILENAME)`。触发条件是「代码变了导致 pickle 里的类引用对不上」：
  重命名/移动类、改类结构、升级框架。重建后索引里只剩**之后新建或再访问**的 thread，
  之前的全部变成孤儿
- **实测到的形态**：孤儿按最后活动时间成簇分布（2026-10-19 5 个、10-22 38 个、
  10-24 1 个、10-26 11 个、11-01 21 个），每簇边界对应一次「索引被重建」；
  在册会话与孤儿在时间上交错。本仓库 2026-10-22 的子包重构
  （`group stupid_code modules into subpackages`）就是一次实例
- **清理不了**：孤儿不在索引里 → 删会话的级联清理够不着它们，平台也不提供
  「按 checkpoint 清理」的端点。要清只能自己动 SQLite（`delete from checkpoints where
  thread_id = ...` 之类），**别手写 SQL 删在册会话的数据**
- **判断口径**：出现「会话在库里但界面上没有 / 点了报 404」，先查它是否在索引里；
  不在索引 → 就是孤儿，属于索引被重建的历史遗留，不是数据损坏

## 9. 常见问题

**改了后端代码没生效**
`scode` 固定传 `--no-reload`，改代码要重启 scode。

**前端连的是旧服务 / "改了没生效"**
端口被占时 launcher 现在会**直接启动失败**并告诉你怎么查占用进程。查：

```bash
lsof -nP -iTCP:2024 -sTCP:LISTEN
pkill -f "langgraph_cli dev"
```

**启动报"找不到模块"**
`langgraph.json` 里的路径和实际文件位置对不上。挪文件必须同步改它。

**启动报 `ConfigError: 找不到 conf/config.toml`**
`config/` 下模块的 `parents[2]` 层数错了。`config/model.py` 往上两级才是项目根。

**对话历史没了**
`graph/persistence.py` 的 `data` 路径算错，SQLite 落到了别处。检查 `p.DB_PATH`。

**会话列表空了**
跟对话历史是两回事：thread 索引在工作空间的 `.langgraph_api/` 里。**别删那个目录。**

**工作空间选择器点不动 / 报 503**

注意这个端点是 **POST**。用 GET 打过去拿到的是 404 而不是 405——
langgraph 的兜底 Mount 会把「路径匹配但方法不匹配」吃掉。
后端在无图形界面的环境里（Docker、纯 SSH）弹不出系统目录选择框。用下拉里的
「手动输入绝对路径」。若连按钮都没反应，看别的窗口——macOS 上那个目录选择框是
**独立窗口**，不在浏览器里，容易被挡住。

**agent 的写操作落在别的目录**
工作空间是**按消息**生效的：改选择器不影响已经跑完的那一轮，下一条消息才用
新的。另外确认前端确实把 `context.workspace` 发过去了（工作空间为空 =
用后端默认工作空间）。后端日志里可以看这一轮解析到的工作空间。

刷新页面后前端会从 thread 的 `metadata.workspace` 回填；审批卡片挂着时两个
选择器禁用（避免恢复时带着改过的目录/档位）。如果回填后还是空的，检查发消息
时那次 `PATCH /threads/{id}` 是否失败（失败会被静默吞掉，不影响对话）。

**文件跑到了工作空间里的奇怪嵌套目录里**
比如 `<工作空间>/private/var/folders/.../x.txt`。这是模型把**绝对路径**传给了
文件工具，而框架的 `virtual_mode` 把绝对路径当虚拟路径处理（已修：
`_resolve_path()` 会剥掉工作空间前缀）。

**这一轮直接报「工作空间不存在：xxx」**
前端选的目录被删了，或者不是目录。**不会**静默退回默认目录（那等于把代码写
到用户没选过的目录里）。重新选一个就行。

**改了记忆文件，agent 还是读旧的**
记忆是**会话开始时读一次**的（框架机制：记忆块要参与 prompt 缓存）。改了
`AGENTS.md` 或 `~/.scode/AGENTS.md` 之后，当前会话里的 agent 读到的还是
旧内容——**开一个新会话**才会重读。前端记忆面板里改完也一样（面板底部写了
这句话）。换工作空间会重读（`WorkspaceMemoryMiddleware` 把 `memory_contents`
摘掉逼框架重读），但同一个工作空间内不会。

**agent 写了错误的记忆**
按严重程度分三种处理：

| 情况 | 怎么办 |
|---|---|
| 当前会话里刚写错 | 直接告诉 agent「那条记忆是错的」——对话历史里说，本会话有效。但**文件里那条还在**，下个会话又冒出来，还得改文件 |
| 知道是哪一条 | 前端「记忆」按钮 → 删掉那一行 → 保存（**要开新会话**） |
| 不知道哪条错了 | `: > ~/.scode/AGENTS.md`（或项目级那个）整体清空。实测清空和删文件对注入效果完全等价 |

**agent 写记忆本身就要人工确认**（`normal` 和 `manual` 档），所以上面
这些是兜底，不是常态。

**斜杠菜单里没有 skill / 勾了没生效**

按这个顺序查：

1. `GET /admin/skills?workspace=<工作空间>` 返回空 → 那个目录下没有 `SKILL.md`。
   **全局的看 `~/.scode/.agents/skills/`（或 `$SCODE_HOME`），项目级的看
   `<工作空间>/.agents/skills/`**——目录名是 `.agents`，不是 `.skills`。
2. 接口有但菜单里没有 → 前端的工作空间和接口用的不是同一个。菜单跟着**当前任务**
   的工作空间走，换了工作空间要重新取。
3. 勾了但 agent 没用 → 勾选的是「**钉进上下文**」，不是「只允许用这些」。
   没勾的 skill 也在系统提示词的列表里，agent 自己决定要不要 `read_file`。
4. agent 明明该读却没读 → 让它用 `read_file` 读**列表里给的路径**，并且带
   `limit=1000`（默认 100 行太小，多数 `SKILL.md` 都超）。

**agent 看不到 MCP 工具 / 工具没挂上**
按这个顺序查：

1. 后端日志里有没有「MCP 工具已加载：N 个」。没有这一行 = `conf/mcp.json`
   没被读到（文件不存在、或 JSON 语法错误）。
2. 有「MCP 配置不合法」= 配置写错了。错误信息会指出是哪个服务器的哪个字段
   （比如 `type 'stio' 不支持`——手误）。
3. 有「MCP 服务器 'xxx' 连不上」= 那个服务器挂了，其余服务器的工具有效。
   **它不会自动恢复**，要等下次重启（静态注册的代价）。
4. 工具挂上了但 agent 不调 = 看模型有没有别的更顺手的选择；
   直接点名工具名（`mcp__docs-langchain__search_docs_by_lang_chain`）更稳。

**改了 `conf/mcp.json` 没反应**
改完要**重启 `scode`**（工具是建图时静态注册的）。确认改的是**项目根的
`conf/mcp.json`**（不是工作空间里的同名文件），而且 JSON 语法没错。
仓库里没有这个文件时，先从 `conf/mcp.example.json` 复制。

**MCP 工具调用报 "调用失败"**
那不是崩溃，是 `tool_interceptors` 把传输层的失败兜成了 `status="error"` 的
ToolMessage（框架默认会把工具异常直接抛上去，一次网络抖动就让整个 run
变成 internal error）。错误文本里有工具名、服务器名和根因。
模型看到的是「这个工具没调通」，可以换个工具重试——实测过：agent 会重试几次，
最后如实告诉用户「这个 MCP 服务器现在完全不可用」。

**本地脚本 `graph.invoke()` 调 MCP 工具报 `NotImplementedError`**
预期行为：adapter 只提供异步实现，本项目不补同步壳。用 `await graph.ainvoke(...)`
或让 Agent Server 执行。

**启动时打印「工作空间就是后端仓库本身」**
agent 能写 `conf/mcp.json` 和后端源码，这些会在下次启动时执行。按提示用
`SCODE_WORKSPACE=/path/to/project` 指向单独的项目目录。

**前端不弹确认卡片，但命令执行了**
先看档位：是不是传了 `auto`。`auto` 档就是全部放行。

**前端弹了卡片，但点了没反应**
看控制台有没有 422/500。常见原因是 `decisions` 的个数和 `action_requests` 对不上。

**批准后命令还是被拦**
恢复请求里没原样带回档位，或者档位在两次请求之间变了。

**模型自己在对话里问了，没调工具**
这不是拦截，是提示词在起作用。要验证拦截本身，用一条模型不会犹豫的命令
（`manual` 档下 `echo hello` 就够）。

**危险命令没被拦（`normal` 档）**
正常：危险判定是**正则匹配**，命令写法一变就可能匹配不上。宁可漏拦也不误拦。

**shell 里 `python` / `uv` 找不到**
`inherit_env` 没开。

**`execute` 工具调了没反应 / 报 "Execution not available"**
`supports_execution()` 对 CompositeBackend 检查的是 **default** backend，不是 routes。

**建图时报 `NotImplementedError: FilesystemMiddleware does not yet support
permissions with backends that provide command execution`**
有子 agent 声明了 `permissions`，而它的 backend 带 shell。看
`graph/subagent_policy.py` 的 `apply_subagent_policies()`——正常路径下 `permissions`
会被摘出来换成无 shell 的中间件。出现这个报错说明有子 agent 绕过了那层处理。

**`task` 工具里只有 `general-purpose`**
要么 `conf/subagents.toml` 不存在（那就该是这样），要么服务没重启。

**主 agent 老是派给 `general-purpose` 不派给你的子 agent**
`description` 写得不够具体。主 agent 是靠 `description` 判断该派给谁的。

**子 agent 写文件没落磁盘**
如果该子 agent 声明了 `permissions`，它用的是
`CompositeBackend(default=WorkspaceFilesBackend(root_dir=工作空间))`（无路由、无 shell），
文件操作**仍然落真实磁盘**；只是没有 `execute` 工具。没声明 permissions 的子 agent
拿的是主 agent 那套带 shell 的 backend。

---

## 10. 这份文档怎么维护

本文按**能力**组织，不按开发期次。改代码时往对应能力的小节里补，别新开文件。

| 新内容 | 写到哪 |
|---|---|
| 某个能力的机制 / 取舍变了 | §3 对应小节 |
| 实测出来的新事实 | §3 对应小节的「已验证的事实」；平台层的写 §8 |
| 新的坑 | §9 常见问题；还会再踩的写进 §3 对应小节 |
| 还没做的 | §6 已知缺口 |
| 新的硬约束 | `AGENTS.md` 的清单里加一条，这里 §0 的速查表补一行 |

结构照旧（AGENTS.md 要求的那套）：

**做了什么 / 关键取舍 / 踩过的坑 / 已验证的事实**

最后一节最重要——**把踩过的坑固化下来**，别让下一个人重新踩。

## 11. 相关文档

| 文档 | 内容 |
|---|---|
| [`docs/overall-design.md`](../overall-design.md) | 目标架构、前后端契约、安全设计 |
| [`docs/frontend-design.md`](../frontend-design.md) | 前端交互设计 |
| [`docs/plan-then-exec.md`](../plan-then-exec.md) | plan-then-exec 能力：任务清单、持久化与崩溃恢复、压缩对清单可见性的影响 |
| [`docs/learning-path.md`](../learning-path.md) | 框架背景与学习路线 |
| [`stupid_code/API.md`](../../stupid_code/API.md) | 当前实际可用的 HTTP 端点清单（含实测记录） |
| [`stupid_code/README.md`](../../stupid_code/README.md) | 后端启动说明 |
| [`AGENTS.md`](../../AGENTS.md) | 写代码前必看的坑位清单 |
| [`README.md`](../../README.md) | 面向人的项目说明：这是什么 / 怎么跑 / 注意事项 |
