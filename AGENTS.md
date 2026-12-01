# AGENTS.md

基于 LangChain Deep Agents + LangGraph 的**网页版 code agent**，前端是独立的 Vite + React SPA。
这是个**学习项目**：以「能跑、能看懂、能改」为标准，不追求生产级完备。代码粗糙甚至出错是预期内的，别顺手"补全"成另一套工程规范。

> **这个文件是「硬约束清单」，不是说明书。** 每条只给结论和一句话原因；机制细节、框架源码细节、实测数据都在
> [`docs/backend/backend.md`](docs/backend/backend.md)（下称 **后端文档**），那里有「硬约束 → 小节」速查表。动代码前先看
> 对应小节，别凭印象改。

---

## 仓库形态

根目录 `pyproject.toml` 只管后端；`web/` 是完全独立的 pnpm 项目，不参与 uv 依赖管理。**改后端不要碰 `web/`，反之亦然。**

## Setup commands

**后端**（Python ≥ 3.12，uv + hatchling）

```bash
uv sync          # 装依赖
uv run scode     # 跑起来（运行它的那个目录 = agent 的工作空间）
uv run langgraph validate --config stupid_code/langgraph.json
```

改后端代码**必须重启**（scode 传 `--no-reload`）。监听 `127.0.0.1:2024`。

**前端**（pnpm 12）

```bash
cd web && pnpm install
pnpm dev     # 5173，/api/* 代理到 VITE_LANGGRAPH_URL（默认 http://localhost:2024）
pnpm build   # tsc -b && vite build（含类型检查）
pnpm lint    # oxlint
VITE_USE_MOCK=true pnpm dev   # 无后端时用 mock（默认关闭）
```

Python 侧**没有** ruff / black / mypy，**整个仓库没有测试、没有 CI**。不要发明这些命令。

**Docker（可选）**：`docker compose up --build`（全栈）／`docker compose up -d backend`（只起后端）；工作空间由 `SCODE_WORKSPACE`
决定，挂到容器里的 `/workspace`。

## Project layout

完整目录树见后端文档 §2.1。关键几处：

| 路径 | 内容 |
|---|---|
| `stupid_code/graph/` | `agent.py` 建图 · `backend.py` 磁盘+shell · `subagent_policy.py` 子 agent 策略 · `subagent_trace.py` 子 agent 会话 transcript · `run_context.py` 任务参数 schema · `workspace.py` 工作空间 · `memory.py`+`paths.py` 长期记忆/路径常量 · `skills.py` skill · `todo.py` 任务清单 · `model_switch.py` 切模型 · `compaction.py` 压缩 · `mcp.py` MCP · `permissions.py` 人工确认 · `ask_user.py` 问用户 · `repeated_calls.py` 重复失败拦截 · `persistence.py` SQLite |
| `stupid_code/config/` | 读 `conf/` 下三个配置：`model.py` / `subagent.py` / `mcp.py`；`prompts.py` 是系统提示词 |
| `stupid_code/admin/` | `/admin` 下的接口：`models.py` / `memory.py` / `skills.py`（共用 `common.py` 的工作空间解析）；`workspaces.py` 是 `POST /workspaces/pick` |
| `web/src/` | `api/` 通信层（`mock/` 在真实 API 函数内部按 `isMockMode` 分支，**同名同用途的主要接口签名**）· `store/` Zustand · `components/` `pages/` `lib/` |
| `docs/` | `backend/backend.md` 后端现状 · `overall-design.md` 目标契约 · `frontend-design.md` 前端 · `learning-path.md` 框架背景 |

---

## 硬约束

动手前至少扫一遍这 33 条。每条末尾的 **→** 指向后端文档的对应小节（个别指向 README），细则在那里。

1. **clone 后先装参考资料**：`.agents/` 和 `.claude/` 是 gitignore 的，跑
   `npx skills add langchain-ai/langchain-skills --skill '*' --yes`，否则编码 Agent 看不到它们。
   **写 deepagents / LangGraph 代码前先查这些 skill 和线上文档，别凭记忆写**——框架还在 0.x，迭代很快。*→ README「1. 装 skills」*

