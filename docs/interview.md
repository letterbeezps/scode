# AI Agent 开发面试文档（基于 scode）

> 这份文档面向「拿 scode 去面 AI Agent / LLM 应用开发岗」这一个场景：先把项目里**已经有的**东西讲清楚，再把**没有的、做错的、将就的**东西摆出来，连同改进方案一起讲——面试官最想听的往往是后者。
>
> - 代码事实以仓库当前版本为准（整理于 2026-11-25）。锚点写成 `路径:行号`，行号会漂，符号名更稳。
> - 每个主题都按「结论 → 为什么这么选 → 代码在哪 → 可以被追问什么」组织。**没把握的数字和结论不要背，去看对应代码。**
> - 深挖细节的权威来源：`docs/backend/backend.md`（现状 + 已验证的事实）、`AGENTS.md`（31 条硬约束）、`docs/overall-design.md`（目标契约）。

---

## 0. 开场：怎么介绍这个项目

### 一句话

一个网页版的 code agent：后端用 LangChain Deep Agents + LangGraph 搭 agent 图，前端是独立的 React SPA；它能在你指定的项目目录里读写文件、跑 shell 命令、调子 agent 和 MCP 工具，危险操作和「需要拍板的事」会挂起等人确认。

### 30 秒版

> 我做了一个类似 Claude Code / Cursor Agent 的网页版编程 agent。后端基于 LangGraph 的 Deep Agents，核心工作是把框架当成一个「中间件栈」来扩展：模型切换、工作空间、权限确认、长期记忆、技能、上下文压缩、人工确认，每一块都是一个中间件。前端是一个独立的 React SPA，用 SSE 同时订阅两路流来展示实时输出、思考和工具调用。项目里我重点解决的是三类问题：agent 的安全边界（真实磁盘 + 本机 shell 下的权限控制）、人机协作（审批、提问、验收标准三种挂起流程），以及上下文工程（压缩、记忆、prompt 缓存）。

### 2 分钟版（按「问题 → 取舍 → 验证」讲）

1. **问题**：让 agent 真改代码，就必须给它真实的磁盘和 shell；一旦给了 shell，文件权限就没有意义（shell 能绕过任何路径限制）。所以安全边界不能靠提示词，只能做在工具层和挂起流程上。
2. **做法**：文件工具走 `CompositeBackend` 路由，锁在工作空间内；shell 命令走「权限档位 + 人工确认中间件」；只读的子 agent 干脆不给它 shell（框架硬规则：backend 能跑命令时不接受 `permissions`）。
3. **取舍**：`normal` 档的危险判定是正则，只拦已知模式——它是降噪过滤器，不是安全边界；要确定性就用 `manual` 档每条命令都问。
4. **人机协作**：除了框架自带的审批，我自己写了两种挂起——`ask_user`（模型问用户问题，挂在 `after_model` 上，保证同轮的其它工具不会被执行两遍）和 `/goal`（先把用户的含糊目标起草成可核验的验收标准，用户审完再开工，收尾时由独立的 grader 逐条验收）。
5. **上下文工程**：长期记忆是两个 Markdown 文件（项目级 + 用户级），有长度上限；历史压缩接管了框架的摘要中间件，让摘要用当前选中的模型，并把任务清单确定性地拼回摘要。
6. **验证方式**：没有自动化测试，靠真实图 + 真实模型抓证据——比如直接抓 `ChatAnthropic` 的入参看系统提示词最终长什么样。

### 项目规模（可以报的数字）

| 项 | 数字 |
|---|---|
| 后端 Python | 约 8200 行 |
| 前端 TS/TSX | 约 9900 行 |
| 后端依赖 | deepagents 0.7.28、langchain 1.4.6、langgraph 1.2.16、langgraph-api 0.16.1、langchain-mcp-adapters 0.3.2、mcp 1.30.0 |
| 前端依赖 | React 19、Vite 8、TypeScript 6、Zustand 5、Tailwind 4 |
| 测试 / CI | **没有**（面试要主动说，见 §4.2） |

---

## 1. 项目全景

### 1.1 架构

```mermaid
flowchart LR
  subgraph Browser["浏览器：Vite + React 19 + Zustand"]
    UI["pages / components"]
    Store["conversationStore<br/>taskStore / settingsStore / uiStore"]
    Norm["api/events.ts<br/>归一化器"]
    SSE["api/sse.ts<br/>fetch + 手动解析 SSE"]
  end

  subgraph Server["langgraph dev @ 127.0.0.1:2024"]
    Platform["langgraph-api 平台<br/>runs/stream · threads/state · checkpointer"]
    Admin["/admin：Starlette app<br/>threads 删除 · models · memory · skills · workspaces/pick"]
    Graph["create_deep_agent()"]
    MW["中间件栈<br/>模型切换 → 工作空间 → 权限档位 → 压缩 → 技能 → ask_user → 清单 → 记忆 → HITL"]
    Sub["子 agent：reviewer / fixer / summarizer"]
  end

  subgraph Local["本机"]
    WS["工作空间（运行期参数）"]
    Mem["~/.scode/memory.md<br/>工作空间/.scode-memory.md"]
    Sk["skills 目录"]
    MCP["MCP 服务器"]
    DB["SQLite + .langgraph_api 索引"]
  end

  UI --> Store --> Norm --> SSE -- "POST /threads/{id}/runs/stream" --> Platform
  Platform --> Graph --> MW
  MW --> Sub
  MW --> WS
  MW --> Mem
  MW --> Sk
  MW --> MCP
  Platform --> DB
  UI -- "/admin/*" --> Admin
```

仓库形态：根目录 `pyproject.toml` 只管后端，`web/` 是完全独立的 pnpm 项目。后端改动必须重启，监听 `127.0.0.1:2024`；前端 `pnpm dev` 在 5173，`/api/*` 代理到后端。

### 1.2 一次 run 的生命周期

1. **发起**：前端 `streamRun()`（`web/src/api/run.ts:82`）POST `/threads/{id}/runs/stream`，请求体里有 `input.messages`、`stream_mode: ["updates", "messages"]`、`on_disconnect: "continue"` 和 `context`（workspace / permissions / model / skills）。
2. **context 过滤**：平台按建图时的 `context_schema=RunContext` 过滤，没声明的键会被丢掉；Python 侧 `runtime.context` 是 `RunContext` 实例（`stupid_code/graph/run_context.py:23`）。
3. **`before_agent` 链**上各做各的事：权限档位写进图状态（`graph/permissions.py:90`）；校验工作空间并刷新缓存（`graph/workspace.py:341`，必须排在记忆中间件前面，两者共用同一份缓存）；`/goal` 的起草、审阅两个节点（`graph/goal_flow.py:129`、`:214`，必须排在框架 `RubricMiddleware` 前面）；记忆重读（`graph/memory.py:140`）；grader 的 `before_agent`。
4. **模型调用**（`wrap_model_call`，由外到内）：切换模型（`graph/model_switch.py:117`）→ 工作空间提示词（`graph/workspace.py:361`）→ 压缩判断（`graph/compaction.py:274`）→ 清单 / 验收标准提示词块 → 技能 → 缓存断点。
5. **`after_model`**：这一轮调了 `ask_user` 就在这里挂起（`graph/ask_user.py:354`）；框架的 HITL 也在这里挂起等审批。
6. **工具节点**（`wrap_tool_call`）：子 agent 会话绑定（`graph/subagent_trace.py:155`）→ 清单镜像落盘（`graph/todo.py:126`）→ 重复失败拦截（`graph/repeated_calls.py:196`）→ 真正执行。
7. **收尾**（`after_agent`）：有 rubric 时 grader 逐条验收，不通过就注入反馈跳回模型。
8. **前端归一化**：`createEventNormalizer()`（`web/src/api/events.ts:342`）把两路流合成 `token / thinking / tool_call / tool_result / todos / interrupt / ask_user / goal_review / subagent_session / error / end`。

