"""向用户提问（`ask_user` 工具 + 中断）。

agent 遇到「必须由用户拍板」的地方时调用 `ask_user` 把问题抛给用户：图挂起，
前端弹卡片，用户回答后 `command.resume` 把答案送回来，图从挂起点继续跑。

## 为什么在 `after_model` 里挂起，而不是在工具里

框架自己的 HITL（`HumanInTheLoopMiddleware`）把中断放在 `after_model`：
模型这一轮的工具调用**一个都还没执行**。恢复时只有那个节点重跑，工具不会
被跑第二遍。

如果把中断放进工具体里（工具执行到一半才抛 `GraphInterrupt`），同一轮里跟
`ask_user` 并排的其它工具**已经跑掉了**；恢复时工具节点整体重跑，那些工具
会被执行第二次——`execute` 会真的在本机再跑一遍命令。所以这里走 `after_model`。

工具本身仍然注册（见下面「工具为什么仍然注册」）：正常路径下它不会被执行
（框架的路由会跳过已经有结果的调用），但它必须是个真工具——模型要能看见
它的 schema 并发起调用。它也是这条路径的兜底：万一 `after_model` 没处理掉
这次调用，工具会自己挂起，载荷形状跟中间件那条完全一致。

## 摘掉 tool call 会让循环直接结束

框架的路由（`langchain/agents/factory.py`）挑「待执行的工具调用」时会**排除
已经有 ToolMessage 的调用**。所以这里**保留** AIMessage 里的 `ask_user` 调用，
只追加一条带答案的 ToolMessage：

- `ask_user` 不会被执行第二次（它已经有结果了）
- AIMessage 里还留着 tool_calls → 路由不会结束循环，会跳回模型节点，
  **模型带着用户的答案继续干活**

摘掉反而会让循环当场结束：模型问完就再也不会被调用，答案躺在工具结果里
没人看。

## 工具为什么仍然注册

`ask_user` 作为**中间件的工具**注册（不是 `create_deep_agent(tools=)`）：
deepagents 的 `_tools` 只来自 `tools=` 参数，所以 **isolated 子 agent** 不会
继承到它。

问用户是主 agent 的活：子 agent 的会话过程走的是另一条通道
（`graph/subagent_trace.py` 的状态回传），在那条通道上挂起没有对应的
回传路径。

**例外：`mode="fork"` 的子 agent 会继承父级的全部 middleware**（AGENTS.md
第 13 条）——它会拿到这个工具，也会**在子图里**挂起，而子图的中断没有回到
主 agent 的路径。目前 fork 子 agent 在 `conf/subagents.toml` 里是注释掉的，
启用前得先把这条解决掉。

## 中断载荷与恢复载荷

中断（前端从 `__interrupt__` 里读）：

    {"type": "ask_user", "questions": [{"id", "question", "kind", "options", "required"}]}

恢复（前端从 `command.resume` 发）：

    {"type": "ask_user", "answers": {"q1": "文本" 或 ["选项A", "选项B"]}}

`id` 由后端按顺序生成（`q1`、`q2`……），不是模型给的——模型没有稳定的
标识可用，而恢复时 `after_model` 会重跑、必须算出同一套 id，所以生成规则
必须只依赖遍历顺序。

**一轮里可能有多个 `ask_user` 调用**（模型并行发工具调用）：它们各自的题目
先各自归一（各自从 `q1` 开始），**合并之后再统一重排**——直接接起来会撞 id
（两个 `q1`），而前端是按 id 存答案的，撞了就有一道题的答案被覆盖掉。

细节见 `docs/backend/backend.md` §3.21。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain.tools import InjectedToolCallId
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from stupid_code.graph.run_context import RunContext

ASK_USER_TOOL_NAME = "ask_user"
"""工具名。模型用它提问，后端按它认出「这一轮要问用户」。"""

ASK_USER_INTERRUPT_TYPE = "ask_user"
"""中断载荷的 `type` 字段。

