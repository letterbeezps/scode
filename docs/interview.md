# scode 面试问答准备

面向「AI Agent 开发」岗位面试的自用材料。每题给三样东西：**能直接说出口的答案**、**代码锚点**（面试官要看代码时直接翻）、**追问预案**（大概率会深挖的方向）。

所有代码引用都带 `文件:行号`，行号对应当前仓库状态。

---

## 0. 开场自述（30 秒）

> 我做了一个网页版的 code agent，叫 scode：前端是独立的 Vite + React SPA，后端基于 LangChain Deep Agents + LangGraph，跑在本地，对接真实磁盘和本机 shell。
>
> 它不是玩具 demo，有三个我认为能体现工程判断的地方：
> 一是**上下文管理**——上下文压缩、长期记忆、skill 渐进式披露，这三块都自己接管了框架的实现；
> 二是**HITL**——危险操作的人工确认不是靠提示词约束，是在工具层强制执行的，而且档位判定落在图状态里，不信客户端回传的值；
> 三是**协议层**——SSE 走手写解析，同时订阅 `updates` + `messages` 两档流并自己算增量去重，断线后有三级恢复策略。
>
> 我可以就其中任何一块展开讲。

**关键词锚点**：`stupid_code/graph/agent.py:60`（建图）、`stupid_code/graph/permissions.py:389`（HITL 配置）、`web/src/api/events.ts:246`（事件归一化）。

---

## 1. 架构速览

```
浏览器 (React SPA, :5173)
   │  fetch + ReadableStream 手写 SSE
   ▼
LangGraph Agent Server (:2024)
   │  graph/agent.py → create_deep_agent()
   ├── middleware 栈（顺序有讲究，见 §2.2）
   ├── backend: CompositeBackend → 真实磁盘 + 本机 shell
   └── interrupt_on → HITL 挂起 / 恢复
   ▼
持久化
   ├── checkpoint → SQLite (stupid_code/data/langgraph.db)
   ├── store      → 同一个 SQLite
   └── thread 索引 → .langgraph_api/.langgraph_ops.pckl
```

**规模**：后端 ~6200 行 Python，前端 ~8900 行 TS/TSX。

**一个值得强调的架构选择**：前端和后端是**两个完全独立的项目**——`pyproject.toml` 只管后端，`web/` 是独立的 pnpm 工程，不参与 uv 依赖管理。理由是前端部署形态（静态站 + nginx）和后端（Python 进程 + 本机文件访问）完全不同，混在一个工具链里只会互相拖累。

---

## 2. Agent 核心机制

### 2.1 任务拆解：三条独立的路径

**答题要点**：任务拆解在 agent 场景里不是单点能力，而是三条路径并行，每条解决不同问题。

**路径一：子 agent 委派（上下文隔离）**

主 agent 通过 `task` 工具委派。子 agent 有**独立上下文**——这是关键：委派出去的活（比如"审查 300 个文件的依赖关系"）如果占用主 agent 的上下文窗口，主 agent 自己就废了。

子 agent 的配置在 `conf/subagents.toml`，声明 `name` / `description` / `model` / `permissions` 等。

这里有一个**实测结论**值得讲（`stupid_code/config/prompts.py:31`）：

| 组 | 提示词 | 用户请求 | 结果 |
|---|---|---|---|
| A | 旧（一句话） | "结构化摘要…" | 不委派，自己做 |
| B | 新（只有策略） | "审查 stupid_code/…" | 不委派，自己做 |
| C | 新 + 名单 | 同上 | 不委派，自己做 |
| E | 新（只有策略） | "**用 task 工具委派**，审查 conf/subagents.toml" | 委派 → `reviewer` ✅ |
| D | 新 + 名单 | 同上 | 委派 → `reviewer` ✅ |

两个结论：
1. **提示词里点不点名，模型选子 agent 的结果没差别**——工具描述里那份名单（deepagents 自动从 `subagents.toml` 生成到 `task` 工具的 description 里）就够用，提示词里再抄一份就成了两份真相。
2. **真正决定委派与否的是用户请求**——明说"用 task 工具委派"就委派，不说就自己干。

所以**提高委派率的正确做法是改 subagent 的 `description`（让工具描述里的说明更抓眼），而不是往提示词里塞名单**。这是从实验里拿到的结论，不是拍脑袋。

**路径二：Todo 列表（同一上下文内的进度跟踪）**

deepagents 内置 `write_todos` 工具，前端把它同步到侧边栏。识别方式是工具名命中集合（`web/src/api/events.ts:52`）。

**路径三：验收闭环 Rubric（结果把关）**

`RubricMiddleware`（`stupid_code/graph/agent.py:58`），beta API。图状态里有 `rubric` 时激活：agent 每次要收尾时，由**独立的 grader 子 agent** 按 rubric 逐条验收本次 transcript，不通过就注入 gap 反馈跳回模型返工（最多 3 轮），通过才交付。标准只由 `/goal` 流程产生（前端不送 `rubric` 键）。

注意三个设计细节：
- grader 的模型在**建图时固定**——模型切换中间件只换主 agent 的 `request.model`，管不到 grader。
- rubric 走 **input** 而不是 context：它是框架的公开 state key，按 thread 粘滞。
- 位置不敏感：只有 `before_agent` / `after_agent` 钩子，不碰提示词不碰模型。

**代码锚点**：`stupid_code/graph/subagent_policy.py:55`（子 agent 策略组装）、`stupid_code/config/subagent.py`。

**追问预案**：
- *"委派和并行是什么关系？"* → 互不依赖的子任务可以一次并行派出多个。但**子 agent 的 transcript 回收有个并发坑**：它们共用一个临时键（见 §4.5），靠父图侧从每个 task 调用各自的 `Command.update` 里逐个捞才不丢。
- *"怎么保证子 agent 不越权？"* → 见 §2.5，这是本项目安全设计的核心。

---

### 2.2 上下文管理：四层，各管各的

**答题要点**：上下文管理在这个项目里拆成了四个独立机制，分别解决不同的问题。面试时**能说清这四层各自解决什么问题**，比说清任何一个实现细节都重要。

| 层 | 机制 | 解决什么 | 代码 |
|---|---|---|---|
| **窗口内压缩** | `SummarizationMiddleware` 子类 | 历史太长，超阈值自动摘要 | `graph/compaction.py` |
| **长期记忆** | `MemoryMiddleware` 子类 | 跨会话的事实、偏好 | `graph/memory.py` |
| **能力注入** | `SkillsMiddleware` 子类 | 按需加载的领域流程 | `graph/skills.py` |
| **产物落盘** | `artifacts_root` | 超大工具结果不占窗口 | `graph/backend.py:35` |

#### 2.2.1 压缩（窗口内）

**继承框架的 `SummarizationMiddleware`，但改了三处：**

1. **`.name` 必须报成框架自带那一份的公开别名**（`compaction.py:39`）。deepagents 按中间件 `.name` 合并：名字撞上已有槽位就**原地替换**，不撞就**多挂一份**。不覆盖的话就是两份摘要中间件同时跑——重复压缩、互相打架。

   这里的坑很典型：框架把这个别名同时写在 `name` property 和 `serialized_name` ClassVar 上，但**直接 `return SummarizationMiddleware.name` 拿到的是 property 对象本身，不是字符串**，合并键永远不相等 → 静默变成两份。所以取的是 `serialized_name`。

   而且这个别名**是从框架那里问出来的，不是写死的字面量**——框架升级改了公开别名，这里跟着变。

2. **用 `summarizer=` 接管摘要调用**（`compaction.py:191`）。原因：摘要也是一次模型调用。用户切了模型之后如果还烧旧供应商，压缩历史的钱花在了没人选的模型上。

   实现上有个必须注意的点：**不能用 `RunnableLambda` 包同步函数**。框架调摘要有同步（`invoke`）和异步（`ainvoke`）两条路，`RunnableLambda` 会把同步函数丢进线程池执行，而 `get_config()` 依赖 contextvar，跨线程不一定拿得到 `configurable` → **静默退回默认模型**。所以自己实现了 `invoke` / `ainvoke` 两个方法，异步路径直接在当前任务里 await。

3. **`/compaction` 强制压缩**（`compaction.py:180`）。但判断只看**最后一条用户消息**（`is_compaction_request`）——命令消息会留在对话里（模型要看到它才知道发生了什么），如果判断成"出现过就行"，下一轮会再压一次，历史被反复压缩。

