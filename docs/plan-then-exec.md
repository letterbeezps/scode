# scode 的 plan-then-exec 能力

> 这份文档讲 scode 现在**具备的**长任务能力：怎么规划、清单存在哪、运行崩了怎么接回来、哪些是硬约束哪些只是软引导。
>
> 体例跟 [`docs/interview.md`](interview.md) 一致：每节给**能直接说出口的答案**、**代码锚点**（`文件:行号`，对应当前仓库状态）、**追问预案**（大概率会被深挖的方向）。
>
> 只写当前状态，不写演进历史。机制细节的后端版本在 [`docs/backend/backend.md`](backend/backend.md) §3.22 / §3.23，硬约束清单在 [`AGENTS.md`](../AGENTS.md) 第 24 / 25 条。

---

## 0. 30 秒版本

> scode 现在能规划长任务并把计划持久化下来，靠三件事叠在一起：
>
> 一是**任务清单**——模型用 `write_todos` 把要做的步骤列成清单，写进**图状态**（`todos` 键）。图状态由平台的 checkpointer 落盘，所以**运行崩了、进程重启了、页面刷新了，清单都还在**，前端从 `/threads/{id}/state` 的 `values.todos` 还原，用户能看到当时停在哪一条。
>
> 二是**兜底镜像**——同一份清单另写一份到 `<工作空间>/.scode/todos.json`。会话删了它还在，可以拿去新会话接着做；agent 自己也能 `read_file` 把计划读回来。
>
> 三是**执行侧不被打断**——`execute` 的默认超时从框架的 120 秒抬到 **600 秒**，模型还能单独传 `timeout` 到 3600 秒。原来的 120 秒会把 `pnpm build` / `uv sync` / `pytest` 这类命令两分钟就杀掉，agent 只拿到一条没有线索的 tool error。
>
> 需要说清的边界：**清单是模型自己产的，不是编排器强制它产的**。没有任何机制保证模型一定写清单、一定把清单标对。框架只提供护栏（同一轮不能并行调多次 `write_todos`）。「写了清单之后按清单做」靠的是提示词里的行为准则，属于**软引导**。

**关键词锚点**：`stupid_code/graph/todo.py:94`（挂载）、`stupid_code/graph/todo.py:126`（镜像钩子）、`stupid_code/graph/agent.py:172`（中间件栈里的位置）、`stupid_code/graph/backend.py:55`（超时常量）。

---

## 1. 要解决什么问题

### 1.1 长任务崩掉的两个真凶

**能直接说出口的答案**：长任务断掉不是单一原因，实测下来是两个独立的问题，各修各的。

| 症状 | 真凶 | 修法 |
|---|---|---|
| 命令跑到一半被杀掉，agent 拿到一条没线索的 tool error | deepagents 的 `LocalShellBackend` 默认只给 **120 秒**（`deepagents/backends/local_shell.py:23` 的 `DEFAULT_EXECUTE_TIMEOUT`），本项目原来没覆盖 | 抬到 **600 秒**，并教模型对已知长命令自己传 `timeout`（上限 3600 秒） |
| 模型「忘了」自己在干什么，重复做已经做过的事 | 上下文被压缩后，早期的清单消息进了摘要区，模型看不见清单了 | 见 §5（压缩时把当前清单拼进摘要，模型仍然看得见） |

**第一个是真凶，第二个靠「压缩时把清单拼进摘要」堵上**。两者的区别在于：第一个是**框架默认值太小**，改一行常量就够；第二个是**压缩机制和清单机制在架构上没对齐**——清单住在图状态里，压缩管的是消息历史，两条路不通，所以要由压缩中间件主动把状态里的清单送进摘要（§5.5）。

**代码锚点**：`stupid_code/graph/backend.py:55`（`EXECUTE_TIMEOUT_SECONDS = 600`）、`stupid_code/graph/backend.py:160`（传给 backend）、`stupid_code/config/prompts.py:83`（教模型自己传 timeout）。

### 1.2 排除掉的几个「嫌疑人」

**能直接说出口的答案**：查崩溃原因时容易先怀疑错方向，这几个都排除过：

- **`recursion_limit`**：框架默认 10007（`langgraph/_internal/_config.py:32`），实测最大 step 只到 64，离上限差两个数量级。不是它。
- **平台 run 级超时**：不存在这个机制。跑多久平台都不管。
- **checkpoint 尺寸上限**：没有。状态涨多大都照写。
- **`RepeatedCallMiddleware`**：它**只返回一条错误消息，不抛异常**（`stupid_code/graph/repeated_calls.py:199`）。抛异常会中断整轮运行，这里刻意不抛，所以它不会导致崩溃。
- **平台的错误打码**：`langgraph_api/serde.py` 把非白名单异常统一打成 `An internal error occurred`。所以**前端看到的报错永远不能当根因**，排查必须看后端日志。

**追问预案**：
- *"你怎么确定不是递归上限？"* → 看 checkpoint 里的 step 数，跟上限比一个数量级就够。
- *"那用户说『报错了』的时候你先看什么？"* → 先看后端日志的原始异常，再看是不是 shell 命令超时（tool error 里有超时字样、命令本身是构建/装包/跑测试），最后才看上下文窗口。
- *"为什么平台要打码？"* → 不打码会把内部路径和异常类型泄给前端。代价是排查必须看日志——这是取舍，不是 bug。

---

## 2. 能力全景

```
用户请求
   │
   ▼
┌─────────────────────────────────────────────────┐
│ 规划：write_todos                                │
│   模型自己决定要不要写、写什么                     │
│   → 图状态 todos 键  ┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈  │
│   → 消息历史 ToolMessage ┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈  │
└─────────────────────────────────────────────────┘
   │                          │
   ▼                          ▼
┌──────────────────┐   ┌────────────────────────────┐
│ 执行             │   │ 兜底镜像                    │
│  execute(600s)   │   │  <workspace>/.scode/        │
│  单条可覆盖 3600s│   │    todos.json               │
└──────────────────┘   └────────────────────────────┘
   │                          │
   ▼                          ▼
   run 崩了 / 进程重启 / 页面刷新
   │
   ▼
┌─────────────────────────────────────────────────┐
│ 恢复                                              │
│  checkpoint → /threads/{id}/state → values.todos │
│  → 前端 restoreTodos → 侧边栏「待办」            │
└─────────────────────────────────────────────────┘
```