### 1.3 什么在「建图时」定死，什么在「运行期」决定

这是这个项目里最值得讲的一张表，因为大量坑都来自「以为能运行期改，其实是建图时定的」。

| 类别 | 内容 | 想改怎么办 |
|---|---|---|
| 建图时定死 | 默认模型、系统提示词本体、中间件栈及顺序、harness profile、子 agent 配置（`conf/subagents.toml`）、MCP 工具（`conf/mcp.json`）、压缩阈值（按启动模型的上下文窗口算，`graph/compaction.py:360`）、grader 模型（`graph/agent.py:63`） | 重启后端 |
| 运行期参数（随请求走 `context`） | `workspace` / `permissions` / `model` / `skills` | 每条消息可以不同 |
| 按 thread 粘滞的图状态 | `rubric`、`todos`、权限档位记录、`scode_goal_draft`、`scode_subagent_sessions` | 跟着会话走，刷新 / 重启都在 |
| 全局 | 用户级记忆、全局 skills、模型偏好（浏览器 localStorage） | 不按会话区分 |

### 1.4 建图入口的关键装配

`stupid_code/graph/agent.py:65` 的 `create_deep_agent()`：

- `system_prompt=` 传进去的就是模型看到的几乎全部系统提示词——deepagents 0.7.x **不再垫底内置提示词**，行为准则要自己写全（`stupid_code/config/prompts.py`）。
- `context_schema=RunContext`、`state_schema=SubagentSessionState`（给子 agent 会话 transcript 开的状态通道）。
- `backend=`：真实磁盘 + 本机 shell。
- `tools=`：MCP 工具，建图时静态注册。
- `subagents=[apply_goal_flow_policy(apply_model_switch_policy(apply_subagent_policies(spec, ...)))]`：三层策略逐层套在子 agent 规格上。
- **不能传** `checkpointer` / `store`（平台会抛 ValueError）、**不传** `skills=`（会让技能块跑到记忆块后面，破坏缓存断点）。

---

## 2. 主题深挖

每个主题：面试官常问什么 → 怎么答 → 代码锚点 → 追问点。

### 2.1 框架选型与中间件架构

**Q：为什么用 LangGraph / Deep Agents？为什么不用自己写 ReAct 循环？**

- agent 的本质是「模型 ↔ 工具」的循环，自己写一个 while 循环不难；难的是挂起 / 恢复、持久化、人工确认、子 agent、上下文压缩这些横切能力。LangGraph 把它们做成了图 + checkpointer + `interrupt()` 的原语，Deep Agents 在上面提供了现成的文件 / shell / 子 agent / 摘要中间件。
- 代价：框架还在 0.x，迭代快、行为隐式，需要读源码。这个项目里大量工作是在「驯服」框架而不是「使用」框架——这本身就是很好的面试素材。

**Q：中间件是什么？洋葱模型怎么理解的？**

每个中间件可以挂这些钩子：`before_agent` / `after_agent`（整轮）、`wrap_model_call`（包住模型调用）、`after_model`（模型输出之后、工具执行之前）、`wrap_tool_call`（包住工具调用）。`wrap_*` 是洋葱——**中间件列表里越靠前越外层**，`handler` 调下去才到内层。

- 所以模型切换中间件必须排最前（`graph/agent.py:146`）：内层的缓存断点、记忆中间件看到的是已经换过的模型。
- `after_model` 钩子按中间件顺序串成独立节点，前一个的返回值先写进状态、后一个才读得到——`/goal` 的起草和审阅**必须拆成两个中间件**就是这条规则导致的（`graph/goal_flow.py:103`、`:182`）。

**Q：deepagents 怎么合并中间件的？你踩过什么坑？**

按 `.name` 合并：名字撞上已有槽位就**原地替换**，不撞就**多挂一份**。框架对自己的中间件返回公开别名，对子类返回类名，所以想让子类「顶掉」框架自带的那一份，必须显式覆盖 `.name`：

- 压缩中间件报成 `SummarizationMiddleware.serialized_name`（从框架问出来，不写死；`graph/compaction.py:122`）。
- 清单中间件报成 `TodoListMiddleware.__name__`（`graph/todo.py:61`）。
- 不覆盖的后果是静默的：两份摘要中间件同时跑会重复压缩；两份清单中间件会注册两个 `write_todos`，工具 schema 里出现重名项。

一个细节可以讲：取别名时不能写 `SummarizationMiddleware.name`——那是 property 对象本身，不是字符串，合并键永远对不上（`graph/compaction.py:128`）。

**Q：`mode="fork"` 的子 agent 有什么特殊的？**

fork 会继承父 agent 的**全部中间件**。后果是父级的模型切换、`/goal` 流程都会被带进子图——子 agent 配了自己的模型却被父对话的模型覆盖。解法：往 fork 子 agent 的规格里塞一个**同名但禁用**的实例顶掉继承来的那个（`apply_model_switch_policy()`，`graph/model_switch.py:150`；`apply_goal_flow_policy()`，`graph/goal_flow.py:379`）。`isolated` 子 agent 不继承，不受影响。

### 2.2 状态、持久化与任务参数

**Q：对话状态存哪？**

图状态由平台的 checkpointer 落盘：`langgraph.json` 里配了 `graph/persistence.py` 的 SQLite 工厂，数据在 `stupid_code/data/langgraph.db`。另有 `.langgraph_api/.langgraph_ops.pckl` 是 thread 索引（会话列表的来源）。**持久状态分两处，缺一不可**：删了 ops 索引，平台重启后认不出已有 thread，checkpoint 明明在库里却取不出来。

**Q：为什么不用 `create_deep_agent(checkpointer=...)`？**

`langgraph dev` 下持久化由平台接管，自己传会直接抛 ValueError。`store` 同理（目前配了但零调用——记忆走文件，因为文件人能看、人能手改）。

**Q：任务参数为什么放 `context` 而不是 `configurable`？**

- `workspace` / `permissions` / `skills` / `model` 是**任务级**的：同一个 thread 里前后两条消息可能针对不同目录、不同 skill。全局存不行。
- `context` 配合 `context_schema=RunContext` 是强类型的，平台会按 schema 过滤；`configurable` 是无类型字典，按字符串键取，容易拼错。
- 同一请求不能同时带 `context` 和 `config.configurable`（并存 400）。`thread_id` 由调用方放 URL，不要自己塞进 `configurable`。
- **恢复挂起的运行时这些参数要原样带回去**：前端三套恢复函数（`resumeRun` / `resumeAskUser` / `resumeGoalReview`，`web/src/api/run.ts:161` 起）都带同一份 `context`。