2. **别给 `create_deep_agent()` 传 `checkpointer`**（`store` 同理，平台是同一处判定）——`langgraph dev` 会直接抛
   ValueError（persistence 由平台自动处理）。
   持久化在 `langgraph.json` 里配（`graph/persistence.py` 的 SQLite 工厂），checkpoint 落 `stupid_code/data/langgraph.db`。
   *→ §3.1 · §2.2*

3. **三个文件、四条 path 写死在 `langgraph.json` 里**（`graph/persistence.py` 被引用两次）：
   `./graph/agent.py:graph`、`./admin/app.py:app`、`./graph/persistence.py:checkpointer`、`./graph/persistence.py:store`
   ——挪了要同步改，否则启动找不到模块；`persistence.py` 那两条要一起改。另有几个模块用 `__file__` 定位目录，**层数跟包结构绑死**
   （具体哪几个、各是第几层见 §2.2）。**作者视角的路径仍相对 `stupid_code/` 写**。*→ §2.2*

4. **`.langgraph_api/` 要留着，别删**：里面的 `.langgraph_ops.pckl` 是 **thread 索引**（会话列表的来源）。checkpoint 归
   SQLite 管，但删掉 ops 索引后平台重启就认不出已有 thread，历史数据躺在 `langgraph.db` 里取不出来——**持久状态分两处，
   缺一不可**。*→ §4.2*

5. **`GET /assistants` 返回 405**——列 assistant 用 `POST /assistants/search`，再拿 `assistant_id` 去
   `GET /assistants/{id}/graph`。*→ §8.1*

6. **前端已按契约写完了，后端要"实现前端已假定的契约"，不是"对齐已有实现"**。改后端接口前先看
   `stupid_code/API.md` 和 `web/src/api/`。工作空间那条链路已闭环，别再按旧文档以为它只是「只透传」。*→ §4.5*

7. **SSE 一律用 fetch + 手动解析，不用 `EventSource`**（已定事项，别改回去）——后者不支持自定义 header。*→ §3.1*

8. **`workspace` / `permissions` / `skills` 是任务级参数**，按 `threadId` 存而非全局：同任务内前后两条消息可能针对不同目录、
   不同 skill。另有 `draft` 副本，`createThread()` 时 `adoptDraft()` 固化并重置，否则两个任务的运行边界会串。**`model` 不是
   任务级**——它是全局偏好（localStorage），但每次 run 仍随请求走。四个参数都放在 run 的 **`context`** 里（后端
   `graph/run_context.py` 的 `RunContext` 是 `context_schema`），**不再塞进 `configurable`**；同一请求不能同时带
   `context` 和 `config.configurable`（并存会 400）。`thread_id` 调用方放在 URL 里，**不要自己塞进 `configurable`**。
   **恢复挂起的运行时，这些都要原样带回去。**
   *→ §4.4*

9. **deepagents 0.7.x 不再提供内置系统提示词**。`create_deep_agent(system_prompt=...)` 传进去的**基本就是模型看到的
   全部系统提示词**——别以为框架会垫底，行为准则要自己写全（`stupid_code/config/prompts.py`）。
   唯一的例外是命中 harness profile 的 `system_prompt_suffix` 时末尾会追加一段（本项目配的模型不命中）。*→ §4.3*

10. **长期记忆用 `middleware=` 挂 `MemoryMiddleware`，别用 `create_deep_agent(memory=...)`**——`memory=` 给的是框架
    那份默认行为：英文通用模板、**不截断**、换工作空间不重读。另有四条：**文件不自动创建**；**用本项目的中文模板**；
    **8000 字上限**；**文件名 `AGENTS.md`**（跟主流一致：项目级 `<工作空间>/AGENTS.md`、用户级 `~/.scode/AGENTS.md`）。
    ⚠️ 项目级那个文件**就是项目自己的 `AGENTS.md`**，里面可能已经有别人写的项目说明——写之前先读、保留原有内容。
    *→ §3.6*

11. **端口锁死 2024，被占用就启动失败**——`langgraph dev` 自己会换端口，就绪检查只轮询 2024，会打到旧服务上**误报"已就绪"**
    （前端连旧代码，像"改了没生效"）。**绝不自动换端口**，前端默认就连 2024。*→ §3.8 · §9*

