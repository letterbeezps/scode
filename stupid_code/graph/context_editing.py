"""T1：上下文吃紧时，把旧的工具结果**落盘**后换成预览。

## 它救的是什么

工具结果是上下文里**占大头、又最不心疼**的那部分。一条 `read_file` 的
全文、一段 `grep` 的输出、一次构建的 stdout，动辄几千 token。

而这些内容**丢了还能拿回来**：文件还在磁盘，命令可以重跑。于是它们是
**零损失可回收**的——这跟对话历史不一样，对话历史压进摘要就是真丢了。

现状是「等到阈值一次性全丢」，本模块把回收拆成阶梯的第一级：
上下文超过窗口的 60% 就开始清工具结果，清不动了才轮到整体摘要。
**多数长任务停在第一级，根本走不到摘要那一步**，目标也就不会在摘要里丢掉。

## 落盘，不是丢掉

**这是本模块最要紧的一条**：清掉的内容必须还能拿回来，所以走的不是
「换成一句占位符」，而是 deepagents 已有的 eviction 机制——

1. 完整内容写到 `<工作空间>/.scode/large_tool_results/<tool_call_id>`
2. 发给模型的消息换成「路径 + 头尾预览」
3. 模型要用全文时 `read_file` 那个路径就能读回来

落盘和预览的格式**直接复用框架的实现**
（`deepagents/middleware/_message_eviction.py` 的
`_offload_tool_message_content` / `_aoffload_tool_message_content`），
不自己重写一套——重写就得自己维护预览的截断规则、路径命名、写入失败
时的回退，每一处都可能跟框架对不上。

框架自己也有这套机制，但它只在**单条结果超 20,000 token** 时触发
（`FilesystemMiddleware` 的 `tool_token_limit_before_evict`）。本模块管的是
另一档：**每条都不大，但累积起来占了大头**。

## 为什么不自己写一个中间件

因为**位置**：T1 必须在「要不要摘要」的判断**之前**跑——否则本该无损回收的
情况会被判成「该整体摘要了」，白白丢掉细节。

而这个位置拿不到：压缩中间件在 deepagents 的 **core 栈**里（靠 `.name`
原地替换框架自带那一份，位置在第 3 位），所有**自定义**中间件都排在它
**内侧**（`_apply_custom_middleware` 把自定义块插在最后一个 core 成员
之后）。所以一个独立挂载的 T1 中间件，必然跑在压缩判断**之后**。

于是 T1 的逻辑放在这里，由压缩中间件在判断前调用（见
`graph/compaction.py` 的 `_cleared_request`）。

## 写回 state：避免每轮重复落盘

框架对**新产生**的工具结果是在「结果进 state 之前」落盘的，所以 state 里
存的本来就是预览，不会重复落盘。

但 T1 面对的是**历史里已经攒下的**结果——它们当年没超 20,000 token，
所以 state 里存的是原文。如果只换发给模型的那份、state 不动，每轮都会
重新落盘一遍同样的内容（长会话里每轮几 MB 的写 IO）。

所以预览消息**连同原 id 一起写回 state**：`add_messages` reducer 遇到相同
id 会原地替换，state 里那条从此也是预览——下一轮它不再够大，不会被重复
选中。跟框架的处理方式一致。

## 清哪些、不清哪些

**只清「读」类工具的返回值**：read_file / ls / glob / grep / execute。

- **write_file / edit_file / delete 不清**：它们的结果虽然短（清不出什么），
  但重跑有副作用——模型看到「结果被清了」再跑一遍 `delete`，就把事做重了。
- **task 不清**：子 agent 的结论是主 agent 唯一拿得到的那份摘要，重来不了。
- **MCP 工具（`mcp__*`）不清**：行为由服务器定义，副作用不可知。

execute 在可清列表里，是因为清掉的是**观察结果**（stdout），不是**已经
发生的副作用**。而且 assistant 消息里的 `tool_calls`（含完整命令）不动
——模型仍然知道自己跑过什么，重跑是有意识的决定，不是意外重复。

## 不动什么

- **assistant 消息的 `tool_calls` 原样保留**：工具调用与结果的配对必须完整，
  缺一个 API 直接 400。
- **ToolMessage 的 `tool_call_id` 原样保留**：同上。

细节见 AGENTS.md 第 32 条、`docs/backend/backend.md` §3.27。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from deepagents.backends.composite import CompositeBackend
from deepagents.middleware._message_eviction import (
    _aoffload_tool_message_content,
    _offload_tool_message_content,
)
from langchain_core.messages import ToolMessage

from stupid_code.graph.context_budget import estimate_text_tokens

if TYPE_CHECKING:
    # 纯注解用途。`ToolMessage` / `CompositeBackend` 是运行时真的要用
    # （`isinstance` 检查、构造调用），不能放这里——见 `graph/compaction.py`
    # 里同样的说明。
    from deepagents.backends.protocol import BackendProtocol
    from langchain_core.messages import AnyMessage

    from stupid_code.graph.context_budget import ContextBudget

logger = logging.getLogger(__name__)

CLEARABLE_TOOLS = frozenset(
    {
        "read_file",
        "ls",
        "glob",
        "grep",
        "execute",
    }
)
"""允许清理返回值的工具。