**Q：前端怎么管理任务级参数？**

`taskStore` 按 `threadId` 存，threadId 为空时读写 `draft`；`createThread()` 时 `adoptDraft()` 固化到新 thread 并重置 draft（`web/src/store/taskStore.ts:91`）。设置本身只在内存里，刷新后从 thread metadata 回填（`hydrate`，`taskStore.ts:71`；`conversationStore.ts:80`）。`model` 不是任务级的，它是全局偏好（localStorage），但每次 run 仍随请求走。

### 2.3 工具后端与权限边界

**Q：agent 怎么访问文件系统和 shell？**

`graph/backend.py` 构造 `CompositeBackend`：默认路由是 `LocalShellBackend`（真实磁盘 + 本机 shell），`/user-memory/`（`~/.scode/`）和 `/user-skills/`（`~/.scode/.agents/skills/`）是工作空间之外的两条路由。`execute` 默认超时覆盖成 600 秒（框架默认 120 秒，不够跑 `pnpm build`），模型可以用 `timeout` 参数单独调，上限 3600 秒。

**Q：权限是怎么做的？三层各管什么？**

| 层 | 管什么 | 在哪 |
|---|---|---|
| 路径路由 | 文件工具只能看到工作空间内的路径（外加两条显式路由） | `CompositeBackend` 路由 |
| `interrupt_on` | 哪些工具调用要先问人：`execute`（按档位）、`delete`、非只读 MCP 工具、写记忆文件 | `build_interrupt_on()`，`graph/permissions.py:389` |
| 权限档位 | `manual` 每条命令都问；`normal` 只拦命中危险正则的；`auto` 不打断 | `permission_level()`，`graph/permissions.py:110` |

**必须主动交代的局限**（都在 `docs/backend/backend.md` §6 里）：

- shell 不受路径限制——工作空间只是「默认在哪干活」，不是沙箱。
- 危险判定是正则（`graph/permissions.py:49`），`rm --recursive --force` 这种等价写法匹配不上。
- `delete` 在 `normal` 档不拦（删目录是递归的，等价 `rm -rf`）。
- 用户在卡片上改过的命令不再过危险判定。
- `/user-skills/` 本意是只读入口，但 `FilesystemBackend` 没有只读开关；`/user-memory/` 覆盖整个 `~/.scode/`。这两条路由下只有记忆文件本身受 HITL 保护。

**Q：为什么「声明了 `permissions` 的子 agent 没有 shell」？**

框架硬规则：backend 支持命令执行时，`FilesystemMiddleware` 不接受 `permissions`——shell 能绕过任何文件权限，两者共存等于假装有权限控制。所以 `reviewer` 这种只读子 agent 被换成无 shell 的磁盘 backend，并且不继承 MCP 工具（`graph/subagent_policy.py:55`）。面试时这句话要点出来：**权限必须做在工具层，而且要跟「能不能跑命令」一起设计**。

**Q：HITL 的恢复有什么硬约束？**

- 恢复时 `when` 谓词会**再跑一次**，所以判定依据要记在图状态里，不能读客户端回传的值——档位变了结论就变了，「批准后变成要拦」会永远批不掉（`PermissionLevelMiddleware`，`graph/permissions.py:90`）。
- `decisions` 的个数必须和挂起时的 `action_requests` 一样多，否则框架直接抛错。
- reject 的理由字段叫 `message`，不是 `feedback`。
- 前端必须原样带回 `context.permissions`（审批挂起期间档位选择器禁用）。

**Q：哪些操作要人工确认，为什么？**

- `execute`：`normal` 拦已知危险模式，`manual` 每条都拦；允许 `edit`（改完再执行）。
- `delete`：只在 `manual` 拦——删文件是 code agent 的日常，`normal` 拦太吵。
- 非只读 MCP 工具：只在 `manual` 拦。MCP 的行为由服务器定义，没有可复现的危险模式。
- 写长期记忆：`normal` 和 `manual` 都拦。理由值得背下来：**代码写错当场能改，记忆写错会一直影响后面每个会话，而且没人知道它是什么时候写错的**。判据只看路径、纯字符串不碰文件系统（`is_memory_path()`，`graph/permissions.py:218`）。

### 2.4 工作空间

**Q：工作空间是运行期参数，怎么做到一张图服务不同目录？**

根目录是 property，走 contextvar + 缓存（`current_workspace()`，`graph/workspace.py:207`）。几条规则：

- 文件系统操作必须在线程里做（框架装了 blockbuster，事件循环里直接做同步 IO 会抛错）。
- 不合法就失败，不静默退回默认目录；`WorkspaceError` 继承 `ValueError`（`graph/workspace.py:33`）。
- 没选工作空间 = 用后端默认工作空间，不是拒绝一切。
- 每轮开跑前重新校验一次（`WorkspaceMiddleware.before_agent`，`graph/workspace.py:341`）；记忆中间件排在它后面，用同一份缓存决定从哪读记忆。
- 绝对路径要对 `resolved` / `given` 两种形态剥前缀。

**Q：目录选择怎么做？**

系统原生弹窗：`POST /workspaces/pick`（`stupid_code/admin/workspaces.py:192`），macOS / Linux / Windows 各一套实现（`:72` / `:110` / `:142`）。后端不提供「列目录」接口——避免把目录树暴露成一个可枚举的 HTTP 面。无图形界面时前端有手动输入兜底。

### 2.5 长期记忆

**Q：长期记忆怎么实现的？**

`middleware=build_memory_middleware()` 挂 `MemoryMiddleware` 的子类（`graph/memory.py:267`），不用 `create_deep_agent(memory=...)`——框架那份是英文模板、不截断、换工作空间不重读。本项目四条规则：

- 两个作用域：项目级 `<工作空间>/.scode-memory.md`、用户级 `~/.scode/memory.md`。
- 文件不自动创建；中文模板；注入上限 8000 字，超出保留头 2/3 + 尾 1/3（`graph/memory.py:36`、`:231`）——只截断注入的内容，磁盘文件不动。
- 换工作空间时重读；同一工作空间内只在会话开始时读一次（记忆块参与 prompt 缓存，每轮重读会让缓存失效）。
- 写记忆走人工确认（见 §2.3）。

**Q：为什么用文件不用向量库？**

量小、要人能读能改、全量进 prompt 能吃缓存。只有记忆量大到塞不进上下文时才值得上检索——这是可以跟面试官讨论的取舍点（见 §4.4）。

### 2.6 Skills

**Q：技能是怎么加载的？**

两个作用域：全局 `~/.scode/.agents/skills/`、项目级 `<工作空间>/.agents/skills/`。全局是固定路径，项目级跟着运行期工作空间走（`GLOBAL_SKILL_SOURCES`，`graph/skills.py:35`；`build_skills_middleware()`，`graph/skills.py:290`）。

- 用户勾选的 skill 的 `SKILL.md` **全文钉进对话历史**（pin），不是放进系统提示词。
- pin 在重读时写：同一工作空间 + 同一选择不重读、不重复 pin。
- **取消勾选不会把已钉内容拿掉**（框架的 pin 语义是追加）——已知的将就。
- 系统提示词里的技能清单换成中文，工具描述用框架的。

### 2.7 MCP