**被压缩的旧消息落到** `<工作空间>/.scode/conversation_history/`，agent 可以 `read_file` 读回来。

**追问预案**：*"摘要用小模型还是大模型？"* → 用当前选中的模型，因为摘要是模型调用的一部分。*"压缩阈值怎么定的？"* → 用框架的 `compute_summarization_defaults(model)`，按模型的上下文窗口算；**不能自己拍脑袋定**，否则顶掉自带那份就等于悄悄改了压缩策略。

#### 2.2.2 Skill（能力注入）

skill 是"某个领域的专门流程、最佳实践和例子"，存成 `SKILL.md`。

**两个作用域**：
- 全局：`~/.scode/.agents/skills/`（固定路径，所有项目共用）
- 项目级：`<工作空间>/.agents/skills/`（目录名是 `.agents` 不是 `.skills`）

**关键设计**：两个源字符串都是**常量**（`skills.py:26`、`:35`），"项目级跟着工作空间走"靠的不是源字符串，而是主 backend 那个**运行期根目录**——`_WorkspaceCwdMixin.cwd` 是个 property（`backend.py:69`）。所以**同一个中间件实例能服务不同项目的对话**。

这是本项目一个反复出现的模式：**图是单例，但工作空间是运行期参数**。整套设计都围绕这一点。

**渐进式披露**：系统提示词里只列名字和说明，完整指令要模型自己 `read_file` 读（要带 `limit=1000`，默认 100 行太小）。用户勾选过的 skill 会被**钉进上下文**（`pinned_skills`），全文作为对话的一部分给模型。

**一个容易踩的坑**（`skills.py:232`）：框架的跳过条件是"state 里已经有 `skills_metadata`"。换工作空间或换勾选时必须**把 `skills_metadata` 摘掉**逼它重读——否则拿 A 项目的 skill 去指导 B 项目的活。

**同样必须顶掉而不是多挂一份**：`.name` 报成框架那一份的公开别名（从 `SkillsMiddleware.__name__` 问出来的）。两份 skill 中间件同时跑，会往系统提示词里塞**两块** skill 列表，模型看到重复条目。

**另一个坑**：`create_deep_agent(skills=...)` **不能传**。传了之后 deepagents 会在 core 栈里挂一份自己的 SkillsMiddleware，我们的中间件只能"顶替"它——顶替保留的是 core 栈里的位置（tail，比记忆中间件更内层），skill 块就会跑到记忆块后面，记忆块就不再是系统提示词的最后一块了。不传的话我们的中间件落进自定义区（排在记忆前面），块序才对。

#### 2.2.3 中间件顺序（中间件的顺序本身就是设计）

`agent.py:115` 的顺序不是随便排的，每一条都有理由：

```
ChatModelSwitchMiddleware   ← 最外层：切换中间件要排在 prompt-caching / memory 之前
WorkspaceMiddleware         ← 紧随其后：记忆中间件要用同一份缓存决定从哪个目录读记忆
PermissionLevelMiddleware   ← 记档位进 state
SubagentSessionBinder       ← 只改写 task 返回值里的一个键，跟顺序无关
compaction
build_compaction_tool_middleware
build_skills_middleware      ← 排在记忆前面：记忆块要留在系统提示词最后一块（缓存断点落在那）
build_memory_middleware      ← 最后一块 = 缓存断点位置
RepeatedCallMiddleware      ← 只在工具调用路径上插一刀，跟顺序无关
rubric                      ← 位置不敏感
```

**规则**：`middleware=` 里越靠前越外层。记忆块必须在最后，因为 prompt-caching 的断点落在那一块上。

---

### 2.3 记忆系统：双作用域 + 写入拦截

**答题要点**：记忆系统我做了四件事，其中两件是"防翻车"的。

#### 2.3.1 双作用域

| 作用域 | 路径 | 生命周期 |
|---|---|---|
| 项目级 | `<工作空间>/.scode-memory.md` | 只对这个项目有效 |
| 用户级 | `~/.scode/memory.md` | 跨所有工作空间共用，**跟着你到每一个项目** |

注入顺序：用户级在前、项目级在后（`memory.py:308`）。框架按 sources 顺序拼接，后面的更靠后、冲突时优先被读到——**项目级更具体，理应压过用户级**。

#### 2.3.2 走 `middleware=` 而不是 `create_deep_agent(memory=...)`

框架的 `memory=` 给的是它那份默认行为：英文通用模板、**不截断**、换工作空间不重读。三个都不合用，所以自己继承 `MemoryMiddleware` 改了四处：

1. **用本项目的中文模板** `_MEMORY_TEMPLATE`（`memory.py:62`）。框架那份英文模板还假设记忆文件一定存在（直接教模型用 `edit_file`），但本项目的记忆文件**可选、不会自动创建**——第一次得用 `write_file`，`edit_file` 对不存在的文件会直接报错。
2. **8000 字上限**（`MEMORY_MAX_CHARS`）。框架把记忆文件**整个**读进系统提示词，**没有截断**。记忆是 agent 自己写的（`edit_file` 追加），会一直涨——实测一个 20 万字符的记忆文件会把系统提示词撑到 20 万字符，直接把上下文窗口顶爆，这一轮 run 就废了。超限时**保留头尾、中间省略**：头通常是 `write_file` 整体重写时整理过的核心约定，尾通常是 `edit_file` 追加的最新记录。截断只影响**注入提示词的内容**，磁盘上的文件不动。
3. **换工作空间就重读**（`memory.py:241`）。框架只在 state 里没有 `memory_contents` 时读一次，不处理的话换目录后还会继续注入旧目录的记忆。
4. **空记忆时不显示框架的英文 `(No memory loaded)`**——框架剥完 HTML 注释后认为是空的会显示这个占位符，我们这边要是还按原始内容判断，会出现"框架说没记忆、我们说有记忆"的自相矛盾。

#### 2.3.3 写记忆要走人工确认（防翻车 #1）

**这是唯一被 HITL 拦下的"影响未来所有会话"的写路径**。

判据：**只看路径，纯字符串判断，不碰文件系统**（`permissions.py:218`）。

为什么必须纯字符串：`when` 谓词跑在工具调用链上，而 `langgraph dev` 装了 **blockbuster**——事件循环里的同步 FS 调用（`os.stat` / `os.readlink`）会被拦下来，整个 run 挂掉。

认这几种写法：
- 虚拟路径 `/.scode-memory.md`（项目级）、`/user-memory/memory.md`（用户级）
- 宿主绝对路径且文件名是 `.scode-memory.md`（软链形态、真实形态都认）
- 用户级绝对路径精确等于 `$SCODE_HOME/memory.md`

最后一条**不按文件名匹配**：`memory.md` 太通用，项目里随便一个 `memory.md` 都不该被当成用户级记忆。

**档位**：`normal` 和 `manual` 都拦，`auto` 不拦（`auto` 的语义就是"不要打断我"）。记忆写入不像 `execute` 那样频繁，代价可以接受。

**判据只看路径、不看内容**——内容每次调用都不一样，恢复时会给出不同答案，框架会直接抛 `ValueError`（decisions 数量对不上）。

**为什么记忆写入必须拦**：代码写错了改掉就行；记忆写错了会一直影响后面每一个会话，用户级那条还会跟着你到每一个项目，而且**没人会知道它是什么时候、为什么写错的**。

#### 2.3.4 已知缺口（防翻车 #2 的反面，主动交代）

**全局 skill 目录同样"影响未来所有会话"，但没被拦**。原因在 `permissions.py:407` 的注释里写清楚了：`is_memory_path()` 只认 `/user-memory/memory.md` 这**一个**文件本身；`/user-skills/...`、`/user-memory/.agents/skills/...`、`/user-memory/` 下的其他文件都不在判定里。

根因是 `FilesystemBackend` **没有只读开关**——`/user-skills/` 本来的意图是只读入口，但实际可写。

**面试时主动说这一条，比被问出来强。** 它体现的是"我知道边界在哪"。

---

### 2.4 工具调用：backend 是安全边界

**答题要点**：deepagents 是 "trust the LLM" 模型——**agent 不会自我约束**。所以边界必须在工具层/沙箱层强制执行，不能靠提示词。

#### 2.4.1 工具集

`ls` / `read_file` / `write_file` / `edit_file` / `delete` / `glob` / `grep` / `execute` / `task`

#### 2.4.2 backend 结构

