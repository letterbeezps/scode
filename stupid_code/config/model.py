"""config.toml 的加载、校验与模型构建。

配置文件在项目根的 conf/config.toml（与代码分离，不入库），
格式见同目录的 config.example.toml。
模型选择顺序：[models].default → [models].recent → 报错。
协议只支持 anthropic / openai，第三方端点通过 base_url 接入。
启动时的默认模型在 graph/agent.py 导入时构建一次，改它要重启服务。
build_model_by_spec() 按显式规格建模型，conf/subagents.toml 的 subagent
也走这里，供应商连接信息只在 config.toml 里写一遍。

**思考预算**写在 [models.thinking] 段，按 "供应商名:模型名" 配（单位 token，
缺省 = 不开）。开启后请求会带上 anthropic 协议的 thinking 参数，模型返回
thinking 内容块，前端渲染成「思考过程」。只有 anthropic 协议支持。

那一段的值有两种写法：

    [models.thinking]
    # 简写：只给思考预算
    "minimax:MiniMax-M3" = 1024
    # 完整写法：思考预算 + 本次请求的输出上限
    "minimax:MiniMax-M3" = { budget = 1024, max_tokens = 16384 }

**为什么输出上限要单独配**：anthropic 协议下 `max_tokens` 是「思考 + 正文」
共用的一份额度，思考花掉多少正文就少多少。合成一档时模型很容易思考到把
额度用光，响应被截断、正文一个字都没有，**这一轮就这么断掉**
（兜底见 `graph/truncated_turn.py`）。

**别指望思考预算能限制思考量**：实测 MiniMax 的 Anthropic 兼容端点
**不执行 `budget_tokens`**——配 1024，模型照样思考上万 token，
`max_tokens` 才是它真正的天花板。

**供应商私有的请求体字段**写在 [models.providers.*.extra_body]，原样透传进
请求 body（走模型客户端的 extra_body 选项）。用来开供应商特有开关，
比如 MiniMax 的 interleaved_thinking。

**上下文窗口**写在 [models.context] 段，按 "供应商名:模型名" 配（单位 token）。
它被注入模型的 `profile["max_input_tokens"]`，从此 profile 是窗口的唯一
真相源——压缩阈值、工具结果清除都读它（见 `graph/context_budget.py`）。
不配就用保守缺省 200,000（乘 0.85 正好是旧的固定压缩阈值，行为不变）。

**运行期切换模型**（见 graph/model_switch.py）也会调 build_model_by_spec()：
那条路径每次调用都重新读本文件，所以新增模型、改 base_url、改 api_key、
改思考预算都不用重启后端就能生效。构建结果按连接信息缓存，键里带 api_key，
改 key 后缓存自然失效。
"""

import json
import os
import tomllib
import tomli_w
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain.chat_models import BaseChatModel, init_chat_model

SUPPORTED_PROTOCOLS = ("anthropic", "openai")
# 本文件位于 stupid_code/config/，往上两级才是项目根，配置统一放根下 conf/ 目录
# （再往下挪目录时要同步改这里的层数）
_CONF_DIR = Path(__file__).resolve().parents[2] / "conf"
_CONFIG_FILENAME = "config.toml"

_MODEL_CACHE: dict[tuple[str, str, str | None, str, int, int, str], BaseChatModel] = {}
"""已构建的模型实例。键是 (protocol, model_id, base_url, api_key, thinking_budget, max_tokens, context_window, extra_body)。

改了 api_key、base_url、思考预算、上下文窗口或 extra_body 之后键就变了，缓存自然失效；
删掉的模型会留下一条没人再用的记录，条目数只随配置改动增长，不回收也不影响正确性。
"""

DEFAULT_MAX_TOKENS = 4096
"""不指定时的输出上限（langchain-anthropic 的默认值也是 4096）。

开启思考时用它当下限：Anthropic 协议要求 budget_tokens **小于** max_tokens，
思考预算给大了就会把输出额度挤没，所以这里按预算的两倍兜底。
"""

