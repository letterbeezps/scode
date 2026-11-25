/**
 * 领域类型定义。
 *
 * 与《总体设计文档》5. 核心数据模型保持一致，字段名沿用 LangGraph Platform
 * 的 snake_case 约定，避免在前端做一次无意义的重命名。
 */
import type { PermissionLevel } from '../lib/permissions'

/* ------------------------------------------------------------------ 对话线程 */

export type ThreadStatus = 'idle' | 'busy' | 'interrupted' | 'error'

/**
 * 一个会话（LangGraph 的 thread）。
 *
 * 平台的 Thread 结构里**没有 title 字段**，标题是前端自己定义的，
 * 存在 thread 的 metadata.title 里（见 api/thread.ts 的 toThread）。
 * 这样标题跟着 thread 走，刷新页面还在——只存在前端内存里的话重载就没了。
 */
export interface Thread {
  thread_id: string
  /** 来自 metadata.title，没有就是空串 */
  title: string
  created_at: string
  updated_at: string
  /** 平台会往里塞 graph_id / assistant_id，以及我们的 title */
  metadata?: Record<string, unknown>
  status?: ThreadStatus
}

/** 平台 run 的状态。页面恢复时用它判断是否还有任务在跑。 */
export type RunStatus = 'pending' | 'running' | 'error' | 'success' | 'timeout' | 'interrupted'

export interface ThreadRun {
  run_id: string
  thread_id: string
  status: RunStatus
  created_at?: string
  updated_at?: string
}

/* ---------------------------------------------------------------------- 工具 */

export type ToolCallStatus = 'pending' | 'running' | 'success' | 'error'

export interface ToolResult {
  output: string
  /** 文件编辑时的 unified diff */
  diff?: string
  /** 本次工具调用涉及的文件路径 */
  files?: string[]
}

export interface ToolCall {
  id: string
  name: string
  args: Record<string, unknown>
  /** 执行结果，由 tool_result 事件异步填充 */
  result?: ToolResult
  status: ToolCallStatus
  error?: string
  /** 该工具调用的开始时间，用于展示耗时 */
  startedAt?: number
}

/* ---------------------------------------------------------------------- 消息 */

export type MessageRole = 'user' | 'assistant' | 'tool'

/**
 * 一条待人工确认的工具调用。
 *
 * 后端命中 HITL（图挂起等人批准）时，通过 LangGraph 的 `__interrupt__` 事件
 * 把要审的动作发过来。批准/拒绝之后前端用 `command.resume` 把决定送回去。
 */
export interface ApprovalRequest {
  /** 工具名，如 execute */
  name: string
  /** 工具参数（如 execute 的 command） */
  args: Record<string, unknown>
  /** 后端给的说明，命中危险模式时会写明原因 */
  description?: string
  /**
   * 这条动作允许的决定（来自后端 interrupt 的 `review_configs`）。
   *
   * 不是每条都一样的：`execute` 允许改完再执行（edit），`delete` 只允许
   * 批准/拒绝。卡片按这个渲染可选项。
   */
  allowedDecisions?: ApprovalDecisionType[]
}

/** 框架的四种决定类型。 */
export type ApprovalDecisionType = 'approve' | 'edit' | 'reject' | 'respond'

/* ------------------------------------------------------------------ 问用户 */

/**
 * 问题的回答方式。
 *
 * - `text`：自由文本
 * - `single`：单选（前端渲染成一组单选按钮）
 * - `multiple`：多选
 */
export type AskUserQuestionKind = 'text' | 'single' | 'multiple'

/**
 * agent 要问用户的一个问题。
 *
 * 后端 `stupid_code/graph/ask_user.py` 在模型调用 `ask_user` 工具时挂起图，
 * 把问题通过 LangGraph 的 `__interrupt__` 事件发过来。用户回答后前端用
 * `command.resume` 把答案送回去。
 */
export interface AskUserQuestion {
  /**
   * 题目 id（后端生成，形如 `q1`、`q2`）。
   *
   * **不是模型给的**——模型没有稳定的标识可用。回传答案时用它做 key，
   * 所以前端不能自己重新编号。
   */
  id: string
  /** 问题正文 */
  question: string
  kind: AskUserQuestionKind
  /** 候选项。`text` 题型为空数组 */
  options: string[]
  /** 用户是否必须回答。必答题没答完时提交按钮不可用 */
  required: boolean
}