**三条线各自的职责**：

| 线 | 解决什么 | 失败会怎样 |
|---|---|---|
| **规划**（`write_todos`） | 让模型先想清楚再动手，进度对用户可见 | 没写清单 → 这个能力等于不存在（**没有任何东西强制它写**） |
| **兜底镜像**（`.scode/todos.json`） | 会话没了还能接着做 | 写失败只记 warning，不打断运行 |
| **执行**（`execute` 超时） | 别让长命令半路被杀 | 120 秒 → 长构建必断 |

---

## 3. 规划：清单是怎么产生的

### 3.1 清单是模型自产的

**能直接说出口的答案**：`write_todos` 是一个**普通的工具**，模型自己决定什么时候调、调什么。框架不提供任何强制触发器——没有「任务超过 N 步就必须先列清单」这类机制，也没有任何东西在模型不写清单时报警。

框架只做**一道护栏**：`after_model` 拦截同一轮里并行多次调用 `write_todos`（`langchain/agents/middleware/todo.py:286`）。因为 `write_todos` 是**整体替换**清单而不是追加，并行调多次会产生「哪一次生效」的歧义。

**这跟另外两个机制形成对照**，值得讲清楚：

| 机制 | 触发方式 | 强制吗 |
|---|---|---|
| `write_todos` | 模型自己判断 | ❌ 不强制，无收尾检查 |
| `ask_user`（§2.5 的 HITL 变体） | 模型在 `after_model` 里主动调 | ❌ 不强制，但调了就挂起，**必须等答案** |
| `RubricMiddleware` | 图状态里有 `rubric` 时激活（唯一写者是 `/goal`） | ✅ 强制：模型要收尾时 grader 子 agent 按 rubric 逐条验收，不通过就打回返工（最多 3 轮） |

**代码锚点**：`langchain/agents/middleware/todo.py:286`（护栏）、`stupid_code/graph/todo.py:75`（中文行为准则）、`stupid_code/graph/agent.py:61`（rubric 的建图配置）。

**追问预案**：
- *"模型不写清单怎么办？"* → 就是不写，这个能力退化。但**不会更糟**——没有清单时 agent 照样能干活，只是进度不可见、崩了接不回来。所以这是「能力增强」不是「正确性保证」。
- *"能不能强制它写？"* → 有几条路，各有代价：`after_model` 硬推（强制每轮更新，成本高、噪音大）、rubric 验收（把「清单标对了吗」写进验收标准，但只在 rubric 激活时生效）。当前两条都没做。

### 3.2 行为准则写在中间件里，不在主提示词里

**能直接说出口的答案**：`write_todos` 的使用准则写在 `stupid_code/graph/todo.py` 的 `TODO_SYSTEM_PROMPT`（第 75 行），**不在** `config/prompts.py` 的主系统提示词里。

理由跟 skill 一样：**能力由中间件带来，准则就跟中间件住在一起**，避免两份真相。主提示词里只留一句「write_todos 的行为准则不写在这里」做交叉引用（`stupid_code/config/prompts.py:60`）。

准则的内容（中文，框架原文是英文）：

- **先列清单再动手**——清单写完就把第一条标成进行中，然后开始做。
- **做完一条立刻标完成**，别攒着一起标。
- **没干完就别标完成**——卡住、报错、只做了一半的留着进行中。半成品标完成等于把活藏起来。
- **卡住就记一条新的**——写「要解决什么」进清单，别在原地反复试。
- **三步以内的简单活不用写清单**——避免过度使用。
- **清单只是进度工具，不是交付物**——用户要的东西必须写在正文里。

最后一条是关键：**把最后一条标完成，不等于回答了用户**。这个提醒防止 agent 把「清单写完了」当成「活干完了」。

**工具描述用框架自己的**（`langchain/agents/middleware/todo.py:52` 的 `WRITE_TODOS_TOOL_DESCRIPTION`），不抄一份——框架那份已经写清了参数形状和三种状态，抄就成了两份真相。

**代码锚点**：`stupid_code/graph/todo.py:75`、`stupid_code/graph/todo.py:94`（`build_todo_middleware`）、`stupid_code/config/prompts.py:60`。

### 3.3 清单落成两条平行产物

**能直接说出口的答案**：框架的 `write_todos` 工具返回一个 `Command`，`update` 里带两样东西：

```python
return Command(
    update={
        "todos": todos,
        "messages": [ToolMessage(f"Updated todo list to {todos}", tool_call_id=tool_call_id)],
    }
)
```

（`langchain/agents/middleware/todo.py:140`）

于是清单同时存在于两个地方，**用途完全不同**：

| 落点 | 模型看得到吗 | 前端读得到吗 | 作用 |
|---|---|---|---|
| 图状态 `todos` 键 | ❌ **看不到** | ✅ 读 `/state` 的 `values.todos` | **权威副本**，随 checkpoint 持久化 |
| 消息历史里的 ToolMessage | ✅ **看这个** | ✅ | 模型唯一能感知清单的途径 |

**这是个容易讲错的点**：清单在**图状态**里，但**模型看不见图状态**。模型能看见的只有消息历史里那条 `Updated todo list to [...]`。实测第 2 轮的模型请求：系统提示词里**不含**清单（False），消息历史里**含**清单（True）。

而且清单在历史里**出现两次**：
1. `ai` 消息的 `tool_calls[].args` 里（模型自己写的那份参数）
2. `tool` 消息的回显正文里（`Updated todo list to [...]`）

**代码锚点**：`langchain/agents/middleware/todo.py:140`（工具返回）、`langchain/agents/middleware/todo.py:201`（`state_schema = PlanningState`）。

**追问预案**：
- *"为什么模型看不见图状态？"* → LangGraph 的图状态是**图内部的数据**，模型只能通过消息历史看到东西。要让模型看见清单，得把它拼进系统提示词或消息里——这也是 §5 那个加固方案的思路。
- *"那清单写进状态到底给谁看？"* → 给**前端**和**恢复流程**看。用户看到的「待办」面板、崩溃后接回来的进度，都是从这儿来的。