DEFAULT_CONTEXT_WINDOW = 200_000
"""没在 `[models.context]` 里配时的保守缺省窗口（token）。

**为什么是这个数**：改动前的压缩阈值是写死的 170,000 token（框架在模型没有
profile 时给的缺省）。现在压缩阈值按「窗口 × 0.85」算，200,000 × 0.85
= 170,000 —— **缺省行为跟改动前完全一致**，配了真实窗口才解锁大窗口。

配了真实窗口才有意义：MiniMax-M3 的官方窗口是 1,000,000 token，
写死 170,000 等于在窗口的 17% 就把历史压成摘要了。
"""


class ConfigError(Exception):
    """配置缺失或不合法。message 面向用户，可直接展示。"""


class NotFoundError(ConfigError):
    """要操作的模型不存在（HTTP 404，不是 400）。

    单列一个类型，是为了让调用方能区分「写错了」（400）和「没有这个东西」
    （404）——两者都是 ConfigError，但状态码不同。
    """


def config_path() -> Path:
    return _CONF_DIR / _CONFIG_FILENAME


def load_config() -> dict[str, Any]:
    path = config_path()
    if not path.is_file():
        raise ConfigError(
            f"找不到 {path}。请复制 conf/config.example.toml 为 conf/config.toml 并填入供应商信息。"
        )
    with path.open("rb") as fp:
        try:
            return tomllib.load(fp)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"config.toml 语法错误：{exc}") from exc


def _pick_model_spec(models: dict[str, Any]) -> str:
    """default 优先；缺省回退 recent（recent 后续由模型切换功能写回，本期只读）。"""
    spec = models.get("default") or models.get("recent")
    if not isinstance(spec, str) or ":" not in spec:
        raise ConfigError(
            '[models] 里 default 与 recent 至少设置一个，'
            '格式为 "供应商名:模型名"，如 "minimax:MiniMax-M3"'
        )
    return spec


def _require_api_key(provider_name: str, provider: dict[str, Any]) -> str:
    """api_key 必填、明文写在 conf/config.toml（该文件已 gitignore，不入库）。

    必填是为了 fail-fast：缺 key 在配置阶段就报错，
    而不是等到首轮对话收到 401 才发现。本项目不再使用 .env。
    """
    api_key = provider.get("api_key")
    if not isinstance(api_key, str) or not api_key:
        raise ConfigError(
            f"供应商 {provider_name} 缺少 api_key，请在 [models.providers.{provider_name}] 段明文填写"
        )
    return api_key


def _optional_str(body: dict[str, Any], key: str) -> str | None:
    """读取可选字符串字段。

    缺省与显式 null 都返回 None（调用方据此省略字段或删除）；类型不对报 ConfigError。
    TOML 没有 null，写回前必须把 None 过滤掉，否则 tomli_w 会抛 TypeError。
    """
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} 必须是字符串")
    return value


def _parse_model_id(model_id: str) -> tuple[str, str]:
    """解析 'provider:model' 为 (provider, model_name)。

    与 conf/config.toml 里 [models].default = "minimax:MiniMax-M3" 的格式对齐。
    """
    if ":" not in model_id:
        raise ConfigError(f'模型 ID {model_id!r} 不合法，应为 "供应商名:模型名"')
    provider, _, model_name = model_id.partition(":")
    provider = provider.strip()
    model_name = model_name.strip()
    if not provider or not model_name:
        raise ConfigError(f'模型 ID {model_id!r} 不合法，应为 "供应商名:模型名"')
    return provider, model_name