12. **backend 是真实磁盘 + 本机 shell**（`LocalShellBackend`）。框架硬限制：backend 支持命令执行时，`FilesystemMiddleware`
    **不接受 `permissions`**（shell 能绕过任何文件权限）。所以声明了 `permissions` 的子 agent 要换成无 shell 的 backend，且
    **不继承 MCP 工具**；改子 agent 配置时别把 `permissions` 塞回规格里。*→ §3.7 · §3.13*

13. **切换对话模型靠中间件，不靠重建图**。① `ModelRequest.runtime` **没有 `.config` 属性**，但**有 `.context`**——切模型直接读
    `request.runtime.context.model`；只有摘要路径（拿不到 Runtime）才用 `langgraph.config.get_config()` 读平台镜像的
    `configurable`；② `middleware=` 里**越靠前越外层**，切换中间件要排在 prompt-caching / memory 之前；
    ③ 切换**只作用于主 agent**，`isolated` / `general-purpose` 子 agent 用各自配置里的模型——**别让子 agent 跟着切**。
    `mode="fork"` 的子 agent 会继承父级**全部 middleware**，所以 `agent.py` 用 `apply_model_switch_policy()` 往它的规格里塞一个同名但
    `enabled=False` 的切换中间件，顶掉继承来的那个；新增 fork 入口时别漏掉这一步。*→ §3.10*

14. **压缩历史用 `graph/compaction.py` 的 `CompactionMiddleware`**。① `.name` 报成**框架自带那一份的公开别名**（从框架问出来，
    不写死字面量）；② 用 `summarizer=` 这个公开扩展点接管摘要调用，让摘要用**当前选中的模型**；③ **别用 `RunnableLambda` 包
    同步函数**；④ **压缩时把当前任务清单拼进摘要**——`write_todos` 的工具返回是**一条消息**，第一次压缩后就被折进摘要，
    模型再也看不见清单（框架往系统提示词里加的只是静态用法说明，不含清单内容）；清单从图状态 `state["todos"]` 取
    （**压缩不碰它**），经 **contextvar** 传给摘要器——同一实例被所有会话并发用，实例属性会串；**别从消息里解析清单**
    （那条消息只在第一次压缩前存在，长任务会压缩好几次）；⑤ **摘要那次模型调用要打 `TAG_NOSTREAM`**
    （`langgraph.constants`，值 `"nostream"`）——平台的 `messages` 档推的是**图里每一次模型调用**的输出，摘要正文会被
    当成 assistant 发言显示出来，**还顺带吃掉模型真正的回复**（累计快照的增量判定接不上）；
    打标签时**要保留原有 tags**（`ensure_config` 是整体替换不是追加）；⑥ **框架那个 `_summarization_event` 是私有的**
    （`OmitFromSchema`），`updates` 流里读不到——前端要实时知道压缩过，得自己开一个**公开**通道
    （`scode_compaction`，跟 `scode_subagent_sessions` 一个套路）。*→ §3.11*

15. **容器里跑有三个坑**：① **`/app`（后端代码）和 `/workspace`（agent 工作空间）必须分开**，合并会让容器直接
    `ModuleNotFoundError`；② **必须 editable 安装**；③ `web/nginx.conf` 里 **`set` 必须写在 `rewrite` 前面**，SSE 那段必须
    `proxy_buffering off` + `proxy_read_timeout 3600s`；`conf/config.toml` **别打进镜像**。*→ §3.12*

16. **MCP 工具是建图时静态注册的**——改 `conf/mcp.json` 要重启后端。① **协议一行都别手写**，全交给
    `langchain-mcp-adapters` / 官方 `mcp` SDK；② **工具名必须是 `mcp__{服务器}__{工具}`**，**别用 adapter 的
    `tool_name_prefix`**；③ **MCP 工具只有异步实现**；④ **只读子 agent 不能继承 MCP 工具**；⑤ **建图时连服务器是同步阻塞的**，
    必须限时。*→ §3.13*

17. **工作空间是运行期参数，根目录是 property**（同一张图服务不同项目目录）。① **FS 操作必须走线程**；② **不合法就失败，
    不静默退回默认目录**，且 **`WorkspaceError` 继承 `ValueError`**；③ 没选工作空间 = 用后端默认工作空间，**不是拒绝一切**；
    ④ 绝对路径要对着 `resolved` / `given` **两种形态**剥前缀。*→ §3.14*

