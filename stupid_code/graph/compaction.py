"""手动压缩对话历史，并让摘要用当前选中的模型。

继承框架 `SummarizationMiddleware`：`.name` 报成框架自带那份的公开别名，
原地顶掉而不是叠加；用户发 `/compaction` 时强制压缩一次；`summarizer=`
接管摘要调用，避免切模型后还烧旧供应商（阈值仍按启动模型算）。

被压缩的旧消息落到工作空间的 `.scode/conversation_history/`，agent 可以
`read_file` 读回来。

## 摘要里带任务清单

长任务会压缩好几次。框架那份 `write_todos` 的工具返回是**一条消息**——第一次
压缩后它就折进摘要，模型再也看不见自己规划过什么、做到哪一步，只知道
「聊过些别的」。

所以压缩时把**当前清单**拼到摘要文本末尾。清单的唯一权威副本是图状态的
`state["todos"]`（框架的压缩只重写 `messages`，不碰它），从那里取，每次都是
最新的。

**为什么不放系统提示词**：清单是「这次任务」的进度，属于任务的历史，不该占
常驻提示词；而且清单每次 `write_todos` 都变，放系统提示词里等于每轮都在破坏
prompt 缓存前缀，放摘要里则「几次压缩才动一次」。

**为什么不从消息里解析清单**：`write_todos` 的工具返回只在**第一次**压缩前存在
于消息里，第一次压缩后就没了——长任务恰恰会压缩好几次。

## 摘要正文不流给前端

摘要是在后端生成的中间产物，**不该出现在聊天里**。但平台的 `messages` 档会把
图里**每一次**模型调用的输出都推出去（不只主 agent 那次），摘要的正文于是被
当成 assistant 的发言显示出来——用户发一条 `/compaction`，屏幕上就冒出来一整段
「## SESSION INTENT / ## SUMMARY …」格式的摘要。

框架给的开关是 `langgraph.constants.TAG_NOSTREAM`：带这个标签的模型调用不进
`messages` 档。摘要那次调用打上这个标签，问题就没了（见 `_nostream_config`）。

## 摘要别长得像用户在说话

框架把摘要写成一条 `HumanMessage`，内容是英文模板
`You are in the middle of a conversation that has been summarized...`。
它以「用户发言」的形态进模型上下文，模型就当成用户刚说的话来回应。

`_build_new_messages_with_path` 把它换成中文并标注「[系统插入 · 历史对话摘要]」，
模型知道它不是用户在说话，也就不会去回应或复述它。**摘要正文一字不改**——
它仍然是模型后续唯一的上下文来源，压缩后用户再问「我们之前聊了什么」，
模型要能引用它。规则只管「别复述」，不管「别用」。

## 前端怎么知道压缩过

框架把压缩事件写进 `_summarization_event`，那是**私有**状态（被排除在图的输出
schema 之外），前端从 `updates` 流里读不到。这里另开一个公开通道
`scode_compaction`（见 `COMPACTION_STATE_KEY`），内容一样但不带摘要正文。

细节见 AGENTS.md 第 14 条、`docs/backend/backend.md` §3.11。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, NotRequired

from langchain.agents.middleware.types import ExtendedModelResponse
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage, get_buffer_string
from langchain_core.runnables import Runnable, RunnableConfig
from langgraph.config import get_config
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import Command

if TYPE_CHECKING:
    # **只有「纯注解」用途的类型才能放这里**：本文件有
    # `from __future__ import annotations`，注解在运行时不求值。
    #
    # **反过来，这三种必须留在运行时**——放进这里会直接 `NameError`：
    #   ① `isinstance` 检查用到的类型（`ExtendedModelResponse`）；
    #   ② 构造调用用到的类型（`ExtendedModelResponse(...)`、`Command(...)`）；
    #   ③ **基类声明的泛型参数**（`Runnable[list[AnyMessage], str]`——
    #      基类那行是运行时执行的表达式，不是注解）。
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain.tools.tool_node import ToolCallRequest
    from langchain_core.language_models import BaseChatModel

from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.summarization import (
    _MEDIA_REFERENCE_SUMMARY_PROMPT,
    SUMMARIZATION_EVENT_KEY,
    SummarizationMiddleware,
    SummarizationState,
    SummarizationToolMiddleware,
)

from stupid_code.graph.context_budget import (
    COMPACT_FRACTION,
    KEEP_FRACTION,
    ContextBudget,
    current_budget,
    estimate_tokens,
)
from stupid_code.graph.context_editing import (
    aclear_large_tool_results,
    clear_large_tool_results,
)
from stupid_code.graph.model_switch import resolve_selected_model
from stupid_code.graph.thinking_history import strip_thinking

logger = logging.getLogger(__name__)

COMPACTION_COMMAND = "/compaction"
"""前端 `/` 菜单里的命令文本。与前端 web/src/lib/commands.ts 保持一致。"""

COMPACTION_STATE_KEY = "scode_compaction"
"""图状态里存「最近一次压缩」的**公开**通道。