@dataclass(frozen=True)
class ThinkingConfig:
    """一个模型的思考配置。

    - `budget`：思考预算（token），进 `thinking.budget_tokens`。
    - `max_tokens`：本次请求的**输出上限**（token）。

    **为什么必须分成两个**：Anthropic 协议下 `max_tokens` 是「思考 + 正文」
    共用的一份额度——思考花掉多少，正文就少多少。合成一档时模型很容易
    思考到把额度用光，响应被截断（`stop_reason=max_tokens`），正文一个字
    都没有；模型这一轮没有工具调用，agent 循环就没有下一步，**整轮对话
    就此结束**。

    **别指望 `budget` 能限制思考量**：实测 MiniMax 的 Anthropic 兼容端点
    **不执行 `budget_tokens`**——配 1024，模型照样思考上万 token，
    `max_tokens` 才是它真正的天花板（见 `graph/truncated_turn.py`）。
    """

    budget: int
    max_tokens: int


DEFAULT_OUTPUT_TOKENS = 8192
"""没单独配 `max_tokens` 时，给正文留的输出额度（token）。

思考预算之外至少还要留这么多给正文和工具参数。Anthropic 官方文档也建议
开了 extended thinking 后把 `max_tokens` 开得比 `budget_tokens` 大一截。
"""


def _thinking_config(config: dict[str, Any], spec: str) -> ThinkingConfig | None:
    """取某个模型的思考配置。缺省 / 写错类型都是 None，即不开启。

    配置写在 [models.thinking] 段，键是 "供应商名:模型名"。值有两种写法：

        [models.thinking]
        # 简写：只给思考预算，输出额度按默认规则算
        "minimax:MiniMax-M3" = 1024
        # 完整写法：思考预算 + 输出上限都指定
        "minimax:MiniMax-M3" = { budget = 1024, max_tokens = 16384 }

    为什么不放在 [models.providers.*] 里按模型列：providers 段的 models 是一个
    字符串列表，插一张「模型 → 参数」的表进去就得改掉列表结构，
    模型管理接口（add_model / update_model / list_models）全得跟着改。
    单独开一段，两边互不干扰。
    """
    models = config.get("models")
    if not isinstance(models, dict):
        return None
    budgets = models.get("thinking")
    if not isinstance(budgets, dict):
        return None
    value = budgets.get(spec)

    # 简写：一个整数 = 思考预算
    # bool 是 int 的子类，得单独排掉：True 会被当成 1 token
    if isinstance(value, int) and not isinstance(value, bool):
        return _with_default_output(value, None)
    if not isinstance(value, dict):
        return None

    budget = value.get("budget")
    # bool 是 int 的子类，得单独排掉：True 会被当成 1 token
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return None
    max_tokens = value.get("max_tokens")
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= 0:
        max_tokens = None
    return _with_default_output(budget, max_tokens)


def _context_window(config: dict[str, Any], spec: str) -> int:
    """取某个模型的上下文窗口（token）。

    配置写在 `[models.context]` 段，键是 "供应商名:模型名"，值是整数：

        [models.context]
        "minimax:MiniMax-M3" = 1000000

    **为什么要有这一段**：上下文管理（压缩阈值、工具结果清除）都得知道
    「这个模型最多能吃多少 token」。框架的机制是读模型 profile 里的
    `max_input_tokens`——而第三方端点（MiniMax 等）不在框架的模型档案里，
    profile 是空的，于是框架退回写死的 170,000 token 阈值。

    窗口会被注入模型的 `profile`（见 `build_model_by_spec`），从此
    **profile 是窗口的唯一真相源**：压缩阈值、工具结果清除、上下文用量
    显示读的都是它。

    缺省返回 `DEFAULT_CONTEXT_WINDOW`（200,000）——乘上 0.85 正好是改动前
    那个 170,000 的阈值，缺省行为不变。
    """
    models = config.get("models")
    if not isinstance(models, dict):
        return DEFAULT_CONTEXT_WINDOW
    windows = models.get("context")
    if not isinstance(windows, dict):
        return DEFAULT_CONTEXT_WINDOW
    value = windows.get(spec)
    # bool 是 int 的子类，得单独排掉：True 会被当成 1 token
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return DEFAULT_CONTEXT_WINDOW
    return value


