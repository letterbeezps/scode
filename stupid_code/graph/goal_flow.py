"""`/goal` 流程：一句目标 → 起草验收标准 → 人工审阅 → 照标准干活 → grader 打分返工。

四段式（跟 dcode 的 `/goal` 对齐）：

```
/goal <目标>
 │
 ├─ ① 起草：只读侦察 agent（只读仓库，不许动手实现）
 │      产出 { objective, criteria }，写进图状态
 │
 ├─ ② 审阅：图挂起，前端弹卡片——接受 / 改 / 打回重写
 │      通过后写 rubric（框架的公开 state key）
 │
 ├─ ③ 执行：主 agent 带着目标 + 验收标准干活
 │      （验收标准经 GoalContextMiddleware 进主 agent 的上下文）
 │
 └─ ④ 打分：框架的 RubricMiddleware 按标准逐条验收，不通过打回返工
```

①② 是本模块的职责；③④ 是框架提供的（框架的 rubric 机制本来就在，只是
**只喂给 grader**——主 agent 看不到标准这件事由 `GoalContextMiddleware`
补上，见 `graph/goal.py`）。

## 为什么拆成两个中间件

起草和审阅必须是**两个图节点**，中间隔着一次状态落盘。

框架里每个中间件的 `before_agent` 都是**独立的图节点**
（`langchain/agents/factory.py` 里 `f"{m.name}.before_agent"`），前一个节点的
返回值会先写进图状态，后一个节点才拿得到。于是：

- 起草节点把草稿写进状态 → 审阅节点读得到 → 审阅节点挂起时，草稿已经落在
  checkpoint 里，**恢复时不用重新起草**。

合成一个节点的话，挂起时那个节点的返回值根本没写进状态（`interrupt()` 直接抛
异常，节点没有返回值），恢复时节点从头重跑，只能重新起草一遍——用户审的是
第一版，最后定稿的却是第二版。

## 审阅节点里的 interrupt 循环

一个节点里可以调多次 `interrupt()`，框架按调用顺序匹配恢复值。这里用它实现
「打回重写」：

```python
while True:
    answer = interrupt(payload)      # 第 1 次：把草稿给用户看
    if 不是打回: break
    draft = 重新起草(反馈)
    # 循环回上面：第 2 次 interrupt 把新草稿给用户看
```

恢复时节点从头重跑，循环会把上一次的恢复值**按顺序回放**：第一次
`interrupt()` 拿到上次的「打回」，重新起草，第二次 `interrupt()` 拿到这次的
「接受」。所以一轮打回只多花一次起草。

（这套语义在真实图上实测过：见 `docs/backend/backend.md` §3.25。）

细节见 AGENTS.md 的硬约束、`docs/backend/backend.md` §3.25。
"""

from __future__ import annotations

import logging
from typing import Any, NotRequired

from langchain.agents.middleware.types import AgentMiddleware, AgentState
from langgraph.types import interrupt

from stupid_code.graph.goal import (
    GOAL_DRAFT_KEY,
    GOAL_REVIEWED_KEY,
    GOAL_ROUNDS_KEY,
    MAX_REDRAFT_ROUNDS,
    build_goal_review_payload,
    parse_goal_command,
    parse_goal_review,
)
from stupid_code.graph.goal_scout import build_scout_agent
from stupid_code.graph.model_switch import resolve_runtime_model

logger = logging.getLogger(__name__)

REDRAFT_CACHE_SIZE = 8
"""重新起草的缓存条数上限。

缓存是给「恢复时重放」用的：同一个反馈只会起草一次。留几条是为了同一
任务里连续几轮打回都能命中；再多就没意义了（每一轮都是新反馈）。
"""


class GoalFlowState(AgentState):
    """图状态：goal 流程自己的簿记。

    字段是**普通字段**（不是 `PrivateStateAttr`）：前端要能从
    `/threads/{id}/state` 读到 `scode_goal_draft`，看得见起草成了什么样。
    """

    scode_goal_draft: NotRequired[dict[str, Any]]
    scode_goal_reviewed: NotRequired[bool]
    scode_goal_rounds: NotRequired[int]