### 3.4 图状态里怎么多出 `todos` 这个键

**能直接说出口的答案**：框架的 `TodoListMiddleware` 声明了 `state_schema = PlanningState`（`langchain/agents/middleware/todo.py:201`），而 `PlanningState` 里有一个字段：

```python
todos: Annotated[NotRequired[list[Todo]], OmitFromInput]
```

（`langchain/agents/middleware/todo.py:42`）

`create_agent` 会把所有中间件的 `state_schema` 合并进图的输入/输出状态 schema（`langchain/agents/factory.py:1232`）。所以 `todos` 就成了图状态的一个正式键，跟 `messages` 平级。

**平台端点本身不做任何 special-case**：`langgraph_api/state.py:97` 就是 `"values": state.values`，直接把 checkpoint 里的原始 values 吐出来。**它不是平台为清单加的功能**，是清单住进了本来就会被持久化的状态。

同样的机制早就在用——子 agent 会话通道 `scode_subagent_sessions`（`stupid_code/graph/subagent_trace.py`）就是这么进的。

**代码锚点**：`langchain/agents/middleware/todo.py:201`、`langchain/agents/factory.py:1232`、`langgraph_api/state.py:97`。

**追问预案**：
- *"加个状态键要改平台吗？"* → 不用。图状态 schema 是应用自己声明的，平台只负责存和取。
- *"`OmitFromInput` 是什么意思？"* → 只排除**输入** schema（不让 run 的 input 里带 `todos`），输出 schema 里还在，所以 `values.todos` 读得到。

### 3.5 为什么 `.name` 必须报成框架那份的别名

**能直接说出口的答案**：deepagents 按中间件的 `.name` 合并——**名字撞上已有槽位就原地替换，不撞就多挂一份**。

所以本项目的 `TodoFileMirrorMiddleware` 必须把 `.name` 设成框架那份的公开别名：

```python
_FRAMEWORK_TODO_NAME = TodoListMiddleware.__name__
name = _FRAMEWORK_TODO_NAME
```

（`stupid_code/graph/todo.py:61`、`stupid_code/graph/todo.py:124`）

**为什么必须顶掉而不是多挂一份**：两份清单中间件同时跑，会注册**两个 `write_todos` 工具**，模型的工具 schema 里出现重名项。实测真实图上 26 个工具里 `write_todos` **只注册一个**——这是顶掉生效的证据。

**为什么现在还需要顶掉**：框架 0.7.28 默认不带它（见 §3.6），但 `openai-codex` 那个 harness profile **会自己带**。模型换到 Codex 系列时，框架那份就在栈里了，那时候必须靠同名顶掉，否则立刻出现两个 `write_todos`。

**关键点：别名是从框架那里问出来的，不是写死的字面量**。框架升级改了公开别名，这里跟着变；写死的话升级后静默变成两份中间件同时跑。

**代码锚点**：`stupid_code/graph/todo.py:61`、`stupid_code/graph/todo.py:124`。

**追问预案**：
- *"顶掉框架那份会不会丢功能？"* → 不会。框架那份现在默认不在栈里（§3.6），本项目这份是它的**子类**，功能是它的超集。将来框架默认带上了，顶掉也顶的是同一个类的东西。
- *"同类还有哪些？"* → 压缩中间件（`graph/compaction.py`）、skill 中间件（`graph/skills.py`）都是同一个路子。

### 3.6 deepagents 0.7.28 不默认带它

**能直接说出口的答案**：**deepagents 0.7.28 默认不带 `TodoListMiddleware`**。框架里只有 `openai:gpt-5.x-codex` 那一个 harness profile 会自己挂：

```python
middleware: list[AgentMiddleware[Any, Any, Any]] = [TodoListMiddleware()]
```

（`deepagents/profiles/harness/_openai_codex.py:77`）

它带的原因是 **Codex 的系统提示词里引用了 `write_todos`**——那个 profile 的提示词依赖这个工具，不带就跑不起来。本项目的模型命不中这个 profile，所以**必须显式加**。

**忘了加的后果很隐蔽**：模型就是没有 `write_todos` 这个工具。它不会报错，只会在需要规划的时候自己硬扛。

> ⚠️ `.agents/skills/deep-agents-orchestration` 那份 skill 文档声称 `TodoListMiddleware`「自动包含在 `create_deep_agent()` 里」——**这是过时的**，跟框架源码对不上。写代码前查 skill 有用，但这条要跟源码核对。

**代码锚点**：`deepagents/profiles/harness/_openai_codex.py:77`、`stupid_code/graph/agent.py:160`（建图时的注释）。

**追问预案**：
- *"那 skill 文档不可信？"* → 不是不可信，是**会滞后**。skill 是快照，框架是活的。冲突时以框架源码为准。
- *"怎么快速验证框架到底带没带？"* → 数工具：建图之后把工具表列出来，数 `write_todos` 出现几次。

### 3.7 位置：必须在记忆中间件前面

**能直接说出口的答案**：中间件列表里**越靠前越外层**，越靠后追加的系统提示词块也越靠后。清单中间件靠 `wrap_model_call` 往系统提示词里追加一段说明。

所以它必须排在记忆中间件**前面**：

```python
middleware=[
    ...
    build_todo_middleware(),      # agent.py:172
    build_memory_middleware(),    # agent.py:172
    ...
]
```

**为什么**：记忆中间件会往它当时看到的**最后一块**加 prompt-caching 断点。清单块排在记忆后面，就落到断点**之外**——每轮不进缓存，前缀缓存被打穿。

实测真实图上的系统提示词块序（抓 `ChatAnthropic.invoke` 的入参拿到）：

```
作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 长期记忆 → 技能库
                                    ^^^^^^^^^^      ^^^^^^^^^^
                                    清单块(4) < 记忆块(5) ✅
```

清单块在记忆块前面 ✅，断点之内 ✅。