/** 一次提问（一个 `ask_user` 调用带来的全部问题）。 */
export interface AskUserRequest {
  questions: AskUserQuestion[]
}

/**
 * 答案表：题目 id → 答案。
 *
 * 文本题是字符串，选择题是字符串数组。题目 id 对不上（老卡片、后端重算了
 * id）时后端会当成「用户没回答」，所以前端必须原样回传后端给的 id。
 */
export type AskUserAnswers = Record<string, string | string[]>

/* ------------------------------------------------------------------ goal 审阅 */

/**
 * agent 起草的验收标准，等人审阅。
 *
 * 后端 `stupid_code/graph/goal_flow.py` 在 `/goal` 流程的第 ② 段挂起图，
 * 把起草结果通过 `__interrupt__` 发过来（载荷的 `type` 是 `goal_review`）。
 * 用户可以接受、可以改、也可以打回让 agent 重写。
 */
export interface GoalReviewRequest {
  /** 用户原始目标（`/goal` 后面那截） */
  goal: string
  /** 侦察 agent 整理过的目标（一句话说清「它」是啥） */
  objective: string
  /** 起草出来的验收标准 */
  criteria: string[]
  /** 第几轮审阅（1 = 第一版草稿） */
  round: number
  /** 最多允许打回重写几轮 */
  maxRounds: number
  /** 上一轮打回时用户给的反馈 */
  feedback?: string
}

/**
 * 用户对审阅卡片的回答。
 *
 * **接受和修改都要回传 `criteria`**：用户点头的就是这几条。后端恢复时会把
 * 上一次的恢复值重放一遍，等于又起草了一次——不回传的话，最后定稿的可能
 * 是用户没看过的那一版。
 */
export type GoalReviewDecision =
  | { action: 'accept'; criteria: string[] }
  | { action: 'edit'; criteria: string[] }
  | { action: 'reject'; feedback: string }

/**
 * 人工确认的决定。
 *
 * 字段名必须和框架的 `RejectDecision` 一致：拒绝理由叫 `message`，
 * 叫 `feedback` 的话框架认不出来，理由会被静默丢掉，模型只看到
 * 「用户拒绝了这次工具调用」。
 *
 * `edit` 的结构也照框架的 `EditDecision`：`edited_action` 是「改完要执行什么」，
 * 必须带 `name` 和 `args`。框架在 `wrap_tool_call` 里用它替换原来的调用，
 * 并在工具结果前面加一句「human reviewer replaced this tool call」告诉模型。
 */
export type ApprovalDecision =
  | { type: 'approve' }
  | { type: 'reject'; message?: string }
  | { type: 'edit'; edited_action: { name: string; args: Record<string, unknown> } }

/**
 * 一条助手消息内部的有序片段。
 *
 * 设计文档 4.1 要求 AssistantMessage 按“文本 + 代码块 + 工具调用混合排列”渲染，
 * 而 5.2 的 Message 只有 `content` 和 `tool_calls` 两个平级字段——平级字段无法表达
 * “先说一段话 → 调工具 → 再接着说”的顺序，所以渲染一律以 parts 为准。
 * content / tool_calls 仍然维护，供接口层与断言使用。
 */
export type MessagePart =
  | { kind: 'text'; text: string }
  /**
   * 模型的思考内容（reasoning）。
   *
   * 只有开了思考预算的模型（后端 [models.thinking]）才会有；
   * 协议把思考放在 content 的 `thinking` 块（Anthropic）或
   * `reasoning` 块（langchain 标准 content_blocks）里。
   */
  | { kind: 'thinking'; text: string }
  | { kind: 'tool'; call: ToolCall }
  /**
   * 一次待确认的动作组。
   *
   * 一次 interrupt 里可能含多个 action_request（模型一轮里发了多条命令），
   * 框架要求 resume 时给出**同样数量**的 decision，少一个就报
   * `Number of human decisions (N) does not match number of hanging tool calls (M)`。
   * 所以卡片存的是一组，不是一条。
   */
  | { kind: 'approval'; id: string; requests: ApprovalRequest[]; status: 'pending' | 'approved' | 'rejected' | 'edited' }
  /**
   * 一次待用户回答的提问。
   *
   * 和 approval 是两回事：approval 是「这次工具调用要不要放行」，
   * ask_user 是「这里需要你拍板，回答了我才能继续」。
   */
  | { kind: 'ask_user'; id: string; request: AskUserRequest; status: 'pending' | 'answered' }
  /**
   * 一次待审阅的验收标准。
   *
   * `/goal` 流程第 ② 段：agent 起草完标准，挂起等人点头。点头之后标准
   * 才会写进 rubric，主 agent 才开始干活。
   */
  | {
      kind: 'goal_review'
      id: string
      request: GoalReviewRequest
      status: 'pending' | 'accepted' | 'edited' | 'rejected'
    }

