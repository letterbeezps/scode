"""任务清单：让 agent 规划长任务、跟踪进度。

`langchain.agents.middleware.TodoListMiddleware` 提供 `write_todos` 工具，
把一份清单写进图状态的 `todos` 键。它同时往系统提示词里追加一段说明——
那段说明是**英文的框架原文**，本模块换成中文版本，跟项目其它提示词一致
（做法跟 `graph/skills.py` 替换框架的 `SKILLS_SYSTEM_PROMPT` 一样）。

## deepagents 0.7.28 不默认带它

框架只有 `openai:gpt-5.x-codex` 那一个 harness profile 会自己挂
`TodoListMiddleware`（`deepagents/profiles/harness/_openai_codex.py`），
本项目的模型命不中这个 profile，所以**必须显式加**。

## 清单存在哪：两处

| 落点 | 作用 | 谁是真相 |
|---|---|---|
| 图状态的 `todos` 键 | **权威**。跟会话一起存进平台的 checkpointer（`graph/persistence.py` 的 SQLite），前端从 `/threads/{id}/state` 的 `values.todos` 读 | ✅ |
| `<工作空间>/.scode/todos.json` | **兜底镜像**。会话被删了也在，可以拿去新会话里接着做；agent 自己也能 `read_file` 读回来 | ❌ 快照 |

镜像写失败**不影响运行**——它是便利网，不是关键路径。

镜像的粒度是**工作空间**，不是会话：同一个工作空间里开两个会话，清单文件
会被后写的那份盖掉。图状态那份不受影响（按 thread 存）。

## 位置

必须排在**记忆中间件前面**：中间件列表里越靠后追加的系统提示词块越靠后，
记忆块要留在最后一块（`MemoryMiddleware` 的 prompt-caching 断点落在最后一块上）。

细节见 AGENTS.md 第 24 条、`docs/backend/backend.md` §3.22。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain.agents.middleware import TodoListMiddleware
from langchain.tools.tool_node import ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from stupid_code.graph.run_context import RunContext
from stupid_code.graph.workspace import current_workspace

logger = logging.getLogger(__name__)

TODO_FILE_RELPATH = Path(".scode") / "todos.json"
"""清单镜像文件在工作空间里的相对路径。

落在 `.scode/` 下，跟框架自己写的 `conversation_history/`、`large_tool_results/`
同一个目录——那是 agent 自己的本地状态（见 `config/prompts.py` 的
「工作空间里的本地状态」一节）。点开头 = 本地状态文件，通常进 .gitignore。
"""

WRITE_TODOS_TOOL_NAME = "write_todos"
"""框架那份中间件注册的工具名。判断「这次调用是不是在改清单」用。"""

_FRAMEWORK_TODO_NAME = TodoListMiddleware.__name__
"""框架自带那一份清单中间件的 name。我们靠它原地替换掉那一份。

从框架那里问出来的（类名），不是写死的字面量。

**为什么必须顶掉而不是多挂一份**：deepagents 按中间件的 `.name` 合并——
名字撞上已有槽位就原地替换，不撞就多一份。两份清单中间件同时跑，会注册
**两个 `write_todos` 工具**，模型的工具 schema 里出现重名项。

框架现在（0.7.28）默认不带它，但 `openai-codex` 那个 harness profile 会自己
带——模型换到 Codex 系列时，框架那份就在栈里了。那时候必须靠同名顶掉。
"""


TODO_SYSTEM_PROMPT = """## 任务清单

活多、步骤长的时候（要改多个文件、要跑一串命令、要分阶段交付），先用
`write_todos` 把要做的事列成清单。一条一个能单独验收的动作。

- **先列清单再动手**：清单写完就把第一条标成进行中，然后开始做。
- **做完一条立刻标完成**，别攒着一起标。清单是给你自己看的进度表，不是事后补的。
- **没干完就别标完成**：卡住、报错、只做了一半的，留着进行中。半成品标完成
  等于把活藏起来——清单是你唯一的进度账本，账对不上后面就接不上。