主 agent 用 `CompositeBackend`（`backend.py:123`）：
- **default**：`WorkspaceShellBackend`（LocalShellBackend + 虚拟模式 + 继承环境变量）
- **route `/user-memory/`** → `~/.scode/`
- **route `/user-skills/`** → `~/.scode/.agents/skills/`
- **`artifacts_root="/.scode"`**

三个细节值得讲：

1. **`inherit_env=True` 是必须的**。默认是空环境，PATH 是空的，`uv` / `python` / `node` 全都找不到。

2. **`artifacts_root` 只有 `CompositeBackend` 认**（`backend.py:159`）。deepagents 会往 backend 里写三类东西：被压缩掉的对话历史（`/conversation_history/`）、超大的工具结果（`/large_tool_results/`）、二进制内容块（`/blobs/`）。默认落在工作空间根目录，也就是**直接落在用户的项目里冒出三个顶层目录**。收拢到 `/.scode/` 下：一个隐藏目录、一条 gitignore 规则，而且跟项目已有的 `.scode-memory.md` 命名一致。
   - 连带后果：受限子 agent 的 backend 要**包一层没有路由的 CompositeBackend**，别改回裸 `FilesystemBackend`——裸的拿不到 `artifacts_root` 属性，产物会退回 `/` 根目录，跟主 agent 的落点分叉。

3. **产物路径必须留在工作空间里**：agent 要能 `read_file` 把落盘的内容读回来（工具消息里就是这么告诉它的）。挪到工作空间外面的话路径出了 `virtual_mode` 的边界，eviction 就变成"存了但读不到"。

#### 2.4.3 `cwd` 是 property，不是实例属性

这是本项目最关键的一个技术手法（`backend.py:56`）。

框架里所有路径解析都从 `self.cwd` 出发，所以改这一个属性就够：文件工具的路径、`execute` 的 shell cwd、glob/grep 的搜索根。

```python
class _WorkspaceCwdMixin:
    @property
    def cwd(self) -> Path:
        return current_workspace()
    @cwd.setter
    def cwd(self, value: Path) -> None:
        """父类构造时会给 cwd 赋值，这里忽略。"""
```

属性查找时**类上的数据描述符优先于实例 `__dict__`**，所以父类 `__init__` 里那句 `self.cwd = ...` 会落到下面的 setter（被忽略），而每次读取拿到的都是当前运行的工作空间。

**一句话总结**：图是单例，但工作空间是运行期参数。整套设计都围绕这一点——backend、记忆、skill、权限判据、MCP 工具的挂载点，全都跟着它走。

#### 2.4.4 `_resolve_path` 的前缀剥离（一个不报错的 bug）

`backend.py:82`：模型看到系统提示词里的**绝对路径**之后，有时会把绝对路径直接传给文件工具（`/Users/me/proj/src/x.py`）。框架会把它当虚拟路径处理，于是文件落到 `<工作空间>/Users/me/proj/src/x.py` 这种奇怪的地方，**而且不报错**。

解法是把"以工作空间绝对路径开头"的写法先剥掉前缀。

**要对着两种路径形态剥**（`workspace.py:73`）：
- `resolved`：真实路径（软链已展开）——文件系统工具的根目录用这个
- `given`：用户给的那条（`~` 展开、`./..` 归一化，但不展开软链）

为什么两种都要：macOS 上 `/tmp` 是软链（真实路径 `/private/tmp`）。用户打的是 `/tmp/proj` 而工作空间根是 `/private/tmp/proj` 时，只拿 `resolved` 去比，`relative_to` 直接失配 → 前缀剥不掉 → 文件落进嵌套目录，还不报错。

**代码锚点**：`graph/backend.py:82`、`graph/workspace.py:73`、`graph/workspace.py:112`。

---

### 2.5 HITL：四个容易做错的地方

**答题要点**：HITL 是这个项目安全设计的核心，也是我踩坑最多的地方。四个坑：判据不能信客户端、决定数量必须匹配、不同工具该给的决定类型不同、以及"换个工具就绕过了确认"。

#### 2.5.1 三档权限

| 档位 | `execute` | `delete` | 写记忆 | 非只读 MCP 工具 |
|---|---|---|---|---|
| `auto` | 不拦 | 不拦 | 不拦 | 不拦 |
| `normal` | 只拦命中危险模式的 | 不拦 | **拦** | 不拦 |
| `manual` | 每条都拦 | 拦 | **拦** | 拦 |

**危险模式是一张正则表**（`permissions.py:49`），15 条，每条带一句人话说明，前端确认卡片直接展示，用户不用猜为什么被拦：

`rm -rf` / `dd if=` / `mkfs` / fork 炸弹 / `shutdown` / `sudo` / `chmod 777` / `chown root` / `git push --force` / `git reset --hard` / `git clean -f` / `curl | sh` / 写系统目录 / `kill -9` / `history -c`。

其中"写系统目录"那条有个反例处理值得讲（`permissions.py:64`）：`2>/dev/null` 这种丢弃输出的写法满地都是，**不能算"写入系统目录"**——否则几乎每条命令都会被拦，拦截就失去意义了。所以用了负向断言排除 `/null` `/stdout` `/stderr` `/fd`。

#### 2.5.2 坑 #1：判据不能信客户端回传的值

框架的 `when` 谓词在**恢复时会再跑一次**，且要求给出同样的答案。

如果档位只从 `configurable` 读，恢复时客户端回传的值一变，结论就变——批准后变成"这条命令要拦"，就永远批不掉了。

**解法：档位记进图状态**（`permissions.py:76`）。`PermissionLevelMiddleware.before_agent` 把档位写进 `scode_permission_level`（`PrivateStateAttr`，不进输出 state 但进 checkpoint），`when` 谓词**优先读 state**，读不到才退回运行配置。

恢复时 `before_agent` 不会重跑（实测），state 里留的就是发起那轮运行时的那一档。

**子 agent 也要挂这个中间件**——子 agent 的 `when` 谓词读的是**子 agent 的** state，不是父图的。

#### 2.5.3 坑 #2：决定数量必须匹配

恢复时请求体带 `command.resume.decisions`，**个数必须和挂起时的 `action_requests` 一样多**。框架在 `HumanInTheLoopMiddleware.after_model` 里校验，对不上直接抛：

```
Number of human decisions (N) does not match number of hanging tool calls (M)
```

整个运行报错。所以前端收的是**数组**，不是单个决定（`web/src/api/run.ts:153`）。

**框架的 reject 理由字段叫 `message`，不叫 `feedback`。**

**恢复时必须原样带回去的还有三样**：`context.permissions`、`context.model`、`context.skills`。理由都是同一个——它们是**任务级参数**，任务参数变了就等于换了个任务。恢复的那一轮不该跟批准前不是同一组参数（`web/src/api/run.ts:140-152`）。

#### 2.5.4 坑 #3：不同工具给不同的决定类型

不是所有工具都给 `edit`（改后再执行）：

- `execute` **允许** `edit`：用户可以在确认卡片上把命令改完再执行，不用"拒绝 → 模型重写 → 再问"地绕一圈。**改完的命令不会再过一遍危险模式判定**——那是用户自己敲的，他比你清楚。
- `delete` / MCP 工具 **不给** `edit`：参数结构由服务器定义，改错一个字段可能比拒绝更糟。要改就让模型重发一次，顺便再过一遍 schema 校验。
- 写记忆 **不给** `edit`：前端能改的只是 `file_path`（路径），改路径不等于改内容——用户改完路径，写进去的还是原来那段内容，**纯误导**。

#### 2.5.5 坑 #4：`delete` 也要拦

`delete` 删目录是**递归**的（框架工具说明写得很清楚），跟 `rm -rf` 等价。但 `delete` 是文件工具、**不走 `execute`**，光拦 `execute` 的话，模型换个工具就把确认绕过去了——"危险操作走人工确认"这个承诺就漏了。

#### 2.5.6 一个必须说清的安全姿态

**`normal` 档只是正则过滤器，不是安全边界**。要确定性就切 `manual`。

而且——**shell 本身仍能绕过文件工具的权限**。框架的硬限制：backend 支持命令执行时，`FilesystemMiddleware` **不接受 `permissions`**（shell 能绕过任何文件权限）。所以声明了 `permissions` 的子 agent 必须换成**无 shell 的 backend**（`graph/backend.py:159`），并且**不继承 MCP 工具**——MCP 工具完全不经过那层，继承过来等于给了它另一条写路径（`graph/subagent_policy.py:93`）。

