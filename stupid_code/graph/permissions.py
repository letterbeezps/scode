"""危险操作的人工确认（HITL）。

`context.permissions` 三档：`auto` 全放行、`normal` 只拦危险模式、
`manual` 每条 `execute` / `delete` 都问；写记忆文件和非只读 MCP 工具在
`manual` 下也拦。档位在开跑前记进图状态，恢复时 `when` 谓词重跑也不会被
客户端改值带偏。

`normal` 只是正则过滤器，不是安全边界；要确定性就切 `manual`。shell 本身
仍能绕过文件工具的权限。

细节见 AGENTS.md 的安全姿态、`docs/backend/backend.md` §3.9 / §3.6。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware import InterruptOnConfig
from langchain.agents.middleware.types import AgentMiddleware, AgentState, PrivateStateAttr
from langchain.tools.tool_node import ToolCallRequest
from langchain_core.messages import ToolCall
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime

from stupid_code.graph.memory_compact import COMPACTION_STATE_KEY, describe_compaction
from stupid_code.graph.paths import (
    LEGACY_MEMORY_FILENAME,
    LEGACY_PROJECT_MEMORY_SOURCE,
    LEGACY_USER_MEMORY_SOURCE,
    MEMORY_FILENAME,
    PROJECT_MEMORY_SOURCE,
    USER_MEMORY_SOURCE,
    legacy_user_memory_path,
    user_memory_path,
)
from stupid_code.graph.run_context import RunContext, run_context_of
from stupid_code.graph.workspace import (
    WorkspaceError,
    WorkspacePaths,
    current_workspace,
    current_workspace_paths,
)

DEFAULT_PERMISSION_LEVEL = "normal"
"""前端没传（或传了不认识的值）时的默认档位。"""

LEVEL_MANUAL = "manual"
LEVEL_NORMAL = "normal"
LEVEL_AUTO = "auto"
VALID_LEVELS = (LEVEL_MANUAL, LEVEL_NORMAL, LEVEL_AUTO)

PERMISSION_LEVEL_STATE_KEY = "scode_permission_level"
"""图状态里记「这一轮用的权限档位」的 key。私有字段（不进输出 state，但进 checkpoint）。"""

# 危险模式：命中任意一条就认为「这条命令不可逆 / 影响系统 / 会拉远程代码执行」。
# 每条带一句人话说明，前端确认卡片直接展示，用户不用猜为什么被拦。
DANGEROUS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\b\s+-[a-zA-Z]*[rf]"), "删除文件（rm 带 r/f 参数）"),
    (re.compile(r"\bdd\s+if="), "磁盘级写入（dd）"),
    (re.compile(r"\bmkfs\b|\bfdisk\b|\bdiskutil\b"), "磁盘/分区操作"),
    (re.compile(r":\(\)\s*\{"), "fork 炸弹"),
    (re.compile(r"\bshutdown\b|\breboot\b|\bhalt\b"), "关机或重启"),
    (re.compile(r"\bsudo\b|\bsu\b\s+-"), "提权执行"),
    (re.compile(r"\bchmod\b\s+(-R\s+)?777\b"), "放宽权限（chmod 777）"),
    (re.compile(r"\bchown\b[^\n|;&]*\broot\b"), "把属主改成 root"),
    (re.compile(r"\bgit\s+push\b[^\n|;&]*(-f\b|--force)"), "强制推送（git push --force）"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "丢弃本地改动（git reset --hard）"),
    (re.compile(r"\bgit\s+clean\b[^\n|;&]*-[a-zA-Z]*f"), "删除未跟踪文件（git clean -f）"),
    (re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(ba|z|k|d)?sh\b"), "下载并执行远程脚本"),
    # 重定向到系统目录。注意 `2>/dev/null` 这种丢弃输出的写法满地都是，
    # 不能算「写入系统目录」——否则几乎每条命令都会被拦，拦截就失去意义了。
    (re.compile(r">\s*/(etc|usr|bin|sbin|System|Library|boot|dev)(?!/(null|stdout|stderr|fd)\b)"), "写入系统目录"),
    (re.compile(r"\bkill(all)?\s+-9\b|\bkillall\b"), "强杀进程"),
    (re.compile(r"\bhistory\s+-c\b"), "清空命令历史"),
)


class PermissionState(AgentState):
    """图状态：记下这一轮运行用的权限档位。"""

    scode_permission_level: NotRequired[Annotated[str, PrivateStateAttr]]


class PermissionLevelMiddleware(AgentMiddleware[PermissionState, RunContext, Any]):
    """开跑前把权限档位记进 state，让 `when` 谓词有个稳定的判据。

    **为什么不能只读运行配置**：框架的 `when` 谓词在恢复时会再跑一次，且要求
    给出同样的答案。档位只从配置里读的话，恢复时客户端回传的值一变，结论就变
    （详见模块 docstring）。记进 state 之后，恢复时 `before_agent` 不会重跑
    （实测），state 里留的就是发起这轮运行时的那一档。

    子 agent 也要挂这个中间件：子 agent 的 `when` 谓词读的是**子 agent 的**
    state，不是父图的。
    """

    state_schema = PermissionState

    def before_agent(
        self,
        state: PermissionState,
        runtime: Runtime[RunContext],
        config: RunnableConfig,
    ) -> dict[str, Any] | None:
        """同步路径：记下这一轮的档位。"""
        level = permission_level(run_context_of(runtime).permissions)
        return {PERMISSION_LEVEL_STATE_KEY: level}

    async def abefore_agent(
        self,
        state: PermissionState,
        runtime: Runtime[RunContext],
        config: RunnableConfig,
    ) -> dict[str, Any] | None:
        """异步路径：同上（不碰文件系统，没有 blockbuster 风险）。"""
        return self.before_agent(state, runtime, config)


def permission_level(raw: str | None) -> str:
    """把 context 里的档位归一成合法值，不认识就按默认档走。"""
    if isinstance(raw, str) and raw in VALID_LEVELS:
        return raw
    return DEFAULT_PERMISSION_LEVEL


def dangerous_reason(command: str) -> str | None:
    """命令命中危险模式时返回原因，没命中返回 None。"""
    if not command:
        return None
    for pattern, reason in DANGEROUS_PATTERNS:
        if pattern.search(command):
            return reason
    return None


def is_dangerous_command(command: str) -> bool:
    """命令是否命中危险模式。"""
    return dangerous_reason(command) is not None


def _command_of(request: ToolCallRequest) -> str:
    args = request.tool_call.get("args")
    if not isinstance(args, dict):
        return ""
    command = args.get("command")
    return command if isinstance(command, str) else ""


def _level_of(request: ToolCallRequest) -> str:
    """这一轮用的权限档位。

    **优先读 state 里记的那个**（开跑时 `PermissionLevelMiddleware` 写下的），
    读不到才退回运行配置。理由见模块 docstring：谓词在恢复时会再跑一次，
    必须给出同样的答案。
    """
    state = request.state or {}
    recorded = state.get(PERMISSION_LEVEL_STATE_KEY)
    if isinstance(recorded, str) and recorded in VALID_LEVELS:
        return recorded
    return permission_level(run_context_of(request.runtime).permissions)


def should_interrupt(request: ToolCallRequest) -> bool:
    """`execute` 的 `interrupt_on` when 谓词：这次调用要不要先问人。

    判据看运行期传进来的权限档位：
    - `auto`：不拦
    - `manual`：每条命令都拦
    - `normal`：命中危险模式才拦
    """
    level = _level_of(request)
    if level == LEVEL_AUTO:
        return False
    if level == LEVEL_MANUAL:
        return True
    return is_dangerous_command(_command_of(request))


def should_interrupt_delete(request: ToolCallRequest) -> bool:
    """`delete` 的 `interrupt_on` when 谓词：只有 `manual` 档拦。

    **为什么 `delete` 也要拦**：`delete` 删目录是**递归**的（框架的工具说明
    写得很清楚：「Deleting a directory removes it and everything inside it」），
    跟 `rm -rf` 等价。但 `delete` 是文件工具、不走 `execute`，光拦 `execute`
    的话，模型换个工具就把确认绕过去了——「危险操作走人工确认」这个承诺就漏了。

    只在 `manual` 档拦：删文件是 code agent 的日常，`normal` 档拦它太吵。
    """
    return _level_of(request) == LEVEL_MANUAL


def _file_path_of(request: ToolCallRequest) -> str:
    """这次文件工具调用写的是哪个路径（`write_file` / `edit_file` 的 `file_path`）。"""
    args = request.tool_call.get("args")
    if not isinstance(args, dict):
        return ""
    path = args.get("file_path")
    return path if isinstance(path, str) else ""


def _workspace_paths() -> WorkspacePaths | None:
    """当前运行的工作空间（两种路径形态）；拿不到就返回 `None`。

    **只读缓存**：热路径（每次工具调用）都会走到这里，不能碰文件系统。
    缓存由 `WorkspaceMiddleware.before_agent` 每轮刷新、`wrap_model_call`
    兜底补齐，正常情况下都是命中。
    """
    try:
        return current_workspace_paths()
    except Exception:  # noqa: BLE001 —— 判据不能把整轮 run 带崩
        return None


def memory_scope_of(
    path: str,
    workspace: WorkspacePaths | None = None,
) -> str | None:
    """这个路径属于哪个记忆作用域；不是记忆文件就返回 `None`。

    `user` = 用户级（`~/.scode/AGENTS.md`，跨所有工作空间共用）
    `project` = 项目级（`<工作空间>/AGENTS.md`，只对这个项目有效）

    **纯字符串判断，不碰文件系统**——见 `is_memory_path` 的说明。

    `workspace` 传当前工作空间的两种形态；传 `None` 表示拿不到（这时对
    `AGENTS.md` 走保守兜底，见下面）。
    """
    if not path:
        return None
    # 虚拟路径
    if path == USER_MEMORY_SOURCE:
        return "user"
    if path == LEGACY_USER_MEMORY_SOURCE:
        return "user"
    if path == PROJECT_MEMORY_SOURCE:
        return "project"
    if path == LEGACY_PROJECT_MEMORY_SOURCE:
        return "project"

    # 宿主绝对路径。用户级：精确等于 $SCODE_HOME/AGENTS.md（`~` 展开后）。
    # **不按文件名匹配**：`AGENTS.md` 太通用，项目里随便一个都不该被当成
    # 用户级记忆。
    try:
        expanded = os.path.expanduser(path)
    except Exception:  # noqa: BLE001 —— 判据不能把整轮 run 带崩
        expanded = path
    try:
        if expanded == str(user_memory_path()):
            return "user"
        if expanded == str(legacy_user_memory_path()):
            return "user"
    except Exception:  # noqa: BLE001 —— 同上
        pass

    # 项目级：`<工作空间>/AGENTS.md`。**必须按工作空间根匹配，不能按
    # basename**——`AGENTS.md` 在项目里到处都是，`docs/AGENTS.md` 不是记忆。
    # 两种形态都试：模型手里可能是软链形态（用户手打的），也可能是真实
    # 形态（系统提示词里给的）。
    if workspace is not None:
        for root in workspace.candidates():
            target = os.path.normpath(str(root / MEMORY_FILENAME))
            if os.path.normpath(expanded) == target:
                return "project"
    elif os.path.basename(path) == MEMORY_FILENAME:
        # 拿不到工作空间时的**保守兜底**：宁可多拦，也不能漏——漏了等于
        # 记忆写入绕过了人工确认。
        return "project"

    # 旧版项目级：basename 是 `.scode-memory.md`，名字唯一，任何工作空间下
    # 的都算。
    if os.path.basename(path) == LEGACY_MEMORY_FILENAME:
        return "project"
    return None


def is_memory_path(path: str, workspace: WorkspacePaths | None = None) -> bool:
    """这个路径是不是 agent 的长期记忆文件。

    **纯字符串判断，不碰文件系统**。`when` 谓词跑在工具调用链上，而
    `langgraph dev` 装了 blockbuster——事件循环里的同步 FS 调用（`os.stat` /
    `os.readlink`）会被拦下来，整个 run 挂掉。判据必须只靠字符串。

    认这几种写法：

    - 虚拟路径 `/AGENTS.md`（项目级）、`/user-memory/AGENTS.md`（用户级）
    - 宿主绝对路径：`<工作空间>/AGENTS.md`——软链形态、真实形态都认
      （哪个工作空间都一样）
    - 用户级绝对路径：精确等于 `$SCODE_HOME/AGENTS.md`（`~` 展开后）

    两条**故意不按文件名匹配**：`AGENTS.md` 太通用，项目里随便一个
    `docs/AGENTS.md` 都不该被当成记忆——用户级只认精确等于
    `$SCODE_HOME/AGENTS.md` 的那个，项目级只认工作空间根的那一个。

    拿不到工作空间时对 `AGENTS.md` 走保守兜底（按 basename 判）：宁可多拦
    一次，也不能让记忆写入绕过人工确认。
    """
    return memory_scope_of(path, workspace) is not None


def should_interrupt_memory(request: ToolCallRequest) -> bool:
    """写记忆文件时要不要先问人。

    **为什么记忆写入也要拦**：它是最需要拦的一条「影响未来所有会话」的写路径
    （不是唯一：`/user-skills/` 等全局 skill 路径同样影响后续会话，见 backend.md §5 / §6）。
    代码写错了改掉就行；记忆写错了会一直影响后面每一个会话——用户级的那条
    还会跟着你到每一个项目——而且没人会知道它是什么时候、为什么写错的。
    详见 `docs/backend/backend.md` 的 §3.6。

    **档位**：`normal` 和 `manual` 都拦，`auto` 不拦（`auto` 的语义就是
    「不要打断我」）。记忆写入不像 `execute` 那样频繁，代价可以接受。

    **判据只看路径**，不看内容——内容每次调用都不一样，恢复时会给出不同
    答案，框架会直接抛 `ValueError`（decisions 数量对不上）。
    """
    level = _level_of(request)
    if level == LEVEL_AUTO:
        return False
    return is_memory_path(_file_path_of(request), _workspace_paths())


def _describe_memory(
    tool_call: ToolCall,
    state: AgentState[Any],
    runtime: Runtime[RunContext],
) -> str:
    """写记忆的确认卡片说明：写哪个文件、什么作用域、影响多大、内容是什么。"""
    args = tool_call.get("args")
    if not isinstance(args, dict):
        args = {}
    path = args.get("file_path")
    path = path if isinstance(path, str) else "（路径未知）"
    scope = memory_scope_of(path, _workspace_paths())

    if scope == "user":
        scope_text = "**用户级**（`~/.scode/AGENTS.md`）—— 跨所有工作空间共用"
        impact = "它会跟着你到**每一个**项目。"
    else:
        scope_text = "**项目级**（工作空间根的 `AGENTS.md`）—— 只对这个项目有效"
        impact = "它只影响**当前这个项目**。"

    parts = [
        "这条命令会写入 agent 的**长期记忆**——之后每个会话开始时，"
        "这段内容都会作为系统提示词的一部分发给大模型。",
        "",
        f"文件：`{path}`",
        f"作用域：{scope_text}",
        "",
        impact,
        "写错了不会立刻生效（当前会话读的是会话开始时的快照），但"
        "**下个会话就会生效**，而且没人会提醒你。",
    ]

    if scope == "project":
        parts.extend(
            [
                "",
                "⚠️ **这个文件就是项目自己的 `AGENTS.md`**，里面可能已经有别人写的"
                "项目说明。整份覆盖会把那些内容冲掉——要保留原有内容，就让模型改用 "
                "`edit_file` 追加或融合，而不是 `write_file` 整份重写。",
            ]
        )

    # 预览要写进去的内容。write_file 是 content，edit_file 是 new_string。
    content = args.get("content")
    if not isinstance(content, str):
        content = args.get("new_string")
    if isinstance(content, str) and content.strip():
        preview = content if len(content) <= 600 else content[:600] + "…"
        parts.extend(["", "内容：", preview])

    return "\n".join(parts)


def _workspace_hint() -> str:
    """工作目录（给确认卡片显示）。

    命令是相对路径时，它在哪执行取决于工作空间——用户得知道是哪一层目录。
    """
    try:
        return str(current_workspace())
    except (WorkspaceError, ValueError, RuntimeError):
        return ""


def _describe_execute(
    tool_call: ToolCall,
    state: AgentState[Any],
    runtime: Runtime[RunContext],
) -> str:
    """`execute` 的确认卡片说明：命令 + 命中的危险原因 + 工作目录。"""
    args = tool_call.get("args")
    command = args.get("command") if isinstance(args, dict) else None
    if not isinstance(command, str):
        command = ""
    parts = ["这条命令会在你的机器上真的执行。"]
    reason = dangerous_reason(command)
    if reason:
        parts.append(f"命中危险模式：{reason}")
    workspace = _workspace_hint()
    if workspace:
        parts.append(f"工作目录：{workspace}")
    return "\n\n".join(parts)


def _describe_delete(
    tool_call: ToolCall,
    state: AgentState[Any],
    runtime: Runtime[RunContext],
) -> str:
    """`delete` 的确认卡片说明：删什么 + 不可撤销。"""
    args = tool_call.get("args")
    path = args.get("file_path") if isinstance(args, dict) else None
    if not isinstance(path, str) or not path:
        path = "（路径未知）"
    parts = [f"这条命令会永久删除 `{path}`，不可撤销。"]
    parts.append("删目录会连里面的内容一起删掉。")
    workspace = _workspace_hint()
    if workspace:
        parts.append(f"工作目录：{workspace}")
    return "\n\n".join(parts)


def should_interrupt_mcp(request: ToolCallRequest) -> bool:
    """MCP 工具的 `interrupt_on` when 谓词：`manual` 档下拦所有写到服务器的调用。

    **只在 `manual` 档拦**：`normal` 是「只拦已知危险模式」的过滤器，MCP 工具
    的行为由服务器定义，没有可复现的「危险模式」可匹配；`manual` 才是用户明确
    要求「每一步都先问我」的档位。`auto` 档不拦。

    **只读工具在建图时就被排除在 `interrupt_on` 之外了**（`readOnlyHint is True`），
    所以这个谓词不用再看工具元数据——`when` 在 batched 模式下拿到的
    `ToolCallRequest.tool` 是 None（见框架的 `InterruptOnConfig.when` 文档）。
    """
    return _level_of(request) == LEVEL_MANUAL


def _is_read_only_mcp_tool(tool: BaseTool) -> bool:
    """MCP 工具是否声明了只读。

    `readOnlyHint` 是**服务器自己声明的**（MCP 工具注解），不是可信边界：
    声明只读不等于真的只读。这里只用它决定「要不要打扰用户」——不声明就按
    有副作用处理。
    """
    metadata = tool.metadata or {}
    return metadata.get("readOnlyHint") is True


def _mcp_server_of(tool: BaseTool) -> str:
    """工具属于哪个 MCP 服务器（`graph/mcp.py` 加载时写进 metadata）。"""
    metadata = tool.metadata or {}
    server = metadata.get("mcp_server")
    return server if isinstance(server, str) else "unknown"


def _describe_mcp(
    server: str,
) -> Callable[[ToolCall, AgentState[Any], Runtime[RunContext]], str]:
    """MCP 工具的确认卡片说明：来自哪个服务器 + 完整参数。"""

    def describe(
        tool_call: ToolCall,
        state: AgentState[Any],
        runtime: Runtime[RunContext],
    ) -> str:
        args = tool_call.get("args")
        rendered = (
            json.dumps(args, ensure_ascii=False, indent=2, default=str) if args else "{}"
        )
        if len(rendered) > 1200:
            rendered = f"{rendered[:1200]}\n…（参数过长，已截断）"
        return (
            f"这个工具来自 MCP 服务器 `{server}`，调用会在服务器上真的执行。"
            f"\n\n参数：\n{rendered}"
        )

    return describe


def should_interrupt_compaction(request: ToolCallRequest) -> bool:
    """整理长期记忆（`compact_memory` 工具）要不要先问人。

    **跟写记忆同一个档位规则**：`auto` 不拦（"不要打断我"），`normal` 和
    `manual` 都拦。

    理由跟 `should_interrupt_memory` 一样：折叠是**机器改记忆**——它把用户级
    记忆里较早的条目换成摘要，摘要可能失真，而且错了没人知道（记忆会一直
    影响后面每个会话）。所以要让人在卡片上看到「原来 N 条 → 折叠后 M 条」
    和折叠后的全文再决定。

    **没有待写结果就不拦**：折叠结果不在状态里（不是通过 `/compact-memory`
    触发的，或内容不多没折）时，工具自己会返回「没有待写入的折叠结果」——
    没什么要确认的，弹张空卡只会让人白点一次。

    档位从 **state 里记的那一档**读（见 `_level_of`），不用客户端回传的值——
    恢复时谓词会再跑一次，必须给出同样的答案。判「有没有结果」也读 state：
    恢复时状态从 checkpoint 里读出来，跟中断时是同一份。
    """
    state = request.state or {}
    prepared = state.get(COMPACTION_STATE_KEY)
    if not isinstance(prepared, dict) or prepared.get("status") != "ready":
        return False
    return _level_of(request) != LEVEL_AUTO


def _describe_compaction(
    tool_call: ToolCall,
    state: AgentState[Any],
    runtime: Runtime[RunContext],
) -> str:
    """整理记忆的确认卡片说明：折叠前后对比 + 折叠后的全文。

    折叠结果在图状态里（`memory_compact.py` 算好写进去的），说明函数直接从
    state 取——不自己重算一遍，免得两处算出来的不是一回事。
    """
    return describe_compaction(state)


def build_interrupt_on(
    mcp_tools: list[BaseTool] | None = None,
) -> dict[str, InterruptOnConfig]:
    """给 `create_deep_agent` 的 interrupt_on 配置。

    拦四类工具：

    - `execute`：执行 shell 命令。`normal` 档只拦命中危险模式的，`manual` 档
      每条都拦。
    - `delete`：删文件/删目录（目录是递归的）。只在 `manual` 档拦。
    - **非只读的 MCP 工具**：只在 `manual` 档拦。写文件、发消息、改数据库这类
      副作用不经过 shell，光拦 `execute` 就等于留了另一扇门。
    - **写记忆文件**（`write_file` / `edit_file`）：`normal` 和 `manual` 档都拦，
      但**只拦目标是记忆文件的那次调用**——写代码不受影响。
    - **整理长期记忆**（`compact_memory`）：机器把用户级记忆里较早的条目换成
      摘要，跟写记忆同一个档位规则。

    **不拦文件写入类工具**（`write_file` / `edit_file`）：那是 code agent 的
    日常，动辄就拦等于没法干活；真正不可逆的是删除和 shell 命令。
    **例外是写记忆**——它是最需要拦的一条「影响未来所有会话」的写路径（见
    `should_interrupt_memory`；全局 skill 路径目前不在这个判定里）。

    **MCP 工具不给 `edit` 决策**：参数结构由服务器定义，改错一个字段可能比
    拒绝更糟；要改就让模型重发一次，顺便再过一遍 schema 校验。

    `execute` 允许 `edit` 决策：用户可以在确认卡片上把命令改完再执行，
    不用「拒绝 → 模型重写 → 再问」地绕一圈。**改完的命令不会再过一遍危险
    模式判定**——那是用户自己敲的，他比你清楚。

    **写记忆也不给 `edit` 决策**：前端能改的只是 `file_path`（路径），
    改路径不等于改内容——用户改完路径，写进去的还是原来那段内容，纯误导。
    要改内容就拒绝，然后在对话里说清楚，让模型重写。
    """
    interrupt_on: dict[str, InterruptOnConfig] = {
        "execute": {
            "allowed_decisions": ["approve", "edit", "reject"],
            "when": should_interrupt,
            "description": _describe_execute,
        },
        "delete": {
            "allowed_decisions": ["approve", "reject"],
            "when": should_interrupt_delete,
            "description": _describe_delete,
        },
        # 写记忆：注册在工具名上，但谓词只看路径——写普通文件返回 False，
        # 不拦。只有目标是记忆文件的那次调用才挂起。
        "write_file": {
            "allowed_decisions": ["approve", "reject"],
            "when": should_interrupt_memory,
            "description": _describe_memory,
        },
        "edit_file": {
            "allowed_decisions": ["approve", "reject"],
            "when": should_interrupt_memory,
            "description": _describe_memory,
        },
        # 整理长期记忆：机器把用户级记忆里较早的条目换成摘要。
        # 跟写记忆同一个档位规则——`auto` 不拦，其余都拦。
        "compact_memory": {
            "allowed_decisions": ["approve", "reject"],
            "when": should_interrupt_compaction,
            "description": _describe_compaction,
        },
    }

    for tool in mcp_tools or []:
        if _is_read_only_mcp_tool(tool):
            continue
        interrupt_on[tool.name] = {
            "allowed_decisions": ["approve", "reject"],
            "when": should_interrupt_mcp,
            "description": _describe_mcp(_mcp_server_of(tool)),
        }

    return interrupt_on