**Q：MCP 怎么接的？**

- 协议一行不手写，全交给 `langchain-mcp-adapters` / 官方 `mcp` SDK（`load_mcp_tools()`，`graph/mcp.py:86`）。
- 工具名固定 `mcp__{服务器}__{工具}`，不用 adapter 的 `tool_name_prefix`。
- 建图时**静态注册**：改 `conf/mcp.json` 要重启；建图时连服务器是同步阻塞的，限时 12 秒（`graph/mcp.py:48`），连不上只是少几个工具，后端照常起。
- MCP 工具只有异步实现；只读子 agent 不继承 MCP 工具。
- 安全姿态：只配信任的服务器（stdio 服务器会在启动时执行命令），`conf/mcp.json` 不入库。
- 「只读」的判定靠工具自报的 `readOnlyHint`（`_is_read_only_mcp_tool()`，`graph/permissions.py:353`）——这一点在面试里要主动承认是弱保证。

### 2.8 子 agent

**Q：子 agent 怎么配置和隔离？**

`conf/subagents.toml` 声明（reviewer 只读审查 / fixer 写前确认 / summarizer 结构化输出）。`apply_subagent_policies()` 统一收紧：

- 继承父级 `interrupt_on`（所以 fixer 这类子 agent 执行命令同样会挂起）。
- 声明了 `permissions` 的换成无 shell 的 backend，且不继承 MCP 工具。
- fork 子 agent 顶掉继承来的模型切换和 `/goal` 流程（§2.1）。
- 模型切换只作用于主 agent，子 agent 用各自配置里的模型。

**Q：子 agent 的过程怎么给前端看的？为什么不用流？**

deepagents 的 `task` 工具内部用 `subagent.invoke()`，**不产生流**——子 agent 侧写 custom 事件能成功，但父图收不到。所以走框架的自定义 state 通道：

- 子 agent 侧 `SubagentTranscriptMiddleware` 在 `after_agent` 里把整轮历史写进通道，用临时键（子 agent 拿不到父图的 tool_call_id）（`graph/subagent_trace.py:120`）。
- 父图侧 `SubagentSessionBinder` 在 `wrap_tool_call` 里从 task 返回的 `Command.update` 捞出来，用父图那条工具调用的 id 重新编组（`graph/subagent_trace.py:155`）。
- 通道名 `scode_subagent_sessions`，**不能用 `PrivateStateAttr`**（会被 schema 排除，前端读不到）。
- 前端从 `updates` 的节点更新里解析（`parseSubagentSessions()`，`web/src/api/events.ts:296`），刷新后从 `/threads/{id}/state` 还原。
- **保留框架原生 `task` 工具**，别注册同名工具（会报 `Unknown tools`）。

### 2.9 任务清单

**Q：任务清单怎么做的？**

`TodoFileMirrorMiddleware`（框架 `TodoListMiddleware` 的子类，`graph/todo.py:103`）：

- deepagents 0.7.28 **不默认带**清单中间件（只有 openai-codex 的 harness profile 会自己挂），所以必须显式加，否则模型没有 `write_todos`。
- 清单写进图状态的 `todos` 键，随 checkpoint 落盘——**运行崩了清单也还在**，前端从 `/threads/{id}/state` 的 `values.todos` 还原（`restoreTodos()`，`web/src/store/conversationStore.ts:426`）。
- 另有一份镜像写到 `<工作空间>/.scode/todos.json`，写失败不打断运行（`_mirror()`，`graph/todo.py:146`）。镜像的粒度是工作空间，同一工作空间开两个会话会被后写的盖掉。
- 系统提示词换成中文，明确「没干完别标完成」「三步以内不用写」。

### 2.10 上下文工程

**Q：上下文太长怎么办？**

`CompactionMiddleware` 接管框架的摘要中间件（`graph/compaction.py:244`），四个决定：

- `.name` 报成框架那一份的公开别名，**原地顶掉**自带的那份。
- 用公开扩展点 `summarizer=` 接管摘要调用，让摘要用**当前选中的模型**（`_RuntimeSummaryRunnable`，`graph/compaction.py:170`）。不用 `RunnableLambda` 包同步函数——异步路径会把它丢进线程池，`get_config()` 依赖 contextvar，跨线程拿不到，就静默退回默认模型。
- 用户发 `/compaction` 强制压缩；判断只看最后一条用户消息（否则命令留在对话里，下一轮会再压一次，`graph/compaction.py:158`）。
- **把当前任务清单确定性地拼进摘要**（`_finalize()`，`graph/compaction.py:202`）：`write_todos` 的工具返回只在第一次压缩前存在于消息里，压一次就没了；清单从图状态 `state["todos"]` 取，经 contextvar 传给摘要器——同一实例被所有会话并发使用，实例属性会串（`CURRENT_TODOS`，`graph/compaction.py:65`）。

**Q：prompt 缓存怎么考虑的？**

- `MemoryMiddleware` 把 `cache_control` 打在它当时看到的最后一块上，所以「记忆块要在最后」是块序设计的目标；追加提示词块的中间件都要排在记忆中间件前面。
- 实际块序（真实图抓的，`graph/agent.py:119` 的注释和 `docs/backend/backend.md` §3.24）：作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 验收标准 → 长期记忆 → 技能库。技能块因为 deepagents 的槽位替换规则落到了记忆块后面，在断点之外、每轮不进缓存——一个有意识的取舍（改 `.name` 会让子 agent 失去 skill）。
- 缓存断点只在 anthropic 协议下生效。

### 2.11 模型切换与思考

**Q：运行期切模型怎么做的？为什么用中间件而不是重建图？**

重建图会丢状态、拖慢启动，而一张图要服务所有会话。`ChatModelSwitchMiddleware` 在 `wrap_model_call` 里把 `request.model` 换掉（`graph/model_switch.py:117`）：

- 读 `request.runtime.context.model`——`ModelRequest.runtime` **没有 `.config`，但有 `.context`**（实测确认过，`Runtime` 的字段里没有 `config`）。
- 只有摘要路径（拿不到 Runtime）才用 `langgraph.config.get_config()` 读平台镜像的 `configurable`。
- 切换中间件排在最前（最外层）。
- 只作用于主 agent；fork 子 agent 用禁用实例顶掉。
- 摘要也走同一个解析入口（`resolve_selected_model()`，`graph/model_switch.py:75`）。
- 局限：不换 harness profile、不换摘要阈值、选了不存在的模型会静默退回默认模型（只有后端日志有 warning）。

**Q：模型的思考过程是怎么展示的？**

两样东西缺一个就静默失效：思考预算在 `[models.thinking]` 按 `"供应商名:模型名"` 配（只有 anthropic 协议支持，`openai` 配了直接报错）；供应商私有开关在 `[models.providers.*.extra_body]`。MiniMax 带工具时不给 `interleaved_thinking`，思考会被静默丢掉——不报错，响应里就是没有 thinking 块。前端 `thinkingOf()` 同时认 `thinking` 块和标准的 `reasoning` 块（`web/src/api/events.ts:109`）。

### 2.12 人机协作：三种挂起

项目里有三种中断，都走 `__interrupt__`，靠载荷里的 `type` 区分，恢复时发三套不同的 `command.resume`（`web/src/api/events.ts:169`、`:207`、`:248`）：