**子 agent 的三条策略**（`graph/subagent_policy.py:55`）：
1. **继承父级的 `interrupt_on`**。框架的默认语义是"子 agent 规格里写了 `interrupt_on` 就整体替换父级的"——`fixer` 声明了 `write_file`/`edit_file` 的确认之后，`execute` 的人工确认就静默没了。这里显式合并（规格里同名的键优先）。
2. **每个子 agent 挂一份 `PermissionLevelMiddleware`**。
3. **声明了 `permissions` 的子 agent**：摘掉 `permissions`、清空 MCP 工具、换成无 shell 的 `FilesystemMiddleware`。

顺带把 `mode="interrupt"` 的权限规则翻译成 `interrupt_on`（框架的 `FilesystemMiddleware` 自己不认 HITL）。这个翻译依赖框架的**私有模块** `deepagents.middleware._fs_interrupt`——没有公开入口，所以 import 失败时**不能静默降级**：权限该拦没拦是安全问题，必须让加载直接失败（`subagent_policy.py:144`）。

**代码锚点**：`graph/permissions.py`、`graph/subagent_policy.py`、`graph/backend.py:159`。

---

## 3. 流式输出与前后端协议

### 3.1 为什么手写 SSE，不用 EventSource

**这是已定事项，不是我的偏好**（`AGENTS.md` 第 7 条）：**EventSource 不支持自定义 header**。生产环境大概率要给 `/runs/stream` 带鉴权，而原生 `EventSource` 只能靠 URL query 或 cookie 传 token——URL 里的 token 会进访问日志。

所以用 `fetch` + `ReadableStream` 手写解析（`web/src/api/sse.ts`）。

**手写解析器的关键点**：一条事件**完全可能横跨两个网络 chunk**，所以解析器必须持有跨块状态，不能是纯函数。`SseParser` 持有 `buffer` + `pending` 两个状态。

另外处理了：CRLF/单独 CR 的换行风格统一、多字节字符跨 chunk 的解码残余（`decoder.decode(value, { stream: true })` + 结束后再 `decoder.decode()` 补残余）。

### 3.2 双流订阅与去重

**同时订阅两档**（`web/src/api/run.ts:66`）：

| 档位 | 粒度 | 给什么 |
|---|---|---|
| `updates` | 节点级，**节点跑完才推一次** | 工具调用、工具结果、人工确认、todo、子 agent 会话 |
| `messages` | 模型层流 | 实时文本和思考 |

只订阅 `updates` 的话，用户看到的是"卡了 30 秒然后突然刷出全部内容"——没有过程感。

**但两档会重复同一段文本**，而且——**`messages` 给的是累计快照，不是增量**。这是本项目踩得比较实的一个坑。

归一化层（`web/src/api/events.ts:246`）自己算差：

```ts
if (text.length > liveText.length && text.startsWith(liveText)) {
  const delta = text.slice(liveText.length)
  liveText = text
  out.push({ type: 'token', text: delta })
}
```

用 `startsWith` 判断是因为平台偶尔会重发同一份内容，靠这个避免重复追加。

**去重策略是分层的**：
- `sawLiveText`：本回合的文本已经从 `messages` 流实时发过了 → `updates` 里就不再发一遍
- `sawExplicitMessages`：收到过显式语义事件 → 不再从原生事件推导同类数据
- `seenToolCalls`：按 tool call id 去重

**回合边界要重置**（`events.ts:363`）：节点跑完意味着这一回合的模型输出完整落地了，下一回合的流式快照要从头算，否则增量会跟上一回合的尾巴接上。

### 3.3 断线重连：三级降级

**这是本项目前端最复杂的一块**，三层：

```
第 1 级：joinRunStream
   网络断了 → 拿 runId 重新 GET /threads/{id}/runs/{runId}/stream
   ⚠️ 平台 join_stream 只推「接上之后」产生的事件，断线前已产出的内容不补发
   → 所以接回来结束后，必须以 GET /threads/{id}/state 为准刷新

第 2 级：startRecoveryPolling
   join 回来的流也断了 → 退回轮询 GET /threads/{id}/state
   1200ms 一次，最多等 10 分钟
   state 里有 interrupts → 呈现确认卡片
   state.next 为空 → run 结束了，用 state 里的消息覆盖 UI

第 3 级：判定 run 是否还活着
   每 5 轮（6 秒）问一次 GET /threads/{id}/runs
   后端重启会丢掉 inmem 队列里的运行 → state.next 可能永远不为空
   → 不能一直等到超时，确认 run 死了就收尾并提示"上次运行已中断"
```

**关键设计：后端 `on_disconnect: "continue"`**（`web/src/api/run.ts:102`）。浏览器断开后让后端继续跑完，避免半途中断留下脏状态——反正有 checkpoint，恢复时能从状态里接着看。

**前端状态管理上有个坑**（`conversationStore.ts:37`）：轮询恢复用一个**代号**（`recoveryGeneration`）控制退出。切线程 / 用户取消 / 又开始新运行后，旧循环看到代号变了就退出。否则旧轮询会打到已删除的 thread 上，或者把旧线程的结果塞进当前 UI。

**为什么 join 结束后还要以 state 为准刷新**（`conversationStore.ts:667`）：join_stream 不补发断线前的内容，本地流式结果不全，必须用 `/state` 里的完整消息历史对齐。

**代码锚点**：`web/src/api/run.ts:335`、`web/src/store/conversationStore.ts:324`。

### 3.4 并发控制

**前端侧**（`conversationStore.ts:873`）：

```ts
if (!text || state.isGenerating) return          // 同一线程只允许一个 run 在跑
if (state.pendingApproval) {                     // 有待确认的操作时不允许再发
  set({ error: '请先批准或拒绝待确认的操作' })
  return
}
```

**取消要做两件事**（`web/src/api/run.ts:198`）：
1. `controller.abort()` 断掉本地 SSE 连接（立刻恢复 UI）
2. 拿到 run_id 后通知后端真正中止（`POST /runs/{id}/cancel`）

只做第 1 步的话，**后端会继续跑完这次 run，白烧 token**。

还有一处容易漏：`cancel` 里必须**主动补一次 `onEnd()`**——abort 之后循环和 catch 都会被 `settled` 短路，不补的话 UI 会一直卡在"生成中"。

**取消函数不放进 state**（`conversationStore.ts:34`）：`cancelCurrentRun` 是模块级变量——它不是数据，进 state 会白白触发渲染。

**后端侧**：
- 子 agent 可以并行委派，互不依赖的子任务一次派出多个
- MCP 工具调用：每个服务器一条长会话，**同服务器调用串行**（`graph/mcp.py`），不同服务器之间可以并发
- MCP 加载：建图时**逐个服务器并行加载**，单服务器 12 秒预算，加载失败只少它那几个工具，不让后端起不来

### 3.5 成本控制

| 手段 | 位置 | 说明 |
|---|---|---|
| **上下文压缩** | `graph/compaction.py` | 超阈值自动摘要，旧消息落盘 |
| **摘要用当前选中模型** | `compaction.py:191` | 切了模型还烧旧供应商是纯浪费 |
| **记忆 8000 字上限** | `graph/memory.py:36` | 防止记忆文件涨爆窗口 |
| **超大工具结果落盘** | `graph/backend.py:35` | `large_tool_results/`，工具消息里给路径，agent 需要时再读 |
| **prompt caching** | `graph/memory.py:314` | 记忆块加缓存断点，记忆内容变了也不会打穿整个前缀缓存（断点只对 ChatAnthropic 生效，换 openai 协议会静默失效） |
| **模型实例缓存** | `config/model.py:40` | 按 (protocol, model_id, base_url, api_key, budget, extra_body) 缓存，键里带 api_key，改 key 后缓存自然失效 |
| **取消即中止** | `web/src/api/run.ts:198` | 前端取消 → 后端 cancel，不白烧 |
| **重复调用拦截** | `graph/repeated_calls.py` | 同一个 tool 用同一组参数连续失败 3 次就不再执行 |
| **子 agent 隔离** | `graph/subagent_policy.py` | 探索性的活在子 agent 的上下文里烧，不占主 agent 的窗口 |

**重复调用拦截的设计值得单独讲**（`repeated_calls.py`）：

