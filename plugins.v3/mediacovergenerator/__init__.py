"""
动态封面工坊（MediaCoverGenerator）MoviePilot V3 主插件入口。

采用领域分层薄主类设计：
- 本文件仅负责生命周期（init_plugin / stop_service / close）、V3 扩展点声明、事件路由与状态投影；
- 配置读写与方案导入导出委托 `config_store.py`；
- 后台任务、并发预览与实时 WYSIWYG 渲染委托 `orchestrator.py`；
- 智能体业务委托 `agent_service.py`；
- 强类型 OpenAPI 路由表委托 `api_routes.py`。
"""

from __future__ import annotations

import base64
import datetime
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from apscheduler.triggers.cron import CronTrigger
from fastapi import Body, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse

from app import schemas
from app.schemas.types import EventType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.config import settings as sdk_settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.media import MediaInfo
from app.sdk.network import RequestUtils
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper

from app.plugins.mediacovergenerator.agent_service import AgentBusinessService
from app.plugins.mediacovergenerator.agent_tools import build_agent_tools
from app.plugins.mediacovergenerator.api_routes import build_api_routes
from app.plugins.mediacovergenerator.config_store import (
    apply_config_to_plugin,
    clamp_value,
    export_preset_bundle,
    get_cover_style_parts,
    import_preset_bundle,
    resolve_cover_style_ui,
    sanitize_library_override,
    sanitize_rotate_styles,
    serialize_plugin_config,
)
from app.plugins.mediacovergenerator.constants import (
    ALL_STYLES,
    ANIMATED_STYLES,
    DEFAULT_ANIMATION_FORMAT,
    DEFAULT_ANIMATION_RESOLUTION,
    DEFAULT_MAX_CACHE_MB,
    EXAMPLE_BASE_URL,
    EXAMPLE_NAME_PATTERN,
    LIBRARY_CACHE_SECONDS,
    ONCE_JOB_MONITOR,
    ONCE_JOB_UPDATE,
    PLUGIN_VERSION,
    STYLE_COUNT,
    TITLE_EXAMPLE,
    VALID_SORT_OVERRIDES,
    default_form_model,
)
from app.plugins.mediacovergenerator.events_stream import WorkshopEventBroker
from app.plugins.mediacovergenerator.host_compat import (
    ScopedTTLCache,
    build_plugin_notification_types,
    get_mediaserver_chain,
)
from app.plugins.mediacovergenerator.models import (
    ActionResultData,
    ApplyThemePackRequest,
    AgentPetStateData,
    AssignStylesRequest,
    BrowseFsData,
    BrowseFsEntry,
    BrowseFsRootItem,
    ConfirmActionRequest,
    FileActionRequest,
    FormLibrariesData,
    FormMetaData,
    GenerateRequest,
    LibraryItemsData,
    LibraryKeyRequest,
    LibraryMediaItem,
    LibraryOverrideRequest,
    LivePreviewRequest,
    LivePreviewResultData,
    PresetExportData,
    PresetImportRequest,
    QuickSetupRequest,
    RotateStylesRequest,
    SelectStyleRequest,
    SetCoverStyleRequest,
    SetStyleVariantRequest,
    StateData,
    TaskStateData,
    UploadResultData,
)
from app.plugins.mediacovergenerator.orchestrator import CoverOrchestrator
from app.plugins.mediacovergenerator.security import (
    ALLOWED_FONT_EXTENSIONS,
    ALLOWED_IMAGE_EXTENSIONS,
    allowed_local_font_roots,
)
from app.plugins.mediacovergenerator.services.ai_curator import AIAestheticCurator
from app.plugins.mediacovergenerator.services.fonts import AUTO_FONT, FontService, download_strategies
from app.plugins.mediacovergenerator.services.media_source import (
    LIVE_TV_TYPE,
    SERVER_TYPE_NAMES,
    SUPPORTED_SERVER_TYPES,
    fetch_item_thumb_bytes,
    get_all_libraries,
    search_library_items,
    get_server_adapter,
    set_library_image,
    title_config_from_libraries,
)
from app.plugins.mediacovergenerator.services.storage import (
    COVER_NAME_PATTERN,
    HISTORY_PAGE_SIZE,
    CoverStorageService,
)
from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, style_info
from app.plugins.mediacovergenerator.ui_presets import (
    TYPOGRAPHY_PRESETS,
    get_theme_pack,
    resolve_theme_pack_style_index,
    theme_packs_payload,
)
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig
from app.plugins.mediacovergenerator.widgets import (
    PRIMARY_WIDGET_KEY,
    build_native_dashboard_elements,
    build_widget_meta,
    build_widget_snapshot,
)


@lru_cache(maxsize=4)
def _kada_data_url(image_path: str, size: int) -> Optional[str]:
    """将内置宠物头像缩略编码为 data URL，供 Web 与三端 App 形象选择器无鉴权直出显示。"""
    source_path = Path(image_path)
    if not source_path.is_file():
        return None
    try:
        from PIL import Image

        with Image.open(source_path) as source:
            img = source.convert("RGBA")
        img.thumbnail((size, size), Image.Resampling.LANCZOS)
        buf = BytesIO()
        try:
            img.save(buf, format="WEBP", quality=88, method=6)
            return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            buf = BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as error:
        logger.warning(f"编码咔嗒宠物头像 data URL 失败：{error}")
        try:
            return "data:image/png;base64," + base64.b64encode(source_path.read_bytes()).decode("ascii")
        except OSError:
            return None