| 中间件 | 挂在哪个钩子 | 恢复载荷 | 用途 |
|---|---|---|---|
| HITL（框架） | `after_model` | `{decisions: [...]}` | 这次工具调用放不放行 |
| `ask_user` | `after_model` | `{type: "ask_user", answers: {...}}` | 模型问用户问题 |
| `/goal` 审阅 | `before_agent` | `{type: "goal_review", action, criteria}` | 审阅验收标准 |

**Q：`ask_user` 为什么挂在 `after_model` 而不是做成普通工具？**

工具节点执行时同一轮的其它工具调用会一起执行。如果把「问用户」放进工具体，跟它并排的其它工具**已经跑掉了**；挂起恢复时工具节点整体重跑——那些工具会被执行第二遍，`execute` 会真的在本机再跑一遍命令。挂在 `after_model` 时模型这一轮的工具**一个都还没执行**，恢复时只有那个节点重跑。

配套的三个细节：

- **别摘掉 AIMessage 里的 `ask_user` 调用**：留着它，框架的路由才会跳回模型节点、模型带着答案继续干活；摘掉循环当场结束，答案躺在工具结果里没人看。
- 工具注册成中间件的工具而不是 `create_deep_agent(tools=)`，isolated 子 agent 就不会继承它。
- 一轮里多个 `ask_user` 调用时，题目 id 要在合并后跨调用重排——各自归一时都从 `q1` 开始，直接接起来会撞 id，前端按 id 存答案就会有一道题被覆盖（`assign_ids()`，`graph/ask_user.py:116`）。
- 用户可以「让它自己决定」——答案表留空，后端告诉模型用户没有回答。

**Q：`/goal` 流程是什么？为什么要它？**

用户说「把登录做一下」，agent 自己理解的「做完了」和用户想的往往不一样。`/goal` 把这件事前置：

1. 用户输入 `/goal <目标>`。
2. **起草**：`GoalDraftMiddleware` 起一个只读的侦察 agent（`create_agent` + 只有四个只读工具，写工具根本不注册，没有 shell；`graph/goal_scout.py:95`）去读代码，把目标补成「哪个模块、改完应该是什么行为」，并起草验收标准。
3. **审阅**：`GoalReviewMiddleware` 挂起，前端出卡片（`web/src/components/chat/GoalReviewCard.tsx`）。用户可以接受 / 直接改 / 附反馈打回重写，最多 3 轮（`MAX_REDRAFT_ROUNDS`，`graph/goal.py:229`）。
4. **执行**：`GoalContextMiddleware` 把目标和验收标准注入主 agent 的系统提示词（`graph/goal.py:117`）——框架的 `RubricMiddleware` 只把 rubric 喂给 grader，主 agent 自己看不到，等于拿错尺子量自己的活。
5. **验收**：收尾时独立的 grader 按 rubric 逐条验收，不通过就注入反馈返工，最多 3 轮（`graph/agent.py:63`）。

这里能讲的技术点（每条都是踩出来的）：

- **两个中间件必须拆开**：`before_agent` 是独立的图节点，合成一个的话挂起时返回值根本没写进状态，恢复时只能重新起草——用户审的是第一版，定稿的却是第二版。
- **顺序不能换**，且必须排在框架 `RubricMiddleware` 前面（它要看到新 rubric 才会重置评分簿记）。
- **一个节点里可以多次调 `interrupt()`**，框架按调用顺序匹配恢复值。恢复时循环会把上次的恢复值**重放**一遍，所以同一份反馈会起草两次——用实例级缓存按（目标, 反馈）复用（`_redraft_cache`，`graph/goal_flow.py:210`）。
- **接受 / 修改时前端必须回传 `criteria`**：重放会重新起草，不回传的话定稿的是用户没看过的那一版。
- **rubric 只有 `/goal` 能写**：前端**不随 run 送 `rubric` 键**。送 `null` 等于显式清除——用户刚点完头、下一条消息就把验收关了。省略这个键才是「不碰」。

### 2.13 失败处理

**Q：agent 死循环怎么办？**

`RepeatedCallMiddleware`（`graph/repeated_calls.py:172`）：同一个工具、同一组参数连续返回 `status="error"` 到 3 次（`DEFAULT_THRESHOLD`，`graph/repeated_calls.py:22`）就不再执行，返回一段提示让模型换思路。三个设计点：

- **只数连续的**：中间成功过一次就重新数——失败之后换参数再试是正常行为，不能拦。
- 参数签名要 `sort_keys=True`：参数顺序不同、内容相同的调用是同一个签名。
- 拦截消息自己也是 `status="error"`，不排除的话它会把自己算成一次失败，计数越滚越大（实测：拦一次之后每次都拦）。HITL 的拒绝同理，按「不连续」处理。

**Q：框架异常怎么处理的？**

平台会把异常屏蔽成 `{"error": "...", "message": "An internal error occurred"}`，前端把 `error` 和 `message` 拼起来显示（`web/src/api/events.ts:577`）。这还不够——见 §4.6 的改进。

---

## 3. 前端深挖

### 3.1 通信层

**Q：SSE 为什么用 fetch 手动解析而不用 `EventSource`？**

`EventSource` 只支持 GET，不能带自定义 header；这个项目要 POST（带 `context`、`command.resume`）。`SseParser` 维护跨 chunk 的解析状态，处理 `event` / `data` / `id` 行（`web/src/api/sse.ts:24`）。

**Q：为什么要订阅两路流？怎么去重？**

- `updates`：节点级快照。工具调用、工具结果、挂起都在这里，但要等节点跑完才推一次，没有过程感。
- `messages`：模型层的流，文本和思考按块出来。

`messages` 模式给的是**累计快照**不是增量——每条消息带的是「到目前为止」的内容。归一化器存上一份快照，只有「在上一份末尾继续长」的部分才算增量（`fromMessagePartials()`，`web/src/api/events.ts:376`），否则同一段话会被追加很多遍。工具调用用 `seenToolCalls` 按 id 去重；本回合的文本已经从 `messages` 流实时发过，`updates` 里的完整消息就不再发一遍（`web/src/api/events.ts:432`）。

**Q：挂起状态怎么恢复？**

`refreshThread()` 从 `/threads/{id}/state` 加载快照，重建消息、interrupt、ask_user、goal_review、子 agent 会话和清单（`web/src/store/conversationStore.ts:432`）。

### 3.2 断线恢复

`on_disconnect: "continue"` 让后端继续跑，浏览器刷新 / 断网不丢运行。前端的处理（`web/src/store/conversationStore.ts:43`）：

- 发现该 thread 有活跃 run → `startRecoveryPolling()`，每 1.2 秒拉一次 state，10 分钟超时。
- 用模块级 `recoveryGeneration` 计数器作废旧轮询（切会话 / 取消时自增）。
- 真正的流重连 `joinRunStream()` 已有（`web/src/api/run.ts:440`），但主路径是轮询。

### 3.3 前端工程

