# 取消（cancel）：不同场景下到底发生了什么

**一句话**：取消 = 「断掉 SSE 连接」+「通知后端中止 run」。后端靠一次 **asyncio 任务取消**
把正在跑的图停下来。

> ⚠️ **它停的只是「图」，不是所有副作用。** 已经启动的 shell 进程、改过的文件、已写入的
> 记忆**都留着**。这是本文最重要的一句话，下面每个场景都在讲它的具体含义。

---

## 触发方式

### 前端点「停止」= 两步

`web/src/api/run.ts:297`：

```js
const cancel = () => {
  settled = true
  controller.abort()                                        // ① 断掉 SSE 连接
  if (runId) void cancelRun(threadId, runId).catch(() => {}) // ② 通知后端中止
  handlers.onEnd()                                          // ③ UI 收尾
}
```

**第 ② 步不能省。** 所有 run 请求都带 `on_disconnect: "continue"`——平台把「浏览器断开」
和「取消」当成两件事，断连之后**后端照跑不误**（见下面「场景 6」）。
只断流等于「我不管了，你烧完 token 再说」。

第 ③ 步也不能省：`abort` 之后读取循环和 `catch` 都会被 `settled` 短路，不主动补一次
`onEnd()`，UI 会一直卡在「生成中」。

入口有三处，行为一致：

| 入口 | 位置 | 说明 |
|---|---|---|
| 输入框的停止按钮 | `web/src/components/chat/InputBar.tsx:252` | 生成中发送按钮变停止按钮 |
| 切换会话 | `web/src/store/conversationStore.ts:1088` | 切走前先停掉当前运行 |
| 删除会话 | `web/src/store/conversationStore.ts:1195` | 删正在跑的线程前先停 |

### 平台侧的取消机制

```
POST /threads/{tid}/runs/{rid}/cancel          ← 前端不传 action，默认 "interrupt"
   ↓
Runs.cancel()                                   langgraph_runtime_inmem/ops.py:2854
   ↓  往 run 的控制通道投一条 "interrupt" 消息
listen_for_cancellation() 收到 → done.set(UserInterrupt())
                                              langgraph_runtime_inmem/ops.py:3285
   ↓  done 是个 asyncio.Event
wait_if_not_done() → coro_task.cancel()         langchain_api/asyncio.py:83
   ↓
正在跑的图协程收到 CancelledError
   ↓
worker 捕获 UserInterrupt → run 状态 = "interrupted"，checkpoint 保留
                                              langchain_api/worker.py:317
```

底层就是**一次普通的 asyncio 任务取消**。`CancelledError` 抛进当前正在执行的节点，
节点在下一个 await 点停住。

---

## 按场景

| 场景 | 取消后图停了吗 | 残留副作用 |
|---|---|---|
| 1. 模型正在思考 / 吐字 | ✅ 停 | 无 |
| 2. 正在跑文件工具 | ✅ 停 | 文件已改的保留 |
| 3. 正在跑 `execute`（shell） | ✅ 停 | ⚠️ **shell 进程还在跑** |
| 4. 正在跑子 agent | ✅ 停（一起停） | 子 agent 的过程没回传 |
| 5. 图挂在 HITL 等确认 | — **没有可取消的 run** | 图保持挂起 |
| 6. 浏览器断开 / 关页面 | ❌ **不停** | 后端跑到底 |

### 场景 1：模型正在思考 / 吐字

取消的是那条模型请求。界面上已经吐出来的字**留在原地**，标成「已被手动停止」
（`web/src/store/conversationStore.ts:357` 的 `interrupted: true`），
不会变成一条完整消息。

### 场景 2：正在跑文件工具（`read_file` / `write_file` / `edit_file`）

这些是**同步 FS 调用**，deepagents 用 `asyncio.to_thread` 包着。取消 asyncio 任务停不掉
线程，但文件操作是瞬时的，没有残留进程。

⚠️ 已经写出去的文件**不会回滚**——取消不是撤销。

### 场景 3：正在跑 `execute`（shell）⚠️ **这个场景会留下孤儿进程**

实测（真实服务 + 真模型 + 真的 `sleep 300`）：

