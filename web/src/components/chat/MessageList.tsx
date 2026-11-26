/**
 * 消息列表（前端设计文档 4.1）。
 *
 * 流式生成中的 pendingMessage 单独渲染在末尾。历史消息组件自带
 * `React.memo`（见 AssistantMessage / UserMessage）：pendingMessage 每批
 * 增量都会变，列表随之重渲染，但没有 memo 的话**所有历史消息**都会跟着
 * 重画一遍（每条里的 markdown 都要重新解析）——长对话下这是卡顿的主因。
 *
 * 增量的合并节奏在 store 里（conversationStore 的 streamBuffer）：
 * 平台的 messages 档给的是累计快照，一个长思考能吐上千个分片，
 * 逐个分片都 setState 一次会把主线程打满。
 */
import { ArrowDown, Loader2 } from 'lucide-react'
import type { Message } from '../../api/types'
import { cn } from '../../lib/cn'
import { useAutoScroll } from '../../hooks/useAutoScroll'
import { UserMessage } from './UserMessage'
import { AssistantMessage } from './AssistantMessage'

interface Props {
  messages: Message[]
  pendingMessage: Message | null
  isGenerating: boolean
  /** 断线/刷新后正在等后端把 run 跑完 */
  recovering?: boolean
}

export function MessageList({ messages, pendingMessage, isGenerating, recovering }: Props) {
  const { containerRef, contentRef, pinned, scrollToBottom, handleScroll } = useAutoScroll<HTMLDivElement>()

  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={containerRef}
        onScroll={handleScroll}
        className="scrollbar-slim h-full overflow-y-auto"
      >
        <div ref={contentRef} className="mx-auto w-full max-w-4xl px-2 py-4">
          {messages.map((message) =>
            message.role === 'user' ? (
              <UserMessage key={message.id} message={message} />
            ) : (
              <AssistantMessage key={message.id} message={message} />
            ),
          )}

          {pendingMessage && <AssistantMessage message={pendingMessage} streaming />}

          {isGenerating && !pendingMessage && (
            <div className="flex items-center gap-2 px-4 py-3 text-sm text-fg-muted">
              <Loader2 className="size-4 animate-spin-slow" />
              {recovering ? '连接中断，正在等待后端完成…' : '正在思考…'}
            </div>
          )}

          {recovering && pendingMessage && (
            <div className="flex items-center gap-2 px-4 pb-3 text-xs text-fg-muted">
              <Loader2 className="size-3 animate-spin-slow" />
              连接中断，正在等待后端完成…
            </div>
          )}
        </div>
      </div>

      {!pinned && (
        <button
          type="button"
          onClick={() => scrollToBottom()}
          aria-label="回到底部"
          className={cn(
            'absolute bottom-4 left-1/2 -translate-x-1/2 rounded-full border border-line',
            'bg-surface px-3 py-1.5 text-xs text-fg shadow-lg transition-colors hover:bg-raised',
          )}
        >
          <ArrowDown className="mr-1 inline size-3.5" />
          回到底部
        </button>
      )}
    </div>
  )
}
