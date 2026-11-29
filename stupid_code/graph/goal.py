"""目标与验收标准：把「什么算做完」送进主 agent 的上下文。

`deepagents` 的 `RubricMiddleware`（beta API）负责**打分**——agent 要收尾时，由一个
独立的 grader 子 agent 按 rubric 逐条验收，不通过就打回返工。但框架那份**只把
rubric 喂给 grader**，主 agent 在干活的时候**看不到验收标准**。

这中间件补的就是这一段：**主 agent 干活时就知道要满足什么**。

## 为什么不改框架

框架的 `RubricMiddleware` 只有 `before_agent` / `after_agent` 两个钩子——一个重置
簿记，一个评审加跳转，**都不碰提示词**。所以「把 rubric 送进主 agent 上下文」
这件事框架根本没提供入口，只能自己写一个中间件。

两者是互补的，不是重复：

| | 本中间件 | 框架的 `RubricMiddleware` |
|---|---|---|
| 干什么 | 让 agent **知道**要满足什么 | 判断**满不满足** |
| 在哪生效 | 主 agent 的系统提示词 | 独立的 grader 子 agent |
| 缺了会怎样 | agent 瞎干，最后被 grader 打回 | 没人打分 |

## rubric 从哪读

`state["rubric"]`——框架的**公开 state key**（`RubricState.rubric`），按 thread 粘滞。
**唯一的写者是 `/goal` 流程**：`graph/goal_flow.py` 的审阅节点在用户定稿后写进这个键。
前端不随 run 送这个键。

本中间件**只读不写**：写 rubric 是 `graph/goal_flow.py` 的活，这里只负责**读出来
送进上下文**。

**读得到是实测过的**：带 `RubricMiddleware` 的图里，另一个中间件在
`wrap_model_call` 里能通过 `request.state["rubric"]` 读到完整文本。

## 位置

必须排在**记忆中间件前面**——跟任务清单中间件同一个理由：它靠 `wrap_model_call`
往系统提示词追加一块，放记忆后面就落到 prompt-caching 断点之外，每轮不进缓存。

细节见 AGENTS.md 第 26 条、`docs/backend/backend.md` §3.24。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal, NotRequired, TypedDict, cast

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import SystemMessage
from langgraph.runtime import Runtime

from stupid_code.graph.run_context import RunContext

logger = logging.getLogger(__name__)

RUBRIC_STATE_KEY = "rubric"
"""框架 `RubricState` 里那个公开 state key 的名字。

从框架那边问出来的事实：它就是框架那个 grader 中间件读的键。**不要写死成
别的**——写的人和读的人必须是同一个字符串。
"""

GOAL_DRAFT_KEY = "scode_goal_draft"
"""图状态里放「goal 流程起草结果」的键。

**公开键**（不是 `PrivateStateAttr`）：打回重写时要用它当底稿，前端也能从
`/threads/{id}/state` 看起草成了什么样。键名跟 `scode_subagent_sessions`
一个路子——`scode_` 前缀是本项目自定义 state 通道的约定。
"""

GOAL_REVIEWED_KEY = "scode_goal_reviewed"
"""图状态里放「这次 goal 已经审阅过」的标记。

用来防止同一个任务里**重复走一遍审阅**：审阅通过后这个键为真，后面的
before_agent 节点就不再挂起（哪怕用户后来把 rubric 清了、哪怕又发了一条
`/goal` 一样的文字）。
"""

GOAL_ROUNDS_KEY = "scode_goal_rounds"
"""图状态里放「已经打回重写了几轮」。"""


class GoalDraft(TypedDict):
    """起草出来的验收标准（还没定稿）。

    侦察 agent 的结构化输出就是 `objective` + `criteria` 两个字段；写进
    图状态时后端再补上 `goal`（用户原话里的目标）。
    """

    objective: str
    """把用户目标说清楚的一句话（补上了侦察到的上下文）。"""

    criteria: list[str]
    """验收标准列表，每条一个能单独核验的可观察结果。"""

    goal: NotRequired[str]
    """用户原话里的目标（`/goal` 后面那截）。

    只有**写进图状态**那份有——侦察 agent 的原始返回里没有，是后端
    在写状态时补的。
    """


class GoalReviewDecision(TypedDict):
    """用户对审阅卡片的回答。"""

    action: Literal["accept", "edit", "reject"]
    """接受 / 改过 / 打回重写。"""

    criteria: NotRequired[list[str]]
    """用户点头的那几条标准（接受和修改时才有）。"""

    feedback: NotRequired[str]
    """打回时给的反馈（只有打回时才有）。"""


class GoalReviewPayload(TypedDict):
    """审阅卡片的中断载荷——发给前端的那份。"""

    type: str
    """固定是 `GOAL_REVIEW_TYPE`；前端靠它跟另外两种中断区分。"""

    goal: str
    """用户原始目标。"""

    objective: str
    """侦察 agent 整理过的目标。"""

    criteria: list[str]
    """起草出来的验收标准。"""

    round: int
    """第几轮审阅（1 = 第一版草稿）。"""

    max_rounds: int
    """最多允许打回几轮。"""

    feedback: str
    """上一轮打回时用户给的反馈（第一轮是空串）。"""


class GoalContextState(AgentState):
    """主 agent 的图状态里，`/goal` 流程要读的那几个键。

    **只作类型标注用，不注册成 `state_schema`**：
    - `rubric` 由框架的 `RubricMiddleware` 声明（它的 `RubricState`），
    - `scode_goal_draft` 由 `graph/goal_flow.py` 的 `GoalFlowState` 声明。

    这里只是把「这两个键存在」写进类型里，省得读代码时满屏 `Any`。
    """

    rubric: NotRequired[str]
    scode_goal_draft: NotRequired[GoalDraft]

GOAL_SYSTEM_PROMPT = """## 验收标准

