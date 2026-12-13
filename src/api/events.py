"""有界 SSE 广播，每条连接独立消费，不阻塞评价任务。"""

import asyncio
import json
from collections import deque
from collections.abc import AsyncIterator

from fastapi.sse import format_sse_event

from src.api.schemas import JobStatusResponse


class EventStream:
    """在途时保留最近的进度事件，终态只保留 done。"""

    def __init__(self) -> None:
        self._recent: deque[bytes] = deque(maxlen=256)
        self._subscribers: set[asyncio.Queue[bytes]] = set()
        self._done: bytes | None = None

    def publish(self, event: str, data: dict[str, object]) -> None:
        """在服务事件循环内广播一个进度事件。"""
        if self._done is not None:
            return
        frame = format_sse_event(event=event, data_str=json.dumps(data, ensure_ascii=False))
        if event == "done":
            self._recent.clear()
            self._done = frame
        else:
            self._recent.append(frame)
        for queue in self._subscribers:
            if queue.full():
                # 慢连接保留最近的事件，完整进度始终可通过轮询恢复。
                queue.get_nowait()
            queue.put_nowait(frame)

    def finish(self, state: JobStatusResponse) -> None:
        """发布最终汇总或错误，结束所有订阅。"""
        data: dict[str, object] = {"request_id": state.request_id, "status": state.status}
        if state.result is not None:
            data["summary"] = state.result.summary.model_dump()
        elif state.error is not None:
            data["error"] = state.error.model_dump()
        self.publish("done", data)

    async def subscribe(self) -> AsyncIterator[bytes]:
        """断开连接时只释放当前订阅。"""
        if self._done is not None:
            yield self._done
            return
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        self._subscribers.add(queue)
        recent = list(self._recent)
        try:
            for frame in recent:
                yield frame
            while True:
                try:
                    async with asyncio.timeout(15):
                        frame = await queue.get()
                except TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                yield frame
                if frame.startswith(b"event: done\n"):
                    return
        finally:
            self._subscribers.discard(queue)
