"""周期性折叠用户级长期记忆（`/compact-memory`）。

记忆文件是 agent 自己写的、**只增不减**的日志：每学到一个新约定就追加一条，
没人删旧的。两个后果：

- 注入上下文的内容越来越长，关键的约定被淹没；
- 没人维护的记忆，错误只会单向累积（错的约定会一直影响后面每个会话）。

**折叠**是治本的办法：把较早的条目合并成摘要，最近的保留原文，总量降下来。
本模块实现手动触发的那条路径——用户发 `/compact-memory`，算好折叠结果，
经人工确认后写回 `~/.scode/AGENTS.md`。

## 为什么只在用户级做

用户级记忆（`~/.scode/AGENTS.md`）是**纯 agent 写的**，折了不伤人。

项目级记忆（`<工作空间>/AGENTS.md`）是**项目自己的文件**——里面可能混着别人
写的项目说明。全自动摘要会把那些说明一起压掉，项目当场废掉。所以项目级
**一律不折**。

## 为什么要拆成「算」和「写」两段

折叠要调模型，而**模型调用必须发生在模型节点之外**（agent 循环里）：

- **算**：`before_agent` 里做（`GoalDraftMiddleware` 起草验收标准是同一个套路）。
  算完的结果写进图状态。
- **写**：模型调 `compact_memory` 工具时，**工具函数**里真正落盘。

拆开的理由是**审核**：写回之前要让人看到折叠结果。HITL 的卡片说明函数拿得到
图状态，所以卡片上能显示「原来 42 条 → 折叠后 9 条」和折叠后的全文。

**写为什么不放中间件的 `wrap_tool_call`**：自定义中间件排在 HITL **外层**
（deepagents 把它们插在 core 栈之后、HITL 之前），外层的 `wrap_tool_call`
先跑，写在那儿会在用户批准之前就落盘。框架的 HITL 中断（batched 模式在
`after_model`、per_call 模式在它自己的 `wrap_tool_call` 里）**都在工具执行
之前**，所以工具函数里的代码一定在批准之后。

## 为什么要走 HITL

跟普通写记忆一个理由（AGENTS.md 第 19 条）：记忆一旦写错，会一直影响后面每个
会话，而且没人知道它是什么时候写错的。折叠是机器改记忆，更需要人过一眼——
卡片上直接给出折叠前后的对比。

档位跟写记忆一致：`auto` 不拦（"不要打断我"），`normal` / `manual` 拦。

## 内容不多就直接返回

用户手动触发时才折叠，所以**内容不多就别折腾**：文件太短或条目太少时直接回
一句「不需要整理」，不调模型、不挂起、不写盘。

细节见 `docs/backend/backend.md` §3.26。
"""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    PrivateStateAttr,
)
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime

from stupid_code.graph.model_switch import resolve_runtime_model
from stupid_code.graph.paths import (
    USER_MEMORY_FILENAME,
    USER_MEMORY_SOURCE,
    user_memory_dir,
    user_memory_path,
)
from stupid_code.graph.run_context import RunContext

logger = logging.getLogger(__name__)


COMPACT_MEMORY_COMMAND = "/compact-memory"
"""用户手动触发折叠的命令。跟 `/compaction` 一个路子：用户在对话里发这条消息。"""

COMPACT_MEMORY_TOOL_NAME = "compact_memory"
"""工具名。模型用它完成写入（经人工确认）。"""

COMPACTION_STATE_KEY = "memory_compaction"
"""图状态里放「折叠准备结果」的 key。

私有字段（不进输出 state）——前端不需要读它，HITL 卡片直接从 state 里取。
"""

COMPACT_MAX_CHARS = 2000
"""用户级记忆文件超过这个字数就值得折。"""

COMPACT_MAX_ENTRIES = 15
"""条目数超过这个数就值得折。

字数和条数**任一**超标就折：条目多但每条都很短（几十条一行的那种）同样会把
约定淹掉，光看字数看不出来。
"""

KEEP_RECENT_PER_SECTION = 5
"""每节最多保留多少条**原文**不折。"""