用户给这次任务定了验收标准。下面每一条都是**交付前必须满足的条件**——不是建议，
是判据。独立评审会按这些逐条核验，不过就返工。

{criteria}

**干活的时候按这些标准来**：
- 动手前先看一眼这些标准，想清楚「做到什么程度算完」。
- 标准里没写的事**别自作主张加进去**——文档、顺手重构、穷举检查都算扩散。
- 拿不准某条算不算满足时，**按「没满足」处理**，把证据补上再说。
- 全部标准都满足了，再给用户交付。
"""
"""注入主 agent 系统提示词的那块。中文，跟项目其它提示词一致。

`{criteria}` 是格式槽位，填的是用户写的验收标准原文。

**为什么是「判据」而不是「建议」**：后面有一个独立模型按同样的标准打分。提示词
里说「建议」，实际执行时按「判据」打分——两边口径不一致，agent 会觉得被冤枉。
"""

GOAL_OBJECTIVE_PROMPT = """## 任务目标

{objective}

这是这次任务要达成的目标（起草验收标准时整理出来的版本，补上了上下文）。
**按它干活**——它比用户原话更具体。
"""
"""注入主 agent 系统提示词的目标块。

只有 `/goal` 流程才有（`state["scode_goal_draft"]["objective"]`）：侦察 agent
起草时把用户的含糊目标补成了「哪个模块、改完应该是什么行为」，主 agent 干活时
直接看这句比看原话准。

手写验收标准的用法没有这一块（没有目标，只有一条条标准）。
"""


class GoalContextMiddleware(AgentMiddleware[GoalContextState, RunContext, Any]):
    """把目标与验收标准注入主 agent 的系统提示词。

    三个泛型参数：`state` 是主 agent 的图状态、`context` 是 run 的任务参数
    （`RunContext`）、`response` 用 `Any`——主 agent 没有结构化输出。

    **只在有内容时注入**：既没有目标也没有 rubric 的 run，这个中间件等于不存在
    ——不追加任何提示词块，不改请求。这是绝大多数 run 的情况。

    **只读不写**：不改图状态、不改消息历史。它只是让主 agent 在**每次模型调用前**
    多看到一块提示词。
    """

    name = "GoalContextMiddleware"

    def __init__(self) -> None:
        super().__init__()

    def wrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        """同步路径：把目标与验收标准拼进系统提示词。"""
        return handler(self._with_criteria(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        """异步路径：同上。"""
        return await handler(self._with_criteria(request))

    def _with_criteria(self, request: ModelRequest[RunContext]) -> ModelRequest[RunContext]:
        """有目标或标准就往系统提示词里追加一块，没有就原样返回请求。"""
        objective = _objective_of(request.state)
        criteria = _criteria_of(request.state)
        if not objective and not criteria:
            return request

        block = ""
        if objective:
            block += GOAL_OBJECTIVE_PROMPT.format(objective=objective)
        if criteria:
            block += GOAL_SYSTEM_PROMPT.format(criteria=criteria)

        system_message = request.system_message
        if system_message is None:
            new_system: SystemMessage = SystemMessage(content=block)
        else:
            # 跟框架的 MemoryMiddleware 一样：保留已有的 content_blocks，
            # 在后面追加一块文本。不重写整个系统提示词——那会打掉别的中间件
            # （记忆、任务清单、技能）已经追加的块。
            blocks = list(system_message.content_blocks)
            text = f"\n\n{block}" if blocks else block
            blocks.append({"type": "text", "text": text})
            new_system = SystemMessage(content_blocks=blocks)

        return request.override(system_message=new_system)


def _criteria_of(state: GoalContextState) -> str:
    """从图状态里读验收标准原文。

    读不到（没设标准 / 状态不是 mapping）就返回空串——调用方据此跳过注入。
    """
    if not hasattr(state, "get"):
        return ""
    raw = state.get(RUBRIC_STATE_KEY)
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _objective_of(state: GoalContextState) -> str:
    """从图状态里读目标正文（`/goal` 流程起草时整理的那句）。"""
    if not hasattr(state, "get"):
        return ""
    draft = state.get(GOAL_DRAFT_KEY)
    if not isinstance(draft, dict):
        return ""
    objective = draft.get("objective")
    if not isinstance(objective, str):
        return ""
    return objective.strip()


def build_goal_middleware() -> GoalContextMiddleware:
    """构造目标上下文中间件。"""
    return GoalContextMiddleware()


# ------------------------------------------------------------- /goal 流程

GOAL_COMMAND = "/goal"
"""/goal 命令的字面量。