- **卡住就记一条新的**：把「要解决什么」写进清单，别在原地反复试。
- **清单存在会话状态里，运行崩了也还在**。重新打开这个会话能看到上次的清单，
  接着没做完的那条继续——所以别把计划只放在脑子里。
- **三步以内的简单活不用写清单**，直接做。

清单只是进度工具，不是交付物——用户要的东西（改动、结论、产物）必须写在
`write_todos` 之后的正文里。把最后一条标完成，不等于回答了用户。
"""


def build_todo_middleware() -> TodoListMiddleware:
    """构造任务清单中间件。

    只换系统提示词（英文框架原文 → 中文）。**工具描述用框架自己的**——
    它已经写清了 `write_todos` 的参数形状和三种状态，再抄一份就成了两份真相。
    """
    return TodoFileMirrorMiddleware(system_prompt=TODO_SYSTEM_PROMPT)


class TodoFileMirrorMiddleware(TodoListMiddleware[Any, RunContext]):
    """在框架那份清单中间件之上加一件事：把清单同步落一份到工作空间。

    清单的权威副本在图状态里（跟会话一起进 checkpoint）。这个中间件在
    `write_todos` 执行完之后，把同一份清单写成 `<工作空间>/.scode/todos.json`：

    - 会话被删了，清单文件还在——可以拿去新会话里接着做。
    - agent 自己能 `read_file("/.scode/todos.json")` 把计划读回来
      （比如上下文被压缩之后）。

    **写文件失败不抛异常**：镜像是便利网，不是关键路径。写不进去就记一条
    warning，agent 这一轮照常干活。

    **挂在 `wrap_tool_call` 上**而不是 `after_model`：清单是在工具节点里更新的，
    `after_model` 要等下一轮模型调用才看得到新值——那正好错过「写完清单就崩」
    的场景。`wrap_tool_call` 在工具执行完的当下就能拿到新清单。

    **异步路径必须把文件操作丢进线程**：langgraph dev 装了 blockbuster，
    事件循环里直接写文件会抛 BlockingError，整个 run 挂掉。
    """

    name = _FRAMEWORK_TODO_NAME

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """同步路径：跑完 write_todos 之后把清单镜像到文件。"""
        result = handler(request)
        self._mirror(request, result)
        return result

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """异步路径：同上（文件操作丢线程里，见类 docstring）。"""
        result = await handler(request)
        await asyncio.to_thread(self._mirror, request, result)
        return result

    def _mirror(self, request: ToolCallRequest, result: ToolMessage | Command[Any]) -> None:
        """把这次 write_todos 产生的清单写到工作空间文件里。"""
        if request.tool_call.get("name") != WRITE_TODOS_TOOL_NAME:
            return

        todos = _todos_of(result)
        if todos is None:
            return

        try:
            _write_todo_file(todos, thread_id=_thread_id_of(request))
        except OSError as exc:
            # 镜像失败不打断运行：清单的权威副本在图状态里，已经存住了。
            logger.warning("任务清单镜像写入失败：%s", exc)


def _todos_of(result: Any) -> list[dict[str, Any]] | None:
    """从工具返回值里取出新清单。

    框架的 `write_todos` 返回一个 `Command`，`update["todos"]` 就是新清单。
    取不到就返回 None（不写文件）——宁可镜像缺一次，也不要写一份错的。
    """
    update = getattr(result, "update", None)
    if not isinstance(update, dict):
        return None
    todos = update.get("todos")
    if not isinstance(todos, list):
        return None
    return [item for item in todos if isinstance(item, dict)]


def _thread_id_of(request: ToolCallRequest) -> str | None:
    """取 thread_id（写进镜像文件，方便人对着会话看）。取不到就算了。"""
    config = getattr(request.runtime, "config", None)
    if not isinstance(config, dict):
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    thread_id = configurable.get("thread_id")
    return thread_id if isinstance(thread_id, str) else None


def _write_todo_file(todos: list[dict[str, Any]], *, thread_id: str | None) -> None:
    """把清单写进 `<工作空间>/.scode/todos.json`。**会读/写文件系统。**"""
    root = current_workspace()
    path = root / TODO_FILE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "updated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "thread_id": thread_id,
        "todos": todos,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