class GoalDraftMiddleware(AgentMiddleware):
    """第 ① 段：认出 `/goal` 命令，让只读侦察 agent 起草验收标准。

    **只在最近一条用户消息是 `/goal ...` 时介入**。普通消息这个中间件等于
    不存在——`before_agent` 直接返回 None，不改状态、不调模型。

    **位置**：必须排在 `GoalReviewMiddleware` 前面（同一批自定义中间件里按
    列表顺序串成链），也必须排在框架的 `RubricMiddleware` 前面——审阅节点
    写完 rubric 之后，框架那个中间件的 `before_agent` 才跑，它要看到新的
    rubric 才会重置评分簿记。
    """

    name = "GoalDraftMiddleware"
    state_schema = GoalFlowState

    def __init__(self, default_model: Any = None, *, enabled: bool = True) -> None:
        """`default_model` 是建图时带的模型，起草失败时兜底。

        `enabled=False` 用于 fork 子 agent——见 `apply_goal_flow_policy()`。
        """
        super().__init__()
        self._default_model = default_model
        self._enabled = enabled

    # ------------------------------------------------------------ 同步路径

    def before_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        """同步路径：认出 `/goal` → 起草 → 把草稿写进状态。"""
        if not self._enabled:
            return None
        goal = _goal_of(state)
        if goal is None:
            return None
        if _draft_ready(state, goal):
            # 起草过了、正在等审阅：不用重来一遍
            return None
        draft = self._draft(goal, runtime, "")
        return {GOAL_DRAFT_KEY: {**draft, "goal": goal}}

    # ------------------------------------------------------------ 异步路径

    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        """异步路径：同上。"""
        if not self._enabled:
            return None
        goal = _goal_of(state)
        if goal is None:
            return None
        if _draft_ready(state, goal):
            return None
        draft = await self._adraft(goal, runtime, "")
        return {GOAL_DRAFT_KEY: {**draft, "goal": goal}}

    # ------------------------------------------------------------ 内部

    def _draft(self, goal: str, runtime: Any, feedback: str) -> dict[str, Any]:
        """同步起草。"""
        scout = build_scout_agent(self._model(runtime))
        result = scout.invoke(
            {"messages": [{"role": "user", "content": _scout_prompt(goal, feedback)}]}
        )
        return _normalize_draft(result)

    async def _adraft(self, goal: str, runtime: Any, feedback: str) -> dict[str, Any]:
        """异步起草。"""
        scout = build_scout_agent(self._model(runtime))
        result = await scout.ainvoke(
            {"messages": [{"role": "user", "content": _scout_prompt(goal, feedback)}]}
        )
        return _normalize_draft(result)

    def _model(self, runtime: Any) -> Any:
        """起草用的模型：当前对话选中的那个。

        跟主 agent 用同一个模型——用户切了供应商，起草就该跟着切。
        """
        return resolve_runtime_model(runtime, self._default_model)