- 状态：Zustand，`conversationStore` 一个文件 1441 行；`taskStore` 管任务级参数。
- 类型检查只在 `pnpm build` 时跑，`strict` 没开（`noUnusedLocals` / `noUnusedParameters` / `verbatimModuleSyntax` 开着，`web/tsconfig.app.json`）。
- mock 模式：`VITE_USE_MOCK=true` 时在真实 API 函数内部按 `isMockMode` 分支，接口签名不变（`web/src/api/mock/index.ts`）。
- 删会话走后端自建的 `DELETE /admin/threads/{id}`（`web/src/api/thread.ts:105`；`stupid_code/admin/threads.py:45`），这样能同时清掉 checkpoint 和 ops 索引两处状态。

### 3.4 HTTP 面与部署

- 后端挂了两个 app（路径写死在 `langgraph.json`）：`graph/agent.py:graph` 是 agent 图，`admin/app.py:app` 是 `/admin` 下的 Starlette 接口（models / memory / skills / 删 thread / `POST /workspaces/pick`），外加 `persistence.py` 的 checkpointer 和 store 两条。
- **列 assistant 用 `POST /assistants/search`**，`GET /assistants` 返回 405。
- Docker：`docker compose up --build`。容器里 `/app`（后端代码）和 `/workspace`（工作空间）必须分开，否则 `ModuleNotFoundError`；必须 editable 安装；宿主侧端口只绑 `127.0.0.1`（容器内才绑 `0.0.0.0`）。
- `web/nginx.conf`：`set` 必须写在 `rewrite` 前面；SSE 那段必须 `proxy_buffering off` + `proxy_read_timeout 3600s`，否则流会被 nginx 缓冲成一坨。
- `conf/config.toml`（API key）不进镜像、不入库。

---

## 4. 不足与改进（面试重点）

这一节是这份文档最该准备的部分。建议按「**现状（带锚点）→ 为什么是问题 → 怎么改 → 代价是什么**」四步讲，主动说比被问出来好。

### 4.1 安全与沙箱

**S1 工作空间不是沙箱。** agent 有 shell 就能碰整个文件系统，选工作空间只是「默认在哪干活」；文件工具锁在工作空间内，shell 却不受路径限制，两者不一致。

- 改进：真正的隔离——macOS 用 `sandbox-exec` profile，Linux 用 bubblewrap，或者每个 thread 一个容器、只挂载工作空间；环境变量做白名单（不继承云凭证）。Docker 部署已经把 `/app` 和 `/workspace` 分开，是这条路的起点。
- 代价：冷启动延迟、跨平台差异、开发体验变差。

**S2 危险判定是正则**（`graph/permissions.py:49`）。`rm --recursive --force` 这类等价写法匹配不上，变量拼接、别名都能绕。

- 改进：把命令解析成 AST（`bashlex` / tree-sitter-bash），按命令名和 flag 判定；**解析不了的命令一律升级到 `manual`**；再加一层「精确命令的允许清单」来降噪。
- 代价：误报变多、要维护解析器；`bashlex` 只覆盖 shell 语法的一个子集。

**S3 改过的命令不复查。** 用户在审批卡片上把 `rm -rf x` 改成 `rm -rf /`，直接执行。

- 改进：恢复时对改过的参数重跑危险判定，命中就二次挂起。
- 代价：多一次打断；需要继承框架的 HITL 中间件做自定义。

**S4 两条「工作空间之外」的路由保护不足。** `/user-skills/` 本意是只读入口，但 `FilesystemBackend` 没有只读开关，agent 能改全局 skill（影响未来所有会话）却不过 HITL；`/user-memory/` 覆盖整个 `~/.scode/`。另外 agent 能读到工作空间里的任何文件，包括 `conf/config.toml` 里的 api_key（如果拿仓库本身当工作空间）。

- 改进：给这两条路由包一层只读 backend（覆写写方法抛错）；密钥不落在工作空间里，走环境变量或 keyring；开跑前校验工作空间不包含后端仓库和 `conf/`。
- 代价：只读包装要兼容框架的写路径；校验会让「把仓库本身当工作空间」这种用法失效。

**S5 没有认证，也没有多用户。** 后端只监听 `127.0.0.1` 是唯一的防线，本机任何进程、浏览器里的任何页面都能打到 2024 端口，让它执行命令。

- 改进：加 token header（这也是 SSE 用 fetch 不用 `EventSource` 的原因之一）；校验 `Origin`（防 DNS rebinding 一类的浏览器侧请求）；按用户隔离工作空间、记忆、会话。
- 代价：单机单用户场景下是额外负担，但这台机器一旦变成「局域网内可访问」就是硬需求。

**S6 MCP 的「只读」是弱保证，提示词注入没有系统性防护。** 只读判定靠工具自报的 `readOnlyHint`（`graph/permissions.py:353`）；MCP 工具描述、网页内容、工作空间里的文件都会进上下文，没有任何「这是数据、不是指令」的边界。

- 改进：按 annotation 加人工标注的逐工具策略；工具输出当作不可信数据（分隔 + 标注来源）；高风险动作（写记忆、执行命令）无论指令从哪来都过 HITL——这一条项目已经做了，是现有的兜底。
- 代价：逐工具标注很费人工；注入检测目前没有可靠的办法，只能靠缩小 blast radius。

### 4.2 工程质量

**E1 没有测试、没有 CI。** 验证靠手工步骤和真实模型抓证据。

- 为什么是问题：中间件顺序、`.name` 合并、contextvar 传递这些约束全靠人记，框架一升级就可能静默失效。
- 改进（按性价比排序）：
  1. **纯函数单测**：`is_dangerous_command`、`parse_answers`、`assign_ids`、前缀剥除、前端归一化器——都是纯函数，最好测。
  2. **图的形状断言**（构建期）：工具列表里 `write_todos` 恰好一个、压缩中间件恰好一份、fork 子 agent 规格里一定有禁用实例、中间件顺序符合预期。成本最低，对框架升级的防护最强。
  3. **fake 模型的端到端脚本**：用一个按脚本返回工具调用的 `BaseChatModel`，在真实图上跑通「ask_user 挂起 → 恢复」「HITL 挂起 → 恢复」「`/goal` 三轮」「压缩后清单还在」，重点测挂起恢复的幂等性。
  4. **前端 vitest**：`events.ts` 是纯函数模块，双流去重逻辑非常适合单测。
- 代价：fake 模型要跟着框架的消息格式走。

**E2 依赖框架的私有模块和隐式约定。** 框架还在 0.x，依赖写的是 `>=`，行为靠读源码摸出来。

- 改进：锁版本；把所有「问框架要名字」的代码集中到一个模块，在 import 时断言；配合 E1-2 的形状断言，升级框架时能第一时间发现变化。

**E3 文档已经滞后。** `docs/backend/backend.md` 的 §1.3 和 §6 还写着「TodoList 未接线」「清单同步仅 mock」，但代码里任务清单已经接上了；27 条硬约束靠人记。

- 改进：约束变成断言（见上）；后端文档跟代码同一个 commit 更新；面试时这件事可以直接讲成「我怎么发现知识会烂、怎么防止」。

### 4.3 可靠性与成本

**R1 双流去重依赖前缀匹配**（`web/src/api/events.ts:376`）。快照之间不是前缀关系时（供应商改写、content blocks 重排、文本和思考交错），增量会被丢。

- 改进：后端用 LangGraph 的 `stream_writer` 发显式的 `text_delta` / `thinking_delta` 事件，前端回到单一事件源；短期先把归一化器抽出来做单测，把已知形状钉死。

