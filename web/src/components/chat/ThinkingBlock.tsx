/**
 * 思考过程块：把模型的 thinking 内容折叠展示。
 *
 * 思考内容来自模型的 reasoning（Anthropic 的 thinking 块），
 * 后端开了思考预算（conf/config.toml 的 [models.thinking]）才会有。
 *
 * 展开策略：**当前模型回合**默认展开——能看着它一段段长出来；
 * 下一个回合开始（`streaming` 变 false）就收起。
 *
 * **为什么「下一个回合开始」就要收起**：一次运行里模型可能想几十回，
 * 每一回都留一个思考块。展开的思考块会把自己的全文渲染进 DOM——
 * 实测一次 28 回合的会话，DOM 里同时躺着 135,608 字符的思考文本，
 * 每来一批增量都要重排重绘一遍，页面卡成幻灯片。只留当前回合展开，
 * DOM 里的思考文本就只剩一份。
 */
import { memo, useState } from 'react'
import { Brain, ChevronRight } from 'lucide-react'
import { cn } from '../../lib/cn'

interface Props {
  text: string
  /** 当前模型回合正在生成：默认展开 */
  streaming?: boolean
}

function ThinkingBlockInner({ text, streaming }: Props) {
  /**
   * 展开与否由「用户点没点过」和「是不是当前回合」共同决定：
   *
   * - 没点过 → 跟着 `streaming` 走：当前回合展开，下一个回合开始就收起；
   * - 点过 → 听用户的：手动收起就一直收起，手动展开就一直展开。
   *
   * 这样不用在 effect 里 setState（那是「渲染期派生」的另一条路），
   * 也不会出现「effect 里 setState 触发二次渲染」的连锁。
   */
  const [toggled, setToggled] = useState<boolean | null>(null)
  const expanded = toggled ?? (streaming ?? false)

  if (!text) return null

  return (
    <div className="my-2 overflow-hidden rounded-lg border border-line bg-surface/60">
      <button
        type="button"
        onClick={() => setToggled(!expanded)}
        aria-expanded={expanded}
        className="flex w-full items-center gap-2 px-3 py-1.5 text-left transition-colors hover:bg-surface"
      >
        <ChevronRight
          className={cn(
            'size-3.5 shrink-0 text-fg-muted transition-transform',
            expanded && 'rotate-90',
          )}
        />
        <Brain className="size-3.5 shrink-0 text-fg-muted" />
        <span className="text-xs text-fg-muted">思考过程</span>
        <span className="ml-auto shrink-0 text-[10px] text-fg-muted">{text.length} 字</span>
      </button>

      {expanded && (
        <div className="scrollbar-slim max-h-96 overflow-auto border-t border-line px-3 py-2 text-xs leading-relaxed whitespace-pre-wrap text-fg-muted">
          {text}
        </div>
      )}
    </div>
  )
}

/**
 * 用 memo 包一层：思考块后面接了工具卡片时，前面的思考块不用跟着重画
 * （正文动辄上万字，重画一次不便宜）。
 */
export const ThinkingBlock = memo(ThinkingBlockInner)