def _with_default_output(budget: int, max_tokens: int | None) -> ThinkingConfig:
    """没配 `max_tokens` 时按默认规则补一个。

    规则：`max(budget + 正文额度, DEFAULT_MAX_TOKENS)`。
    思考预算之外的额度留给正文和工具参数——两者共用一份 max_tokens，
    只按预算的两倍算会把正文挤没（那正是「模型思考完就没下文」的成因）。
    """
    if max_tokens is None:
        max_tokens = max(budget + DEFAULT_OUTPUT_TOKENS, DEFAULT_MAX_TOKENS)
    # Anthropic 要求 budget_tokens < max_tokens
    if max_tokens <= budget:
        max_tokens = budget + DEFAULT_OUTPUT_TOKENS
    return ThinkingConfig(budget=budget, max_tokens=max_tokens)


def _apply_thinking(
    kwargs: dict[str, Any],
    *,
    protocol: str,
    spec: str,
    thinking: ThinkingConfig | None,
) -> None:
    """按协议把思考预算和输出额度写进模型构造参数。

    只有 anthropic 协议能按 token 数精确控制思考量（thinking.budget_tokens）。
    openai 协议没有等价的参数：官方是 reasoning_effort（枚举档位），
    第三方端点（DeepSeek 等）又是各自的私有字段，这里不猜——
    配了就报错，让用户知道这个预算对这个模型不生效。
    """
    if thinking is None or thinking.budget <= 0:
        return

    if protocol != "anthropic":
        raise ConfigError(
            f"模型 {spec!r} 配了思考预算（{thinking.budget} token），"
            f"但 {protocol!r} 协议不支持按 token 数控制思考量"
            "（只有 anthropic 协议支持 thinking.budget_tokens）。"
            "去掉该配置，或把这个模型换成 anthropic 协议的供应商。"
        )

    kwargs["thinking"] = {"type": "enabled", "budget_tokens": thinking.budget}
    # 输出额度：思考和正文共用这一份，所以要留够正文的位置（见 ThinkingConfig）
    kwargs["max_tokens"] = thinking.max_tokens


def _extra_body(provider: dict[str, Any]) -> dict[str, Any]:
    """取供应商特有的请求体扩展（[models.providers.*.extra_body]）。

    这些字段原样塞进请求 body，用来开供应商私有的开关。典型例子：
    MiniMax 的 Anthropic 兼容端点只有在 body 里带上
    `interleaved_thinking: true` 才会返回 thinking 内容块——
    **带工具时不给这个字段，思考会被静默丢掉**（不报错，只是没有思考块）。

    为什么不给所有 anthropic 端点都带上：官方 Anthropic API 对未知字段是
    严格校验的（多余字段直接 400），所以这必须由供应商自己声明。
    """
    extra = provider.get("extra_body")
    if not isinstance(extra, dict):
        return {}
    return {key: value for key, value in extra.items() if isinstance(key, str)}