**R2 断线恢复的主路径是轮询**（`web/src/store/conversationStore.ts:500`）。1.2 秒拉一次 state，10 分钟超时；长任务超过 10 分钟就只剩「请刷新」。

- 改进：重连时优先走 `joinRunStream()`（`web/src/api/run.ts:440`）接上原流，轮询只作兜底。

**R3 没有运行预算。** `on_disconnect: "continue"` 让用户关掉页面后 run 继续跑到完；没有最大步数、token 预算、空闲超时。

- 改进：加最大步数、单次 run 的 token 预算、空闲超时；「继续跑」做成用户可选项。

**R4 重复失败拦截只按同签名**（`graph/repeated_calls.py:22`）。参数略有不同的死循环抓不到。

- 改进：状态指纹去重（连续几轮「读同一批文件、写同一批文件」）、每轮工具调用数上限。

**R5 模型切换的两个小问题。** `_select_model()` 每次调用都重新读配置、重建模型实例（`graph/model_switch.py:64`）；选了不存在的模型会静默退回默认模型，界面上看不出来。

- 改进：按（spec, 配置文件 mtime）缓存实例；切换失败时给前端发显式的 fallback 事件。

**R6 错误被平台屏蔽。** 平台把异常包成 `An internal error occurred`，前端只能把 `error` 和 `message` 拼起来（`web/src/api/events.ts:577`）。

- 改进：后端在中间件层捕获异常，经 `stream_writer` 发结构化的 error 事件（code、stage、tool、建议），前端按 code 给可操作的提示。

**R7 前端状态层偏重。** `conversationStore.ts` 1441 行，线程、运行、挂起、恢复都挤在一个 store 里；`strict` 没开。

- 改进：按领域拆 slice（threads / run / interrupts / recovery）；先开 `strictNullChecks`，再逐步开 `strict`。

### 4.4 Agent 能力与上下文工程

**C1 长期记忆是「只增不减」的平面文件。** `edit_file` 追加，老的、错的条目一直在；8000 字上限只管注入、不管磁盘；记忆面板和 agent 同时改会互相覆盖；同一会话里读到的永远是开场那份。

- 改进：会话结束后用便宜模型做一次整理（去重、合并、淘汰过期）；文件按类型分区（项目约定 / 用户偏好 / 踩坑记录），按需注入；写入加 mtime 乐观锁。
- 什么时候上检索：记忆量大到塞不进上下文再上。现在全量进 prompt 能吃缓存，向量检索反而破坏缓存前缀。

**C2 压缩策略是单段、有损、阈值固定。** 摘要阈值按启动时模型的窗口算（`graph/compaction.py:360`），切到小窗口模型会触发偏晚；旧消息落进 `.scode/conversation_history/`，之后全靠模型主动读。

- 改进：运行期按 `request.model` 重算阈值；分层摘要（最近 N 条原文 + 累积摘要 + 可回读的详细记录）；压缩后做任务成功率的回归。

**C3 子 agent 的过程不是流式的。** 只有整轮结束后才能看到 transcript（`graph/subagent_trace.py:120`），长任务里子 agent 会「沉默」很久。

- 改进：自己实现 `task` 工具，用 `astream`（开 `subgraphs`）流式转发；或者把子 agent 提升成一等图节点，换来可流式、可取消、可恢复。
- 代价：失去框架 `task` 的便利，要自己处理父子上下文和并发。

**C4 验收环节偏弱。** grader 只读 transcript 打分，不会真的跑命令验证；模型固定为启动模型（`graph/agent.py:63`）；结果只以反馈消息回到对话，前端没有专门的验收面板；迭代上限用尽后的收尾行为没有对用户显式交代。

- 改进：给 grader 只读工具（读文件、跑测试）做「可执行验收」；每条标准独立判定并给出证据；验收结果走状态通道给前端出面板；超限时明确告诉用户「未通过」而不是把最后一版当成完成。

**C5 任务清单是软约束。** 模型可以不写、也可以乱标完成；镜像文件按工作空间粒度，两个会话互相覆盖（`graph/todo.py:23`）。

- 改进：多步任务没有清单时在 `before_model` 提醒；「进行中 → 完成」的状态变化要带证据（比如测试命令的返回）；镜像按 thread 分文件，提供「继续上次任务」的入口。

**C6 prompt 缓存依赖协议和块序。** 缓存断点只在 anthropic 协议下生效；技能块因为框架的槽位规则落在断点之外（`graph/agent.py:119`）。

- 改进：用 `examples/dump_prompt.py` 加一个「前缀稳定性」检查，改提示词后确认静态前缀没变；动态内容（清单、工作空间路径）尽量往消息里放而不是系统提示词。

**C7 没有 git 集成，改坏了没法一键回滚。** agent 直接改工作区，回滚靠 agent 自己再改一遍。

- 改进：每次 run 前自动开分支或用 `git worktree` 隔离，用户审完 diff 再合并；配合 checkpoint 做时间旅行。对 code agent 来说这是最值钱的功能之一。

**C8 没有效果评估。** 「改了提示词有没有变好」全凭感觉。

- 改进：10-20 个真实仓库任务 + 验收脚本的小任务集，报 pass@1 和平均步数；`/goal` 的 rubric 可以直接复用成自动验收。

### 4.5 如果继续做，优先级怎么排

| 优先级 | 做什么 | 理由 |
|---|---|---|
| P0 | 图的形状断言 + fake 模型的挂起恢复测试（E1） | 后面每一步改动都需要它兜底 |
| P0 | 只读包装 + 开跑前的工作空间校验（S4） | 改动小，堵的是「影响未来所有会话」的口子 |
| P1 | AST 化的危险判定 + 解析不了就升级（S2） | `normal` 档从「降噪」变成「能兜住大部分」 |
| P1 | 结构化错误通道 + 运行预算（R3、R6） | 直接决定长任务能不能用 |
| P1 | 可执行验收（C4） | 把已有的 `/goal` 闭环做实 |
| P2 | git 隔离（C7） | 产品层面的核心竞争力 |
| P2 | 显式增量事件替换双流去重（R1） | 前端最大的不确定性来源 |
| P3 | 沙箱化（S1）、认证与多用户（S5） | 从单机工具走向多人服务的前提 |

---

## 5. 踩坑速查

面试里被问「踩过什么坑」时，从这里挑三个讲——每个都有现象、根因、解法。

