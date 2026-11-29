/**
 * SSE 事件归一化。
 *
 * 后端尚未落地（总体设计文档的 P0），而“前端能消费的流式协议”目前有两份说法：
 *
 *  1. 前端设计文档 4.2 定义的语义事件：messages / tool_call / tool_result /
 *     todos / error / end。LangGraph 里用 `get_stream_writer()` 自定义事件即可发出，
 *     是这套 UI 真正需要的最小契约。
 *  2. LangGraph Platform `/runs/stream` 原生事件：metadata / updates / values /
 *     events / error / end。
 *
 * 两份都接，且做去重：优先采信显式语义事件，只有在没有收到过显式 `messages` 时
 * 才从 `updates` 里推导文本 token，避免同一段话被追加两遍。
 *
 * **平台原生事件有三档**（run 的 stream_mode 决定订阅哪几档）：
 *
 *  - `updates`：节点级快照，**节点跑完才推一次**。工具调用、interrupt、todo 都在这里。
 *  - `messages`：模型层的流，事件名是 `messages/partial` / `messages/metadata` /
 *    `messages/complete`。文本和思考按块流出来，但**给的是累计快照，不是增量**。
 *  - `events`：最细的一档，`on_chat_model_stream` / `on_tool_start` / `on_tool_end`。
 *
 * 前端同时订阅 `updates` + `messages`：`updates` 给工具调用和最终结果，
 * `messages` 给「正在想 / 正在写」的实时过程。两者会重复同一段文本，
 * 所以这里要去重（见 sawLiveText）。
 */
import type { SseEvent } from './sse'
import type {
  ApprovalDecisionType,
  ApprovalRequest,
  AskUserQuestion,
  AskUserRequest,
  GoalReviewRequest,
  SubagentMessage,
  SubagentSession,
  Todo,
  ToolCall,
  ToolResult,
} from './types'

export type NormalizedEvent =
  | { type: 'metadata'; runId?: string }
  | { type: 'token'; text: string }
  /** 模型的思考内容增量（不是 token，是「思考」的增量） */
  | { type: 'thinking'; text: string }
  | { type: 'tool_call'; call: ToolCall }
  | { type: 'tool_result'; id: string; result: ToolResult; error?: string }
  | { type: 'todos'; todos: Todo[] }
  /** 图挂起等人工确认（LangGraph 的 __interrupt__） */
  | { type: 'interrupt'; requests: ApprovalRequest[] }
  /** 图挂起等用户回答问题（后端 ask_user 中间件） */
  | { type: 'ask_user'; request: AskUserRequest }
  /** 图挂起等人审阅验收标准（后端 /goal 流程） */
  | { type: 'goal_review'; request: GoalReviewRequest }
  /** 子 agent 的会话过程（一次委派 = 一份） */
  | { type: 'subagent_session'; session: SubagentSession }
  /** 对话历史被压缩了 */
  | { type: 'compaction'; info: CompactionInfo }
  | { type: 'error'; message: string }
  | { type: 'end' }

/** 压缩事件带的信息 */
export interface CompactionInfo {
  /** 被压缩掉的消息条数（cutoff_index = 压缩点之前那条消息的下标） */
  cutoffIndex: number
  /** 压缩后的原文落在哪（虚拟路径 /…）；落盘失败时是 null */
  filePath: string | null
}

/** 后端把压缩通知写进图状态的键（见后端 graph/compaction.py） */
const COMPACTION_STATE_KEY = 'scode_compaction'

