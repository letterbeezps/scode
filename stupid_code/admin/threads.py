"""DELETE /admin/threads/{id}：转发平台的删会话，但把 204 换成 200 + JSON。

## 为什么不让前端直接调平台的 DELETE /threads/{id}

平台删会话返回 **204 No Content**。204 按定义不带 body，而 Chromium 收到
「无 body 的状态码」时会把这次请求的网络事务标成 aborted——DevTools 里显示成
一条红色的 `net::ERR_ABORTED`。

请求其实已经送达、服务端也处理成功了（会话确实被删掉），只是浏览器把
「没有 body 可交付」记成了「传输被中止」。实测（Vite 代理与直连后端都一样）：

    DELETE /threads/{id}  →  status: 204 No Content
                             outcome: failed
                             failureReason: net::ERR_ABORTED

隔离实验更直接：把浏览器导航到一个只返回 204 的最小 HTTP 服务，同样报
`net::ERR_ABORTED`；同一个服务返回 200 就正常。**跟本项目、跟代理、跟后端
都没关系**，是浏览器对 bodyless 状态码的固有标记。

功能上无害（删除确实生效），但每次删会话控制台都挂一条红字，看着像真错误。
这个端点把结果包成 200 + JSON，红字就没了。

## 为什么走回环自调用

admin 子应用就挂在平台进程里（langgraph.json 的 http.app），转发目标只能是
**本机回环**上的同一个服务：绑 0.0.0.0 时 127.0.0.1 同样连得上
（launcher.PROBE_HOST / DEFAULT_PORT 就是这个道理，容器形态下同样成立）。
"""

from __future__ import annotations

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

from stupid_code.launcher import DEFAULT_PORT, PROBE_HOST

PLATFORM_BASE_URL = f"http://{PROBE_HOST}:{DEFAULT_PORT}"
"""平台自己的回环地址。这个 admin 子应用就挂在平台进程里，所以自调用走回环。"""

DELETE_TIMEOUT_SECONDS = 10.0
"""删一个会话的转发超时。平台的删除要清 checkpoint，偶发慢一点是正常的。"""


async def delete_thread(request: Request) -> JSONResponse:
    """DELETE /admin/threads/{id} — 删一个会话，返回 200 + JSON。

    平台的 204 → 这里统一转成 200 + {"deleted": true, "thread_id": ...}，
    让浏览器不再给这条请求打 `net::ERR_ABORTED`（原因见模块 docstring）。
    """
    thread_id = request.path_params["id"]

    try:
        async with httpx.AsyncClient(
            base_url=PLATFORM_BASE_URL, timeout=DELETE_TIMEOUT_SECONDS
        ) as client:
            res = await client.delete(f"/threads/{thread_id}")
    except httpx.HTTPError as exc:
        return JSONResponse({"error": f"转发平台删除失败：{exc}"}, status_code=502)

    # 平台对不存在的会话返回 404 + {"detail": "..."}。原样透传成 404。
    if res.status_code == 404:
        return JSONResponse({"error": "会话不存在"}, status_code=404)

    if res.status_code >= 400:
        return JSONResponse(
            {"error": f"平台删除会话失败：HTTP {res.status_code}"}, status_code=502
        )

    return JSONResponse({"deleted": True, "thread_id": thread_id})