- **签名** = tool 名 + 参数排序后的 JSON。`sort_keys=True` 是关键——参数顺序不同但内容相同的调用必须是同一个签名，否则模型把 `{"a":1,"b":2}` 改成 `{"b":2,"a":1}` 就能绕过去。
- **只数连续**：从消息尾巴往前数，连续的同签名 error 才算，中间隔了别的调用或一次成功就清零。模型失败之后换个参数再试是正常行为，不能因为"它最近失败过"就拦下来。
- **两种 error 不计入**：HITL 拒绝（用户的决策，不是模型重试失败）和**本中间件自己发的拦截消息**。后者是个真实踩过的坑——拦截消息也是 `status="error"`，如果不排除，**拦截消息会把自己算成一次失败，计数越滚越大**（实测：拦一次之后每次都拦，而且提示里的次数会一直涨）。所以拦截消息的标记**必须放在开头**，判定时靠前缀认出。
- **返回消息而不是抛异常**：抛异常会中断整轮运行，但模型可能只需要换个参数就能过。返回一条错误消息让它自己调整更温和。

**代码锚点**：`graph/repeated_calls.py:112`、`web/src/api/run.ts:198`、`config/model.py:40`。

---

## 4. 架构深挖

### 4.1 为什么用 LangGraph（而不是自己撸 ReAct 循环）

**答题要点**：我把这个问题拆成"LangGraph 给了什么"和"我为什么在某些地方还是要自己写"。只说前者是背诵，说清后者才是工程判断。

#### LangGraph 给的

1. **持久化与断点续跑**。checkpoint 存的是**完整的图状态**，不只是消息历史。这意味着中断时挂起的不是一个"等回答的函数调用"，而是整张图的状态——恢复时图从挂起点继续往下跑。这对 HITL 是刚需。
2. **中断/恢复原语**。`interrupt()` / `Command(resume=...)` 是图级别的，不是函数调用级别的。
3. **流式协议**。`stream_mode` 的 `updates` / `messages` / `values` / `events` 四档，各有各的粒度。
4. **状态归约器**。图状态字段可以带自定义 reducer（本项目用它合并子 agent 会话，`graph/subagent_trace.py:78`）。
5. **`context_schema`**。运行期参数有类型、可校验、不落进 `configurable` 那个无类型字典。

#### 为什么在某些地方还是要自己写

**框架 0.x，迭代很快，不能假设框架会给你想要的东西**。本项目里几乎每个核心能力都是"继承框架的实现 + 改几个关键点"：

| 能力 | 框架默认 | 本项目改了什么 |
|---|---|---|
| 压缩 | 英文提示词、摘要用建图时的模型 | 中文流程、摘要用当前选中模型、`/compaction` 强制压缩 |
| 记忆 | 英文模板、不截断、换工作空间不重读 | 中文模板、8000 字上限、换工作空间重读 |
| skill | 源在建图时定死 | 项目级跟运行期工作空间走、用户勾选的钉进上下文 |
| 权限 | 只能靠 `permissions`（且 shell backend 下直接拒绝） | 三档位、危险模式正则表、写记忆也拦 |
| 后端 | 固定根目录 | 根目录是运行期 property |

**具体的"框架坑"要能举例**（这些是面试里最能体现"真的踩过"的部分）：

- **中间件按 `.name` 合并**，撞名原地替换、不撞就多挂一份。要顶掉框架自带的那份，就必须让 `.name` 报成它的公开别名。
- **取框架的公开别名不能用 `ClassName.name`**——那是 property，拿到的是 property 对象不是字符串，合并键永远不相等，静默变成两份中间件同时跑。要用 `serialized_name` 这个 ClassVar。
- **`RunnableLambda` 包同步函数会破坏 contextvar 传播**——跨线程拿不到 `configurable`，静默退回默认模型。
- **`langgraph dev` 装了 blockbuster**——事件循环里的同步 FS 调用会被拦下来抛 BlockingError，整个 run 挂掉。所以 `when` 谓词必须纯字符串判断，路径解析必须 `asyncio.to_thread`。
- **平台会把 run 的 `context` 镜像进 `configurable`**——所以拿不到 Runtime 的地方（摘要路径）还能读到任务参数。

**代码锚点**：`graph/compaction.py:39`、`graph/permissions.py:218`、`graph/workspace.py:292`、`graph/model_switch.py:45`。

### 4.2 SQLite 持久化：两份状态，缺一不可

**这是个容易答错的题**，因为"持久化"在本项目里**分两处**。

#### 配置

`stupid_code/langgraph.json`：

```json
{
  "dependencies": ["."],
  "graphs": { "code_agent": "./graph/agent.py:graph" },
  "http": { "app": "./admin/app.py:app" },
  "checkpointer": { "path": "./graph/persistence.py:checkpointer" },
  "store": { "path": "./graph/persistence.py:store" }
}
```

**四个 path 写死**：挪了要同步改，否则启动找不到模块。

#### checkpoint + store → 同一个 SQLite

`graph/persistence.py`：

```python
async with AsyncSqliteSaver.from_conn_string(DB_PATH) as saver:
    yield saver
async with AsyncSqliteStore.from_conn_string(DB_PATH) as s:
    yield s
```

- **必须用异步版本**：`langgraph_api` 的运行时全部走 `aput`/`aget_tuple` 等异步方法，同步 `SqliteSaver` 的异步方法会抛 `NotImplementedError`。
- **不要加 `sqlite:///` 前缀**：底层连接直接收 conn_string，传文件路径即可。
- **路径与启动 CWD 解耦**：放在包根的 `data/` 下，用 `__file__` 定位。

#### thread 索引在另一个地方（关键）

**`.langgraph_api/` 目录要留着，别删**。里面的 `.langgraph_ops.pckl` 是 **thread 索引**——会话列表的来源。

checkpoint 归 SQLite 管，但**删掉 ops 索引后平台重启就认不出已有 thread**，历史数据躺在 `langgraph.db` 里取不出来。

**持久状态分两处，缺一不可**：
- `stupid_code/data/langgraph.db` → checkpoint（线程状态快照）+ store（长期记忆/向量索引）
- `.langgraph_api/.langgraph_ops.pckl` → thread 索引

#### 另一个持久化陷阱

**`create_deep_agent()` 不能传 `checkpointer`**（`store` 同理，平台是同一处判定）——`langgraph dev` 会直接抛 ValueError。持久化由平台自动处理，在 `langgraph.json` 里配。

#### 设计取舍

**为什么用 SQLite 而不是 Postgres**：单机工具，checkpoint 和 store 放同一个文件便于查看和备份。代价是并发写入能力有限——但后端本来就只监听 `127.0.0.1`，是单人使用场景。

**代码锚点**：`stupid_code/graph/persistence.py`、`stupid_code/langgraph.json`。

### 4.3 模型热切换：换 `request.model`，不重建图

**答题要点**：热切换有三条约束，违反任何一条都会静默出错。

#### 实现

`graph/model_switch.py`。前端每次 run 在 `context.model` 里送 `供应商名:模型名`，中间件在**每次模型调用前**重新读 `conf/config.toml`，用 `request.override(model=...)` 换掉 `request.model`。

框架最终拿 `request.model.bind_tools(...)` 发请求，所以**换的是真的**。

**为什么每次调用都重新读配置**：改了 `base_url`、`api_key`、思考预算都不用重启后端就能生效。构建结果按连接信息缓存（`config/model.py:40`），键里带 api_key，改 key 后缓存自然失效。

#### 约束 #1：`ModelRequest.runtime` 没有 `.config` 属性，但有 `.context`

切模型直接读 `request.runtime.context.model`。只有摘要路径（拿不到 Runtime）才用 `langgraph.config.get_config()` 读平台镜像的 `configurable`。

#### 约束 #2：中间件顺序

`middleware=` 里**越靠前越外层**。切换中间件要排在 prompt-caching / memory 之前——这样内层的 `AnthropicPromptCachingMiddleware` / `MemoryMiddleware` 看到的是**已经换过的模型**，缓存断点才会按新模型决定加不加。

#### 约束 #3：切换只作用于主 agent

`isolated` / `general-purpose` 子 agent 用各自配置里的模型。**别让子 agent 跟着切**。

`mode="fork"` 的子 agent 是例外——它会继承父级**全部 middleware**（deepagents `graph.py` 里 `if is_forked and middleware: ...`），其中就包括 `ChatModelSwitchMiddleware`。不处理的话，fork 子 agent 自己 `conf/subagents.toml` 里配的模型会被父对话选中的模型覆盖。

