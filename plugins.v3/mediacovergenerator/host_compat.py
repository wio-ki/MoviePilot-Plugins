"""
MoviePilot V3 宿主适配边界层。

集中封装少量尚未进入 `app.sdk` 公开门面的宿主符号以及 `app.sdk.cache` /
`NotificationContent` 安全降级适配，便于宿主演进时单点维护，也便于单测注入 mock。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.sdk.logging import logger


def get_mediaserver_chain() -> Any:
    """惰性创建宿主 MediaServerChain，隔离内部模块路径依赖。"""
    from app.chain.mediaserver import MediaServerChain

    return MediaServerChain()


def get_moviepilot_tool_base() -> type:
    """获取 V3 智能体工具基类 MoviePilotTool。"""
    from app.agent.tools.base import MoviePilotTool

    return MoviePilotTool


def build_rich_notification(
    title: str,
    summary: str,
    sections: List[Tuple[Optional[str], Optional[str]]],
) -> Optional[Any]:
    """
    构造 V3 `NotificationContent` 结构化富媒体通知对象。

    宿主或旧测试环境不支持 `NotificationContent` 时安全返回 None，由调用方自动降级纯文本。
    """
    try:
        from app.schemas.message import NotificationBlock, NotificationContent

        blocks = [NotificationBlock(title=None, text=summary)]
        for sec_title, sec_text in sections:
            if sec_title or sec_text:
                blocks.append(NotificationBlock(title=sec_title, text=sec_text))
        return NotificationContent(title=title, blocks=blocks)
    except Exception as error:
        logger.debug(f"构造结构化富媒体通知不可用，回退纯文本：{error}")
        return None


class ScopedTTLCache:
    """
    基于 V3 `app.sdk.cache.TTLCache` 的实例作用域缓存封装，不可用时自动退回线程安全内存 TTL 字典。
    """

    def __init__(self, *, maxsize: int = 128, ttl: int = 120, region: str = "mcg") -> None:
        self._ttl = max(1, int(ttl))
        self._region = region
        self._lock = threading.Lock()
        self._fallback: Dict[str, Tuple[float, Any]] = {}
        self._sdk_cache: Any = None
        try:
            from app.sdk.cache import TTLCache

            self._sdk_cache = TTLCache(region=region, maxsize=maxsize, ttl=self._ttl)
        except Exception:
            self._sdk_cache = None

    def get(self, key: str, default: Any = None) -> Any:
        if self._sdk_cache is not None:
            try:
                value = self._sdk_cache.get(key)
                return default if value is None else value
            except Exception:
                pass
        now = time.monotonic()
        with self._lock:
            entry = self._fallback.get(key)
            if not entry:
                return default
            expire_at, value = entry
            if now >= expire_at:
                self._fallback.pop(key, None)
                return default
            return value

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        effective_ttl = max(1, int(ttl if ttl is not None else self._ttl))
        if self._sdk_cache is not None:
            try:
                self._sdk_cache.set(key, value, ttl=effective_ttl)
                return
            except TypeError:
                try:
                    self._sdk_cache.set(key, value)
                    return
                except Exception:
                    pass
            except Exception:
                pass
        with self._lock:
            self._fallback[key] = (time.monotonic() + effective_ttl, value)

    def delete(self, key: str) -> None:
        if self._sdk_cache is not None:
            try:
                self._sdk_cache.delete(key)
            except Exception:
                pass
        with self._lock:
            self._fallback.pop(key, None)

    def clear(self) -> None:
        if self._sdk_cache is not None:
            try:
                self._sdk_cache.clear()
            except Exception:
                pass
        with self._lock:
            self._fallback.clear()

    def get_or_load(self, key: str, loader: Callable[[], Any], ttl: Optional[int] = None) -> Any:
        cached = self.get(key, default=None)
        if cached is not None:
            return cached
        value = loader()
        if value is not None:
            self.set(key, value, ttl=ttl)
        return value