前端靠它把「问用户」和 HITL 的「审批工具调用」区分开：两者都是
`__interrupt__` 事件，但载荷形状完全不同，恢复时发的 `command.resume`
也不一样（见 `web/src/api/run.ts`）。
"""

QUESTION_KINDS = ("text", "single", "multiple")
"""问题的回答方式：`text` 自由文本、`single` 单选、`multiple` 多选。"""

_FALSEY_STRINGS = frozenset({"false", "0", "no", "off", "n"})
"""模型把布尔值写成字符串时的「假」值。"""


def _normalize_required(value: Any) -> bool:
    """把 `required` 归一成布尔值。

    模型偶尔把布尔值写成字符串（`"false"` / `"0"`）。直接 `bool(value)` 会把
    `"false"` 当成 True——本该选填的题变成必答，用户答不了就点不了「提交回答」。
    """
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in _FALSEY_STRINGS
    return bool(value)


def assign_ids(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按当前顺序重新编号（`q1`、`q2`……），就地改并返回原列表。

    **必须在合并之后调用**：每个 `ask_user` 调用各自归一时都从 `q1` 开始，
    直接把几份接起来会撞 id（两个 `q1`）——前端按 id 存答案，撞了就有一道题
    的答案被后写的那份覆盖掉，而且全程不报错。

    编号只依赖遍历顺序：恢复时 `after_model` 会重跑一遍，两次必须算出同一套 id。
    """
    for index, question in enumerate(questions, start=1):
        question["id"] = f"q{index}"
    return questions

_ASK_USER_PROMPT = """## 需要用户拍板时

有些事情你自己定不了，必须问用户。用 ask_user 工具问，把问题一次问完：

- 需求有几种说得通的理解，选错方向整轮工作都白做
- 缺关键信息：改哪个文件、要改哪一段、要不要覆盖已有内容
- 几个方案代价差很多（改公共 API vs 只改内部实现）

怎么问：

- 每个问题写清楚背景，能给选项就给选项（kind 用 "single" 或 "multiple"，
  候选项写进 options），用户点选比让他打字快得多
- 一次把要问的问完，别挤牙膏——每问一次都要等用户回一次

不要问这些：

- 「要不要我继续」「可以了吗」——那不是需要决策的地方
- 能自己查出来的事（文件路径、函数签名、依赖版本）"""


class AskUserQuestion(BaseModel):
    """要问用户的一个问题。"""

    question: str = Field(description="问题正文。写清楚背景，别让用户猜你在问什么。")
    kind: Literal["text", "single", "multiple"] = Field(
        default="text",
        description='回答方式："text"=自由文本，"single"=单选，"multiple"=多选。',
    )
    options: list[str] = Field(
        default_factory=list,
        description="候选项。kind 为 single/multiple 时必填，text 时忽略。",
    )
    required: bool = Field(default=True, description="用户是否必须回答。")


class AskUserArgs(BaseModel):
    """`ask_user` 的参数。"""

    questions: list[AskUserQuestion] = Field(
        description="要问用户的问题。一次问完，别挤牙膏。",
    )


def normalize_questions(raw: Any) -> list[dict[str, Any]]:
    """把模型给的问题列表归一成后端的形状。

    容错的地方都是模型真的会犯的错：空问题、没给选项的单选、不知道的
    kind、required 写成字符串。**不因为格式问题让整轮 run 挂掉**——问不出
    问题就让模型重发，而不是把 run 打断。

    归一后的每一项：

    ```python
    {"id": "q1", "question": "...", "kind": "...", "options": [...], "required": True}
    ```

    `id` 按遍历顺序生成（`q1`、`q2`……），见 `assign_ids()` 的说明——**生成规则
    只能依赖顺序**：恢复时 `after_model` 会重跑一遍，两次算出来的 id 必须一致，
    否则前端回传的答案对不上题。
    """
    if not isinstance(raw, list):
        return []

    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, AskUserQuestion):
            data = item.model_dump()
        elif isinstance(item, dict):
            data = dict(item)
        else:
            continue

        text = str(data.get("question") or "").strip()
        if not text:
            continue

        kind = data.get("kind")
        if kind not in QUESTION_KINDS:
            kind = "text"

        options = [str(o).strip() for o in (data.get("options") or []) if str(o).strip()]
        if kind in ("single", "multiple") and not options:
            # 没给候选项的单选/多选没法作答，降级成自由文本
            kind = "text"

        out.append(
            {
                "id": "",  # 下面统一编号
                "question": text,
                "kind": kind,
                "options": options,
                "required": _normalize_required(data.get("required")),
            }
        )
    return assign_ids(out)