18. **agent 自己的中间产物收在 `<工作空间>/.scode/`**。① **`artifacts_root` 只有 `CompositeBackend` 认**——受限子 agent 的
    backend 要包一层无路由的 CompositeBackend，**别改回裸 `FilesystemBackend`**；② **产物路径必须留在工作空间里**。*→ §3.7*

19. **长期记忆分两个作用域**（项目级 `<工作空间>/AGENTS.md`、用户级 `~/.scode/AGENTS.md`）。**写记忆要走人工确认**
    （`normal` 和 `manual` 档）——**写记忆是唯一被 HITL 拦下的"影响未来所有会话"的写路径**，代码写错当场能改，记忆写错会一直影响
    后面每个会话，且没人知道它什么时候写错的；判据只看路径、**纯字符串不碰 FS**（`graph/permissions.py` 的 `is_memory_path()`）。
    ⚠️ 项目级那个文件**就是项目自己的 `AGENTS.md`**，里面可能已经有别人写的项目说明——`write_file` 整份覆盖会冲掉它们，
    确认卡片上会提醒；判据**按工作空间根匹配**（不是按文件名），`docs/AGENTS.md` 这种子目录里的不算。
    ⚠️ **全局 skill 目录同样"影响未来所有会话"，但没被拦**——见 Security 一节。*→ §3.6*

19b. **记忆折叠走 `/compact-memory`**（`graph/memory_compact.py`）。① **用户手动触发**——模型手里平时
    **看不到** `compact_memory` 工具，只有用户发了那条命令才暴露；② **只折用户级**（`~/.scode/AGENTS.md`），
    **项目级 `AGENTS.md` 一律不折**（那里面混着别人写的项目说明）；③ **内容不多直接返回**——不调模型、
    不挂起、不写盘；④ 折叠 = 机器改记忆，**走 HITL**（`normal`/`manual` 拦，`auto` 不拦），卡片上给
    「原来 N 条 → 折叠后 M 条」+ 折叠后全文，写之前先备份到 `~/.scode/.memory-backups/`；
    ⑤ **位置在记忆中间件前面**（它也往系统提示词里追加一块）；⑥ **落盘写在工具函数里，别放中间件的
    `wrap_tool_call`**——自定义中间件排在 HITL **外层**，外层的 `wrap_tool_call` 先跑，写在那儿会在用户
    批准之前就落盘（框架的 HITL 中断两种模式都在工具执行之前，工具函数里才是安全的）。*→ §3.26*

20. **skill 分两个作用域**（全局 `~/.scode/.agents/skills/`、项目级 `<工作空间>/.agents/skills/`——目录名是 `.agents` 不是
    `.skills`）。① **全局是固定路径、项目级跟着运行期工作空间走**（两个源字符串都是常量，差别在解析出的真实目录）；
    ② **别传 `create_deep_agent(skills=...)`**；③ **`.name` 报成框架那份的公开别名**；
    ④ **pin 在重读时写**（同一工作空间 + 同一选择不重读，也就不重复 pin；换选择或换工作空间都会重新 pin）；
    ⑤ **取消勾选不移除已钉内容**。*→ §3.15*

21. **模型思考要配两样东西，缺一样就静默失效**：思考预算在 `[models.thinking]` 按
    `"供应商名:模型名"` 配（只有 anthropic 协议支持，`openai` 配了直接报错）；
    供应商私有开关在 `[models.providers.*.extra_body]`——**MiniMax 带工具时不给
    `interleaved_thinking`，思考会被静默丢掉**（不报错、响应里就是没有 thinking 块）。
    前端要看到过程，run 得同时订阅 `updates` + `messages`：前者给工具调用，
    后者给实时文本和思考；注意 `messages` 给的是**累计快照**不是增量，要自己算差，
    否则同一段话会被追加很多遍。*→ §3.18*

