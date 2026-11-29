/**
 * 对话状态（前端设计文档 5.1）。
 *
 * 流式生成的中间态单独放在 pendingMessage，而不是直接 append 进 messages：
 * 这样“已落库的历史”和“还在流式吐字的消息”不会互相污染，
 * 停止生成时直接把 pendingMessage 落位即可，不需要回滚。
 */
import { create } from 'zustand'
import * as threadApi from '../api/thread'
import { ApiError, errorMessage } from '../api/client'
import {
  cancelRun as cancelRunApi,
  joinRunStream,
  resumeAskUser,
  resumeGoalReview,
  resumeRun,
  streamRun,
  type RunHandlers,
} from '../api/run'
import { isPermissionLevel } from '../lib/permissions'
import { COMPACTION_COMMAND } from '../lib/commands'
import { useTodoStore } from './todoStore'
import { useTaskStore, type TaskSettings } from './taskStore'
import { useSettingsStore } from './settingsStore'
import type { CompactionInfo } from '../api/events'
import type {
  ApprovalDecision,
  ApprovalRequest,
  AskUserAnswers,
  AskUserRequest,
  GoalReviewDecision,
  GoalReviewRequest,
  Message,
  RunOptions,
  SubagentSession,
  Thread,
  Todo,
  ToolCall,
} from '../api/types'

/** streamRun 返回的取消函数不放进 state：它不是数据，进 state 会白白触发渲染 */
let cancelCurrentRun: (() => void) | null = null

/** 轮询恢复的代号：切线程/用户取消/又开始新运行后，旧循环看到代号变了就退出 */
let recoveryGeneration = 0
/** 页面刷新后从 /runs 找到的活跃 run，取消时不用再查一次 */
let recoveryRunId: string | null = null

const RECOVERY_POLL_MS = 1200
/** 恢复最长等这么久；超过就收尾并提示用户刷新，避免无限轮询 */
const RECOVERY_TIMEOUT_MS = 10 * 60 * 1000

let msgSeq = 0
const nextId = (prefix: string) => `${prefix}-${Date.now().toString(36)}-${++msgSeq}`

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function emptyAssistant(threadId: string): Message {
  return {
    id: nextId('msg'),
    thread_id: threadId,
    role: 'assistant',
    content: '',
    parts: [],
    created_at: new Date().toISOString(),
  }
}

function isActiveRun(run: { status: string }): boolean {
  return run.status === 'running' || run.status === 'pending'
}

/**
 * 用 thread metadata 回填任务参数。
 *
 * taskStore 只在内存里，刷新页面就丢。thread metadata 记着这个任务上次实际
 * 用过的 workspace / permissions / skills（见 sendMessage），加载线程时回填。
 * 否则旧任务会退回默认目录——HITL 恢复时尤其危险：批准的命令会在错误的目录里执行。
 */
function hydrateTaskSettings(thread: Thread): void {
  const metadata = thread.metadata
  if (!metadata) return

  const patch: Partial<TaskSettings> = {}
  if (typeof metadata.workspace === 'string') patch.workspace = metadata.workspace
  if (isPermissionLevel(metadata.permissions)) patch.permissions = metadata.permissions
  if (Array.isArray(metadata.skills)) {
    patch.skills = metadata.skills.filter((s): s is string => typeof s === 'string')
  }
  if (Object.keys(patch).length === 0) return

  useTaskStore.getState().hydrate(thread.thread_id, patch)
}

/**
 * 一组待人工确认的动作。
 *
 * 一次 interrupt 里可能含多条 action_request（模型一轮里发了多条命令）。
 * 框架要求 resume 时给出同样数量的 decision，所以整组一起存、一起恢复。
 */
export interface PendingApproval {
  /** 卡片 id，用来定位要改状态的那一段 */
  id: string
  /** 属于哪个线程（恢复时要用它发请求） */
  threadId: string
  /** 待确认的动作组，空数组没有意义 */
  requests: ApprovalRequest[]
}

/**
 * 一组待用户回答的问题。
 *
 * 和 `PendingApproval` 是两回事：审批是「这次工具调用放不放行」，
 * 提问是「这里需要你拍板」。后端的挂起点串行，一次只挂一种。
 */
export interface PendingAskUser {
  /** 卡片 id，用来定位要改状态的那一段 */
  id: string
  /** 属于哪个线程（恢复时要用它发请求） */
  threadId: string
  /** 待回答的问题 */
  request: AskUserRequest
}

/**
 * 一份待审阅的验收标准。
 *
 * 第三种挂起：`/goal` 流程第 ② 段——agent 起草完标准，等用户点头。
 * 点头之后标准才写进 rubric，主 agent 才开始干活。
 */
export interface PendingGoalReview {
  /** 卡片 id，用来定位要改状态的那一段 */
  id: string
  /** 属于哪个线程（恢复时要用它发请求） */
  threadId: string
  /** 待审阅的标准 */
  request: GoalReviewRequest
}

export interface ConversationState {
  /**
   * 线程列表。
   *
   * null = 还没加载完（还不知道有没有历史会话）；[] = 加载完了，确实一条都没有。
   *
   * 这两种情况在数据结构上必须能分开：一旦都用 [] 表示，调用方就只能靠猜
   * （loading / length）来区分，一猜错就有 race——RootRedirect 会在列表回来之前
   * 误判成"没有历史会话"，新建一个空会话。null 把"未知"和"已知为空"分开，
   * 判断依据写在类型里，不靠某个人的记忆。
   */
  threads: Thread[] | null
  activeThreadId: string | null
  /** thread_id -> 消息列表 */
  messages: Record<string, Message[]>
  /**
   * thread_id -> 子 agent 会话（工具调用 id -> 会话）
   *
   * 一次委派 = 一个子 agent 会话，键是父图里那条 `task` 工具调用的 id。
   * 主会话里 task 工具卡片展开后显示的就是它。
   */
  subagentSessions: Record<string, Record<string, SubagentSession>>
  /**
   * thread_id -> 最近一次压缩的信息。
   *
   * 压缩**没有可渲染的产物**：摘要只活在模型上下文里，图状态的 `messages`
   * 里没有它，前端的消息列表也从没有过摘要气泡。所以这里只记一条「压缩过
   * 多少条、原文存在哪」的通知。
   *
   * 按会话存（跟 subagentSessions 一样）：不同会话的压缩情况互不相干。
   */
  compactions: Record<string, CompactionInfo>
  /**
   * 正在压缩对话历史。
   *
   * 摘要是在后端生成的，**不进流**——前端这一轮收不到任何 token，
   * 光看「正在思考…」会让人以为卡住了。发出压缩命令时先置 true，
   * 收到压缩事件或运行结束时清掉。
   */
  compacting: boolean
  /** thread_id -> 标题（后端不返回 title，前端从首条用户消息推导） */
  titles: Record<string, string>
  /** 正在流式生成的 assistant 消息 */
  pendingMessage: Message | null
  /** pendingMessage 属于哪个线程，切线程时不会串台 */
  pendingThreadId: string | null
  isGenerating: boolean
  /** 断线/刷新后正在等后端把 run 跑完并接回结果 */
  recovering: boolean
  loading: boolean
  error: string | null
  /** 用户点过停止：onEnd 落位时据此标记 interrupted */
  cancelRequested: boolean
  /** 图挂起等人工确认时的待办动作 */
  pendingApproval: PendingApproval | null
  /** 图挂起等用户回答问题时的待答问题 */
  pendingAskUser: PendingAskUser | null
  /** 图挂起等人审阅验收标准时的待审内容 */
  pendingGoalReview: PendingGoalReview | null

