"""上下文预算：这一轮能吃多少 token、超了先回收什么。

## 为什么要有这一层

上下文管理的第一原则是**先有预算，再谈回收**。没有预算，「上下文满了」就
只能等它满，然后一把摘要——那是核选项，细节全丢。

所以这里把「模型窗口 + 三档回收阈值」集中成一 `ContextBudget`，
所有做上下文判断的地方都读它：

| 档 | 触发点 | 做什么 | 损失 |
|---|---|---|---|
| T1 | 窗口 × 60% | 把旧的工具结果换成占位符 | 零（文件还在磁盘） |
| T2 | 窗口 × 75% | 微压缩（被取代的旧回合） | 低 |
| T3 | 窗口 × 85% | 整体摘要（`/compaction`） | 高（原文落盘可查） |

P0 先落 T1 和 T3，T2 留到数据证明需要时再做。

## 窗口从哪来

**模型的 profile**（`profile["max_input_tokens"]`）。窗口在
`config/model.py` 的 `build_model_by_spec()` 里注入——那里是唯一写它的地方，
改配置就能改窗口。

框架也是读 profile 算压缩阈值的（`compute_summarization_defaults`）：
profile 非空时给「窗口 × 0.85」的比例阈值，空时给写死的 170,000 token。
所以注入 profile 这一个动作，同时修好了框架的阈值和我们的阈值。

## 为什么阈值要跟着「当前选中的模型」走

用户在界面上切模型时，窗口可能整个变了（1M → 200K）。压缩阈值如果还按
启动时的模型算，切过去就是「阈值偏高、迟迟不压缩」——正好在最需要的时候
失效。

所以预算的解析走 `resolve_selected_model()`：拿到**这一轮实际会用的**那个
模型，再读它的 profile。切换是运行期行为，建图时的模型不算数。

## token 估算

`estimate_tokens()` 是自己写的估算器，不是框架那个 `count_tokens_approximately`
（后者按 4 字符/token 算）。本项目一半以上的内容是中文，4 字符/token 对中文
严重偏低——**估小了，阈值就触发得晚**，正是要避免的。

中文按 1 字 ≈ 1 token 估，ASCII 按 4 字符 ≈ 1 token 估。

细节见 AGENTS.md 第 32 条、`docs/backend/backend.md` §3.27。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stupid_code.config.model import DEFAULT_CONTEXT_WINDOW
from stupid_code.graph.model_switch import resolve_selected_model

if TYPE_CHECKING:
    # 纯注解用途：本文件有 `from __future__ import annotations`，注解在运行时
    # 不求值。`isinstance` 检查、构造调用里的类型不能放这里。
    from collections.abc import Sequence

    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AnyMessage

logger = logging.getLogger(__name__)

CLEAR_FRACTION = 0.60
"""T1（工具结果清除）的触发点：窗口的这个比例。

**为什么是 60%**：留给「还没压缩的历史 + 系统提示词 + 本轮工具结果」的
余量要够用。触发太早会让模型反复丢东西、反复重读；太晚就跟 T3 挤在一起，
失去「先无损回收」的意义。
"""

COMPACT_FRACTION = 0.85
"""T3（全量摘要）的触发点：窗口的这个比例。

跟框架在有 profile 时给的缺省一致（`compute_summarization_defaults`
返回 `("fraction", 0.85)`）——框架本来就这么设计，只是第三方端点的
profile 是空的才退回了写死的阈值。
"""

KEEP_FRACTION = 0.10
"""压缩之后保留最近多少比例的窗口内容（其余进摘要）。