KEEP_RECENT_TOTAL = 12
"""全文最多保留多少条原文。

每节的保留数 = `min(KEEP_RECENT_PER_SECTION, KEEP_RECENT_TOTAL // 节数)`——
节多的时候自动少留点，否则「每节留 5 条」在 10 节的文件上会留下 50 条，
等于没折。
"""

MIN_COMPACTABLE_ENTRIES = 4
"""可折的条目少于这么多就不折。

折 1、2 条换来一条摘要，摘要往往比原文还长——不划算。
"""

SUMMARY_MAX_TOKENS = 2048
"""摘要的输出上限。摘要只有一两条短句，用不了多少。"""

BACKUP_DIRNAME = ".memory-backups"
"""备份目录名（相对 `$SCODE_HOME`）。"""

KEEP_BACKUPS = 5
"""备份保留几份，多的删掉。"""

READ_LIMIT = 100_000
"""读记忆文件的行数上限。

backend 的 `read()` 默认只给 2000 行——记忆文件不长，但这个上限是「行数」不是
「字数」，一条很长的记忆也可能占很多行。给个足够大的数，别读到一半。
"""

_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+\.)\s")
"""顶层列表项（`- ` / `* ` / `1. `）。"""

_HEADING_RE = re.compile(r"^#{1,6}\s")
"""markdown 标题行（`## ` 这种）。"""


_SUMMARY_PROMPT = """你正在整理 agent 的长期记忆。同一组里有下面这些较早的条目，
请把它们压缩成 **1 到 2 条**摘要条目。

要求：
- 每条摘要以 `- ` 开头，一行一条
- 只保留可执行的信息：用户的偏好、项目的约定、踩过的坑、纠正过的做法（连同原因）
- 不要编造原文没有的信息
- 丢掉流水账性质、一次性的、已经过时的内容
- 每条不超过 80 字

待压缩的条目：
{entries}
"""
"""摘要提示词。占位符只有 `{entries}`，别加别的花括号。"""


# ---------------------------------------------------------------- 解析


@dataclass(frozen=True)
class _Section:
    """记忆文件里的一节：一个 `## ` 标题 + 它下面的条目。"""

    heading: str
    """标题原文（`## 用户偏好`）。没有标题就是空串。"""

    entries: tuple[str, ...]
    """这一节的条目（原文，每条一行或一段）。"""


def _split_entries(paragraph: str) -> list[str]:
    """段内按顶层列表项切；列表项的续行跟着它；没有列表项时整段算一条。"""
    entries: list[str] = []
    buf: list[str] = []
    for line in paragraph.split("\n"):
        if not line.strip():
            continue
        if _LIST_ITEM_RE.match(line):
            if buf:
                entries.append("\n".join(buf).strip())
            buf = [line]
        elif buf:
            buf.append(line)
        else:
            buf = [line]
    if buf:
        entries.append("\n".join(buf).strip())
    return [entry for entry in entries if entry]


def parse_memory_sections(text: str) -> list[_Section]:
    """把记忆文件切成节。

    按空行分段；**首行是标题**的段落开启新的一节，其余段落里的顶层列表项
    各自算一条。标题和条目在同一段里（中间没空行）也能正确拆开。
    """
    sections: list[_Section] = []
    heading = ""
    entries: list[str] = []

    def flush() -> None:
        nonlocal heading, entries
        if heading or entries:
            sections.append(_Section(heading=heading, entries=tuple(entries)))
        heading = ""
        entries = []

    for paragraph in re.split(r"\n\s*\n", text):
        stripped = paragraph.strip()
        if not stripped:
            continue
        lines = stripped.split("\n")
        if _HEADING_RE.match(lines[0]):
            flush()
            heading = lines[0].strip()
            rest = "\n".join(lines[1:]).strip()
            if rest:
                entries.extend(_split_entries(rest))
            continue
        entries.extend(_split_entries(stripped))
    flush()
    return sections


# ---------------------------------------------------------------- 折叠计划


@dataclass
class _FoldPlan:
    """折叠计划：每节保留最近若干条原文，其余送去摘要。"""

    sections: list[tuple[str, list[str], list[str]]]
    """`(标题, 保留的原文, 要摘要的)`。"""

    kept: int
    """保留原文的条目数。"""

    compactable: int
    """要送去摘要的条目数。"""


