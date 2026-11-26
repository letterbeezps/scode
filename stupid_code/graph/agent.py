from deepagents import RubricMiddleware, create_deep_agent

from stupid_code.config.model import load_model
from stupid_code.config.prompts import SYSTEM_PROMPT
from stupid_code.config.subagent import load_subagents
from stupid_code.graph.ask_user import AskUserMiddleware
from stupid_code.graph.backend import build_backend
from stupid_code.graph.compaction import (
    build_compaction_middleware,
    build_compaction_tool_middleware,
)
from stupid_code.graph.goal import build_goal_middleware
from stupid_code.graph.goal_flow import apply_goal_flow_policy, build_goal_flow_middlewares
from stupid_code.graph.mcp import load_mcp_tools
from stupid_code.graph.memory import build_memory_middleware
from stupid_code.graph.memory_compact import build_memory_compaction_middleware
from stupid_code.graph.model_switch import (
    ChatModelSwitchMiddleware,
    apply_model_switch_policy,
)
from stupid_code.graph.permissions import PermissionLevelMiddleware, build_interrupt_on
from stupid_code.graph.repeated_calls import RepeatedCallMiddleware
from stupid_code.graph.run_context import RunContext
from stupid_code.graph.skills import build_skills_middleware
from stupid_code.graph.subagent_policy import apply_subagent_policies
from stupid_code.graph.subagent_trace import SubagentSessionBinder, SubagentSessionState
from stupid_code.graph.thinking_history import ThinkingHistoryMiddleware
from stupid_code.graph.todo import build_todo_middleware
from stupid_code.graph.truncated_turn import TruncatedTurnMiddleware
from stupid_code.graph.workspace import WorkspaceMiddleware

# 真实 backend：文件操作落工作空间的真实磁盘，execute 直接在本机跑 shell。
backend = build_backend()

# 启动时带的默认模型。运行期切换见 graph/model_switch.py：
# 前端把选中的模型 id 放进 run 的 context，中间件在每次模型调用前换掉
# request.model —— 不需要重启后端。
default_model = load_model()

# 摘要中间件：顶掉 create_deep_agent() 自带的那份（靠 .name 匹配原地替换），
# 加两件事——用户发 /compaction 时强制压缩一次；写摘要用当前选中的模型。
compaction = build_compaction_middleware(default_model, backend)

# MCP 服务器的工具：建图时按 conf/mcp.json 取一次，交给框架当普通工具。
# 服务器连不上只少它那几个工具，不会让后端起不来。见 graph/mcp.py
mcp_tools = load_mcp_tools()

# 执行命令前的人工确认：按运行期传来的权限档位决定拦不拦，
# 拦下时图挂起等前端批准/拒绝——见 graph/permissions.py
# 非只读的 MCP 工具也在这里登记：manual 档下同样要确认
interrupt_on = build_interrupt_on(mcp_tools=mcp_tools)

# 验收闭环（beta API）：图状态里有 `rubric` 时激活——agent 每次要
# 收尾（模型不再调工具）时，由独立的 grader 子 agent 按 rubric 逐条验收
# 本次 transcript，不通过就注入 gap 反馈跳回模型返工（最多 max_iterations
# 轮），通过才正常结束。没有 rubric 时两个钩子都直接返回，等于不存在。
#
# ① grader 用的模型在**建图时固定**：ChatModelSwitchMiddleware 只换主 agent
#    的 request.model，管不到 grader 子 agent——所以这里给 default_model。
# ② rubric 走 **input** 而不是 context：它是框架的公开 state key（按 thread
#    粘滞）。**唯一的写者是 `/goal` 流程**（graph/goal_flow.py 的审阅节点），
#    前端不随 run 送这个键。
# ③ 位置不敏感：只有 before_agent / after_agent 钩子，不碰提示词不碰模型。
# ④ 反馈消息进对话历史，带 lc_source="rubric_grader" 标记；验收状态在
#    state 的 _rubric_status（PrivateStateAttr，从 /threads/{id}/state 读）。
rubric = RubricMiddleware(model=default_model, max_iterations=3)