def questions_from_args(args: Any) -> list[dict[str, Any]]:
    """从工具调用的 `args` 里取出归一后的问题列表。"""
    if not isinstance(args, dict):
        return []
    return normalize_questions(args.get("questions"))


def build_payload(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """中断载荷。前端按这个形状渲染卡片。"""
    return {"type": ASK_USER_INTERRUPT_TYPE, "questions": questions}


def parse_answers(resume: Any, questions: list[dict[str, Any]]) -> dict[str, Any]:
    """从恢复载荷里取出答案。

    约定载荷是 `{"type": "ask_user", "answers": {"q1": ...}}`。
    **没有 `answers` 键时整个 dict 当答案表**——这样前端发来的形状对不上
    （比如误发了 HITL 的 `decisions`）时，表现为「用户没回答」而不是抛异常
    把整轮 run 打断。
    """
    raw: Any = resume
    if isinstance(resume, dict):
        inner = resume.get("answers")
        if isinstance(inner, dict):
            raw = inner

    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out

    for question in questions:
        value = raw.get(question["id"])
        if value is None:
            continue
        if isinstance(value, list):
            items = [str(v).strip() for v in value if str(v).strip()]
            if items:
                out[question["id"]] = items
        else:
            text = str(value).strip()
            if text:
                out[question["id"]] = text
    return out


def format_answers(questions: list[dict[str, Any]], answers: dict[str, Any]) -> str:
    """把答案整理成给模型看的文本（作为工具结果）。"""
    answered = [q for q in questions if q["id"] in answers]
    if not answered:
        return "用户没有回答这些问题。"

    lines = ["用户的回答：", ""]
    for question in questions:
        value = answers.get(question["id"])
        if value is None:
            text = "（用户没有回答）"
        elif isinstance(value, list):
            text = "、".join(value)
        else:
            text = str(value)
        lines.append(f"- {question['question']} → {text}")
    return "\n".join(lines)


@tool(args_schema=AskUserArgs)
def ask_user(
    questions: list[AskUserQuestion],
    tool_call_id: Annotated[str, InjectedToolCallId],
) -> Command[Any] | ToolMessage:
    """问用户问题，等回答。

    一次把要问的问完：每个问题写清楚背景，能给选项就给选项（kind 用
    "single" 或 "multiple"，候选项写进 options）。

    什么时候问：需求有几种说得通的理解、缺关键信息、几个方案代价差很多。
    什么时候不问：能自己查出来的事，或者「要不要继续」这种不需要决策的确认。
    """
    parsed = normalize_questions(questions)
    if not parsed:
        # 一个有效问题都没有 → 报错给模型，让它重发。
        #
        # **必须带 status="error"**：模型看到的是「失败」才会换问法；看到
        # 「成功」会当成调用没问题，接着用同样的空参数再调一次。
        #
        # 这条消息由工具产出（不是中间件），就是为了让 RepeatedCallMiddleware
        # 的 wrap_tool_call 数到连续的失败——它只数 status="error" 的消息，
        # 第三次同样的空调用会被它拦下，模型被迫换思路，不至于无限重试。
        return ToolMessage(
            content="ask_user 没有收到有效问题，请重新调用并至少给出一个问题。",
            tool_call_id=tool_call_id,
            name=ASK_USER_TOOL_NAME,
            status="error",
        )

    resume = interrupt(build_payload(parsed))
    answers = parse_answers(resume, parsed)
    return Command(
        update={
            "messages": [
                ToolMessage(
                    content=format_answers(parsed, answers),
                    tool_call_id=tool_call_id,
                    name=ASK_USER_TOOL_NAME,
                )
            ]
        }
    )


class AskUserMiddleware(AgentMiddleware[AgentState[Any], RunContext, Any]):
    """给 agent 一个「问用户」的能力。

    挂在 `after_model` 上：模型这一轮调了 `ask_user`，图就在这里挂起，
    前端把问题发给用户；用户回答后节点重跑，把答案作为工具结果回填，
    这一轮剩下的工具调用照常执行。

    **顺序要求**：这个中间件要排在记忆中间件**前面**——它往系统提示词里
    追加一段说明，排在后面就会把记忆块挤到最后一块之外，而记忆块的位置
    是 prompt-caching 断点落的地方（见 AGENTS.md 第 9、21 条）。
    """

    tools = [ask_user]
    """把工具挂给主 agent。

    经由中间件注册（而不是 `create_deep_agent(tools=)`）意味着 deepagents
    的 `_tools` 里没有它，**子 agent 不会继承**——问用户是主 agent 的活。
    """

    def after_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[RunContext],
    ) -> dict[str, Any] | None:
        """同步路径：认出这一轮的 `ask_user` 调用，挂起等用户回答。"""
        return self._handle(state)

    async def aafter_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[RunContext],
    ) -> dict[str, Any] | None:
        """异步路径：同上（这里不碰文件系统，没有 blockbuster 风险）。"""
        return self._handle(state)

    def _handle(self, state: AgentState[Any]) -> dict[str, Any] | None:
        """挂起 → 收答案 → 把答案写回消息历史。

        没有 `ask_user` 调用就返回 None（这一轮跟本中间件无关）。
        """
        messages = state.get("messages") if isinstance(state, dict) else None
        if not messages:
            return None

        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last_ai is None or not last_ai.tool_calls:
            return None

        ask_calls = [c for c in last_ai.tool_calls if c.get("name") == ASK_USER_TOOL_NAME]
        if not ask_calls:
            return None

        # 多个 ask_user 调用的问题合并成一次提问——用户一次答完，
        # 但每个工具调用仍要各自有一条 ToolMessage（LangGraph 要求每个
        # tool_call 都有对应的结果）。
        per_call: list[tuple[dict[str, Any], int, int]] = []
        questions: list[dict[str, Any]] = []
        for call in ask_calls:
            parsed = questions_from_args(call.get("args"))
            per_call.append((call, len(questions), len(parsed)))
            questions.extend(parsed)

        # **跨调用重排 id**：每个调用各自归一时都从 q1 开始，直接接起来会撞 id
        # （两个 q1）——前端按 id 存答案，撞了就有一道题的答案被后写的那份
        # 覆盖掉，而且全程不报错。
        questions = assign_ids(questions)

        if not questions:
            # 一个有效问题都没有 → **不在这里拦**，让工具自己去执行并报错。
            #
            # 为什么不自己回一条错误消息：那样模型看到的是「成功」的结果，会
            # 用同样的空参数再调一次、再一次……实测能无限重试下去（13 次不停），
            # 全程没有卡片、用户什么也看不到，只烧 token。
            #
            # 交给工具走，错误消息带 status="error"，RepeatedCallMiddleware 的
            # wrap_tool_call 就能数到连续的失败——第三次同样的空调用会被拦下，
            # 模型被迫换思路。
            return None

        # 首次调用在这里抛 GraphInterrupt，图挂起；恢复时同一个节点重跑，
        # 这次 `interrupt()` 直接返回用户给的答案。
        resume = interrupt(build_payload(questions))
        answers = parse_answers(resume, questions)

        # **保留** AIMessage 里的 ask_user 调用，不摘掉。
        #
        # 框架的路由（langchain/agents/factory.py）挑「待执行工具调用」时会
        # 排除**已经有 ToolMessage 的调用**，所以 ask_user 不会被执行第二次；
        # 而 AIMessage 里还留着 tool_calls，路由就不会在这里结束循环——
        # 它会跳回模型节点，模型带着用户的答案继续干活。
        #
        # 摘掉反而会让循环直接结束：模型问完就再也不会被调用，答案躺在
        # 工具结果里没人看。
        tool_messages = [
            ToolMessage(
                content=format_answers(questions[start : start + count], answers),
                tool_call_id=call["id"],
                name=ASK_USER_TOOL_NAME,
            )
            for call, start, count in per_call
        ]
        return {"messages": tool_messages}

    def wrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        """同步路径：往系统提示词里追加「什么时候该问用户」的说明。"""
        return handler(request.override(system_message=self._with_prompt(request)))

    async def awrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        """异步路径：同上。"""
        return await handler(request.override(system_message=self._with_prompt(request)))

    def _with_prompt(self, request: ModelRequest[RunContext]) -> SystemMessage:
        """在系统提示词末尾追加提问说明。"""
        blocks = list(request.system_message.content_blocks) if request.system_message else []
        text = _ASK_USER_PROMPT
        if blocks:
            text = f"\n\n{text}"
        blocks.append({"type": "text", "text": text})
        return SystemMessage(content_blocks=blocks)
