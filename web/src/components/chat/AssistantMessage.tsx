/**
 * 助手消息：按顺序渲染「文本 + 工具调用」混合的有序片段。
 *
 * 顺序来自 Message.parts，而不是把 content 和 tool_calls 平铺渲染——
 * 模型是先说一段话、再调工具、再接着说，这样才读得下去。
 */
import { memo } from 'react'
import { Ban } from 'lucide-react'
import type { Message } from '../../api/types'
import { MarkdownContent } from './markdown/MarkdownContent'
import { ToolCallCard } from './tools/ToolCallCard'
import { ApprovalCard } from './ApprovalCard'
import { AskUserCard } from './AskUserCard'
import { GoalReviewCard } from './GoalReviewCard'
import { ThinkingBlock } from './ThinkingBlock'
import { CodeBlock } from './markdown/CodeBlock'

interface Props {
  message: Message
  /** 流式生成中，最后一个文本片段后面挂闪烁光标 */
  streaming?: boolean
}

function AssistantMessageInner({ message, streaming }: Props) {
  const lastIndex = message.parts.length - 1

  return (
    <div className="animate-fade-up px-4 py-3">
      <div className="rounded-lg border border-line bg-raised px-4 py-3">
        {message.parts.length === 0 && !streaming && !message.error && (
          <p className="text-sm text-fg-muted">（无内容）</p>
        )}

        {message.parts.map((part, index) => {
          if (part.kind === 'text') {
            if (!part.text) return null
            const isLast = index === lastIndex
            return (
              <div key={index} className={isLast && streaming ? 'after:animate-blink after:ml-0.5 after:inline-block after:h-4 after:w-[2px] after:translate-y-0.5 after:bg-accent after:content-[""]' : undefined}>
                <MarkdownContent content={part.text} />
              </div>
            )
          }
          if (part.kind === 'thinking') {
            return (
              <ThinkingBlock
                key={`thinking-${index}`}
                text={part.text}
                /**
                 * 只有「模型正在想的这一段」才展开——也就是它是最后一个片段时。
                 *
                 * 一次运行里模型可能想几十回，每一回都留一个思考块。展开的
                 * 思考块会把自己的全文渲染进 DOM——实测一次 28 回合的会话，
                 * DOM 里同时躺着 135,608 字符的思考文本，每来一批增量都要
                 * 重排重绘一遍，页面卡成幻灯片（长任务 183ms/s，收起后 26ms/s）。
                 *
                 * 思考片段后面一旦跟了别的片段（工具卡片、正文），说明这个回合
                 * 已经过去了 → 收起；下一个回合的思考片段到达时再展开新的那个。
                 */
                streaming={streaming && index === lastIndex}
              />
            )
          }
          if (part.kind === 'approval') {
            return (
              <ApprovalCard
                key={`approval-${part.id}`}
                id={part.id}
                requests={part.requests}
                status={part.status}
              />
            )
          }
          if (part.kind === 'ask_user') {
            return (
              <AskUserCard
                key={`askuser-${part.id}`}
                id={part.id}
                request={part.request}
                status={part.status}
              />
            )
          }
          if (part.kind === 'goal_review') {
            return (
              <GoalReviewCard
                key={`goalreview-${part.id}`}
                id={part.id}
                request={part.request}
                status={part.status}
              />
            )
          }
          return (
            <ToolCallCard
              key={`tool-${part.call.id}`}
              call={part.call}
              threadId={message.thread_id}
            />
          )
        })}

        {streaming && message.parts.length === 0 && (
          <p className="flex items-center gap-2 text-sm text-fg-muted">
            <span className="size-1.5 animate-blink rounded-full bg-accent" />
            正在思考…
          </p>
        )}

        {message.error && (
          <div className="mt-2 rounded-md border border-danger/40 bg-danger/10 px-3 py-2">
            <p className="mb-1 text-[11px] font-medium text-danger">运行出错</p>
            <CodeBlock code={message.error} lang="text" className="my-0 border-0 bg-transparent p-0" />
          </div>
        )}

        {message.interrupted && (
          <p className="mt-2 flex items-center gap-1.5 text-[11px] text-fg-muted">
            <Ban className="size-3" />
            已被手动停止
          </p>
        )}
      </div>
    </div>
  )
}

/**
 * 用 memo 包一层。
 *
 * 流式生成时每来一批增量，消息列表都会重渲染。没有 memo 的话，
 * **所有历史消息**都会被重画一遍——每条里的 markdown 都要重新解析，
 * 思考块那一大段文本也要重新 diff。历史消息的 `message` 引用是不变的，
 * memo 直接跳过；pendingMessage 每批都是新对象，照样重渲染（这正是要的）。
 */
export const AssistantMessage = memo(AssistantMessageInner)
