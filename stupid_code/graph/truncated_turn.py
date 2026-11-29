"""模型回合被输出上限截断时的兜底：续跑一次，别让整轮对话就此断掉。

## 为什么要它

Anthropic 协议下 `max_tokens` 是「思考 + 正文」**共用**的一份额度。模型
思考得久，额度就被思考吃光，响应以 `stop_reason=max_tokens` 收尾——
正文一个字没有，工具调用也没有。

而 agent 循环的终止条件是「模型这一轮没有工具调用」：这一轮被截断，
循环就没有下一步，**整轮运行就在这里结束**。界面上表现为「思考块还在长，
然后突然就结束了」，用户只看到一句「思考过程 N 字」。

实测（MiniMax-M3，同一个问题）：

| max_tokens | 结果 |
|---|---|
| 4096 | 思考 18,078 字符 → `max_tokens` 截断，**无正文** |
| 32768 | 思考 65,825 字符 → `end_turn`，正常出正文 |

**而且 `budget_tokens` 拦不住它**：思考预算配 1024，模型照样思考上万 token
——MiniMax 的 Anthropic 兼容端点不执行 `budget_tokens`，
`max_tokens` 才是它真正的天花板。

## 兜底怎么做：续跑，不是重跑

被截断的那一轮并不是废的——它是一段**没写完的思考**。把它原样当成
上下文喂回去、把额度放大，模型会**接着想下去**（实测：第二轮
`end_turn`，思考 9,785 token + 正文 9,563 字）。

比重跑一次划算得多：重跑要从头再想一遍，续跑只补上没想完的那部分。

**被截断的回合不带工具调用时才续跑**：带工具调用的话，assistant 回合
和后面缺失的 tool_result 配不上，API 会直接报错。这种情况只放大额度重发，
不把上一轮塞回上下文。

## 边界

- **最多续跑 `max_retries` 次**（默认 2），额度每次翻倍，上限是初始额度的
  `ceiling_multiplier` 倍（默认 4）。不想续跑就把 `max_retries` 设成 0。
- **续跑失败不炸**：重试本身抛异常就退回被截断的那次响应，行为退化成
  「这一轮断掉」而不是「整轮报错」。
- **只有能读到 `max_tokens` 的模型才续跑**（anthropic 协议）。读不到就
  当没截断——不猜。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage

from stupid_code.graph.run_context import RunContext

logger = logging.getLogger(__name__)

TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "length"})
"""模型说「我是被输出上限砍断的」时用的 stop_reason。