**另一个差异**：清单中间件**不进** deepagents core 栈的固定槽位（不像 skill 中间件那样被 deepagents 接管），所以**这里列表里的位置就是它的最终位置**。

**代码锚点**：`stupid_code/graph/agent.py:172`、`stupid_code/graph/agent.py:153`（build_compaction_tool_middleware）、`stupid_code/graph/agent.py:155`（build_skills_middleware）。

**追问预案**：
- *"为什么 skill 中间件不一样？"* → deepagents 会从传入的中间件**推断** `skills` 并在 core 栈里占槽位，结果 skill 中间件落到自定义块的**末尾**——记忆块不再是最后一块，技能块落在缓存断点之外。修好要改 `.name`，但那会让 general-purpose 子 agent 失去 skill。这个取舍单独处理，跟清单无关。
- *"清单块具体长什么样？"* → 见 `stupid_code/graph/todo.py:75`，中文的「## 任务清单」小节。

---

## 4. 持久化与恢复

### 4.1 图状态那份是权威副本

**能直接说出口的答案**：`todos` 键是图状态的正式字段，图状态由**平台的 checkpointer 落盘**（`stupid_code/graph/persistence.py` 的 SQLite）。

这意味着清单跟着会话的持久化机制一起走：

- 运行崩了 → 清单还在
- **后端进程重启 → 清单还在**
- 页面刷新 → 清单还在（前端重新拉 `/state`）
- 会话被删 → 图状态没了（但镜像文件还在，见 §4.4）

**实测**：杀掉后端进程再启动，`/threads/{id}/state` 的 `values.todos` 完整、消息 21 条——**清单跨进程重启存活**。

**代码锚点**：`stupid_code/graph/persistence.py`、`stupid_code/langgraph.json`（checkpointer 配置）、`stupid_code/graph/todo.py:18`（模块 docstring 里的落点表）。

**追问预案**：
- *"持久化层改了吗？"* → **没改**。`graph/persistence.py` 和 `stupid_code/langgraph.json` 一字未动。崩溃恢复机制是既有的，本次只是让清单住进那个本来就会被持久化的状态。
- *"为什么不用单独的持久化？"* → 单独存一份就得自己处理一致性（写清单和写 checkpoint 哪个先）。住进图状态，持久化是**免费搭车**的——同一套 checkpoint、同一个事务边界。

### 4.2 前端怎么还原

**能直接说出口的答案**：走 `/threads/{id}/state` 这条路，`values.todos` → `restoreTodos` → `todoStore`。

链路：

```
GET /threads/{id}/state
   → values.todos
   → extractTodos(values.todos) ?? []        thread.ts:187
   → ThreadSnapshot.todos                    thread.ts:173
   → restoreTodos(threadId, snapshot.todos)  conversationStore.ts:360
   → useTodoStore.updateTodos()              todoStore.ts:20
   → 侧边栏「待办」                           TodoList.tsx:66
```

`restoreTodos` 挂在**五个还原点**（`conversationStore.ts`）：

| 行号 | 场景 |
|---|---|
| 397 | `refreshThread`——恢复结束后以 `/state` 为准对齐 |
| 469 | 轮询恢复：发现 `interrupts`（人工确认挂起） |
| 480 | 轮询恢复：发现 `askUser`（问用户挂起） |
| 489 | 轮询恢复：`state.next` 为空（run 已结束） |
| 939 | 线程加载（切线程 / 打开会话） |

**空数组时不清空已有的**：

```ts
function restoreTodos(threadId: string, todos: Todo[]): void {
  if (todos.length === 0) return
  useTodoStore.getState().updateTodos(threadId, todos)
}
```

（`web/src/store/conversationStore.ts:360`）

理由：`/state` 快照可能是**旧的**（比如运行刚开始、模型还没写清单），这时候把侧边栏已有的清单抹掉反而是倒退。

**代码锚点**：`web/src/api/thread.ts:187`、`web/src/store/conversationStore.ts:360`、`web/src/store/todoStore.ts:20`、`web/src/components/sidebar/TodoList.tsx:66`。

**追问预案**：
- *"实时更新走哪条路？"* → SSE。`events.ts` 里从工具调用的参数里抽清单，`TODO_TOOLS` 命中就发一个 `todos` 事件（`web/src/api/events.ts:414`）。还有一条从 `ai` 消息的 `tool_calls` 反推的路径（`events.ts:471`），处理 `messages` 档的累积快照。
- *"为什么要两条路径？"* → 事件可能从 `updates` 档来，也可能从 `messages` 档来，两档都订阅（见 `docs/interview.md` §3.2），所以两个来源都要能抽。

### 4.3 镜像：同一份清单写第二遍

**能直接说出口的答案**：`TodoFileMirrorMiddleware` 在框架那份清单中间件之上加一件事——`write_todos` 执行完之后，把同一份清单写成 `<工作空间>/.scode/todos.json`。

**为什么要有第二份**：

1. **会话删了，清单文件还在**——可以拿去新会话接着做。
2. **agent 自己能读回来**——`read_file("/.scode/todos.json")`。这在压缩把清单吃掉之后特别有用（§5）。

**挂在 `wrap_tool_call` 上而不是 `after_model`**：

```python
def wrap_tool_call(self, request, handler):
    result = handler(request)
    self._mirror(request, result)
    return result
```

（`stupid_code/graph/todo.py:126`）

理由：清单是在**工具节点**里更新的，`after_model` 要等下一轮模型调用才看得到新值——那正好错过「写完清单就崩」的场景。`wrap_tool_call` 在工具执行完的当下就能拿到新清单。

**镜像文件的内容**：

```json
{
  "updated_at": "2026-11-24T09:15:33+08:00",
  "thread_id": "…",
  "todos": [{"content": "…", "status": "in_progress"}]
}
```

**写失败不打断运行**：镜像是便利网，不是关键路径。写不进去就记一条 warning，agent 这一轮照常干活：

```python
except OSError as exc:
    logger.warning("任务清单镜像写入失败：%s", exc)
```

（`stupid_code/graph/todo.py:157`）

**异步路径必须把文件操作丢进线程**：

