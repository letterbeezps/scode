/**
 * `/` 重定向：有历史会话就落到最近的一个，否则开新会话（设计文档 9）。
 */
import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { Loader2, TriangleAlert } from 'lucide-react'
import { useConversationStore } from '../store/conversationStore'

export function RootRedirect() {
  const navigate = useNavigate()
  const threads = useConversationStore((s) => s.threads)
  const error = useConversationStore((s) => s.error)
  const loadThreads = useConversationStore((s) => s.loadThreads)
  const createThread = useConversationStore((s) => s.createThread)
  const clearError = useConversationStore((s) => s.clearError)
  const redirected = useRef(false)

  useEffect(() => {
    // 先清掉上一轮留下的错误：下面展示的 error 必须来自这一次加载，
    // 否则别的页面报过的错会被当成"这次列表没加载出来"。
    clearError()
    void loadThreads()
  }, [loadThreads, clearError])

  useEffect(() => {
    // threads === null：列表还没到齐（或者加载失败了），还不能决定去向。
    //
    // 闸门直接用数据本身的状态，不猜"loading 是不是代表数据到了"——
    // 这两件事的时机本来就不对等，猜错就会在列表回来之前误判成
    // "没有历史会话"，新建一个空会话把真正的历史晾在一边。
    if (threads === null || redirected.current) return
    redirected.current = true

    const latest = threads[0]
    if (latest) {
      navigate(`/chat/${latest.thread_id}`, { replace: true })
      return
    }
    void createThread().then((id) => {
      navigate(id ? `/chat/${id}` : '/chat', { replace: true })
    })
  }, [threads, navigate, createThread])

  return (
    <div className="flex h-full items-center justify-center gap-2 text-sm text-fg-muted">
      {error ? (
        <>
          <TriangleAlert className="size-4 shrink-0 text-danger" />
          加载会话列表失败：{error}
        </>
      ) : (
        <>
          <Loader2 className="size-4 animate-spin-slow" />
          正在打开…
        </>
      )}
    </div>
  )
}