**解法**（`model_switch.py:136`）：往规格的 `middleware` 里放一个 `.name` 相同、但 `enabled=False` 的实例——deepagents 按 `.name` 合并自定义中间件，同名项原地替换，父级继承来的那个就被顶掉了。

**新增任何 fork 入口时都要调用 `apply_model_switch_policy()`**，别只依赖 `agent.py` 当前这一处。

#### 边界

摘要模型也跟着切，但 **harness profile 和压缩阈值仍按启动模型算**。这是已知的不一致，能接受但得知道。

#### 附带：思考配置的两样东西

**思考要配两样，缺一样就静默失效**：

1. **思考预算**在 `[models.thinking]` 按 `"供应商名:模型名"` 配（单位 token，缺省=不开）。**只有 anthropic 协议支持**——openai 协议配了直接报错，不猜、不静默忽略。
   - Anthropic 要求 `budget_tokens < max_tokens`，给小了输出额度会被思考挤掉，所以 `max_tokens` 按预算的两倍兜底。
2. **供应商私有开关**在 `[models.providers.*.extra_body]`——原样透传进请求 body。典型例子：**MiniMax 带工具时不给 `interleaved_thinking`，思考会被静默丢掉**（不报错、响应里就是没有 thinking 块）。
   - 为什么不给所有 anthropic 端点都带上：官方 Anthropic API 对未知字段严格校验（多余字段直接 400），所以必须由供应商自己声明。

**代码锚点**：`graph/model_switch.py`、`config/model.py:138`。

### 4.4 工作空间：运行期参数，不是建图时配置

**这是本项目最核心的架构约束**，单独一节。

#### 问题

同一张图要服务不同项目的 thread。如果工作空间在建图时定死，就得为每个项目建一张图。

#### 解法

**backend 的根目录是 property**（§2.4.3），跟着当前运行的工作空间走。

#### 四条约束

1. **FS 操作必须走线程**。`langgraph dev` 的 blockbuster 会拦下事件循环里的同步 FS 调用。`_avalidate_workspace()` 内部 `asyncio.to_thread`（`workspace.py:292`）。
2. **不合法就失败，不静默退回默认目录**。路径不存在时退回默认工作空间，等于把 agent 的写操作落到一个**用户没选过的目录**里，比报错危险得多。
   - 而且 `WorkspaceError` **继承 `ValueError`**（`workspace.py:33`）：平台的 SSE `error` 事件只把内置异常（ValueError / TypeError / RuntimeError）的 `str(exc)` 透传出去，其它异常统一打码成 "An internal error occurred"。裸 Exception 会让用户只看到一句打码，完全不知道是工作空间的问题。
3. **没选工作空间 = 用后端默认工作空间**，不是拒绝一切。默认工作空间是 `SCODE_WORKSPACE` 环境变量优先，否则进程 cwd，**结果被缓存**（第一次算的时候要读文件系统，在建图阶段，不在事件循环里）。
4. **绝对路径要对着 `resolved` / `given` 两种形态剥前缀**（§2.4.4）。

#### 缓存必须每轮刷新

只缓存首次结果的话，目录被删 / 被替换后 `before_agent` 会永远缓存命中，"工作空间不合法就失败"就成了空话。所以每轮 `before_agent` 重新校验并刷新缓存。

**HITL 恢复不经过 `before_agent`**——恢复时前端可能带着新的工作空间，所以模型调用前还要补一次缓存兜底（`workspace.py:300`）。

#### 任务级参数的统一设计

`workspace` / `permissions` / `skills` 是**任务级**参数，按 `threadId` 存而非全局：同任务内前后两条消息可能针对不同目录、不同 skill。另有 `draft` 副本，`createThread()` 时 `adoptDraft()` 固化并重置，否则两个任务的运行边界会串。

**`model` 不是任务级**——它是全局偏好（localStorage），但每次 run 仍随请求走。

四个参数都放在 run 的 **`context`** 里（后端 `graph/run_context.py` 的 `RunContext` 是 `context_schema`），**不再塞进 `configurable`**——后者是无类型字典，取值全靠字符串 key，错了只能运行时炸。

**同一请求不能同时带 `context` 和 `config.configurable`**（并存会 400）。`thread_id` 调用方放在 URL 里，不要自己塞进 `configurable`。

#### 代码锚点**：`graph/workspace.py`、`graph/run_context.py`、`graph/backend.py:56`。

### 4.5 子 agent 过程回传：一个"流拿不到"的坑

**答题要点**：这个坑很典型，体现的是"知道框架的边界在哪"。

#### 问题

deepagents 的 `task` 工具内部用 `subagent.invoke()` 调子 agent，**`invoke()` 不产生流**。子 agent 侧写 custom 事件能写成功，但父图**收不到**（`subgraphs: true` 也无效）。

父图只拿到最后一条汇报文本——子 agent 内部跑了什么、想了什么，全看不见。

#### 为什么不用流式转发

框架的 task 工具是私有实现（`_build_task_tool`），拿不到它的 `invoke()` 调用点。我们如果自己包一层 task 工具，就得重复实现框架那一整套 fork / response_format / interrupt 语义，框架一升级就跟着坏。

#### 解法：走框架官方的自定义 state 通道

**两步**（`graph/subagent_trace.py`）：

1. **子 agent 侧**挂 `SubagentTranscriptMiddleware`，在 **`after_agent`**（不是 `after_model`）里把整轮历史写进通道 `scode_subagent_sessions`，**用临时键** `__pending__`。
   - 为什么是 `after_agent`：它只在子 agent 整轮跑完时触发一次，写的是**完整**的会话历史；`after_model` 每轮模型调用都会触发，会写出半截历史，还要自己去重。
   - 为什么用临时键：子 agent 拿不到父图的 tool_call_id（隔离模式下它只看得到父图的 `messages`）。
2. **父图侧**挂 `SubagentSessionBinder`，在 **`wrap_tool_call`** 里从 task 返回的 `Command.update` 捞出来，**用父图那条工具调用的 id 重新编组**。

原理：框架的 task 工具在交回结果时，会把**子 agent 状态里除了框架自带键之外的所有键**原样带回去（`_return_command_with_state_update`）。自定义通道不在排除名单里，于是 transcript 自动回到父图。

#### 两个约束

- **通道名不能用 `PrivateStateAttr`**——它会被 `OmitFromSchema` 排除，前端从 `/threads/{id}/state` 读不到。子 agent 会话页要能在刷新页面后还原。
- **保留框架原生 task 工具，别注册同名工具**（会报 `Unknown tools`）。

#### 并发下的临时键冲突

同一时刻只有一个子 agent 在跑——父图的一个 `tools` 节点里如果并行委派了多个子 agent，它们的 transcript 会撞在同一个临时键上。后到的会覆盖先到的。

**这种情况靠父图侧从 `Command.update` 里逐个捞**（每个 task 调用各自返回一份 `Command`，各自带自己那份 transcript），所以不会真的丢。

#### 附带：transcript 长度上限

transcript 会进 checkpoint（每次工具调用都存一份），不设上限的话一个跑了几十轮的子 agent 会把状态撑大。截断时**保留最后 N 条**（200）——结论在末尾，开头的铺垫价值最低。

**代码锚点**：`graph/subagent_trace.py`。

---

## 5. AI Coding 工具链

### 5.1 核心理念：把项目知识固化成 agent 能读的结构化文档

**答题要点**：我的观点是——**AI 编码工具的能力差距，很大一部分不在模型，在上下文质量**。与其每次对话解释一遍，不如把约束写成 agent 每次都会自动加载的结构。

这个仓库本身就是这个理念的产物：

| 机制 | 文件 | 作用 |
|---|---|---|
| **硬约束清单** | `AGENTS.md` | 22 条约束，每条一句话说结论 + 指向详细文档的小节 |
| **领域知识 skill** | `.agents/skills/` | 渐进式披露的框架知识，agent 按需读 |
| **现状文档** | `docs/backend/backend.md` | 按**能力**组织，末尾有「已验证的事实」 |
| **目标契约** | `docs/overall-design.md` | 设计意图，与代码冲突时以后端文档为准 |

#### `AGENTS.md` 的写法

**它是「硬约束清单」，不是说明书。** 每条只给结论和一句话原因，末尾用 `→` 指向后端文档的对应小节。