```python
async def awrap_tool_call(self, request, handler):
    result = await handler(request)
    await asyncio.to_thread(self._mirror, request, result)
    return result
```

（`stupid_code/graph/todo.py:136`）

原因：**langgraph dev 装了 blockbuster**，事件循环里直接写文件会抛 `BlockingError`，整个 run 挂掉。这是本项目踩过多次的坑（工作空间校验、记忆写入都踩过同一个）。

**代码锚点**：`stupid_code/graph/todo.py:126`、`stupid_code/graph/todo.py:136`、`stupid_code/graph/todo.py:146`（`_mirror`）、`stupid_code/graph/todo.py:189`（`_write_todo_file`）、`stupid_code/graph/todo.py:50`（`TODO_FILE_RELPATH`）。

### 4.4 镜像的粒度是工作空间，不是会话

**能直接说出口的答案**：**镜像文件按工作空间存，不按会话存**。同一个工作空间里开两个会话，清单文件会被**后写的那份盖掉**。

图状态那份不受影响（按 thread 存）。所以：

- 「同一时刻两个会话在同一工作空间跑」→ 镜像文件里只有最后一份，清单本身在图状态里都好好的
- 「拿镜像文件去新会话接着做」→ 拿到的可能是另一个会话的清单，要自己看一眼

这是**刻意的取舍**：镜像的作用是「会话没了还能捞回来」，按会话拆文件会让「捞回来」变得需要先知道 thread id。按工作空间一份更符合它的用途。

**代码锚点**：`stupid_code/graph/todo.py:23`（模块 docstring 里写明了这个粒度）、`stupid_code/graph/todo.py:189`。

**追问预案**：
- *"那会话 A 的镜像被会话 B 覆盖了怎么办？"* → A 的清单在 A 的图状态里，没丢。丢的只是那份「可以拿去新会话」的快照。
- *"为什么不按 thread_id 分文件？"* → 可以，但那样「捞回来」要先知道 thread id——而会话都删了，用户未必还记得。

### 4.5 前端文档里那条过时描述

**能直接说出口的答案**：`docs/frontend-design.md` §7.6 写着「**当前状态：只有 mock 能产生待办**」，§3.0 的表格也写着「真实后端未注册 `write_todos`」。

**这两条现在是错的**——真实后端已经注册了 `write_todos`，mock 和真实后端两条路都验过。写这份文档时按现状改掉。

顺带一个仍然成立的事实：**真实事件不带 `toolCallId`**——`extractTodos()` 没把当前工具调用的 id 写进 todo，所以点待办跳转的「定位到对应工具调用卡片」在真实后端上做不了（mock 的种子数据带这个字段）。这是 §7.6 里另一条独立于本次改动的缺口。

**代码锚点**：`docs/frontend-design.md`（§3.0 表格、§7.6）、`web/src/api/events.ts:118`（`extractTodos`）。

---

## 5. 压缩对清单可见性的影响

### 5.1 模型看得见清单吗

**能直接说出口的答案**：**看得见**。两件事要分开说。

- **弄丢**？不会。`todos` 是图状态的键，压缩不碰它。
- **看不见**？也不会。框架给的 `write_todos` 工具返回是**一条消息**（`ToolMessage("Updated todo list to [...]")`），
  而框架往系统提示词里追加的只是**静态用法说明**（`langchain/agents/middleware/todo.py:231-256`），
  不含清单内容——所以压缩会把那条消息折进摘要，模型就真的看不见了。
  本项目的压缩中间件在压缩时**把当前清单拼进摘要末尾**（§5.5），模型看的是
  `[摘要消息（含清单）] + 原始消息[cutoff:]`。

### 5.2 压缩在哪发生

**能直接说出口的答案**：deepagents 的压缩发生在 **`wrap_model_call`**（不是 `before_model`）。`before_model` 返回 `None` 是正常的——它不在那个钩子里干活。

压缩的阈值和保留策略：

```python
trigger: ('tokens', 170000)
keep:    ('messages', 6)
```

实测自 `compute_summarization_defaults(model)`（`deepagents/middleware/summarization.py:263`）。本项目的模型（MiniMax-M3）`profile=None`，走的是**无 profile 分支**——不按上下文窗口比例算，直接用固定值。

一个推论：`_over_budget` 因无 profile **恒 False**（`deepagents/middleware/summarization.py:1447`）——**没有「按窗口比例的保护线」**，只有绝对 token 阈值这一个问题。

**代码锚点**：`deepagents/middleware/summarization.py:263`、`deepagents/middleware/summarization.py:1526`（`wrap_model_call`）、`stupid_code/graph/compaction.py:152`。

### 5.3 实测：清单字样怎么消失的

**能直接说出口的答案**：deepagents 的压缩**不删原始消息**——它用「摘要事件」的方式：状态里记一个 `_summarization_event`，模型请求时按事件重算出「有效消息」。

```python
event = request.state.get(SUMMARIZATION_EVENT_KEY)
return self._apply_event_to_messages(request.messages, event)
```

（`deepagents/middleware/summarization.py:844`）

有效消息 = `[摘要消息] + messages[cutoff_index:]`。

**实测**（构造 13 条消息，`cutoff_index` 指向 write_todos 那条 ToolMessage 之后）：

| cutoff | 有效消息条数 | 含「Updated todo list」 | 含 write_todos 参数 |
|---|---|---|---|
| 2（ToolMessage 之前） | 12 | ✅ True | ❌ False |
| 3（ToolMessage 之后） | 11 | ❌ **False** | ❌ False |

**清单就在 cutoff 边界上**——cutoff 越过它，模型就看不见了。

**原始消息仍在状态里**，`_summarization_event` 的 cutoff 只是决定「哪一段被摘要覆盖」。所以技术上那份 ToolMessage 还在 checkpoint 里，只是没进本次模型请求。

**代码锚点**：`deepagents/middleware/summarization.py:844`（`_get_effective_messages`）、`deepagents/middleware/summarization.py:861`（`_apply_event_to_messages`）、`deepagents/middleware/summarization.py:900`（`_compute_state_cutoff`）。

### 5.4 压缩的状态更新不碰 `todos`

**能直接说出口的答案**：压缩的状态更新**只有三个键**：