export interface Message {
  id: string
  thread_id: string
  role: MessageRole
  content: string
  tool_calls?: ToolCall[]
  tool_call_id?: string
  parts: MessagePart[]
  created_at: string
  /** 运行失败时写入，渲染为错误卡片 */
  error?: string
  /** 用户主动停止 */
  interrupted?: boolean
}

/* ------------------------------------------------------------ 子 agent 会话 */

/**
 * 子 agent 内部的一条消息。
 *
 * 后端把子 agent 的消息历史转成了普通对象（不是 LangChain 的消息类），
 * 因为图状态要进 checkpoint、前端拿到的也是 JSON。详见
 * `stupid_code/graph/subagent_trace.py`。
 */
export interface SubagentMessage {
  /** user / ai / tool / other */
  role: 'user' | 'ai' | 'tool' | 'other'
  /** 正文 */
  content: string
  /** 思考内容（Anthropic 的 thinking 块 / langchain 的 reasoning 块） */
  thinking?: string
  /** assistant 消息发起的工具调用 */
  tool_calls?: { id: string; name: string; args: Record<string, unknown> }[]
  /** tool 消息对应的工具调用 id */
  tool_call_id?: string
  /** tool 消息的工具名 */
  name?: string
}

/**
 * 一次子 agent 委派 = 一个子 agent 会话。
 *
 * 键是**父图里那条 `task` 工具调用的 id**——这样前端能把子 agent 的过程
 * 挂到对应的工具卡片上。
 */
export interface SubagentSession {
  /** 子 agent 的名字（规格里的 `name`，如 reviewer） */
  agent: string
  /** 父图里对应的 task 工具调用 id */
  tool_call_id: string
  /** 委派任务描述 */
  description?: string
  /** 子 agent 内部的完整消息历史 */
  messages: SubagentMessage[]
}

/* ------------------------------------------------------------------ 任务列表 */

export type TodoStatus = 'pending' | 'in_progress' | 'completed'

export interface Todo {
  content: string
  status: TodoStatus
  activeForm?: string
  /** 对应的工具调用 id，设计文档 7.6 要求点击 todo 能跳到该工具调用 */
  toolCallId?: string
}

/* ------------------------------------------------------------------ 任务参数 */

/**
 * 一次运行的任务参数。
 *
 * 不放在 permissions.ts 里是为了避免 lib 层反向依赖 store，
 * 而 run 请求体（api 层）需要的是这份快照。
 */
export interface RunOptions {
  /** 工作空间绝对路径。空字符串表示本次任务不选择工作空间 */
  workspace: string
  permissions: PermissionLevel
  /**
   * 选中的对话模型 id（`供应商名:模型名`）。
   * 空字符串表示不指定，后端就用它启动时带的默认模型。
   */
  model: string
  /**
   * 本次对话勾选的 skill 名字。
   *
   * 勾选的 skill 会被**钉进上下文**（`SKILL.md` 全文直接进对话历史），
   * 未勾选的只在系统提示词的 skill 列表里，agent 觉得相关时会自己读。
   */
  skills: string[]
}

/* ---------------------------------------------------------------------- 技能 */

/**
 * skill 的作用域。
 *
 * - `user`：全局，跨所有工作空间共用（磁盘上 `~/.scode/.agents/skills/`）
 * - `project`：项目级，只对当前工作空间有效（`<工作空间>/.agents/skills/`）
 */
export type SkillScope = 'user' | 'project'

/** 一个可用的 skill。 */
export interface SkillInfo {
  /** skill 标识（SKILL.md frontmatter 里的 name），勾选时用的就是它 */
  name: string
  /** 一句话说明这个 skill 干什么（frontmatter 里的 description） */
  description: string
  scope: SkillScope
  /** 来源目录的虚拟路径 */
  source: string
  /** SKILL.md 的虚拟路径。agent 用 `read_file` 读它 */
  path: string
}

/** `GET /admin/skills` 的响应 */
export interface SkillListResponse {
  /** 本次实际用的工作空间（后端回显的，软链已展开） */
  workspace: string
  skills: SkillInfo[]
}