def build_model_by_spec(config: dict[str, Any], spec: str) -> BaseChatModel:
    """按 "供应商名:模型名" 规格构建模型实例。

    主 agent 与 subagent 共用这一套解析：subagent 的 model 字段写法与
    config.toml 的 [models] 一致，base_url / api_key 仍取自 config.toml，
    不需要再写一遍连接信息。

    **结果按连接信息缓存**：同一个 (protocol, model, base_url, api_key)
    只建一次实例。缓存键里带 api_key 和 base_url，所以在设置页改了 key
    或地址之后，缓存自然失效、新建实例，不会拿着旧 key 去请求。
    之所以要缓存：模型实例内部持有 HTTP 客户端，每次调用新建一个会白白
    建一堆连接池；运行期切模型会频繁触发构建。
    """
    models = config.get("models")
    if not isinstance(models, dict):
        raise ConfigError("config.toml 缺少 [models] 段")

    provider_name, model_id = _parse_model_id(spec)

    providers = models.get("providers")
    if not isinstance(providers, dict) or not providers:
        raise ConfigError("config.toml 缺少 [models.providers.<供应商名>] 段")
    provider = providers.get(provider_name)
    if not isinstance(provider, dict):
        raise ConfigError(
            f"模型 {spec} 引用的供应商 {provider_name!r} 未配置，"
            f"需要 [models.providers.{provider_name}] 段"
        )

    protocol = provider.get("protocol")
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ConfigError(
            f"供应商 {provider_name} 的 protocol 只支持 "
            f"{' / '.join(SUPPORTED_PROTOCOLS)}，当前为 {protocol!r}"
        )

    allowed = provider.get("models")
    if not isinstance(allowed, list) or not allowed:
        raise ConfigError(f"供应商 {provider_name} 的 models 列表缺失或为空")
    if model_id not in allowed:
        raise ConfigError(
            f"模型 {model_id!r} 不在供应商 {provider_name} 的 models 列表里，"
            f"可用：{'、'.join(str(m) for m in allowed)}"
        )

    kwargs: dict[str, Any] = {}
    base_url = provider.get("base_url")
    if base_url:
        kwargs["base_url"] = base_url
    kwargs["api_key"] = _require_api_key(provider_name, provider)

    # 思考配置：按模型配，缺省 = 不开。开启后模型会返回 thinking 内容块，
    # 前端据此渲染「思考过程」。
    thinking = _thinking_config(config, spec)
    _apply_thinking(kwargs, protocol=protocol, spec=spec, thinking=thinking)

    # 上下文窗口：写进模型的 profile，成为窗口的唯一真相源。
    #
    # 框架读 `model.profile["max_input_tokens"]` 来算压缩阈值
    # （`compute_summarization_defaults`）——第三方端点的 profile 本来是空的，
    # 于是框架退回写死的 170,000 token 阈值。显式注入 profile 之后，
    # 阈值按「窗口 × 比例」算，配了多大窗口就用多大。
    #
    # **只给 max_input_tokens**：profile 里还有 max_output_tokens 等字段，
    # 那是输出侧的事，由上面的 thinking 配置管（见 `_apply_thinking`）。
    window = _context_window(config, spec)
    kwargs["profile"] = {"max_input_tokens": window}

    # 供应商私有的请求体扩展（extra_body）：原样透传给模型客户端。
    extra = _extra_body(provider)
    if extra:
        # 模型客户端（anthropic / openai SDK）都认 extra_body 这个 httpx 选项，
        # 它会把里面的字段并进 JSON body——正好对应「供应商特有开关」的语义。
        kwargs["model_kwargs"] = {"extra_body": extra}

    cache_key = (
        protocol,
        model_id,
        base_url,
        kwargs["api_key"],
        thinking.budget if thinking else 0,
        thinking.max_tokens if thinking else 0,
        window,
        json.dumps(extra, sort_keys=True, ensure_ascii=False),
    )
    cached = _MODEL_CACHE.get(cache_key)
    if cached is not None:
        return cached

    # init_chat_model 按 protocol 懒加载对应集成包：
    # anthropic → langchain-anthropic，openai → langchain-openai
    model = init_chat_model(model_id, model_provider=protocol, **kwargs)
    _MODEL_CACHE[cache_key] = model
    return model


def load_model() -> BaseChatModel:
    """后端启动时带的默认模型：按 [models].default → recent 的顺序选。

    建图时（`graph/agent.py` 导入）调用一次。改 conf/config.toml 要重启
    后端才换得掉——运行期切换模型走的是 `graph/model_switch.py`，那条路
    每次调用都重新读本文件。
    """
    config = load_config()
    models = config.get("models")
    if not isinstance(models, dict):
        raise ConfigError("config.toml 缺少 [models] 段")
    return build_model_by_spec(config, _pick_model_spec(models))