| 坑 | 现象 | 根因 | 解法 |
|---|---|---|---|
| 多挂了一份框架中间件 | 重复压缩 / 工具 schema 重名 | deepagents 按 `.name` 合并，子类拿不到公开别名 | 显式覆盖 `.name`，名字从框架问出来 |
| fork 子 agent 模型被覆盖 | 子 agent 用的不是配置里的模型 | fork 继承父级全部中间件 | 塞同名禁用实例顶掉 |
| `ask_user` 放进工具体 | 恢复后命令被执行两遍 | 工具节点整体重跑 | 挂到 `after_model`，那时工具一个都没执行 |
| 摘要用错模型 | 切了模型，压缩仍用旧模型 | `RunnableLambda` 包同步函数被丢进线程池，contextvar 丢失 | 自己实现 `invoke` / `ainvoke` |
| 压缩后清单消失 | 长任务里模型忘了自己的计划 | `write_todos` 的返回被折进摘要 | 清单从图状态取，经 contextvar 确定性地拼进摘要 |
| 重复失败拦截越拦越多 | 拦一次之后每次都拦 | 拦截消息自己也是 error，被算进连续失败 | 按标记排除拦截消息和 HITL 拒绝 |
| 删了 `.langgraph_api/` 后历史取不出来 | 会话列表空了 | thread 索引和 checkpoint 分两处存 | 两处都算持久状态 |
| 端口被占 | 改了代码「没生效」 | `langgraph dev` 自动换端口，就绪检查打到旧服务 | 端口锁死 2024，绝不自动换 |
| `rubric: null` 清掉验收标准 | 用户刚点完头，下一条消息验收就关了 | input 带这个键等于显式写状态 | 前端不送这个键 |
| 审的是第一版、定稿是第二版 | `/goal` 用户看到的不一致 | 合成一个节点时挂起的返回值没写进状态 | 拆成两个 `before_agent` 中间件，回传 `criteria` |
| 题目答案被覆盖 | 多选题只剩最后一题的答案 | 多个 `ask_user` 调用各自从 `q1` 编号 | 合并后跨调用重排 id |
| 思考过程看不到 | 配了预算但没有 thinking 块 | MiniMax 带工具时要 `interleaved_thinking` | 在供应商的 `extra_body` 里配 |
| 同一段话重复出现 | 流式文本被追加很多遍 | `messages` 是累计快照不是增量 | 自己按前缀算差 |
| 换工作空间后记忆没变 | 记忆还是上一个项目的 | 框架按 state 缓存，不重读 | 换工作空间时摘掉 `memory_contents` 逼它重读 |
| 容器起不来 | `ModuleNotFoundError` | `/app` 和 `/workspace` 合并 | 分开挂载 + editable 安装 |
| SSE 在 nginx 后面被缓冲 | 输出一坨出来 | nginx 默认缓冲 | `proxy_buffering off` + 长超时 |
| 子 agent 过程刷不出 | custom 事件父图收不到 | `task` 内部用 `invoke()`，不产生流 | 走自定义 state 通道 |
| 子 agent 会话前端读不到 | state 里有、接口里没有 | 用了 `PrivateStateAttr` | 用普通键 |

---

## 6. 高频追问

**为什么不用现成的 agent 平台？**
这个项目的目标是搞懂 agent 的内部机制——挂起恢复、权限、上下文管理这些平台都替你藏起来了。学习项目选「能看懂、能改」比选「开箱即用」重要。

**agent 安全你是怎么理解的？**
边界必须做在工具层和挂起流程上，提示词不是边界——deepagents 自己的定位就是 trust the LLM。在这个项目里的具体体现是：只读子 agent 干脆不注册写工具、不给 shell；记忆写入必过 HITL；`normal` 档明确定位成过滤器。剩下的缺口（沙箱、认证）我清楚在哪，见 §4.1。

**如何评估一个 agent 的好坏？**
任务完成率、人工确认次数、步数、成本四个维度。这个项目目前只有手工验证，评估集是我列的改进项里优先级很高的一条。

**如果要做多用户，从哪开始？**
认证 → 按用户隔离工作空间和记忆 → 会话归属 → 每个用户独立的沙箱。最难的不是认证，是「不同用户的 agent 不能互相读到文件」，这就回到沙箱。

**成本怎么控？**
现在只有 `on_disconnect: continue` 防半途而废。该加的是单次 run 的 token 预算和步数上限；另外 prompt 缓存、把子 agent 的模型配得比主 agent 便宜，这两点项目里已经在做。

**最难的 bug 是哪个？**
挑一个你真跑过的讲，推荐「审的是第一版、定稿是第二版」或「压缩后清单消失」——它们都涉及框架的执行模型（节点重跑、恢复值重放），能体现出你读了源码。

**如果重做，你会改什么？**
先写图的形状断言和 fake 模型测试，再动功能；一开始就把错误通道设计成结构化的；提示词的动态部分和静态部分分开。

---

## 7. 演示与准备建议

**能演示的功能（按顺序 5 分钟内走完）：**

1. 选一个工作空间，发一条会改多个文件的任务——展示工具调用卡片、diff、清单侧栏。
2. 触发一次 `normal` 档的危险命令确认——展示审批卡片和 `edit`。
3. 发一条含糊的需求，让它调 `ask_user`——展示提问卡片和「让它自己决定」。
4. 用 `/goal` 走一遍起草 → 打回 → 定稿。
5. 让它调 `reviewer` 子 agent——展示子 agent 会话页。
6. 刷新页面——展示挂起状态和清单都能恢复。

**面试前自己确认一遍的事（文档可能滞后）：**

- 当前用的模型和供应商、思考配置是否生效。
- §4 里每条不足的锚点是否还在——行号会漂，讲之前用符号名定位一次。
- 别背没验证过的数字。被追问时说「这个我当时没量过，我的判断是……」，比编一个数字强。

---

## 8. 锚点索引

| 主题 | 代码 |
|---|---|
| 建图入口 | `stupid_code/graph/agent.py:65` |
| 系统提示词 | `stupid_code/config/prompts.py` |
| 运行期参数 | `stupid_code/graph/run_context.py:23` |
| backend（磁盘 + shell） | `stupid_code/graph/backend.py` |
| 权限与 HITL | `stupid_code/graph/permissions.py:110`、`:389` |
| 工作空间 | `stupid_code/graph/workspace.py:207`、`:341` |
| 长期记忆 | `stupid_code/graph/memory.py:36`、`:267` |
| Skills | `stupid_code/graph/skills.py:35`、`:290` |
| MCP | `stupid_code/graph/mcp.py:48`、`:86` |
| 子 agent 策略 | `stupid_code/graph/subagent_policy.py:55` |
| 子 agent 会话回传 | `stupid_code/graph/subagent_trace.py:120`、`:155` |
| 任务清单 | `stupid_code/graph/todo.py:103` |
| 上下文压缩 | `stupid_code/graph/compaction.py:244` |
| 模型切换 | `stupid_code/graph/model_switch.py:100`、`:150` |
| 重复失败拦截 | `stupid_code/graph/repeated_calls.py:172` |
| ask_user | `stupid_code/graph/ask_user.py:116`、`:335` |
| `/goal` 流程 | `stupid_code/graph/goal_flow.py:103`、`:182` |
| 验收标准注入 | `stupid_code/graph/goal.py:117` |
| 侦察 agent | `stupid_code/graph/goal_scout.py:95` |
| `/admin` 接口 | `stupid_code/admin/`（`threads.py`、`workspaces.py`、`memory.py`、`models.py`、`skills.py`） |
| SSE 解析 | `web/src/api/sse.ts:24` |
| 事件归一化 | `web/src/api/events.ts:342` |
| run / resume | `web/src/api/run.ts:82`、`:161` |
| 断线恢复 | `web/src/store/conversationStore.ts:500` |
| 任务级参数 | `web/src/store/taskStore.ts:91` |
| 调试：抓最终 prompt | `examples/dump_prompt.py` |
| 后端现状与已验证事实 | `docs/backend/backend.md` |
| 硬约束 | `AGENTS.md` |
