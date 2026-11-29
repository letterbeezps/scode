"""发模型之前，把历史里的思考块剥掉。

## 为什么

模型的思考（`AIMessage.content` 里的 `thinking` / `reasoning` 块）会**原样
留在图状态里**，于是每一轮都跟着历史一起重发给模型。实测一条会话的
113 条消息里，思考占了 154,354 字符、正文只有 87,748 字符——**63.8% 的
上下文是模型的内心戏**，而每一轮都要为它再付一次 token。

后果有三个：

- **输入 token 膨胀**：同一线程里 `in_tokens` 从 24,262 一路涨到 80,543。
- **压缩提前触发**：压缩阈值是按输入 token 算的，思考占一半就等于阈值提前
  到一半。
- **模型在读自己的旧内心戏**：那些思考多半是当时的情境推理，隔了几轮再看
  只会干扰判断。

## 剥哪些、留哪一条

**留最后一条 assistant 消息的思考块**，其余全剥。

Anthropic 协议要求：带工具调用的那一轮，思考块必须原样回传（带签名，
改了就报错）。最后一条 assistant 消息正是带工具调用的那一轮——剥掉它，
API 直接 400。**更早的回合**不需要（Anthropic 明确说旧回合的思考块会被
忽略）。

## 剥掉的只是「发给模型的请求」

图状态里的原始消息**不动**：思考块照样留在 checkpoint 里，前端刷新页面
照样能把「思考过程」还原出来给人看。这只是不让模型读自己的旧内心戏。

## 位置

要排在压缩中间件**外面**：压缩中间件按 `request.messages` 算 token，
剥完再算才算得准（不然阈值算的是含思考的虚高数字）。

细节见 AGENTS.md 第 28 条、`docs/backend/backend.md` §3.11。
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
from langchain_core.messages import AIMessage, AnyMessage

from stupid_code.graph.run_context import RunContext

logger = logging.getLogger(__name__)

THINKING_BLOCK_TYPES = frozenset({"thinking", "reasoning", "redacted_thinking"})
"""算「思考」的 content 块类型。

- `thinking`：Anthropic 原生块（langchain-anthropic 放进 content）。
- `reasoning`：langchain 标准 content_blocks 那一面的叫法。
- `redacted_thinking`：Anthropic 的加密思考块，同样占 token、同样不该回传。
"""


def _thinking_chars(content: Any) -> int:
    """一条消息里思考块的字符数。"""
    if not isinstance(content, list):
        return 0
    total = 0
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") not in THINKING_BLOCK_TYPES:
            continue
        for key in ("thinking", "reasoning", "data"):
            value = block.get(key)
            if isinstance(value, str):
                total += len(value)
    return total


def strip_thinking(messages: list[AnyMessage]) -> list[AnyMessage]:
    """把历史里（除最后一条 assistant 消息外）的思考块剥掉。

    返回新的消息列表；没有可剥的时候原样返回，不做无谓的拷贝。
    """
    last_ai_index = -1
    for index, message in enumerate(messages):
        if isinstance(message, AIMessage):
            last_ai_index = index

    if last_ai_index < 0:
        return messages

    out: list[AnyMessage] = []
    changed = False
    for index, message in enumerate(messages):
        # 最后一条 assistant 消息的思考块要原样回传（带工具调用时 Anthropic 要求）
        if index == last_ai_index or not isinstance(message, AIMessage):
            out.append(message)
            continue

        content = message.content
        if not isinstance(content, list):
            out.append(message)
            continue

        kept = [
            block
            for block in content
            if not (isinstance(block, dict) and block.get("type") in THINKING_BLOCK_TYPES)
        ]
        if len(kept) == len(content):
            out.append(message)
            continue

        changed = True
        out.append(message.model_copy(update={"content": kept}))

    return out if changed else messages


class ThinkingHistoryMiddleware(AgentMiddleware[AgentState[Any], RunContext, Any]):
    """发模型前剥掉历史里的思考块。

    同步与异步两个钩子都实现：langgraph dev 走异步，本地脚本走同步，
    只实现一个的话框架会抛 NotImplementedError。
    """

    def __init__(self, *, enabled: bool = True) -> None:
        super().__init__()
        self._enabled = enabled

    def _request_without_thinking(
        self,
        request: ModelRequest[RunContext],
    ) -> ModelRequest[RunContext]:
        if not self._enabled:
            return request
        stripped = strip_thinking(request.messages)
        if stripped is request.messages:
            return request
        removed = sum(
            _thinking_chars(getattr(message, "content", None)) for message in request.messages
        ) - sum(_thinking_chars(getattr(message, "content", None)) for message in stripped)
        logger.debug("剥掉历史里的思考块 %s 字符", removed)
        return request.override(messages=stripped)

    def wrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        """同步路径：剥完再发。"""
        return handler(self._request_without_thinking(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[RunContext],
        handler: Callable[[ModelRequest[RunContext]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        """异步路径：剥完再发。"""
        return await handler(self._request_without_thinking(request))