/**
 * 认出后端写进图状态的压缩通知。
 *
 * 形状是后端自己定的：
 *
 *   {"cutoff_index": 28, "file_path": "/.scode/…md"}
 *
 * `cutoff_index` 是**绝对下标**——`state["messages"]` 里 `[0, cutoff_index)`
 * 这些消息被摘要换掉了，所以它同时也是「被压缩掉多少条」。
 *
 * `file_path` 是原文落盘的**虚拟路径**（相对工作空间），落盘失败时是 null。
 *
 * 只取这两个字段：摘要正文**不在这份通知里**，也不该显示——摘要只活在模型
 * 上下文里，`values.messages` 里从没有它，用户看到的「总结后的消息」是模型
 * 自己复述出来的（后端把摘要改成中文并标注「系统插入」后就没有这个问题了）。
 *
 * **为什么用这个键而不是框架那个 `_summarization_event`**：后者是私有状态
 * （`OmitFromSchema`），被排除在图的输出 schema 之外，`updates` 流里根本
 * 读不到。后端另开了一个公开通道 `scode_compaction`，两边名字必须一致。
 */
export function parseCompactionEvent(raw: unknown): CompactionInfo | null {
  const rec = asRecord(raw)
  const cutoff = rec.cutoff_index
  if (typeof cutoff !== 'number' || !Number.isFinite(cutoff)) return null
  const filePath = typeof rec.file_path === 'string' && rec.file_path ? rec.file_path : null
  return { cutoffIndex: cutoff, filePath }
}

/** Deep Agents 内置的任务规划工具名（总体设计文档 3.1） */
const TODO_TOOLS = new Set(['write_todos', 'write_todo', 'todo_write', 'todos'])

/**
 * 图状态里存子 agent 会话的键。
 *
 * 后端 `stupid_code/graph/subagent_trace.py` 写、子 agent 的 transcript
 * 通过它回到父图。名字两端必须一致。
 */
const SUBAGENT_SESSIONS_KEY = 'scode_subagent_sessions'

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function safeJsonParse(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    return undefined
  }
}

/** LangChain 的 tool call 参数在不同版本里可能是对象也可能是 JSON 字符串 */
function normalizeArgs(raw: unknown): Record<string, unknown> {
  if (typeof raw === 'string') return asRecord(safeJsonParse(raw))
  return asRecord(raw)
}

/** 取文本内容。协议可能是纯字符串，也可能是 [{type:'text',text:'...'}] 这样的块数组。 */
export function textOf(content: unknown): string {
  if (typeof content === 'string') return content
  // 多模态内容可能是 [{type:'text',text:'...'}]
  if (Array.isArray(content)) {
    return content
      .map((part) => (typeof part === 'string' ? part : asRecord(part).text))
      .filter((part): part is string => typeof part === 'string')
      .join('')
  }
  return ''
}

/**
 * 思考内容。
 *
 * 两种形态都要认：
 *  - Anthropic 原生块：`{"type":"thinking","thinking":"..."}`（langchain-anthropic
 *    直接把供应商返回的块放进 content）
 *  - langchain 标准 content_blocks：`{"type":"reasoning","reasoning":"..."}`
 */
export function thinkingOf(content: unknown): string {
  if (!Array.isArray(content)) return ''
  return content
    .map((part) => {
      const rec = asRecord(part)
      if (rec.type === 'thinking' && typeof rec.thinking === 'string') return rec.thinking
      if (rec.type === 'reasoning' && typeof rec.reasoning === 'string') return rec.reasoning
      return ''
    })
    .join('')
}

export function extractTodos(raw: unknown): Todo[] | null {
  const list = Array.isArray(raw)
    ? raw
    : Array.isArray(asRecord(raw).todos)
      ? (asRecord(raw).todos as unknown[])
      : null
  if (!list) return null

  const todos = list
    .map((item): Todo | null => {
      const rec = asRecord(item)
      const content = typeof rec.content === 'string' ? rec.content : null
      if (!content) return null
      return {
        content,
        status:
          rec.status === 'in_progress' || rec.status === 'completed'
            ? rec.status
            : 'pending',
        activeForm: typeof rec.activeForm === 'string' ? rec.activeForm : undefined,
      }
    })
    .filter((t): t is Todo => t !== null)

  return todos.length > 0 ? todos : null
}