跟 `graph/compaction.py` 的 `COMPACTION_COMMAND` 一个路子：**前端把它当普通
消息发出去，后端认出命令就执行对应动作**，所以加命令不需要新接口。

两边的字面量必须一致，改一边记得改另一边（前端在 `web/src/lib/commands.ts`）。
"""

GOAL_REVIEW_TYPE = "goal_review"
"""中断载荷的 `type` 字段。

前端靠它把「验收标准审阅」和另外两种中断区分开——三者都走 `__interrupt__`，
但载荷形状和恢复载荷都不同：

- HITL 审批：`{"action_requests": [...], "review_configs": [...]}`
- ask_user 提问：`{"type": "ask_user", "questions": [...]}`
- goal 审阅：`{"type": "goal_review", "goal", "objective", "criteria", ...}`
"""

MAX_REDRAFT_ROUNDS = 3
"""最多允许打回重写几轮。

打回是用户主动点的，但不能没有上限：用户连点十几次「打回」是可能的，
每一轮都要重新起草（一次模型调用 + 几次读文件）。

用尽之后**不再定稿**：用户已经明确否掉这版标准，硬按其中一版往下走等于
替他做决定。这轮就按「没有验收标准」继续干活，用户可以自己在界面上补。
"""


def parse_goal_command(text: str) -> str | None:
    """从一条消息里解析 `/goal <目标>`。

    不是 goal 命令就返回 None；`/goal` 后面没跟目标时返回**空串**（调用方
    据此判定「这条命令没有内容」，按普通消息处理——起草 agent 没法凭空
    猜出目标该是什么）。
    """
    stripped = text.strip()
    if not stripped.startswith(GOAL_COMMAND):
        return None
    # `/goalger` 不该被当成 goal 命令
    rest = stripped[len(GOAL_COMMAND):]
    if rest and not rest[0].isspace():
        return None
    return rest.strip()


def build_goal_review_payload(
    goal: str,
    objective: str,
    criteria: list[str],
    *,
    round_index: int = 1,
    max_rounds: int = MAX_REDRAFT_ROUNDS,
    feedback: str = "",
) -> GoalReviewPayload:
    """构造起草完的审阅载荷（给 `interrupt()` 用）。

    前端从 `__interrupt__` 里读这个载荷，渲染成一张卡片：可以接受、可以改、
    也可以打回重写。
    """
    return {
        "type": GOAL_REVIEW_TYPE,
        "goal": goal,
        "objective": objective,
        "criteria": list(criteria),
        # 第几轮审阅（1 = 第一版草稿）。前端拿它显示轮次、并在最后一轮
        # 禁用「打回重写」——后端有同样的上限，两边一致才不会撞车。
        "round": round_index,
        "max_rounds": max_rounds,
        # 上一轮打回时用户给的反馈（第一版没有）。
        "feedback": feedback,
    }


def parse_goal_review(resume: object) -> GoalReviewDecision:
    """解析用户对审阅卡片的回答。

    三种回答：

    - `{"action": "accept", "criteria": [...]}` —— 接受。**带 criteria 是为了
      精确**：用户看到的就是这几条，回传哪几条就定哪几条（打回重写那几轮
      里，后端重新起草的版本可能跟用户看到的那版有出入，回传的才是用户
      真正点头的那版）。
    - `{"action": "edit", "criteria": [...]}` —— 改了，用改后的
    - `{"action": "reject", "feedback": "..."}` —— 打回，带反馈重新起草

    `resume` 是**客户端回传的东西**，形状不受控（可能整个不是 dict），所以
    参数类型是 `object`——下面逐层检查。
    """
    raw = resume
    if isinstance(raw, dict) and isinstance(raw.get("value"), dict):
        raw = raw["value"]
    if not isinstance(raw, dict):
        return {"action": "accept"}

    action = raw.get("action")
    if action not in ("accept", "edit", "reject"):
        # 认不出来就当接受——宁可往下走，也别让图卡在这里
        return {"action": "accept"}

    result: GoalReviewDecision = {"action": cast('GoalReviewDecision["action"]', action)}
    criteria = raw.get("criteria")
    if isinstance(criteria, list):
        cleaned = [str(c).strip() for c in criteria if str(c).strip()]
        if cleaned:
            result["criteria"] = cleaned
    if action == "reject":
        feedback = raw.get("feedback")
        result["feedback"] = feedback.strip() if isinstance(feedback, str) else ""
    return result