  loadThreads: () => Promise<void>
  createThread: () => Promise<string | null>
  selectThread: (id: string) => Promise<void>
  deleteThread: (id: string) => Promise<void>
  sendMessage: (content: string) => Promise<void>
  cancelRun: () => void
  /**
   * 提交这组动作的决定（每条一个，顺序跟 action_requests 一致）。
   *
   * 卡片负责算出每条的决定（批准 / 拒绝 / 改完再执行），这里只负责送出去。
   * 数量对不上直接不送：框架会抛
   * 「Number of human decisions (N) does not match number of hanging tool calls (M)」，
   * 整个运行报错。
   */
  decideApproval: (decisions: ApprovalDecision[]) => void
  /**
   * 提交这组问题的答案，让图从提问那个点继续跑。
   *
   * 答案的 key 是后端给的题目 id，必须原样回传——后端按 id 取答案，
   * 对不上就当这题没答。
   *
   * `skip: true` 表示用户选择「让 agent 自己决定」：跳过必答题检查，
   * 发一个空答案表过去，后端会告诉模型「用户没有回答这些问题」。
   */
  answerAskUser: (answers: AskUserAnswers, options?: { skip?: boolean }) => void
  /**
   * 提交对验收标准的审阅结果，让图从审阅那个点继续跑。
   *
   * 接受和修改都要带上 `criteria`——**用户点头的就是这几条**。后端恢复时
   * 会重放上一次的恢复值（等于又起草了一次），不回传的话最后定稿的可能
   * 是用户没看过的那一版。
   *
   * 打回带 `feedback`：后端拿它重新起草一版，再挂起等你看第二版。
   *
   * **定稿之后前端不用再管 rubric**：后端审阅通过时已经把标准写进图状态
   * （按 thread 粘滞），后续每一条消息都会带着它跑，交付前按标准逐条核验。
   */
  reviewGoal: (decision: GoalReviewDecision) => void
  /** 记一份子 agent 会话（流式事件或从 /state 还原时都会调） */
  putSubagentSession: (threadId: string, session: SubagentSession) => void
  clearError: () => void
}

/**
 * 把子 agent 会话记进 store。
 *
 * 按工具调用 id 存——同一个委派在流式事件和 /state 还原时会来两次，
 * 后到的覆盖先到的（内容一样，无所谓）。
 */
function putSubagentSession(threadId: string, session: SubagentSession): void {
  useConversationStore.setState((prev) => ({
    subagentSessions: {
      ...prev.subagentSessions,
      [threadId]: {
        ...(prev.subagentSessions[threadId] ?? {}),
        [session.tool_call_id]: session,
      },
    },
  }))
}

/** 只改 pendingMessage，不动 messages */
function patchPending(fn: (msg: Message) => Message): void {
  useConversationStore.setState((prev) =>
    prev.pendingMessage ? { pendingMessage: fn(prev.pendingMessage) } : prev,
  )
}

/**
 * 流式增量的合并缓冲。
 *
 * 平台的 `messages` 档给的是**累计快照**：模型想得越久，每个分片里带的
 * 「到目前为止的全文」就越长，分片数也越多——一次长思考能吐上千个分片。
 *
 * 逐个分片都 setState 一次的话，主线程会被打满：每次 setState 都会让
 * 消息列表重渲染，历史消息连同 markdown 全量重新解析（见 MessageList 的
 * memo 说明）。所以这里把分片按到达顺序攒起来，按 STREAM_FLUSH_MS 合并
 * 一批再落进 pendingMessage——渲染次数从「分片数」降到「每秒 20 次」。
 *
 * **顺序要留着**：思考和正文是交替出现的，分成两个缓冲会把「先想后说」
 * 的顺序弄丢。所以用一个有序的片段数组，同类的相邻片段合并。
 */
/**
 * 流式增量的合并节奏。
 *
 * **为什么不是「每个分片一次」**：平台的 `messages` 档给的是累计快照，
 * 一次长思考能吐上千个分片，逐个 setState 会把主线程打满（实测 26 秒里
 * 96 个长任务、最长 261ms，页面卡成幻灯片）。
 *
 * **为什么不是更长的节奏**：实测 50ms 和 100ms 的长任务数量差不多
 * （40 vs 45 个 / 24 秒）——瓶颈是「把攒下来的内容画出去」这件事本身，
 * 不是刷新多频繁。刷新再慢也省不掉那一次绘制，刷新太快只会让绘制排队。
 * 所以取 50ms：更新更连贯，成本一样。
 */
const STREAM_FLUSH_MS = 50

interface StreamSegment {
  kind: 'text' | 'thinking'
  text: string
}

let streamBuffer: StreamSegment[] = []
let flushTimer: ReturnType<typeof setTimeout> | null = null

/** 把缓冲里的片段并进 pendingMessage */
function flushStreamBuffer(): void {
  if (flushTimer !== null) {
    clearTimeout(flushTimer)
    flushTimer = null
  }
  const segments = streamBuffer
  streamBuffer = []
  if (segments.length === 0) return

  patchPending((msg) => {
    const parts = [...msg.parts]
    let content = msg.content

    for (const segment of segments) {
      const last = parts[parts.length - 1]
      if (last && last.kind === segment.kind) {
        parts[parts.length - 1] = { kind: segment.kind, text: last.text + segment.text }
      } else {
        parts.push({ kind: segment.kind, text: segment.text })
      }
      // 只有正文进 content，思考不进（content 是这条消息的「正文」）
      if (segment.kind === 'text') content += segment.text
    }

    return { ...msg, content, parts }
  })
}

/** 攒一个分片，并安排一次合并刷新 */
function pushStreamSegment(kind: StreamSegment['kind'], text: string): void {
  if (!text) return
  const last = streamBuffer[streamBuffer.length - 1]
  if (last && last.kind === kind) {
    last.text += text
  } else {
    streamBuffer.push({ kind, text })
  }

  if (flushTimer !== null) return
  flushTimer = setTimeout(() => {
    flushTimer = null
    flushStreamBuffer()
  }, STREAM_FLUSH_MS)
}

/** 丢掉缓冲（切换会话、新一轮开始时） */
function resetStreamBuffer(): void {
  if (flushTimer !== null) {
    clearTimeout(flushTimer)
    flushTimer = null
  }
  streamBuffer = []
}

