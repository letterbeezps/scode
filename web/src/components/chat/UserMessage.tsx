import { memo } from 'react'
import type { Message } from '../../api/types'
import { isSlashCommand } from '../../lib/commands'
import { MarkdownContent } from './markdown/MarkdownContent'

function UserMessageInner({ message }: { message: Message }) {
  // 斜杠命令渲染成「命令气泡」——`/compaction` 显示成一句普通聊天看着像在说胡话
  if (isSlashCommand(message.content)) {
    return (
      <div className="animate-fade-up flex justify-end px-4 py-3">
        <div className="rounded-lg border border-line bg-raised px-3 py-1.5 font-mono text-[13px] text-fg">
          {message.content.trim()}
        </div>
      </div>
    )
  }

  return (
    <div className="animate-fade-up flex justify-end px-4 py-3">
      <div className="max-w-[85%] rounded-lg bg-bubble px-4 py-2.5 text-white">
        <MarkdownContent
          content={message.content}
          className="text-[14px] leading-7 text-white [&_a]:text-white [&_code]:bg-white/15 [&_code]:text-white"
        />
      </div>
    </div>
  )
}

/**
 * 用 memo 包一层：流式生成时每来一批增量消息列表都会重渲染，
 * 用户消息的 `message` 引用不变，没必要跟着重画（markdown 重新解析不便宜）。
 * 详见 AssistantMessage 里同样的说明。
 */
export const UserMessage = memo(UserMessageInner)
