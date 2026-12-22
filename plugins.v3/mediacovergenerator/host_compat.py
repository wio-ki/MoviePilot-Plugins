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


def supports_rich_plugin_notice() -> bool:
    """按官方 FAQ #23 检测当前宿主是否支持 V3.3.6+ 插件通知模板与结构化通知。"""
    try:
        from app.sdk.notification import ContentType

        return hasattr(ContentType, "PluginMessage")
    except Exception:
        return False


def build_rich_notification(
    title: str,
    summary: str,
    sections: List[Tuple[Optional[str], Optional[str]]],
    *,
    fields: Optional[List[Tuple[Any, ...]]] = None,
    footer: Optional[str] = None,
    collapsed_details: bool = False,
) -> Optional[Any]:
    """
    构造 V3 `NotificationContent` 结构化富媒体通知对象（优先走稳定 `app.sdk.notification`）。

    支持两列关键指标（`NotificationField`，兼容 2/3 元组）、分段/折叠明细（`NotificationBlock`）与页脚；
    宿主或旧测试环境不支持时安全返回 None，由调用方自动降级纯文本。
    """
    try:
        try:
            from app.sdk.notification import NotificationBlock, NotificationContent, NotificationField
        except ImportError:
            from app.schemas.message import NotificationBlock, NotificationContent
            NotificationField = None  # type: ignore[assignment]

        blocks = [NotificationBlock(title=None, text=summary)]
        for idx, (sec_title, sec_text) in enumerate(sections):
            if sec_title or sec_text:
                kwargs: Dict[str, Any] = {"title": sec_title, "text": sec_text}
                if collapsed_details and sec_text:
                    kwargs["collapsed"] = True
                try:
                    blocks.append(NotificationBlock(**kwargs))
                except TypeError:
                    blocks.append(NotificationBlock(title=sec_title, text=sec_text))

        content_kwargs: Dict[str, Any] = {"title": title, "blocks": blocks}
        if fields and NotificationField is not None:
            field_objs = []
            for item in fields:
                if not isinstance(item, (tuple, list)) or len(item) < 2:
                    continue
                label, value = item[0], item[1]
                full_width = bool(item[2]) if len(item) >= 3 else False
                if label and value:
                    try:
                        field_objs.append(NotificationField(label=str(label), value=str(value), full_width=full_width))
                    except TypeError:
                        field_objs.append(NotificationField(label=str(label), value=str(value)))
            if field_objs:
                content_kwargs["fields"] = field_objs
        if footer:
            content_kwargs["footer"] = str(footer)

        try:
            return NotificationContent(**content_kwargs)
        except TypeError:
            return NotificationContent(title=title, blocks=blocks)
    except Exception as error:
        logger.debug(f"构造结构化富媒体通知不可用，回退纯文本：{error}")
        return None


def build_plugin_notification_types(plugin_name: str = "动态封面工坊") -> Optional[List[Any]]:
    """
    声明 V3.3+ 插件通知类型与预览样本（`app.sdk.notification.PluginNotificationType`）。

    供 MoviePilot「设定 → 通知 → 通知模板」页面展示类型说明、可用模板变量与试发预览；
    只返回静态固定声明，不访问外部服务或运行数据。旧版本宿主无此接口时返回 None。
    """
    try:
        from app.sdk.notification import (
            NotificationBlock,
            NotificationContent,
            NotificationField,
            PluginNotificationSample,
            PluginNotificationType,
        )
    except Exception:
        return None

    try:
        done_content = NotificationContent(
            title=plugin_name,
            fields=[
                NotificationField(label="成功更新", value="8 个"),
                NotificationField(label="默认风格", value="13 焦距 · 动态"),
            ],
            blocks=[
                NotificationBlock(title=None, text="封面更新结束：成功 8 个，失败 0 个"),
                NotificationBlock(title="媒体库明细", text=None),
                NotificationBlock(title="✅ 电影", text="已更新"),
                NotificationBlock(title="✅ 日番", text="已更新"),
            ],
            footer="动态封面工坊 · 自动更新",
        )
        fail_content = NotificationContent(
            title=plugin_name,
            fields=[
                NotificationField(label="成功更新", value="7 个"),
                NotificationField(label="失败数量", value="1 个"),
            ],
            blocks=[
                NotificationBlock(title=None, text="封面更新结束：成功 7 个，失败 1 个"),
                NotificationBlock(title="❌ 纪录片", text="媒体库为空，暂未扫描到任何媒体条目"),
            ],
            footer="动态封面工坊 · 异常提醒",
        )
        return [
            PluginNotificationType(
                type="cover_batch_done",
                name="封面更新完成",
                description="手动、定时或入库触发封面更新且全部成功时发送",
                sample=PluginNotificationSample(
                    title=plugin_name,
                    text="封面更新结束：成功 8 个，失败 0 个",
                    content=done_content,
                    variables={
                        "summary": "封面更新结束：成功 8 个，失败 0 个",
                        "uploaded": 8,
                        "failed": 0,
                        "local": 0,
                        "skipped": 0,
                        "style": "13 焦距 · 动态",
                        "failed_libraries": "",
                    },
                ),
            ),
            PluginNotificationType(
                type="cover_failed",
                name="封面更新异常",
                description="封面批量更新中存在失败媒体库时发送，附带逐库失败原因",
                sample=PluginNotificationSample(
                    title=plugin_name,
                    text="封面更新结束：成功 7 个，失败 1 个\n❌ 纪录片：媒体库为空，暂未扫描到任何媒体条目",
                    content=fail_content,
                    variables={
                        "summary": "封面更新结束：成功 7 个，失败 1 个",
                        "uploaded": 7,
                        "failed": 1,
                        "local": 0,
                        "skipped": 0,
                        "style": "13 焦距 · 动态",
                        "failed_libraries": "纪录片（媒体库为空，暂未扫描到任何媒体条目）",
                    },
                ),
            ),
        ]
    except Exception as error:
        logger.debug(f"构造插件通知类型声明失败：{error}")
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