22. **子 agent 的过程靠「状态回传」拿，不靠流**。deepagents 的 `task` 工具内部用 `subagent.invoke()`
    调子 agent，**`invoke()` 不产生流**——子 agent 侧写 custom 事件能写成功，但父图**收不到**
    （`subgraphs: true` 也无效）。所以走框架官方的自定义 state 通道：① 子 agent 侧挂
    `SubagentTranscriptMiddleware`，在 **`after_agent`**（不是 `after_model`）里把整轮历史写进
    通道，**用临时键**（子 agent 拿不到父图的 tool_call_id）；② 父图侧挂 `SubagentSessionBinder`，
    在 `wrap_tool_call` 里从 task 返回的 `Command.update` 捞出来，**用父图那条工具调用的 id 重新编组**；
    ③ 通道名 `scode_subagent_sessions`，**别用 `PrivateStateAttr`**（会被 `OmitFromSchema` 排除，
    前端读不到）。另外：**保留框架原生 task 工具**，别注册同名工具（会报 `Unknown tools`）。*→ §3.19*

23. **问用户（`ask_user`）在 `after_model` 里挂起，别放进工具里**。`graph/ask_user.py` 的
    `AskUserMiddleware` 挂在 `after_model`：模型这一轮的工具调用**一个都还没执行**，恢复时
    只有那个节点重跑。放进工具体里的话，同一轮里跟 `ask_user` 并排的其它工具**已经跑掉了**，
    恢复时工具节点整体重跑——**它们会被执行第二遍**（`execute` 会真的在本机再跑一遍命令）。
    另外三条：① **别摘掉 AIMessage 里的 `ask_user` 调用**——框架的路由会跳过「已经有结果」
    的调用，而留着它才会跳回模型节点、**模型带着答案继续干活**；摘掉会让循环当场结束，
    答案躺在工具结果里没人看。② 工具注册成**中间件的工具**（不是 `create_deep_agent(tools=)`），
    isolated 子 agent 就不会继承到它——问用户是主 agent 的活；**`mode="fork"` 的子 agent
    会继承父级全部 middleware，是例外**，启用前得先解决子图挂起的回传路径。
    ③ **一轮里多个 `ask_user` 调用时，题目 id 必须在合并后跨调用重排**——各自归一时都从
    `q1` 开始，直接接起来会撞 id，前端按 id 存答案就有一道题的答案被覆盖掉。*→ §3.21*
24. **任务清单用 `graph/todo.py` 的 `TodoFileMirrorMiddleware`（框架 `TodoListMiddleware` 的子类）**。
    ① **deepagents 0.7.28 不默认带它**——只有 `openai-codex` 那个 harness profile 会自己挂，
    本项目的模型命不中，所以**必须显式加**（忘了加模型就没有 `write_todos` 这个工具）。②
    **`.name` 必须报成框架那份的公开别名**（`TodoListMiddleware.__name__`，从框架问出来）——
    两份清单中间件同时跑会注册**两个 `write_todos` 工具**，模型的工具 schema 里出现重名项。
    ③ **排在记忆中间件前面**：它靠 `wrap_model_call` 往系统提示词追加一块，放记忆后面就落到
    prompt-caching 断点之外、每轮不进缓存。④ **清单写进图状态的 `todos` 键**（框架的
    `PlanningState`），图状态由平台的 checkpointer 落盘 → **运行崩了清单也还在**，前端从
    `/threads/{id}/state` 的 `values.todos` 还原。⑤ 另有一份**镜像**写到
    `<工作空间>/.scode/todos.json`（会话删了也在，agent 自己能 `read_file` 读回来）——
    镜像写失败**不许打断运行**，它是便利网不是关键路径；异步路径的文件操作必须
    `asyncio.to_thread`（blockbuster 会拦事件循环里的同步 FS 调用）。*→ §3.22*
25. **`execute` 的默认超时是 600 秒**（`graph/backend.py` 的 `EXECUTE_TIMEOUT_SECONDS`）。
    deepagents 的 `LocalShellBackend` 默认只给 **120 秒**，本项目必须覆盖——否则
    `pnpm build` / `uv sync` / `pytest` 这类命令两分钟就被杀，agent 拿到一个没有线索的
    tool error，长任务在这里断掉。模型还能在 `execute` 的 `timeout` 参数里单独覆盖
    （上限 3600 秒，见 `FilesystemMiddleware` 的 `max_execute_timeout`）。*→ §3.23*