def save_config(config: dict[str, Any]) -> None:
    """原子写回 conf/config.toml。先写临时文件再 os.replace，
    避免半截写入导致下一次启动解析失败。注释会丢失（tomli_w 不保留注释）。

    文件里有明文 api_key，落盘后收紧到 0600（仅当前用户可读写）。
    """
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    with tmp.open("wb") as fp:
        tomli_w.dump(config, fp)
    tmp.chmod(0o600)
    os.replace(tmp, path)


def _mask(key: str | None) -> str | None:
    """api_key 脱敏：长度 ≤4 显示 ****，否则显示末 4 位。"""
    if not key:
        return None
    if len(key) <= 4:
        return "****"
    return f"***{key[-4:]}"


def _model_entry(
    provider_name: str,
    model_name: str,
    provider: dict[str, Any],
    reveal: bool,
) -> dict[str, Any]:
    """一个模型的扁平表示（接口层不暴露 toml 的 provider 分组结构）。

    api_key 默认脱敏；`reveal=True` 才给明文。
    """
    return {
        "id": f"{provider_name}:{model_name}",
        "name": model_name,
        "provider": provider_name,
        "protocol": provider.get("protocol"),
        "display_name": provider.get("display_name"),
        "base_url": provider.get("base_url"),
        "api_key": provider.get("api_key") if reveal else _mask(provider.get("api_key")),
    }


def list_models(config: dict[str, Any], reveal: bool = False) -> list[dict[str, Any]]:
    """扁平化返回所有模型，每个模型自带全部连接字段。
    toml 内部按 provider 分组避免 key/base_url 重复，接口层不暴露该结构。"""
    providers = config.get("models", {}).get("providers", {})
    out = []
    for prov_name, p in providers.items():
        for model_name in p.get("models", []):
            out.append(_model_entry(prov_name, model_name, p, reveal))
    return out


def get_model(config: dict[str, Any], model_id: str, reveal: bool = False) -> dict[str, Any]:
    """按 'provider:model' 取单个模型详情。

    不存在抛 `NotFoundError`（HTTP 404）；id 格式不合法抛 `ConfigError`（400）。
    """
    provider_name, model_name = _parse_model_id(model_id)
    p = config.get("models", {}).get("providers", {}).get(provider_name)
    if p is None or model_name not in p.get("models", []):
        raise NotFoundError(f"模型 {model_id!r} 不存在")
    return _model_entry(provider_name, model_name, p, reveal)


def add_model(config: dict[str, Any], body: dict[str, Any]) -> str:
    """新增模型。body 必含 name/protocol/provider/base_url/api_key，display_name 可选。
    返回新建模型 id（'provider:model'）。

    语义：
    - provider 不存在 → 创建新段，body 提供的连接字段全部落进去
    - provider 已存在 → 把 name 加到该 provider 的 models[] 列表
      连接字段（protocol/base_url）与现有不一致时报 ConfigError，避免静默覆盖；
      要改用 PUT。同名模型已存在报 ConfigError。
    """
    if not isinstance(body, dict):
        raise ConfigError("请求体必须是 JSON 对象")

    name = body.get("name")
    if not isinstance(name, str) or not name:
        raise ConfigError("name 必填（模型名）")

    protocol = body.get("protocol")
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ConfigError(
            f"protocol 只支持 {' / '.join(SUPPORTED_PROTOCOLS)}，当前为 {protocol!r}"
        )

    provider_name = body.get("provider")
    if not isinstance(provider_name, str) or not provider_name:
        raise ConfigError("provider 必填（供应商名）")

    base_url = _optional_str(body, "base_url")
    display_name = _optional_str(body, "display_name")
    api_key = body.get("api_key")
    if not isinstance(api_key, str) or not api_key:
        raise ConfigError(f"api_key 必填（模型 {name}）")

    providers = config.setdefault("models", {}).setdefault("providers", {})
    existing = providers.get(provider_name)

    if existing is None:
        # 新建供应商段。可选字段缺省时不要写进 dict——TOML 不能表达 None，
        # tomli_w 遇到 None 会直接抛 TypeError（前端新增模型时 display_name 通常为空）。
        new_provider: dict[str, Any] = {"protocol": protocol}
        if display_name is not None:
            new_provider["display_name"] = display_name
        if base_url is not None:
            new_provider["base_url"] = base_url
        new_provider["api_key"] = api_key
        new_provider["models"] = [name]
        providers[provider_name] = new_provider
        return f"{provider_name}:{name}"

    # 已存在的供应商段：连接字段必须一致
    if existing.get("protocol") != protocol:
        raise ConfigError(
            f"供应商 {provider_name!r} 已存在且 protocol={existing.get('protocol')!r}，"
            f"与请求 {protocol!r} 不一致"
        )
    if base_url and existing.get("base_url") and base_url != existing.get("base_url"):
        raise ConfigError(
            f"供应商 {provider_name!r} 已存在且 base_url={existing.get('base_url')!r}，"
            f"与请求 {base_url!r} 不一致（要改用 PUT）"
        )
    models_list = existing.setdefault("models", [])
    if name in models_list:
        raise ConfigError(f"模型 {provider_name}:{name} 已存在")
    models_list.append(name)
    return f"{provider_name}:{name}"