class GoalReviewMiddleware(AgentMiddleware):
    """第 ② 段：把起草结果交给人审，通过后写进 rubric。

    挂在 `before_agent` 上：审阅没过之前，**主 agent 一眼都不许看**——它
    得先拿到定稿的验收标准再干活。

    **审阅通过 → 写 `rubric`**（框架的公开 state key）。这一行字同时喂给
    两边：框架的 grader（按它逐条验收）和 `GoalContextMiddleware`
    （送进主 agent 的系统提示词）。
    """

    name = "GoalReviewMiddleware"
    state_schema = GoalFlowState

    def __init__(self, default_model: Any = None, *, enabled: bool = True) -> None:
        """`enabled=False` 用于 fork 子 agent——见 `apply_goal_flow_policy()`。"""
        super().__init__()
        self._default_model = default_model
        self._enabled = enabled
        # 重新起草的结果缓存：key 是 (目标, 反馈)。
        #
        # **为什么需要**：恢复时审阅循环会把上一次的恢复值重放一遍，于是
        # 「打回 → 重新起草 → 再挂起」这套动作会**再跑一遍**——同一个反馈
        # 起草两次，多花一次模型调用加几次读文件。缓存命中就直接复用。
        #
        # 顺带解决另一个问题：重放时起草出的版本可能跟用户当时看到的那版
        # 不一样（模型每次起草结果不必相同），拿它当底稿就等于用户审的
        # 和最后定的不是一回事。复用同一份，两边就一致了。
        self._redraft_cache: dict[tuple[str, str], dict[str, Any]] = {}

    # ------------------------------------------------------------ 同步路径

    def before_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        """同步路径：挂起等审阅 → 按回答写 rubric。"""
        if not self._enabled:
            return None
        gen = self._review_gen(state)
        send_value: Any = None
        while True:
            try:
                kind, payload = gen.send(send_value)
            except StopIteration as stop:
                return stop.value
            if kind == "redraft":
                goal, feedback = payload
                send_value = self._redraft(goal, feedback, runtime)
            else:
                send_value = interrupt(payload)

    # ------------------------------------------------------------ 异步路径

    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        """异步路径：同上。"""
        if not self._enabled:
            return None
        gen = self._review_gen(state)
        send_value: Any = None
        while True:
            try:
                kind, payload = gen.send(send_value)
            except StopIteration as stop:
                return stop.value
            if kind == "redraft":
                goal, feedback = payload
                send_value = await self._aredraft(goal, feedback, runtime)
            else:
                send_value = interrupt(payload)

    # ------------------------------------------------------------ 内部

    def _review_gen(self, state: Any) -> Any:
        """审阅循环（生成器）。

        协议：

        - `yield ("review", payload)` —— 调用方要挂起等用户回答，把回答
          `send` 回来
        - `yield ("redraft", (goal, feedback))` —— 调用方要带反馈重新起草，
          把新草稿 `send` 回来

        **拆成生成器是为了让同步和异步两条路径共用同一套循环**——两条路
        只有「重新起草」那一步不一样（一个阻塞调用，一个 await）。
        """
        draft = _draft_of(state)
        if not draft:
            return None
        if _reviewed(state):
            return None

        goal = str(draft.get("goal") or "")
        objective = str(draft.get("objective") or "")
        criteria = _criteria_list(draft.get("criteria"))
        if not criteria and objective:
            # 侦察 agent 没给出标准，但把目标说清楚了：拿目标本身当一条标准，
            # 总比空手去审阅强（前端也能直接改这一条）。
            criteria = [objective]

        feedback = ""
        round_index = 0
        while True:
            round_index += 1
            payload = build_goal_review_payload(
                goal=goal,
                objective=objective,
                criteria=criteria,
                round_index=round_index,
                max_rounds=MAX_REDRAFT_ROUNDS,
                feedback=feedback,
            )
            decision = parse_goal_review((yield ("review", payload)))
            action = decision["action"]

            if action != "reject":
                # **用户点头的就是回传的那几条**：接受和修改都按回传的来。
                # 打回重写那几轮里，后端重新起草的版本可能跟用户看到的那版
                # 有出入（恢复时循环会重放历史决定，等于又起草了一遍）——
                # 拿后端那版定稿等于「用户审的是 A，最后定的却是 B」。
                criteria = decision.get("criteria") or criteria
                break

            if round_index >= MAX_REDRAFT_ROUNDS:
                # 打回次数用尽：用户已经明确否掉这版标准，硬按其中一版往下走
                # 等于替他做决定。这轮就按「没有验收标准」继续干活。
                logger.warning("goal 审阅打回轮数用尽，本次不设验收标准")
                return {
                    GOAL_DRAFT_KEY: {
                        "goal": goal,
                        "objective": objective,
                        "criteria": criteria,
                    },
                    GOAL_REVIEWED_KEY: True,
                    GOAL_ROUNDS_KEY: round_index,
                }

            feedback = decision.get("feedback", "")
            redraft = yield ("redraft", (goal, feedback))
            if isinstance(redraft, dict):
                objective = str(redraft.get("objective") or "") or objective
                criteria = _criteria_list(redraft.get("criteria")) or criteria

        return {
            GOAL_DRAFT_KEY: {
                "goal": goal,
                "objective": objective,
                "criteria": criteria,
            },
            "rubric": _criteria_text(criteria),
            GOAL_REVIEWED_KEY: True,
            GOAL_ROUNDS_KEY: round_index - 1,
        }

    def _redraft(self, goal: str, feedback: str, runtime: Any) -> dict[str, Any]:
        """同步重新起草（带缓存）。"""
        cached = self._redraft_cache.get((goal, feedback))
        if cached is not None:
            return cached
        scout = build_scout_agent(resolve_runtime_model(runtime, self._default_model))
        result = scout.invoke(
            {"messages": [{"role": "user", "content": _scout_prompt(goal, feedback)}]}
        )
        draft = _normalize_draft(result)
        self._remember_redraft(goal, feedback, draft)
        return draft

    async def _aredraft(self, goal: str, feedback: str, runtime: Any) -> dict[str, Any]:
        """异步重新起草（带缓存）。"""
        cached = self._redraft_cache.get((goal, feedback))
        if cached is not None:
            return cached
        scout = build_scout_agent(resolve_runtime_model(runtime, self._default_model))
        result = await scout.ainvoke(
            {"messages": [{"role": "user", "content": _scout_prompt(goal, feedback)}]}
        )
        draft = _normalize_draft(result)
        self._remember_redraft(goal, feedback, draft)
        return draft

    def _remember_redraft(self, goal: str, feedback: str, draft: dict[str, Any]) -> None:
        """记下这次重起草的结果；缓存只留最近几条，别让它无限长。"""
        self._redraft_cache[(goal, feedback)] = draft
        while len(self._redraft_cache) > REDRAFT_CACHE_SIZE:
            self._redraft_cache.pop(next(iter(self._redraft_cache)))