/** LangChain 消息的 role/type 归一 */
function roleOf(msg: Record<string, unknown>): 'human' | 'ai' | 'tool' | 'system' {
  const raw = String(msg.role ?? msg.type ?? '')
  if (raw === 'human' || raw === 'user') return 'human'
  if (raw === 'tool' || raw === 'function') return 'tool'
  if (raw === 'system') return 'system'
  return 'ai'
}

/**
 * 从 LangGraph 的 interrupt 事件里取出要人工确认的动作。
 *
 * 平台把挂起的运行放在 chunk 的 `__interrupt__` 键下：
 *   {"__interrupt__": [{"value": {"action_requests": [{"name","args","description"}],
 *                                "review_configs": [{"action_name","allowed_decisions"}]}}]}
 * action_requests 里没有工具调用 id，只有名字和参数——够前端画卡片了。
 *
 * `review_configs` 跟 `action_requests` **一一对应、顺序一致**（框架是按同一个
 * 循环 append 的）。它带着每条动作允许哪些决定——`execute` 允许 edit（改完
 * 再执行），`delete` 不允许。卡片按这个渲染可选项。
 */
export function parseInterrupts(payload: Record<string, unknown>): ApprovalRequest[] | null {
  const raw = payload['__interrupt__']
  if (!Array.isArray(raw) || raw.length === 0) return null

  const requests: ApprovalRequest[] = []
  for (const item of raw) {
    const value = asRecord(asRecord(item).value)
    const actionRequests = Array.isArray(value.action_requests) ? value.action_requests : []
    const reviewConfigs = Array.isArray(value.review_configs) ? value.review_configs : []
    for (const [index, rawRequest] of actionRequests.entries()) {
      const rec = asRecord(rawRequest)
      const name = typeof rec.name === 'string' ? rec.name : 'unknown'
      const review = asRecord(reviewConfigs[index])
      const allowed = Array.isArray(review.allowed_decisions)
        ? review.allowed_decisions.filter((d): d is ApprovalDecisionType => typeof d === 'string')
        : undefined
      requests.push({
        name,
        args: normalizeArgs(rec.args),
        description: typeof rec.description === 'string' ? rec.description : undefined,
        allowedDecisions: allowed,
      })
    }
  }
  return requests.length > 0 ? requests : null
}

/**
 * 从 LangGraph 的 interrupt 事件里取出「要问用户的问题」。
 *
 * 跟 HITL 的 `action_requests` 是**两套载荷**：HITL 问的是「这次工具调用
 * 放不放行」，ask_user 问的是「这里需要你拍板」。两者都走 `__interrupt__`，
 * 靠 `value.type === "ask_user"` 区分（后端 `stupid_code/graph/ask_user.py`）。
 *
 * 恢复时发的 `command.resume` 形状也不同：HITL 是 `{decisions:[...]}`，
 * ask_user 是 `{type:"ask_user", answers:{...}}`——所以前端必须先分清
 * 挂起的是哪一种，才知道该回什么。
 */
export function parseAskUserInterrupts(payload: Record<string, unknown>): AskUserRequest | null {
  const raw = payload['__interrupt__']
  if (!Array.isArray(raw)) return null

  for (const item of raw) {
    const value = asRecord(asRecord(item).value)
    if (value.type !== 'ask_user') continue

    const rawQuestions = Array.isArray(value.questions) ? value.questions : []
    const questions: AskUserQuestion[] = []
    for (const rawQuestion of rawQuestions) {
      const rec = asRecord(rawQuestion)
      const id = typeof rec.id === 'string' ? rec.id : ''
      const question = typeof rec.question === 'string' ? rec.question : ''
      // 没有 id 或没有正文 = 后端没归一好，这题没法作答，直接丢掉
      if (!id || !question) continue
      const kind = rec.kind === 'single' || rec.kind === 'multiple' ? rec.kind : 'text'
      const options = Array.isArray(rec.options)
        ? rec.options.filter((o): o is string => typeof o === 'string')
        : []
      questions.push({ id, question, kind, options, required: rec.required !== false })
    }
    if (questions.length === 0) continue
    return { questions }
  }
  return null
}

