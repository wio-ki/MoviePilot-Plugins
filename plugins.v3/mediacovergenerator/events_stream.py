"""
动态封面工坊实时 SSE 事件广播器。

用于 Web 端通过 MoviePilot Frontend SDK `events.subscribe` 实时接收任务进度、
风格切换与单库状态更新，替代高频轮询；客户端断开或插件停止时自动回收订阅队列。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, AsyncIterator, Dict, Set, Tuple

from fastapi import Request

MAX_SUBSCRIBERS = 16
HEARTBEAT_SECONDS = 15.0


class WorkshopEventBroker:
    """线程安全的插件 SSE 广播中心，支持从后台同步线程推送到异步 SSE 流。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: Set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue[Optional[str]]]] = set()
        self._seq = 0
        self._closed = False

    def publish(self, event_type: str, data: Dict[str, Any]) -> None:
        """向所有活跃 SSE 订阅者广播一条结构化事件。"""
        with self._lock:
            if self._closed or not self._subscribers:
                return
            self._seq += 1
            envelope = {"event": event_type, "payload": data}
            frame = (
                f"id: {self._seq}\n"
                f"data: {json.dumps(envelope, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )
            targets = list(self._subscribers)

        for loop, queue in targets:
            if loop.is_closed():
                self._discard(loop, queue)
                continue
            try:
                loop.call_soon_threadsafe(self._enqueue_drop_oldest, queue, frame)
            except RuntimeError:
                self._discard(loop, queue)

    @staticmethod
    def _enqueue_drop_oldest(queue: asyncio.Queue[Optional[str]], item: Optional[str]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _discard(
        self,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[Optional[str]],
    ) -> None:
        with self._lock:
            self._subscribers.discard((loop, queue))

    def close(self) -> None:
        """插件停用或重载时主动结束所有活跃 SSE 连接。"""
        with self._lock:
            self._closed = True
            targets = list(self._subscribers)
            self._subscribers.clear()
        for loop, queue in targets:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(self._enqueue_drop_oldest, queue, None)
                except RuntimeError:
                    pass

    def reset(self) -> None:
        """插件重新初始化时恢复广播能力。"""
        with self._lock:
            self._closed = False

    async def stream(
        self,
        request: Request,
        initial_event: Tuple[str, Dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        """创建单个客户端的 SSE 异步生成器，定期发送心跳并监听断开事件。"""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue(maxsize=32)

        with self._lock:
            if self._closed:
                return
            if len(self._subscribers) >= MAX_SUBSCRIBERS:
                oldest = next(iter(self._subscribers))
                self._subscribers.discard(oldest)
                if not oldest[0].is_closed():
                    try:
                        oldest[0].call_soon_threadsafe(self._enqueue_drop_oldest, oldest[1], None)
                    except RuntimeError:
                        pass
            self._subscribers.add((loop, queue))

        try:
            if initial_event is not None:
                ev_type, ev_data = initial_event
                envelope = {"event": ev_type, "payload": ev_data}
                yield f"data: {json.dumps(envelope, ensure_ascii=False, separators=(',', ':'))}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield f": heartbeat {int(time.time())}\n\n"
                    continue
                if frame is None:
                    break
                yield frame
        finally:
            self._discard(loop, queue)