26. **验收标准要进主 agent 的上下文**（`graph/goal.py` 的 `GoalContextMiddleware`）。
    ① 框架的 `RubricMiddleware` **只把 rubric 喂给 grader 子 agent**，主 agent 干活时
    **看不到验收标准**——等于拿错尺子量自己的活；框架那两个钩子（`before_agent` /
    `after_agent`）**都不碰提示词**，所以只能自己写中间件。② rubric 从
    `state["rubric"]` 读，**这个键能进图状态依赖 `RubricMiddleware.state_schema`**——
    没挂那个中间件，state 里就没这个键，goal 中间件也读不到（两个必须都挂）。
    ③ **排在记忆中间件前面**：它靠 `wrap_model_call` 追加提示词块，放后面就落到
    prompt-caching 断点之外、每轮不进缓存。④ **没有 rubric 时零开销**（不追加任何块）。
    ⑤ **rubric 只有 `/goal` 能写**：前端**不再随 run 送 `rubric` 键**——送了 `null`
    等于**显式清除**（实测：input 带 `rubric: null` → 状态里的 rubric 被清成 None），
    用户刚点完头、下一条消息就把验收关了。**省略这个键才是「不碰」**（实测：input
    不带它 → 状态里的值原样保留）。标准由 `/goal` 流程写进图状态，按 thread 粘滞。*→ §3.24*
27. **`/goal` 流程拆成两个 `before_agent` 中间件**（`graph/goal_flow.py`）：
    `GoalDraftMiddleware`（只读侦察 agent 起草）+ `GoalReviewMiddleware`（挂起等审阅）。
    ① **必须拆开**：框架把每个中间件的 `before_agent` 串成独立的图节点，前一个的
    返回值先落进状态、后一个才拿得到——合成一个节点的话，挂起时它的返回值根本没写进
    状态，恢复时只能重新起草一遍，**用户审的是第一版、最后定稿的却是第二版**。
    ② **顺序不能换**（起草 → 审阅），也**必须排在 `RubricMiddleware` 前面**：审阅节点
    写完 rubric 之后框架那个 `before_agent` 才跑，它要看到新 rubric 才会重置评分簿记。
    ③ **一个节点里可以调多次 `interrupt()`**，框架按调用顺序匹配恢复值——「打回重写」
    就靠这个：恢复时循环把上次的恢复值**重放**一遍，于是同一份反馈会起草两次，**用
    实例级缓存按 (目标, 反馈) 复用**。④ **接受/修改时前端必须回传 `criteria`**：
    重放会重新起草，不回传的话定稿的是用户没看过的那一版。⑤ 侦察 agent 用
    `create_agent` + `FilesystemMiddleware(tools=[只读四个])`——**写工具根本不注册**，
    模型看不到就不会调；它没有 shell（backend 支持命令执行时框架拒绝 `permissions`）。
    ⑥ fork 子 agent 会继承父级全部 middleware，要用同名 `enabled=False` 实例顶掉
    （`apply_goal_flow_policy()`）。⑦ **前端不送 rubric**（第 26 条 ⑤）：标准由后端
    写进图状态，跨轮次、跨刷新都在。*→ §3.25*
28. **输出额度和思考预算是两回事，`max_tokens` 是「思考 + 正文」共用的那一份**。
    思考把额度用光 → 响应被截断（`stop_reason=max_tokens`）→ 那一轮没有工具调用
    → agent 循环没有下一步 → **整轮对话就此终止**（界面上只剩一个「思考过程 N 字」）。
    配置上把两者分开：`[models.thinking]` 支持 `{ budget = N, max_tokens = M }` 表写法，
    只给预算时输出上限按「预算 + 8192」算。**别指望 `budget_tokens` 能限制思考量**——
    实测 MiniMax 的 Anthropic 兼容端点**不执行**它，配 1024 也照样思考上万 token，
    `max_tokens` 才是真正的天花板。*→ §3.18*
29. **回合被截断要续跑，不是重跑**（`graph/truncated_turn.py` 的 `TruncatedTurnMiddleware`）。
    把被截断的那一轮**原样当上下文喂回去**、额度翻倍，模型会接着想下去（实测：
    截断在 4096 → 续跑后 `end_turn`，正文 9,563 字）；重跑要从头再想一遍，贵得多。
    ① **带工具调用的回合不喂**——assistant 的 tool_use 后面缺 tool_result，API 直接 400；
    ② **续跑失败退回被截断的那次响应**，不炸掉整轮；③ 挂 middleware 列表的**最里层**，
    续跑只重发模型请求，外层那些改提示词、改状态的中间件不该跟着重跑。*→ §3.18*