**只放「读」类的**：它们的结果丢了还能重新拿（文件在磁盘、命令可重跑）。
写操作（write_file / edit_file / delete）和 task（子 agent 的结论）
不在列表里——重跑有副作用，或者根本没法重来。

MCP 工具（`mcp__*`）也不在列表里：行为由服务器自己定义，副作用不可知。
"""

KEEP_RECENT_RESULTS = 3
"""保留最近几条工具结果不动。

跟 Anthropic `clear_tool_uses_20250919` 的默认值一致。刚跑出来的结果
模型多半马上就要用（刚读完的文件、刚跑完的测试），清了纯粹添乱。
"""

MIN_CLEARABLE_TOKENS = 2_000
"""单条结果小于这个量就不值得清。

清一条几百 token 的结果省不下什么，却让模型平白丢掉信息。宁可留着。
"""


def _tool_name_of(message: ToolMessage) -> str:
    """取工具消息对应的工具名。

    `ToolMessage.name` 可能是 None（老版本或某些路径），退回从
    `additional_kwargs` 里找。
    """
    name = message.name
    if isinstance(name, str) and name:
        return name
    extra = message.additional_kwargs or {}
    candidate = extra.get("tool_name")
    if isinstance(candidate, str) and candidate:
        return candidate
    return "工具"


def _is_clearable(message: AnyMessage) -> bool:
    """这条消息是不是「可以清理的工具返回值」。"""
    if not isinstance(message, ToolMessage):
        return False
    return _tool_name_of(message) in CLEARABLE_TOOLS


def _result_tokens(message: ToolMessage) -> int:
    """一条工具结果大约多少 token。"""
    content = message.content
    if isinstance(content, str):
        return estimate_text_tokens(content)
    return 0


def large_tool_results_prefix(backend: BackendProtocol) -> str:
    """大工具结果的落盘前缀（虚拟路径）。

    跟框架 `FilesystemMiddleware` 的算法一致：`artifacts_root` 下面开一个
    `large_tool_results/`。本项目的 `artifacts_root` 是 `/.scode`
    （见 `graph/backend.py`），所以落在 `<工作空间>/.scode/large_tool_results/`。

    **必须留在工作空间里**：模型要用 `read_file` 读回来，路径出了
    `virtual_mode` 的边界就读不到。
    """
    root = backend.artifacts_root if isinstance(backend, CompositeBackend) else "/"
    return f"{root.rstrip('/')}/large_tool_results"


def _pick_targets(
    messages: list[AnyMessage],
    *,
    keep_recent: int,
    min_tokens: int,
) -> list[int]:
    """挑出要清理的工具结果下标。

    - 保护最近 `keep_recent` 条**工具结果**（不论可不可清）——刚跑出来的
      结果模型多半马上就要用，清了纯粹添乱
    - 其余里挑「可清」且「够大」的
    """
    tool_results = [i for i, m in enumerate(messages) if isinstance(m, ToolMessage)]
    if not tool_results:
        return []
    protected = set(tool_results[-keep_recent:]) if keep_recent > 0 else set()
    return [
        i
        for i in tool_results
        if i not in protected
        and _is_clearable(messages[i])
        and _result_tokens(messages[i]) >= min_tokens
    ]


def clear_large_tool_results(
    messages: list[AnyMessage],
    budget: ContextBudget,
    backend: BackendProtocol,
    *,
    keep_recent: int = KEEP_RECENT_RESULTS,
    min_tokens: int = MIN_CLEARABLE_TOKENS,
) -> tuple[list[AnyMessage], int]:
    """把旧的、够大的工具结果**落盘**后换成预览（同步路径）。

    返回 `(新消息列表, 清掉的条数)`。没清任何东西时原样返回入参。

    **新消息列表里的被清条目是预览版本**（带落盘路径 + 头尾预览），
    模型要用全文时 `read_file` 那个路径就能读回来。

    预览消息**保留原 id**：调用方可以把它连同 state 一起写回去，
    `add_messages` reducer 遇到相同 id 会原地替换——这样 state 里那条从此
    也是预览，下一轮不会被重复落盘。
    """
    if not messages:
        return messages, 0

    targets = _pick_targets(messages, keep_recent=keep_recent, min_tokens=min_tokens)
    if not targets:
        return messages, 0

    prefix = large_tool_results_prefix(backend)
    out = list(messages)
    total = sum(_result_tokens(m) for m in messages if isinstance(m, ToolMessage))
    cleared = 0
    for index in targets:
        message = out[index]
        if not isinstance(message, ToolMessage):  # pragma: no cover — 上面的筛选已保证
            continue
        content = message.content
        if not isinstance(content, str) or not content:
            continue
        replacement = _offload_tool_message_content(message, content, backend, prefix)
        if replacement is None:
            # 落盘失败（磁盘错误等）：保留原文，别把内容弄丢了
            logger.warning("工具结果落盘失败，保留原文：%s", message.tool_call_id)
            continue
        out[index] = replacement
        cleared += 1
        total -= _result_tokens(message)
        if total <= budget.clear_trigger:
            break

    if not cleared:
        return messages, 0

    logger.info(
        "落盘并清理了 %s 条旧工具结果（约 %s token，阈值 %s），路径前缀 %s",
        cleared,
        total,
        budget.clear_trigger,
        prefix,
    )
    return out, cleared


async def aclear_large_tool_results(
    messages: list[AnyMessage],
    budget: ContextBudget,
    backend: BackendProtocol,
    *,
    keep_recent: int = KEEP_RECENT_RESULTS,
    min_tokens: int = MIN_CLEARABLE_TOKENS,
) -> tuple[list[AnyMessage], int]:
    """异步版 `clear_large_tool_results`。

    **必须用异步写盘**（`backend.awrite`）：同步的 `backend.write` 在异步
    上下文里会阻塞事件循环（blockbuster 会拦）。
    """
    if not messages:
        return messages, 0

    targets = _pick_targets(messages, keep_recent=keep_recent, min_tokens=min_tokens)
    if not targets:
        return messages, 0

    prefix = large_tool_results_prefix(backend)
    out = list(messages)
    total = sum(_result_tokens(m) for m in messages if isinstance(m, ToolMessage))
    cleared = 0
    for index in targets:
        message = out[index]
        if not isinstance(message, ToolMessage):  # pragma: no cover — 上面的筛选已保证
            continue
        content = message.content
        if not isinstance(content, str) or not content:
            continue
        replacement = await _aoffload_tool_message_content(message, content, backend, prefix)
        if replacement is None:
            logger.warning("工具结果落盘失败，保留原文：%s", message.tool_call_id)
            continue
        out[index] = replacement
        cleared += 1
        total -= _result_tokens(message)
        if total <= budget.clear_trigger:
            break

    if not cleared:
        return messages, 0

    logger.info(
        "落盘并清理了 %s 条旧工具结果（约 %s token，阈值 %s），路径前缀 %s",
        cleared,
        total,
        budget.clear_trigger,
        prefix,
    )
    return out, cleared