**为什么不用框架那个 `_summarization_event`**：它是 `PrivateStateAttr`
（`OmitFromSchema(input=True, output=True)`），被排除在图的输出 schema 之外——
前端从 `updates` 流里读不到它，只能在 `/threads/{id}/state` 的原始 values 里
翻（而且那条路只在刷新后走得到）。这里另开一个普通字段，内容一样
（`cutoff_index` + `file_path`，不带摘要正文），前端实时能读、刷新后也能读。

跟 `scode_subagent_sessions` 是同一套路：普通字段，不是私有字段。
"""


CURRENT_TODOS: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "scode_current_todos",
    default=None,
)
"""这一轮压缩时图状态里的任务清单。

框架的压缩中间件只把「要总结哪些消息」交给摘要器，**摘要器拿不到图状态**——
`state["todos"]` 是清单的唯一权威副本，而框架的压缩不碰它（只重写 `messages`）。
所以这里用一个 contextvar 把清单从中间件入口传到摘要器。

**为什么用 contextvar 而不是实例属性**：同一个中间件实例被所有会话并发使用
（一个图服务所有 thread），实例属性会串——A 会话的清单会漏进 B 会话的摘要。

**为什么不从消息里解析清单**：`write_todos` 的工具返回（`ToolMessage("Updated
todo list to [...]")`）只在**第一次**压缩前存在于消息里；第一次压缩后它就进了
摘要，第二次压缩再也找不到——而长任务恰恰会压缩好几次。
"""

TODO_SECTION_TITLE = "## 当前任务清单"
"""摘要里清单小节的标题。"""

CURRENT_BUDGET: ContextVar[ContextBudget | None] = ContextVar(
    "scode_current_budget",
    default=None,
)
"""这一轮压缩时该用的上下文预算。

**为什么用 contextvar 而不是实例属性**：压缩中间件是**建图时创建一次、
所有会话共用**的实例，实例属性会串——A 会话切到了大窗口模型，B 会话也会
跟着用那个窗口算阈值。

**为什么压缩要单独记一份预算**：压缩中间件在 deepagents 的 **core 栈**里
（靠 `.name` 原地替换框架自带那一份），而切模型的中间件在自定义块里——
core 栈是**外层**，所以压缩这里读 `request.model` 拿到的还是**启动时**的
模型，窗口自然也是旧的。

于是这里改成：中间件入口处按「当前选中的模型」算好预算，塞进 contextvar，
判定阈值和保留量都读它。这样切模型后压缩阈值跟着变（见
`graph/context_budget.py` 的 `current_budget`）。
"""


SUMMARY_PROMPT = f"""你正在把一段开发对话压缩成结构化摘要，供接手这段对话的 agent 无缝继续。

{_MEDIA_REFERENCE_SUMMARY_PROMPT}

<messages>
{{messages}}
</messages>

按下面的小节写摘要。没有内容的小节写「无」，不要省略小节。

## 会话意图
用户在做什么，最终想要什么结果。以用户自己的要求为准。

## 已完成
已经做完的事。每条带上关键的文件路径、函数名或结论。

## 当前状态
代码现在是什么样：改了哪些文件、跑过哪些命令、验证结果如何（通过 / 失败 / 报错原文）。

## 下一步
还没做的事，按优先级排。每条写清楚做什么、涉及哪些文件。

## 关键引用
后续可能需要回查的原文：文件路径、函数签名、命令、报错信息。逐字保留。

规则：
- 只写事实。不写评价、不写客套、不写鼓励的话。
- 不确定的内容不要编。没提到的事写「无」。
- 路径、命令、报错原样保留，不要翻译或改写。
- 直接输出摘要正文，前面不要加任何前言，后面不要加结尾语。
"""
"""写摘要用的提示词。

**为什么不用框架那份 `DEEPAGENTS_DEFAULT_SUMMARY_PROMPT`**：它是英文的
通用模板，只让模型「总结这段对话」，没有明确要求写出**会话意图**和
**下一步**。

LangChain 的实测结论：摘要里加上显式的 intent / next-steps 字段，
任务在压缩后继续推进的成功率明显提高；缺了这两项，常见的失败是模型
压缩完就问「接下来要做什么」，或者把任务误判成已完成。