```python
update={
    SUMMARIZATION_EVENT_KEY: new_event,     # "_summarization_event"
    SUMMARIZATION_SESSION_ID_KEY: session_id,  # "_summarization_session_id"
    "messages": [ToolMessage("Conversation compacted. …")],
}
```

（`deepagents/middleware/summarization.py:2133`）

**没有 `todos`**。所以 `todos` 状态键完全不受压缩影响——清单在图状态里始终是对的。

**这正好也说明了问题的形状**：**状态那条路是通的，消息那条路是断的**。

### 5.5 清单是怎么进摘要的

**能直接说出口的答案**：压缩中间件在写摘要时，**确定性地**把 `state["todos"]` 拼到摘要文本末尾：

```
## 当前任务清单
- [进行中] 把 README 的安装步骤改成 uv 同步
- [待办] 给 config 解析函数补一个类型注解
```

不经 LLM——摘要模型自由发挥就可能漏条目，而清单漏一条等于那条活儿人间蒸发。

**为什么不放系统提示词**（这是最容易被想到、但更差的一个方案）：

- 清单是「这次任务」的进度，属于**任务的历史**，不该占常驻提示词
- 清单每次 `write_todos` 都变，放系统提示词里等于**每轮都在破坏 prompt 缓存前缀**；
  放摘要里则「几次压缩才动一次」

**为什么不从消息里解析清单**（看着省事，其实只对第一次压缩有效）：

那条工具返回**只在第一次压缩前**存在于消息里，第一次压缩后就被折进摘要、再也找不到了。
而长任务恰恰会压缩好几次——所以清单只能从图状态取。

**怎么把状态传给摘要器**：框架的摘要器只拿到「待总结的消息」，拿不到图状态。中间件入口
（`wrap_model_call` / `awrap_model_call`，以及 `compact_conversation` 工具的 `wrap_tool_call`）
把 `request.state["todos"]` 放进一个 **contextvar**，摘要器读出来拼上去。用 contextvar
而不是实例属性：同一个中间件实例被所有会话并发使用，实例属性会串（A 会话的清单漏进
B 会话的摘要）。

**和镜像机制的关系**：互补，不重叠——镜像解决「用户看得见 / agent 能自己捞回来」，
摘要里的这节解决「压缩之后模型仍然记得」。

**代码锚点**：`stupid_code/graph/compaction.py`（`CURRENT_TODOS` contextvar、
`_todos_section()`、`_RuntimeSummaryRunnable._finalize()`、
`_TodoAwareCompactionToolMiddleware`）、`stupid_code/graph/agent.py`（挂载点）。

**追问预案**：
- *"压缩之后 agent 怎么知道清单的？"* → 摘要消息是模型压缩后看到的**第一条**，里面就带着清单。
- *"镜像文件还在吗？"* → 在。压缩不触发镜像写入，镜像是「最后写清单那一刻」的快照。
  但**别指望它兜底**：agent 要自己想起来去读那个文件，那是软引导不是保证。
- *"这条算不算行为改动？"* → 算。模型看到的上下文变了（多了清单），但只多在压缩发生的那一刻。

---

## 6. 与 rubric 验收闭环的分工

**能直接说出口的答案**：plan-then-exec 和 rubric 验收闭环是**两件正交的事**：

| | plan-then-exec | rubric 验收闭环 |
|---|---|---|
| 管什么 | **过程**：有没有计划、计划跟不跟得上 | **结果**：做出来的东西符不符合验收标准 |
| 谁执行 | 主 agent 自己 | 独立的 grader 子 agent |
| 触发 | 模型自己决定 | `/goal` 流程定稿后激活 |
| 强制吗 | 不强制 | 强制：不通过就打回返工（最多 3 轮） |
| 状态 | `todos` 键 | `_rubric_status` |

**两者的正确关系**：plan-then-exec 保证「事情按步骤推进、崩了能接回来」，rubric 保证「最后交出来的东西是对的」。前者不能替代后者——清单全标 completed，rubric 照样可能判不通过。

**如果要加验收**，合理的做法是**把「清单跟实际做的一致吗」写进 rubric 的一条**，让 grader 在已有 transcript 里核对清单和实际动作对不对得上，而不是新造一套机制。

**代码锚点**：`stupid_code/graph/agent.py:49`（rubric 的建图注释）、`stupid_code/graph/agent.py:61`（`RubricMiddleware(model=default_model, max_iterations=3)`）、`stupid_code/graph/agent.py:177`（挂在栈的最后）。

**追问预案**：
- *"rubric 的 grader 用哪个模型？"* → **建图时固定**的 `default_model`。模型切换中间件只换主 agent 的 `request.model`，管不到 grader 子 agent。
- *"rubric 走 input 还是 context？"* → 走 **input**（框架的公开 state key，按 thread 粘滞），不是 context。前端不送这个键——写它的是 `/goal` 流程的后端节点。

### 6.1 rubric 现在也进主 agent 的上下文

**能直接说出口的答案**：框架的 `RubricMiddleware` **只把 rubric 喂给 grader 子 agent**——主 agent 在干活的时候**看不到验收标准**。

结果是 agent 凭自己的理解干完活，grader 再拿用户的标准逐条挑毛病：**同一件事两套口径**。提示词说「建议」，评分按「判据」，agent 觉得被冤枉是必然的。

框架那两个钩子（`before_agent` 重置簿记、`after_agent` 评审加跳转）**都不碰提示词**，所以框架没提供入口——本项目自己写了一个中间件（`stupid_code/graph/goal.py` 的 `GoalContextMiddleware`）补上这一段。

**两个中间件是互补的，不是重复**：

| | `GoalContextMiddleware`（本项目） | `RubricMiddleware`（框架） |
|---|---|---|
| 干什么 | 让 agent **知道**要满足什么 | 判断**满不满足** |
| 在哪生效 | 主 agent 的系统提示词 | 独立的 grader 子 agent |
| 缺了会怎样 | agent 瞎干，最后被 grader 打回 | 没人打分 |

**实测**（真实图 + 真实模型，抓 `ChatAnthropic` 的入参）——系统提示词的块序：