/** 把 pendingMessage 落位；没有内容就只清状态 */
function commitPendingMessage(): void {
  useConversationStore.setState((prev) => {
    const pid = prev.pendingThreadId
    const pendingMsg = prev.pendingMessage
    if (!pid || !pendingMsg) {
      return {
        pendingMessage: null,
        pendingThreadId: null,
        isGenerating: false,
        recovering: false,
        compacting: false,
        cancelRequested: false,
      }
    }

    // 用户中途停止：内容留着，标一个中断状态
    const interrupted = prev.cancelRequested ? { ...pendingMsg, interrupted: true } : pendingMsg
    return {
      messages: { ...prev.messages, [pid]: [...(prev.messages[pid] ?? []), interrupted] },
      pendingMessage: null,
      pendingThreadId: null,
      isGenerating: false,
      recovering: false,
      compacting: false,
      cancelRequested: false,
    }
  })
}

/** 把仍没有结果的工具调用从历史里摘掉——HITL 卡片会单独展示这些动作，避免重复 */
function stripUnresolvedTools(messages: Message[]): Message[] {
  const next = [...messages]
  for (let index = next.length - 1; index >= 0; index -= 1) {
    const message = next[index]
    if (message.role !== 'assistant') continue

    const unresolved = new Set(
      (message.tool_calls ?? [])
        .filter((call) => call.status === 'pending' || call.status === 'running')
        .map((call) => call.id),
    )
    // 这条消息没有未解决的调用 → **继续看更早的消息**。
    // 早先写成 `return next`，等于只看最后一条 assistant 消息：更早的未解决
    // 调用（上一轮被中断的工具）会留在历史里，卡在「运行中」不动。
    if (unresolved.size === 0) continue

    const parts = message.parts.filter(
      (part) => !(part.kind === 'tool' && unresolved.has(part.call.id)),
    )
    if (parts.length === 0) {
      next.splice(index, 1)
      continue
    }
    next[index] = {
      ...message,
      parts,
      tool_calls: (message.tool_calls ?? []).filter((call) => !unresolved.has(call.id)),
    }
  }
  return next
}

/**
 * 用持久化的 state.interrupts 重建审批卡片（刷新/断线后的关键一步）
 */
function presentInterrupt(threadId: string, requests: ApprovalRequest[], messages: Message[]): void {
  const id = nextId('approval')
  const cleaned = stripUnresolvedTools(messages)
  const pending = emptyAssistant(threadId)
  pending.parts = [{ kind: 'approval', id, requests, status: 'pending' }]

  useConversationStore.setState((prev) => {
    const thread = prev.threads?.find((item) => item.thread_id === threadId)
    const next = {
      messages: { ...prev.messages, [threadId]: cleaned },
      titles: { ...prev.titles, [threadId]: deriveTitle(thread, cleaned) },
    }
    if (prev.activeThreadId !== threadId) return next
    return {
      ...next,
      pendingMessage: pending,
      pendingThreadId: threadId,
      pendingApproval: { id, threadId, requests },
      isGenerating: false,
      recovering: false,
      cancelRequested: false,
    }
  })
}

/**
 * 用持久化的 state.interrupts 重建提问卡片（刷新/断线后的关键一步）。
 *
 * 跟 `presentInterrupt` 是两条路：后端的挂起点串行，一次只挂一种，
 * 所以这里不会和审批卡片同时出现。
 */
function presentAskUser(threadId: string, request: AskUserRequest, messages: Message[]): void {
  const id = nextId('askuser')
  const cleaned = stripUnresolvedTools(messages)
  const pending = emptyAssistant(threadId)
  pending.parts = [{ kind: 'ask_user', id, request, status: 'pending' }]

  useConversationStore.setState((prev) => {
    const thread = prev.threads?.find((item) => item.thread_id === threadId)
    const next = {
      messages: { ...prev.messages, [threadId]: cleaned },
      titles: { ...prev.titles, [threadId]: deriveTitle(thread, cleaned) },
    }
    if (prev.activeThreadId !== threadId) return next
    return {
      ...next,
      pendingMessage: pending,
      pendingThreadId: threadId,
      pendingAskUser: { id, threadId, request },
      isGenerating: false,
      recovering: false,
      cancelRequested: false,
    }
  })
}

/**
 * 用持久化的 state.interrupts 重建审阅卡片（刷新/断线后的关键一步）。
 *
 * 第三条路：审批、提问、审阅三种挂起串行，一次只挂一种。
 */
function presentGoalReview(
  threadId: string,
  request: GoalReviewRequest,
  messages: Message[],
): void {
  const id = nextId('goalreview')
  const cleaned = stripUnresolvedTools(messages)
  const pending = emptyAssistant(threadId)
  pending.parts = [{ kind: 'goal_review', id, request, status: 'pending' }]

  useConversationStore.setState((prev) => {
    const thread = prev.threads?.find((item) => item.thread_id === threadId)
    const next = {
      messages: { ...prev.messages, [threadId]: cleaned },
      titles: { ...prev.titles, [threadId]: deriveTitle(thread, cleaned) },
    }
    if (prev.activeThreadId !== threadId) return next
    return {
      ...next,
      pendingMessage: pending,
      pendingThreadId: threadId,
      pendingGoalReview: { id, threadId, request },
      isGenerating: false,
      recovering: false,
      cancelRequested: false,
    }
  })
}

/**
 * 把 /state 里的子 agent 会话写回 store。
 *
 * 刷新页面后子 agent 的会话页要还在——transcript 存在图状态里，
 * 这里读出来存进 store，工具卡片展开时才有东西可显示。
 */
function restoreSubagentSessions(threadId: string, sessions: SubagentSession[]): void {
  for (const session of sessions) {
    putSubagentSession(threadId, session)
  }
}

/**
 * 把 /state 里的任务清单写回 store。
 *
 * 清单存在图状态里（后端 `graph/todo.py` 的 `write_todos` 写的），
 * 而图状态由平台的 checkpointer 落盘——所以**运行崩了清单也还在**。
 * 这里读出来还原到侧边栏，刷新页面或崩溃重开都能看到当时停在哪一条。
 *
 * 清单为空时**不清空**已有的：/state 快照可能是旧的（比如运行刚开始、
 * 模型还没写清单），这时候把侧边栏已有的清单抹掉反而是倒退。
 */
function restoreTodos(threadId: string, todos: Todo[]): void {
  if (todos.length === 0) return
  useTodoStore.getState().updateTodos(threadId, todos)
}

/**
 * 记一次压缩。
 *
 * 压缩信息跟着图状态落盘（后端写 `_summarization_event`），所以刷新页面后
 * 还能从 /state 还原——这就是「已压缩 N 条」在刷新后仍然在的原因。
 */
function putCompaction(threadId: string, info: CompactionInfo): void {
  useConversationStore.setState((prev) => ({
    compactions: { ...prev.compactions, [threadId]: info },
  }))
}

/**
 * 把 /state 里的压缩信息写回 store。
 *
 * 没有压缩过就**不动**已有的：/state 快照可能比本地旧（比如运行刚起来、
 * 状态还没提交），这时抹掉已有的提示是倒退。
 */