跟框架的缺省一致（`("fraction", 0.10)`）。框架的另一个缺省是
`("messages", 6)`——只留 6 条消息，长任务里可能只有一两轮对话，
保留得太多反而让摘要失去意义。
"""


@dataclass(frozen=True, slots=True)
class ContextBudget:
    """一个模型这一轮的上下文预算。

    窗口是唯一的输入，三档阈值都是从窗口算出来的派生值——这样「改一处
    窗口，三档阈值一起跟着变」，不会出现某档忘了改。
    """

    window: int
    """上下文窗口（token）。"""

    @property
    def clear_trigger(self) -> int:
        """T1 的触发 token 数：超过就开始清理旧的工具结果。"""
        return int(self.window * CLEAR_FRACTION)

    @property
    def compact_trigger(self) -> int:
        """T3 的触发 token 数：超过就整体摘要。"""
        return int(self.window * COMPACT_FRACTION)

    @property
    def keep_tokens(self) -> int:
        """压缩后保留的 token 量（其余进摘要）。"""
        return int(self.window * KEEP_FRACTION)


def budget_of_window(window: int) -> ContextBudget:
    """按窗口算一份预算。"""
    return ContextBudget(window=max(1, window))


def window_of_model(model: BaseChatModel | None) -> int | None:
    """读模型 profile 里的窗口。读不到返回 None（**不猜**）。

    profile 是 `config/model.py` 注入的，键是 `max_input_tokens`。
    """
    if model is None:
        return None
    profile = getattr(model, "profile", None)
    if not isinstance(profile, dict):
        return None
    value = profile.get("max_input_tokens")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def current_budget(default_model: BaseChatModel) -> ContextBudget:
    """这一轮实际该用的预算。

    **按当前选中的模型算**：用户在界面上切过模型，窗口可能整个变了。
    取不到就用 `default_model` 的窗口；连它也没有 profile 就退回
    `DEFAULT_CONTEXT_WINDOW`（见 `config/model.py`）。

    `resolve_selected_model()` 走的是 `configurable` 镜像里的模型 id
    （跟压缩摘要用的是同一条路），所以这条路径在摘要这种拿不到 Runtime
    的场合也能用。
    """
    model = resolve_selected_model(default_model)
    window = window_of_model(model) or window_of_model(default_model)
    if window is None:
        window = DEFAULT_CONTEXT_WINDOW
    return budget_of_window(window)


# --- token 估算 ------------------------------------------------------------

_CJK_RANGES = (
    (0x4E00, 0x9FFF),  # CJK 统一表意文字
    (0x3400, 0x4DBF),  # 扩展 A
    (0x3000, 0x303F),  # CJK 标点
    (0xFF00, 0xFFEF),  # 全角字符
    (0x3040, 0x30FF),  # 假名
    (0xAC00, 0xD7AF),  # 谚文
)


def _is_cjk(char: str) -> bool:
    """这个字符是不是「一个字算一个 token」的那种。"""
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)


def estimate_text_tokens(text: str) -> int:
    """估算一段文本的 token 数。

    **中日韩字符按 1 字 1 token，ASCII 按 4 字符 1 token。**

    框架那个 `count_tokens_approximately` 一律按 4 字符/token 算，对中文
    严重偏低——本项目一半以上内容是中文，估小了阈值就触发得晚。

    这是**估算**，不是精确计数：真要精确得调模型自己的 tokenizer，
    每次模型调用多一次本地计算不划算，误差在几个百分点足够用。
    """
    if not text:
        return 0
    cjk = 0
    other = 0
    for char in text:
        if _is_cjk(char):
            cjk += 1
        else:
            other += 1
    return cjk + (other + 3) // 4


def _message_text(message: AnyMessage) -> str:
    """取一条消息的纯文本（内容可能是字符串，也可能是内容块列表）。"""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
                thinking = block.get("thinking")
                if isinstance(thinking, str):
                    parts.append(thinking)
        return "".join(parts)
    return str(content)


def estimate_tokens(messages: "Sequence[AnyMessage]") -> int:
    """估算一组消息的 token 数。

    签名跟框架的 `TokenCounter` 一致（只吃 messages），所以可以直接传给
    框架的 `SummarizationMiddleware(token_counter=...)`。

    **不含系统提示词**：框架算触发阈值时也只算消息，提示词那部分由
    「阈值留了余量」来覆盖。
    """
    total = 0
    for message in messages:
        total += estimate_text_tokens(_message_text(message))
        # 每条消息本身的角色/元数据开销，算 4 个 token
        total += 4
    return total