```
[4] ## 任务清单
[5] ## 验收标准      ← GoalContextMiddleware 追加的
[6] ## 长期记忆      ← cache_control 在这块
[7] ## 技能库        ← cache_control 也在这块
```

验收标准块在缓存断点之内 ✅。

**一个隐式依赖**：`rubric` 键能进图状态，依赖的是 `RubricMiddleware.state_schema`——**没挂那个中间件的图里，state 里就没这个键**，goal 中间件读到 `None`。两个必须都挂（scode 真实图两个都挂了）。

**rubric 的唯一来源是 `/goal`**：agent 自己起草、人审过后由**后端**写进 `state["rubric"]`（`stupid_code/graph/goal_flow.py`，机制见 `docs/backend/backend.md` §3.25）。前端不参与——不发送 `rubric` 键，也不手写标准。

机制细节见 `docs/backend/backend.md` §3.24。

---

## 7. 硬约束 vs 软引导

**能直接说出口的答案**：这个能力里**没有一个是「保证」**，全是不同强度的引导。分三档说清楚：

### 7.1 硬约束（框架/平台层面强制，改不动）

| 约束 | 强制方 | 违反会怎样 |
|---|---|---|
| `write_todos` 整体替换清单 | 工具语义 | 并行调用会歧义 → 框架在 `after_model` 拦截 |
| 一轮只能调一次 `write_todos` | 框架 `after_model`（`langchain/agents/middleware/todo.py:286`） | 返回错误 ToolMessage |
| `todos` 住在图状态里 | 框架 `state_schema` | 改不了——但也正因为改不了才稳 |
| 图状态随 checkpoint 落盘 | 平台 | 改不了 |
| `execute` 超时上限 3600 秒 | `FilesystemMiddleware` 的 `max_execute_timeout` | 超过会被框架截 |

### 7.2 半硬（代码里定的，绕过要改代码）

| 约束 | 位置 | 说明 |
|---|---|---|
| 清单中间件排在记忆中间件前面 | `graph/agent.py:172` | 放后面就落到缓存断点外 |
| `.name` 顶掉框架那份 | `graph/todo.py:124` | 不顶就会注册两个 `write_todos` |
| 镜像写失败不抛异常 | `graph/todo.py:157` | 抛了就会打断运行 |
| 异步路径文件操作进线程 | `graph/todo.py:143` | 不进线程会被 blockbuster 拦 |
| `execute` 默认 600 秒 | `graph/backend.py:55` | 改回 120 长构建必断 |

### 7.3 软引导（提示词里说，靠模型自觉）

| 引导 | 位置 | 违反的后果 |
|---|---|---|
| 先列清单再动手 | `graph/todo.py:80` | 模型直接开干，用户看不到计划 |
| 做完一条立刻标完成 | `graph/todo.py:81` | 进度条不更新 |
| **没干完就别标完成** | `graph/todo.py:82` | **清单骗人**——比没有清单更糟 |
| 卡住就记一条新的 | `graph/todo.py:84` | 模型在原地反复试 |
| 三步以内不写清单 | `graph/todo.py:87` | 过度使用，噪音 |
| 清单是进度工具不是交付物 | `graph/todo.py:89` | 把「清单写完」当「活干完」 |
| 耗时的命令自己传 timeout | `config/prompts.py:83` | 600 秒不够时命令被杀 |

### 7.4 明确**没有**的东西

**能直接说出口的答案**：说清楚缺什么，比罗列有什么更能说明设计边界。

- **没有收尾检查**——没有任何东西检查「清单是不是都标完了」「最后一条标完成的时候活真的干完了」。模型可以不更新清单、可以标 completed 但没做完，**没有任何东西报警**。
- **没有强制触发器**——模型不写清单，这个能力就退化，不影响其它功能。
- **没有清单与实际动作的一致性校验**——清单说「改了 A 文件」，模型实际改了 B，没有任何机制发现这个偏差。
- **没有跨会话的清单续接**——镜像文件在，但**没有**「打开新会话自动读上次清单」这个流程；得 agent 自己去 `read_file`，或者用户手动提一句。

**代码锚点**：`stupid_code/graph/todo.py:75`（全部中文准则）、`stupid_code/config/prompts.py:83`（timeout 准则）。

**追问预案**：
- *"如果只能加一个强制机制，你加哪个？"* → `after_model` 检查「有 todo 但这一轮没更新过清单」→ 提醒一次。不是判失败，是提醒。
- *"清单骗人比没有清单更糟吗？"* → 是。用户会信清单——「3/3 完成」看起来就是干完了。清单一旦不可信，它就从「进度可视化」退化成「误导界面」。所以准则里专门写了一条「没干完就别标完成」，并且把「半成品标完成等于把活藏起来」这个理由讲出来。

---

## 8. 手工验证步骤

**能直接说出口的答案**：这个项目没有自动化测试（刻意的取舍，见 `docs/backend/backend.md` §6），验证靠手工步骤。

### 8.1 清单机制

```bash
# 1. 后端图构建 + 状态键检查
cd /Users/1token/Desktop/project/stupid-code && uv run python -c "
import stupid_code.graph.agent as A
print('后端图构建 OK')
"

# 2. 数 write_todos 工具（应该只有 1 个）
# 3. 真实图上跑一轮让模型调 write_todos
# 4. 查清单状态
curl -s http://127.0.0.1:2024/threads/<TID>/state \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['values'].get('todos'))"
```

### 8.2 镜像

```bash
cat <工作空间>/.scode/todos.json
# 期望：updated_at + thread_id + todos，内容与图状态一致
```

### 8.3 崩溃恢复（最关键的一条）

```bash
# 1. 跑一轮，让模型写清单
# 2. 杀掉后端进程（记 PID，精确 kill）
# 3. 重启后端
# 4. 再查 /threads/<TID>/state → values.todos 完整
```

**实测过**：杀掉 PID 再启动，新进程起来后 `values.todos` 完整、消息 21 条。

### 8.4 前端

```bash
cd web && pnpm build && pnpm lint
# 然后：真实后端 + pnpm dev，跑一轮 → 侧边栏出待办 → 刷新页面 → 待办还在
```