export interface Normalizer {
  push: (evt: SseEvent) => NormalizedEvent[]
  reset: () => void
}

/**
 * 从 LangGraph 的 interrupt 事件里取出「待审阅的验收标准」。
 *
 * 第三种中断载荷（后两种是 HITL 审批和 ask_user 提问）：`/goal` 流程第 ② 段，
 * agent 起草完验收标准，挂起等人点头。靠 `value.type === "goal_review"` 区分。
 *
 * 恢复时发的 `command.resume` 形状也不同：`{type:"goal_review", action:...}`。
 */
export function parseGoalReviewInterrupts(payload: Record<string, unknown>): GoalReviewRequest | null {
  const raw = payload['__interrupt__']
  if (!Array.isArray(raw)) return null

  for (const item of raw) {
    const value = asRecord(asRecord(item).value)
    if (value.type !== 'goal_review') continue

    const criteria = Array.isArray(value.criteria)
      ? value.criteria.filter((c): c is string => typeof c === 'string' && c.trim().length > 0)
      : []
    const feedback = typeof value.feedback === 'string' ? value.feedback : ''
    return {
      goal: typeof value.goal === 'string' ? value.goal : '',
      objective: typeof value.objective === 'string' ? value.objective : '',
      criteria,
      round: typeof value.round === 'number' ? value.round : 1,
      maxRounds: typeof value.max_rounds === 'number' ? value.max_rounds : 3,
      feedback: feedback || undefined,
    }
  }
  return null
}

/**
 * 把 `__interrupt__` 里的中断解析成事件。
 *
 * 一个 chunk 里实际上只会有一种中断——后端的挂起点是串行的（先审批、后提问，
 * 或者反过来），一次只挂一个。但三种都收下：认错一边就把另一边丢了，
 * 那种情况下卡片永远不出现。
 */
function parseInterruptEvents(payload: Record<string, unknown>): NormalizedEvent[] {
  const out: NormalizedEvent[] = []
  const askUser = parseAskUserInterrupts(payload)
  if (askUser) out.push({ type: 'ask_user', request: askUser })
  const goalReview = parseGoalReviewInterrupts(payload)
  if (goalReview) out.push({ type: 'goal_review', request: goalReview })
  const requests = parseInterrupts(payload)
  if (requests) out.push({ type: 'interrupt', requests })
  return out
}

/**
 * 认出后端写进图状态的子 agent 会话。
 *
 * 状态通道的值是 `{ [工具调用id]: { agent, tool_call_id, messages } }`。
 * 任何认不出来的东西一律丢掉——宁可少显示，也不要渲染出半截结构。
 */
export function parseSubagentSessions(raw: unknown): SubagentSession[] {
  if (!raw || typeof raw !== 'object') return []
  const out: SubagentSession[] = []
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    const rec = asRecord(value)
    const messages = Array.isArray(rec.messages) ? rec.messages : []
    if (!messages.length) continue
    const toolCallId = typeof rec.tool_call_id === 'string' && rec.tool_call_id ? rec.tool_call_id : key
    out.push({
      agent: typeof rec.agent === 'string' ? rec.agent : 'unknown',
      tool_call_id: toolCallId,
      description: typeof rec.description === 'string' ? rec.description : undefined,
      messages: messages.map(parseSubagentMessage),
    })
  }
  return out
}

/** 子 agent 的一条消息 → 前端的结构 */
function parseSubagentMessage(raw: unknown): SubagentMessage {
  const rec = asRecord(raw)
  const role = rec.role
  const normalizedRole: SubagentMessage['role'] =
    role === 'ai' || role === 'tool' || role === 'user' ? role : 'other'
  const message: SubagentMessage = {
    role: normalizedRole,
    content: typeof rec.content === 'string' ? rec.content : '',
  }
  if (typeof rec.thinking === 'string' && rec.thinking) message.thinking = rec.thinking
  if (typeof rec.tool_call_id === 'string' && rec.tool_call_id) {
    message.tool_call_id = rec.tool_call_id
  }
  if (typeof rec.name === 'string' && rec.name) message.name = rec.name
  if (Array.isArray(rec.tool_calls)) {
    message.tool_calls = rec.tool_calls.map((item) => {
      const call = asRecord(item)
      return {
        id: typeof call.id === 'string' ? call.id : '',
        name: typeof call.name === 'string' ? call.name : 'unknown',
        args: asRecord(call.args),
      }
    })
  }
  return message
}