function restoreCompaction(threadId: string, info: CompactionInfo | null): void {
  if (!info) return
  putCompaction(threadId, info)
}

/** 以 /state 为准重新加载线程，用于恢复结束后对齐历史 */
async function refreshThread(threadId: string): Promise<void> {
  try {
    const snapshot = await threadApi.loadThreadSnapshot(threadId)

    if (snapshot.interrupts.length > 0) {
      const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
        unresolvedToolCalls: 'pending',
      })
      presentInterrupt(threadId, snapshot.interrupts, messages)
      return
    }

    if (snapshot.askUser) {
      const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
        unresolvedToolCalls: 'pending',
      })
      presentAskUser(threadId, snapshot.askUser, messages)
      return
    }

    if (snapshot.goalReview) {
      const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
        unresolvedToolCalls: 'pending',
      })
      presentGoalReview(threadId, snapshot.goalReview, messages)
      return
    }

    if (snapshot.next.length > 0) {
      const runs = await threadApi.listRuns(threadId)
      const active = runs.find(isActiveRun)
      if (active) {
        void startRecoveryPolling(threadId, active.run_id)
        return
      }
    }

    const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages)
    restoreSubagentSessions(threadId, snapshot.subagentSessions)
    restoreTodos(threadId, snapshot.todos)
    restoreCompaction(threadId, snapshot.compaction)
    const state = useConversationStore.getState()
    // 刷新期间用户已经发了新消息：别把新运行的 pending 状态冲掉
    if (state.isGenerating || state.pendingThreadId) return

    useConversationStore.setState((prev) => {
      const thread = prev.threads?.find((item) => item.thread_id === threadId)
      const next = {
        messages: { ...prev.messages, [threadId]: messages },
        titles: { ...prev.titles, [threadId]: deriveTitle(thread, messages) },
      }
      if (prev.activeThreadId !== threadId) return next
      return {
        ...next,
        pendingMessage: null,
        pendingThreadId: null,
        isGenerating: false,
        recovering: false,
        pendingApproval: null,
        pendingAskUser: null,
        cancelRequested: false,
      }
    })
  } catch {
    // 刷新失败不覆盖现有 UI；用户还能手动刷新
  }
}

/** 轮询 /state，直到 run 结束或挂在人工确认上 */
async function startRecoveryPolling(threadId: string, runId?: string): Promise<void> {
  if (useConversationStore.getState().activeThreadId !== threadId) return

  const generation = ++recoveryGeneration
  recoveryRunId = runId ?? null
  cancelCurrentRun = null

  const current = useConversationStore.getState()
  useConversationStore.setState({
    isGenerating: true,
    recovering: true,
    // 同页断线时保留已经流出来的部分内容；页面刷新时这里本来就是 null
    pendingMessage: current.pendingThreadId === threadId ? current.pendingMessage : null,
    pendingThreadId: threadId,
    error: null,
    cancelRequested: false,
  })

  const deadline = Date.now() + RECOVERY_TIMEOUT_MS
  let polls = 0
  while (generation === recoveryGeneration) {
    const state = useConversationStore.getState()
    if (state.activeThreadId !== threadId) {
      // 用户已经切走：只清理属于这条线程的全局状态，别影响新线程
      if (state.pendingThreadId === threadId) {
        useConversationStore.setState({
          pendingMessage: null,
          pendingThreadId: null,
          isGenerating: false,
          recovering: false,
        })
      }
      return
    }

    try {
      const snapshot = await threadApi.loadThreadSnapshot(threadId)

      if (snapshot.interrupts.length > 0) {
        const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
          unresolvedToolCalls: 'pending',
        })
        restoreSubagentSessions(threadId, snapshot.subagentSessions)
        restoreTodos(threadId, snapshot.todos)
        restoreCompaction(threadId, snapshot.compaction)
        presentInterrupt(threadId, snapshot.interrupts, messages)
        recoveryRunId = null
        return
      }

      if (snapshot.askUser) {
        const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
          unresolvedToolCalls: 'pending',
        })
        restoreSubagentSessions(threadId, snapshot.subagentSessions)
        restoreTodos(threadId, snapshot.todos)
        restoreCompaction(threadId, snapshot.compaction)
        presentAskUser(threadId, snapshot.askUser, messages)
        recoveryRunId = null
        return
      }

      if (snapshot.goalReview) {
        const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages, {
          unresolvedToolCalls: 'pending',
        })
        restoreSubagentSessions(threadId, snapshot.subagentSessions)
        restoreTodos(threadId, snapshot.todos)
        restoreCompaction(threadId, snapshot.compaction)
        presentGoalReview(threadId, snapshot.goalReview, messages)
        recoveryRunId = null
        return
      }

      if (snapshot.next.length === 0) {
        const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages)
        restoreSubagentSessions(threadId, snapshot.subagentSessions)
        restoreTodos(threadId, snapshot.todos)
        restoreCompaction(threadId, snapshot.compaction)
        useConversationStore.setState((prev) => {
          const thread = prev.threads?.find((item) => item.thread_id === threadId)
          return {
            messages: { ...prev.messages, [threadId]: messages },
            titles: { ...prev.titles, [threadId]: deriveTitle(thread, messages) },
            pendingMessage: null,
            pendingThreadId: null,
            isGenerating: false,
            recovering: false,
            pendingApproval: null,
            cancelRequested: false,
          }
        })
        recoveryRunId = null
        return
      }

      // 每几轮确认一次 run 是否还活着：后端重启会丢掉 inmem 队列里的运行，
      // 这种时候 state.next 可能永远不为空，不能一直等到超时
      polls += 1
      if (polls % 5 === 0) {
        try {
          const runs = await threadApi.listRuns(threadId)
          const stillActive = runId
            ? runs.some((run) => run.run_id === runId && isActiveRun(run))
            : runs.some(isActiveRun)
          if (!stillActive) {
            const messages = threadApi.restoreMessages(threadId, snapshot.rawMessages)
            useConversationStore.setState((prev) => {
              const thread = prev.threads?.find((item) => item.thread_id === threadId)
              return {
                messages: { ...prev.messages, [threadId]: messages },
                titles: { ...prev.titles, [threadId]: deriveTitle(thread, messages) },
                pendingMessage: null,
                pendingThreadId: null,
                isGenerating: false,
                recovering: false,
                pendingApproval: null,
                pendingAskUser: null,
                cancelRequested: false,
                error: '上次运行已中断，未收到最终结果',
              }
            })
            recoveryRunId = null
            return
          }
        } catch {
          // 查询失败就继续按 state 轮询
        }
      }
    } catch {
      // 网络还没恢复：继续重试
    }

    if (Date.now() >= deadline) break
    await sleep(RECOVERY_POLL_MS)
  }

  if (generation !== recoveryGeneration) return
  recoveryRunId = null
  const timeoutMessage = '等待运行完成超时，请刷新会话查看最新状态'
  useConversationStore.setState((prev) => {
    const pid = prev.pendingThreadId
    const message = prev.pendingMessage
    if (!pid || !message) {
      return {
        isGenerating: false,
        recovering: false,
        compacting: false,
        pendingMessage: null,
        pendingThreadId: null,
        error: timeoutMessage,
      }
    }
    // 超时也别把已经流出来的内容丢掉，落位并标错误
    return {
      messages: {
        ...prev.messages,
        [pid]: [...(prev.messages[pid] ?? []), { ...message, error: timeoutMessage }],
      },
      pendingMessage: null,
      pendingThreadId: null,
      isGenerating: false,
      recovering: false,
      compacting: false,
      error: timeoutMessage,
    }
  })
}