```
取消前 sleep 进程: 61418 /bin/sh -c sleep 300 && echo done
                   61419 sleep 300
cancel → 202
取消后 sleep 进程: 61418 /bin/sh -c sleep 300 && echo done    ← 还在跑
                   61419 sleep 300
runs: [('01a217b5', 'interrupted')]                            ← run 确实停了
```

**run 停了，shell 进程没停。** 两层原因：

1. `aexecute` → `asyncio.to_thread(self.execute, ...)`
   （`deepagents/backends/protocol.py:928`），而 `execute` 是**同步 `subprocess.run`**
   （`deepagents/backends/local_shell.py:304`）。**asyncio 取消不了线程**——线程里的
   `subprocess.run` 会一直跑到自己结束。
2. `start_new_session=True`（同文件 `:314`）→ 子进程在**自己的进程组**里，
   连父进程的信号都收不到。

所以取消之后，shell 最多还能跑 `EXECUTE_TIMEOUT_SECONDS = 600` 秒（模型自己传 `timeout`
的话上限 3600，见 `stupid_code/graph/backend.py:55`）。

**实践含义**：`pnpm dev`、`npm run watch` 这类长驻服务被取消后会**继续占着端口**，
下一次跑就报「端口已占用」。

### 场景 4：正在跑子 agent（`task` 工具）

异步路径是 `await subagent.ainvoke(...)`（`deepagents/middleware/subagents.py:895`），
**同一个协程树** → 父 run 被取消，子 agent 跟着停。

但子 agent 的过程靠**状态通道**回传，被取消就没有回传 → 前端**看不到它的 transcript**
（不是「看到它停了」，是「什么都没看到」）。子 agent 自己跑 shell 的话，
同样留孤儿进程。

### 场景 5：图挂在 HITL 等确认 ⚠️ **这个场景根本没有取消按钮**

实测：

```
挂起: True   runs: [('01a217b5', 'success')]    ← run 的流已经结束了
thread status: interrupted
cancel → 404 {"detail":"No matching runs to cancel..."}
```

图挂在 `interrupt()` 上时，**run 的流已经结束**（status = `success`），没有活着的任务可取消
→ cancel 直接 404。`Runs.cancel` 只处理 `pending` / `running` 两种状态，其余只打一条
warning。

前端也是一致的：挂起时 `isGenerating = false`，输入框显示的是**发送**按钮不是停止按钮
（`web/src/components/chat/InputBar.tsx:252`）。

想中止这一步，用的是卡片上的**「拒绝」**——但那是「这次工具调用不执行」，**不是「中止整个
run」**：拒绝后模型收到「用户拒绝了」，然后**继续往下干活**，run 并没有结束。

（实测拒绝后模型回的是「好，先不整理记忆文件，现状保持不变。」然后 run 正常收尾。）

同类的挂起还有 `ask_user`（问用户）和 `/goal` 的审阅节点，行为一致。

### 场景 6：浏览器断开 / 关页面（不是取消）

**不是取消。** `on_disconnect: "continue"` 意味着后端继续跑到底，只是没人接收流了。

前端对此有恢复逻辑：刷新页面后轮询 `GET /threads/{id}/runs` 找到还在跑的 run
（`isActiveRun` 认 `running` / `pending`，`web/src/store/conversationStore.ts:69`），
再 `GET /threads/{id}/runs/{runId}/stream` 接回那条流。这条恢复路径上也有取消入口
（`cancelRecovery`，`web/src/store/conversationStore.ts:755`）。

---

## 取消之后的状态

### checkpoint 保留

取消不是回滚。实测取消后 checkpoint 里剩下：

```
human: '请用 execute 工具执行命令：sleep 300 && echo done'
ai:    ''  tool_calls=['execute']          ← 悬空的 tool_call，没有 tool_result
```

### 悬空的 tool_call 会被补上

这是框架自带的 `PatchToolCallsMiddleware` 兜的（中间件链第 4 位，
`deepagents/middleware/patch_tool_calls.py:17`）。它 `before_agent` 时发现某个 tool_call
没有对应的 ToolMessage，就补一条错误消息进去。