### 8.5 块序（改中间件顺序后必须重验）

抓 `ChatAnthropic.invoke` 的入参，看系统提示词块序。期望：

```
作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 长期记忆 → 技能库
```

清单块必须在记忆块**前面**。

### 8.6 压缩后还看得见清单

```bash
# 1. 跑一轮，让模型写清单
# 2. 删掉镜像 <工作空间>/.scode/todos.json（排除「agent 自己去读文件」这条路径）
# 3. 发 /compaction → 再聊一轮 → 再发 /compaction
# 4. 问「照抄你的任务清单，不要读文件」→ 应当逐条答出（含状态）
# 5. 也可以直接看摘要原文：
curl -s http://127.0.0.1:2024/threads/<TID>/state | python3 -c "
import sys,json
ev=json.load(sys.stdin)['values']['_summarization_event']
print(ev['summary_message']['content'])
"
# 期望末尾有 '## 当前任务清单' 和每行 '- [状态] 内容'
```

**实测过**（真实后端 + MiniMax-M3）：压缩两次、镜像已删，agent 仍逐条答出三条并
自述「凭上文摘要中的记录复述，未读取文件」。

---

## 9. 追问速查（按主题）

### 「任务清单」

- 清单谁写？→ 模型自己，**没有任何强制触发器**（`graph/todo.py:75` 只在提示词里引导）
- 清单存哪？→ 两处：图状态 `todos` 键（**权威**，随 checkpoint 落盘）+ `<工作空间>/.scode/todos.json`（兜底镜像）
- 模型看得见清单吗？→ 看得见**消息历史**里那条 ToolMessage，看不见图状态
- 为什么加中间件？→ deepagents 0.7.28 默认不带它，只有 openai-codex profile 带（`deepagents/profiles/harness/_openai_codex.py:77`）
- 怎么保证只有一个 `write_todos`？→ `.name` 报成框架公开别名，靠同名顶掉（`graph/todo.py:124`）
- 镜像粒度？→ **工作空间**，不是会话。同工作空间两个会话会互相覆盖

### 「持久化与恢复」

- 崩溃了清单还在吗？→ 在。`todos` 是图状态的键，checkpoint 落盘（`graph/persistence.py`）
- 改了持久化层吗？→ **没改**。清单住进本来就会被持久化的状态
- 前端怎么还原？→ `/threads/{id}/state` → `values.todos` → `restoreTodos`（5 个还原点，`conversationStore.ts:360`）
- 为什么空数组不清空？→ `/state` 快照可能是旧的，抹掉已有清单是倒退
- 会话删了清单还在吗？→ 图状态没了，**镜像文件还在**（可以拿去新会话接着做）

### 「长任务崩溃」

- 真凶是什么？→ 两个：shell 默认超时 120 秒（已修，抬到 600）+ 压缩把清单吃掉（已修：压缩时把当前清单拼进摘要，§5.5）
- 怎么排查？→ 先看后端日志原始异常（平台把非白名单异常打码成 `An internal error occurred`），再看是不是 shell 超时，最后看上下文
- 递归上限？→ 10007，实测最大 step 64，不是它
- `RepeatedCallMiddleware` 会导致崩溃吗？→ 不会，它只返回消息不抛异常（`graph/repeated_calls.py:199`）

### 「压缩与清单」

- 压缩会弄丢清单吗？→ 不会。压缩的状态更新只有 `_summarization_event` / `_summarization_session_id` / `messages`，**没有 `todos`**（`deepagents/middleware/summarization.py:2133`）
- 那为什么模型看不见了？→ 模型只通过消息历史感知清单，压缩把早期消息换成摘要。实测 cutoff 越过 write_todos 那条 ToolMessage 后，有效消息里就没有「Updated todo list」了
- 压缩阈值？→ `trigger=('tokens', 170000)`、`keep=('messages', 6)`（本项目模型 `profile=None`，走无 profile 分支）
- `_over_budget` 为什么恒 False？→ 无 profile 时没有按窗口比例的保护线
- 怎么修的？→ 压缩中间件把 `state["todos"]` **确定性地拼到摘要末尾**（不经 LLM），清单只从图状态取、不从消息解析（那条消息只存在到第一次压缩）。传递靠 **contextvar**——同一实例被所有会话并发用，实例属性会串

### 「与 rubric 的关系」

- 两者是替代关系吗？→ 不是。正交：plan-then-exec 管**过程**，rubric 管**结果**
- rubric 强制吗？→ 强制。`/goal` 定稿后激活，grader 子 agent 不通过就打回返工（最多 3 轮）
- grader 用哪个模型？→ 建图时固定的 `default_model`，模型切换管不到它

---

## 附：相关文件

| 文件 | 角色 |
|---|---|
| `stupid_code/graph/todo.py` | **本能力的核心**：清单中间件 + 中文准则 + 镜像钩子 |
| `stupid_code/graph/agent.py` | 中间件栈组装（清单在记忆之前） |
| `stupid_code/graph/backend.py` | `EXECUTE_TIMEOUT_SECONDS = 600` |
| `stupid_code/config/prompts.py` | timeout 准则；`.scode/todos.json` 在「本地状态」清单里 |
| `stupid_code/graph/compaction.py` | 压缩中间件；**压缩时把当前清单拼进摘要**（清单可见性的关键，§5.5） |
| `stupid_code/graph/persistence.py` | checkpoint + store（清单的持久化底座） |
| `web/src/api/events.ts` | `extractTodos`（实时路径） |
| `web/src/api/thread.ts` | `ThreadSnapshot.todos`（还原路径） |
| `web/src/store/conversationStore.ts` | `restoreTodos` + 5 个还原点 |
| `web/src/store/todoStore.ts` | 清单的内存态 |
| `web/src/components/sidebar/TodoList.tsx` | 侧边栏「待办」面板 |
| `AGENTS.md` 第 24 / 25 条 | 硬约束 |
| `docs/backend/backend.md` §3.22 / §3.23 | 后端机制细节 |
| `docs/interview.md` | 同一套机制在整体架构里的位置 |
