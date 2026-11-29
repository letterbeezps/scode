/**
 * 压缩提示条。
 *
 * **摘要本身不显示**：压缩产生的摘要只活在模型上下文里，图状态的 `messages`
 * 里没有它，前端的消息列表也从没有过摘要气泡。用户看到的「总结后的消息」
 * 是模型自己复述出来的（摘要以 HumanMessage 的形态进上下文，模型当成用户在
 * 说话去回应它）——后端把摘要改成中文并标注「系统插入」后就没有这个问题了。
 *
 * 所以这里只提示两件用户真正关心的事：
 *   - 压掉了多少条（`cutoff_index` = 被摘要换掉的消息条数）
 *   - 原文存哪了（需要细节时可以让 agent 用 read_file 读回来）
 */
import { FileText } from 'lucide-react'
import type { CompactionInfo } from '../../api/events'

interface Props {
  compaction: CompactionInfo | null
}

export function CompactionNotice({ compaction }: Props) {
  if (!compaction) return null

  return (
    <div className="flex items-center gap-2 px-4 py-2 text-xs text-fg-muted">
      <FileText className="size-3.5 shrink-0" />
      <span>
        已压缩 {compaction.cutoffIndex} 条消息
        {compaction.filePath ? (
          <>
            ，原文在 <code className="font-mono">{compaction.filePath}</code>
          </>
        ) : (
          '，但原文没有存下来'
        )}
      </span>
    </div>
  )
}