def update_model(
    config: dict[str, Any], model_id: str, body: dict[str, Any]
) -> list[str]:
    """改模型属性。可改：protocol、base_url、api_key、display_name。
    model_name 自身不可改（要改请删后增）。
    base_url / display_name 传 null 表示删除该字段（TOML 没有 null）。

    返回受影响的其他同级模型 id 列表。
    注意：toml 按 provider 分组，这些字段属于整个供应商段，所以会
    影响该供应商下所有同级模型——co_affected 列出它们让用户知情。

    模型不存在抛 `NotFoundError`（HTTP 404）。
    """
    provider_name, model_name = _parse_model_id(model_id)
    providers = config.get("models", {}).get("providers", {})
    p = providers.get(provider_name)
    if p is None or model_name not in p.get("models", []):
        raise NotFoundError(f"模型 {model_id!r} 不存在")

    if not isinstance(body, dict):
        raise ConfigError("请求体必须是 JSON 对象")

    if "protocol" in body:
        if body["protocol"] not in SUPPORTED_PROTOCOLS:
            raise ConfigError(
                f"protocol 只支持 {' / '.join(SUPPORTED_PROTOCOLS)}，当前为 {body['protocol']!r}"
            )
        p["protocol"] = body["protocol"]
    if "base_url" in body:
        base_url = _optional_str(body, "base_url")
        if base_url is None:
            p.pop("base_url", None)
        else:
            p["base_url"] = base_url
    if "api_key" in body:
        if not isinstance(body["api_key"], str) or not body["api_key"]:
            raise ConfigError("api_key 不能为空")
        p["api_key"] = body["api_key"]
    if "display_name" in body:
        display_name = _optional_str(body, "display_name")
        if display_name is None:
            p.pop("display_name", None)
        else:
            p["display_name"] = display_name

    co_affected = [f"{provider_name}:{m}" for m in p.get("models", []) if m != model_name]
    return co_affected


def delete_model(config: dict[str, Any], model_id: str) -> list[str]:
    """删模型。返回剩余同级模型 id 列表。

    若删除后该供应商 models[] 为空，自动删除整个供应商段，保持 toml 一致性。

    模型不存在抛 `NotFoundError`（HTTP 404）。
    """
    provider_name, model_name = _parse_model_id(model_id)
    providers = config.get("models", {}).get("providers", {})
    p = providers.get(provider_name)
    if p is None:
        raise NotFoundError(f"模型 {model_id!r} 不存在")
    models_list = p.get("models", [])
    if model_name not in models_list:
        raise NotFoundError(f"模型 {model_id!r} 不存在")
    models_list.remove(model_name)
    co_remaining = [f"{provider_name}:{m}" for m in models_list]
    if not models_list:
        # 该供应商段已空，自动清理
        providers.pop(provider_name, None)
        co_remaining = []
    return co_remaining