def build_goal_flow_middlewares(default_model: Any = None) -> list[AgentMiddleware]:
    """构造 `/goal` 流程的两个中间件。

    **顺序不能换**：起草在前、审阅在后。框架把每个中间件的 `before_agent`
    串成一条链，前一个节点的返回值先落进状态，后一个才拿得到——审阅节点
    要读起草节点写下的草稿。
    """
    return [
        GoalDraftMiddleware(default_model),
        GoalReviewMiddleware(default_model),
    ]


def apply_goal_flow_policy(spec: dict[str, Any]) -> dict[str, Any]:
    """给子 agent 规格补上「别在子图里挂起」的策略。

    `mode="fork"` 的子 agent 会继承父级**全部 middleware**（deepagents
    `graph.py` 里 `if is_forked and middleware: ...`）。不处理的话，fork 子
    agent 跑起来时会在子图里挂起等审阅——子图的中断没有回到主 agent 的
    路径，用户看到的是主图莫名其妙卡住。

    处理方式跟 `graph/model_switch.py` 的 `apply_model_switch_policy()` 一个
    路子：往规格的 `middleware` 里放**同名但 `enabled=False`** 的实例，
    deepagents 按 `.name` 合并时同名项原地替换，继承来的那个就被顶掉了。
    """
    if spec.get("mode") != "fork":
        return spec

    middleware = list(spec.get("middleware", []))
    return {
        **spec,
        "middleware": [
            *middleware,
            # 放在最后：万一规格里已经有同名实例，dict 合并时后写入的值生效
            GoalDraftMiddleware(enabled=False),
            GoalReviewMiddleware(enabled=False),
        ],
    }


# ---------------------------------------------------------------- 辅助

def _goal_of(state: Any) -> str | None:
    """从最近一条用户消息里解析出 `/goal` 的目标。

    不是 goal 命令返回 None；`/goal` 后面没跟内容也返回 None（起草 agent
    没法凭空猜出目标该是什么，这种命令当普通消息发出去即可）。

    **只看最近一条用户消息**：图恢复时消息历史还在，但那会儿已经审阅过了
    （状态里有 `scode_goal_reviewed`），不该重复起草。
    """
    if not hasattr(state, "get"):
        return None
    messages = state.get("messages")
    if not isinstance(messages, list):
        return None

    for message in reversed(messages):
        if getattr(message, "type", None) != "human":
            continue
        text = getattr(message, "content", "")
        if not isinstance(text, str):
            continue
        goal = parse_goal_command(text)
        if not goal:
            return None
        return goal
    return None


def _draft_of(state: Any) -> dict[str, Any] | None:
    """状态里已起草的结果。"""
    if not hasattr(state, "get"):
        return None
    draft = state.get(GOAL_DRAFT_KEY)
    return draft if isinstance(draft, dict) else None


def _draft_ready(state: Any, goal: str) -> bool:
    """这个目标是不是已经起草过了（正在等审阅）。"""
    draft = _draft_of(state)
    if not draft:
        return False
    if draft.get("goal") != goal:
        return False
    return not _reviewed(state)


def _reviewed(state: Any) -> bool:
    """这次 goal 已经审阅过了。"""
    if not hasattr(state, "get"):
        return False
    return bool(state.get(GOAL_REVIEWED_KEY))


def _criteria_list(raw: Any) -> list[str]:
    """把标准列表归一成去掉空行的字符串列表。"""
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _criteria_text(criteria: list[str]) -> str:
    """把标准列表拼成 rubric 文本（每行一条）。"""
    return "\n".join(criteria)


def _scout_prompt(goal: str, feedback: str) -> str:
    """拼侦察 agent 的用户消息。

    带反馈时把反馈摆在目标后面——侦察 agent 读的是**完整的目标描述**，
    反馈是「上一版哪里不对」，两段一起给它，它才知道要往哪个方向改。
    """
    if not feedback:
        return goal
    return f"{goal}\n\n上一版验收标准的问题（用户指出）：\n{feedback}\n\n请重新起草。"


def _normalize_draft(result: Any) -> dict[str, Any]:
    """从侦察 agent 的返回里取出 `objective` 和 `criteria`。

    结构化输出不保证一定带这两个字段——模型偶尔会漏。取不到就退回
    「空目标 + 空标准」，让审阅卡片显示出来让人改，而不是静默失败。
    """
    objective = ""
    criteria: list[str] = []

    payload: Any = result
    if isinstance(result, dict):
        # create_agent 的结构化输出落在 state 的 structured_response 上
        structured = result.get("structured_response")
        if isinstance(structured, dict):
            payload = structured

    if isinstance(payload, dict):
        raw_objective = payload.get("objective")
        if isinstance(raw_objective, str):
            objective = raw_objective.strip()
        raw_criteria = payload.get("criteria")
        if isinstance(raw_criteria, list):
            criteria = [str(item).strip() for item in raw_criteria if str(item).strip()]

    return {"objective": objective, "criteria": criteria}
