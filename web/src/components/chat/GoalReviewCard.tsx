/**
 * 验收标准审阅卡片。
 *
 * `/goal` 流程第 ② 段：agent 起草完验收标准，图挂起等人点头；用户定稿之后
 * 标准才写进 rubric，主 agent 才开始干活。
 *
 * 三个动作：
 *
 * - **定稿** —— 接受当前这版标准（改过文字就是「修改」）。
 * - **打回重写** —— 附一句反馈，后端重新起草一版，再挂起等你看第二版。
 *   轮数有上限（后端给的 `maxRounds`），到顶了就不让再打回——用户连点
 *   十几次「打回」是可能的。
 *
 * **定稿时必须把标准原样回传**：后端恢复时会把上一次的恢复值重放一遍
 * （等于又起草了一次），不回传的话最后定稿的可能就是用户没看过的那一版。
 */
import { useState } from 'react'
import { Check, ClipboardCheck, PencilLine, RotateCcw, Target } from 'lucide-react'
import type { GoalReviewRequest } from '../../api/types'
import { cn } from '../../lib/cn'
import { useConversationStore } from '../../store/conversationStore'

interface Props {
  id: string
  request: GoalReviewRequest
  status: 'pending' | 'accepted' | 'edited' | 'rejected'
}

export function GoalReviewCard({ id, request, status }: Props) {
  const pendingId = useConversationStore((s) => s.pendingGoalReview?.id)
  const reviewGoal = useConversationStore((s) => s.reviewGoal)

  // 只有当前待审的那张卡能点：避免历史卡片上的输入框还能被点到
  const actionable = status === 'pending' && pendingId === id

  /** 卡片里的标准：一条一行，可以直接改 */
  const [criteria, setCriteria] = useState(request.criteria.join('\n'))
  /** 打回时的反馈 */
  const [feedback, setFeedback] = useState('')
  /** 打回面板展开中 */
  const [rejecting, setRejecting] = useState(false)

  const lines = criteria
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)

  const changed =
    lines.join('\n') !== request.criteria.map((c) => c.trim()).join('\n')

  const atLimit = request.round >= request.maxRounds

  const accept = () => {
    if (lines.length === 0) return
    reviewGoal(
      changed
        ? { action: 'edit', criteria: lines }
        : { action: 'accept', criteria: lines },
    )
  }

  const reject = () => {
    reviewGoal({ action: 'reject', feedback: feedback.trim() })
  }

  return (
    <div
      className={cn(
        'my-2 overflow-hidden rounded-lg border bg-bg',
        actionable ? 'border-accent/50' : 'border-line',
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        {status === 'pending' ? (
          <ClipboardCheck className="size-3.5 text-accent" />
        ) : (
          <Check className="size-3.5 text-success" />
        )}
        <span className="text-xs font-medium text-fg">
          {status === 'pending'
            ? '验收标准待审阅'
            : status === 'rejected'
              ? '已打回重写'
              : status === 'edited'
                ? '已按你的修改定稿'
                : '已定稿'}
        </span>
        {request.round > 1 && (
          <span className="ml-auto font-mono text-[11px] text-fg-muted">
            第 {request.round} 轮
          </span>
        )}
      </div>

      <div className="border-t border-line px-3 py-2">
        <p className="mb-1 flex items-start gap-1.5 text-[12px] leading-relaxed text-fg-muted">
          <Target className="mt-0.5 size-3 shrink-0" />
          <span>
            {request.objective || request.goal}
            {request.objective && request.goal && request.objective !== request.goal && (
              <span className="ml-1 text-fg-muted">（你的原话：{request.goal}）</span>
            )}
          </span>
        </p>

        {request.feedback && (
          <p className="mb-1.5 rounded-md border border-warn/30 bg-warn/10 px-2 py-1 text-[11px] leading-relaxed text-fg-muted">
            上一轮你的意见：{request.feedback}
          </p>
        )}

        <textarea
          value={criteria}
          onChange={(e) => setCriteria(e.target.value)}
          readOnly={!actionable}
          spellCheck={false}
          rows={Math.max(3, Math.min(10, request.criteria.length + 1))}
          placeholder={'一条一行，例如：\n限流阈值是每分钟 10 次\n第 11 次请求返回 429'}
          className="scrollbar-slim max-h-60 w-full resize-y rounded-md border border-line bg-surface px-2 py-1.5 text-[12px] leading-relaxed text-fg outline-none placeholder:text-fg-muted focus:border-accent/50 disabled:opacity-60"
        />
        <p className="mt-1 text-[11px] leading-4 text-fg-muted">
          一条一个可单独核验的事实。改完点「定稿」，这些就是这次任务的验收标准。
        </p>
      </div>

      {rejecting && actionable && (
        <div className="border-t border-line px-3 py-2">
          <textarea
            autoFocus
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            spellCheck={false}
            rows={2}
            placeholder="哪里不对？比如「没提限流阈值」「把已有接口改掉了」"
            className="scrollbar-slim max-h-32 w-full resize-y rounded-md border border-line bg-surface px-2 py-1.5 text-[12px] leading-relaxed text-fg outline-none placeholder:text-fg-muted focus:border-accent/50"
          />
        </div>
      )}

      {actionable && (
        <div className="flex items-center justify-end gap-1.5 border-t border-line px-3 py-2">
          {rejecting ? (
            <>
              <button
                type="button"
                onClick={() => setRejecting(false)}
                className="flex items-center gap-1 rounded-md border border-line px-2.5 py-1 text-[11px] font-medium text-fg-muted transition-colors hover:text-fg"
              >
                取消
              </button>
              <button
                type="button"
                onClick={reject}
                disabled={!feedback.trim()}
                className={cn(
                  'flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors',
                  feedback.trim()
                    ? 'border-warn/50 bg-warn/10 text-warn hover:bg-warn/20'
                    : 'cursor-not-allowed border-line bg-surface text-fg-muted',
                )}
              >
                <RotateCcw className="size-3" />
                让它重写
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                onClick={() => setRejecting(true)}
                disabled={atLimit}
                title={
                  atLimit
                    ? `重写上限 ${request.maxRounds} 轮已到，直接定稿或改一改`
                    : '附一句反馈，让 agent 重新起草一版'
                }
                className="flex items-center gap-1 rounded-md border border-line px-2.5 py-1 text-[11px] font-medium text-fg-muted transition-colors hover:text-fg disabled:cursor-not-allowed disabled:opacity-40"
              >
                <RotateCcw className="size-3" />
                打回重写
              </button>
              <button
                type="button"
                onClick={accept}
                disabled={lines.length === 0}
                className={cn(
                  'flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors',
                  lines.length === 0
                    ? 'cursor-not-allowed border-line bg-surface text-fg-muted'
                    : 'border-accent/40 bg-accent/10 text-accent hover:bg-accent/20',
                )}
              >
                {changed ? <PencilLine className="size-3" /> : <Check className="size-3" />}
                定稿
              </button>
            </>
          )}
        </div>
      )}
    </div>
  )
}
