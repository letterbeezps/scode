"""验收标准起草：只读侦察 agent。

`/goal <目标>` 流程的第 ① 段——把一句目标翻译成**可逐条核验的验收标准**。

## 为什么要独立 agent，而不是直接问主模型

起草需要**消歧**：「把解析器修好」——是哪个解析器？改完算不算修好？主模型在
干活之前没有这些上下文，只能照字面编标准。

侦察 agent 的职责就是**先搞清楚「它」是啥**：读仓库、看接口、看现有测试，
弄清楚目标指向什么，再起草标准。它**只读不写**——工具层就是只读的，不靠
提示词自觉。

## 工具边界

| 能 | 不能 |
|---|---|
| `ls` / `read_file` / `glob` / `grep` | `write_file` / `edit_file` / `delete` |
| 看仓库现状 | `execute`（没有 shell） |

**没有 shell 是硬约束**：框架在 backend 支持命令执行时拒绝 `permissions`
（`NotImplementedError`），而 `permissions` 才是「写被拒」的真正执行者。
所以这个 agent 用 `build_restricted_backend()`——真实磁盘但无 shell。

工具白名单**从工具表里直接去掉写工具**，而不是靠 `permissions` 拒绝：
写工具压根不注册，模型看不到就不会去调。

## 输出

结构化输出（`response_format`）：`{ objective, criteria[] }`。

`criteria` 是**扁平 Markdown 列表，通常 2-5 条**——每条一个能单独核验的
可观察结果，不写实现步骤。
"""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from deepagents.middleware.filesystem import FsToolName, FilesystemMiddleware

from stupid_code.graph.backend import build_restricted_backend

READ_ONLY_TOOLS: list[FsToolName] = [
    "ls",
    "read_file",
    "glob",
    "grep",
]
"""侦察 agent 的文件工具白名单——**只读的四个**。

对比 `graph/subagent_policy.py` 的 `_FS_TOOLS_WITHOUT_EXECUTE`：那份保留了
`write_file` / `edit_file` / `delete`（靠 `permissions` 拒写），这份**根本不
注册**它们——模型看不到就不会调，比「调了被拒」少一轮往返。
"""

SCOUT_SYSTEM_PROMPT = """你是一个验收标准起草员。

用户给出了一个任务目标。你的工作分两步：

## 第一步：先搞清楚「它」是啥

目标常常是含糊的：「把解析器修好」「优化一下搜索」「补上分页」。**别猜**——
用只读工具看仓库：

- `ls` 看目录结构，`glob` 按名字找文件，`grep` 搜关键词
- `read_file` 读关键文件（接口定义、现有测试、类型声明）

搞清楚：目标指向哪个模块？现在是什么行为？改完应该是什么行为？

**信息够了就停**——别为了「更全面」去翻无关文件。用户没提的需求不要自己找出来。

## 第二步：起草验收标准

- **只写结果，不写步骤**。「加了个函数」不是标准，「所有公开函数有类型注解」才是。
- **通常 2-5 条**。多了核验成本高，少了盖不住关键要求。
- **别发明需求**。用户没提的要求不要加进来。
- **别写空话**。「按要求完成了」「功能正常工作」这种不携带任何信息，永远不合格。
- **一条一个可单独核验的事实**，要能拿证据对照。
- 用中文。

## 输出

用结构化输出返回：`objective` 是把用户目标说清楚的一句话（补上你侦察到的具体
上下文），`criteria` 是验收标准列表。

**不要开始实现这个目标**——你只负责定标准。
"""
"""侦察 agent 的系统提示词。

两条主线：**先侦察再起草**、**起草的是验收标准不是执行计划**。
"""


def build_scout_agent(model: BaseChatModel) -> CompiledStateGraph:
    """构造只读侦察 agent。

    `model` 是起草用的模型实例（通常是当前选中的对话模型）。

    **用 `create_agent` 而不是 `create_deep_agent`**：深 agent 那套带子 agent、
    任务清单、记忆、压缩，对「读几个文件起草几条标准」太重，而且它的
    `task` 工具会让模型有机会去委派——侦察阶段不需要。

    后端挂在 `FilesystemMiddleware` 上（`create_agent` 自己不认 `backend`
    这个参数，那是 deepagents 的）。
    """
    from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware
    from langchain.agents import create_agent

    return create_agent(
        model=model,
        system_prompt=SCOUT_SYSTEM_PROMPT,
        middleware=[
            # 工具白名单在这里生效：只读的四个，写工具和 execute 都不注册。
            FilesystemMiddleware(
                backend=build_restricted_backend(),
                tools=list(READ_ONLY_TOOLS),
            ),
            # 框架要求：自己用 create_agent 时得把它放在最后，
            # 否则模型读不了的二进制内容会原样进对话。
            UnsupportedContentMiddleware(),
        ],
        response_format={
            "type": "object",
            "properties": {
                "objective": {
                    "type": "string",
                    "description": "把用户目标说清楚的一句话，补上侦察到的具体上下文",
                },
                "criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "验收标准列表，每条一个可单独核验的可观察结果",
                },
            },
            "required": ["objective", "criteria"],
        },
    )