框架那份模板里关于媒体引用的说明（`_MEDIA_REFERENCE_SUMMARY_PROMPT`）
保留在开头——历史里可能有 `<image url=...>` 标签，摘要模型要知道那
是什么、以及可以按路径去读。
"""

SUMMARY_MAX_TOKENS = 8192
"""写摘要时给模型的输出上限。

摘要本身不长（结构化几节），但**摘要模型是开着思考的**——而 MiniMax 的
Anthropic 兼容端点不执行 `budget_tokens`，思考会一直写到把 `max_tokens`
用光（实测思考 9,785 token 才轮得到正文）。额度不够时摘要会被截断，
历史就被替换成一段残缺的摘要，后面的对话等于失忆。

所以摘要这一步单独给一份额度，并且**关掉思考**（见 `_resolve`）。
"""

_TODO_STATUS_LABELS = {
    "pending": "待办",
    "in_progress": "进行中",
    "completed": "已完成",
}
"""`write_todos` 的三种状态 → 摘要里显示的中文标签。"""


class CompactionState(SummarizationState):
    """图状态：在框架的压缩状态之外，多一个**公开**的压缩通知字段。

    框架的 `SummarizationState` 里那两个键（`_summarization_event`、
    `_summarization_session_id`）都是 `PrivateStateAttr`——被排除在图的输出
    schema 之外，前端读不到。这里加的 `scode_compaction` 是普通字段，
    前端从 `updates` 流和 `/threads/{id}/state` 都能读。
    """

    scode_compaction: NotRequired[dict[str, Any] | None]
    """最近一次压缩的通知：`{"cutoff_index": int, "file_path": str | None}`。

    `cutoff_index` 是被摘要换掉的消息条数（也是它在 `state["messages"]`
    里的绝对下标）；`file_path` 是原文落盘的虚拟路径，落盘失败时是 null。
    """


def _nostream_config() -> RunnableConfig:
    """给摘要那次模型调用打上 `nostream` 标签。

    **为什么**：摘要是在后端生成的中间产物，**不该流给前端**。平台的
    `messages` 档会把图里**每一次**模型调用的输出都推出去（不只主 agent
    那次），摘要的正文于是被当成 assistant 的发言显示在聊天里——用户发一条
    `/compaction`，屏幕上就冒出来一整段「## SESSION INTENT / ## SUMMARY …」
    格式的摘要。

    框架给的开关是 `langgraph.constants.TAG_NOSTREAM`：带这个标签的模型
    调用不进 `messages` 档（见 `langgraph/pregel/_messages.py` 的
    `on_chat_model_start`）。这里保留原有的 tags 再加一个，别把节点标签弄丢。

    拿不到当前配置时（不在 runnable 上下文里，比如单测直接调）就返回空配置，
    顶多是摘要又流出去，不影响别的。
    """
    try:
        ambient = get_config()
    except RuntimeError:
        return {}
    tags = [tag for tag in (ambient.get("tags") or []) if tag != TAG_NOSTREAM]
    tags.append(TAG_NOSTREAM)
    return {"tags": tags}


def _public_compaction(event: Any) -> dict[str, Any] | None:
    """把框架的压缩事件抄成前端要的那份（不带摘要正文）。

    摘要正文只活在模型上下文里，前端不渲染它——`values.messages` 里从没有
    摘要气泡。（摘要正文曾经漏进聊天，是另一条路：摘要那次模型调用没打
    `nostream` 标签，被平台的 `messages` 档推了出来。见 `_nostream_config`。）
    """
    if not isinstance(event, dict):
        return None
    cutoff = event.get("cutoff_index")
    if not isinstance(cutoff, int):
        return None
    file_path = event.get("file_path")
    return {
        "cutoff_index": cutoff,
        "file_path": file_path if isinstance(file_path, str) and file_path else None,
    }


def _attach_compaction_notice(
    result: ModelResponse | ExtendedModelResponse | Command[Any],
) -> None:
    """把压缩事件抄一份到公开通道，让前端读得到。

    框架把压缩事件写进 `_summarization_event`（私有，前端读不到）。这里
    在中间件自己的 `Command.update` 里**追加**一个公开键——同一个 update
    一起写进图状态，不用额外的节点。

    **收两种形态**：
    - `ExtendedModelResponse`（`wrap_model_call` 的返回值）：事件在它的
      `command.update` 里；
    - `Command` 本身（`wrap_tool_call` 的返回值，工具触发的压缩）：事件直接
      在 `update` 里。

    **就地改 `update` 字典**：`Command.update` 是普通 dict，`update = command.update`
    拿到的是**同一个对象**的引用——往里写就是往 `command.update` 里写，改完
    框架读 `command.update` 时自然看得到。（写成 `dict(command.update)` 就是
    拷贝，那一行就废了。）
    """
    if isinstance(result, ExtendedModelResponse):
        command = result.command
    elif isinstance(result, Command):
        command = result
    else:
        return
    if command is None:
        return
    update = command.update
    if not isinstance(update, dict):
        return
    notice = _public_compaction(update.get(SUMMARIZATION_EVENT_KEY))
    if notice is not None:
        update[COMPACTION_STATE_KEY] = notice


def _attach_cleared_messages(
    result: ModelResponse | ExtendedModelResponse,
    cleared_messages: list[AnyMessage],
) -> ModelResponse | ExtendedModelResponse:
    """把 T1 的预览消息写回图状态。

    **为什么要写回**：state 里存的是**原文**——这些工具结果当年没超框架的
    20,000 token 阈值，所以没落盘过。只换发给模型的那一份的话，state 里的
    原文一直够大，每轮都会重新落盘一遍同样的内容（长会话里每轮几 MB 的
    写 IO，而且文件被反复覆盖）。

    写回之后，state 里那条也是预览，并且**带原 id**——`add_messages` reducer
    遇到相同 id 会原地替换。下一轮它不再够大，不会被重复选中。

    **压缩已经发生的话就不写**：历史被摘要接管了，再往里塞旧预览消息是冗余。

    **没有 id 的不写**：reducer 会把它当成新消息追加，历史里就多了一条
    重复的预览。这种情况下只发给模型用，不回写——宁可每轮多落盘一次，
    也不能让历史里出现重复消息。
    """
    if not cleared_messages:
        return result
    writable = [message for message in cleared_messages if message.id]
    if not writable:
        return result

    if isinstance(result, ExtendedModelResponse):
        command = result.command
        update = command.update if command is not None else None
        if isinstance(update, dict) and SUMMARIZATION_EVENT_KEY in update:
            return result  # 已经压缩过，别再往里塞旧预览
        existing = dict(update or {})
        existing["messages"] = [*existing.get("messages", []), *writable]
        return ExtendedModelResponse(
            model_response=result.model_response,
            command=Command(update=existing),
        )
    return ExtendedModelResponse(
        model_response=result,
        command=Command(update={"messages": writable}),
    )


def _todos_of(state: Any) -> list[dict[str, Any]] | None:
    """从图状态里取任务清单。取不到就返回 None（摘要里不写这一节）。"""
    if isinstance(state, dict):
        todos = state.get("todos")
    else:
        todos = getattr(state, "todos", None)
    if not isinstance(todos, list):
        return None
    return [item for item in todos if isinstance(item, dict)]


def _todos_section(todos: list[dict[str, Any]] | None) -> str:
    """把清单渲染成摘要末尾的一节。没有可用条目就返回空串。"""
    if not todos:
        return ""
    lines: list[str] = []
    for item in todos:
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        status = str(item.get("status", "")).strip()
        label = _TODO_STATUS_LABELS.get(status, status or "待办")
        lines.append(f"- [{label}] {content}")
    if not lines:
        return ""
    return f"\n\n{TODO_SECTION_TITLE}\n" + "\n".join(lines)


def _framework_summary_name() -> str:
    """问框架自带那一份「它自己的名字」——不写死字面量。

    框架把这个公开别名同时写在两处：`name` property 和 `serialized_name`
    这个 ClassVar（见 deepagents/middleware/summarization.py），两者当前一致。

    这里取 `serialized_name` 而不是 `name` property——**property 访问类属性
    拿到的是 property 对象本身，不是字符串**。直接 `return SummarizationMiddleware.name`
    会让合并键变成一个 property 对象，永远跟框架实例的名字不相等 →
    静默变成两份摘要中间件同时跑（重复压缩）。

    将来框架升级改了公开别名，这里跟着变，不用动我们的代码。
    """
    return SummarizationMiddleware.serialized_name


_FRAMEWORK_SUMMARY_NAME = _framework_summary_name()
"""框架自带那一份摘要中间件的 name。我们靠它原地替换掉那一份。"""


def _message_text(message: AnyMessage) -> str:
    """取消息的纯文本内容（内容可能是字符串，也可能是内容块列表）。"""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)


def is_compaction_request(messages: list[AnyMessage]) -> bool:
    """这一轮用户是不是在请求压缩历史。

    **只看最后一条用户消息**：命令消息会留在对话里（模型要看到它才知道发生了什么），
    如果判断成「出现过就行」，下一轮会再压一次，历史被反复压缩。
    """
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return _message_text(message).strip() == COMPACTION_COMMAND
    return False


class _RuntimeSummaryRunnable(Runnable[list[AnyMessage], str]):
    """用「当前选中的模型」写摘要的 Runnable。

    框架调摘要的方式有两种：同步路径 `summarizer.invoke(...)`、异步路径
    `summarizer.ainvoke(...)`。两种都得自己实现——用 `RunnableLambda` 包一个
    同步函数的话，异步路径会把它丢进线程池执行，而 `get_config()` 依赖
    contextvar，跨线程不一定拿得到 `configurable`，就静默退回默认模型了。

    自己实现 `invoke` / `ainvoke` 就没有这个问题：异步路径直接在当前任务里 await。
    """

    def __init__(self, model: BaseChatModel, summary_prompt: str) -> None:
        self._model = model
        self._summary_prompt = summary_prompt

    @property
    def model(self) -> BaseChatModel:
        """建图时带的模型（用户没选时用它）。"""
        return self._model

    def _render_prompt(self, messages: list[AnyMessage]) -> str:
        """按框架的格式把待总结的消息渲染成提示词。

        格式跟 langchain 的 `_format_summary_prompt` 一致：XML 化 + `{messages}` 占位。
        """
        formatted = get_buffer_string(messages, format="xml")
        return self._summary_prompt.format(messages=formatted).rstrip()

    def _resolve(self) -> BaseChatModel:
        """这一轮该用哪个模型写摘要——用户选中的那个。

        **关掉思考**：摘要是「把历史里要紧的东西抄下来」的活，不需要推理；
        而开着思考的话，MiniMax 那类不执行 `budget_tokens` 的端点会把输出
        额度全花在思考上，摘要本身被截断——历史被替换成残缺的摘要，
        对话等于失忆（实测：思考 9,785 token，额度 4,096 时正文一个字没有）。

        关思考的做法是复制一份模型、`thinking` 置空：请求体里就不带
        `thinking` 字段，供应商那边自然不会思考。**不动原模型**——
        它是主 agent 用的，思考开着是对的。
        """
        model = resolve_selected_model(self._model)
        if getattr(model, "thinking", None) is None:
            return model
        try:
            return model.model_copy(update={"thinking": None})
        except Exception:  # noqa: BLE001 — 复制不了就照常用，只是多花点额度
            logger.warning("关不掉摘要模型的思考，摘要可能被截断")
            return model

    def _invoke_kwargs(self, model: BaseChatModel) -> dict[str, Any]:
        """调用摘要模型时带的参数。

        只给「认得 max_tokens 这个参数」的模型传（anthropic / openai 协议
        都有这个字段）——传错参数会让模型客户端直接报 TypeError。
        """
        if hasattr(model, "max_tokens"):
            return {"max_tokens": SUMMARY_MAX_TOKENS}
        return {}

    def _summary_call(self, model: BaseChatModel, prompt: str, **kwargs: Any) -> Any:
        """调摘要模型：带 `nostream` 标签，别把摘要正文流给前端。

        见 `_nostream_config` 的说明——平台的 `messages` 档会把图里每一次
        模型调用都推出去，摘要的正文会被当成 assistant 的发言显示出来。
        """
        return model.invoke(prompt, config=_nostream_config(), **kwargs)

    async def _asummary_call(self, model: BaseChatModel, prompt: str, **kwargs: Any) -> Any:
        """异步版的 `_summary_call`。"""
        return await model.ainvoke(prompt, config=_nostream_config(), **kwargs)

    def _finalize(self, summary: str) -> str:
        """把当前任务清单拼到摘要末尾。

        **确定性地拼，不交给摘要模型**：模型自由发挥就可能漏条目——清单是进度
        账本，漏一条等于那条活儿人间蒸发。清单内容来自 `CURRENT_TODOS`
        （图状态 `state["todos"]`，压缩不碰它），没有清单时原样返回。
        """
        return summary + _todos_section(CURRENT_TODOS.get())

    def invoke(
        self,
        input: list[AnyMessage],
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> str:
        """同步写摘要。"""
        model = self._resolve()
        call_kwargs = self._invoke_kwargs(model)
        try:
            return self._finalize(self._summary_call(model, self._render_prompt(input), **call_kwargs).text.strip())
        except ContextOverflowError:
            # 切到的模型上下文窗口比建图时那个小 → 摘要提示词超预算。
            # 只留较近的一半再试一次（完整历史已经落到 conversation_history 文件里）
            half = input[len(input) // 2 :]
            return self._finalize(
                self._summary_call(model, self._render_prompt(half), **call_kwargs).text.strip()
            )

    async def ainvoke(
        self,
        input: list[AnyMessage],
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> str:
        """异步写摘要。"""
        model = self._resolve()
        call_kwargs = self._invoke_kwargs(model)
        try:
            response = await self._asummary_call(model, self._render_prompt(input), **call_kwargs)
            return self._finalize(response.text.strip())
        except ContextOverflowError:
            half = input[len(input) // 2 :]
            response = await self._asummary_call(model, self._render_prompt(half), **call_kwargs)
            return self._finalize(response.text.strip())


class CompactionMiddleware(SummarizationMiddleware):
    """deepagents 摘要中间件的子类：加「手动压缩」和「摘要用当前模型」。

    继承自带那一份的全部 machinery（切分、落盘、summary event、上下文超限兜底），
    只改三个点：

    - `.name` 报成框架自带那一份的公开别名——**顶掉** `create_deep_agent()`
      自带的那一份，而不是多出一份（别名的取法见 `_framework_summary_name`）
    - `_should_summarize()`：用户这轮发了 `/compaction` 就强制压缩
    - `wrap_model_call` / `awrap_model_call`：把当前清单放进 `CURRENT_TODOS`，
      摘要器据此把清单拼进摘要（见模块 docstring），并把压缩事件抄一份到
      公开通道 `scode_compaction`（前端读得到，见 `COMPACTION_STATE_KEY`）
    """

    state_schema = CompactionState
    """多带一个公开字段 `scode_compaction`，前端从 `updates` 流里读得到。"""

    @property
    def name(self) -> str:
        """报成框架自带那一份的名字，让它被原地替换。

        deepagents 按中间件的 `.name` 合并：名字撞上已有槽位就原地替换，不撞
        就追加一份。框架对「正好是它自己」返回公开别名、对子类返回类名
        （不想让用户的子类悄悄继承那个别名），所以这里必须显式覆盖，不能靠继承。

        **故意与框架的意图相反**：我们要的就是那个别名，撞上才能替换掉
        `create_deep_agent()` 塞进来的那一份。不覆盖就会变成两份摘要中间件
        同时跑——重复压缩、互相打架。

        名字本身是从框架那里问出来的（见 `_framework_summary_name`），不是写死的
        字面量：框架升级改了公开别名，这里跟着变。
        """
        return _FRAMEWORK_SUMMARY_NAME

    def _cleared_request(
        self,
        request: ModelRequest,
        budget: ContextBudget,
    ) -> tuple[ModelRequest, list[AnyMessage]]:
        """T1：压缩判断**之前**，把旧的工具结果落盘后换成预览。

        返回 `(改过的请求, 要写回 state 的预览消息)`。

        **为什么必须在判断之前**：判断「要不要摘要」用的是当前上下文的规模，
        而工具结果往往是其中最大的一块。先清再判，本该走 T1（零损失回收）
        的情况就不会被误判成「该整体摘要了」。

        **为什么在这里做，而不是单独挂一个中间件**：压缩中间件在 deepagents
        的 core 栈里（外层），所有自定义中间件都在它**内侧**——独立挂载的
        清理中间件必然跑在判断之后。位置不对，逻辑就白写。详见
        `graph/context_editing.py` 的模块说明。

        计数用**剥掉思考块**的规模，跟 `_should_summarize` 一个口径：
        框架算 token 时会把系统提示词算进去，这里也一起算——不然两边的
        规模口径不同，T1 和压缩会各判各的。
        """
        messages = request.messages
        if not messages:
            return request, []
        counted = strip_thinking(messages)
        system = getattr(request, "system_message", None)
        if system is not None:
            counted = [system, *counted]
        # 用框架那个计数器（build 时传的是中文感知的 estimate_tokens），
        # 保证 T1 的判断和压缩的判断是同一把尺子。
        if self.token_counter(counted) <= budget.clear_trigger:
            return request, []
        cleared_messages, cleared = clear_large_tool_results(messages, budget, self._backend)
        if not cleared:
            return request, []
        # 预览消息带原 id → 能被 add_messages reducer 原地替换 → state 里
        # 那条从此也是预览，下一轮不会被重复落盘。
        state_messages = [
            cleared_messages[i] for i, m in enumerate(messages) if m is not cleared_messages[i]
        ]
        return request.override(messages=cleared_messages), state_messages

    async def _acleared_request(
        self,
        request: ModelRequest,
        budget: ContextBudget,
    ) -> tuple[ModelRequest, list[AnyMessage]]:
        """异步版的 `_cleared_request`——落盘走 `backend.awrite`（不阻塞事件循环）。"""
        messages = request.messages
        if not messages:
            return request, []
        counted = strip_thinking(messages)
        system = getattr(request, "system_message", None)
        if system is not None:
            counted = [system, *counted]
        if self.token_counter(counted) <= budget.clear_trigger:
            return request, []
        cleared_messages, cleared = await aclear_large_tool_results(messages, budget, self._backend)
        if not cleared:
            return request, []
        state_messages = [
            cleared_messages[i] for i, m in enumerate(messages) if m is not cleared_messages[i]
        ]
        return request.override(messages=cleared_messages), state_messages

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse | ExtendedModelResponse:
        """同步路径：清理旧工具结果，压缩期间把当前清单和预算放进 contextvar。"""
        token = CURRENT_TODOS.set(_todos_of(request.state))
        budget = current_budget(self.model)
        budget_token = CURRENT_BUDGET.set(budget)
        try:
            request, cleared_messages = self._cleared_request(request, budget)
            response = super().wrap_model_call(request, handler)
            _attach_compaction_notice(response)
            return _attach_cleared_messages(response, cleared_messages)
        finally:
            CURRENT_BUDGET.reset(budget_token)
            CURRENT_TODOS.reset(token)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        """异步路径：清理旧工具结果，压缩期间把当前清单和预算放进 contextvar。"""
        token = CURRENT_TODOS.set(_todos_of(request.state))
        budget = current_budget(self.model)
        budget_token = CURRENT_BUDGET.set(budget)
        try:
            request, cleared_messages = await self._acleared_request(request, budget)
            response = await super().awrap_model_call(request, handler)
            _attach_compaction_notice(response)
            return _attach_cleared_messages(response, cleared_messages)
        finally:
            CURRENT_BUDGET.reset(budget_token)
            CURRENT_TODOS.reset(token)

    def _build_new_messages_with_path(self, summary: str, file_path: str | None) -> list[AnyMessage]:
        """把框架的英文模板换成中文，并标注这是**系统插入**的上下文。

        **为什么改**：框架默认把摘要写成一条 `HumanMessage`，内容是
        `You are in the middle of a conversation that has been summarized...`。
        它以「用户发言」的形态进模型上下文，模型就当成用户刚说的话来回应——
        摘要里问「接下来要做什么」，模型可能就接着往下做了。

        改成中文 + 明确标注「系统插入的历史摘要」之后，模型知道它不是用户在
        说话，也就不会去回应它。

        **摘要正文一字不改**：它仍然是模型后续唯一的上下文来源，压缩后用户再问
        「我们之前聊了什么」，模型要能引用它。规则只管「别复述」，不管「别用」。

        **这条改的是模型那边，聊天界面那边的摘要泄漏是另一回事**
        （摘要那次模型调用没打 `nostream` 标签，见 `_nostream_config`）。
        """
        if file_path is not None:
            content = f"""\