/** 用户取消恢复：停掉轮询，并把后端还在跑的 run 也取消 */
async function cancelRecovery(threadId: string | null): Promise<void> {
  recoveryGeneration += 1
  const runId = recoveryRunId
  recoveryRunId = null
  cancelCurrentRun = null

  const state = useConversationStore.getState()
  if (state.pendingMessage && state.pendingThreadId) {
    useConversationStore.setState((prev) => {
      const pid = prev.pendingThreadId
      const message = prev.pendingMessage
      if (!pid || !message) return prev
      return {
        messages: {
          ...prev.messages,
          [pid]: [...(prev.messages[pid] ?? []), { ...message, interrupted: true }],
        },
        pendingMessage: null,
        pendingThreadId: null,
        isGenerating: false,
        recovering: false,
        compacting: false,
        pendingApproval: null,
        pendingAskUser: null,
        cancelRequested: false,
      }
    })
  } else {
    useConversationStore.setState({
      isGenerating: false,
      recovering: false,
      compacting: false,
      pendingMessage: null,
      pendingThreadId: null,
      pendingApproval: null,
      pendingAskUser: null,
      cancelRequested: false,
    })
  }

  if (!threadId) return
  try {
    if (runId) {
      await cancelRunApi(threadId, runId)
    } else {
      const runs = await threadApi.listRuns(threadId)
      const active = runs.find(isActiveRun)
      if (active) await cancelRunApi(threadId, active.run_id)
    }
  } catch {
    // 后端已经不可达时本地状态已经收尾，不再额外报错
  }
}

interface RunHandlerOptions {
  /** 断线后接回来的 run：结束后以 /state 为准刷新，避免本地流式结果不全 */
  recovered?: boolean
}

/**
 * 一次运行的事件处理。
 *
 * 发消息、断线重连、恢复挂起的运行走同一套处理：token / 工具调用继续追加到
 * 同一条 pendingMessage 上。
 */
function createRunHandlers(threadId: string, options: RunHandlerOptions = {}): RunHandlers {
  return {
    onToken(chunk) {
      // 先进缓冲，按节奏合并落进 pendingMessage（见 pushStreamSegment）
      pushStreamSegment('text', chunk)
    },

    onThinking(chunk) {
      // 思考和正文一样先进缓冲——但**不能跟正文合到同一段**，
      // 缓冲里按到达顺序分段，顺序不会丢。
      pushStreamSegment('thinking', chunk)
    },

    onToolCall(call: ToolCall) {
      patchPending((msg) => {
        // join 回来的流可能重发断线前已经见过的调用，按 id 去重
        if (msg.parts.some((part) => part.kind === 'tool' && part.call.id === call.id)) {
          return msg
        }
        return {
          ...msg,
          parts: [...msg.parts, { kind: 'tool', call }],
          tool_calls: [...(msg.tool_calls ?? []), call],
        }
      })
    },

    onToolResult({ id, output, diff, files, error }) {
      patchPending((msg) => {
        const parts = msg.parts.map((part) => {
          if (part.kind !== 'tool' || part.call.id !== id) return part
          return {
            kind: 'tool' as const,
            call: {
              ...part.call,
              status: error ? ('error' as const) : ('success' as const),
              result: { output, diff, files },
              error,
            },
          }
        })
        const toolCalls = (msg.tool_calls ?? []).map((call) =>
          call.id === id
            ? { ...call, status: error ? ('error' as const) : ('success' as const), result: { output, diff, files }, error }
            : call,
        )
        return { ...msg, parts, tool_calls: toolCalls }
      })
    },

    onTodos(todos: Todo[]) {
      // 侧边栏任务列表由 todoStore 独立维护，这里不重复存一份
      useTodoStore.getState().updateTodos(threadId, todos)
    },

    onSubagentSession(session: SubagentSession) {
      // 子 agent 的会话过程：跟父图的工具调用 id 对应上，
      // 主会话里那张 task 工具卡片展开后显示的就是它。
      putSubagentSession(threadId, session)
    },

    onCompaction(info) {
      // 压缩完成：记下「压了多少条、原文在哪」，并把「正在压缩…」撤掉。
      // 摘要正文不进消息列表——它只活在模型上下文里。
      putCompaction(threadId, info)
      useConversationStore.setState({ compacting: false })
    },

    onError(message) {
      patchPending((msg) => ({ ...msg, error: message }))
      useConversationStore.setState({ error: message, recovering: false, compacting: false })
    },

    onInterrupt(requests) {
      // 整组存：框架要求 resume 的 decision 数量和 action_requests 一样多，
      // 丢掉任何一个，恢复时就会报数量不匹配。
      if (requests.length === 0) return
      const id = nextId('approval')
      const state = useConversationStore.getState()

      if (state.pendingMessage) {
        patchPending((msg) => ({
          ...msg,
          parts: [...msg.parts, { kind: 'approval', id, requests, status: 'pending' }],
        }))
      } else {
        const pending = emptyAssistant(threadId)
        pending.parts = [{ kind: 'approval', id, requests, status: 'pending' }]
        useConversationStore.setState({ pendingMessage: pending, pendingThreadId: threadId })
      }

      useConversationStore.setState({
        pendingApproval: { id, threadId, requests },
        isGenerating: false,
        recovering: false,
      })
    },

    onAskUser(request) {
      // 问用户：跟审批是两套卡片，一次只挂一种。
      if (request.questions.length === 0) return
      const id = nextId('askuser')
      const state = useConversationStore.getState()

      if (state.pendingMessage) {
        patchPending((msg) => ({
          ...msg,
          parts: [...msg.parts, { kind: 'ask_user', id, request, status: 'pending' }],
        }))
      } else {
        const pending = emptyAssistant(threadId)
        pending.parts = [{ kind: 'ask_user', id, request, status: 'pending' }]
        useConversationStore.setState({ pendingMessage: pending, pendingThreadId: threadId })
      }

      useConversationStore.setState({
        pendingAskUser: { id, threadId, request },
        isGenerating: false,
        recovering: false,
      })
    },

    onGoalReview(request) {
      // 审阅验收标准：第三种挂起，一次只挂一种。
      const id = nextId('goalreview')
      const state = useConversationStore.getState()

      if (state.pendingMessage) {
        patchPending((msg) => ({
          ...msg,
          parts: [...msg.parts, { kind: 'goal_review', id, request, status: 'pending' }],
        }))
      } else {
        const pending = emptyAssistant(threadId)
        pending.parts = [{ kind: 'goal_review', id, request, status: 'pending' }]
        useConversationStore.setState({ pendingMessage: pending, pendingThreadId: threadId })
      }

      useConversationStore.setState({
        pendingGoalReview: { id, threadId, request },
        isGenerating: false,
        recovering: false,
      })
    },

    onConnectionLost(runId) {
      if (options.recovered) {
        // join 回来的流也断了：退回轮询 state，至少能拿到最终结果
        void startRecoveryPolling(threadId, runId)
        return
      }

      if (runId) {
        useConversationStore.setState({ recovering: true })
        cancelCurrentRun = joinRunStream(
          threadId,
          runId,
          createRunHandlers(threadId, { recovered: true }),
        )
        return
      }

      void startRecoveryPolling(threadId)
    },

    onEnd() {
      cancelCurrentRun = null
      // **先把缓冲里没落下的分片倒进 pendingMessage**，再落位——
      // 否则最后一批增量会随着 pendingMessage 一起被丢掉。
      flushStreamBuffer()
      const state = useConversationStore.getState()

      // 图挂起等人确认 / 等人回答 / 等人审阅：消息先不落位，等用户处理完
      // 再继续往这条消息上追加
      if (state.pendingApproval || state.pendingAskUser || state.pendingGoalReview) {
        useConversationStore.setState({ isGenerating: false, recovering: false, compacting: false })
        return
      }

      const cancelled = state.cancelRequested
      commitPendingMessage()

      // 接回来的 run 结束后以 /state 为准对齐：join_stream 不补发断线前的内容
      if (options.recovered && !cancelled) {
        void refreshThread(threadId)
      }
    },
  }
}