export function createEventNormalizer(): Normalizer {
  // 收到过显式语义事件后，就不再从原生事件里推导同类数据
  let sawExplicitMessages = false
  const seenToolCalls = new Set<string>()

  /**
   * 当前模型回合的流式快照。
   *
   * 平台的 messages 模式给的是**累计快照**——每条消息里带的是「到目前为止」
   * 的内容，不是增量。所以这里存上一份快照，自己算出真正的增量再发出去，
   * 前端才能沿用「追加」的语义（否则同一段话会被追加很多遍）。
   */
  let liveText = ''
  let liveThinking = ''
  /** 本回合的文本 / 思考是不是已经通过 messages 流实时发过了 */
  let sawLiveText = false
  let sawLiveThinking = false

  function reset() {
    sawExplicitMessages = false
    seenToolCalls.clear()
    liveText = ''
    liveThinking = ''
    sawLiveText = false
    sawLiveThinking = false
  }

  /**
   * messages 模式：模型层的流。
   *
   * 数据是一个消息块数组，每块的 content 是到这一刻为止的累计内容。
   * 跟上一份比，只有「在上一份末尾继续长」的部分才算增量——
   * 平台偶尔会重发同一份内容，靠这个判断避免重复追加。
   */
  function fromMessagePartials(payload: unknown): NormalizedEvent[] {
    const list = Array.isArray(payload) ? payload : [payload]
    const out: NormalizedEvent[] = []

    for (const raw of list) {
      const chunk = asRecord(raw)
      const content = chunk.content

      const text = textOf(content)
      if (text.length > liveText.length && text.startsWith(liveText)) {
        const delta = text.slice(liveText.length)
        liveText = text
        sawLiveText = true
        if (delta) out.push({ type: 'token', text: delta })
      }

      const thinking = thinkingOf(content)
      if (thinking.length > liveThinking.length && thinking.startsWith(liveThinking)) {
        const delta = thinking.slice(liveThinking.length)
        liveThinking = thinking
        sawLiveThinking = true
        if (delta) out.push({ type: 'thinking', text: delta })
      }
    }
    return out
  }

  /** 从 LangChain 消息（updates / values 里）提取事件 */
  function fromLangChainMessage(msg: Record<string, unknown>): NormalizedEvent[] {
    const role = roleOf(msg)
    const out: NormalizedEvent[] = []

    if (role === 'human') {
      // 用户消息由前端自己乐观追加，这里只回放一次用于对齐
      return out
    }

    if (role === 'tool') {
      const id = typeof msg.tool_call_id === 'string' ? msg.tool_call_id : ''
      if (!id) return out
      const content = textOf(msg.content)
      out.push({
        type: 'tool_result',
        id,
        result: {
          output: content,
          files: Array.isArray(msg.files) ? (msg.files as string[]) : undefined,
          diff: typeof msg.diff === 'string' ? msg.diff : undefined,
        },
      })
      return out
    }

    // ai
    const content = textOf(msg.content)
    // 本回合的文本已经从 messages 流实时发过了，就不要再发一遍
    if (content && !sawExplicitMessages && !sawLiveText) out.push({ type: 'token', text: content })

    // 思考内容同理：messages 流里有就跳过，没有（只订阅了 updates）才补发
    const thinking = thinkingOf(msg.content)
    if (thinking && !sawLiveThinking) out.push({ type: 'thinking', text: thinking })

    const toolCalls = Array.isArray(msg.tool_calls) ? msg.tool_calls : []
    for (const rawCall of toolCalls) {
      const rec = asRecord(rawCall)
      const id = typeof rec.id === 'string' ? rec.id : ''
      const name = typeof rec.name === 'string' ? rec.name : 'unknown'
      if (!id || seenToolCalls.has(id)) continue
      seenToolCalls.add(id)

      const args = normalizeArgs(rec.args ?? rec.arguments)
      const call: ToolCall = { id, name, args, status: 'running', startedAt: Date.now() }
      out.push({ type: 'tool_call', call })

      // 任务规划工具的内容即 todo 列表，直接同步到侧边栏
      if (TODO_TOOLS.has(name)) {
        const todos = extractTodos(args)
        if (todos) out.push({ type: 'todos', todos })
      }
    }

    // 这一回合的模型输出已经完整落地（节点跑完了）：
    // 下一回合的流式快照从头算，否则增量会跟上一回合的尾巴接上。
    liveText = ''
    liveThinking = ''
    sawLiveText = false
    sawLiveThinking = false

    return out
  }

  /** LangGraph 原生 updates：{ 节点名: { messages: [...] } } */
  function fromUpdates(payload: Record<string, unknown>): NormalizedEvent[] {
    // interrupt 单独占一个 chunk，键就是 __interrupt__
    const interrupts = parseInterruptEvents(payload)
    if (interrupts.length > 0) return interrupts

    const out: NormalizedEvent[] = []
    // 压缩事件跟 messages 平级：压缩发生在 model 节点上，那个节点的更新里
    // 带着 `_summarization_event`。用 cutoffIndex 去重——同一个压缩事件
    // 有可能既平级出现又挂在节点更新下。
    const seenCompaction = new Set<number>()
    const pushCompaction = (raw: unknown) => {
      const info = parseCompactionEvent(raw)
      if (!info || seenCompaction.has(info.cutoffIndex)) return
      seenCompaction.add(info.cutoffIndex)
      out.push({ type: 'compaction', info })
    }

    pushCompaction(payload[COMPACTION_STATE_KEY])

    for (const nodeUpdate of Object.values(payload)) {
      const update = asRecord(nodeUpdate)

      pushCompaction(update[COMPACTION_STATE_KEY])

      // 子 agent 的会话过程：跟 messages 平级，在 task 工具返回的那个节点上
      const sessions = parseSubagentSessions(update[SUBAGENT_SESSIONS_KEY])
      for (const session of sessions) {
        out.push({ type: 'subagent_session', session })
      }

      const messages = update.messages
      if (!Array.isArray(messages)) continue
      for (const msg of messages) out.push(...fromLangChainMessage(asRecord(msg)))
    }
    return out
  }

  /** LangGraph 原生 values：完整状态，只用于补 todo 这类幂等快照 */
  function fromValues(payload: Record<string, unknown>): NormalizedEvent[] {
    // 平台在某些模式下会把 interrupt 放进 values
    const interrupts = parseInterruptEvents(payload)
    if (interrupts.length > 0) return interrupts

    const messages = payload.messages
    if (!Array.isArray(messages)) return []

    const out: NormalizedEvent[] = []
    // 取最后一条 ai 消息里的 todo 写入，避免整段历史重复推送
    for (const msg of messages) {
      const rec = asRecord(msg)
      if (roleOf(rec) !== 'ai') continue
      const toolCalls = Array.isArray(rec.tool_calls) ? rec.tool_calls : []
      for (const rawCall of toolCalls) {
        const call = asRecord(rawCall)
        const name = typeof call.name === 'string' ? call.name : ''
        if (!TODO_TOOLS.has(name)) continue
        const todos = extractTodos(normalizeArgs(call.args ?? call.arguments))
        if (todos) out.push({ type: 'todos', todos })
      }
    }
    return out
  }

  /** 显式语义事件（前端设计文档 4.2） */
  function fromCustomEvent(evt: SseEvent): NormalizedEvent[] {
    const payload = asRecord(safeJsonParse(evt.data))

    switch (evt.event) {
      case 'messages':
      case 'message': {
        sawExplicitMessages = true
        const text =
          typeof payload.text === 'string'
            ? payload.text
            : typeof payload.content === 'string'
              ? payload.content
              : textOf(payload.content ?? payload.delta)
        return text ? [{ type: 'token', text }] : []
      }

      case 'tool_call': {
        sawExplicitMessages = true
        const id = String(payload.id ?? crypto.randomUUID())
        const name = String(payload.name ?? 'unknown')
        if (seenToolCalls.has(id)) return []
        seenToolCalls.add(id)

        const call: ToolCall = {
          id,
          name,
          args: normalizeArgs(payload.args),
          status: 'running',
          startedAt: Date.now(),
        }
        const out: NormalizedEvent[] = [{ type: 'tool_call', call }]
        if (TODO_TOOLS.has(name)) {
          const todos = extractTodos(call.args)
          if (todos) out.push({ type: 'todos', todos })
        }
        return out
      }

      case 'tool_result': {
        const id = String(payload.id ?? payload.tool_call_id ?? '')
        if (!id) return []
        return [
          {
            type: 'tool_result',
            id,
            result: {
              output: String(payload.output ?? payload.content ?? ''),
              diff: typeof payload.diff === 'string' ? payload.diff : undefined,
              files: Array.isArray(payload.files) ? (payload.files as string[]) : undefined,
            },
            error: typeof payload.error === 'string' ? payload.error : undefined,
          },
        ]
      }

      case 'todos': {
        const todos = extractTodos(payload)
        return todos ? [{ type: 'todos', todos }] : []
      }

      case 'error': {
        // 平台发的是 {"error": "AnthropicAuthenticationError", "message": "An internal error occurred"}
        // ——只显示 message 等于什么都没说，只显示 error 又丢了描述。两个都在就拼起来。
        const err = typeof payload.error === 'string' ? payload.error : ''
        const detail = typeof payload.message === 'string' ? payload.message : ''
        const message = err && detail && err !== detail ? `${err}：${detail}` : err || detail || '未知错误'
        return [{ type: 'error', message }]
      }

      case 'end':
        return [{ type: 'end' }]

      default:
        return []
    }
  }

  function push(evt: SseEvent): NormalizedEvent[] {
    // 自定义事件常包一层 { event: "<name>", data: {...} }
    if (evt.event === 'data' || evt.event === 'events' || evt.event === 'custom') {
      const payload = asRecord(safeJsonParse(evt.data))
      const innerName = typeof payload.event === 'string' ? payload.event : ''
      if (innerName) {
        const inner: SseEvent = {
          event: innerName,
          data: typeof payload.data === 'string' ? payload.data : JSON.stringify(payload.data ?? {}),
        }
        return push(inner)
      }
    }

    switch (evt.event) {
      case 'metadata': {
        const payload = asRecord(safeJsonParse(evt.data))
        const runId = typeof payload.run_id === 'string' ? payload.run_id : undefined
        return [{ type: 'metadata', runId }]
      }

      case 'updates': {
        const payload = asRecord(safeJsonParse(evt.data))
        return fromUpdates(payload)
      }

      // 模型层的流：文本和思考按块流出来（给的是累计快照，这里换算成增量）
      case 'messages/partial':
        return fromMessagePartials(safeJsonParse(evt.data))

      // 这两个是模型的元信息和回合结束时的完整消息，用不上：
      // 完整消息 updates 里已经有了。
      case 'messages/metadata':
      case 'messages/complete':
        return []

      case 'values': {
        const payload = asRecord(safeJsonParse(evt.data))
        return fromValues(payload)
      }

      // 原生 error 事件的数据结构与自定义 error 一致，交给同一条分支解析
      case 'error':
        return fromCustomEvent({ ...evt, event: 'error' })

      case 'end':
        return [{ type: 'end' }]

      default:
        return fromCustomEvent(evt)
    }
  }

  return { push, reset }
}