[系统插入 · 历史对话摘要]
之前的对话已经被压缩，下面是压缩后的摘要。

完整原文保存在 {file_path}，需要细节时可以用 read_file 读回来。

<summary>
{summary}
</summary>"""
        else:
            content = f"[系统插入 · 历史对话摘要]\n\n之前的对话已经被压缩。\n\n<summary>\n{summary}\n</summary>"

        return [
            HumanMessage(
                content=content,
                additional_kwargs={"lc_source": "summarization"},
            )
        ]

    def _should_summarize(self, messages: list[AnyMessage], total_tokens: int) -> bool:
        """要不要压缩。

        用户显式下过 `/compaction` → 强制压缩，不等阈值；
        否则按框架的阈值判断（对话超预算时自动压缩）。

        **阈值按「真正发给模型的规模」算**：历史里的思考块在发请求前会被剥掉
        （见 `graph/thinking_history.py`），拿含思考的数去判会提前一半触发——
        实测一条会话里思考占 63.8% 的字符，阈值等于凭空少了一半。

        **阈值跟着当前选中的模型走**：框架算 fraction 阈值时读
        `_get_profile_limits()`（见下面的覆写），那里给的是**这一轮实际
        会用的模型**的窗口。切模型后窗口变了，阈值跟着变。
        """
        if is_compaction_request(messages):
            return True
        stripped = strip_thinking(messages)
        effective = self.token_counter(stripped) if stripped is not messages else total_tokens
        return super()._should_summarize(messages, effective)

    def _get_profile_limits(self) -> int | None:
        """这一轮的上下文窗口（token）。

        **这是框架读窗口的唯一入口**（`langchain/agents/middleware/summarization.py`
        的 `_get_profile_limits`）：压缩阈值（`("fraction", 0.85)`）和压缩后
        保留多少（`("fraction", 0.10)`）都从这里取分母。

        覆写它 → 两个阈值都跟着「当前选中的模型」走。框架原本读的是
        `self.model.profile`，那是**建图时**的模型——切模型后不跟着变，
        切到小窗口模型就会迟迟不压缩。

        取不到预算时退回框架的读法（建图时模型的 profile）——窗口在
        `config/model.py` 里注入，值总是有的。
        """
        budget = CURRENT_BUDGET.get()
        if budget is not None:
            return budget.window
        return super()._get_profile_limits()


class _TodoAwareCompactionToolMiddleware(SummarizationToolMiddleware):
    """`compact_conversation` 工具：执行期间把当前清单放进 contextvar。

    工具触发的压缩**不走** `CompactionMiddleware.wrap_model_call`——它自己在
    工具执行里调摘要器。所以清单得在这儿单独放一次，否则手动压缩出来的摘要里
    没有清单（自动压缩有、手动没有，是最难查的那种不一致）。

    `.name` 报成框架那份的公开别名（**问框架要**，不写死字面量）：deepagents 按
    `.name` 合并中间件，名字撞上就原地替换、不撞就多挂一份——多挂一份就多一个
    同名的 `compact_conversation` 工具，模型的工具 schema 里会出现重名项。
    """

    @property
    def name(self) -> str:
        """报成框架自带那一份的名字。"""
        return SummarizationToolMiddleware.__name__

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """同步路径：工具执行期间把当前清单放进 contextvar。"""
        token = CURRENT_TODOS.set(_todos_of(request.state))
        try:
            result = handler(request)
            if isinstance(result, Command):
                _attach_compaction_notice(result)
            return result
        finally:
            CURRENT_TODOS.reset(token)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """异步路径：工具执行期间把当前清单放进 contextvar。"""
        token = CURRENT_TODOS.set(_todos_of(request.state))
        try:
            result = await handler(request)
            if isinstance(result, Command):
                _attach_compaction_notice(result)
            return result
        finally:
            CURRENT_TODOS.reset(token)


def build_compaction_middleware(
    model: BaseChatModel,
    backend: BackendProtocol,
) -> CompactionMiddleware:
    """构造 CompactionMiddleware。

    **阈值用「窗口的比例」，不用绝对 token 数**：`trigger` 是窗口的 85%，
    `keep` 是 10%。框架支持这两种形态（`("fraction", 0.85)`），它算比例时
    读 `_get_profile_limits()`——我们覆写了那个方法，所以分母是**这一轮
    实际会用的模型**的窗口，不是建图时那个。

    **不用框架的 `compute_summarization_defaults`**：它在模型没有 profile 时
    会退回写死的 170,000 token（第三方端点的 profile 本来是空的）。现在
    窗口由 `config/model.py` 注入 profile，比例由这里定，两边都不写死。

    **token 计数用自己的**（`estimate_tokens`）：框架那个按 4 字符/token 算，
    对中文严重偏低——估小了阈值就触发得晚。
    """
    return CompactionMiddleware(
        model=model,
        backend=backend,
        trigger=("fraction", COMPACT_FRACTION),
        keep=("fraction", KEEP_FRACTION),
        # 与 create_summarization_middleware 一致：默认不额外裁剪待总结的消息
        trim_tokens_to_summarize=None,
        # 裁剪旧消息里的**工具调用参数**：write_file 的整份文件内容、
        # execute 的完整命令都留在 assistant 消息的 tool_calls.args 里，
        # 那部分往往很大。裁掉的是参数原文（模型看到「已截断」），不是
        # 「调用发生过」这件事。
        #
        # 比例跟压缩阈值一致，同样按「这一轮的窗口」算（见 `_get_profile_limits`）。
        truncate_args_settings={
            "trigger": ("fraction", COMPACT_FRACTION),
            "keep": ("fraction", KEEP_FRACTION),
        },
        # 中文感知 token 估算（框架那个按 4 字符/token，对中文偏低）
        token_counter=estimate_tokens,
        # 接管摘要调用：写摘要时用用户当前选中的模型，而不是建图时那个
        summarizer=_RuntimeSummaryRunnable(model, SUMMARY_PROMPT),
    )


def build_compaction_tool_middleware(
    compaction: CompactionMiddleware,
) -> SummarizationToolMiddleware:
    """挂上 `compact_conversation` 工具——模型自己也能压缩。

    传的是同一个 compaction 实例：工具和自动层共用 `_summarization_event`，
    状态才对得上（框架的约定，见 `SummarizationToolMiddleware` 的文档）。

    `system_prompt=None`：不在系统提示词里加「记得调用压缩工具」的话术。
    工具本身在工具列表里，模型看得见；要不要提前压缩由它自己判断。

    返回的是 `_TodoAwareCompactionToolMiddleware`——工具触发的压缩是**另一条
    入口**（不走 `wrap_model_call`），要单独把当前清单放进 contextvar，否则
    手动压缩出来的摘要里没有清单。
    """
    return _TodoAwareCompactionToolMiddleware(compaction, system_prompt=None)