30. **历史里的思考块在发模型前要剥掉**（`graph/thinking_history.py`）。思考占历史字符的
    63.8%（实测 154,354 / 87,748），每轮原样重发 → 输入 token 膨胀（24,262 → 80,543）、
    压缩提前触发、模型在读自己的旧内心戏。① **最后一条 assistant 消息的思考块保留**
    （Anthropic 带工具调用时要求原样回传，带签名的不能改）；② **图状态不动**——
    思考块照样留在 checkpoint 里，前端刷新页面照样能还原「思考过程」给人看；
    ③ **压缩阈值按剥完的规模算**（`CompactionMiddleware._should_summarize` 重算），
    不然阈值凭空少一半。*→ §3.18*
31. **流式增量要合并，别一个分片一次 setState**。平台的 `messages` 档给的是**累计快照**，
    一次长思考能吐上千个分片；逐个分片都 setState → 每次都重渲染整条消息列表
    （历史消息的 markdown 全量重解析）→ 页面卡死。前端按 ~50ms 合并一批再落
    `pendingMessage`（`conversationStore` 的 streamBuffer），历史消息组件上 `React.memo`。
    顺序要留着：思考和正文交替出现，分成两个缓冲会把顺序弄丢。
    ② **一次运行里模型的每个回合都留一个思考块，只有「模型正在想的这一段」
    （= 消息里最后一个片段）保持展开**——全展开时实测 DOM 里同时躺着 135,608
    字符的思考文本，长任务 183ms/s，收起后 26ms/s（前端设计文档 §7.1.1）。*→ §3.18*

32. **上下文管理要有预算，回收分三档**（`graph/context_budget.py` + `graph/context_editing.py`
    + `graph/compaction.py`）。① **窗口写在模型的 profile 里**（`config/model.py` 注入
    `profile["max_input_tokens"]`，值从 `conf/config.toml` 的 `[models.context]` 读）——
    **profile 是唯一真相源**，框架的压缩阈值也是读它（profile 空时框架给写死的
    170,000，跟模型实际窗口无关；MiniMax-M3 官方 1M，等于在 17% 就压历史）。
    缺省 200K × 0.85 = 170K，**缺省行为跟改动前一致**。② **阈值按「当前选中的模型」算**：
    压缩中间件在 deepagents 的 **core 栈**里（外层），读 `request.model` 拿到的是启动时
    的模型——覆写 `_get_profile_limits()`（框架读窗口的**唯一入口**）让它读
    `CURRENT_BUDGET` contextvar（每轮 set，**别用实例属性**，会串）。③ **回收三档**：
    T1 = 窗口 60%（清旧工具结果，**零损失**，文件在磁盘能读回来）→ T3 = 窗口 85%
    （整体摘要，有损）；**T1 必须在「要不要摘要」的判断之前跑**——而压缩判断在
    core 栈里、所有自定义中间件都在它**内侧**，所以 **T1 只能是纯函数、由压缩中间件在
    `super().wrap_model_call()` 之前调用**，做成独立中间件会跑在判断之后（本该无损回收的
    情况被误判成该摘要）。④ **T1 是「落盘 + 预览」，不是「换成占位符」**——走框架的
    eviction 机制（`deepagents/middleware/_message_eviction.py` 的
    `_offload_tool_message_content`），完整内容写到
    `<工作空间>/.scode/large_tool_results/<tool_call_id>`，消息换成「路径 + 头尾预览」，
    模型 `read_file` 那个路径就能读回全文。**预览消息带原 id** → 写回 state 时
    `add_messages` reducer 原地替换 → 下一轮不再够大，**不会每轮重复落盘**。
    ⑤ **T1 只清「读」类工具**（read_file/ls/glob/grep/execute）：
    `write_file`/`edit_file`/`delete` 重跑有副作用、`task` 是子 agent 唯一结论、
    MCP 工具副作用不可知——都不清；**assistant 的 `tool_calls` 和 ToolMessage 的
    `tool_call_id` 一律不动**（配对缺一个 API 直接 400）。⑥ **token 估算用自己的**
    （`estimate_tokens`：中文 1 字 1 token、ASCII 4 字符 1 token）——框架那个一律
    4 字符/token，对中文严重偏低，**估小了阈值就触发得晚**；T1 和压缩判断必须用
    **同一把尺子**。⑦ **摘要 prompt 自己写**（`compaction.py` 的 `SUMMARY_PROMPT`）：
    框架那份英文模板只让模型「总结对话」，缺了 **会话意图 / 下一步** 两个字段——
    缺了它们，压缩后 agent 常问「接下来要做什么」或误判任务已完成。
    *→ §3.27*