def plan_fold(
    sections: list[_Section],
    keep_per_section: int = KEEP_RECENT_PER_SECTION,
    keep_total: int = KEEP_RECENT_TOTAL,
) -> _FoldPlan:
    """算折叠计划。

    每节保留最近 `keep` 条原文（`keep` 见 `KEEP_RECENT_TOTAL` 的说明），
    其余的送去摘要。**标题跟着节走**，不会被折掉。
    """
    count = len(sections) or 1
    keep = max(1, min(keep_per_section, keep_total // count))

    planned: list[tuple[str, list[str], list[str]]] = []
    kept = 0
    compactable = 0
    for section in sections:
        entries = list(section.entries)
        if len(entries) <= keep:
            planned.append((section.heading, entries, []))
            kept += len(entries)
            continue
        head = entries[:-keep]
        tail = entries[-keep:]
        planned.append((section.heading, tail, head))
        kept += len(tail)
        compactable += len(head)
    return _FoldPlan(sections=planned, kept=kept, compactable=compactable)


def render_folded(
    plan: _FoldPlan,
    summaries: dict[int, list[str]],
) -> str:
    """把折叠计划 + 各节的摘要拼成新的文件内容。

    `summaries` 按节的下标给摘要条目；某节没有摘要（模型没给出可用摘要）时
    **原样保留那一节的原文**——宁可文件长一点，也不要因为摘要失败丢内容。
    """
    blocks: list[str] = []
    for index, (heading, kept, compacted) in enumerate(plan.sections):
        summary = summaries.get(index) or []
        if summary:
            # 摘要放前面（先看浓缩），原文放后面（再看最近的细节）
            body = summary + kept
        else:
            body = compacted + kept
        if not body:
            continue
        section_text = "\n".join(body)
        blocks.append(f"{heading}\n\n{section_text}" if heading else section_text)
    return "\n\n".join(blocks).strip() + "\n"


def _parse_summary(text: str) -> list[str]:
    """从模型回复里取出摘要条目（`- ` 开头的行）。"""
    out: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("- ") and stripped.strip("- ") :
            out.append(stripped)
    return out


# ---------------------------------------------------------------- 命令识别


def _message_text(message: Any) -> str:
    """取消息的纯文本。"""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)


def is_compact_memory_request(messages: Any) -> bool:
    """这一轮用户是不是在请求整理记忆。

    **只看最后一条用户消息**（跟 `is_compaction_request` 一个套路）：命令消息
    会留在对话里，如果判断成「出现过就行」，下一轮又会折一次。
    """
    if not isinstance(messages, list):
        return False
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return _message_text(message).strip() == COMPACT_MEMORY_COMMAND
    return False


def _messages_of(state: Any) -> Any:
    """从图状态里取消息列表。"""
    if isinstance(state, dict):
        return state.get("messages")
    return None


def _compaction_of(state: Any) -> dict[str, Any] | None:
    """从图状态里取折叠准备结果。"""
    if not isinstance(state, dict):
        return None
    payload = state.get(COMPACTION_STATE_KEY)
    return payload if isinstance(payload, dict) else None


# ---------------------------------------------------------------- 工具


def _build_compact_memory_tool(backend: Any) -> BaseTool:
    """造 `compact_memory` 工具。

    **写入放在工具函数里，不放在中间件的 `wrap_tool_call` 里**——这是安全的关键。

    框架的 HITL 中断（`HumanInTheLoopMiddleware`）在**工具执行之前**发生：
    batched 模式在 `after_model`，per_call 模式在它自己的 `wrap_tool_call` 里。
    所以工具函数里跑的代码**一定在用户批准之后**。

    放在中间件的 `wrap_tool_call` 里就不一定了——自定义中间件排在 HITL
    **外面**（deepagents 把它们插在 core 栈之后、HITL 之前，见
    `_apply_custom_middleware`），外层的 `wrap_tool_call` 先跑，写入会在批准
    之前就落盘。
    """

    @tool
    async def compact_memory(runtime: ToolRuntime) -> str:
        """把用户级长期记忆里较早的条目折叠成摘要。

        只有用户明确要求整理记忆时才会被调用（平时这个工具不在模型面前）。
        折叠结果已经算好了：工具会先备份原文件，再写入 `~/.scode/AGENTS.md`。
        """
        state = runtime.state if isinstance(runtime.state, dict) else {}
        prepared = state.get(COMPACTION_STATE_KEY)
        if not isinstance(prepared, dict) or prepared.get("status") != "ready":
            return "没有待写入的折叠结果（记忆内容不多，或者不是通过 /compact-memory 触发的）。"

        try:
            backup = await _abackup()
        except OSError as exc:
            return f"备份失败，没有写入：{exc}"

        result = await backend.awrite(USER_MEMORY_SOURCE, prepared.get("content", ""))
        if getattr(result, "error", None):
            return f"写入失败：{result.error}"

        return (
            f"已写入用户级记忆（{prepared.get('folded_entries')} 条，"
            f"{prepared.get('folded_chars')} 字）。原文件备份在 {backup}。"
        )

    return compact_memory


# ---------------------------------------------------------------- 中间件


class MemoryCompactionState(AgentState):
    """图状态：折叠准备好的结果。"""

    memory_compaction: NotRequired[Annotated[dict[str, Any], PrivateStateAttr]]


class MemoryCompactionMiddleware(AgentMiddleware[MemoryCompactionState, RunContext, Any]):
    """`/compact-memory`：把用户级长期记忆里较早的条目折叠成摘要。

    **只在最近一条用户消息是 `/compact-memory` 时介入**。普通消息这个中间件
    等于不存在——`before_agent` 直接返回 None，不改状态、不调模型。

    **位置**：必须排在记忆中间件**前面**——它往系统提示词里追加一段说明，
    排在后面会把记忆块挤到最后一块之外，而记忆块的位置是 prompt-caching
    断点落的地方（见 AGENTS.md 第 9、21 条）。

    **工具为什么走中间件注册**：跟 `ask_user` 同一个理由——deepagents 的
    `_tools` 只来自 `tools=` 参数，所以**子 agent 不会继承**到它。整理记忆
    是主 agent 的活。
    """

    name = "MemoryCompactionMiddleware"
    state_schema = MemoryCompactionState

    def __init__(self, backend: Any, default_model: Any = None) -> None:
        """`backend` 要有 `/user-memory/` 路由（主 backend 有）。

        `default_model` 是建图时带的模型，摘要失败时兜底。
        """
        super().__init__()
        self._backend = backend
        self._default_model = default_model
        # 工具按实例造（闭包带着 backend），所以挂在实例上而不是类上。
        #
        # 走**中间件的工具**（不是 `create_deep_agent(tools=)`）：deepagents 的
        # `_tools` 只来自 `tools=` 参数，所以**子 agent 不会继承**到它。整理
        # 记忆是主 agent 的活。
        self.tools = [_build_compact_memory_tool(backend)]

    # ---------------------------------------------------------- 准备

    def before_agent(
        self,
        state: MemoryCompactionState,
        runtime: Runtime[RunContext],
    ) -> dict[str, Any] | None:
        """同步路径：认出 `/compact-memory` → 算折叠结果 → 写进状态。"""
        if not is_compact_memory_request(_messages_of(state)):
            return None
        return {COMPACTION_STATE_KEY: self._prepare(_read(self._backend), runtime)}

    async def abefore_agent(
        self,
        state: MemoryCompactionState,
        runtime: Runtime[RunContext],
    ) -> dict[str, Any] | None:
        """异步路径：同上（读文件走 backend 的异步实现，不在事件循环里碰 FS）。"""
        if not is_compact_memory_request(_messages_of(state)):
            return None
        content = await _aread(self._backend)
        return {COMPACTION_STATE_KEY: await self._aprepare(content, runtime)}

    # ---------------------------------------------------------- 提示词

    def wrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        """同步路径：按折叠状态调整提示词和工具表。"""
        return handler(self._adjust(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        """异步路径：同上。"""
        return await handler(self._adjust(request))

    # ---------------------------------------------------------- 写入

    # 写入**不在这里**——在工具函数里（见 `_build_compact_memory_tool` 的
    # 说明）：框架的 HITL 中断发生在工具执行之前，工具函数里的代码一定在
    # 用户批准之后；放在这里的 `wrap_tool_call` 里反而可能在批准之前就落盘。

    # ---------------------------------------------------------- 内部

    def _adjust(self, request: ModelRequest[RunContext]) -> ModelRequest[RunContext]:
        """按折叠状态改这次请求：追加说明，调整工具表。

        **工具只在用户触发时才对模型可见**：没发 `/compact-memory` 就把
        `compact_memory` 摘掉——整理记忆是**用户手动**的事，模型不该自作主张
        去改用户的长期记忆。
        """
        prepared = _compaction_of(request.state)
        if not prepared:
            return request.override(tools=_without_compact_tool(request.tools))
        status = prepared.get("status")
        if status == "ready":
            return request.override(system_message=_with_block(request, _prompt_for(prepared)))
        # 不用写（内容不多 / 失败）：把工具摘掉，模型看得见也就调不了
        return request.override(
            system_message=_with_block(request, _prompt_for(prepared)),
            tools=_without_compact_tool(request.tools),
        )

    def _prepare(self, content: str, runtime: Runtime[RunContext]) -> dict[str, Any]:
        """同步算折叠结果。"""
        plan = self._plan(content)
        if plan is None:
            return _skipped(content)
        summaries = self._summaries(plan, runtime)
        return _ready(content, plan, summaries)

    async def _aprepare(self, content: str, runtime: Runtime[RunContext]) -> dict[str, Any]:
        """异步算折叠结果。"""
        plan = self._plan(content)
        if plan is None:
            return _skipped(content)
        summaries = await self._asummaries(plan, runtime)
        return _ready(content, plan, summaries)

    def _plan(self, content: str) -> _FoldPlan | None:
        """算折叠计划；**不值得折**时返回 None。"""
        sections = parse_memory_sections(content)
        entries = sum(len(section.entries) for section in sections)
        if len(content) <= COMPACT_MAX_CHARS and entries <= COMPACT_MAX_ENTRIES:
            return None
        plan = plan_fold(sections)
        if plan.compactable < MIN_COMPACTABLE_ENTRIES:
            return None
        return plan

    def _summaries(self, plan: _FoldPlan, runtime: Runtime[RunContext]) -> dict[int, list[str]]:
        """同步摘要：按节来，某节失败不影响别的节。"""
        out: dict[int, list[str]] = {}
        for index, (_heading, _kept, compacted) in enumerate(plan.sections):
            if not compacted:
                continue
            try:
                out[index] = _parse_summary(self._invoke(compacted, runtime))
            except Exception as exc:  # noqa: BLE001 —— 摘要失败不该弄死整轮
                logger.warning("记忆折叠摘要失败（第 %s 节）：%s", index + 1, exc)
                out[index] = []
        return out

    async def _asummaries(self, plan: _FoldPlan, runtime: Runtime[RunContext]) -> dict[int, list[str]]:
        """异步摘要：同上。"""
        out: dict[int, list[str]] = {}
        for index, (_heading, _kept, compacted) in enumerate(plan.sections):
            if not compacted:
                continue
            try:
                out[index] = _parse_summary(await self._ainvoke(compacted, runtime))
            except Exception as exc:  # noqa: BLE001 —— 同上
                logger.warning("记忆折叠摘要失败（第 %s 节）：%s", index + 1, exc)
                out[index] = []
        return out

    def _invoke(self, entries: list[str], runtime: Runtime[RunContext]) -> str:
        """同步调模型写摘要。"""
        model = self._model(runtime)
        kwargs = _invoke_kwargs(model)
        prompt = _SUMMARY_PROMPT.format(entries="\n".join(entries))
        return model.invoke(prompt, **kwargs).text.strip()

    async def _ainvoke(self, entries: list[str], runtime: Runtime[RunContext]) -> str:
        """异步调模型写摘要。"""
        model = self._model(runtime)
        kwargs = _invoke_kwargs(model)
        prompt = _SUMMARY_PROMPT.format(entries="\n".join(entries))
        response = await model.ainvoke(prompt, **kwargs)
        return response.text.strip()

    def _model(self, runtime: Runtime[RunContext]) -> Any:
        """摘要用的模型：当前对话选中的那个。

        跟主 agent 用同一个模型——用户切了供应商，摘要就该跟着切。

        **关掉思考**：摘要是「把要紧的抄下来」的活，不需要推理；开着思考的话，
        MiniMax 那类不执行 `budget_tokens` 的端点会把输出额度全花在思考上，
        摘要本身被截断（见 `graph/compaction.py` 的同一处说明）。
        """
        model = resolve_runtime_model(runtime, self._default_model)
        if getattr(model, "thinking", None) is None:
            return model
        try:
            return model.model_copy(update={"thinking": None})
        except Exception:  # noqa: BLE001 —— 复制不了就照常用，只是多花点额度
            logger.warning("关不掉摘要模型的思考，摘要可能被截断")
            return model


# ---------------------------------------------------------------- 辅助


def _read(backend: Any) -> str:
    """读用户级记忆文件（同步）。读不到就是空串。"""
    result = backend.read(USER_MEMORY_SOURCE, limit=READ_LIMIT)
    if getattr(result, "error", None):
        return ""
    data = getattr(result, "file_data", None)
    if not isinstance(data, dict):
        return ""
    content = data.get("content")
    return content if isinstance(content, str) else ""


async def _aread(backend: Any) -> str:
    """读用户级记忆文件（异步）。"""
    result = await backend.aread(USER_MEMORY_SOURCE, limit=READ_LIMIT)
    if getattr(result, "error", None):
        return ""
    data = getattr(result, "file_data", None)
    if not isinstance(data, dict):
        return ""
    content = data.get("content")
    return content if isinstance(content, str) else ""


def _invoke_kwargs(model: Any) -> dict[str, Any]:
    """调摘要模型时带的参数。

    只给「认得 max_tokens 这个参数」的模型传——传错参数会让模型客户端直接
    报 TypeError（跟 `graph/compaction.py` 同一处考虑）。
    """
    if hasattr(model, "max_tokens"):
        return {"max_tokens": SUMMARY_MAX_TOKENS}
    return {}


def _skipped(content: str) -> dict[str, Any]:
    """「内容不多，不用折」的结果。"""
    sections = parse_memory_sections(content)
    entries = sum(len(section.entries) for section in sections)
    return {
        "status": "skipped",
        "original_chars": len(content),
        "original_entries": entries,
        "folded_chars": len(content),
        "folded_entries": entries,
        "compacted_entries": 0,
        "summary_entries": 0,
        "reason": (
            f"用户级记忆只有 {len(content)} 字 / {entries} 条，"
            "内容不多，不需要整理。"
        ),
    }


def _ready(
    content: str,
    plan: _FoldPlan,
    summaries: dict[int, list[str]],
) -> dict[str, Any]:
    """折叠结果算好了。"""
    folded = render_folded(plan, summaries)
    sections = parse_memory_sections(content)
    entries = sum(len(section.entries) for section in sections)
    summary_count = sum(len(items) for items in summaries.values())
    return {
        "status": "ready",
        "content": folded,
        "original_chars": len(content),
        "original_entries": entries,
        "folded_chars": len(folded),
        "folded_entries": entries - plan.compactable + summary_count,
        "compacted_entries": plan.compactable,
        "summary_entries": summary_count,
        "reason": "",
    }


def _prompt_for(prepared: dict[str, Any]) -> str:
    """给模型看的那段说明。"""
    status = prepared.get("status")
    if status == "ready":
        return (
            "## 整理长期记忆\n\n"
            "用户要求整理长期记忆。折叠结果已经算好了——调用 "
            "`compact_memory` 工具完成写入（工具会请用户确认，批准后才落盘）。\n\n"
            f"原来 {prepared.get('original_entries')} 条 / "
            f"{prepared.get('original_chars')} 字，"
            f"折叠后 {prepared.get('folded_entries')} 条 / "
            f"{prepared.get('folded_chars')} 字。"
        )
    if status == "skipped":
        return (
            "## 整理长期记忆\n\n"
            "用户要求整理长期记忆，但用户级记忆文件内容不多，**不需要整理**：\n\n"
            f"{prepared.get('reason')}\n\n"
            "直接告诉用户「记忆内容不多，暂时不需要整理」，不要调用任何工具。"
        )
    return (
        "## 整理长期记忆\n\n"
        "整理记忆失败了：\n\n"
        f"{prepared.get('reason')}\n\n"
        "把失败原因告诉用户，不要重试。"
    )


def _with_block(request: ModelRequest[Any], text: str) -> SystemMessage:
    """在系统提示词末尾追加一段说明。"""
    blocks = list(request.system_message.content_blocks) if request.system_message else []
    if blocks:
        text = f"\n\n{text}"
    blocks.append({"type": "text", "text": text})
    return SystemMessage(content_blocks=blocks)


def _without_compact_tool(tools: Any) -> list[Any]:
    """把 `compact_memory` 从工具表里摘掉。"""
    out: list[Any] = []
    for item in tools or []:
        if isinstance(item, dict):
            name = item.get("name")
        elif isinstance(item, BaseTool):
            name = item.name
        else:
            name = getattr(item, "name", None)
        if name == COMPACT_MEMORY_TOOL_NAME:
            continue
        out.append(item)
    return out


def _backup_path() -> Path:
    """备份文件的落点：`$SCODE_HOME/.memory-backups/AGENTS.md.<时间戳>`。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return user_memory_dir() / BACKUP_DIRNAME / f"{USER_MEMORY_FILENAME}.{stamp}"


def _backup() -> Path:
    """备份当前的用户级记忆文件（同步）。"""
    target = _backup_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(user_memory_path(), target)
    _prune_backups()
    return target


async def _abackup() -> Path:
    """备份当前的用户级记忆文件（异步）。FS 操作走线程。"""
    import asyncio

    return await asyncio.to_thread(_backup)


def _prune_backups(keep: int = KEEP_BACKUPS) -> None:
    """备份留最新的几份，多了的删掉。"""
    folder = user_memory_dir() / BACKUP_DIRNAME
    try:
        files = sorted(folder.glob(f"{USER_MEMORY_FILENAME}.*"), reverse=True)
    except OSError:
        return
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def build_memory_compaction_middleware(
    backend: Any,
    default_model: Any = None,
) -> MemoryCompactionMiddleware:
    """构造折叠中间件。

    `backend` 走主 backend（`/user-memory/` 路由指向 `~/.scode/`）。
    """
    return MemoryCompactionMiddleware(backend=backend, default_model=default_model)


def describe_compaction(state: Any) -> str:
    """HITL 卡片说明：折叠前后对比 + 折叠后的全文。

    跟 `graph/permissions.py` 里别的说明函数一个路子，但**折叠结果在图状态里**
    （`COMPACTION_STATE_KEY`），所以说明函数从 state 取，不用自己重算一遍。
    """
    prepared = _compaction_of(state)
    if not prepared:
        return "整理长期记忆：折叠结果不在状态里（可能不是通过 `/compact-memory` 触发的）。"

    parts = [
        "这条命令会**重写 agent 的用户级长期记忆**（`~/.scode/AGENTS.md`）——"
        "把较早的条目合并成摘要，最近的保留原文。",
        "",
        f"原来：{prepared.get('original_entries')} 条 / "
        f"{prepared.get('original_chars')} 字",
        f"折叠后：{prepared.get('folded_entries')} 条 / "
        f"{prepared.get('folded_chars')} 字"
        f"（{prepared.get('compacted_entries')} 条被合并成 "
        f"{prepared.get('summary_entries')} 条摘要）",
        "",
        "**折叠是机器改记忆**，摘要可能失真。原文件会先备份，批准之后才能看到"
        "折叠结果——不满意可以在备份里找回。",
    ]

    content = prepared.get("content")
    if isinstance(content, str) and content.strip():
        preview = content if len(content) <= 1200 else content[:1200] + "…"
        parts.extend(["", "折叠后的内容：", preview])
    return "\n".join(parts)