为什么这么写：
- **只给结论**——agent 不会读完 200 行说明书再行动，它需要的是"不能做什么"和"为什么"
- **带小节索引**——需要深挖时 agent 能自己往下钻，但默认不用
- **显式标注踩过的坑**——比如"别给 `create_deep_agent()` 传 `checkpointer`"，附一句"`langgraph dev` 会直接抛 ValueError"。这一句话省下的是 agent 下一次运行才知道的整个调试循环

#### skill 的作用

`.agents/skills/` 下是 langchain 官方 skills（deep-agents-core / langgraph-fundamentals / langchain-middleware …），还有项目自己的。

**它们解决的是"框架 0.x、迭代快、凭记忆写会错"**。`AGENTS.md` 第 1 条明确要求：写 deepagents / LangGraph 代码前先查这些 skill 和线上文档。

这在实践中价值很大——本项目里框架"中间件按 `.name` 合并"、"取公开别名要用 `serialized_name`"这些坑，都是从框架源码和 skill 里确认的，不是猜的。

### 5.2 保证代码质量：项目里的具体实践

#### 实践 #1：单一事实源

同一个概念只在一个地方定义，其他地方引用。

- **路径常量**全部集中在 `graph/paths.py`——记忆文件名、全局 skill 路由、用户记忆目录。`permissions.py` / `memory.py` / `backend.py` 都从这儿取。
- **MCP 工具名**由 `_qualified_name()` 统一生成 `mcp__{服务器}__{工具}`。
- **前端命令文本** `/compaction` 在后端 `compaction.py:35` 和前端 `web/src/lib/commands.ts` 各有一份——**这是已知的双份**，改的时候要一起改（代码里注释里点明了）。

#### 实践 #2：不硬编码框架的字面量

```python
# graph/compaction.py
def _framework_summary_name() -> str:
    return SummarizationMiddleware.serialized_name
```

**从框架那里问出来，不是写死**。框架升级改了公开别名，这里跟着变；写死的话升级后静默变成两份中间件同时跑。

同样的做法用在 skill 中间件（`SkillsMiddleware.__name__`）。

#### 实践 #3：决策留"为什么"

代码里的注释不写"做了什么"（代码自己会说），写**为什么这么做、为什么不能用另一种做法**。比如：

- `backend.py` 的 `cwd` setter 有一整段解释"为什么属性查找时数据描述符优先于实例 `__dict__`"
- `permissions.py` 的 `_describe_memory` 解释了"改路径不等于改内容，纯误导"
- `memory.py` 的 `_HTML_COMMENT_RE` 解释了"自己留一份正则而不是 import 框架私有函数：剥注释这个行为要跟框架一致，但框架那个是下划线开头的私有实现，改名就会断"

**这类注释的价值是防止下一个人（或下一个 agent）把它"优化"回去。**

#### 实践 #4：把"已验证的事实"和"推测"分开

`docs/backend/backend.md` 每节末尾有「已验证的事实」小节——把踩过的坑固化下来，不让下一个人重新踩。

代码注释里也区分"实测"和"应该"：

```python
# prompts.py
### 实测（MiniMax-M3 + 本项目 subagent 配置，2026-10-21）
| 组 | 提示词 | 用户请求 | 结果 | ...
```

带表格、带具体配置、带结论。**面试时这张表就是最好的证据**——它证明我不是"觉得这样更好"，是"做成了对照组实验"。

#### 实践 #5：单一职责的文件切分

`graph/` 下每个文件一个能力：`backend.py`（造什么 backend）/ `subagent_policy.py`（子 agent 该用哪套策略）/ `permissions.py`（HITL）/ `workspace.py`（工作空间解析）。

`subagent_policy.py` 的模块 docstring 解释了这个切分理由：让 `backend.py` 不反向依赖 `permissions` / `memory` / `skills`。

#### 实践 #6：文档与代码的关系明确

- **`docs/backend/backend.md` 是现状文档**（按能力组织）——描述"现在是什么样"
- **`docs/overall-design.md` 是设计**——描述"想做成什么样"
- **冲突时以后端文档为准**
- **改到相关代码时顺手更新文档段落**

#### 实践 #7：破坏性变更不静默

`AGENTS.md` 的 Security 一节明确列出**当前已知的覆盖缺口**（`/user-skills/` 可写、`/user-memory/` 下的其他文件不受 HITL 覆盖、agent 仍能读到 `conf/config.toml` 里的 api_key）。

**把"我知道这里有洞"写进文档，而不是等着被利用或被发现。**

### 5.3 我实际怎么用这些工具（按你真实情况微调）

> 这段按你自己的实际使用情况改写，面试官会顺着问细节。**必须写真实的**——说自己没用过的东西比不回答风险大得多。

**建议覆盖的四个点：**

1. **分工**：什么活自己写、什么活交给 AI
   - 适合交给 AI：样板代码、跨文件的机械改动、写测试的骨架、根据报错定位
   - 适合自己写：架构决策、并发/安全边界、**性能敏感路径**
   - **判断标准**：改错了能不能一眼看出来。样板代码改错了 AI 自己能查；安全边界改错了 AI 不知道，得人看

2. **怎么给上下文**
   - 项目根目录放 `AGENTS.md`（Claude Code / Cursor 会自动读）
   - 领域知识拆成 skill，按需加载而不是全量塞进 system prompt
   - **一次只给一件事**——大而全的需求描述会让 AI 猜

3. **怎么审 AI 的产出**
   - **先读 diff 再读代码**：AI 写的代码第一遍要当"别人的代码"读
   - **重点看边界**：错误处理、并发、权限边界、异常路径——AI 最容易在这里自信地写错
   - **警惕"看起来对"**：AI 会写出一个能跑但语义错的实现（比如 `sort_keys=True` 漏了导致绕过检测）

4. **怎么用 AI 帮你 review AI**
   - 让另一个 AI 审查上一个 AI 的产出（换上下文 = 换视角）
   - **但要人工终审**——AI review AI 会漏掉两边共有的盲区

### 5.4 这个项目对"AI 编码"这件事本身的价值

**这个问题面试官很可能问，因为它是你项目的元问题。**

> 用 AI 写一个 AI Agent 产品，讽刺吗？我的看法是：**这个项目里 AI 能帮上忙的部分和帮不上忙的部分，恰好暴露了当前编码 agent 的能力边界。**

**AI 能帮上忙的**：把框架 API 的用法查清楚、写出样板代码、根据报错快速定位、把一份设计翻译成多个文件的改动。

**AI 帮不上忙的**（这些恰恰是本项目最关键的部分）：
- **发现框架的隐式约定**。"中间件按 `.name` 合并" 这件事，文档里没写，得读框架源码才知道
- **判断"静默失效"**。"`RunnableLambda` 跨线程丢 contextvar" 这类 bug 不报错、只是默默退回默认模型——这类问题 AI 自己写自己审是发现不了的
- **安全边界的完整性**。"`delete` 递归删除不走 `execute` 所以绕过了确认"——这要求把整个工具集和确认机制一起想
- **实验设计**。§2.1 那张提示词对照表，是设计出来的，不是生成出来的

**所以我给 AI 的定位是**：加速"知道要做什么之后的实现"，不替代"判断该做什么"。这个项目里最花时间的部分——读框架源码、定位隐式约定、设计对照实验——恰恰是 AI 目前最弱的部分。

---

## 6. 已知边界（主动交代，比被问出来强）

面试官如果深挖，能问到这些。**主动说 = 展示工程判断，被问出来 = 显得没想清楚。**

### 6.1 安全边界

| 缺口 | 现状 | 根因 |
|---|---|---|
| `/user-skills/` 可写 | 本意是只读入口，实际可写 | `FilesystemBackend` 没有只读开关 |
| `/user-memory/` 下其他文件不受 HITL 覆盖 | 只有 `memory.md` 在判定里 | 判定是精确路径匹配 |
| agent 能读到 `conf/config.toml` 里的 api_key | 不受 HITL 覆盖 | 文件工具能读工作空间内任何文件 |
| `normal` 档只是正则过滤器 | 不是安全边界 | 正则不可能穷尽 shell 的能力 |
| shell 能绕过文件工具权限 | 框架硬限制 | backend 支持命令执行时 `FilesystemMiddleware` 不接受 `permissions` |

**根本矛盾**：`/user-memory/` 指向整个 `~/.scode/`，而 `.agents/skills/` 也在里面——一条路由同时覆盖了两个不同信任级别的东西。

### 6.2 协议层