---

## Code style

- 注释和 docstring 用中文；标识符、命令、库名保持英文原样
- 后端：类型注解齐全，偏现代写法（`X | None`），HTTP 用 `httpx`；涉及子进程时注意信号与进程组处理（`launcher.py` 已处理 SIGTERM/SIGINT → 优雅关闭）
- 前端：**`strict` 模式没有开**，但有 `verbatimModuleSyntax` / `noUnusedLocals` 等——类型检查只在 `pnpm build` 时跑
- 主题走 Tailwind CSS 变量（亮/暗），类名合并用 `lib/cn.ts`

## 测试与验证

没有自动化测试。验证靠后端文档 §7 的手工步骤。新内容按**能力**写进 §3 对应小节：**是什么 / 关键取舍 /
踩过的坑 / 已验证的事实**。最后一节很重要——把踩过的坑固化下来，别让下一个人重新踩。

## 文档会滞后于代码

以代码为准；改到相关代码时顺手把对应段落更新掉。`docs/backend/backend.md` 是后端的**现状文档**（按能力组织，顶部有硬约束速查表）；`docs/overall-design.md` 写的是**设计**，与代码有出入时以后端文档为准；`docs/frontend-design.md` 是
前端交互；`docs/learning-path.md` 是框架背景，框架升级后要回头核一遍。`README.md` 只写「这是什么 / 怎么跑 / 注意事项」，
**细节一律指向 `docs/`**。

## PR & commit conventions

- 默认分支 `main`，远端 `origin` = `https://github.com/letterbeezps/scode.git`
- Commit 用 conventional commits，英文：`feat:` / `fix:` / `docs:` / `docs(backend):`（带 scope 用括号）
- 保持提交范围单一，一个 commit 一件事

## Security

- **API key 只走 `conf/config.toml`**（gitignore），**不进 `.env`、不入库**
- 后端**只监听 `127.0.0.1`**。**绝不绑 `0.0.0.0`**
- deepagents 是 "trust the LLM" 模型：agent **不会自我约束**，边界必须在工具层/沙箱层强制执行
- 危险操作走人工确认（`HumanInTheLoopMiddleware` + checkpointer），**边界条件必须落盘持久化，不能重算**
- **HITL 的判定判据记在图状态里，不读客户端回传的值**。**恢复挂起的运行有两个硬约束**：请求体带同一个
  `context.permissions`；`command.resume.decisions` 个数必须和挂起时的 `action_requests` 一样多。**框架的 reject 理由字段叫
  `message`，不叫 `feedback`**
- **工作空间不要包含后端仓库**。推荐 `SCODE_WORKSPACE=/path/to/project` 指向单独目录
- **MCP 是一个新的执行/注入面**。**只配信任的服务器**；`conf/mcp.json` 不入库，仓库只提供 `conf/mcp.example.json`
- **文件工具有两条工作空间之外的路径**：`/user-memory/`（`~/.scode/`，**可写**）和 `/user-skills/`（`~/.scode/.agents/skills/`）。
  **两条都能写**——`/user-skills/` 本来的意图是只读入口，但 `FilesystemBackend` 没有只读开关；`/user-memory/` 又指向整个 `~/.scode/`，
  连 `.agents/skills/` 也在内。**这两条路由下只有 `/user-memory/AGENTS.md` 这个记忆文件本身在 `is_memory_path()` 的判定里**
  （写它会被 HITL 拦）；其余路径——`/user-skills/...`、`/user-memory/.agents/skills/...`、`/user-memory/` 下的其他文件——
  **都不在判定里，不受 HITL 覆盖**。agent 仍能读工作空间里任何文件（包括 `conf/config.toml` 里的 api_key），
  **这块也没被 HITL 覆盖**
- **目录选择靠系统原生弹窗**（`POST /workspaces/pick`），后端不提供「列目录」接口。该端点会阻塞到用户选完，后端仍只监听
  `127.0.0.1`