anthropic 协议是 `max_tokens`，openai 协议是 `length`——两个都认。
"""


def _truncated_message(response: ModelResponse[Any]) -> AIMessage | None:
    """这一轮是不是被输出上限截断了？截断了就把那条 AIMessage 返回。

    判据两条，任一成立就算截断：

    - `response_metadata.stop_reason` 是 `max_tokens` / `length`；
    - 没有 stop_reason，但 `usage_metadata.output_tokens` 顶到了上限
      （有些兼容端点不填 stop_reason）。
    """
    result = getattr(response, "result", None) or []
    for message in reversed(result):
        if not isinstance(message, AIMessage):
            continue
        metadata = message.response_metadata or {}
        if metadata.get("stop_reason") in TRUNCATED_STOP_REASONS:
            return message
        usage = message.usage_metadata or {}
        output_tokens = usage.get("output_tokens")
        limit = usage.get("max_output_tokens")
        if isinstance(output_tokens, int) and isinstance(limit, int) and output_tokens >= limit:
            return message
        return None
    return None


def _current_limit(request: ModelRequest[RunContext]) -> int | None:
    """这次请求的输出上限是多少。

    `model_settings` 里显式写的优先（那是对本次调用的覆盖），
    否则读模型自己的 `max_tokens`。读不到就返回 None——不猜。
    """
    settings = request.model_settings or {}
    value = settings.get("max_tokens")
    if isinstance(value, int) and value > 0:
        return value
    value = getattr(request.model, "max_tokens", None)
    if isinstance(value, int) and value > 0:
        return value
    return None


class TruncatedTurnMiddleware(AgentMiddleware[AgentState[Any], RunContext, Any]):
    """回合被输出上限截断时，续跑一次。

    挂在 middleware 列表的**最里层**：续跑时只需要重新发一次模型请求，
    外层那些改提示词、改状态的中间件不该跟着重跑一遍。

    同步与异步两个钩子都实现：langgraph dev 走异步，本地脚本走同步，
    只实现一个的话框架会抛 NotImplementedError。
    """

    def __init__(
        self,
        *,
        max_retries: int = 2,
        limit_multiplier: int = 2,
        ceiling_multiplier: int = 4,
    ) -> None:
        """参数

        - `max_retries`：最多续跑几次。0 = 不续跑（就让它截断）。
        - `limit_multiplier`：每次续跑额度放大几倍。
        - `ceiling_multiplier`：额度上限是初始额度的几倍。
        """
        super().__init__()
        self._max_retries = max_retries
        self._limit_multiplier = limit_multiplier
        self._ceiling_multiplier = ceiling_multiplier

    # --- 两条路径共用的逻辑 -------------------------------------------------

    def _next_request(
        self,
        request: ModelRequest[RunContext],
        limit: int,
        truncated: AIMessage | None,
    ) -> ModelRequest[RunContext]:
        """造出续跑用的请求：额度放大，必要时把被截断的回合塞回上下文。

        **带工具调用就不塞**：assistant 回合里的 tool_use 后面缺 tool_result，
        API 会直接报错（实测 Anthropic 兼容端点也会拒）。这种情况只放大额度
        重发，让模型从头再想一次。
        """
        settings = dict(request.model_settings or {})
        settings["max_tokens"] = limit

        messages = list(request.messages)
        if truncated is not None and not truncated.tool_calls:
            messages.append(truncated)

        return request.override(messages=messages, model_settings=settings)

    def _next_limit(self, limit: int, ceiling: int) -> int | None:
        """这次续跑用什么额度。已经是上限了就返回 None（再试也是同一个结果）。"""
        next_limit = min(limit * self._limit_multiplier, ceiling)
        return next_limit if next_limit > limit else None

    # --- 钩子 ---------------------------------------------------------------

    def wrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        """同步路径：截断了就续跑。"""
        response = handler(request)
        limit = _current_limit(request)
        if limit is None:
            return response
        ceiling = limit * self._ceiling_multiplier
        attempt = 0

        while attempt < self._max_retries:
            truncated = _truncated_message(response)
            if truncated is None:
                break
            next_limit = self._next_limit(limit, ceiling)
            if next_limit is None:
                break
            attempt += 1
            logger.warning(
                "模型回合被输出上限截断（额度 %s），续跑一次：额度提到 %s",
                limit,
                next_limit,
            )
            try:
                response = handler(self._next_request(request, next_limit, truncated))
            except Exception as exc:  # noqa: BLE001 — 续跑失败不该炸掉整轮
                logger.warning("续跑失败，退回被截断的那次响应：%s", exc)
                break
            limit = next_limit

        return response

    async def awrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        """异步路径：截断了就续跑。"""
        response = await handler(request)
        limit = _current_limit(request)
        if limit is None:
            return response
        ceiling = limit * self._ceiling_multiplier
        attempt = 0

        while attempt < self._max_retries:
            truncated = _truncated_message(response)
            if truncated is None:
                break
            next_limit = self._next_limit(limit, ceiling)
            if next_limit is None:
                break
            attempt += 1
            logger.warning(
                "模型回合被输出上限截断（额度 %s），续跑一次：额度提到 %s",
                limit,
                next_limit,
            )
            try:
                response = await handler(self._next_request(request, next_limit, truncated))
            except Exception as exc:  # noqa: BLE001 — 续跑失败不该炸掉整轮
                logger.warning("续跑失败，退回被截断的那次响应：%s", exc)
                break
            limit = next_limit

        return response