- **`join_stream` 不补发断线前的内容**——所以恢复后必须以 `/state` 为准对齐，不能只依赖流
- **轮询恢复有 10 分钟上限**——超时会提示用户刷新。长时间运行的活（比如跑测试套件）可能撞上
- **`messages` 档给的是累计快照**——自己算增量。平台如果改了快照语义，这里会错

### 6.3 一致性

- **摘要模型跟着切，但 harness profile 和压缩阈值仍按启动模型算**
- **思考预算只有 anthropic 协议支持**——openai 协议的 `reasoning_effort` 是枚举档位，第三方端点各有私有字段，没猜
- **prompt caching 断点只对 ChatAnthropic 生效**——换 openai 协议会静默失效

### 6.4 工程现状

- **没有自动化测试，没有 CI**。这是刻意的取舍——这是个学习项目，目标是"能跑、能看懂、能改"。验证靠手工步骤（`docs/backend/backend.md` §7）。
  - **面试时这么答**："我知道这是个短板。如果要做生产化，第一步是给 `permissions.py` 的危险模式匹配、`repeated_calls.py` 的签名去重、`workspace.py` 的路径剥离这三块补单元测试——它们是纯函数、逻辑密集、最容易回归、也最容易出错。"
- **端口锁死 2024**。被占用就启动失败，不自动换端口——因为前端默认连 2024，自动换端口会导致前端连旧代码，看起来像"改了没生效"。`langgraph dev` 自己会换端口，就绪检查只轮询 2024，会打到旧服务上误报"已就绪"。
- **MCP 工具建图时静态注册**——改 `conf/mcp.json` 要重启后端

---

## 7. 追问速查（按主题）

### "任务拆解"

- 怎么判断该不该委派？→ 提示词里点不点名没用，看用户请求；想提高委派率改 subagent 的 `description`（`prompts.py:31`）
- 委派的上下文怎么传？→ description 里写全，子 agent 是无状态的，看不到主 agent 的对话
- 子 agent 怎么保证不越权？→ 换无 shell backend + 不继承 MCP 工具 + 继承父级 interrupt_on（`subagent_policy.py:55`）

### "上下文管理"

- 压缩策略怎么定的？→ 框架的 `compute_summarization_defaults(model)`，按上下文窗口算，不自己拍脑袋
- 摘要用哪个模型？→ 当前选中的模型，摘要也是模型调用的一部分
- 记忆和上下文什么关系？→ 记忆是**跨会话**的，注入系统提示词；压缩是**会话内**的，产出摘要也进上下文
- skill 为什么不用框架的？→ 项目级要跟运行期工作空间走，框架的源是建图时定死的

### "记忆系统"

- 记忆存在哪？→ 项目级 `<workspace>/.scode-memory.md` + 用户级 `~/.scode/memory.md`
- 为什么不用向量库？→ 记忆是**事实和约定**，不是语义检索场景；文件可读可 diff 可手改，agent 自己就能维护。向量库适合"很多条相似文档里找最相关的几条"
- 怎么防止记忆写错？→ HITL 拦截 + 8000 字上限 + 一次会话只读一次（写进去本次会话读不到，下次才生效）
- 记忆文件不自动创建？→ 对。框架那份英文模板假设文件存在，直接教模型用 `edit_file`——对不存在的文件会直接报错

### "工具调用"

- 怎么防止模型乱删文件？→ `delete` 也进 HITL（它是递归的，且不走 `execute`）
- 工具的权限怎么管？→ 三档 + 危险模式正则表；但 `normal` 档不是安全边界，要确定性切 `manual`
- 工具结果太大怎么办？→ 落盘到 `.scode/large_tool_results/`，工具消息里给路径，agent 需要时 `read_file` 读回来

### "HITL"

- 中断之后怎么恢复？→ `command.resume.decisions`，个数必须和 `action_requests` 一样多，对不上框架直接抛错
- 恢复时要注意什么？→ `context.permissions` / `model` / `skills` 都要原样带回去
- 为什么档位记在 state 里？→ `when` 谓词恢复时会再跑一次，只读客户端回传的值会被带偏
- 能不能给每个工具配不同的确认粒度？→ 能，这就是 `allowed_decisions` 的设计

### "流式"

- 为什么不用 EventSource？→ 不支持自定义 header，鉴权 token 进 URL 会进日志
- 怎么去重？→ 三层：`sawLiveText`（回合内）、`sawExplicitMessages`（跨来源）、`seenToolCalls`（按 id）
- messages 给的是增量吗？→ **不是，是累计快照**，得自己算差
- 断线了怎么办？→ 三级：join → 轮询 state → 判定 run 是否还活着

### "并发"

- 多个 run 能同时跑吗？→ 同一线程只允许一个（`isGenerating` guard）；子 agent 之间可以并行委派；MCP 同服务器调用串行、跨服务器并发
- 取消怎么做？→ 本地 abort + 后端 cancel，缺一不可（否则白烧 token）
- 切线程时正在跑怎么办？→ 先 cancel 再切；轮询用 generation 代号防串台

### "成本"

- 怎么控制 token？→ 压缩 + 记忆截断 + 产物落盘 + prompt caching + 模型实例缓存 + 取消即中止 + 重复调用拦截
- 重复调用拦截怎么实现的？→ 签名 = tool 名 + `sort_keys` 后的参数 JSON，只数**连续**失败，排除 HITL 拒绝和自身拦截消息

### "架构"

- 为什么 LangGraph？→ checkpoint 存完整图状态（中断能续跑）、图级中断原语、四档流式、状态归约器、`context_schema` 类型化运行期参数
- 为什么不用自己写 ReAct 循环？→ 因为要做的这些事（持久化、中断、状态归约、流式）自己写一遍就是重造 LangGraph。但框架 0.x 的隐式约定必须读源码才知道
- SQLite 够用吗？→ 单机单人够用；并发写入是短板
- 模型切换怎么实现的？→ `request.override(model=...)`，每次模型调用前重读配置；三条约束（runtime.context、顺序、只作用主 agent）
- 工作空间为什么是运行期参数？→ 同一张图服务不同项目；backend 的 `cwd` 做成 property

---

## 附：文档与代码的对应关系

| 文档 | 内容 |
|---|---|
| `AGENTS.md` | 22 条硬约束 + 速查表 |
| `docs/backend/backend.md` | 后端现状（按能力组织），§7 是手工验证步骤 |
| `docs/overall-design.md` | 目标契约（与代码冲突时以后端文档为准） |
| `docs/frontend-design.md` | 前端交互 |
| `docs/learning-path.md` | 框架背景 |
| `learn/` | 17 篇前端学习文档（Vite/React/网络层/流式/状态管理） |
| `stupid_code/API.md` | 后端实现的 API 契约 |

**后端实现的核心文件**：

| 文件 | 能力 |
|---|---|
| `graph/agent.py` | 建图、中间件栈组装 |
| `graph/backend.py` | 文件与命令 backend、运行期 cwd |
| `graph/workspace.py` | 工作空间解析与校验 |
| `graph/permissions.py` | HITL 三档、危险模式、记忆路径判定 |
| `graph/memory.py` | 双作用域长期记忆 |
| `graph/compaction.py` | 上下文压缩 |
| `graph/skills.py` | skill 发现与钉选 |
| `graph/model_switch.py` | 运行期模型切换 |
| `graph/subagent_policy.py` | 子 agent 权限/工具策略 |
| `graph/subagent_trace.py` | 子 agent 会话回传 |
| `graph/mcp.py` | MCP 加载与长会话管理 |
| `graph/repeated_calls.py` | 重复失败拦截 |
| `graph/persistence.py` | SQLite checkpoint + store |
| `graph/run_context.py` | 运行期任务参数 schema |
| `config/model.py` | 模型构建、思考预算、供应商扩展 |
| `config/prompts.py` | 系统提示词 |
| `admin/` | `/admin` 接口（模型/记忆/skill/工作空间） |

**前端核心文件**：

| 文件 | 能力 |
|---|---|
| `web/src/api/sse.ts` | SSE 解析器 |
| `web/src/api/events.ts` | 事件归一化与去重 |
| `web/src/api/run.ts` | run / resume / join / cancel |
| `web/src/api/thread.ts` | 会话与状态快照 |
| `web/src/store/conversationStore.ts` | 会话状态机、恢复逻辑 |
| `web/src/store/taskStore.ts` | 任务级参数（workspace/permissions/skills） |