class MediaCoverGenerator(_PluginBase):
    """动态封面工坊 MoviePilot V3 插件主类。"""

    plugin_name = "动态封面工坊"
    plugin_desc = "自带智能助手「咔嗒」可 AI 一键全权操作；16 款 GIF/WebP 动态封面风格，支持 Emby/Jellyfin/极影视"
    plugin_icon = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/icons/kada-director-v2.8.1.png"
    plugin_version = PLUGIN_VERSION
    plugin_author = "Kioo"
    author_url = "https://github.com/wio-ki"
    plugin_config_prefix = "mediacovergenerator_"
    plugin_order = 2
    auth_level = 1

    # 默认属性声明
    mschain: Any = None
    mediaserver_helper: Optional[MediaServerHelper] = None
    _enabled = False
    _update_now = False
    _transfer_monitor = True
    _notify = False
    _cron: Optional[str] = ""
    _delay = 60
    _rotate_style = False
    _rotate_styles: List[int] = []
    _servers: Optional[Dict[str, Any]] = None
    _selected_servers: List[str] = []
    _all_libraries: List[Dict[str, str]] = []
    _include_libraries: List[str] = []
    _sort_by = "Random"
    _ai_aesthetic = False
    _monitor_sort = ""
    _covers_output = ""
    _covers_input = ""
    _preview_mode = False
    _zh_font_path = ""
    _en_font_path = ""
    _title_config = ""
    _cover_style = "animated_1"
    _cover_style_base = "static_1"
    _cover_style_variant = "animated"
    _library_styles: Dict[str, str] = {}
    _library_overrides: Dict[str, Dict[str, Any]] = {}
    _covers_path: Any = ""
    _zh_font_size = None
    _en_font_size = None
    _blur_size = 50
    _color_ratio = 0.8
    _use_primary: Any = "auto"
    _zh_font_custom = ""
    _en_font_custom = ""
    _zh_font_preset = AUTO_FONT
    _en_font_preset = AUTO_FONT
    _zh_font_offset = None
    _title_spacing = None
    _en_line_spacing = None
    _zh_letter_spacing = None
    _en_letter_spacing = None
    _title_scale = 1.0
    _resolution = "720p"
    _resolution_config: Optional[ResolutionConfig] = None
    _animation_duration = 12
    _animation_fps = 15
    _animation_resolution = DEFAULT_ANIMATION_RESOLUTION
    _animation_format = DEFAULT_ANIMATION_FORMAT
    _animation_reduce_colors = "medium"
    _animation_image_count = 6
    _save_recent_covers = True
    _zspace_scheduled_local = False
    _covers_history_limit_per_library = 10
    _covers_page_history_limit = 50
    _max_cache_mb = DEFAULT_MAX_CACHE_MB
    _bg_color_mode = "auto"
    _custom_bg_color = ""
    _title_config_error = ""
    _failure_reason = ""

    def __init__(self) -> None:
        super().__init__()
        self._event = threading.Event()
        self._update_lock = threading.Lock()
        self._generation_lock = threading.Lock()
        self._current_updating_items: set = set()
        self._run_style: Optional[str] = None
        self._pending_history: List[Any] = []
        self._preview_stocked = False
        self._task: Dict[str, Any] = {"running": False}
        self._once_pending_task: Optional[Dict[str, Any]] = None
        self._monitor_lock = threading.Lock()
        self._monitor_pending: Dict[str, Any] = {}
        self._monitor_batch_updated: set = set()
        self._example_lock = threading.Lock()
        self._example_downloads: set = set()
        self._example_failures: Dict[str, float] = {}
        self._server_retry_at = 0.0
        self._broker = WorkshopEventBroker()
        self._plugin_dir = Path(__file__).parent
        self._fonts: Optional[FontService] = None
        self._storage: Optional[CoverStorageService] = None
        self._library_cache = ScopedTTLCache(maxsize=64, ttl=LIBRARY_CACHE_SECONDS, region="mcg_libraries")
        self._assessment_cache = ScopedTTLCache(maxsize=512, ttl=86400, region="mcg_assess")
        self._orchestrator = CoverOrchestrator(self)
        self._agent_service = AgentBusinessService(self)

    # ------------------------------------------------------------------
    # 实例标识与 V3 生命周期
    # ------------------------------------------------------------------

    def _instance_id(self) -> str:
        """返回当前运行实例 ID（兼容 V3 虚拟分身）。"""
        return str(getattr(self, "plugin_id", None) or self.__class__.__name__)

    def _api_prefix(self) -> str:
        return f"plugin/{self._instance_id()}"

    def _source_plugin_slug(self) -> str:
        source = getattr(self, "plugin_source_id", None) or self.__class__.__name__
        return str(source).lower()

    def init_plugin(self, config: Optional[dict] = None) -> None:
        """读取并校验配置，初始化领域服务；支持重复调用且无后台线程残留。"""
        self.stop_service()
        self._broker.reset()
        self.mschain = get_mediaserver_chain()
        self.mediaserver_helper = MediaServerHelper()
        self._servers = {}
        self._all_libraries = []
        self._library_cache = ScopedTTLCache(
            maxsize=64, ttl=LIBRARY_CACHE_SECONDS, region=f"mcg_lib_{self._instance_id()}"
        )
        self._assessment_cache = ScopedTTLCache(
            maxsize=512, ttl=86400, region=f"mcg_assess_{self._instance_id()}"
        )
        self._server_retry_at = 0.0
        self._monitor_sort = ""
        if not self._update_lock.locked():
            self._current_updating_items.clear()
            self._event.clear()
            self._once_pending_task = None
            if self._task.get("running"):
                self._task = {"running": False}

        data_path = self.get_data_path()
        (data_path / "input").mkdir(parents=True, exist_ok=True)
        self._covers_path = data_path / "input"
        self._fonts = FontService(data_path, self._plugin_dir)
        self._storage = CoverStorageService(data_path, self._plugin_dir)
        # 启动时自动回收与内置 examples/ 重复的示例图冗余缓存
        self._storage.deduplicate_examples_cache()

        self._library_styles = self._load_library_styles()
        self._library_overrides = self._load_library_overrides()
        self._rotate_styles = []
        dirty = apply_config_to_plugin(self, config)

        if self._selected_servers:
            try:
                self._servers = self.mediaserver_helper.get_services(name_filters=self._selected_servers) or {}
            except Exception as error:
                logger.warning(f"读取已选媒体服务器失败：{error}")
                self._servers = {}
            refreshed: List[Dict[str, str]] = []
            for server, service in self._servers.items():
                try:
                    if not service.instance.is_inactive():
                        libs = get_all_libraries(server, service)
                        refreshed.extend(libs)
                        if libs:
                            self._library_cache.set(server, libs)
                except Exception as error:
                    logger.warning(f"初始化媒体服务器 {server} 媒体库失败: {error}")
            if refreshed:
                self._all_libraries = refreshed
                dirty = True

        trigger_once = bool(self._update_now)
        if trigger_once:
            self._update_now = False
            dirty = True

        if dirty or config is not None:
            self._update_config()

        if trigger_once:
            self._trigger_once_update_after_init()

    def _trigger_once_update_after_init(self) -> None:
        """保存配置勾选「保存后立即更新一次」后，排入宿主一次性任务或回退线程。"""
        if not self._enabled:
            logger.warning("已勾选「保存后立即更新一次」，但插件未启用，已跳过本次立即更新")
            return
        if not self._selected_servers:
            logger.warning("已勾选「保存后立即更新一次」，但未选择媒体服务器，已跳过本次立即更新")
            return
        if self._orchestrator.is_running():
            logger.warning("已勾选「保存后立即更新一次」，但当前已有封面更新任务正在执行，已跳过本次重复触发")
            return
        self._event.clear()
        pending_task: Dict[str, Any] = {"running": True, "total": 0, "done": 0, "current": ""}
        self._once_pending_task = pending_task
        self._task = pending_task
        self._publish_event("task_state")
        if not self._schedule_once_job(
            ONCE_JOB_UPDATE,
            self._run_once_update,
            "动态封面工坊立即更新",
            delay_seconds=1.5,
        ):
            threading.Thread(
                target=self._run_once_update,
                name=f"{self._instance_id()}-Once",
                daemon=True,
            ).start()

    def _run_once_update(self) -> str:
        """作为插件本体绑定方法供宿主一次性调度器回调，避免服务重建时被误判为旧实例任务。"""
        pending_task = self._once_pending_task
        self._once_pending_task = None
        if self._event.is_set():
            self._event.clear()
            if pending_task is not None and self._task is pending_task:
                self._task = {"running": False}
                self._publish_event("task_state")
            logger.info("已取消待执行的保存后立即更新任务")
            return "已取消保存后立即更新"
        try:
            logger.info("开始执行「保存后立即更新一次」封面更新任务")
            return self._orchestrator.update_all_libraries()
        finally:
            if pending_task is not None and self._task is pending_task:
                self._task = {"running": False}
                self._publish_event("task_state")

    def _run_monitor_flush(self) -> None:
        """作为插件本体绑定方法供宿主入库防抖一次性任务回调，避免服务重建时被误判为旧实例任务。"""
        self._orchestrator.flush_monitor()

    def stop_service(self) -> None:
        """停止后台任务、取消宿主一次性调度任务并释放 SSE 连接。"""
        try:
            if self._update_lock.locked():
                self._event.set()
            else:
                self._once_pending_task = None
                if self._task.get("running"):
                    self._task = {"running": False}
            with self._monitor_lock:
                self._monitor_pending.clear()
            for job_id in (ONCE_JOB_UPDATE, ONCE_JOB_MONITOR):
                try:
                    scheduler_sdk.remove_plugin_once_job(self._instance_id(), job_id)
                except Exception:
                    pass
            self._broker.close()
        except Exception as error:
            logger.error(f"停止动态封面工坊服务失败: {error}")

    def close(self) -> None:
        """实现 V3 `_PluginBase.close()` 钩子，卸载或重载时释放全部缓存与连接。"""
        self.stop_service()
        try:
            self._library_cache.clear()
            self._assessment_cache.clear()
        except Exception:
            pass

    def _schedule_once_job(self, job_id: str, func, name: str, delay_seconds: float) -> bool:
        """委托宿主调度器注册一次性/防抖任务，同一 job_id 重复触发自动合并覆盖。"""
        try:
            return bool(
                scheduler_sdk.add_plugin_once_job(
                    self._instance_id(),
                    job_id,
                    func,
                    name,
                    delay_seconds=max(0.5, float(delay_seconds)),
                )
            )
        except Exception as error:
            logger.debug(f"注册宿主一次性任务失败 ({job_id}): {error}")
            return False

    # ------------------------------------------------------------------
    # V3 扩展点声明（纯 Vue 联邦，零 V2 兼容残余）
    # ------------------------------------------------------------------

    def get_state(self) -> bool:
        return bool(self._enabled)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/update_covers",
                "event": EventType.PluginAction,
                "desc": "立即更新媒体库封面",
                "category": "封面工坊",
                "data": {"action": "update_covers"},
            },
            {
                "cmd": "/cover_menu",
                "event": EventType.PluginAction,
                "desc": "打开动态封面工坊交互菜单",
                "category": "封面工坊",
                "data": {"action": "cover_menu"},
            },
        ]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
        return None, default_form_model()

    def get_page(self) -> Optional[List[dict]]:
        return None

    def get_agent_pets(self) -> List[Dict[str, Any]]:
        image = self._plugin_dir / "dist" / "assets" / "kada-avatar.png"
        if not image.is_file():
            image = self._plugin_dir / "src" / "assets" / "kada-avatar.png"
        if not image.is_file():
            return []
        preview_url = _kada_data_url(str(image), 256) or "kada-avatar.png"
        avatar_url = _kada_data_url(str(image), 128) or preview_url
        return [
            {
                "key": "kada",
                "name": "咔嗒",
                "description": "会走路的场记板，可拖拽互动、喂爆米花，也能通过智能助手直接帮你换风格、调配置、拍封面。",
                "mode": "stage",
                "bubbles": "host",
                "component": "AgentPet",
                "api_version": 1,
                "preview": preview_url,
                "avatar": avatar_url,
            }
        ]

    def get_agent_tools(self) -> List[type]:
        if not self._enabled:
            return []
        try:
            return build_agent_tools(self._instance_id())
        except Exception as error:
            logger.debug(f"注册动态封面工坊智能体工具失败：{error}")
            return []

    def get_service(self) -> List[Dict[str, Any]]:
        instance_id = self._instance_id()
        services: List[Dict[str, Any]] = []
        if self._enabled and self._cron:
            try:
                trigger = CronTrigger.from_crontab(self._cron)
            except (TypeError, ValueError) as error:
                logger.error(f"定时更新封面 Cron 配置无效: {error}")
            else:
                services.append({
                    "id": f"{instance_id}.ScheduledUpdate",
                    "name": "媒体库封面定时更新",
                    "trigger": trigger,
                    "func": self._scheduled_update,
                    "kwargs": {},
                })
        return services

    def get_dashboard_meta(self) -> Optional[List[Dict[str, str]]]:
        return [{"key": PRIMARY_WIDGET_KEY, "name": "动态封面工坊"}]

    def get_dashboard(
        self, key: str = PRIMARY_WIDGET_KEY, **kwargs
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], Optional[List[dict]]]]:
        if key not in ("", PRIMARY_WIDGET_KEY, "kada"):
            return None
        elements = build_native_dashboard_elements(self)
        return (
            {"cols": 12, "md": 6, "lg": 4},
            {"refresh": 20, "border": True, "title": "动态封面工坊", "subtitle": "媒体库动态封面"},
            elements,
        )

    def get_widgets(self) -> List[Dict[str, Any]]:
        return build_widget_meta(self)

    def get_widget_data(self, key: str = PRIMARY_WIDGET_KEY, **kwargs: Any) -> Optional[Dict[str, Any]]:
        return build_widget_snapshot(self, key)

    def get_notification_types(self) -> Optional[List[Any]]:
        """声明 V3.3+ 结构化通知类型与模板预览样本（不依赖插件启用态或外部连接）。"""
        return build_plugin_notification_types(self.plugin_name)

    def get_widget_context(self) -> Dict[str, Any]:
        variant, index = self._get_cover_style_parts(self._cover_style)
        task = self._snapshot_task()
        last_time, last_message = self._run_summary()
        status_map = self.get_data("library_status") or {}
        if not isinstance(status_map, dict):
            status_map = {}

        recent_libs: List[Dict[str, Any]] = []
        own_count = 0
        locked_count = 0
        for item in self._all_libraries or []:
            key = item.get("value") or ""
            if self._library_styles.get(key):
                own_count += 1
            ov = self._library_overrides.get(key) or {}
            if ov.get("locked"):
                locked_count += 1
            st = status_map.get(key) or {}
            outcome = st.get("outcome") or ("uploaded" if st.get("ok") else ("failed" if st else ""))
            badge = (
                "已锁定"
                if ov.get("locked")
                else {"uploaded": "已更新", "failed": "失败", "local": "本地", "skipped": "跳过"}.get(outcome, "待命")
            )
            tone = (
                "warning"
                if ov.get("locked")
                else {"uploaded": "success", "failed": "danger", "local": "accent"}.get(outcome, "secondary")
            )
            recent_libs.append({
                "name": item.get("library") or item.get("name") or "",
                "style": st.get("style") or "",
                "badge": badge,
                "tone": tone,
            })

        return {
            "enabled": bool(self._enabled),
            "style_index": index,
            "style_variant": variant,
            "source_slug": self._source_plugin_slug(),
            "plugin_version": self.plugin_version,
            "running": bool(task.get("running")),
            "done": int(task.get("done") or 0),
            "total": int(task.get("total") or 0),
            "current_library": str(task.get("library") or ""),
            "last_time": last_time,
            "last_message": last_message,
            "total_libs": len(self._all_libraries or []),
            "own_count": own_count,
            "locked_count": locked_count,
            "recent_libs": recent_libs,
        }

    def get_api(self) -> List[Dict[str, Any]]:
        return build_api_routes(self)

    # ------------------------------------------------------------------
    # URL 与内部状态辅助
    # ------------------------------------------------------------------

    def _static_example_base(self) -> str:
        return f"/api/v1/plugin/file/{self._source_plugin_slug()}/examples/"

    def _asset_base(self) -> str:
        return f"/api/v1/{self._api_prefix()}/example?v={quote(str(self.plugin_version), safe='')}&name="

    def _thumb_url(self, cover: Dict[str, Any], width: int) -> str:
        return f"/api/v1/{self._api_prefix()}/thumb?file={quote(cover['name'], safe='')}&w={width}&v={int(cover['mtime_ts'])}"

    def _cover_raw_url(self, cover: Dict[str, Any]) -> str:
        return f"/api/v1/{self._api_prefix()}/cover_raw?file={quote(cover['name'], safe='')}&v={int(cover['mtime_ts'])}"

    def _publish_event(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
        self._broker.publish(event_type, payload or self._task_state_dict())

    def _get_cover_style_parts(self, style: Optional[str] = None) -> Tuple[str, int]:
        return get_cover_style_parts(style, self._cover_style)

    def _load_library_styles(self) -> Dict[str, str]:
        stored = self.get_data("library_styles")
        if not isinstance(stored, dict):
            return {}
        return {str(key): style for key, style in stored.items() if style in ALL_STYLES}

    def _load_library_overrides(self) -> Dict[str, Dict[str, Any]]:
        stored = self.get_data("library_overrides")
        if not isinstance(stored, dict):
            return {}
        clean: Dict[str, Dict[str, Any]] = {}
        for key, item in stored.items():
            if not isinstance(item, dict):
                continue
            entry = sanitize_library_override(item)
            if any(entry.values()):
                clean[str(key)] = entry
        return clean

    def _get_library_override(self, key: str) -> Dict[str, Any]:
        return sanitize_library_override(self._library_overrides.get(key) or {})

    def _save_library_override(self, key: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        entry = sanitize_library_override(payload)
        updated = dict(self._library_overrides)
        if any(entry.values()):
            updated[key] = entry
        else:
            updated.pop(key, None)
        self._library_overrides = updated
        self.save_data("library_overrides", self._library_overrides)
        return entry

    def _library_style(self, key: str) -> str:
        return self._library_styles.get(key) or self._cover_style

    def _set_library_style(self, key: str, style: Optional[str]) -> None:
        if style:
            self._library_styles[key] = style
        else:
            self._library_styles.pop(key, None)
        self.save_data("library_styles", self._library_styles)

    def _current_style(self) -> str:
        return self._run_style or self._cover_style

    def _current_index(self) -> int:
        return self._get_cover_style_parts(self._current_style())[1]

    def _style_item_count(self) -> int:
        slots = style_info(self._current_index()).slots
        if self._current_style() in ANIMATED_STYLES:
            return max(slots, int(self._animation_image_count))
        return slots

    def _get_required_items(self) -> int:
        if self._preview_mode:
            return max(max(entry.slots for entry in STYLE_CATALOG), int(self._animation_image_count))
        return self._style_item_count()

    def _reset_typography(self) -> bool:
        self._zh_font_preset = AUTO_FONT
        self._en_font_preset = AUTO_FONT
        self._zh_font_size = self._en_font_size = None
        self._zh_font_offset = self._title_spacing = self._en_line_spacing = None
        self._zh_letter_spacing = self._en_letter_spacing = None
        self._title_scale = 1.0
        return True

    def _update_config(self) -> None:
        self.update_config(serialize_plugin_config(self))

    def _apply_style(self, target_style: str) -> None:
        self._cover_style = target_style
        self._cover_style_base, self._cover_style_variant = resolve_cover_style_ui(target_style)
        self._update_config()

    def _save_target_style(self, library: str, style: str) -> None:
        if library:
            self._set_library_style(library, style)
        else:
            self._apply_style(style)
        self._publish_event("state_changed", {"reason": "style", "library": library, "style": style})

    def _snapshot_task(self) -> Dict[str, Any]:
        task = dict(self._task)
        if self._update_lock.locked():
            task["running"] = True
        current_raw = str(task.get("current") or "")
        task["library"] = current_raw.split("：", 1)[-1].replace("（入库更新）", "").strip()
        return task

    def _run_summary(self) -> Tuple[str, str]:
        last_run = self.get_data("last_run") or {}
        if not isinstance(last_run, dict) or not last_run.get("time"):
            return "", ""
        return str(last_run.get("time")), str(last_run.get("message") or "")

    def _task_state_dict(self) -> Dict[str, Any]:
        task = self._snapshot_task()
        last_time, last_message = self._run_summary()
        status_map = self.get_data("library_status") or {}
        if not isinstance(status_map, dict):
            status_map = {}
        return {
            "running": bool(task.get("running")),
            "done": int(task.get("done") or 0),
            "total": int(task.get("total") or 0),
            "current": str(task.get("current") or ""),
            "library": str(task.get("library") or ""),
            "last_run_text": last_time,
            "last_result": last_message,
            "library_status": status_map,
        }

    def health_check(self) -> bool:
        try:
            if not self._resolution_config:
                self._resolution_config = ResolutionConfig(self._resolution)
            return True
        except Exception as error:
            logger.error(f"健康检查失败: {error}")
            return False

    # ------------------------------------------------------------------
    # 媒体服务器发现与缓存
    # ------------------------------------------------------------------

    def _server_configs(self) -> List[Any]:
        try:
            return [c for c in self.mediaserver_helper.get_configs().values() if c.type in SUPPORTED_SERVER_TYPES]
        except Exception as error:
            logger.warning(f"读取媒体服务器配置失败: {error}")
            return []

    def _refresh_missing_servers(self) -> None:
        now = time.monotonic()
        if self._servers or not self._selected_servers or now < self._server_retry_at:
            return
        self._server_retry_at = now + 15
        try:
            self._servers = self.mediaserver_helper.get_services(name_filters=self._selected_servers) or {}
        except Exception as error:
            logger.warning(f"重新读取已选媒体服务器失败：{error}")

    def _server_hint(self) -> str:
        if self._server_configs():
            return ""
        try:
            configs = list(self.mediaserver_helper.get_configs(include_disabled=True).values())
        except Exception:
            configs = list(self.mediaserver_helper.get_configs().values())
        if not configs:
            return "MoviePilot 里还没有配置媒体服务器，请先在「设定 → 媒体服务器」中添加"
        disabled = [c.name for c in configs if c.type in SUPPORTED_SERVER_TYPES and getattr(c, "enabled", True) is False]
        if disabled:
            return f"媒体服务器 {'、'.join(disabled)} 在 MoviePilot 中未启用"
        labels = [(c.name, SERVER_TYPE_NAMES.get(c.type, c.type)) for c in configs]
        others = "、".join(n if n == l else f"{n}（{l}）" for n, l in labels)
        return f"本插件支持 Emby、Jellyfin 和极影视，当前配置的 {others} 暂不受支持"

    def _libraries_for_form(self, servers: Optional[List[str]] = None) -> List[Dict[str, str]]:
        result: List[Dict[str, str]] = []
        for config in self._server_configs():
            name = config.name
            if servers is not None and name not in servers:
                continue
            cached = self._library_cache.get(name)
            if cached is not None:
                result.extend(cached)
                continue
            libraries: List[Dict[str, str]] = []
            try:
                services = self.mediaserver_helper.get_services(name_filters=[name]) or {}
                service = services.get(name)
                if service and not service.instance.is_inactive():
                    libraries = get_all_libraries(name, service)
            except Exception as error:
                logger.warning(f"读取媒体服务器 {name} 的媒体库失败: {error}")
            self._library_cache.set(name, libraries, ttl=LIBRARY_CACHE_SECONDS if libraries else 15)
            result.extend(libraries)
        return result

    def _reload_servers_and_libraries(self) -> int:
        self._server_retry_at = 0.0
        self._library_cache.clear()
        self._servers = {}
        self._all_libraries = []
        if not self._selected_servers:
            return 0
        self._refresh_missing_servers()
        for server, service in (self._servers or {}).items():
            try:
                if not service.instance.is_inactive():
                    libs = get_all_libraries(server, service)
                    self._all_libraries.extend(libs)
                    if libs:
                        self._library_cache.set(server, libs)
            except Exception as error:
                logger.warning(f"刷新媒体服务器 {server} 媒体库失败: {error}")
        return len(self._all_libraries)

    def _in_batch(self, key: str, library_type: Optional[str]) -> bool:
        if self._include_libraries:
            return key in self._include_libraries
        return library_type != LIVE_TV_TYPE

    def _resolve_library_key_by_name(self, library_name: str) -> Optional[str]:
        target = (library_name or "").strip().lower()
        if not target:
            return None
        for item in self._all_libraries:
            if item["value"].lower() == target or (item.get("library") or "").strip().lower() == target:
                return item["value"]
        for item in self._all_libraries:
            if target in (item.get("library") or "").lower() or target in (item.get("name") or "").lower():
                return item["value"]
        return None

    # ------------------------------------------------------------------
    # HTTP 端点实现（强类型请求体 + 无服务端伪 UI 状态）
    # ------------------------------------------------------------------

    async def api_events(self, request: Request):
        initial = ("task_state", self._task_state_dict())
        return StreamingResponse(
            self._broker.stream(request, initial_event=initial),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    def api_clean_images(
        self, payload: Optional[ConfirmActionRequest] = Body(default=None), confirmed: bool = True
    ) -> schemas.Response[ActionResultData]:
        is_confirmed = payload.confirmed if payload is not None else confirmed
        if not is_confirmed:
            return schemas.Response(success=False, message="清理图片缓存需要显式确认")
        try:
            removed = self._storage.clean_generated_images(Path(self._covers_path), self._covers_output or "")
            self._publish_event("state_changed", {"reason": "clean_images"})
            return schemas.Response(success=True, message=f"图片缓存清理完成（{removed} 项）", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】清理图片缓存失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"图片缓存清理失败: {error}")

    def api_clean_fonts(
        self, payload: Optional[ConfirmActionRequest] = Body(default=None), confirmed: bool = True
    ) -> schemas.Response[ActionResultData]:
        is_confirmed = payload.confirmed if payload is not None else confirmed
        if not is_confirmed:
            return schemas.Response(success=False, message="清理字体缓存需要显式确认")
        try:
            removed = self._fonts.clean_downloaded_fonts()
            self._zh_font_path = ""
            self._en_font_path = ""
            return schemas.Response(success=True, message=f"字体缓存清理完成（{removed} 项）", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】清理字体缓存失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"字体缓存清理失败: {error}")

    def api_delete_saved_cover(
        self, payload: Optional[FileActionRequest] = Body(default=None), file: str = ""
    ) -> schemas.Response[ActionResultData]:
        target_name = (payload.file if payload is not None else file).strip()
        try:
            target_file = self._storage.resolve_saved_cover_path(target_name, self._covers_output or "")
            if not target_file:
                return schemas.Response(success=False, message="文件不存在或不是插件生成的封面")
            target_file.unlink(missing_ok=True)
            self._publish_event("state_changed", {"reason": "delete_cover"})
            return schemas.Response(success=True, message="封面文件删除成功", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】删除封面文件失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"封面文件删除失败: {error}")

    def api_apply_saved_cover(
        self, payload: Optional[FileActionRequest] = Body(default=None), file: str = "", library: str = ""
    ) -> schemas.Response[ActionResultData]:
        target_name = (payload.file if payload is not None else file).strip()
        target_lib = (payload.library if payload is not None else library).strip()
        if not self._enabled:
            return schemas.Response(success=False, message="插件未启用，请先启用插件")
        target_file = self._storage.resolve_saved_cover_path(target_name, self._covers_output or "")
        if not target_file:
            return schemas.Response(success=False, message="历史封面文件不存在")
        if not self._servers:
            self._refresh_missing_servers()
        if not self._servers:
            return schemas.Response(success=False, message="当前没有已连接的媒体服务器")

        match = COVER_NAME_PATTERN.match(target_file.name)
        target_key = target_lib
        if not target_key and match:
            target_key = self._match_library_key_for_cover(match["library"] or "", match["owner"] or "") or ""
        found = self._orchestrator.find_library(target_key) if target_key else None
        if not found:
            return schemas.Response(success=False, message="无法确定该历史封面对应的媒体库，请指定目标媒体库")

        service, lib_obj = found
        try:
            raw_bytes = target_file.read_bytes()
            image_b64 = base64.b64encode(raw_bytes).decode("ascii")
            ext = self._storage.cover_extension(image_b64)
            status, reason = set_library_image(service, lib_obj, image_b64, ext)
            if status not in (200, 204):
                return schemas.Response(success=False, message=reason or f"上传失败（{status}）")
            lib_id = get_server_adapter(service).library_id(lib_obj)
            self._orchestrator.record_library_result(
                service.name, lib_id, lib_obj["Name"], "uploaded", f"已恢复历史封面 {target_file.name}", self._cover_style
            )
            self._publish_event("state_changed", {"reason": "apply_saved_cover", "library": lib_obj["Name"]})
            return schemas.Response(
                success=True,
                message=f"已将历史封面应用到「{lib_obj['Name']}」",
                data=ActionResultData(applied=True, library=lib_obj["Name"]),
            )
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】应用历史封面失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"应用历史封面失败: {error}")

    def api_generate_now(
        self, payload: Optional[GenerateRequest] = Body(default=None), library: str = "", mode: str = "update"
    ) -> schemas.Response[ActionResultData]:
        lib = (payload.library if payload is not None else library).strip()
        eff_mode = payload.mode if payload is not None else mode
        if eff_mode not in ("update", "local", "retry"):
            return schemas.Response(success=False, message="未知的封面操作")
        if eff_mode != "update" and not any(
            item["value"] == lib and getattr((self._servers or {}).get(item["server"]), "type", "") == "zspace"
            for item in self._all_libraries
        ):
            return schemas.Response(success=False, message="请选择一个极空间媒体库")
        error = self._orchestrator.start_generation(lib, mode=eff_mode)
        return schemas.Response(
            success=not error,
            message=error or "封面生成任务已在后台启动",
            data=ActionResultData(library=lib or None),
        )

    def api_stop_task(self) -> schemas.Response[ActionResultData]:
        _, message = self.stop_task()
        return schemas.Response(success=True, message=message, data=ActionResultData())

    def api_reset_library_styles(
        self, payload: Optional[ConfirmActionRequest] = Body(default=None), confirmed: bool = True
    ) -> schemas.Response[ActionResultData]:
        is_confirmed = payload.confirmed if payload is not None else confirmed
        if not is_confirmed:
            return schemas.Response(success=False, message="批量重置风格需要显式确认")
        count = len(self._library_styles)
        self._library_styles = {}
        self.save_data("library_styles", self._library_styles)
        self._publish_event("state_changed", {"reason": "reset_styles"})
        message = f"已让 {count} 个媒体库恢复跟随默认风格" if count else "没有单独设置风格的媒体库"
        return schemas.Response(success=True, message=message, data=ActionResultData())

    def api_assign_styles(
        self, payload: Optional[AssignStylesRequest] = Body(default=None), generate: bool = False, confirmed: bool = True
    ) -> schemas.Response[ActionResultData]:
        eff_generate = payload.generate if payload is not None else generate
        is_confirmed = payload.confirmed if payload is not None else confirmed
        if not is_confirmed:
            return schemas.Response(success=False, message="批量分配风格需要显式确认")
        if not self._all_libraries:
            return schemas.Response(success=False, message="还没有读取到媒体库，请先在设置中选择媒体服务器并保存")
        libraries = [item for item in self._all_libraries if self._in_batch(item["value"], item.get("type"))]

        def assign():
            styles = dict(self._library_styles)
            styles.update({item["value"]: f"animated_{idx % STYLE_COUNT + 1}" for idx, item in enumerate(libraries)})
            self.save_data("library_styles", styles)
            self._library_styles = styles

        if eff_generate:
            error = self._orchestrator.start_generation(prepare=assign)
            if error:
                return schemas.Response(success=False, message=error)
        else:
            assign()
            self._publish_event("state_changed", {"reason": "assign_styles"})
        message = f"已按 1 到 {STYLE_COUNT} 的顺序给 {len(libraries)} 个媒体库分配动态风格"
        return schemas.Response(
            success=True,
            message=message + ("，已开始生成" if eff_generate else ""),
            data=ActionResultData(),
        )

    def api_rotate_styles(
        self, payload: Optional[RotateStylesRequest] = Body(default=None), generate: bool = False
    ) -> schemas.Response[ActionResultData]:
        if self._orchestrator.is_running():
            return schemas.Response(success=False, message="当前有封面生成任务正在运行，暂无法轮换风格")
        req = payload if isinstance(payload, RotateStylesRequest) else None
        eff_generate = req.generate if req is not None else generate
        if req is not None and req.rotate_styles is not None:
            self._rotate_styles = sanitize_rotate_styles(req.rotate_styles)
        new_style, new_index = self._orchestrator.rotate_styles_once()
        self._publish_event("state_changed", {"reason": "rotate_styles", "style": new_style})
        pool = sanitize_rotate_styles(self._rotate_styles)
        custom_lib_count = sum(
            1
            for ov in (self._library_overrides or {}).values()
            if isinstance(ov, dict) and sanitize_rotate_styles(ov.get("rotate_styles"))
        )
        scope_parts = []
        if pool:
            scope_parts.append(f"自选 {len(pool)} 款循环")
        if custom_lib_count:
            scope_parts.append(f"含 {custom_lib_count} 个独立轮换库")
        scope = f"（{'，'.join(scope_parts)}）" if scope_parts else ""
        msg = f"已轮换至 {new_index:02d} {style_info(new_index).name}{scope}"
        if eff_generate:
            error = self._orchestrator.start_generation()
            if error:
                return schemas.Response(
                    success=True,
                    message=f"{msg}，但启动生成失败：{error}",
                    data=ActionResultData(rotated_style=new_style),
                )
            msg += "，已开始在后台生成"
        return schemas.Response(
            success=True,
            message=msg,
            data=ActionResultData(rotated_style=new_style),
        )

    def api_set_library_override(self, payload: LibraryOverrideRequest) -> schemas.Response[ActionResultData]:
        key = payload.library.strip()
        if payload.sort_by and payload.sort_by not in VALID_SORT_OVERRIDES:
            return schemas.Response(success=False, message="不支持的选图排序方式")
        existing = self._get_library_override(key)
        raw = payload.model_dump()
        if payload.pinned_items is None:
            raw["pinned_items"] = existing.get("pinned_items") or []
        if payload.excluded_items is None:
            raw["excluded_items"] = existing.get("excluded_items") or []
        if payload.rotate_styles is None:
            raw["rotate_styles"] = existing.get("rotate_styles") or []
        saved = self._save_library_override(key, raw)
        self._publish_event("state_changed", {"reason": "library_override", "library": key})
        return schemas.Response(
            success=True,
            message="已保存媒体库独立设置",
            data=ActionResultData(library=key, detail=json.dumps(saved, ensure_ascii=False)),
        )

    def _apply_theme_pack_internal(
        self,
        pack: Dict[str, Any],
        *,
        variant_override: Optional[str] = None,
        apply_titles: bool = True,
    ) -> Tuple[int, str]:
        """将指定主题套装应用到默认样式、字体排版、配色与全部未锁定媒体库。"""
        eff_variant = variant_override if variant_override in ("animated", "static") else pack.get("variant", "animated")
        seq = pack.get("sequence") or [1]
        default_idx = int(seq[0])
        default_style = f"{eff_variant}_{default_idx}"
        self._cover_style = default_style
        self._cover_style_base, self._cover_style_variant = resolve_cover_style_ui(default_style)
        self._zh_font_preset = str(pack.get("zh_font_preset") or AUTO_FONT)
        self._en_font_preset = str(pack.get("en_font_preset") or AUTO_FONT)
        self._bg_color_mode = str(pack.get("bg_color_mode") or "auto")
        self._custom_bg_color = str(pack.get("custom_bg_color") or "")

        libraries = [item for item in (self._all_libraries or []) if self._in_batch(item["value"], item.get("type"))]
        new_styles = dict(self._library_styles or {})
        assigned_count = 0
        fallback_cursor = 0
        used_indices: set = set()
        for item in libraries:
            key = item["value"]
            if self._get_library_override(key).get("locked"):
                continue
            lib_name = item.get("library") or item.get("name") or ""
            idx = resolve_theme_pack_style_index(pack, lib_name, fallback_cursor, used_indices=used_indices)
            used_indices.add(idx)
            fallback_cursor += 1
            new_styles[key] = f"{eff_variant}_{idx}"
            assigned_count += 1
        self._library_styles = new_styles
        self.save_data("library_styles", self._library_styles)

        if apply_titles and self._all_libraries:
            merged_titles = title_config_from_libraries(self._all_libraries, existing=self._title_config or "")
            if merged_titles:
                self._title_config = merged_titles
                self._title_config_error = ""

        self._update_config()
        return assigned_count, default_style

    def api_apply_theme_pack(
        self, payload: Optional[ApplyThemePackRequest] = Body(default=None), pack_id: str = "", generate: bool = False
    ) -> schemas.Response[ActionResultData]:
        eff_pack_id = (payload.pack_id if payload is not None else pack_id).strip()
        eff_apply_titles = payload.apply_titles if payload is not None else True
        eff_generate = payload.generate if payload is not None else generate
        eff_confirmed = payload.confirmed if payload is not None else True
        if not eff_confirmed:
            return schemas.Response(success=False, message="应用整库主题套装需要显式确认")
        pack = get_theme_pack(eff_pack_id)
        if not pack:
            return schemas.Response(success=False, message=f"未找到主题套装：{eff_pack_id}")

        if self._selected_servers and not self._all_libraries:
            self._refresh_missing_servers()
            self._reload_servers_and_libraries()

        assigned_count, default_style = self._apply_theme_pack_internal(pack, apply_titles=eff_apply_titles)
        if eff_generate:
            error = self._orchestrator.start_generation()
            if error:
                self._publish_event("state_changed", {"reason": "theme_pack", "pack": pack["id"]})
                return schemas.Response(
                    success=True,
                    message=f"已应用主题「{pack['name']}」（{assigned_count} 个库），但启动生成失败：{error}",
                    data=ActionResultData(detail=default_style),
                )
        else:
            self._publish_event("state_changed", {"reason": "theme_pack", "pack": pack["id"]})

        suffix = "，已开始在后台生成" if eff_generate else ""
        return schemas.Response(
            success=True,
            message=f"已一键套用「{pack['name']}」（已为 {assigned_count} 个媒体库分配风格）{suffix}",
            data=ActionResultData(detail=default_style),
        )

    def api_quick_setup(
        self, payload: Optional[QuickSetupRequest] = Body(default=None)
    ) -> schemas.Response[ActionResultData]:
        req = payload or QuickSetupRequest()
        if req.action == "dismiss":
            self.save_data("onboarding_dismissed", True)
            self.save_data("onboarding_force", False)
            self._publish_event("state_changed", {"reason": "onboarding_dismissed"})
            return schemas.Response(success=True, message="已跳过快速引导", data=ActionResultData())

        available = [item.name for item in self._server_configs()]
        chosen_servers = [s for s in (req.servers or []) if s in available] or list(available)
        if not chosen_servers:
            return schemas.Response(
                success=False,
                message="未检测到可用的 Emby / Jellyfin / 极影视媒体服务器，请先在 MoviePilot 系统设置中添加并启用媒体服务器",
            )

        self._enabled = True
        self._selected_servers = chosen_servers
        self._reload_servers_and_libraries()

        pack = get_theme_pack(req.pack_id) or get_theme_pack("director_mix")
        assigned = 0
        if pack:
            assigned, _ = self._apply_theme_pack_internal(
                pack, variant_override=req.variant, apply_titles=req.fill_titles
            )
        else:
            self._update_config()

        self.save_data("onboarding_dismissed", True)
        self.save_data("onboarding_force", False)
        if req.action == "setup_and_generate":
            error = self._orchestrator.start_generation()
            if error:
                self._publish_event("state_changed", {"reason": "quick_setup"})
                return schemas.Response(
                    success=True,
                    message=f"已完成快速配置（{len(chosen_servers)} 台服务器、{assigned} 个库），启动生成提示：{error}",
                    data=ActionResultData(),
                )
            return schemas.Response(
                success=True,
                message=f"已完成快速配置并开始生成封面（已套用「{pack['name'] if pack else '默认'}」，共 {assigned} 个库）",
                data=ActionResultData(),
            )
        self._publish_event("state_changed", {"reason": "quick_setup"})
        return schemas.Response(
            success=True,
            message=f"已完成快速配置（已绑定 {', '.join(chosen_servers)}，套用「{pack['name'] if pack else '默认'}」）",
            data=ActionResultData(),
        )

    def api_library_items(
        self, library: str = "", q: str = "", limit: int = 24
    ) -> schemas.Response[LibraryItemsData]:
        key = (library or "").strip()
        if not key:
            return schemas.Response(success=False, message="请指定目标媒体库")
        found = self._orchestrator.find_library(key)
        if not found:
            return schemas.Response(success=False, message="未找到对应的媒体库，请先刷新媒体库列表")
        service, lib = found
        raw_items = search_library_items(service, lib, query=q, limit=limit)
        ov = self._get_library_override(key)
        pinned_ids = {str(x.get("id") or "") for x in (ov.get("pinned_items") or []) if isinstance(x, dict)}
        excluded_ids = {str(x.get("id") or "") for x in (ov.get("excluded_items") or []) if isinstance(x, dict)}
        prefix = self._api_prefix()
        encoded_lib = quote(key, safe="")
        items = [
            LibraryMediaItem(
                id=entry["id"],
                name=entry["name"],
                year=entry.get("year", ""),
                type=entry.get("type", ""),
                has_backdrop=bool(entry.get("has_backdrop")),
                has_poster=bool(entry.get("has_poster")),
                thumb_url=f"/api/v1/{prefix}/item_thumb?library={encoded_lib}&item_id={quote(entry['id'], safe='')}",
                pinned=entry["id"] in pinned_ids,
                excluded=entry["id"] in excluded_ids,
            )
            for entry in raw_items
        ]
        return schemas.Response(
            success=True,
            message="",
            data=LibraryItemsData(library=key, library_name=str(lib.get("Name") or key), items=items),
        )

    def api_item_thumb(self, library: str = "", item_id: str = ""):
        key = (library or "").strip()
        iid = (item_id or "").strip()
        if not key or not iid:
            return Response(status_code=404)
        found = self._orchestrator.find_library(key)
        if not found:
            return Response(status_code=404)
        service, _ = found
        fetched = fetch_item_thumb_bytes(service, iid, max_width=240)
        if not fetched:
            return Response(status_code=404)
        data, mime = fetched
        return Response(
            content=data,
            media_type=mime or "image/jpeg",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    async def api_upload_material(
        self, library: str = Form(...), file: UploadFile = File(...)
    ) -> schemas.Response[UploadResultData]:
        lib_key = (library or "").strip()
        lib_name = next(
            (item.get("library") or item["name"] for item in self._all_libraries if item["value"] == lib_key),
            lib_key,
        )
        if not lib_name:
            return schemas.Response(success=False, message="请指定目标媒体库")
        try:
            raw = await file.read()
            saved = self._storage.save_uploaded_material(lib_name, raw, file.filename or "material.jpg")
            return schemas.Response(
                success=True,
                message=f"已添加自定义素材到「{lib_name}」",
                data=UploadResultData(
                    path=str(saved.parent), filename=saved.name, size=saved.stat().st_size, library=lib_name
                ),
            )
        except ValueError as error:
            return schemas.Response(success=False, message=str(error))
        except Exception as error:
            logger.error(f"上传自定义素材失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"上传素材失败: {error}")

    async def api_upload_font(
        self, slot: str = Form("zh"), file: UploadFile = File(...)
    ) -> schemas.Response[UploadResultData]:
        try:
            raw = await file.read()
            saved = self._fonts.save_uploaded_font(raw, file.filename or "custom.ttf", slot=slot)
            return schemas.Response(
                success=True,
                message=f"字体 {saved.name} 已上传并就绪",
                data=UploadResultData(
                    path=str(saved),
                    filename=saved.name,
                    size=saved.stat().st_size,
                    slot="en" if slot == "en" else "zh",
                ),
            )
        except ValueError as error:
            return schemas.Response(success=False, message=str(error))
        except Exception as error:
            logger.error(f"上传字体失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"上传字体失败: {error}")

    def api_browse_fs(
        self,
        path: str = "",
        kind: str = "directory",
        scope: str = "storage",
        library: str = "",
    ) -> schemas.Response[BrowseFsData]:
        """跨端（Web 桌面 / 移动 / MoviePilot-App）管理员服务器目录与字体浏览端点。"""
        safe_scope = scope if scope in ("font", "material", "storage") else "storage"
        safe_kind = "file" if (kind == "file" or safe_scope == "font") else "directory"
        lib_name = (library or "").strip()
        raw_path = (path or "").strip()

        try:
            roots: List[BrowseFsRootItem] = []
            seen_roots: set[str] = set()

            def _add_root(label: str, candidate: Path, icon: str = "mdi-folder-outline") -> None:
                try:
                    resolved = candidate.expanduser().resolve()
                except OSError:
                    return
                if not resolved.is_dir():
                    return
                key = str(resolved)
                if key in seen_roots:
                    return
                seen_roots.add(key)
                roots.append(BrowseFsRootItem(label=label, path=key, icon=icon))

            if safe_scope == "font":
                font_dir = self._fonts.font_dir
                font_dir.mkdir(parents=True, exist_ok=True)
                allowed_roots = allowed_local_font_roots(self.get_data_path(), self._plugin_dir)
                _add_root("插件字体目录", font_dir, "mdi-format-font")
                _add_root("系统字体", Path("/usr/share/fonts"), "mdi-folder-text-outline")
                _add_root("本地系统字体", Path("/usr/local/share/fonts"), "mdi-folder-text-outline")
                _add_root("配置目录", Path(sdk_settings.CONFIG_PATH), "mdi-cog-outline")

                default_dir = font_dir.resolve()
                target = default_dir
                if raw_path and not raw_path.lower().startswith(("http://", "https://")):
                    try:
                        cand = Path(raw_path).expanduser().resolve()
                        if cand.is_file():
                            cand = cand.parent
                        while not cand.is_dir() and cand.parent != cand:
                            cand = cand.parent
                        if cand.is_dir() and any(cand.is_relative_to(r) for r in allowed_roots):
                            target = cand
                    except OSError:
                        target = default_dir

                parent = target.parent if target.parent != target else None
                if parent is not None and not any(parent.is_relative_to(r) for r in allowed_roots):
                    parent = None
            else:
                custom_root = self._storage.uploaded_custom_root()
                custom_root.mkdir(parents=True, exist_ok=True)
                output_root = self._storage.recent_cover_output_dir(self._covers_output or "")
                output_root.mkdir(parents=True, exist_ok=True)

                default_dir = custom_root.resolve()
                if safe_scope == "material" and lib_name:
                    lib_dir = self._storage.library_custom_dir(lib_name, ensure=True)
                    default_dir = lib_dir.resolve()
                    _add_root(f"「{lib_name}」素材", lib_dir, "mdi-folder-image")
                    _add_root("全部上传素材", custom_root, "mdi-folder-multiple-image")
                    if self._covers_input:
                        _add_root("全局素材目录", Path(self._covers_input), "mdi-image-multiple-outline")
                    _add_root("根目录 /", Path("/"), "mdi-harddisk")
                else:
                    _add_root("上传素材目录", custom_root, "mdi-folder-image")
                    _add_root("历史封面目录", output_root, "mdi-folder-download")
                    if self._covers_input:
                        _add_root("全局素材目录", Path(self._covers_input), "mdi-image-multiple-outline")
                    _add_root("根目录 /", Path("/"), "mdi-harddisk")

                target = default_dir
                if raw_path:
                    try:
                        cand = Path(raw_path).expanduser().resolve()
                        if cand.is_file():
                            cand = cand.parent
                        while not cand.is_dir() and cand.parent != cand:
                            cand = cand.parent
                        if cand.is_dir():
                            target = cand
                    except OSError:
                        target = default_dir

                parent = target.parent if target.parent != target else None

            dir_rows: List[Tuple[str, BrowseFsEntry]] = []
            file_rows: List[Tuple[float, str, BrowseFsEntry]] = []
            total_dirs = 0
            total_files = 0
            matched_files = 0
            preview_image_exts = ALLOWED_IMAGE_EXTENSIONS | {".gif"}

            try:
                with os.scandir(target) as it:
                    for item in it:
                        name = item.name
                        if not name or name.startswith("."):
                            continue
                        try:
                            is_dir = item.is_dir(follow_symlinks=True)
                            is_file = (not is_dir) and item.is_file(follow_symlinks=True)
                        except OSError:
                            continue

                        if is_dir:
                            try:
                                resolved_entry = (target / name).resolve()
                            except OSError:
                                continue
                            if safe_scope == "font" and not any(
                                resolved_entry.is_relative_to(r) for r in allowed_roots
                            ):
                                continue
                            total_dirs += 1
                            entry_path = str(resolved_entry)
                            dir_rows.append((
                                name.lower(),
                                BrowseFsEntry(
                                    name=name,
                                    path=entry_path,
                                    type="dir",
                                    selectable=(safe_kind == "directory"),
                                ),
                            ))
                        elif is_file:
                            total_files += 1
                            ext = Path(name).suffix.lower()
                            if safe_scope == "font":
                                if ext not in ALLOWED_FONT_EXTENSIONS:
                                    continue
                                try:
                                    resolved_entry = (target / name).resolve()
                                except OSError:
                                    continue
                                if not any(resolved_entry.is_relative_to(r) for r in allowed_roots):
                                    continue
                                is_font = True
                                is_image = False
                                selectable = True
                            else:
                                if ext not in preview_image_exts:
                                    continue
                                try:
                                    resolved_entry = (target / name).resolve()
                                except OSError:
                                    continue
                                is_font = False
                                is_image = True
                                selectable = False
                            try:
                                st = item.stat(follow_symlinks=True)
                                fsize = int(st.st_size)
                                mtime_ts = float(st.st_mtime)
                                mtime_str = datetime.datetime.fromtimestamp(mtime_ts).strftime("%m-%d %H:%M")
                            except OSError:
                                fsize = 0
                                mtime_ts = 0.0
                                mtime_str = ""
                            matched_files += 1
                            entry_path = str(resolved_entry)
                            file_rows.append((
                                -mtime_ts,
                                name.lower(),
                                BrowseFsEntry(
                                    name=name,
                                    path=entry_path,
                                    type="file",
                                    size=fsize,
                                    size_text=self._storage.format_size(fsize),
                                    ext=ext.lstrip(".").upper(),
                                    selectable=selectable,
                                    is_font=is_font,
                                    is_image=is_image,
                                    mtime=mtime_str,
                                ),
                            ))
            except PermissionError:
                return schemas.Response(success=False, message=f"没有权限读取目录：{target}")
            except OSError as error:
                return schemas.Response(success=False, message=f"读取目录失败：{error}")

            dir_rows.sort(key=lambda pair: pair[0])
            file_rows.sort(key=lambda triple: (triple[0], triple[1]))

            max_entries = 300
            capped_dirs = [entry for _, entry in dir_rows[:250]]
            remaining = max(0, max_entries - len(capped_dirs))
            capped_files = [entry for _, _, entry in file_rows[:remaining]]
            truncated = (len(dir_rows) > len(capped_dirs)) or (len(file_rows) > len(capped_files))

            return schemas.Response(
                success=True,
                message="",
                data=BrowseFsData(
                    kind=safe_kind,
                    scope=safe_scope,
                    current_path=str(target),
                    parent_path=str(parent) if parent is not None else None,
                    can_go_up=parent is not None,
                    roots=roots,
                    entries=[*capped_dirs, *capped_files],
                    dir_count=total_dirs,
                    file_count=total_files,
                    matched_file_count=matched_files,
                    truncated=truncated,
                ),
            )
        except Exception as error:
            logger.error(f"浏览服务器目录失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"浏览目录失败: {error}")

    def api_set_cover_style(
        self, payload: Optional[SetCoverStyleRequest] = Body(default=None), style: str = ""
    ) -> schemas.Response[ActionResultData]:
        target_style = (payload.style if payload is not None else style).strip()
        if target_style not in ALL_STYLES:
            return schemas.Response(success=False, message=f"不支持的风格: {target_style}")
        self._apply_style(target_style)
        self._publish_event("state_changed", {"reason": "style", "style": target_style})
        return schemas.Response(success=True, message=f"已保存风格: {target_style}", data=ActionResultData())

    def api_select_style(
        self, payload: Optional[SelectStyleRequest] = Body(default=None), index: int = 1, library: str = ""
    ) -> schemas.Response[ActionResultData]:
        try:
            key = (payload.library if payload is not None else library).strip()
            idx = payload.index if payload is not None else index
            variant, _ = self._get_cover_style_parts(self._library_style(key))
            self._save_target_style(key, f"{variant}_{max(1, min(STYLE_COUNT, int(idx)))}")
            return schemas.Response(success=True, message="风格已切换", data=ActionResultData())
        except Exception as error:
            return schemas.Response(success=False, message=f"选择风格失败: {error}")

    def api_set_style_variant(
        self, payload: Optional[SetStyleVariantRequest] = Body(default=None), variant: str = "animated", library: str = ""
    ) -> schemas.Response[ActionResultData]:
        try:
            key = (payload.library if payload is not None else library).strip()
            raw_v = payload.variant if payload is not None else variant
            _, index = self._get_cover_style_parts(self._library_style(key))
            safe_variant = "static" if raw_v == "static" else "animated"
            self._save_target_style(key, f"{safe_variant}_{index}")
            return schemas.Response(success=True, message="已切换", data=ActionResultData())
        except Exception as error:
            return schemas.Response(success=False, message=f"切换失败: {error}")

    def api_clear_library_style(
        self, payload: Optional[LibraryKeyRequest] = Body(default=None), library: str = ""
    ) -> schemas.Response[ActionResultData]:
        key = (payload.library if payload is not None else library).strip()
        self._set_library_style(key, None)
        self._publish_event("state_changed", {"reason": "clear_library_style", "library": key})
        return schemas.Response(success=True, message="已恢复跟随默认风格", data=ActionResultData())

    def api_generate_preview(
        self, payload: Optional[LibraryKeyRequest] = Body(default=None), library: str = ""
    ) -> schemas.Response[ActionResultData]:
        key = (payload.library if payload is not None else library).strip()
        ok, msg = self._orchestrator.start_preview(key)
        return schemas.Response(success=ok, message=msg, data=ActionResultData())

    def api_clear_preview(self) -> schemas.Response[ActionResultData]:
        meta = self._local_preview_meta()
        if meta:
            batch = meta.get("batch") or meta.get("token")
            if batch:
                shutil.rmtree(self._storage.preview_root() / batch, ignore_errors=True)
        self.save_data("local_preview", {})
        self._publish_event("state_changed", {"reason": "clear_preview"})
        return schemas.Response(success=True, message="已恢复示例图", data=ActionResultData())

    def api_live_preview(self, payload: LivePreviewRequest) -> schemas.Response[LivePreviewResultData]:
        ok, msg, data = self._orchestrator.render_live_preview(payload)
        if not ok or not data:
            return schemas.Response(success=False, message=msg or "实时预览失败")
        return schemas.Response(success=True, message="", data=LivePreviewResultData.model_validate(data))

    def api_export_preset(self) -> schemas.Response[PresetExportData]:
        bundle = export_preset_bundle(self)
        return schemas.Response(success=True, message="", data=PresetExportData.model_validate(bundle))

    def api_import_preset(self, payload: PresetImportRequest) -> schemas.Response[ActionResultData]:
        ok, msg = import_preset_bundle(self, payload.preset, merge=payload.merge)
        if ok:
            self._publish_event("state_changed", {"reason": "import_preset"})
        return schemas.Response(success=ok, message=msg, data=ActionResultData(applied=ok))

    # ------------------------------------------------------------------
    # 受鉴权静态与动态资源端点（无 URL token 参数）
    # ------------------------------------------------------------------

    def api_example(self, name: str = "", v: str = ""):
        match = EXAMPLE_NAME_PATTERN.fullmatch(name)
        if not match or (match.group(1) is not None and not 1 <= int(match.group(1)) <= STYLE_COUNT):
            return Response(status_code=404)
        for root in (self._plugin_dir / "examples", self._example_cache_dir()):
            target = root / name
            if target.is_file() and target.resolve().parent == root.resolve():
                cache_hdr = (
                    "private, max-age=31536000, immutable"
                    if v and v == str(self.plugin_version)
                    else "private, max-age=604800"
                )
                return FileResponse(str(target), media_type="image/webp", headers={"Cache-Control": cache_hdr})
        self._queue_example_download(name)
        return RedirectResponse(EXAMPLE_BASE_URL + name, status_code=302, headers={"Cache-Control": "no-store"})

    def _example_cache_dir(self) -> Path:
        return self.get_data_path() / "examples" / self.plugin_version

    def _queue_example_download(self, name: str) -> None:
        if (self._plugin_dir / "examples" / name).is_file():
            return
        with self._example_lock:
            if name in self._example_downloads or time.monotonic() < self._example_failures.get(name, 0):
                return
            self._example_downloads.add(name)
        try:
            threading.Thread(
                target=self._download_example,
                args=(name,),
                name=f"{self._instance_id()}-Example",
                daemon=True,
            ).start()
        except Exception:
            with self._example_lock:
                self._example_downloads.discard(name)
                self._example_failures[name] = time.monotonic() + 600

    def _download_example(self, name: str) -> None:
        success = False
        temporary = None
        try:
            target = self._example_cache_dir() / name
            temporary = target.with_suffix(f".{secrets.token_hex(8)}.temp")
            target.parent.mkdir(parents=True, exist_ok=True)
            for strategy, url, proxies in download_strategies(EXAMPLE_BASE_URL + name):
                try:
                    client = RequestUtils(
                        headers={"User-Agent": "MoviePilot-MediaCoverGenerator/3.0"}, proxies=proxies, timeout=30
                    )
                    response = client.get_res(url, stream=True)
                    if response is None or response.status_code != 200:
                        continue
                    with response:
                        size = 0
                        with temporary.open("wb") as output:
                            for chunk in response.iter_content(chunk_size=64 * 1024):
                                if not chunk:
                                    continue
                                size += len(chunk)
                                if size > 8 * 1024 * 1024:
                                    raise ValueError("示例图超过 8 MB")
                                output.write(chunk)
                    with temporary.open("rb") as downloaded:
                        header = downloaded.read(12)
                    if size < 1024 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
                        raise ValueError("示例图大小或 WebP 标识无效")
                    temporary.replace(target)
                    success = True
                    break
                except Exception as error:
                    logger.debug(f"示例图下载失败 {name}（{strategy}）: {error}")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            with self._example_lock:
                self._example_downloads.discard(name)
                if success:
                    self._example_failures.pop(name, None)
                else:
                    self._example_failures[name] = time.monotonic() + 600

    def api_thumb(self, file: str = "", w: str = "640"):
        target = self._storage.resolve_saved_cover_path(file, self._covers_output or "")
        if not target:
            return Response(status_code=404)
        try:
            width = int(w)
        except (TypeError, ValueError):
            width = 640
        if width not in (320, 480, 640, 960):
            width = 640
        data = self._storage.thumbnail_bytes(target, (width, width * 9 // 16), 82)
        if not data:
            return Response(status_code=404)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})

    def api_cover_raw(self, file: str = ""):
        target = self._storage.resolve_saved_cover_path(file, self._covers_output or "")
        if not target:
            return Response(status_code=404)
        mime_type, _ = mimetypes.guess_type(str(target))
        return FileResponse(
            path=str(target),
            media_type=mime_type or "image/jpeg",
            headers={"Cache-Control": "private, max-age=604800"},
        )

    def api_saved_cover_image(self, file: str = ""):
        target_file = self._storage.resolve_saved_cover_path(file, self._covers_output or "")
        if not target_file:
            return Response(status_code=404)
        mime_type, _ = mimetypes.guess_type(str(target_file))
        return FileResponse(path=str(target_file), media_type=mime_type or "image/jpeg")

    def api_local_preview(self, batch: str = "", index: int = 0, still: int = 0, webp: int = 0):
        meta = self._local_preview_meta()
        expected = str((meta or {}).get("batch") or (meta or {}).get("token") or "")
        if not meta or not expected or not hmac.compare_digest(str(batch), expected) or index not in meta["styles"]:
            return Response(status_code=404)
        extension, mime = (
            ("jpg", "image/jpeg")
            if still == 1
            else (("webp", "image/webp") if webp == 1 else ("gif", "image/gif"))
        )
        target = self._storage.preview_root() / expected / f"style_{index}.{extension}"
        if not target.is_file():
            return Response(status_code=404)
        return FileResponse(
            path=str(target),
            media_type=mime,
            headers={"Cache-Control": "private, max-age=86400, immutable"},
        )

    def api_agent_pet_state(self) -> schemas.Response[AgentPetStateData]:
        task = self._snapshot_task()
        last_time, last_message = self._run_summary()
        failed = re.search(r"失败\s*(\d+)", last_message or "")
        current = str(task.get("current") or "")
        variant, style_idx = self._get_cover_style_parts()
        status_map = self.get_data("library_status") or {}
        failed_libs: List[str] = []
        if isinstance(status_map, dict):
            for entry in status_map.values():
                if not isinstance(entry, dict):
                    continue
                outcome = str(entry.get("outcome") or "")
                is_failed = outcome == "failed" or (entry.get("ok") is False and outcome not in ("skipped", "local"))
                if is_failed:
                    lib_label = str(entry.get("name") or "").strip()
                    if lib_label and lib_label not in failed_libs:
                        failed_libs.append(lib_label)
                        if len(failed_libs) >= 5:
                            break
        return schemas.Response(
            success=True,
            message="",
            data=AgentPetStateData(
                enabled=bool(self._enabled),
                noServer=not self._selected_servers,
                running=bool(task.get("running")),
                done=int(task.get("done") or 0),
                total=int(task.get("total") or 0),
                failed=max(int(failed.group(1)) if failed else 0, len(failed_libs)),
                failedLibraries=failed_libs,
                style=style_info(style_idx).name,
                styleIndex=style_idx,
                styleVariant=variant,
                library=str(task.get("library") or ""),
                lastRunText=last_time,
                lastMessage=last_message,
                auto="（入库更新）" in current,
                ts=round(time.time(), 3),
            ),
        )

    # ------------------------------------------------------------------
    # 状态快照与配置元数据端点
    # ------------------------------------------------------------------

    @staticmethod
    def _style_catalog_payload() -> List[Dict[str, Any]]:
        return [
            {
                "index": entry.index,
                "name": entry.name,
                "desc": entry.desc,
                "motion": entry.motion,
                "slots": entry.slots,
                "poster": entry.poster,
                "is_new": entry.index >= 13,
            }
            for entry in sorted(STYLE_CATALOG, key=lambda item: item.index)
        ]

    def _local_preview_meta(self) -> Optional[Dict[str, Any]]:
        meta = self.get_data("local_preview")
        if not isinstance(meta, dict):
            return None
        batch = str(meta.get("batch") or meta.get("token") or "")
        if not batch or not re.fullmatch(r"[\w-]+", batch):
            return None
        styles = [int(item) for item in meta.get("styles") or [] if isinstance(item, int) or str(item).isdigit()]
        if not styles or not (self._storage.preview_root() / batch).is_dir():
            return None
        return {**meta, "batch": batch, "styles": styles}

    def _local_preview_context(self) -> Optional[Dict[str, Any]]:
        meta = self._local_preview_meta()
        if not meta:
            return None
        batch = meta["batch"]
        folder = self._storage.preview_root() / batch
        styles: Dict[str, Dict[str, Optional[str]]] = {}
        for index in meta["styles"]:
            still_path = folder / f"style_{index}.jpg"
            try:
                rev_still = still_path.stat().st_mtime_ns
            except OSError:
                continue
            asset_url = f"/api/v1/{self._api_prefix()}/local_preview?batch={batch}&index={index}"
            still = f"{asset_url}&still=1&v={rev_still}"
            gif = motion = None
            try:
                gif = f"{asset_url}&v={(folder / f'style_{index}.gif').stat().st_mtime_ns}"
            except OSError:
                pass
            try:
                motion = f"{asset_url}&webp=1&v={(folder / f'style_{index}.webp').stat().st_mtime_ns}"
            except OSError:
                pass
            styles[str(index)] = {"still": still, "gif": gif, "motion": motion}
        if not styles:
            return None
        return {
            "library": meta.get("library") or "",
            "time": meta.get("time") or "",
            "styles": styles,
            "stale": meta.get("digest") != self._storage.styles_digest(),
        }

    def _match_library_key_for_cover(self, cover_library: str, cover_owner: str) -> Optional[str]:
        if cover_owner:
            for item in self._all_libraries:
                service = (self._servers or {}).get(item["server"])
                if not service:
                    continue
                lib_id = item["value"].split("-", 1)[-1]
                if self._orchestrator.cover_owner(service, lib_id) == cover_owner:
                    return item["value"]
        if cover_library:
            matches = [
                item["value"]
                for item in self._all_libraries
                if self._storage.sanitize_filename(item.get("library") or item["name"]) == cover_library
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def _history_view(self, all_covers, *, visible: int) -> Dict[str, Any]:
        limit = clamp_value(self._covers_page_history_limit, 1, 500, 50, "covers_page_history_limit", int)
        history = []
        if visible:
            for cover in all_covers[: min(limit, visible)]:
                encoded_name = quote(cover["name"], safe="")
                mime_type, _ = mimetypes.guess_type(cover["name"])
                ext = Path(cover["name"]).suffix.lower()
                history.append({
                    "name": cover["name"],
                    "encoded_name": encoded_name,
                    "library": cover["library"],
                    "title": cover["title"],
                    "mtime": cover["mtime"],
                    "mtime_ts": cover["mtime_ts"],
                    "size": cover["size"],
                    "src": self._thumb_url(cover, 640),
                    "raw_url": self._cover_raw_url(cover),
                    "download_api_path": f"/api/v1/{self._api_prefix()}/cover_file?file={encoded_name}",
                    "mime_type": mime_type or ("image/gif" if ext == ".gif" else "image/jpeg"),
                    "is_animated": ext in (".gif", ".apng", ".webp"),
                    "target_library_key": self._match_library_key_for_cover(
                        cover["library"], cover.get("owner") or ""
                    ),
                })
        return {"history": history, "history_total": min(limit, len(all_covers))}

    def _library_view(self, *, all_covers=(), discover: bool = False) -> Dict[str, Any]:
        if discover and self._selected_servers and not self._all_libraries:
            self._refresh_missing_servers()
            self._all_libraries = self._libraries_for_form(self._selected_servers)
        status_map = self.get_data("library_status") or {}
        if not isinstance(status_map, dict):
            status_map = {}
        latest_by_library: Dict[str, Dict[str, Any]] = {}
        for cover in all_covers:
            latest_by_library.setdefault(cover["library"], cover)

        libraries = []
        for library in self._all_libraries:
            key = library["value"]
            library_name = library.get("library") or library["name"]
            cover = latest_by_library.get(self._storage.sanitize_filename(library_name))
            entry_dict: Dict[str, Any] = {
                "name": library_name,
                "server": library.get("server", ""),
                "type": str(library.get("type") or ""),
                "key": key,
                "encoded_key": quote(key, safe=""),
                "zspace": getattr((self._servers or {}).get(library.get("server")), "type", "") == "zspace",
                "active": self._in_batch(key, library.get("type")),
                "status": status_map.get(key),
                "thumb": self._thumb_url(cover, 480) if cover else None,
                "raw_url": self._cover_raw_url(cover) if cover else None,
                "own_style": self._library_styles.get(key) or "",
                "override": self._get_library_override(key),
                "custom_material_dir": str(self._storage.library_custom_dir(library_name, ensure=True)),
            }
            if entry_dict["own_style"]:
                own_variant, own_index = self._get_cover_style_parts(entry_dict["own_style"])
                entry_dict["own_variant"], entry_dict["own_index"] = own_variant, own_index
            libraries.append(entry_dict)

        return {
            "libraries": libraries,
            "library_active": sum(1 for library in libraries if library["active"]),
            "libraries_pending": bool(self._selected_servers and not self._all_libraries),
        }

    def _page_checks(self) -> List[Dict[str, Any]]:
        checks = [{
            "ok": self._enabled,
            "title": "插件已启用" if self._enabled else "插件未启用",
            "note": "" if self._enabled else "在设置中启用后才能生成封面",
        }]
        if not self._selected_servers:
            checks.append({
                "ok": False,
                "title": "未选择媒体服务器",
                "note": self._server_hint() or "在设置的「基础」页选择",
            })
        for server in self._selected_servers:
            service = (self._servers or {}).get(server)
            connected = False
            try:
                connected = bool(service) and not service.instance.is_inactive()
            except Exception:
                pass
            checks.append({
                "ok": connected,
                "title": f"媒体服务器 {server} " + ("已连接" if connected else "未连接"),
                "note": "" if connected else "请检查 MoviePilot 的媒体服务器配置",
            })
        checks.append({
            "ok": not self._title_config_error,
            "title": "标题配置有效" if not self._title_config_error else "标题配置无法解析",
            "note": self._title_config_error,
        })
        _, _, zh_paths, en_paths = self._fonts.get_presets()
        spec = style_info(self._current_index()).type
        main_choice = self._zh_font_custom or self._zh_font_preset
        sub_choice = self._en_font_custom or self._en_font_preset
        zh_ready = self._zh_font_custom or zh_paths.get(spec.main_font if main_choice == AUTO_FONT else main_choice)
        en_ready = self._en_font_custom or en_paths.get(spec.sub_font if sub_choice == AUTO_FONT else sub_choice)
        checks.append({
            "ok": True,
            "title": "字体已就绪" if zh_ready and en_ready else "字体将在首次生成时下载",
            "note": (
                f"主标题 {'跟随风格' if main_choice == AUTO_FONT else main_choice}，"
                f"副标题 {'跟随风格' if sub_choice == AUTO_FONT else sub_choice}"
            ),
        })
        has_ffmpeg = bool(shutil.which("ffmpeg"))
        checks.append({
            "ok": has_ffmpeg,
            "title": "ffmpeg 可用" if has_ffmpeg else "未找到 ffmpeg",
            "note": "" if has_ffmpeg else "动态封面需要 ffmpeg，没有时会自动生成静态封面",
        })
        return checks

    def _maintenance_view(self) -> Dict[str, Any]:
        image_cache, font_cache = self._storage.cache_sizes(self._covers_output or "")
        breakdown = self._storage.cache_breakdown(self._covers_output or "", self._max_cache_mb)
        return {
            "checks": self._page_checks(),
            "cache_images": image_cache,
            "cache_fonts": font_cache,
            "cache_breakdown": breakdown,
        }

    def _onboarding_state(self, all_covers: Any = ()) -> Dict[str, Any]:
        dismissed = bool(self.get_data("onboarding_dismissed"))
        configs = self._server_configs()
        selected_set = set(self._selected_servers or [])
        avail = [
            {
                "name": item.name,
                "type": str(getattr(item, "type", "") or ""),
                "selected": (item.name in selected_set) if selected_set else True,
            }
            for item in configs
        ]
        status_map = self.get_data("library_status") or {}
        has_covers = bool(all_covers) or any(
            isinstance(v, dict) and v.get("ok") for v in (status_map.values() if isinstance(status_map, dict) else ())
        )
        force_show = bool(self.get_data("onboarding_force"))
        needs_setup = (not self._enabled) or (not self._selected_servers) or (not has_covers)
        return {
            "show": force_show or ((not dismissed) and needs_setup),
            "dismissed": dismissed,
            "has_servers": bool(avail),
            "has_covers": has_covers,
            "available_servers": avail,
            "default_pack_id": "director_mix",
        }

    def _page_warnings(self) -> List[str]:
        warnings = []
        if not self._enabled:
            warnings.append("插件尚未启用，请在设置中启用并保存")
        if not self._selected_servers:
            warnings.append(self._server_hint() or "还没有选择媒体服务器，请在设置中选择并保存")
        elif not self._servers:
            warnings.append("已保存媒体服务器选择，但暂不可用；请确认 MoviePilot 中的服务器已启用并连接")
        if self._title_config_error:
            warnings.append("标题配置无法解析，暂时只会使用媒体库名称作为标题")
        return warnings

    def _build_page_state(
        self, *, history_limit_override: int = 0, summary_only: bool = False, include_preview: bool = True
    ) -> Dict[str, Any]:
        if not summary_only and self._selected_servers and not self._servers:
            self._refresh_missing_servers()
        style_variant, style_index = self._get_cover_style_parts()
        all_covers = () if summary_only else self._storage.list_saved_covers(self._covers_output or "")
        library_view = self._library_view(all_covers=all_covers, discover=not summary_only)
        task = self._snapshot_task()
        last_time, last_message = self._run_summary()
        local_preview = self._local_preview_context() if include_preview else None

        state: Dict[str, Any] = {
            "plugin_version": self.plugin_version,
            "source_plugin_slug": self._source_plugin_slug(),
            "asset_base": self._asset_base(),
            "static_asset_base": self._static_example_base(),
            "rotate_style": bool(self._rotate_style),
            "rotate_styles": sanitize_rotate_styles(self._rotate_styles),
            "cron": self._cron or "",
            "anonymous": True,
            "local_preview": local_preview,
            "api_prefix": self._api_prefix(),
            "enabled": self._enabled,
            "warnings": self._page_warnings(),
            "style_index": style_index,
            "style_variant": style_variant,
            "style_count": STYLE_COUNT,
            "animation_format": self._animation_format,
            "task": task,
            "last_run_text": last_time,
            "last_result": last_message,
            "history_limit": self._covers_history_limit_per_library,
            "styles": self._style_catalog_payload(),
            "theme_packs": theme_packs_payload(),
            "onboarding": self._onboarding_state(all_covers=all_covers),
            **library_view,
        }
        if not summary_only:
            visible = history_limit_override or HISTORY_PAGE_SIZE
            state.update(self._history_view(all_covers, visible=visible))
            state.update(self._maintenance_view())
        return state

    def api_state(self, history_limit: int = 0, view: str = "full") -> schemas.Response[StateData]:
        try:
            if view == "history":
                all_covers = self._storage.list_saved_covers(self._covers_output or "")
                data = self._history_view(all_covers, visible=max(1, history_limit or HISTORY_PAGE_SIZE))
            elif view == "maintain":
                data = self._maintenance_view()
            elif view in ("libraries", "targets"):
                all_covers = self._storage.list_saved_covers(self._covers_output or "") if view == "libraries" else ()
                data = self._library_view(all_covers=all_covers, discover=True)
                data["warnings"] = self._page_warnings()
            elif view in ("full", "summary", "dashboard"):
                data = self._build_page_state(
                    history_limit_override=max(0, history_limit),
                    summary_only=view != "full",
                    include_preview=view != "dashboard",
                )
            else:
                return schemas.Response(success=False, message="未知的详情视图")
            return schemas.Response(success=True, message="", data=StateData.model_validate(data))
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】读取状态快照失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"读取状态失败: {error}")

    def api_task_state(self) -> schemas.Response[TaskStateData]:
        return schemas.Response(success=True, message="", data=TaskStateData.model_validate(self._task_state_dict()))

    def api_form_meta(self, include_config: bool = True, view: str = "full") -> schemas.Response[FormMetaData]:
        try:
            if view not in ("full", "basic", "advanced"):
                return schemas.Response(success=False, message="未知的设置视图")
            data: Dict[str, Any] = {}
            if view in ("full", "basic"):
                configs = self._server_configs()
                names = dict.fromkeys([*(item.name for item in configs), *self._selected_servers])
                data.update({
                    "plugin_version": self.plugin_version,
                    "source_plugin_slug": self._source_plugin_slug(),
                    "server_items": [{"title": name, "value": name} for name in names],
                    "server_hint": (self._server_hint() if not configs else "") or "支持 Emby、Jellyfin 和极影视",
                    "ai_vision_available": AIAestheticCurator.probe_host_vision_support(),
                    "style_count": STYLE_COUNT,
                    "style_options": [
                        {"title": f"{entry.index:02d} {entry.name}", "value": entry.index}
                        for entry in sorted(STYLE_CATALOG, key=lambda x: x.index)
                    ],
                    "font_dir": str(self._fonts.font_dir),
                    "custom_dir_root": str(self._storage.uploaded_custom_root()),
                    "output_dir_root": str(self._storage.recent_cover_output_dir(self._covers_output or "")),
                })
                self._fonts.font_dir.mkdir(parents=True, exist_ok=True)
                self._storage.uploaded_custom_root().mkdir(parents=True, exist_ok=True)
                self._storage.recent_cover_output_dir(self._covers_output or "").mkdir(parents=True, exist_ok=True)
                if include_config:
                    data["saved_config"] = self.get_config(self._instance_id()) or {}
                    data["default_model"] = default_form_model()
            if view in ("full", "advanced"):
                zh_font_items, en_font_items, _, _ = self._fonts.get_presets(resolve_files=False)
                data.update({
                    "asset_base": self._asset_base(),
                    "static_asset_base": self._static_example_base(),
                    "title_example": TITLE_EXAMPLE,
                    "zh_font_items": zh_font_items,
                    "en_font_items": en_font_items,
                    "styles": self._style_catalog_payload(),
                    "typography_presets": TYPOGRAPHY_PRESETS,
                })
            if view == "full" and "default_model" not in data:
                data["default_model"] = default_form_model()
            return schemas.Response(success=True, message="", data=FormMetaData.model_validate(data))
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】读取配置元数据失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"读取配置元数据失败: {error}")

    def api_form_libraries(self, servers: Optional[str] = None) -> schemas.Response[FormLibrariesData]:
        selected = None
        if servers is not None:
            try:
                selected = json.loads(servers)
                if not isinstance(selected, list) or not all(isinstance(name, str) for name in selected):
                    raise ValueError()
            except ValueError:
                return schemas.Response(success=False, message="媒体服务器选项无效")
        libraries = self._libraries_for_form(selected) if selected != [] else []
        items = [
            {
                "title": item["name"],
                "value": item["value"],
                "server": item["server"],
                "name": item["library"],
                "template": title_config_from_libraries([item], existing=""),
            }
            for item in libraries
        ]
        return schemas.Response(success=True, message="", data=FormLibrariesData(library_items=items))

    # ------------------------------------------------------------------
    # 智能体与事件装饰器转发
    # ------------------------------------------------------------------

    def agent_describe_status(self, **kwargs: Any) -> str:
        return self._agent_service.describe_status(**kwargs)

    def agent_update_style(self, **kwargs: Any) -> str:
        return self._agent_service.update_style(**kwargs)

    def agent_trigger_action(self, **kwargs: Any) -> str:
        return self._agent_service.trigger_action(**kwargs)

    def agent_manage_history(self, **kwargs: Any) -> str:
        return self._agent_service.manage_history(**kwargs)

    def agent_update_config(self, updates: Dict[str, Any]) -> str:
        return self._agent_service.update_config(updates)

    def agent_maintain(self, **kwargs: Any) -> str:
        return self._agent_service.maintain(**kwargs)

    def _scheduled_update(self):
        if self._rotate_style and not self._orchestrator.is_running():
            self._orchestrator.rotate_styles_once()
        return self._orchestrator.update_all_libraries(mode="scheduled")

    def stop_task(self) -> Tuple[bool, str]:
        if not self._orchestrator.is_running():
            return True, "当前没有正在执行的封面更新任务"
        if (
            self._once_pending_task is not None
            and self._task is self._once_pending_task
            and not self._update_lock.locked()
        ):
            try:
                scheduler_sdk.remove_plugin_once_job(self._instance_id(), ONCE_JOB_UPDATE)
            except Exception:
                pass
            self._once_pending_task = None
            self._task = {"running": False}
            self._event.clear()
            self._publish_event("task_state")
            logger.info("已取消待执行的保存后立即更新任务")
            return True, "已取消待执行的立即更新任务"
        if not self._event.is_set():
            logger.info("正在发送停止任务信号...")
            self._event.set()
            return True, "已发送停止信号，请等待当前操作清理完成"
        return True, "任务正在停止中"

    def _menu_callback(self, payload: str) -> str:
        return f"[PLUGIN]{self._instance_id()}|{payload}"

    def _send_interactive_menu(
        self,
        channel: Any,
        userid: Any,
        *,
        source: Any = None,
        original_message_id: Any = None,
        original_chat_id: Any = None,
        notice: str = "",
    ) -> None:
        """发送或原地刷新动态封面工坊远程交互主菜单（遵循官方 FAQ #14）。"""
        snap = self.get_widget_context()
        idx = snap["style_index"]
        variant = snap["style_variant"]
        info = style_info(idx)
        variant_label = "动态 GIF/WebP" if variant == "animated" else "静态高清"
        toggle_label = "切静态" if variant == "animated" else "切动态"
        running = bool(snap["running"])

        lines = [
            f"状态：{'🔄 正在生成中' if running else ('✅ 已启用' if snap['enabled'] else '⏸ 未启用')}",
            f"默认风格：{idx:02d} {info.name}（{variant_label}）",
            f"媒体库：{snap['total_libs']} 个（独享风格 {snap['own_count']} · 锁定 {snap['locked_count']}）",
        ]
        if snap["last_message"]:
            lines.append(f"最近结果：{snap['last_time'] + ' · ' if snap['last_time'] else ''}{snap['last_message']}")
        if notice:
            lines.append(f"\n💡 {notice}")

        buttons = [
            [
                {
                    "text": "⏹ 停止任务" if running else "🚀 立即更新全部",
                    "callback_data": self._menu_callback("stop" if running else "run_all"),
                },
                {
                    "text": "🎨 切换风格",
                    "callback_data": self._menu_callback("styles_1"),
                },
            ],
            [
                {
                    "text": f"✨ {toggle_label}",
                    "callback_data": self._menu_callback("toggle_variant"),
                },
                {
                    "text": "📊 媒体库状态",
                    "callback_data": self._menu_callback("status"),
                },
            ],
            [
                {
                    "text": "🔄 刷新状态",
                    "callback_data": self._menu_callback("menu"),
                },
            ],
        ]
        kwargs: Dict[str, Any] = {
            "channel": channel,
            "title": "🎬 动态封面工坊控制台",
            "text": "\n".join(lines),
            "userid": userid,
            "buttons": buttons,
        }
        if source is not None:
            kwargs["source"] = source
        if original_message_id is not None:
            kwargs["original_message_id"] = original_message_id
        if original_chat_id is not None:
            kwargs["original_chat_id"] = original_chat_id
        self.post_message(**kwargs)

    def _send_style_picker_menu(
        self,
        channel: Any,
        userid: Any,
        page: int = 1,
        *,
        source: Any = None,
        original_message_id: Any = None,
        original_chat_id: Any = None,
    ) -> None:
        """发送 16 款封面风格分页选择器（每页 8 款，2 列×4 行）。"""
        page = 2 if page == 2 else 1
        variant, current_idx = self._get_cover_style_parts(self._cover_style)
        entries = list(STYLE_CATALOG[8:] if page == 2 else STYLE_CATALOG[:8])
        buttons: List[List[Dict[str, str]]] = []
        for i in range(0, len(entries), 2):
            row = []
            for entry in entries[i : i + 2]:
                mark = "✓ " if entry.index == current_idx else ""
                row.append({
                    "text": f"{mark}{entry.index:02d} {entry.name}",
                    "callback_data": self._menu_callback(f"set_style_{entry.index}"),
                })
            buttons.append(row)
        nav_row = [
            {
                "text": "◀ 上一页 (01–08)" if page == 2 else "下一页 (09–16) ▶",
                "callback_data": self._menu_callback("styles_1" if page == 2 else "styles_2"),
            },
            {
                "text": "🔙 返回主菜单",
                "callback_data": self._menu_callback("menu"),
            },
        ]
        buttons.append(nav_row)
        kwargs: Dict[str, Any] = {
            "channel": channel,
            "title": f"🎨 选择默认封面风格（第 {page}/2 页）",
            "text": f"当前：{current_idx:02d} {style_info(current_idx).name} · {'动态' if variant == 'animated' else '静态'}\n点击下方风格立即生效：",
            "userid": userid,
            "buttons": buttons,
        }
        if source is not None:
            kwargs["source"] = source
        if original_message_id is not None:
            kwargs["original_message_id"] = original_message_id
        if original_chat_id is not None:
            kwargs["original_chat_id"] = original_chat_id
        self.post_message(**kwargs)

    @eventmanager.register(EventType.PluginAction)
    def update_covers(self, event: Event) -> None:
        if not event or not event.event_data:
            return
        action = event.event_data.get("action")
        if action not in ("update_covers", "cover_menu"):
            return
        channel = event.event_data.get("channel")
        source = event.event_data.get("source")
        user = event.event_data.get("user")
        if action == "cover_menu":
            self._send_interactive_menu(channel, user, source=source)
            return
        if not self._enabled:
            self.post_message(channel=channel, title="媒体库封面插件未启用", userid=user)
            return
        self.post_message(channel=channel, title="开始更新媒体库封面 ...", userid=user)

        def run():
            tips = self._orchestrator.update_all_libraries(send_notification=False)
            self.post_message(channel=channel, title=tips, userid=user)

        threading.Thread(target=run, name=f"{self._instance_id()}-Command", daemon=True).start()

    @eventmanager.register(getattr(EventType, "MessageAction", "message.action"))
    def handle_message_action(self, event: Event) -> None:
        """响应 Telegram / Slack 等渠道的内联按钮回调（官方 FAQ #14）。"""
        if not event or not event.event_data:
            return
        event_data = event.event_data
        plugin_id = event_data.get("plugin_id")
        if plugin_id not in (self._instance_id(), self.__class__.__name__):
            return
        text = str(event_data.get("text") or "").strip()
        channel = event_data.get("channel")
        source = event_data.get("source")
        userid = event_data.get("userid")
        orig_msg_id = event_data.get("original_message_id")
        orig_chat_id = event_data.get("original_chat_id")
        ctx = {
            "source": source,
            "original_message_id": orig_msg_id,
            "original_chat_id": orig_chat_id,
        }

        if text == "menu":
            self._send_interactive_menu(channel, userid, **ctx)
            return
        if text in ("styles_1", "styles_2"):
            self._send_style_picker_menu(channel, userid, page=2 if text == "styles_2" else 1, **ctx)
            return
        if text.startswith("set_style_"):
            raw_idx = text.replace("set_style_", "", 1)
            if raw_idx.isdigit() and 1 <= int(raw_idx) <= STYLE_COUNT:
                idx = int(raw_idx)
                variant, _ = self._get_cover_style_parts(self._cover_style)
                self._save_target_style("", f"{variant}_{idx}")
                self._send_interactive_menu(
                    channel,
                    userid,
                    notice=f"已将默认风格切换为 {idx:02d} {style_info(idx).name}",
                    **ctx,
                )
            return
        if text == "toggle_variant":
            variant, idx = self._get_cover_style_parts(self._cover_style)
            new_v = "static" if variant == "animated" else "animated"
            self._save_target_style("", f"{new_v}_{idx}")
            self._send_interactive_menu(
                channel,
                userid,
                notice=f"已切换为{'静态高清' if new_v == 'static' else '动态'}模式",
                **ctx,
            )
            return
        if text == "stop":
            _ok, msg = self.stop_task()
            self._send_interactive_menu(channel, userid, notice=msg, **ctx)
            return
        if text == "status":
            snap = self.get_widget_context()
            libs = snap["recent_libs"]
            if libs:
                rows = [
                    f"• {item['name']}：{item['badge']}" + (f"（{item['style']}）" if item.get("style") else "")
                    for item in libs[:12]
                ]
                body = "\n".join(rows)
            else:
                body = "暂未发现已连接的媒体库，请在插件中配置媒体服务器。"
            buttons = [
                [
                    {"text": "🚀 立即更新全部", "callback_data": self._menu_callback("run_all")},
                    {"text": "🔙 返回主菜单", "callback_data": self._menu_callback("menu")},
                ]
            ]
            kwargs: Dict[str, Any] = {
                "channel": channel,
                "title": f"📊 媒体库封面状态（共 {snap['total_libs']} 个）",
                "text": body,
                "userid": userid,
                "buttons": buttons,
            }
            if source is not None:
                kwargs["source"] = source
            if orig_msg_id is not None:
                kwargs["original_message_id"] = orig_msg_id
            if orig_chat_id is not None:
                kwargs["original_chat_id"] = orig_chat_id
            self.post_message(**kwargs)
            return
        if text == "run_all":
            if not self._enabled:
                self._send_interactive_menu(channel, userid, notice="插件未启用，请先在插件页开启", **ctx)
                return
            if self._orchestrator.is_running():
                self._send_interactive_menu(channel, userid, notice="已有更新任务正在执行，请稍候", **ctx)
                return
            self._send_interactive_menu(channel, userid, notice="已启动后台封面批量更新，完成后自动通知", **ctx)

            def _run_menu_update():
                tips = self._orchestrator.update_all_libraries(send_notification=False)
                self.post_message(channel=channel, title="动态封面工坊", text=tips, userid=userid)

            threading.Thread(target=_run_menu_update, name=f"{self._instance_id()}-MenuCmd", daemon=True).start()

    @eventmanager.register(EventType.TransferComplete)
    def update_library_cover(self, event: Event) -> None:
        if not self._enabled or not self._transfer_monitor or not event or not event.event_data:
            return
        mediainfo: MediaInfo = event.event_data.get("mediainfo")
        if not mediainfo:
            return
        self._orchestrator.schedule_monitor(
            f"transfer:{mediainfo.title_year}", lambda: self._orchestrator.handle_transfer(mediainfo)
        )

    @eventmanager.register(EventType.WebhookMessage)
    def update_library_cover_webhook(self, event: Event) -> None:
        if not self._enabled or not self._transfer_monitor:
            return
        event_info = getattr(event, "event_data", None)
        if not event_info:
            return
        if isinstance(event_info, dict):
            event_type = event_info.get("event")
            get_value = event_info.get
        else:
            event_type = getattr(event_info, "event", None)
            get_value = lambda k, d=None: getattr(event_info, k, d)
        if event_type != "library.new":
            return
        server = get_value("server_name")
        item_id = get_value("item_id")
        if not server or not item_id or not self._servers or server not in self._servers:
            return
        item_name = get_value("item_name")
        self._orchestrator.schedule_monitor(
            f"webhook:{server}:{item_id}",
            lambda: self._orchestrator.handle_webhook(server, item_id, item_name),
        )
