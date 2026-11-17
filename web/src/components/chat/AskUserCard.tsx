/**
 * agent 提问卡片。
 *
 * 后端 `stupid_code/graph/ask_user.py` 的中间件在模型调用 `ask_user` 工具时
 * 挂起图，把问题通过 LangGraph 的 `__interrupt__` 事件发过来；用户回答后
 * 前端用 `command.resume` 把答案送回去，图从提问那个点继续跑。
 *
 * 跟审批卡片（`ApprovalCard`）的区别：审批问的是「这次工具调用放不放行」，
 * 提问问的是「这里需要你拍板」。两者的中断载荷和恢复载荷都不同，所以是
 * 两张卡片、两套恢复逻辑。
 *
 * 题目 id 由后端生成（`q1`、`q2`……），**必须原样回传**——后端按 id 取答案，
 * 对不上就当这题没答。
 */
import { useState } from 'react'
import { Check, MessageCircleQuestion, Send, SkipForward } from 'lucide-react'
import type { AskUserAnswers, AskUserQuestion, AskUserRequest } from '../../api/types'
import { cn } from '../../lib/cn'
import { useConversationStore } from '../../store/conversationStore'

interface Props {
  id: string
  request: AskUserRequest
  status: 'pending' | 'answered'
}

/** 一题的自由文本答案（选择题用不到）。 */
function textOf(value: AskUserAnswers[string]): string {
  return typeof value === 'string' ? value : ''
}

/** 一题勾选的选项（选择题用得到）。 */
function selectedOf(value: AskUserAnswers[string]): string[] {
  return Array.isArray(value) ? value : []
}

export function AskUserCard({ id, request, status }: Props) {
  const pendingId = useConversationStore((s) => s.pendingAskUser?.id)
  const answerAskUser = useConversationStore((s) => s.answerAskUser)

  // 只有当前待回答的那张卡能点：避免历史卡片上的输入框还能被点到
  const actionable = status === 'pending' && pendingId === id

  const [answers, setAnswers] = useState<AskUserAnswers>({})

  const setText = (question: AskUserQuestion, value: string) => {
    setAnswers((prev) => ({ ...prev, [question.id]: value }))
  }

  const toggleOption = (question: AskUserQuestion, option: string) => {
    setAnswers((prev) => {
      const current = selectedOf(prev[question.id])
      const next = current.includes(option)
        ? current.filter((o) => o !== option)
        : [...current, option]
      return { ...prev, [question.id]: next }
    })
  }

  /** 必答题都答了才能提交 */
  const missing = request.questions.filter((question) => {
    if (!question.required) return false
    const value = answers[question.id]
    if (value === undefined) return true
    if (Array.isArray(value)) return value.length === 0
    return value.trim() === ''
  })

  const submit = () => {
    if (missing.length > 0) return
    answerAskUser(answers)
  }

  /** 让 agent 自己决定：答案表留空，后端会告诉模型「用户没有回答」 */
  const skip = () => {
    answerAskUser({}, { skip: true })
  }

  return (
    <div
      className={cn(
        'my-2 overflow-hidden rounded-lg border bg-bg',
        actionable ? 'border-accent/50' : 'border-line',
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        {status === 'answered' ? (
          <Check className="size-3.5 text-success" />
        ) : (
          <MessageCircleQuestion className="size-3.5 text-accent" />
        )}
        <span className="text-xs font-medium text-fg">
          {status === 'answered' ? '已回答' : 'agent 需要你拍板'}
        </span>
        {status === 'pending' && request.questions.length > 1 && (
          <span className="ml-auto font-mono text-[11px] text-fg-muted">
            {request.questions.length} 个问题
          </span>
        )}
      </div>

      {request.questions.map((question) => (
        <div key={question.id} className="border-t border-line px-3 py-2">
          <p className="mb-1.5 text-[12px] leading-relaxed text-fg">
            {question.question}
            {question.required && <span className="ml-1 text-warn">*</span>}
          </p>

          {question.kind === 'text' ? (
            <textarea
              value={textOf(answers[question.id])}
              onChange={(e) => setText(question, e.target.value)}
              readOnly={!actionable}
              spellCheck={false}
              rows={2}
              placeholder="写下你的答案…"
              className="scrollbar-slim max-h-40 w-full resize-y rounded-md border border-line bg-surface px-2 py-1.5 text-[12px] leading-relaxed text-fg outline-none placeholder:text-fg-muted focus:border-accent/50 disabled:opacity-60"
            />
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {question.options.map((option) => {
                const selected = selectedOf(answers[question.id]).includes(option)
                return (
                  <button
                    key={option}
                    type="button"
                    disabled={!actionable}
                    onClick={() => toggleOption(question, option)}
                    className={cn(
                      'flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] transition-colors disabled:opacity-60',
                      selected
                        ? 'border-accent/50 bg-accent/10 text-accent'
                        : 'border-line bg-surface text-fg-muted hover:text-fg',
                    )}
                  >
                    {selected && <Check className="size-3" />}
                    {option}
                  </button>
                )
              })}
            </div>
          )}
        </div>
      ))}

      {actionable && (
        <div className="flex items-center justify-end gap-1.5 border-t border-line px-3 py-2">
          <button
            type="button"
            onClick={skip}
            className="flex items-center gap-1 rounded-md border border-line px-2.5 py-1 text-[11px] font-medium text-fg-muted transition-colors hover:text-fg"
          >
            <SkipForward className="size-3" />
            让它自己决定
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={missing.length > 0}
            className={cn(
              'flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors',
              missing.length > 0
                ? 'cursor-not-allowed border-line bg-surface text-fg-muted'
                : 'border-accent/40 bg-accent/10 text-accent hover:bg-accent/20',
            )}
          >
            <Send className="size-3" />
            提交回答
          </button>
        </div>
      )}
    </div>
  )
}