/** 后端不返回 title，用首条用户消息兜底（设计文档 7.4） */
function deriveTitle(thread: Thread | undefined, msgs: Message[] | undefined): string {
  const existing = thread?.title?.trim()
  if (existing && existing !== 'Untitled' && existing !== '新任务') return existing
  const firstUser = msgs?.find((m) => m.role === 'user' && m.content.trim())
  return firstUser ? firstUser.content.trim().slice(0, 24) : '新任务'
}

/**
 * 拉历史失败时的提示。
 *
 * 404 单独说人话：平台只回 "Thread or assistant not found."，
 * 但用户真正遇到的多半是「URL 里的会话被删了」或「后端重启过」，
 * 直接透传英文报错等于让人自己猜。
 */
function loadErrorMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 404) {
    return '会话不存在或已被删除（后端重启后旧会话也可能取不到）'
  }
  return errorMessage(err)
}

export const useConversationStore = create<ConversationState>((set, get) => ({
  threads: null,
  activeThreadId: null,
  messages: {},
  subagentSessions: {},
  compactions: {},
  compacting: false,
  titles: {},
  pendingMessage: null,
  pendingThreadId: null,
  isGenerating: false,
  recovering: false,
  loading: false,
  error: null,
  cancelRequested: false,
  pendingApproval: null,
  pendingAskUser: null,
  pendingGoalReview: null,

  async loadThreads() {
    set({ loading: true })
    try {
      const threads = await threadApi.listThreads()
      // 刷新页面后 taskStore 是空的：用线程 metadata 回填工作空间/权限
      threads.forEach(hydrateTaskSettings)
      set((state) => ({
        threads,
        titles: {
          ...state.titles,
          ...Object.fromEntries(threads.map((t) => [t.thread_id, deriveTitle(t, state.messages[t.thread_id])])),
        },
        // 这里不把 error 清空：ChatPage 挂载时 loadThreads 和 selectThread 是并发跑的，
        // 列表晚返回会顺手抹掉 selectThread 刚设的错误（会话已删除之类），错误条就再也不出现
      }))
    } catch (err) {
      // 失败时 threads 保持 null（"还不知道"），不能变成 []：
      // [] 的意思是"确认没有历史会话"，而失败的列表不等于空列表。
      // 调用方看到 null 就不会拿"没有历史"当结论去新建会话。
      set({ error: errorMessage(err) })
    } finally {
      set({ loading: false })
    }
  },

  async createThread() {
    set({ error: null })
    try {
      const thread = await threadApi.createThread()
      // 把 draft 固化到新任务上再重置：否则这个任务的参数会一直"跟着" draft 变，
      // 下一条新任务改了工作空间或权限，回头看这条任务的运行边界也跟着变了
      useTaskStore.getState().adoptDraft(thread.thread_id)

      set((state) => ({
        threads: [thread, ...(state.threads ?? [])],
        activeThreadId: thread.thread_id,
        messages: { ...state.messages, [thread.thread_id]: [] },
        titles: { ...state.titles, [thread.thread_id]: deriveTitle(thread, []) },
      }))
      return thread.thread_id
    } catch (err) {
      set({ error: errorMessage(err) })
      return null
    }
  },

  async selectThread(id) {
    // 浏览器后退/前进不一定走 ChatPage 的 handleSelect，这里兜底停掉当前运行
    if (get().isGenerating) get().cancelRun()

    // 切线程先清掉上一条线程的全局 pending，读到的 state 会重新决定要显示什么
    resetStreamBuffer()
    set({
      activeThreadId: id,
      error: null,
      loading: true,
      pendingMessage: null,
      pendingThreadId: null,
      pendingApproval: null,
      pendingAskUser: null,
      pendingGoalReview: null,
      isGenerating: false,
      recovering: false,
      compacting: false,
      cancelRequested: false,
    })

    // 刷新后 taskStore 是空的；先试一次。loadThreads 可能比这个请求慢，
    // 所以下面拿到快照之后还会再试（两次都是幂等的，已有设置不会被覆盖）。
    const known = get().threads?.find((t) => t.thread_id === id)
    if (known) hydrateTaskSettings(known)

    try {
      // 每次都读 state：缓存不能代表“run 是否还在跑”，刷新/断线恢复必须看 next/interrupts
      const snapshot = await threadApi.loadThreadSnapshot(id)
      // 读盘期间用户已经切走：别把旧线程的结果塞进当前 UI
      if (get().activeThreadId !== id) return

      const thread = get().threads?.find((t) => t.thread_id === id)
      if (thread) hydrateTaskSettings(thread)

      const active =
        snapshot.next.length > 0 ||
        snapshot.interrupts.length > 0 ||
        !!snapshot.askUser ||
        !!snapshot.goalReview
      const messages = threadApi.restoreMessages(id, snapshot.rawMessages, {
        unresolvedToolCalls: active ? 'pending' : 'error',
      })
      restoreSubagentSessions(id, snapshot.subagentSessions)
      restoreTodos(id, snapshot.todos)
      restoreCompaction(id, snapshot.compaction)

      set((state) => {
        const thread = state.threads?.find((t) => t.thread_id === id)
        return {
          messages: { ...state.messages, [id]: messages },
          titles: { ...state.titles, [id]: deriveTitle(thread, messages) },
        }
      })

      if (snapshot.interrupts.length > 0) {
        presentInterrupt(id, snapshot.interrupts, messages)
        return
      }

      if (snapshot.askUser) {
        presentAskUser(id, snapshot.askUser, messages)
        return
      }

      if (snapshot.goalReview) {
        presentGoalReview(id, snapshot.goalReview, messages)
        return
      }

      if (snapshot.next.length > 0) {
        // state 说还没跑完：再确认有没有活跃 run。有就轮询到结束；
        // 没有的话说明是一次中断的旧状态，不能一直转圈。
        const runs = await threadApi.listRuns(id)
        if (get().activeThreadId !== id) return
        const activeRun = runs.find(isActiveRun)
        if (activeRun) {
          void startRecoveryPolling(id, activeRun.run_id)
          return
        }

        const settled = threadApi.restoreMessages(id, snapshot.rawMessages)
        set((state) => ({
          messages: { ...state.messages, [id]: settled },
          pendingMessage: null,
          pendingThreadId: null,
          isGenerating: false,
          recovering: false,
          error: '上次运行已中断，未收到工具结果',
        }))
        return
      }

      set({
        pendingMessage: null,
        pendingThreadId: null,
        isGenerating: false,
        recovering: false,
        pendingApproval: null,
        pendingAskUser: null,
        cancelRequested: false,
      })
    } catch (err) {
      set({ error: loadErrorMessage(err) })
    } finally {
      set({ loading: false })
    }
  },

  async deleteThread(id) {
    // 删当前正在跑/恢复的线程时先停掉运行，否则轮询会一直打一个已删除的 thread
    if (get().activeThreadId === id && get().isGenerating) get().cancelRun()

    try {
      await threadApi.deleteThread(id)
      // 任务删了，它的运行参数和待办也不该留在内存里
      useTaskStore.getState().reset(id)
      useTodoStore.getState().clearTodos(id)

      const wasActive = get().activeThreadId === id
      set((state) => {
        const messages = { ...state.messages }
        delete messages[id]
        const titles = { ...state.titles }
        delete titles[id]
        const compactions = { ...state.compactions }
        delete compactions[id]
        const threads = state.threads?.filter((t) => t.thread_id !== id) ?? null
        return { threads, messages, titles, compactions }
      })

      // 删掉的正是当前会话时**不改 activeThreadId**，也不在这里 selectThread。
      //
      // 路由上的 threadId 是唯一真源（见 ChatPage.tsx）：URL 还没切走之前先把
      // activeThreadId 换成别的会话，ChatPage 的 effect 会发现两边不一致，又去
      // selectThread 那个已经删掉的会话 → 404 → 页面弹「会话不存在」。
      //
      // 保持 activeThreadId 不动，effect 的依赖没变、根本不会重跑；切到下一个
      // 会话交给路由驱动——调用方 navigate 过去，effect 自然会选中它。
      if (wasActive) return

      const next = get().activeThreadId
      if (next) await get().selectThread(next)
    } catch (err) {
      set({ error: errorMessage(err) })
    }
  },

  async sendMessage(content) {
    const text = content.trim()
    const state = get()
    if (!text || state.isGenerating) return
    if (state.pendingApproval) {
      set({ error: '请先批准或拒绝待确认的操作' })
      return
    }
    if (state.pendingAskUser) {
      set({ error: '请先回答 agent 的问题' })
      return
    }
    if (state.pendingGoalReview) {
      set({ error: '请先审阅 agent 起草的验收标准' })
      return
    }

    let threadId = state.activeThreadId
    if (!threadId) {
      const created = await get().createThread()
      if (!created) return
      threadId = created
    }

    const now = new Date().toISOString()
    const userMessage: Message = {
      id: nextId('msg'),
      thread_id: threadId,
      role: 'user',
      content: text,
      parts: [{ kind: 'text', text }],
      created_at: now,
    }

    const pending = emptyAssistant(threadId)

    set((prev) => ({
      messages: {
        ...prev.messages,
        [threadId!]: [...(prev.messages[threadId!] ?? []), userMessage],
      },
      titles: {
        ...prev.titles,
        // 标题取的是**首条**用户消息（deriveTitle 的契约），所以这里必须带上该会话
        // 已有的消息，不能只传 [userMessage]——否则新消息会被当成首条，在还没写进
        // metadata.title 的旧会话里发一条消息就把标题顶掉了。
        [threadId!]: deriveTitle(
          prev.threads?.find((t) => t.thread_id === threadId),
          [...(prev.messages[threadId!] ?? []), userMessage],
        ),
      },
      pendingMessage: pending,
      pendingThreadId: threadId,
      isGenerating: true,
      recovering: false,
      // 压缩是在后端生成的，**不进流**：这一轮收不到任何 token。
      // 先把「正在压缩对话历史…」摆出来，别让它看着像卡住了。
      compacting: text === COMPACTION_COMMAND,
      cancelRequested: false,
      error: null,
    }))

    // 工作空间与权限按任务存；发送这一刻读一次快照，跑完之前再改不影响本次运行。
    // 模型是全局偏好（侧边栏下拉框），存在 settingsStore 里，同样在发送这一刻取快照。
    const taskSettings = useTaskStore.getState().resolve(threadId)
    const runOptions: RunOptions = {
      ...taskSettings,
      model: useSettingsStore.getState().selectedId,
    }

    // 标题写进后端的 metadata：平台的 Thread 没有 title 字段，
    // 只存前端内存的话刷新页面侧边栏就全变成"新任务"了。
    // 写失败不影响主流程，标题退回从首条消息推导。
    //
    // 工作空间和权限也一起写：它们按任务存，但 taskStore 只在内存里（刷新就丢）。
    // 记进 thread metadata 后，加载线程时能回填（hydrateTaskSettings），HITL
    // 恢复时批准的命令才不会跑错目录；「最近用过的项目」也从这里读。
    // PATCH 返回的是合并后的完整 metadata，顺手更新本地列表，免得最近项目
    // 要刷新页面才出现。
    const title = get().titles[threadId!]
    const metadata: Record<string, unknown> = {
      workspace: taskSettings.workspace,
      permissions: taskSettings.permissions,
      // 勾选的 skill 也存进去：刷新页面后能回填，不用重新勾一遍
      skills: taskSettings.skills,
    }
    if (title && title !== '新任务') metadata.title = title
    // **先落盘再开跑**：审批挂起时刷新页面，档位和工作空间是从 metadata 回填的
    // （taskStore 只在内存里）。PATCH 跑在 run 前面，就不会出现「run 已经挂起、
    // metadata 还没写进去，刷新后回填成默认档位」——那会让恢复时的判定跟发起
    // 时对不上。写失败不阻塞主流程（catch 掉），标题退回从首条消息推导。
    await threadApi
      .updateThreadMetadata(threadId!, metadata)
      .then((updated) => {
        set((prev) => ({
          threads:
            prev.threads?.map((thread) =>
              thread.thread_id === updated.thread_id
                ? { ...thread, metadata: updated.metadata }
                : thread,
            ) ?? null,
        }))
      })
      .catch(() => {})

    // 新一轮开始：把上一轮可能残留的缓冲片段丢掉（正常情况下 onEnd 已经冲干净了）
    resetStreamBuffer()
    cancelCurrentRun = streamRun(threadId, text, runOptions, createRunHandlers(threadId))
  },

  cancelRun() {
    const state = get()
    if (!state.isGenerating) return
    set({
      cancelRequested: true,
      pendingApproval: null,
      pendingAskUser: null,
      pendingGoalReview: null,
      recovering: false,
      compacting: false,
    })

    // 有活的流（首次运行或 join 回来的流）就交给它收尾；
    // 纯轮询恢复没有 cancelCurrentRun，需要自己停循环并调 cancel 接口
    if (cancelCurrentRun) {
      recoveryGeneration += 1
      cancelCurrentRun()
      return
    }
    void cancelRecovery(state.pendingThreadId ?? state.activeThreadId)
  },

  decideApproval(decisions) {
    const pending = get().pendingApproval
    if (!pending) return
    // 数量必须跟挂起时的 action_requests 一样多，否则框架直接抛
    // 「Number of human decisions (N) does not match number of hanging tool calls (M)」。
    if (decisions.length !== pending.requests.length) return

    // 先把卡片状态落定，防止连点两次发两次恢复请求；恢复请求本身也是流式运行
    set({ pendingApproval: null, recovering: false, isGenerating: true, pendingThreadId: pending.threadId })
    if (!get().pendingMessage) {
      // 从 /state 恢复出来的审批卡片可能没有 pendingMessage（历史里直接挂卡片时）
      const pendingMessage = emptyAssistant(pending.threadId)
      set({ pendingMessage, pendingThreadId: pending.threadId })
    }
    const status: 'approved' | 'rejected' | 'edited' =
      decisions.every((d) => d.type === 'approve')
        ? 'approved'
        : decisions.some((d) => d.type === 'reject')
          ? 'rejected'
          : 'edited'
    patchPending((msg) => ({
      ...msg,
      parts: msg.parts.map((part) =>
        part.kind === 'approval' && part.id === pending.id
          ? { ...part, status }
          : part,
      ),
    }))

    // 工作空间和档位要原样带回去：恢复时后端会用它们继续跑（权限判定还会再跑
    // 一次）。审批挂起期间两个选择器是禁用的，刷新后则靠 thread metadata 回填，
    // 所以这里读到的就是发起 run 时的值——否则批准的命令会跑到别的目录里。
    // 模型同理：恢复时后端按 context 里的 model 换模型，带空了就退回默认模型。
    //
    // （后端另外把档位记进了图状态，档位就算回传错了也不会改变判定；这里原样
    //  带回去是为了让恢复这一轮跟发起那一轮看到的是同一套配置。）
    const taskSettings = useTaskStore.getState().resolve(pending.threadId)
    const runOptions: RunOptions = {
      ...taskSettings,
      model: useSettingsStore.getState().selectedId,
    }

    cancelCurrentRun = resumeRun(
      pending.threadId,
      decisions,
      runOptions,
      // 恢复请求本身也会流式返回；结束后以 state 对齐，补上挂起前后没进 pending 的内容
      createRunHandlers(pending.threadId, { recovered: true }),
    )
  },

  answerAskUser(answers, options) {
    const pending = get().pendingAskUser
    if (!pending) return

    // 必答题没答完就不发：后端会把没答的题当成「用户没回答」，
    // 模型拿到的是残缺的答案，与其发出去不如让用户补上。
    // 用户明确选择「让它自己决定」时跳过这个检查。
    const missing = pending.request.questions.filter((question) => {
      if (!question.required) return false
      const value = answers[question.id]
      if (value === undefined) return true
      if (Array.isArray(value)) return value.length === 0
      return value.trim() === ''
    })
    if (missing.length > 0 && !options?.skip) {
      set({ error: '还有必答的问题没回答' })
      return
    }

    // 先把卡片状态落定，防止连点两次发两次恢复请求；恢复请求本身也是流式运行
    set({ pendingAskUser: null, recovering: false, isGenerating: true, pendingThreadId: pending.threadId })
    if (!get().pendingMessage) {
      // 从 /state 恢复出来的提问卡片可能没有 pendingMessage（历史里直接挂卡片时）
      const pendingMessage = emptyAssistant(pending.threadId)
      set({ pendingMessage, pendingThreadId: pending.threadId })
    }
    patchPending((msg) => ({
      ...msg,
      parts: msg.parts.map((part) =>
        part.kind === 'ask_user' && part.id === pending.id
          ? { ...part, status: 'answered' as const }
          : part,
      ),
    }))

    // 任务参数照样原样带回去：工作空间、档位、模型、skill 都跟发起那轮一致。
    const taskSettings = useTaskStore.getState().resolve(pending.threadId)
    const runOptions: RunOptions = {
      ...taskSettings,
      model: useSettingsStore.getState().selectedId,
    }

    cancelCurrentRun = resumeAskUser(
      pending.threadId,
      answers,
      runOptions,
      // 恢复请求本身也会流式返回；结束后以 state 对齐，补上挂起前后没进 pending 的内容
      createRunHandlers(pending.threadId, { recovered: true }),
    )
  },

  reviewGoal(decision) {
    const pending = get().pendingGoalReview
    if (!pending) return

    // 接受和修改都要带标准；一条都没有就不该定稿
    if (decision.action !== 'reject' && decision.criteria.length === 0) {
      set({ error: '验收标准不能是空的' })
      return
    }

    // 先把卡片状态落定，防止连点两次发两次恢复请求；恢复请求本身也是流式运行
    set({
      pendingGoalReview: null,
      recovering: false,
      isGenerating: true,
      pendingThreadId: pending.threadId,
    })
    if (!get().pendingMessage) {
      // 从 /state 恢复出来的审阅卡片可能没有 pendingMessage（历史里直接挂卡片时）
      const pendingMessage = emptyAssistant(pending.threadId)
      set({ pendingMessage, pendingThreadId: pending.threadId })
    }
    const status: 'accepted' | 'edited' | 'rejected' =
      decision.action === 'reject'
        ? 'rejected'
        : decision.action === 'edit'
          ? 'edited'
          : 'accepted'
    patchPending((msg) => ({
      ...msg,
      parts: msg.parts.map((part) =>
        part.kind === 'goal_review' && part.id === pending.id
          ? { ...part, status }
          : part,
      ),
    }))

    // 任务参数照样原样带回去：工作空间、档位、模型、skill 都跟发起那轮一致。
    const taskSettings = useTaskStore.getState().resolve(pending.threadId)
    const runOptions: RunOptions = {
      ...taskSettings,
      model: useSettingsStore.getState().selectedId,
    }

    cancelCurrentRun = resumeGoalReview(
      pending.threadId,
      decision,
      runOptions,
      // 恢复请求本身也会流式返回；结束后以 state 对齐，补上挂起前后没进 pending 的内容
      createRunHandlers(pending.threadId, { recovered: true }),
    )
  },

  putSubagentSession(threadId, session) {
    putSubagentSession(threadId, session)
  },

  clearError() {
    set({ error: null })
  },
}))