graph = create_deep_agent(
    model=default_model,
    system_prompt=SYSTEM_PROMPT,
    # 来自 conf/subagents.toml；文件不存在时为空列表，
    # deepagents 自带的 general-purpose subagent 照常可用。
    # 这里统一收紧策略：子 agent 继承父级 interrupt_on；声明了 permissions 的
    # 子 agent 换无 shell 的 backend，并且不继承 MCP 工具（见 graph/backend.py）。
    # fork 子 agent 还会继承父级全部 middleware，所以再用
    # apply_model_switch_policy() 顶掉模型切换中间件，保证它用自己配置的模型。
    subagents=[
        apply_goal_flow_policy(
            apply_model_switch_policy(
                apply_subagent_policies(spec, default_interrupt_on=interrupt_on)
            )
        )
        for spec in load_subagents()
    ],
    # MCP 服务器的工具：建图时按 conf/mcp.json 取一次，交给框架当普通工具。
    # 服务器连不上只少它那几个工具，不会让后端起不来。见 graph/mcp.py
    tools=mcp_tools,
    backend=backend,
    # 每次 run 的任务参数（workspace / permissions / model / skills）走结构化
    # context，不再从 configurable 字典里按字符串键取。见 graph/run_context.py
    context_schema=RunContext,
    # 图状态里多一个通道存子 agent 的会话过程（transcript）。
    # 子 agent 写、框架带回、这里声明——前端从 /threads/{id}/state 读它，
    # 刷新页面后子 agent 的会话页还在。见 graph/subagent_trace.py
    state_schema=SubagentSessionState,
    # skill 源：**全局**的那份是静态的（`GLOBAL_SKILL_SOURCES`）——它不依赖
    # 工作空间，可以写死。项目级的那份不行（工作空间是运行期参数），由
    # 下面的 build_skills_middleware() 每轮现算。
    #
    # **不要给 create_deep_agent 传 skills=**：传了之后 deepagents 会在 core
    # 栈里挂一份自己的 SkillsMiddleware，我们的中间件只能「顶替」它——顶替
    # 保留的是 core 栈里的位置（tail，比记忆中间件更内层），skill 块就会
    # 跑到记忆块后面，记忆块就不再是系统提示词的最后一块了。
    # 不传的话我们的中间件落进自定义区（排在记忆前面），块序才对。
    #
    # 长期记忆：读用户级 + 项目级两份记忆文件（可选，不会自动创建）。
    # 走 middleware 参数而不是 create_deep_agent 的 memory 参数，
    # 这样能自己指定读文件的 backend——见 graph/memory.py 的说明
    #
    # 顺序：切换中间件放在最前，让它在最外层——这样内层的
    # AnthropicPromptCachingMiddleware / MemoryMiddleware 看到的是
    # 已经换过的模型，缓存断点才会按新模型决定加不加。
    #
    # 工作空间中间件紧随其后：它每轮开跑前校验工作空间（不存在就直接报错），
    # 把解析结果刷进缓存，并把绝对路径写进系统提示词。它必须排在记忆中间件
    # 前面——记忆中间件要用同一份缓存决定从哪个目录读记忆。
    #
    # skill 中间件排在记忆中间件**前面**：记忆块要留在系统提示词的最后一块
    # （prompt-caching 的断点落在那一块上）。skill 块在记忆块之前，同样在
    # 缓存范围内。
    #
    # ⚠️ 上面这段**跟实际块序对不上**，机制是这样的：deepagents 0.7.28 看到我们
    # 传了 `SkillsMiddleware`（`isinstance` + `.name` 都对得上），会自己按
    # `_passed_skills_sources` 在 core 栈的 skills 槽位放一份框架自带的
    # `SkillsMiddleware`；我们那份按 `.name` 原地替换掉它；而自定义中间件整块是
    # **插在那个槽位上**的——替换完的 skill 中间件被推到了自定义块的**末尾**。
    # 真实块序（2026-11-23 在真实图上抓的）：
    #   作者提示词 → shell 路径 → 工作空间 → 问用户 → 任务清单 → 长期记忆 → 技能库
    # 记忆块**不是**最后一块，技能块在它后面。断点仍然落在记忆块上
    # （MemoryMiddleware 往它当时看到的最后一块加 cache_control），代价是
    # 技能块落在断点之外、每轮不进缓存。
    # 想把技能块挪到记忆块前面，只能让它不进 core 槽位——那要改 `.name`，
    # 而改了 `.name`，deepagents 就不会把 skill 源传给 general-purpose 子 agent
    # 了（子 agent 会失去 skill）。取舍留到专门改这块时再定。
    #
    # ask_user 中间件同样排在记忆中间件前面：它往系统提示词里追加一段
    # 「什么时候该问用户」的说明，排在后面会把记忆块挤到最后一块之外。
    # 它挂在 after_model 上——模型这一轮调了 ask_user 就在那里挂起，
    # 前端弹卡片问用户；**工具一个都还没执行**，恢复时不会重复跑副作用
    # （见 graph/ask_user.py 的模块 docstring）。
    #
    # 任务清单中间件也排在记忆中间件前面（见下面那条注释）——它同样靠
    # wrap_model_call 追加系统提示词块，放记忆后面就会落到缓存断点之外。
    #
    # 重复调用中间件排在最后：它只在工具调用的路径上插一刀（拦截同一个 tool
    # 用同一组参数反复失败），不碰提示词、不碰模型，跟别人的顺序无关。
    # 它靠扫消息历史判定连续失败，不写图状态，所以放在哪都不影响别的中间件。
    middleware=[
        ChatModelSwitchMiddleware(),
        # 发模型前剥掉历史里的思考块（最后一条 assistant 消息的保留）。
        #
        # **位置必须在压缩中间件外面**：压缩按「真正发给模型的规模」判阈值，
        # 剥完再算才算得准——不然拿含思考的虚高数字判，等于阈值凭空少一半
        # （实测一条会话里思考占 63.8% 的字符）。
        #
        # 图状态里的原始消息不动：思考块照样留在 checkpoint 里，前端刷新页面
        # 照样能还原「思考过程」给人看。这只是不让模型读自己的旧内心戏。
        ThinkingHistoryMiddleware(),
        WorkspaceMiddleware(),
        # 权限档位记进 state：HITL 的 when 谓词在恢复时会再跑一次，必须给出
        # 同样的答案，只读客户端回传的值会被档位变化带偏（详见 permissions.py）
        PermissionLevelMiddleware(),
        # 把子 agent 的 transcript 跟父图的工具调用对上号。
        # 排在权限中间件之后：它只是改写 task 工具返回值里的一个键，
        # 不碰提示词、不碰模型，跟别人的顺序无关。
        SubagentSessionBinder(),
        compaction,
        # compact_conversation 工具：模型自己也能压缩上下文窗口
        build_compaction_tool_middleware(compaction),
        # skill：发现全局 + 项目级两份目录，并把用户勾选的钉进上下文
        build_skills_middleware(backend),
        # 问用户：模型遇到需要拍板的地方时调 ask_user，图挂起等回答
        AskUserMiddleware(),
        # 任务清单：模型用 write_todos 规划长任务、跟踪进度。
        #
        # **deepagents 0.7.28 不默认带它**——框架只有 openai-codex 那一个
        # harness profile 会自己加 TodoListMiddleware（见
        # deepagents/profiles/harness/_openai_codex.py），本项目的模型命不中，
        # 所以必须显式挂。
        #
        # **位置必须在记忆中间件前面**：它靠 wrap_model_call 往系统提示词里追加
        # 一段说明。中间件列表里越靠前越外层，越靠后追加的块越靠后——记忆块要
        # 留在缓存断点上（MemoryMiddleware 往它当时看到的最后一块加
        # cache_control）。放它后面，清单块就落到断点之外、每轮不进缓存了。
        #
        # 它**不进** core 栈的固定槽位（不像 skill 中间件那样被 deepagents
        # 接管），所以这里列表里的位置就是它的最终位置。
        build_todo_middleware(),
        # 目标与验收标准：把 rubric 送进**主 agent** 的上下文，让它干活时就知道
        # 「什么算做完」。
        #
        # 框架的 RubricMiddleware 只把 rubric 喂给 grader 子 agent——主 agent
        # 在干活时看不到标准，等于拿错尺子量自己的活。这个中间件补上这一段。
        #
        # **位置同样必须在记忆中间件前面**：它也是靠 wrap_model_call 往系统提示词
        # 追加一块，理由跟上面的清单中间件一样（放后面就落到缓存断点之外）。
        #
        # 没有 rubric 的 run 它等于不存在（不追加任何块）。
        build_goal_middleware(),
        # /goal 流程：认出斜杠命令 → 只读侦察 agent 起草验收标准 → 挂起等人
        # 审阅 → 定稿写进 rubric。
        #
        # **两个中间件，顺序不能换**：框架把每个中间件的 before_agent 串成
        # 一条链，前一个节点的返回值先落进状态，后一个才拿得到——审阅节点要
        # 读起草节点写下的草稿（不然恢复时得重新起草一遍，用户审的第一版
        # 和最后定稿的会是两版）。
        #
        # **必须排在 rubric（框架的 RubricMiddleware）前面**：审阅节点写完
        # rubric 之后框架那个 before_agent 才跑，它要看到新 rubric 才会重置
        # 评分簿记。
        *build_goal_flow_middlewares(default_model),
        # 整理长期记忆：用户发 /compact-memory 时，把用户级记忆里较早的条目
        # 折叠成摘要（内容不多就直接返回，不调模型）。
        #
        # **位置必须在记忆中间件前面**：它也往系统提示词里追加一块，排在后面
        # 就会把记忆块挤到最后一块之外——记忆块的位置是 prompt-caching 断点
        # 落的地方（见 AGENTS.md 第 9、21 条）。
        build_memory_compaction_middleware(backend, default_model),
        build_memory_middleware(),
        RepeatedCallMiddleware(),
        # 回合被输出上限截断时的兜底：续跑一次，别让整轮对话就此断掉。
        #
        # **位置在最里层**：续跑只需要重新发一次模型请求，外层那些改提示词、
        # 改状态的中间件不该跟着重跑一遍。
        TruncatedTurnMiddleware(),
        # 验收闭环：见上面的 rubric 说明。挂在最后（after_agent 钩子，
        # 位置不敏感，只是让「按请求路径插刀」的几个排在一起）
        rubric,
    ],
    interrupt_on=interrupt_on,
)