实测取消后再发一条消息，checkpoint 变成：

```
human: '请用 execute 工具执行命令：sleep 300 && echo done'
ai:    ''  tool_calls=['execute']
tool:  'Tool call execute with id call_01a217b5... did not complete - no result
        was recorded. It may have been cancelled or interrupted.'  status=error
human: '刚才那条命令怎么样了？'
ai:    '那条命令没有跑完，被中断了。…'
```

模型自己读到那条补丁、知道发生了什么。

**没有这个中间件会怎样**：这条悬空的 `tool_use` 发给 Anthropic 会直接 400
（`tool_use` 后面缺 `tool_result`）。

### 取消 ≠ 回滚

平台有两个 action，前端只用 `interrupt`：

| action | checkpoint | checkpointer 里的数据 | 前端用了吗 |
|---|---|---|---|
| `interrupt`（默认） | **保留** | 保留 | ✅ |
| `rollback` | 丢弃 | **这个 run 的数据一起删** | ❌ |

所以取消之后：已有的消息、已改的文件、已写入的记忆**全都留着**。取消只是「别再往下走了」。

---

## 已知缺口

| 缺口 | 表现 | 位置 |
|---|---|---|
| shell 进程不会被取消杀掉 | 取消后 `execute` 还在跑，最长 600 秒 | `deepagents/backends/local_shell.py:304` |
| HITL 挂起时没有取消入口 | 只能「拒绝这一次调用」，run 会继续 | 平台的 run 状态设计 |
| 取消不留审计 | 界面上只有一个「已被手动停止」标记 | 前端没有独立的取消记录 |

---

## 已验证的事实

真实服务（端口 2024）+ 真模型（`minimax:MiniMax-M3`）实测：

- 图挂在 HITL 时：run status = `success`、thread status = `interrupted`，
  `POST cancel` → **404**；记忆文件没被改 ✔
- `execute` 正在跑时：`POST cancel` → **202**，run status → `interrupted`，
  但 `sleep 300` 进程**取消后依然存活** ✔
- 取消后 checkpoint 保留 human 消息 + 带 `tool_calls` 的 AI 消息（无 tool_result）✔
- 取消后再发一条消息：`PatchToolCallsMiddleware` 补上错误 ToolMessage，
  下一轮正常跑，模型自述「那条命令没有跑完，被中断了」✔

---

## 代码位置索引

| 位置 | 内容 |
|---|---|
| `web/src/api/run.ts:297` | 前端 cancel 函数（断流 + 通知后端） |
| `web/src/api/run.ts:468` | `cancelRun` API 封装 |
| `web/src/store/conversationStore.ts:1337` | store 的 `cancelRun` |
| `web/src/store/conversationStore.ts:357` | 落位时标 `interrupted` |
| `web/src/store/conversationStore.ts:755` | 恢复路径上的取消（`cancelRecovery`） |
| `web/src/components/chat/InputBar.tsx:252` | 停止按钮的显示条件 |
| `langgraph_api/api/runs.py:703` | 平台的 `cancel_run` 端点（`action` 参数） |
| `langgraph_runtime_inmem/ops.py:2854` | `Runs.cancel` 实现 |
| `langgraph_runtime_inmem/ops.py:3285` | `listen_for_cancellation` |
| `langchain_api/asyncio.py:83` | `wait_if_not_done`——取消怎么变成任务取消 |
| `langchain_api/worker.py:317` | `UserInterrupt` → run 状态 `interrupted` |
| `deepagents/backends/protocol.py:928` | `aexecute` → `asyncio.to_thread` |
| `deepagents/backends/local_shell.py:304` | 同步 `subprocess.run` + `start_new_session` |
| `deepagents/middleware/subagents.py:895` | 子 agent 走 `ainvoke`（同一协程树） |
| `deepagents/middleware/patch_tool_calls.py:17` | 补悬空的 tool_call |
| `stupid_code/graph/backend.py:55` | `EXECUTE_TIMEOUT_SECONDS = 600` |

---

相关：[前端交互设计](frontend-design.md) §7.5「停止生成」 · [后端现状](backend/backend.md)