/* -------------------------------------------------------- LangGraph 平台协议 */

/** LangGraph Platform 返回的 thread 列表是包了一层的 */
export interface ThreadListResponse {
  threads: Thread[]
}

/* ------------------------------------------------------------------ 模型管理 */
/**
 * 一个模型的完整描述（`GET /admin/models` 扁平数组里的一项）。
 *
 * 接口层按「模型」而不是「供应商」暴露：toml 内部虽然按 provider 分组避免
 * 重复写 api_key / base_url，但每次返回都把连接字段摊平到每个模型上，
 * 前端不需要（也不该）理解分组结构。
 *
 * api_key 默认脱敏（`***末4位`），只有带 `?reveal=true` 才返回明文。
 */
export interface AdminModel {
  /** `供应商名:模型名`，与 conf/config.toml 里 [models].default 同格式 */
  id: string
  name: string
  provider: string
  /** 只接受 anthropic / openai */
  protocol: ModelProtocol
  display_name?: string | null
  /** 留空则用协议官方端点 */
  base_url?: string | null
  api_key?: string | null
}

export type ModelProtocol = 'anthropic' | 'openai'

/** `GET /admin/models` 的响应 */
export interface ModelListResponse {
  /** config.toml 里 [models].default，后端实际使用的模型 */
  default: string | null
  /** config.toml 里 [models].recent，default 缺省时的回退 */
  recent: string | null
  models: AdminModel[]
  /**
   * 改完配置是否要重启才生效。
   * 指「后端启动时带的默认模型」——运行期切换过去的模型每次调用都重读配置，
   * 下一次运行就用新的（见后端 graph/model_switch.py）。
   */
  restart_required: boolean
}

/** 新增模型的请求体（config.py add_model 的入参） */
export interface ModelCreateInput {
  name: string
  protocol: ModelProtocol
  provider: string
  base_url?: string
  api_key: string
  display_name?: string
}

/**
 * 修改模型的请求体。
 *
 * 字段**只影响出现的那些**：后端 update_model 逐个判断 `"key" in body`，
 * 所以 api_key 留空时必须整个字段不发，而不是发空串（空串会报 ConfigError）。
 */
export interface ModelUpdateInput {
  protocol?: ModelProtocol
  base_url?: string
  api_key?: string
  display_name?: string
}

/** POST /admin/models 的 201 响应 */
export interface ModelCreateResult {
  id: string
  created: boolean
  restart_required: boolean
}

/** PUT /admin/models/{id} 的 200 响应 */
export interface ModelUpdateResult {
  id: string
  updated: boolean
  /** 受影响的其他同级模型：连接字段按 provider 分组，改一个会波及整段 */
  co_affected: string[]
  restart_required: boolean
}

/** DELETE /admin/models/{id} 的 200 响应 */
export interface ModelDeleteResult {
  id: string
  deleted: boolean
  /** 剩余同级模型；空数组表示该供应商段已被自动清理 */
  remaining_peers: string[]
  restart_required: boolean
}

/* ---------------------------------------------------------------------- 记忆 */

/**
 * 记忆的作用域。
 *
 * - `user`：用户级，跨所有工作空间共用（磁盘上 `~/.scode/memory.md`）
 * - `project`：项目级，只对当前工作空间有效（`<工作空间>/.scode-memory.md`）
 */
export type MemoryScope = 'user' | 'project'

/** 一份记忆文件。 */
export interface MemoryFile {
  scope: MemoryScope
  /** 磁盘上的绝对路径 */
  path: string
  /** 文件是否已存在。不存在 = 还没有记忆（agent 还没写过） */
  exists: boolean
  content: string
}

/** `GET /admin/memory` 的响应 */
export interface MemoryResponse {
  /**
   * 本次实际用的工作空间。
   *
   * 后端回显的，不是原样返回请求里的值——它会把软链展开（macOS 的 `/tmp` →
   * `/private/tmp`），跟 agent 看到的工作空间是同一个。
   */
  workspace: string
  user: MemoryFile
  project: MemoryFile
}

/** PUT /admin/memory 的请求体 */
export interface MemorySaveInput {
  scope: MemoryScope
  content: string
  /** 写项目级记忆时要带；用户级不需要 */
  workspace?: string
}

/** PUT /admin/memory 的 200 响应 */
export interface MemorySaveResult {
  scope: MemoryScope
  path: string
  /** 写入的字节数 */
  bytes: number
  exists: boolean
}
