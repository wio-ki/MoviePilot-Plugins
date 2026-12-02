"""
动态封面工坊（MediaCoverGenerator）MoviePilot V3 主插件入口。

职责：
- 生命周期管理（init_plugin / stop_service）与宿主调度器接入（add_plugin_once_job）；
- 扩展点声明（Vue 联邦、侧栏入口、AgentPet、Agent Tools、工作流动作、仪表盘与三端桌面小组件）；
- 强类型 OpenAPI 路由注册与实时 SSE 事件流；
- 封面生成、入库监控与预览任务编排。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import mimetypes
import os
import random
import re
import secrets
import shutil
import threading
import time
from collections import defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import yaml
from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse

from app import schemas
from app.chain.mediaserver import MediaServerChain
from app.schemas.types import EventType, NotificationType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.media import MediaInfo
from app.sdk.network import RequestUtils
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper

from app.plugins.mediacovergenerator.agent_tools import build_agent_tools
from app.plugins.mediacovergenerator.events_stream import WorkshopEventBroker
from app.plugins.mediacovergenerator.models import (
    ActionResultData,
    AgentPetStateData,
    FormLibrariesData,
    FormMetaData,
    LibraryOverrideItem,
    LibraryOverrideRequest,
    StateData,
    TaskStateData,
    UploadResultData,
)
from app.plugins.mediacovergenerator.security import verify_plugin_resource_access
from app.plugins.mediacovergenerator.services.fonts import AUTO_FONT, FontService, download_strategies
from app.plugins.mediacovergenerator.services.media_source import (
    ANIME_LIBRARY,
    EMBY_COMPATIBLE_TYPES,
    LIVE_TV_TYPE,
    SELECTION_POOL_FACTOR,
    SELECTION_POOL_MAX,
    STALE_EPISODE_BATCHES,
    SUPPORTED_SERVER_TYPES,
    SERVER_TYPE_NAMES,
    CandidateSelector,
    api_root,
    clear_numbered_images,
    get_all_libraries,
    get_server_libraries,
    image_sets,
    parse_title_config,
    path_is_under,
    set_library_image,
    title_config_from_libraries,
)
from app.plugins.mediacovergenerator.services.storage import (
    COVER_NAME_PATTERN,
    HISTORY_PAGE_SIZE,
    CoverStorageService,
)
from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, apply_overrides, style_info
from app.plugins.mediacovergenerator.style.covers import create_cover
from app.plugins.mediacovergenerator.style.framing import IMAGE_EXTENSIONS
from app.plugins.mediacovergenerator.ui import (
    PAGE_TABS,
    STYLE_COUNT,
    TITLE_EXAMPLE,
    build_form,
    build_page,
    default_form_model,
    node,
    style_label,
)
from app.plugins.mediacovergenerator.ui_presets import TYPOGRAPHY_PRESETS
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig
from app.plugins.mediacovergenerator.utils.performance_helper import memory_efficient_operation
from app.plugins.mediacovergenerator.widgets import PRIMARY_WIDGET_KEY, build_widget_meta, build_widget_snapshot
from app.plugins.mediacovergenerator.workflows import build_workflow_actions

STATIC_STYLES = {f"static_{index}" for index in range(1, STYLE_COUNT + 1)}
ANIMATED_STYLES = {f"animated_{index}" for index in range(1, STYLE_COUNT + 1)}
ALL_STYLES = STATIC_STYLES | ANIMATED_STYLES
EXAMPLE_BASE_URL = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/images/"
EXAMPLE_NAME_PATTERN = re.compile(r"^(?:style_(\d{1,2})(?:_motion)?|type_[a-z]{2,16})\.webp$")
ANIMATION_RESOLUTIONS = ("320x180", "400x225", "480x270")
DEFAULT_ANIMATION_RESOLUTION = "400x225"
PREVIEW_SIZE = (480, 270)
LIBRARY_CACHE_SECONDS = 120
VALID_SORT_OVERRIDES = frozenset({"", "Random", "DateCreated", "PremiereDate"})
ONCE_JOB_UPDATE = "update_once"
ONCE_JOB_MONITOR = "monitor_flush"


@lru_cache(maxsize=4)
def _kada_data_url(image_path: str, size: int) -> Optional[str]:
    """将内置宠物头像缩略编码为 data URL，供 Web 与三端 App 形象选择器/头像无鉴权直出显示。"""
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
            raw = source_path.read_bytes()
            return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
        except OSError:
            return None


class MediaCoverGenerator(_PluginBase):
    """动态封面工坊 MoviePilot V3 插件主类。"""

    plugin_name = "动态封面工坊"
    plugin_desc = "自带智能助手「咔嗒」可 AI 一键全权操作，无需手动点选；16 款 GIF 动态封面风格，支持 Emby/Jellyfin"
    plugin_icon = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/icons/animated-cover.png"
    plugin_version = "2.7.0"
    plugin_author = "Kioo"
    author_url = "https://github.com/wio-ki"
    plugin_config_prefix = "mediacovergenerator_"
    plugin_order = 2
    auth_level = 1

    # 默认属性声明
    mschain: Optional[MediaServerChain] = None
    mediaserver_helper: Optional[MediaServerHelper] = None
    _enabled = False
    _update_now = False
    _transfer_monitor = True
    _notify = False
    _cron: Optional[str] = None
    _delay = 60
    _rotate_style = False
    _show_sidebar_nav = False
    _servers: Optional[Dict[str, Any]] = None
    _selected_servers: List[str] = []
    _all_libraries: List[Dict[str, str]] = []
    _include_libraries: List[str] = []
    _sort_by = "Random"
    _monitor_sort = ""
    _covers_output = ""
    _covers_input = ""
    _preview_mode = False
    _zh_font_url = ""
    _en_font_url = ""
    _zh_font_path = ""
    _en_font_path = ""
    _title_config = ""
    _cover_style = "animated_1"
    _cover_style_base = "static_1"
    _cover_style_variant = "animated"
    _library_styles: Dict[str, str] = {}
    _library_overrides: Dict[str, Dict[str, Any]] = {}
    _style_target = ""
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
    _custom_width = 1920
    _custom_height = 1080
    _resolution_config: Optional[ResolutionConfig] = None
    _animation_duration = 12
    _animation_fps = 15
    _animation_resolution = DEFAULT_ANIMATION_RESOLUTION
    _animation_reduce_colors = "medium"
    _animation_image_count = 6
    _clean_images = False
    _clean_fonts = False
    _save_recent_covers = True
    _zspace_scheduled_local = False
    _covers_history_limit_per_library = 10
    _covers_page_history_limit = 50
    _page_tab = "style"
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
        self._monitor_lock = threading.Lock()
        self._monitor_pending: Dict[str, Any] = {}
        self._monitor_batch_updated: set = set()
        self._example_lock = threading.Lock()
        self._example_downloads: set = set()
        self._example_failures: Dict[str, float] = {}
        self._library_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
        self._server_retry_at = 0.0
        self._history_visible = HISTORY_PAGE_SIZE
        self._clean_armed = ""
        self._broker = WorkshopEventBroker()
        self._plugin_dir = Path(__file__).parent
        self._fonts: Optional[FontService] = None
        self._storage: Optional[CoverStorageService] = None

    # ------------------------------------------------------------------
    # 生命周期与配置初始化
    # ------------------------------------------------------------------

    def init_plugin(self, config: Optional[dict] = None) -> None:
        """读取并校验配置，初始化领域服务；支持重复调用且无后台线程残留。"""
        self.stop_service()
        self._broker.reset()
        self.mschain = MediaServerChain()
        self.mediaserver_helper = MediaServerHelper()
        self._servers = {}
        self._all_libraries = []
        self._library_cache = {}
        self._server_retry_at = 0.0
        self._monitor_sort = ""
        if not self._update_lock.locked():
            self._current_updating_items.clear()
            self._event.clear()

        data_path = self.get_data_path()
        (data_path / "input").mkdir(parents=True, exist_ok=True)
        self._covers_path = data_path / "input"
        self._fonts = FontService(data_path, self._plugin_dir)
        self._storage = CoverStorageService(data_path, self._plugin_dir)

        self._library_styles = self._load_library_styles()
        self._library_overrides = self._load_library_overrides()
        self._zspace_scheduled_local = bool((config or {}).get("zspace_scheduled_local", False))

        if config:
            self._enabled = config.get("enabled")
            self._update_now = config.get("update_now")
            self._transfer_monitor = config.get("transfer_monitor")
            self._notify = bool(config.get("notify", False))
            self._cron = config.get("cron")
            self._rotate_style = bool(config.get("rotate_style", False))
            self._show_sidebar_nav = bool(config.get("show_sidebar_nav", False))
            self._delay = config.get("delay")
            self._selected_servers = config.get("selected_servers")
            self._include_libraries = config.get("include_libraries")
            self._sort_by = config.get("sort_by")
            self._covers_output = config.get("covers_output")
            self._covers_input = config.get("covers_input")
            self._title_config = config.get("title_config")
            self._zh_font_url = config.get("zh_font_url")
            self._en_font_url = config.get("en_font_url")
            self._zh_font_path = config.get("zh_font_path")
            self._en_font_path = config.get("en_font_path")
            self._cover_style = config.get("cover_style", "animated_1")

            if not config.get("style_naming_v2"):
                self._cover_style = {
                    "single_1": "static_1",
                    "single_2": "static_2",
                    "multi_1": "static_3",
                }.get(self._cover_style, self._cover_style)

            default_base, default_variant = self._resolve_cover_style_ui(self._cover_style)
            self._cover_style_base = config.get("cover_style_base", default_base)
            self._cover_style_variant = config.get("cover_style_variant", default_variant)
            self._cover_style = self._compose_cover_style(self._cover_style_base, self._cover_style_variant)
            self._zh_font_size = config.get("zh_font_size")
            self._en_font_size = config.get("en_font_size")
            self._blur_size = self._to_number(config.get("blur_size"), 50, int)
            self._color_ratio = self._to_number(config.get("color_ratio"), 0.8, float)
            self._use_primary = config.get("use_primary", "auto")
            self._zh_font_custom = config.get("zh_font_custom") or ""
            self._en_font_custom = config.get("en_font_custom") or ""
            self._zh_font_preset = config.get("zh_font_preset", AUTO_FONT)
            self._en_font_preset = config.get("en_font_preset", AUTO_FONT)
            self._zh_font_offset = config.get("zh_font_offset")
            self._title_spacing = config.get("title_spacing")
            self._en_line_spacing = config.get("en_line_spacing")
            self._zh_letter_spacing = config.get("zh_letter_spacing")
            self._en_letter_spacing = config.get("en_letter_spacing")
            self._title_scale = self._to_number(config.get("title_scale"), 1.0, float)
            self._resolution = config.get("resolution", "720p")
            self._custom_width = config.get("custom_width", 1920)
            self._custom_height = config.get("custom_height", 1080)
            self._animation_duration = self._clamp_value(
                self._to_number(config.get("animation_duration"), 12, int), 1, 60, 12, "animation_duration", int
            )
            self._animation_fps = self._clamp_value(
                self._to_number(config.get("animation_fps"), 15, int), 1, 30, 15, "animation_fps", int
            )
            self._animation_resolution = config.get("animation_resolution", DEFAULT_ANIMATION_RESOLUTION)
            reduce_colors = config.get("animation_reduce_colors", "medium")
            if isinstance(reduce_colors, bool):
                self._animation_reduce_colors = "medium" if reduce_colors else "off"
            elif reduce_colors in ("off", "medium", "strong"):
                self._animation_reduce_colors = reduce_colors
            else:
                self._animation_reduce_colors = "medium"
            self._animation_image_count = config.get("animation_image_count", config.get("animated_2_image_count", 6))
            self._clean_images = bool(config.get("clean_images", False))
            self._clean_fonts = bool(config.get("clean_fonts", False))
            self._save_recent_covers = bool(config.get("save_recent_covers", True))
            self._covers_history_limit_per_library = self._clamp_value(
                config.get("covers_history_limit_per_library", 10), 1, 100, 10, "covers_history_limit_per_library", int
            )
            self._covers_page_history_limit = self._clamp_value(
                config.get("covers_page_history_limit", 50), 1, 500, 50, "covers_page_history_limit", int
            )

        self._enabled = bool(self._enabled)
        self._transfer_monitor = bool(self._transfer_monitor)
        if isinstance(self._selected_servers, str):
            self._selected_servers = [self._selected_servers] if self._selected_servers.strip() else []
        if not isinstance(self._selected_servers, (list, tuple)):
            self._selected_servers = []
        self._selected_servers = list(
            dict.fromkeys(name for name in self._selected_servers if isinstance(name, str) and name.strip())
        )
        self._include_libraries = list(self._include_libraries or [])
        try:
            self._delay = max(0, int(self._delay or 0))
        except (TypeError, ValueError):
            self._delay = 60

        if self._resolution not in ("1080p", "720p", "480p"):
            self._resolution = "720p"
        if self._animation_resolution not in ANIMATION_RESOLUTIONS:
            self._animation_resolution = DEFAULT_ANIMATION_RESOLUTION
        self._animation_image_count = self._clamp_value(
            self._animation_image_count, 3, 12, 6, "animation_image_count", int
        )
        self._bg_color_mode = (config or {}).get("bg_color_mode", "auto")
        self._custom_bg_color = (config or {}).get("custom_bg_color", "")

        valid_fonts = {spec["value"] for spec in self._fonts.get_presets(resolve_files=False)[0]}
        if self._zh_font_preset not in valid_fonts:
            self._zh_font_preset = AUTO_FONT
        if self._en_font_preset not in valid_fonts:
            self._en_font_preset = AUTO_FONT

        typography_migrated = bool(config) and not config.get("covers_v3") and self._migrate_redesign(config)
        if config and not config.get("covers_v5"):
            typography_migrated = self._reset_typography()
        if config and not config.get("covers_v6"):
            self._use_primary = "auto"
            typography_migrated = True

        _, self._title_config_error = parse_title_config(self._title_config or "")

        try:
            self._resolution_config = ResolutionConfig(self._resolution)
        except Exception:
            self._resolution_config = ResolutionConfig("720p")

        if self._selected_servers:
            self._refresh_missing_servers()
            self._all_libraries = []
            for server, service in (self._servers or {}).items():
                try:
                    if not service.instance.is_inactive():
                        self._all_libraries.extend(get_all_libraries(server, service))
                    else:
                        logger.info(f"媒体服务器 {server} 未连接")
                except Exception as error:
                    logger.warning(f"读取媒体服务器 {server} 的媒体库失败: {error}")
            for server in self._servers or {}:
                libraries = [item for item in self._all_libraries if item["server"] == server]
                if libraries:
                    self._library_cache[server] = (time.monotonic(), libraries)
            missing = [name for name in self._selected_servers if name not in (self._servers or {})]
            logger.info(
                f"已选择媒体服务器 {'、'.join(self._servers or {}) or '无'}，读取到 {len(self._all_libraries)} 个媒体库"
                + (f"；{'、'.join(missing)} 在 MoviePilot 中找不到或未启用" if missing else "")
                + ("" if self._enabled else "；插件未启用")
            )
        else:
            hint = self._server_hint()
            logger.info(f"未选择媒体服务器：{hint}" if hint else "未选择媒体服务器，请在插件设置的「基础」页选择并保存")

        cleanup_triggered = False
        if self._clean_images:
            self._storage.clean_generated_images(Path(self._covers_path), self._covers_output or "")
            self._clean_images = False
            cleanup_triggered = True
        if self._clean_fonts:
            self._fonts.clean_downloaded_fonts()
            self._zh_font_path = ""
            self._en_font_path = ""
            self._clean_fonts = False
            cleanup_triggered = True
        if cleanup_triggered or typography_migrated:
            self._update_config()

        if self._update_now:
            self._update_now = False
            self._update_config()
            queued = self._schedule_once_job(
                ONCE_JOB_UPDATE,
                self._update_all_libraries,
                "动态封面工坊立即更新",
                delay_seconds=3,
            )
            if queued:
                logger.info("媒体库封面更新服务已加入宿主调度器，3 秒后立即运行一次")
            else:
                threading.Thread(
                    target=self._update_all_libraries,
                    name=f"{self.__class__.__name__}-Once",
                    daemon=True,
                ).start()

    def stop_service(self) -> None:
        """停止后台任务、取消宿主一次性调度任务并释放 SSE 连接。"""
        try:
            if self._update_lock.locked():
                self._event.set()
            with self._monitor_lock:
                self._monitor_pending.clear()
            for job_id in (ONCE_JOB_UPDATE, ONCE_JOB_MONITOR):
                try:
                    scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, job_id)
                except Exception:
                    pass
            self._broker.close()
        except Exception as error:
            logger.error(f"停止动态封面工坊服务失败: {error}")

    def _schedule_once_job(self, job_id: str, func, name: str, delay_seconds: float) -> bool:
        """委托宿主调度器注册一次性/防抖任务，同一 job_id 重复触发自动合并覆盖。"""
        try:
            return bool(
                scheduler_sdk.add_plugin_once_job(
                    self.__class__.__name__,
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
    # V3 扩展点声明
    # ------------------------------------------------------------------

    def get_state(self) -> bool:
        return bool(self._enabled)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/update_covers",
                "event": EventType.PluginAction,
                "desc": "更新媒体库封面",
                "category": "",
                "data": {"action": "update_covers"},
            }
        ]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        entry = Path(__file__).parent / "dist" / "assets" / "remoteEntry.js"
        if entry.is_file():
            return "vue", "dist/assets"
        return "vuetify", ""

    def get_sidebar_nav(self) -> List[Dict[str, Any]]:
        if not self._enabled or not self._show_sidebar_nav:
            return []
        if self.get_render_mode()[0] != "vue":
            return []
        return [
            {
                "nav_key": "main",
                "title": self.plugin_name,
                "icon": "mdi-palette-swatch-outline",
                "section": "organize",
                "permission": "manage",
                "order": 60,
            }
        ]

    def get_agent_pets(self) -> List[Dict[str, Any]]:
        """注册「咔嗒」舞台助手形象；preview/avatar 使用缓存内联 data URL，兼容 Web 与三端 App 形象选择器。"""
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
        """启用时为 AI 智能助手注册封面工坊查询、换风格与触发生成工具。"""
        if not self._enabled:
            return []
        try:
            return build_agent_tools(self.__class__.__name__)
        except Exception as error:
            logger.debug(f"注册动态封面工坊智能体工具失败：{error}")
            return []

    def get_actions(self) -> List[Dict[str, Any]]:
        """注册 MoviePilot 原生工作流动作节点。"""
        return build_workflow_actions(self)

    def get_service(self) -> List[Dict[str, Any]]:
        """注册定时更新与停止任务服务（ID 按运行实例隔离，兼容 V3 虚拟分身）。"""
        instance_id = self.__class__.__name__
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
        services.append({
            "id": f"{instance_id}.StopTask",
            "name": "停止当前封面更新任务",
            "trigger": None,
            "func": self.stop_task,
            "kwargs": {},
        })
        return services

    def get_dashboard_meta(self) -> Optional[List[Dict[str, str]]]:
        """仪表盘元信息：键名统一为 overview 以对齐桌面小组件，避免 App 桌面目录出现重复条目。"""
        return [{"key": PRIMARY_WIDGET_KEY, "name": "动态封面工坊"}]

    def get_dashboard(
        self, key: str = PRIMARY_WIDGET_KEY, **kwargs
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], Optional[List[dict]]]]:
        if key not in ("", PRIMARY_WIDGET_KEY, "kada"):
            return None
        if self.get_render_mode()[0] == "vue":
            return (
                {"cols": 12, "md": 6, "lg": 4},
                {
                    "refresh": 20,
                    "border": True,
                    "title": "动态封面工坊",
                    "subtitle": "媒体库动态封面",
                },
                None,
            )
        _variant, index = self._get_cover_style_parts(self._cover_style)
        info = style_info(index)
        task = self._snapshot_task()
        last_time, _ = self._run_summary()
        lines = [f"当前风格 · {info.name}", f"{len(self._all_libraries or [])} 个媒体库"]
        if task.get("running"):
            lines.append(f"正在生成 {int(task.get('done') or 0)}/{int(task.get('total') or 0)}")
        elif last_time:
            lines.append(f"上次更新 {last_time}")
        elements = [
            node(
                "div",
                cls="d-flex align-center ga-3",
                content=[
                    node(
                        "img",
                        src=self._static_example_url(f"style_{index}.webp"),
                        alt=info.name,
                        width=120,
                        style="width:120px;border-radius:8px;flex-shrink:0",
                    ),
                    node("div", cls="text-caption", content=[node("div", text=line) for line in lines]),
                ],
            )
        ]
        return (
            {"cols": 12, "md": 6, "lg": 4},
            {"refresh": 20, "border": True, "title": "动态封面工坊", "subtitle": "媒体库动态封面"},
            elements,
        )

    def get_widgets(self) -> List[Dict[str, Any]]:
        return build_widget_meta(self)

    def get_widget_data(self, key: str = PRIMARY_WIDGET_KEY) -> Optional[Dict[str, Any]]:
        return build_widget_snapshot(self, key)

    def get_widget_context(self) -> Dict[str, Any]:
        """供桌面小组件投影使用的结构化运行摘要。"""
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

    # ------------------------------------------------------------------
    # 动态 API 声明（强类型 OpenAPI + 受鉴权资源与 SSE 流）
    # ------------------------------------------------------------------

    def get_api(self) -> List[Dict[str, Any]]:
        """注册全部强类型 JSON API、受鉴权资源流与 SSE 进度流。"""
        post_actions = [
            ("/clean_images", self.api_clean_images, "立即清理封面图片缓存"),
            ("/clean_fonts", self.api_clean_fonts, "立即清理字体缓存"),
            ("/delete_saved_cover", self.api_delete_saved_cover, "删除一张已保存封面"),
            ("/apply_saved_cover", self.api_apply_saved_cover, "将指定历史封面重新应用到媒体库"),
            ("/generate_now", self.api_generate_now, "在后台生成媒体库封面"),
            ("/stop_task", self.api_stop_task, "停止正在运行的生成任务"),
            ("/refresh", self.api_refresh, "刷新详情页"),
            ("/history_more", self.api_history_more, "显示更多历史封面"),
            ("/set_cover_style", self.api_set_cover_style, "保存封面风格"),
            ("/select_style", self.api_select_style, "按序号选择封面风格"),
            ("/set_style_variant", self.api_set_style_variant, "切换静态或动态"),
            ("/style_target", self.api_style_target, "选择要设置风格的媒体库"),
            ("/clear_library_style", self.api_clear_library_style, "让媒体库恢复跟随默认风格"),
            ("/reset_library_styles", self.api_reset_library_styles, "让全部媒体库恢复跟随默认风格"),
            ("/assign_styles", self.api_assign_styles, "按顺序分配媒体库动态风格"),
            ("/library_override", self.api_set_library_override, "更新单个媒体库的独立配置（排序/点缀色/锁定/素材目录）"),
            ("/generate_preview", self.api_generate_preview, "用媒体库的真实图片生成风格预览"),
            ("/clear_preview", self.api_clear_preview, "删除本地预览，恢复示例图"),
        ]
        result: List[Dict[str, Any]] = [
            {
                "path": path,
                "endpoint": endpoint,
                "methods": ["POST"],
                "auth": "bear",
                "response_model": schemas.Response[ActionResultData],
                "summary": summary,
            }
            for path, endpoint, summary in post_actions
        ]

        result.extend([
            {
                "path": "/state",
                "endpoint": self.api_state,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": schemas.Response[StateData],
                "response_model_exclude_unset": True,
                "summary": "获取封面工坊详情页状态",
            },
            {
                "path": "/task_state",
                "endpoint": self.api_task_state,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": schemas.Response[TaskStateData],
                "summary": "轮询封面生成实时进度",
            },
            {
                "path": "/agent_pet_state",
                "endpoint": self.api_agent_pet_state,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": schemas.Response[AgentPetStateData],
                "summary": "获取助手咔嗒的封面任务状态",
            },
            {
                "path": "/form_meta",
                "endpoint": self.api_form_meta,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": schemas.Response[FormMetaData],
                "response_model_exclude_unset": True,
                "summary": "获取封面工坊配置页元数据",
            },
            {
                "path": "/form_libraries",
                "endpoint": self.api_form_libraries,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": schemas.Response[FormLibrariesData],
                "summary": "获取媒体库选项及标题模板",
            },
            {
                "path": "/upload_material",
                "endpoint": self.api_upload_material,
                "methods": ["POST"],
                "auth": "bear",
                "response_model": schemas.Response[UploadResultData],
                "summary": "上传媒体库自定义素材图片",
            },
            {
                "path": "/upload_font",
                "endpoint": self.api_upload_font,
                "methods": ["POST"],
                "auth": "bear",
                "response_model": schemas.Response[UploadResultData],
                "summary": "上传自定义字体文件",
            },
            {
                "path": "/cover_file",
                "endpoint": self.api_saved_cover_image,
                "methods": ["GET"],
                "auth": "bear",
                "response_model": None,
                "response_class": FileResponse,
                "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "下载已保存封面原图",
            },
            {
                "path": "/saved_cover_image",
                "endpoint": self.api_saved_cover_image,
                "methods": ["GET"],
                "auth": "apikey",
                "response_model": None,
                "response_class": FileResponse,
                "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "按 API Key 获取已保存封面图片",
            },
            # SSE 实时事件流（宿主 Resource Cookie / Bearer 鉴权，不经 URL 传密钥）
            {
                "path": "/events",
                "endpoint": self.api_events,
                "methods": ["GET"],
                "allow_anonymous": True,
                "dependencies": [Depends(verify_plugin_resource_access)],
                "response_model": None,
                "response_class": StreamingResponse,
                "responses": {200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
                "summary": "实时推送任务进度与工坊状态变更（SSE）",
            },
            # 被动图片资源端点（Web 自动带 Resource Cookie，App 原生壳自动注入 Cookie + Bearer，告别静态 pet_token）
            {
                "path": "/example",
                "endpoint": self.api_example,
                "methods": ["GET"],
                "allow_anonymous": True,
                "dependencies": [Depends(verify_plugin_resource_access)],
                "response_model": None,
                "response_class": FileResponse,
                "responses": {200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "获取风格示例图",
            },
            {
                "path": "/thumb",
                "endpoint": self.api_thumb,
                "methods": ["GET"],
                "allow_anonymous": True,
                "dependencies": [Depends(verify_plugin_resource_access)],
                "response_model": None,
                "response_class": Response,
                "responses": {200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "获取历史封面缩略图",
            },
            {
                "path": "/cover_raw",
                "endpoint": self.api_cover_raw,
                "methods": ["GET"],
                "allow_anonymous": True,
                "dependencies": [Depends(verify_plugin_resource_access)],
                "response_model": None,
                "response_class": FileResponse,
                "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "获取历史封面原图预览",
            },
            {
                "path": "/local_preview",
                "endpoint": self.api_local_preview,
                "methods": ["GET"],
                "allow_anonymous": True,
                "dependencies": [Depends(verify_plugin_resource_access)],
                "response_model": None,
                "response_class": FileResponse,
                "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
                "summary": "获取本地生成的风格预览",
            },
        ])
        return result

    # ------------------------------------------------------------------
    # URL 与路径辅助（带 ?v={plugin_version} 命中宿主 immutable 强缓存）
    # ------------------------------------------------------------------

    def _api_prefix(self) -> str:
        plugin_id = getattr(self, "plugin_id", None) or self.__class__.__name__
        return f"plugin/{plugin_id}"

    def _source_plugin_slug(self) -> str:
        source = getattr(self, "plugin_source_id", None) or self.__class__.__name__
        return str(source).lower()

    def _static_example_base(self) -> str:
        return f"/api/v1/plugin/file/{self._source_plugin_slug()}/examples/"

    def _static_example_url(self, filename: str) -> str:
        return f"{self._static_example_base()}{filename}?v={quote(str(self.plugin_version), safe='')}"

    def _asset_base(self) -> str:
        return f"/api/v1/{self._api_prefix()}/example?v={quote(str(self.plugin_version), safe='')}&name="

    def _thumb_url(self, cover: Dict[str, Any], width: int) -> str:
        return f"/api/v1/{self._api_prefix()}/thumb?file={quote(cover['name'], safe='')}&w={width}&v={int(cover['mtime_ts'])}"

    def _cover_raw_url(self, cover: Dict[str, Any]) -> str:
        return f"/api/v1/{self._api_prefix()}/cover_raw?file={quote(cover['name'], safe='')}&v={int(cover['mtime_ts'])}"

    def _publish_event(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
        self._broker.publish(event_type, payload or self._task_state_dict())

    # ------------------------------------------------------------------
    # 配置与持久化辅助
    # ------------------------------------------------------------------

    @staticmethod
    def _to_number(value: Any, default: Any, cast_type: type) -> Any:
        if value is None or value == "":
            return default
        try:
            return cast_type(float(value)) if cast_type is int else cast_type(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _clamp_value(value: Any, minimum: Any, maximum: Any, default_value: Any, name: str, cast_type: type) -> Any:
        try:
            parsed = cast_type(value)
        except (ValueError, TypeError):
            logger.warning(f"{name} 配置值非法 ({value})，已回退默认值 {default_value}")
            return default_value
        return max(minimum, min(maximum, parsed))

    @staticmethod
    def _optional_number(value: Any) -> Optional[float]:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _compose_cover_style(base_style: str, variant: str) -> str:
        base = base_style if base_style in STATIC_STYLES else "static_1"
        mode = variant if variant in ("static", "animated") else "animated"
        suffix = base.split("_")[-1]
        return base if mode == "static" else f"animated_{suffix}"

    @staticmethod
    def _resolve_cover_style_ui(cover_style: str) -> Tuple[str, str]:
        if cover_style in ANIMATED_STYLES:
            return f"static_{cover_style.split('_')[-1]}", "animated"
        if cover_style in ALL_STYLES:
            return cover_style, "static"
        return "static_1", "animated"

    def _get_cover_style_parts(self, style: Optional[str] = None) -> Tuple[str, int]:
        raw = (style or self._cover_style or "animated_1").strip()
        variant = "animated" if raw.startswith("animated_") else "static"
        try:
            index = int(raw.split("_")[-1])
        except (TypeError, ValueError):
            index = 1
        return variant, max(1, min(STYLE_COUNT, index))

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
            sort_by = str(item.get("sort_by") or "").strip()
            if sort_by not in VALID_SORT_OVERRIDES:
                sort_by = ""
            entry = {
                "sort_by": sort_by,
                "bg_color": str(item.get("bg_color") or "").strip()[:64],
                "locked": bool(item.get("locked", False)),
                "custom_dir": str(item.get("custom_dir") or "").strip()[:512],
            }
            if any(entry.values()):
                clean[str(key)] = entry
        return clean

    def _get_library_override(self, key: str) -> Dict[str, Any]:
        item = self._library_overrides.get(key) or {}
        return {
            "sort_by": str(item.get("sort_by") or ""),
            "bg_color": str(item.get("bg_color") or ""),
            "locked": bool(item.get("locked", False)),
            "custom_dir": str(item.get("custom_dir") or ""),
        }

    def _save_library_override(self, key: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        sort_by = str(payload.get("sort_by") or "").strip()
        if sort_by not in VALID_SORT_OVERRIDES:
            sort_by = ""
        entry = {
            "sort_by": sort_by,
            "bg_color": str(payload.get("bg_color") or "").strip()[:64],
            "locked": bool(payload.get("locked", False)),
            "custom_dir": str(payload.get("custom_dir") or "").strip()[:512],
        }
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
        logger.info(f"【MediaCoverGenerator】媒体库 {key} 风格已设为: {style or '跟随默认'}")

    def _current_style(self) -> str:
        return self._run_style or self._cover_style

    def _current_index(self) -> int:
        try:
            return max(1, min(STYLE_COUNT, int(self._current_style().split("_")[-1])))
        except (TypeError, ValueError):
            return 1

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

    def _migrate_redesign(self, config: dict) -> bool:
        self._reset_typography()
        self._blur_size = 50
        self._color_ratio = 0.8
        if not self._use_primary:
            self._use_primary = "auto"
        if self._resolution == "480p":
            self._resolution = "720p"
            self._resolution_config = None
        if int(self._animation_duration) == 8 and int(self._animation_fps) == 24:
            self._animation_duration = 12
            self._animation_fps = 15
        return True

    def _update_config(self) -> None:
        self._cover_style = self._compose_cover_style(self._cover_style_base, self._cover_style_variant)
        self._animation_image_count = self._clamp_value(
            self._animation_image_count, 3, 12, 6, "animation_image_count[save]", int
        )
        self.update_config({
            "enabled": self._enabled,
            "update_now": self._update_now,
            "transfer_monitor": self._transfer_monitor,
            "notify": self._notify,
            "cron": self._cron,
            "rotate_style": self._rotate_style,
            "show_sidebar_nav": self._show_sidebar_nav,
            "delay": self._delay,
            "selected_servers": self._selected_servers,
            "include_libraries": self._include_libraries,
            "all_libraries": self._all_libraries,
            "sort_by": self._sort_by,
            "covers_output": self._covers_output,
            "covers_input": self._covers_input,
            "title_config": self._title_config,
            "zh_font_url": str(self._zh_font_url or ""),
            "en_font_url": str(self._en_font_url or ""),
            "zh_font_path": str(self._zh_font_path or ""),
            "en_font_path": str(self._en_font_path or ""),
            "cover_style": self._cover_style,
            "cover_style_base": self._cover_style_base,
            "cover_style_variant": self._cover_style_variant,
            "zh_font_size": self._zh_font_size,
            "en_font_size": self._en_font_size,
            "blur_size": self._blur_size,
            "color_ratio": self._color_ratio,
            "use_primary": self._use_primary,
            "zh_font_custom": self._zh_font_custom,
            "en_font_custom": self._en_font_custom,
            "zh_font_preset": self._zh_font_preset,
            "en_font_preset": self._en_font_preset,
            "zh_font_offset": self._zh_font_offset,
            "title_spacing": self._title_spacing,
            "en_line_spacing": self._en_line_spacing,
            "zh_letter_spacing": self._zh_letter_spacing,
            "en_letter_spacing": self._en_letter_spacing,
            "covers_v3": True,
            "covers_v5": True,
            "covers_v6": True,
            "title_scale": self._title_scale,
            "resolution": self._resolution,
            "animation_duration": self._animation_duration,
            "animation_fps": self._animation_fps,
            "animation_resolution": self._animation_resolution,
            "animation_reduce_colors": self._animation_reduce_colors,
            "animation_image_count": self._animation_image_count,
            "bg_color_mode": self._bg_color_mode,
            "custom_bg_color": self._custom_bg_color,
            "clean_images": self._clean_images,
            "clean_fonts": self._clean_fonts,
            "save_recent_covers": self._save_recent_covers,
            "zspace_scheduled_local": self._zspace_scheduled_local,
            "covers_history_limit_per_library": self._covers_history_limit_per_library,
            "covers_page_history_limit": self._covers_page_history_limit,
            "style_naming_v2": True,
        })

    # ------------------------------------------------------------------
    # API 端点实现
    # ------------------------------------------------------------------

    def _set_page_tab(self, tab: str) -> None:
        if tab in {item[0] for item in PAGE_TABS}:
            self._page_tab = tab

    def _confirm_clean(self, what: str) -> bool:
        if self._clean_armed != what:
            self._clean_armed = what
            return False
        self._clean_armed = ""
        return True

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

    async def api_events(self, request: Request):
        """SSE 实时事件流端点，向 Web 端即时推送进度和状态变更。"""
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

    def api_clean_images(self, tab: str = "", confirmed: bool = False) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self._confirm_clean("images"):
            return schemas.Response(success=True, message="", data=ActionResultData())
        try:
            removed = self._storage.clean_generated_images(Path(self._covers_path), self._covers_output or "")
            self._clean_images = False
            self._update_config()
            self._publish_event("state_changed", {"reason": "clean_images"})
            return schemas.Response(success=True, message=f"图片缓存清理完成（{removed} 项）", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】清理图片缓存失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"图片缓存清理失败: {error}")

    def api_clean_fonts(self, tab: str = "", confirmed: bool = False) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self._confirm_clean("fonts"):
            return schemas.Response(success=True, message="", data=ActionResultData())
        try:
            removed = self._fonts.clean_downloaded_fonts()
            self._zh_font_path = ""
            self._en_font_path = ""
            self._clean_fonts = False
            self._update_config()
            return schemas.Response(success=True, message=f"字体缓存清理完成（{removed} 项）", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】清理字体缓存失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"字体缓存清理失败: {error}")

    def api_delete_saved_cover(self, file: str = "", tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        try:
            target_file = self._storage.resolve_saved_cover_path(file, self._covers_output or "")
            if not target_file:
                return schemas.Response(success=False, message="文件不存在或不是插件生成的封面")
            target_file.unlink(missing_ok=True)
            self._publish_event("state_changed", {"reason": "delete_cover"})
            return schemas.Response(success=True, message="封面文件删除成功", data=ActionResultData())
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】删除封面文件失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"封面文件删除失败: {error}")

    def api_apply_saved_cover(
        self, file: str = "", library: str = "", tab: str = ""
    ) -> schemas.Response[ActionResultData]:
        """将历史封面文件一键重新上传应用到对应的媒体库。"""
        self._set_page_tab(tab)
        if not self._enabled:
            return schemas.Response(success=False, message="插件未启用，请先启用插件")
        target_file = self._storage.resolve_saved_cover_path(file, self._covers_output or "")
        if not target_file:
            return schemas.Response(success=False, message="历史封面文件不存在")
        if not self._servers:
            self._refresh_missing_servers()
        if not self._servers:
            return schemas.Response(success=False, message="当前没有已连接的媒体服务器")

        match = COVER_NAME_PATTERN.match(target_file.name)
        target_key = (library or "").strip()
        if not target_key and match:
            target_key = self._match_library_key_for_cover(match["library"] or "", match["owner"] or "") or ""
        found = self._find_library(target_key) if target_key else None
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
            lib_id = lib_obj.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else lib_obj.get("ItemId")
            self._record_library_result(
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
        self, library: str = "", tab: str = "", mode: str = "update"
    ) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        if mode not in ("update", "local", "retry"):
            return schemas.Response(success=False, message="未知的封面操作")
        if mode != "update" and not any(
            item["value"] == library and getattr((self._servers or {}).get(item["server"]), "type", "") == "zspace"
            for item in self._all_libraries
        ):
            return schemas.Response(success=False, message="请选择一个极空间媒体库")
        error = self._start_generation(library, mode=mode)
        return schemas.Response(
            success=not error,
            message=error or "封面生成任务已在后台启动",
            data=ActionResultData(library=library or None),
        )

    def _start_generation(self, library: str = "", prepare=None, mode: str = "update") -> str:
        with self._generation_lock:
            return self._prepare_generation(library, prepare, mode)

    def _prepare_generation(self, library: str, prepare, mode: str) -> str:
        if not self._enabled:
            return "插件未启用，请先在设置页启用插件并保存"
        if not self._selected_servers:
            return "未选择媒体服务器，请先在设置页选择并保存"
        if not self._servers:
            self._refresh_missing_servers()
        if not self._servers:
            return "已保存媒体服务器选择，但暂不可用，请检查 MoviePilot 媒体服务器设置"
        if self._is_running():
            return "已有封面生成任务正在运行"
        if prepare:
            prepare()
        self._event.clear()
        task = {"running": True, "total": 0, "done": 0, "current": ""}
        self._task = task
        self._publish_event("task_state")
        try:
            threading.Thread(
                target=self._run_in_background,
                args=((library or "").strip() or None, task, mode),
                name=f"{self.__class__.__name__}-Worker",
                daemon=True,
            ).start()
        except Exception:
            self._task = {"running": False}
            self._publish_event("task_state")
            raise
        logger.info(f"【MediaCoverGenerator】已启动后台生成，风格: {self._cover_style}，媒体库: {library or '全部'}")
        return ""

    def _run_in_background(self, library_key: Optional[str], task: Dict[str, Any], mode: str) -> None:
        try:
            self._update_all_libraries(library_key=library_key, mode=mode)
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】后台生成失败: {error}", exc_info=True)
        finally:
            if self._task is task:
                self._task = {"running": False}
                self._publish_event("task_state")

    def _is_running(self) -> bool:
        return self._update_lock.locked() or bool(self._task.get("running"))

    def api_reset_library_styles(self, tab: str = "", confirmed: bool = False) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self._confirm_clean("reset_styles"):
            return schemas.Response(success=True, message="", data=ActionResultData())
        count = len(self._library_styles)
        self._library_styles = {}
        self.save_data("library_styles", self._library_styles)
        self._style_target = ""
        self._publish_event("state_changed", {"reason": "reset_styles"})
        message = f"已让 {count} 个媒体库恢复跟随默认风格" if count else "没有单独设置风格的媒体库"
        return schemas.Response(success=True, message=message, data=ActionResultData())

    def api_assign_styles(
        self, tab: str = "", generate: bool = False, confirmed: bool = False
    ) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self._confirm_clean("assign_generate" if generate else "assign_styles"):
            return schemas.Response(success=True, message="", data=ActionResultData())
        if not self._all_libraries:
            return schemas.Response(success=False, message="还没有读取到媒体库，请先在设置中选择媒体服务器并保存")
        libraries = [item for item in self._all_libraries if self._in_batch(item["value"], item.get("type"))]

        def assign():
            styles = dict(self._library_styles)
            styles.update({item["value"]: f"animated_{idx % STYLE_COUNT + 1}" for idx, item in enumerate(libraries)})
            self.save_data("library_styles", styles)
            self._library_styles = styles
            logger.info(f"【MediaCoverGenerator】已按顺序给 {len(libraries)} 个媒体库分配动态风格")

        if generate:
            error = self._start_generation(prepare=assign)
            if error:
                return schemas.Response(success=False, message=error)
        else:
            assign()
            self._publish_event("state_changed", {"reason": "assign_styles"})
        message = f"已按 1 到 {STYLE_COUNT} 的顺序给 {len(libraries)} 个媒体库分配动态风格"
        return schemas.Response(
            success=True,
            message=message + ("，已开始生成" if generate else ""),
            data=ActionResultData(),
        )

    def api_set_library_override(self, payload: LibraryOverrideRequest) -> schemas.Response[ActionResultData]:
        """更新单个媒体库的独立覆写设置（选图排序、点缀色、锁定状态、自定义素材目录）。"""
        key = payload.library.strip()
        if payload.sort_by and payload.sort_by not in VALID_SORT_OVERRIDES:
            return schemas.Response(success=False, message="不支持的选图排序方式")
        saved = self._save_library_override(key, payload.model_dump())
        self._publish_event("state_changed", {"reason": "library_override", "library": key})
        return schemas.Response(
            success=True,
            message="已保存媒体库独立设置",
            data=ActionResultData(library=key, detail=json.dumps(saved, ensure_ascii=False)),
        )

    async def api_upload_material(
        self,
        library: str = Form(...),
        file: UploadFile = File(...),
    ) -> schemas.Response[UploadResultData]:
        """接收 Web/App 上传的自定义素材图片，落盘到该媒体库专属素材目录。"""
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
                    path=str(saved.parent),
                    filename=saved.name,
                    size=saved.stat().st_size,
                    library=lib_name,
                ),
            )
        except ValueError as error:
            return schemas.Response(success=False, message=str(error))
        except Exception as error:
            logger.error(f"上传自定义素材失败: {error}", exc_info=True)
            return schemas.Response(success=False, message=f"上传素材失败: {error}")

    async def api_upload_font(
        self,
        slot: str = Form("zh"),
        file: UploadFile = File(...),
    ) -> schemas.Response[UploadResultData]:
        """接收 Web/App 上传的自定义字体文件并验证保存至插件安全字体目录。"""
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

    def api_stop_task(self, tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        _, message = self.stop_task()
        return schemas.Response(success=True, message=message, data=ActionResultData())

    def api_refresh(self, tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        self._clean_armed = ""
        return schemas.Response(success=True, message="", data=ActionResultData())

    def api_history_more(self, tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        self._history_visible += HISTORY_PAGE_SIZE * 2
        return schemas.Response(success=True, message="", data=ActionResultData())

    def _apply_style(self, target_style: str) -> None:
        self._cover_style = target_style
        self._cover_style_base, self._cover_style_variant = self._resolve_cover_style_ui(target_style)
        self._update_config()
        logger.info(f"【MediaCoverGenerator】已保存封面风格: {target_style}")

    def api_set_cover_style(self, style: str = "", tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        target_style = (style or "").strip()
        if target_style not in ALL_STYLES:
            return schemas.Response(success=False, message=f"不支持的风格: {target_style}")
        self._apply_style(target_style)
        self._publish_event("state_changed", {"reason": "style", "style": target_style})
        return schemas.Response(success=True, message=f"已保存风格: {target_style}", data=ActionResultData())

    def _save_target_style(self, library: str, style: str) -> None:
        if library:
            self._set_library_style(library, style)
        else:
            self._apply_style(style)
        self._publish_event("state_changed", {"reason": "style", "library": library, "style": style})

    def api_select_style(self, index: int = 1, tab: str = "", library: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        try:
            key = (library or "").strip()
            self._style_target = key
            variant, _ = self._get_cover_style_parts(self._library_style(key))
            self._save_target_style(key, f"{variant}_{max(1, min(STYLE_COUNT, int(index)))}")
            return schemas.Response(success=True, message="风格已切换", data=ActionResultData())
        except Exception as error:
            return schemas.Response(success=False, message=f"选择风格失败: {error}")

    def api_set_style_variant(
        self, variant: str = "animated", tab: str = "", library: str = ""
    ) -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        try:
            key = (library or "").strip()
            self._style_target = key
            _, index = self._get_cover_style_parts(self._library_style(key))
            safe_variant = "static" if variant == "static" else "animated"
            self._save_target_style(key, f"{safe_variant}_{index}")
            return schemas.Response(success=True, message="已切换", data=ActionResultData())
        except Exception as error:
            return schemas.Response(success=False, message=f"切换失败: {error}")

    def api_style_target(self, library: str = "", tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        self._style_target = (library or "").strip()
        return schemas.Response(success=True, message="", data=ActionResultData())

    def api_clear_library_style(self, library: str = "", tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        self._set_library_style((library or "").strip(), None)
        self._publish_event("state_changed", {"reason": "clear_library_style", "library": library})
        return schemas.Response(success=True, message="已恢复跟随默认风格", data=ActionResultData())

    def api_generate_preview(self, library: str = "", tab: str = "") -> schemas.Response[ActionResultData]:
        """受 _generation_lock 保护的 16 款本地风格预览后台任务。"""
        self._set_page_tab(tab)
        with self._generation_lock:
            if not self._enabled:
                return schemas.Response(success=False, message="插件未启用，请先在设置页启用插件并保存")
            if not self._servers:
                self._refresh_missing_servers()
            if not self._servers:
                return schemas.Response(success=False, message="媒体服务器连接信息为空，请检查设置并保存后重试")
            if self._is_running():
                return schemas.Response(success=False, message="已有封面生成任务正在运行")
            self._event.clear()
            task = {"running": True, "total": STYLE_COUNT, "done": 0, "current": "准备预览素材"}
            self._task = task
            self._publish_event("task_state")
            try:
                threading.Thread(
                    target=self._run_preview,
                    args=((library or "").strip(), task),
                    name=f"{self.__class__.__name__}-Preview",
                    daemon=True,
                ).start()
            except Exception:
                self._task = {"running": False}
                self._publish_event("task_state")
                raise
        return schemas.Response(success=True, message="预览正在后台生成，不会改动媒体库封面", data=ActionResultData())

    def api_clear_preview(self, tab: str = "") -> schemas.Response[ActionResultData]:
        self._set_page_tab(tab)
        meta = self._local_preview_meta()
        if meta:
            shutil.rmtree(self._storage.preview_root() / meta["token"], ignore_errors=True)
        self.save_data("local_preview", {})
        self._publish_event("state_changed", {"reason": "clear_preview"})
        return schemas.Response(success=True, message="已恢复示例图", data=ActionResultData())

    # ------------------------------------------------------------------
    # 图片与资源端点（带安全鉴权与强缓存）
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
        with self._example_lock:
            if name in self._example_downloads or time.monotonic() < self._example_failures.get(name, 0):
                return
            self._example_downloads.add(name)
        try:
            threading.Thread(
                target=self._download_example,
                args=(name,),
                name=f"{self.__class__.__name__}-Example",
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
                        headers={"User-Agent": "MoviePilot-MediaCoverGenerator/3.0"},
                        proxies=proxies,
                        timeout=30,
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

    def api_thumb(self, file: str = "", w: str = "640", token: str = ""):
        del token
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

    def api_cover_raw(self, file: str = "", token: str = ""):
        del token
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

    def api_local_preview(self, token: str = "", index: int = 0, still: int = 0, webp: int = 0):
        meta = self._local_preview_meta()
        if not meta or not hmac.compare_digest(str(token), meta["token"]) or index not in meta["styles"]:
            return Response(status_code=404)
        extension, mime = (
            ("jpg", "image/jpeg")
            if still == 1
            else (("webp", "image/webp") if webp == 1 else ("gif", "image/gif"))
        )
        target = self._storage.preview_root() / meta["token"] / f"style_{index}.{extension}"
        if not target.is_file():
            return Response(status_code=404)
        return FileResponse(
            path=str(target),
            media_type=mime,
            headers={"Cache-Control": "private, max-age=86400, immutable"},
        )

    def api_agent_pet_state(self) -> schemas.Response[AgentPetStateData]:
        task = self._snapshot_task()
        _, last_message = self._run_summary()
        failed = re.search(r"失败\s*(\d+)", last_message or "")
        current = str(task.get("current") or "")
        return schemas.Response(
            success=True,
            message="",
            data=AgentPetStateData(
                enabled=bool(self._enabled),
                noServer=not self._selected_servers,
                running=bool(task.get("running")),
                done=int(task.get("done") or 0),
                total=int(task.get("total") or 0),
                failed=int(failed.group(1)) if failed else 0,
                style=style_info(self._current_index()).name,
                library=str(task.get("library") or ""),
                auto="（入库更新）" in current,
                ts=round(time.time(), 3),
            ),
        )

    # ------------------------------------------------------------------
    # 状态快照、表单元数据与 Agent / 工作流协作接口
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
        if not isinstance(meta, dict) or not meta.get("token") or not re.fullmatch(r"[\w-]+", str(meta["token"])):
            return None
        styles = [int(item) for item in meta.get("styles") or [] if isinstance(item, int) or str(item).isdigit()]
        if not styles or not (self._storage.preview_root() / meta["token"]).is_dir():
            return None
        return {**meta, "styles": styles}

    def _local_preview_context(self) -> Optional[Dict[str, Any]]:
        meta = self._local_preview_meta()
        if not meta:
            return None
        folder = self._storage.preview_root() / meta["token"]
        styles: Dict[str, Dict[str, Optional[str]]] = {}
        for index in meta["styles"]:
            still_path = folder / f"style_{index}.jpg"
            try:
                rev_still = still_path.stat().st_mtime_ns
            except OSError:
                continue
            asset_url = f"/api/v1/{self._api_prefix()}/local_preview?token={meta['token']}&index={index}"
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
        """尽量把历史封面安全匹配回对应的媒体库 key，用于“一键重新应用”。"""
        if cover_owner:
            for item in self._all_libraries:
                service = (self._servers or {}).get(item["server"])
                if not service:
                    continue
                lib_id = item["value"].split("-", 1)[-1]
                if self._cover_owner(service, lib_id) == cover_owner:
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
        limit = self._clamp_value(self._covers_page_history_limit, 1, 500, 50, "covers_page_history_limit", int)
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
                "key": key,
                "encoded_key": quote(key, safe=""),
                "zspace": getattr((self._servers or {}).get(library.get("server")), "type", "") == "zspace",
                "active": self._in_batch(key, library.get("type")),
                "status": status_map.get(key),
                "thumb": self._thumb_url(cover, 480) if cover else None,
                "raw_url": self._cover_raw_url(cover) if cover else None,
                "own_style": self._library_styles.get(key) or "",
                "override": self._get_library_override(key),
            }
            if entry_dict["own_style"]:
                own_variant, own_index = self._get_cover_style_parts(entry_dict["own_style"])
                entry_dict["own_variant"], entry_dict["own_index"] = own_variant, own_index
            libraries.append(entry_dict)

        style_target = self._style_target if any(item["key"] == self._style_target for item in libraries) else ""
        return {
            "libraries": libraries,
            "library_active": sum(1 for library in libraries if library["active"]),
            "style_target": style_target,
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
        return {"checks": self._page_checks(), "cache_images": image_cache, "cache_fonts": font_cache}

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
        self,
        *,
        history_limit_override: int = 0,
        summary_only: bool = False,
        include_preview: bool = True,
    ) -> Dict[str, Any]:
        if not summary_only and self._selected_servers and not self._servers:
            self._refresh_missing_servers()
        style_variant, style_index = self._get_cover_style_parts()
        page_tab = self._page_tab if self._page_tab in {item[0] for item in PAGE_TABS} else "style"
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
            "cron": self._cron or "",
            "anonymous": True,
            "local_preview": local_preview,
            "api_prefix": self._api_prefix(),
            "enabled": self._enabled,
            "warnings": self._page_warnings(),
            "style_index": style_index,
            "style_variant": style_variant,
            "style_count": STYLE_COUNT,
            "task": task,
            "page_tab": page_tab,
            "last_run_text": last_time,
            "last_result": last_message,
            "history_limit": self._covers_history_limit_per_library,
            "clean_armed": self._clean_armed,
            "styles": self._style_catalog_payload(),
            **library_view,
        }
        if not summary_only:
            visible = history_limit_override or self._history_visible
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
                    "style_count": STYLE_COUNT,
                })
                if include_config:
                    data["saved_config"] = self.get_config(getattr(self, "plugin_id", None)) or {}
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

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        if self.get_render_mode()[0] == "vue":
            return [], default_form_model()
        zh_font_items, en_font_items, _, _ = self._fonts.get_presets()
        libraries = self._libraries_for_form()
        library_items = [
            {"title": lib["name"], "value": lib["value"], "server": lib["server"]} for lib in libraries
        ]
        ctx = {
            "asset_base": self._asset_base(),
            "server_items": [{"title": c.name, "value": c.name} for c in self._server_configs()],
            "server_hint": self._server_hint() or "支持 Emby、Jellyfin 和极影视",
            "library_items_expr": "{{ %s.filter(item => (selected_servers || []).includes(item.server)) }}"
            % json.dumps(library_items, ensure_ascii=False),
            "title_from_libraries": title_config_from_libraries(libraries, existing=self._title_config or ""),
            "zh_font_items": zh_font_items,
            "en_font_items": en_font_items,
        }
        return build_form(ctx), default_form_model()

    def get_page(self) -> List[dict]:
        if self.get_render_mode()[0] == "vue":
            return []
        return build_page(self._build_page_state())

    # ------------------------------------------------------------------
    # 智能体工具 & 工作流动作入口
    # ------------------------------------------------------------------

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

    def agent_describe_status(
        self,
        *,
        include_styles: bool = True,
        include_config: bool = False,
        include_history: bool = False,
        include_typography_presets: bool = False,
        history_limit: int = 15,
    ) -> str:
        """供智能体工具阅读的自然语言结构化状态、配置、历史与目录摘要。"""
        variant, index = self._get_cover_style_parts()
        info = style_info(index)
        task = self._snapshot_task()
        last_time, last_message = self._run_summary()
        status_map = self.get_data("library_status") or {}
        preview_meta = self._local_preview_meta()
        lines = [
            f"插件状态：{'已启用' if self._enabled else '未启用'}（版本 v{self.plugin_version}）",
            f"默认风格：{index:02d} {info.name}（{'动态 GIF' if variant == 'animated' else '静态高清'}）",
            f"运行状态：{'生成中 ' + str(task.get('done', 0)) + '/' + str(task.get('total', 0)) + ' ' + str(task.get('library', '')) if task.get('running') else '空闲'}",
            f"本地 16 款风格预览：{'已生成（' + str(preview_meta.get('library', '')) + '）' if preview_meta else '无（使用默认示例图）'}",
        ]
        if last_time:
            lines.append(f"上次运行：{last_time} · {last_message}")
        if self._all_libraries:
            lines.append(f"\n媒体库列表（共 {len(self._all_libraries)} 个）：")
            for item in self._all_libraries:
                key = item["value"]
                own = self._library_styles.get(key)
                ov = self._get_library_override(key)
                st = status_map.get(key) or {}
                style_desc = style_label(*self._get_cover_style_parts(own)[::-1]) if own else "跟随默认"
                flags = []
                if not self._in_batch(key, item.get("type")):
                    flags.append("未纳入批量")
                if ov["locked"]:
                    flags.append("已锁定")
                if ov["sort_by"]:
                    flags.append(f"排序={ov['sort_by']}")
                if ov["bg_color"]:
                    flags.append(f"点缀色={ov['bg_color']}")
                if ov["custom_dir"]:
                    flags.append(f"素材目录={ov['custom_dir']}")
                flag_str = f" [{'、'.join(flags)}]" if flags else ""
                st_str = f" | 最近：{st.get('time', '')} {st.get('outcome', '')}" if st else ""
                lines.append(f"- {item.get('library') or item['name']}（{item['server']}）：{style_desc}{flag_str}{st_str}")
        else:
            lines.append("当前未发现已连接媒体库。")

        if include_config:
            avail_servers = [cfg.name for cfg in self._server_configs()] if hasattr(self, "_server_configs") else []
            lines.extend([
                "\n当前完整配置：",
                f"- 基础：已选服务器={self._selected_servers or '无'}（可用：{avail_servers or '无'}） | 定时Cron={self._cron or '未设置'} | 定时轮换风格={'开' if self._rotate_style else '关'} | 入库监控={'开' if self._transfer_monitor else '关'}(延迟{self._delay}s) | 完成通知={'开' if self._notify else '关'} | 侧栏入口={'开' if self._show_sidebar_nav else '关'} | 全局排序={self._sort_by} | 极空间定时仅本地={'开' if self._zspace_scheduled_local else '关'}",
                f"- 纳入批量库：{self._include_libraries or '全部启用媒体库'}",
                f"- 外观：静态分辨率={self._resolution} | 优先主图={self._use_primary} | 模糊半径={self._blur_size} | 色彩融合={self._color_ratio} | 背景色模式={self._bg_color_mode}({self._custom_bg_color or '自动'})",
                f"- 字体排版：中文预设={self._zh_font_preset} | 英文预设={self._en_font_preset} | 自定义中/英={self._zh_font_custom or '无'}/{self._en_font_custom or '无'} | 缩放={self._title_scale} | 字号中/英={self._zh_font_size}/{self._en_font_size} | 偏移={self._zh_font_offset} | 行距={self._title_spacing}/{self._en_line_spacing} | 字距={self._zh_letter_spacing}/{self._en_letter_spacing}",
                f"- GIF 动图：时长={self._animation_duration}s | 帧率={self._animation_fps}fps | 分辨率={self._animation_resolution} | 降色={self._animation_reduce_colors} | 轮播张数={self._animation_image_count}",
                f"- 目录与历史：保存历史={'开' if self._save_recent_covers else '关'} | 单库保留={self._covers_history_limit_per_library} | 页面展示上限={self._covers_page_history_limit} | 素材目录={self._covers_input or '默认'} | 输出目录={self._covers_output or '默认'}",
                f"- 标题配置：{'已配置（' + str(len((self._title_config or '').splitlines())) + ' 行）' if (self._title_config or '').strip() else '未配置（使用库原名）'}",
            ])

        if include_history:
            covers = self._storage.list_saved_covers(self._covers_output or "")
            limit = max(1, min(50, int(history_limit or 15)))
            lines.append(f"\n已保存历史封面（共 {len(covers)} 张，展示最近 {min(len(covers), limit)} 张）：")
            for cov in covers[:limit]:
                lines.append(f"- {cov['name']} | 媒体库：{cov.get('library') or '未标注'} | {cov.get('mtime', '')} | {cov.get('size', '')}")
            if not covers:
                lines.append("- 暂无历史封面。")

        if include_typography_presets:
            lines.append("\n一键字体排版预设（9 款）：")
            for preset in TYPOGRAPHY_PRESETS:
                lines.append(f"- {preset['key']}（{preset['name']}）：{preset['desc']}")

        if include_styles:
            lines.append("\n16 款内置封面风格：")
            for entry in sorted(STYLE_CATALOG, key=lambda x: x.index):
                lines.append(f"- {entry.index:02d} {entry.name}：{entry.desc}（动效：{entry.motion}）")
        return "\n".join(lines)

    def agent_update_style(
        self,
        *,
        style_index: Optional[int] = None,
        variant: Optional[str] = None,
        library_name: Optional[str] = None,
        reset_to_default: bool = False,
        locked: Optional[bool] = None,
        sort_by: Optional[str] = None,
        bg_color: Optional[str] = None,
        custom_dir: Optional[str] = None,
        batch_action: Optional[str] = None,
    ) -> str:
        """供智能体工具修改全局/单库风格、单库覆写设置或执行批量风格操作。"""
        if batch_action:
            act = str(batch_action).strip().lower()
            if act == "reset_all":
                res = self.api_reset_library_styles(confirmed=True)
                return res.message or ("已让全部媒体库恢复跟随默认风格" if res.success else "操作失败")
            if act in ("assign_styles", "assign_and_generate"):
                res = self.api_assign_styles(generate=(act == "assign_and_generate"), confirmed=True)
                return res.message or ("已按顺序分配动态风格" if res.success else "操作失败")
            if act == "rotate":
                if self._is_running():
                    return "当前有封面生成任务正在运行，暂无法轮换风格。"
                self._rotate_styles_once()
                self._publish_event("state_changed", {"reason": "agent_rotate"})
                cur_v, cur_i = self._get_cover_style_parts()
                return f"已将风格顺延轮换一档：当前默认风格为 {cur_i:02d} {style_info(cur_i).name}（{'动态' if cur_v == 'animated' else '静态'}）。"
            return f"不支持的批量操作「{batch_action}」，可选：reset_all、assign_styles、assign_and_generate、rotate。"

        target_key = ""
        target_label = "全部媒体库（默认风格）"
        if library_name:
            resolved = self._resolve_library_key_by_name(library_name)
            if not resolved:
                names = "、".join((item.get("library") or item["name"]) for item in self._all_libraries) or "无"
                return f"未找到名为「{library_name}」的媒体库。可用媒体库：{names}"
            target_key = resolved
            target_label = next(
                (item.get("library") or item["name"] for item in self._all_libraries if item["value"] == target_key),
                library_name,
            )

        changes: List[str] = []
        if reset_to_default:
            if not target_key:
                res = self.api_reset_library_styles(confirmed=True)
                return res.message or "已让全部媒体库恢复跟随默认风格。"
            self._set_library_style(target_key, None)
            changes.append("恢复跟随默认风格")
        elif style_index is not None or variant is not None:
            cur_variant, cur_index = self._get_cover_style_parts(
                self._library_style(target_key) if target_key else self._cover_style
            )
            new_variant = variant or cur_variant
            new_index = style_index or cur_index
            new_style = f"{new_variant}_{new_index}"
            self._save_target_style(target_key, new_style)
            changes.append(f"风格改为 {new_index:02d} {style_info(new_index).name}（{'动态' if new_variant == 'animated' else '静态'}）")

        has_override_update = any(v is not None for v in (locked, sort_by, bg_color, custom_dir))
        if has_override_update:
            if not target_key:
                return "修改锁定、单库排序、点缀色或自定义素材目录时，请指定目标媒体库名称（library_name）。"
            ov = self._get_library_override(target_key)
            if locked is not None:
                ov["locked"] = bool(locked)
                changes.append("已锁定封面" if locked else "已解除锁定")
            if sort_by is not None:
                raw_sort = str(sort_by).strip()
                norm_sort = "" if raw_sort.lower() in ("", "default", "auto", "none") else raw_sort
                if norm_sort not in VALID_SORT_OVERRIDES:
                    return f"不支持的单库排序「{sort_by}」，可选：Random、DateCreated、PremiereDate 或 default。"
                ov["sort_by"] = norm_sort
                changes.append(f"选图排序改为 {norm_sort or '跟随全局'}")
            if bg_color is not None:
                raw_color = str(bg_color).strip()
                norm_color = "" if raw_color.lower() in ("", "auto", "default", "none") else raw_color
                if norm_color and not re.fullmatch(r"#[0-9a-fA-F]{6}", norm_color):
                    return f"点缀色「{bg_color}」格式无效，请使用 #RRGGBB（如 #4E7B6A）或传 auto 恢复自动。"
                ov["bg_color"] = norm_color
                changes.append(f"点缀色改为 {norm_color or '自动取色'}")
            if custom_dir is not None:
                raw_dir = str(custom_dir).strip()
                norm_dir = "" if raw_dir.lower() in ("", "none", "default", "clear") else raw_dir
                ov["custom_dir"] = norm_dir
                changes.append(f"自定义素材目录改为 {norm_dir or '默认'}")
            self._save_library_override(target_key, ov)

        if not changes:
            return "未提供需要变更的风格、单库覆写或批量操作参数。"
        self._publish_event("state_changed", {"reason": "agent_update", "library": target_key})
        return f"已完成「{target_label}」设置：{'；'.join(changes)}。如需立即生效到媒体服务器，可继续让我生成封面。"

    def agent_trigger_action(self, *, action: str, library_name: Optional[str] = None) -> str:
        """供智能体工具触发后台封面生成、极空间本地/重试、预览生成/清除或停止任务。"""
        act = str(action or "generate").strip().lower()
        if act == "stop":
            _, msg = self.stop_task()
            return msg
        if act == "clear_preview":
            res = self.api_clear_preview()
            return res.message or ("已清除本地预览并恢复示例图" if res.success else "清除预览失败")
        target_key = ""
        if library_name:
            resolved = self._resolve_library_key_by_name(library_name)
            if not resolved:
                names = "、".join((item.get("library") or item["name"]) for item in self._all_libraries) or "无"
                return f"未找到名为「{library_name}」的媒体库。可用媒体库：{names}"
            target_key = resolved
        if act == "preview":
            res = self.api_generate_preview(library=target_key)
            return res.message or ("已开始生成 16 款风格预览" if res.success else "预览启动失败")
        if act in ("local", "retry"):
            res = self.api_generate_now(library=target_key, mode=act)
            return res.message or ("任务已启动" if res.success else "任务启动失败")
        if act != "generate":
            return f"不支持的操作「{action}」，可选：generate、local、retry、preview、clear_preview、stop。"
        err = self._start_generation(library=target_key)
        if err:
            return err
        return f"已在后台启动「{library_name or '全部启用媒体库'}」封面生成任务，完成后会自动更新。"

    def agent_manage_history(
        self,
        *,
        action: str = "list",
        filename: Optional[str] = None,
        library_name: Optional[str] = None,
        limit: int = 20,
    ) -> str:
        """供智能体工具列出、重新应用或删除已保存的历史封面。"""
        act = str(action or "list").strip().lower()
        if act == "list":
            covers = self._storage.list_saved_covers(self._covers_output or "")
            if library_name:
                needle = str(library_name).strip().lower()
                covers = [c for c in covers if needle in (c.get("library") or "").lower() or needle in c["name"].lower()]
            if not covers:
                return f"未找到{'与「' + library_name + '」相关的' if library_name else ''}历史封面记录。"
            capped = max(1, min(100, int(limit or 20)))
            lines = [f"共找到 {len(covers)} 张历史封面（展示前 {min(len(covers), capped)} 张）："]
            for cov in covers[:capped]:
                lines.append(f"- {cov['name']} | 媒体库：{cov.get('library') or '未标注'} | {cov.get('mtime', '')} | {cov.get('size', '')}")
            return "\n".join(lines)

        fname = str(filename or "").strip()
        if not fname:
            return "请先提供历史封面文件名（filename），可先让我列出历史封面查看文件名。"
        if act == "delete":
            res = self.api_delete_saved_cover(file=fname)
            return res.message or ("历史封面已删除" if res.success else "删除失败")
        if act == "apply":
            target_key = ""
            if library_name:
                resolved = self._resolve_library_key_by_name(library_name)
                if not resolved:
                    return f"未找到名为「{library_name}」的媒体库。"
                target_key = resolved
            res = self.api_apply_saved_cover(file=fname, library=target_key)
            return res.message or ("历史封面已应用" if res.success else "应用失败")
        return f"不支持的历史封面操作「{action}」，可选：list、apply、delete。"

    def agent_update_config(self, updates: Dict[str, Any]) -> str:
        """供智能体工具修改并保存配置页全部参数（基础/外观/标题/字体排版/动图/存储历史）。"""
        if not updates:
            return "未提供需要修改的配置项。"

        changes: List[str] = []
        need_scheduler_refresh = False
        need_server_refresh = False

        # 1. 基础设置
        if "enabled" in updates:
            self._enabled = bool(updates["enabled"])
            need_scheduler_refresh = True
            changes.append(f"插件启用={'开' if self._enabled else '关'}")
        if "transfer_monitor" in updates:
            self._transfer_monitor = bool(updates["transfer_monitor"])
            changes.append(f"入库自动更新={'开' if self._transfer_monitor else '关'}")
        if "notify" in updates:
            self._notify = bool(updates["notify"])
            changes.append(f"完成通知={'开' if self._notify else '关'}")
        if "cron" in updates:
            cron_val = str(updates["cron"] or "").strip()
            if cron_val:
                try:
                    CronTrigger.from_crontab(cron_val)
                except (TypeError, ValueError) as error:
                    return f"Cron 表达式「{cron_val}」无效：{error}（需为 5 段：分 时 日 月 周）"
            self._cron = cron_val
            need_scheduler_refresh = True
            changes.append(f"定时更新Cron={cron_val or '已清除'}")
        if "rotate_style" in updates:
            self._rotate_style = bool(updates["rotate_style"])
            changes.append(f"定时轮换风格={'开' if self._rotate_style else '关'}")
        if "show_sidebar_nav" in updates:
            self._show_sidebar_nav = bool(updates["show_sidebar_nav"])
            changes.append(f"左侧栏入口={'开' if self._show_sidebar_nav else '关'}")
        if "delay" in updates:
            self._delay = max(0, min(3600, int(updates["delay"])))
            changes.append(f"入库延迟={self._delay}秒")
        if "selected_servers" in updates:
            raw_servers = updates["selected_servers"]
            if not isinstance(raw_servers, list):
                return "selected_servers 必须是媒体服务器名称列表。"
            self._selected_servers = list(dict.fromkeys(str(s).strip() for s in raw_servers if str(s).strip()))
            need_server_refresh = True
            changes.append(f"媒体服务器={self._selected_servers or '已清空'}")
        if "sort_by" in updates:
            sort_val = str(updates["sort_by"] or "").strip()
            if sort_val not in ("Random", "DateCreated", "PremiereDate"):
                return f"不支持的全局排序「{sort_val}」，可选：Random、DateCreated、PremiereDate。"
            self._sort_by = sort_val
            changes.append(f"全局选图排序={sort_val}")
        if "zspace_scheduled_local" in updates:
            self._zspace_scheduled_local = bool(updates["zspace_scheduled_local"])
            changes.append(f"极空间定时仅本地={'开' if self._zspace_scheduled_local else '关'}")

        if need_server_refresh:
            self._reload_servers_and_libraries()

        if "include_libraries" in updates:
            raw_libs = updates["include_libraries"]
            if not isinstance(raw_libs, list):
                return "include_libraries 必须是列表。"
            resolved_keys: List[str] = []
            for entry in raw_libs:
                name = str(entry or "").strip()
                if not name:
                    continue
                matched = self._resolve_library_key_by_name(name)
                resolved_keys.append(matched or name)
            self._include_libraries = list(dict.fromkeys(resolved_keys))
            changes.append(f"纳入批量媒体库={self._include_libraries or '全部媒体库'}")

        # 2. 风格外观
        if "resolution" in updates:
            res_val = str(updates["resolution"] or "").strip()
            if res_val not in ("1080p", "720p", "480p"):
                return "resolution 仅支持 1080p、720p 或 480p。"
            self._resolution = res_val
            try:
                self._resolution_config = ResolutionConfig(self._resolution)
            except Exception:
                self._resolution_config = ResolutionConfig("720p")
            changes.append(f"静态分辨率={res_val}")
        if "use_primary" in updates:
            up_val = str(updates["use_primary"]).strip().lower()
            if up_val not in ("auto", "true", "false"):
                return "use_primary 仅支持 auto、true 或 false。"
            self._use_primary = "auto" if up_val == "auto" else (up_val == "true")
            changes.append(f"优先主图={up_val}")
        if "blur_size" in updates:
            self._blur_size = max(0, min(200, int(updates["blur_size"])))
            changes.append(f"模糊半径={self._blur_size}")
        if "color_ratio" in updates:
            self._color_ratio = round(max(0.0, min(1.0, float(updates["color_ratio"]))), 2)
            changes.append(f"色彩融合={self._color_ratio}")
        if "bg_color_mode" in updates:
            mode_val = str(updates["bg_color_mode"] or "").strip().lower()
            if mode_val not in ("auto", "custom"):
                return "bg_color_mode 仅支持 auto 或 custom。"
            self._bg_color_mode = mode_val
            changes.append(f"背景色模式={mode_val}")
        if "custom_bg_color" in updates:
            color_val = str(updates["custom_bg_color"] or "").strip()
            if color_val and not re.fullmatch(r"#[0-9a-fA-F]{6}", color_val):
                return f"自定义背景色「{color_val}」格式无效，请使用 #RRGGBB。"
            self._custom_bg_color = color_val
            if color_val and "bg_color_mode" not in updates:
                self._bg_color_mode = "custom"
            changes.append(f"自定义背景色={color_val or '已清空'}")

        # 3. 标题配置
        if "title_config" in updates:
            raw_yaml = str(updates["title_config"] or "")
            _, err = parse_title_config(raw_yaml)
            if err:
                return f"标题 YAML 配置校验失败：{err}"
            self._title_config = raw_yaml
            self._title_config_error = ""
            changes.append("已更新标题 YAML 配置")
        if updates.get("fill_title_template"):
            if not self._all_libraries:
                self._reload_servers_and_libraries()
            self._title_config = title_config_from_libraries(self._all_libraries, existing=self._title_config or "")
            _, self._title_config_error = parse_title_config(self._title_config or "")
            changes.append("已按当前媒体库自动填充标题配置模板")
        if isinstance(updates.get("set_library_title"), dict):
            spec = updates["set_library_title"]
            lib_name = str(spec.get("library") or "").strip()
            if not lib_name:
                return "set_library_title 必须包含 library 字段（媒体库名称）。"
            # 优先匹配为规范媒体库名
            resolved = self._resolve_library_key_by_name(lib_name)
            if resolved:
                lib_name = next(
                    (item.get("library") or item["name"] for item in self._all_libraries if item["value"] == resolved),
                    lib_name,
                )
            parsed, _ = parse_title_config(self._title_config or "")
            existing = list(parsed.get(lib_name) or [])
            zh_title = str(spec["zh_title"]).strip() if "zh_title" in spec else (str(existing[0]) if len(existing) > 0 else lib_name)
            en_title = str(spec["en_title"]).strip() if "en_title" in spec else (str(existing[1]) if len(existing) > 1 else "")
            color = str(spec["color"]).strip() if "color" in spec else (str(existing[2]) if len(existing) > 2 else "")
            if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                return f"标题颜色「{color}」格式无效，请使用 #RRGGBB。"
            entry_list = [zh_title, en_title]
            if color:
                entry_list.append(color)
            parsed[lib_name] = entry_list
            new_yaml = yaml.safe_dump(parsed, allow_unicode=True, sort_keys=False)
            _, err = parse_title_config(new_yaml)
            if err:
                return f"更新媒体库标题失败：{err}"
            self._title_config = new_yaml
            self._title_config_error = ""
            changes.append(f"已更新「{lib_name}」封面标题（中文={zh_title}，英文={en_title or '空'}{('，颜色=' + color) if color else ''}）")

        # 4. 字体与排版
        if updates.get("reset_typography"):
            self._reset_typography()
            changes.append("已重置全部字体与排版微调为风格默认")
        if "typography_preset" in updates:
            query = str(updates["typography_preset"] or "").strip().lower()
            matched_preset = next(
                (p for p in TYPOGRAPHY_PRESETS if p["key"].lower() == query or p["name"].lower() == query),
                None,
            )
            if not matched_preset:
                opts = "、".join(f"{p['key']}({p['name']})" for p in TYPOGRAPHY_PRESETS)
                return f"未识别字体预设「{updates['typography_preset']}」，可选：{opts}"
            self._zh_font_preset = matched_preset["values"]["zh_font_preset"]
            self._en_font_preset = matched_preset["values"]["en_font_preset"]
            changes.append(f"字体预设改为「{matched_preset['name']}」")
        valid_fonts = {spec["value"] for spec in self._fonts.get_presets(resolve_files=False)[0]}
        if "zh_font_preset" in updates:
            val = str(updates["zh_font_preset"] or "").strip()
            if val not in valid_fonts:
                return f"中文字体预设「{val}」无效，可选：{', '.join(sorted(valid_fonts))}"
            self._zh_font_preset = val
            changes.append(f"中文字体预设={val}")
        if "en_font_preset" in updates:
            val = str(updates["en_font_preset"] or "").strip()
            if val not in valid_fonts:
                return f"英文字体预设「{val}」无效，可选：{', '.join(sorted(valid_fonts))}"
            self._en_font_preset = val
            changes.append(f"英文字体预设={val}")
        if "zh_font_custom" in updates:
            self._zh_font_custom = str(updates["zh_font_custom"] or "").strip()
            changes.append(f"自定义中文字体={self._zh_font_custom or '已清空'}")
        if "en_font_custom" in updates:
            self._en_font_custom = str(updates["en_font_custom"] or "").strip()
            changes.append(f"自定义英文字体={self._en_font_custom or '已清空'}")
        if "title_scale" in updates:
            self._title_scale = round(max(0.5, min(2.0, float(updates["title_scale"]))), 2)
            changes.append(f"标题缩放={self._title_scale}")
        for attr, field, label in (
            ("_zh_font_size", "zh_font_size", "中文字号"),
            ("_en_font_size", "en_font_size", "英文字号"),
        ):
            if field in updates:
                v = int(updates[field])
                setattr(self, attr, None if v <= 0 else v)
                changes.append(f"{label}={'风格默认' if v <= 0 else v}")
        for attr, field, label in (
            ("_zh_font_offset", "zh_font_offset", "中文垂直偏移"),
            ("_title_spacing", "title_spacing", "中英行距"),
            ("_en_line_spacing", "en_line_spacing", "英文多行行距"),
            ("_zh_letter_spacing", "zh_letter_spacing", "中文字间距"),
            ("_en_letter_spacing", "en_letter_spacing", "英文字间距"),
        ):
            if field in updates:
                v = int(updates[field])
                setattr(self, attr, v)
                changes.append(f"{label}={v}")

        # 5. GIF 动图参数
        if "animation_duration" in updates:
            self._animation_duration = max(1, min(60, int(updates["animation_duration"])))
            changes.append(f"动图时长={self._animation_duration}秒")
        if "animation_fps" in updates:
            self._animation_fps = max(1, min(30, int(updates["animation_fps"])))
            changes.append(f"动图帧率={self._animation_fps}fps")
        if "animation_resolution" in updates:
            val = str(updates["animation_resolution"] or "").strip()
            if val not in ANIMATION_RESOLUTIONS:
                return f"animation_resolution 仅支持：{'、'.join(ANIMATION_RESOLUTIONS)}"
            self._animation_resolution = val
            changes.append(f"动图分辨率={val}")
        if "animation_reduce_colors" in updates:
            val = str(updates["animation_reduce_colors"] or "").strip().lower()
            if val not in ("off", "medium", "strong"):
                return "animation_reduce_colors 仅支持 off、medium 或 strong。"
            self._animation_reduce_colors = val
            changes.append(f"动图降色={val}")
        if "animation_image_count" in updates:
            self._animation_image_count = max(3, min(12, int(updates["animation_image_count"])))
            changes.append(f"动图轮播张数={self._animation_image_count}")

        # 6. 目录与历史
        if "save_recent_covers" in updates:
            self._save_recent_covers = bool(updates["save_recent_covers"])
            changes.append(f"保存历史封面={'开' if self._save_recent_covers else '关'}")
        if "covers_history_limit_per_library" in updates:
            self._covers_history_limit_per_library = max(1, min(100, int(updates["covers_history_limit_per_library"])))
            changes.append(f"单库历史保留上限={self._covers_history_limit_per_library}")
        if "covers_page_history_limit" in updates:
            self._covers_page_history_limit = max(1, min(500, int(updates["covers_page_history_limit"])))
            changes.append(f"历史页展示上限={self._covers_page_history_limit}")
        if "covers_input" in updates:
            self._covers_input = str(updates["covers_input"] or "").strip()
            changes.append(f"自定义素材根目录={self._covers_input or '默认'}")
        if "covers_output" in updates:
            self._covers_output = str(updates["covers_output"] or "").strip()
            changes.append(f"历史封面输出目录={self._covers_output or '默认'}")

        if not changes:
            return "未检测到有效的配置变更。"

        self._update_config()
        if need_scheduler_refresh:
            try:
                scheduler_sdk.update_plugin_job(self.__class__.__name__)
            except Exception as error:
                logger.debug(f"刷新插件定时任务失败：{error}")
        self._publish_event("state_changed", {"reason": "agent_config_update"})
        return f"已保存动态封面工坊配置：{'；'.join(changes)}。"

    def _reload_servers_and_libraries(self) -> int:
        """强制重新连接已选媒体服务器并刷新全部媒体库列表。"""
        self._server_retry_at = 0.0
        self._library_cache = {}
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
                        self._library_cache[server] = (time.monotonic(), libs)
            except Exception as error:
                logger.warning(f"刷新媒体服务器 {server} 媒体库失败: {error}")
        return len(self._all_libraries)

    def agent_maintain(self, *, action: str) -> str:
        """供智能体工具清理图片/字体缓存或重新刷新媒体服务器与媒体库。"""
        act = str(action or "").strip().lower()
        if act == "clean_images":
            res = self.api_clean_images(confirmed=True)
            return res.message or ("图片缓存已清理" if res.success else "图片缓存清理失败")
        if act == "clean_fonts":
            res = self.api_clean_fonts(confirmed=True)
            return res.message or ("字体缓存已清理" if res.success else "字体缓存清理失败")
        if act == "refresh_servers":
            count = self._reload_servers_and_libraries()
            self._update_config()
            self._publish_event("state_changed", {"reason": "agent_refresh_servers"})
            return f"已刷新媒体服务器连接，共发现 {count} 个媒体库。"
        return f"不支持的维护操作「{action}」，可选：clean_images、clean_fonts、refresh_servers。"

    def workflow_generate_covers(
        self, *, library: Optional[str] = None, style: Optional[str] = None, notify: Optional[bool] = None
    ) -> Tuple[bool, str]:
        """供 MoviePilot 工作流同步调用的封面更新入口。"""
        if not self._enabled:
            return False, "动态封面工坊未启用"
        target_key = self._resolve_library_key_by_name(library) if library else None
        if library and not target_key:
            return False, f"工作流未找到媒体库：{library}"
        prev_style = self._cover_style
        override_style = style.strip() if isinstance(style, str) and style.strip() in ALL_STYLES else None
        if override_style:
            self._cover_style = override_style
        try:
            send_notify = self._notify if notify is None else bool(notify)
            tips = self._update_all_libraries(library_key=target_key, send_notification=send_notify, mode="scheduled")
            ok = "失败 0 个" in tips or ("停止" not in tips and "未配置" not in tips and "已有" not in tips and "未启用" not in tips)
            return ok, tips
        finally:
            if override_style:
                self._cover_style = prev_style

    def workflow_rotate_and_generate(self, *, notify: Optional[bool] = None) -> Tuple[bool, str]:
        """供 MoviePilot 工作流调用的风格轮换并批量更新入口。"""
        if not self._enabled:
            return False, "动态封面工坊未启用"
        self._rotate_styles_once()
        send_notify = self._notify if notify is None else bool(notify)
        tips = self._update_all_libraries(send_notification=send_notify, mode="scheduled")
        return ("失败 0 个" in tips or "已处理" in tips), tips

    # ------------------------------------------------------------------
    # 定时、事件与监控处理
    # ------------------------------------------------------------------

    def _rotate_styles_once(self) -> None:
        if self._is_running():
            return
        variant, index = self._get_cover_style_parts()
        next_index = index % STYLE_COUNT + 1
        self._cover_style = f"{variant}_{next_index}"
        self._cover_style_base, self._cover_style_variant = self._resolve_cover_style_ui(self._cover_style)
        self._update_config()
        styles = {}
        for key, st in self._library_styles.items():
            own_variant, own_index = self._get_cover_style_parts(st)
            styles[key] = f"{own_variant}_{own_index % STYLE_COUNT + 1}"
        self.save_data("library_styles", styles)
        self._library_styles = styles
        logger.info(f"轮换风格：默认使用「{style_info(next_index).name}」，{len(styles)} 个独享库各进一款")

    def _scheduled_update(self):
        if self._rotate_style:
            self._rotate_styles_once()
        return self._update_all_libraries(mode="scheduled")

    def stop_task(self) -> Tuple[bool, str]:
        if not self._is_running():
            return True, "当前没有正在执行的封面更新任务"
        if not self._event.is_set():
            logger.info("正在发送停止任务信号...")
            self._event.set()
            return True, "已发送停止信号，请等待当前操作清理完成"
        return True, "任务正在停止中"

    @eventmanager.register(EventType.PluginAction)
    def update_covers(self, event: Event) -> None:
        if not event or not event.event_data or event.event_data.get("action") != "update_covers":
            return
        channel, user = event.event_data.get("channel"), event.event_data.get("user")
        if not self._enabled:
            self.post_message(channel=channel, title="媒体库封面插件未启用", userid=user)
            return
        self.post_message(channel=channel, title="开始更新媒体库封面 ...", userid=user)

        def run():
            tips = self._update_all_libraries(send_notification=False)
            self.post_message(channel=channel, title=tips, userid=user)

        threading.Thread(target=run, name=f"{self.__class__.__name__}-Command", daemon=True).start()

    def _schedule_monitor(self, key: str, handler) -> None:
        """利用宿主调度器同 job_id 覆盖特性实现零线程泄露的入库防抖合并。"""
        with self._monitor_lock:
            self._monitor_pending[key] = handler
        logger.info(f"将在 {self._delay} 秒后合并处理入库封面刷新（待处理 {len(self._monitor_pending)} 项）")
        if not self._schedule_once_job(
            ONCE_JOB_MONITOR,
            self._flush_monitor,
            "动态封面工坊入库合并刷新",
            delay_seconds=self._delay,
        ):
            threading.Thread(
                target=self._flush_monitor,
                name=f"{self.__class__.__name__}-MonitorFallback",
                daemon=True,
            ).start()

    def _flush_monitor(self) -> None:
        with self._monitor_lock:
            handlers = list(self._monitor_pending.values())
            self._monitor_pending.clear()
        self._monitor_batch_updated = set()
        for handler in handlers:
            if not self._enabled or not self._transfer_monitor:
                return
            try:
                handler()
            except Exception as error:
                logger.error(f"入库监控处理失败: {error}", exc_info=True)

    @eventmanager.register(EventType.TransferComplete)
    def update_library_cover(self, event: Event) -> None:
        if not self._enabled or not self._transfer_monitor or not event or not event.event_data:
            return
        mediainfo: MediaInfo = event.event_data.get("mediainfo")
        if not mediainfo:
            return
        self._schedule_monitor(f"transfer:{mediainfo.title_year}", lambda: self._handle_transfer(mediainfo))

    def _handle_transfer(self, mediainfo: MediaInfo) -> None:
        try:
            existsinfo = self.mschain.media_exists(mediainfo=mediainfo)
            if not existsinfo or not existsinfo.itemid:
                self.mschain.sync()
                existsinfo = self.mschain.media_exists(mediainfo=mediainfo)
                if not existsinfo or not existsinfo.itemid:
                    logger.warning(f"{mediainfo.title_year} 不存在媒体库中，建议调大入库等待时间")
                    return
            iteminfo = self.mschain.iteminfo(server=existsinfo.server, item_id=existsinfo.itemid)
            if not iteminfo:
                return
            self._update_library_cover_item(
                server=existsinfo.server,
                item_id=existsinfo.itemid,
                iteminfo=iteminfo,
                title_year=mediainfo.title_year,
            )
        except Exception as error:
            logger.error(f"入库监控查询 {mediainfo.title_year} 失败: {error}", exc_info=True)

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
        self._schedule_monitor(
            f"webhook:{server}:{item_id}",
            lambda: self._handle_webhook(server, item_id, item_name),
        )

    def _handle_webhook(self, server: str, item_id: Any, item_name: Optional[str]) -> None:
        try:
            iteminfo = self.mschain.iteminfo(server=server, item_id=item_id)
            if not iteminfo:
                return
            title_year = item_name or getattr(iteminfo, "name", None) or str(item_id)
            self._update_library_cover_item(server=server, item_id=item_id, iteminfo=iteminfo, title_year=title_year)
        except Exception as error:
            logger.error(f"Webhook 入库监控更新失败: {error}", exc_info=True)

    def _update_library_cover_item(self, server: str, item_id: Any, iteminfo: Any, title_year: str):
        service = (self._servers or {}).get(server)
        libraries = get_server_libraries(service) if service else []
        library = None
        if libraries:
            item_library_id = (
                iteminfo.get("library") or iteminfo.get("LibraryId")
                if isinstance(iteminfo, dict)
                else getattr(iteminfo, "library", None)
            )
            if item_library_id:
                library = next(
                    (c for c in libraries if str(c.get("Id") or c.get("ItemId")) == str(item_library_id)), None
                )
            if not library:
                item_path = (
                    iteminfo.get("path") or iteminfo.get("Path")
                    if isinstance(iteminfo, dict)
                    else getattr(iteminfo, "path", None)
                )
                library = next(
                    (
                        c
                        for c in libraries
                        if c.get("Locations") and any(path_is_under(item_path, p) for p in c.get("Locations", []))
                    ),
                    None,
                )
        if not library:
            logger.warning(f"找不到 {title_year} 所在媒体库")
            return
        library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
        lib_key = f"{server}-{library_id}"
        if self._include_libraries and lib_key not in self._include_libraries:
            return
        if self._get_library_override(lib_key).get("locked"):
            logger.info(f"媒体库 {server}：{library['Name']} 封面已锁定，跳过入库自动更新")
            return

        update_key = (server, str(library_id))
        if update_key in self._monitor_batch_updated or update_key in self._current_updating_items:
            return
        old_history = self.get_data("cover_history") or []
        latest_item = max(
            (
                item
                for item in old_history
                if isinstance(item, dict)
                and str(item.get("server")) == str(server)
                and str(item.get("library_id")) == str(library_id)
                and item.get("timestamp") is not None
            ),
            key=lambda x: float(x.get("timestamp", 0)),
            default=None,
        )
        if latest_item and str(latest_item.get("item_id")) == str(item_id):
            return

        if not self._update_lock.acquire(blocking=False):
            return False
        self._monitor_sort = "DateCreated"
        run_style = self._library_style(lib_key)
        self._run_style = run_style
        self._current_updating_items.add(update_key)
        self._task = {"running": True, "total": 1, "done": 0, "current": f"{server}：{library['Name']}（入库更新）"}
        self._publish_event("task_state")
        self._failure_reason = ""
        outcome, message = "failed", "入库更新中断"
        try:
            outcome, message, _saved = self._update_library(service, library, mode="auto")
            if outcome == "uploaded":
                self.update_cover_history(server=server, library_id=library_id, item_id=item_id)
            if outcome in ("uploaded", "skipped"):
                self._monitor_batch_updated.add(update_key)
        except Exception as error:
            logger.error(f"入库监控更新媒体库 {library['Name']} 失败: {error}", exc_info=True)
            outcome, message = "failed", str(error)
        finally:
            self._record_library_result(server, library_id, library["Name"], outcome, message, run_style)
            self._monitor_sort = ""
            self._run_style = None
            self._current_updating_items.discard(update_key)
            self._task = {"running": False}
            self._event.clear()
            self._update_lock.release()
            self._publish_event("task_state")
        return outcome == "uploaded"

    # ------------------------------------------------------------------
    # 封面批量生成与单库渲染核心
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
        return f"本插件支持 Emby、Jellyfin 和极影视，当前配置的 {others} 不受支持"

    def _libraries_for_form(self, servers: Optional[List[str]] = None) -> List[Dict[str, str]]:
        result: List[Dict[str, str]] = []
        now = time.monotonic()
        for config in self._server_configs():
            name = config.name
            if servers is not None and name not in servers:
                continue
            cached = self._library_cache.get(name)
            if cached and now - cached[0] < LIBRARY_CACHE_SECONDS:
                result.extend(cached[1])
                continue
            libraries: List[Dict[str, str]] = []
            try:
                services = self.mediaserver_helper.get_services(name_filters=[name]) or {}
                service = services.get(name)
                if service and not service.instance.is_inactive():
                    libraries = get_all_libraries(name, service)
            except Exception as error:
                logger.warning(f"读取媒体服务器 {name} 的媒体库失败: {error}")
            if not libraries and cached:
                libraries = cached[1]
            self._library_cache[name] = (now if libraries else now - LIBRARY_CACHE_SECONDS + 15, libraries)
            result.extend(libraries)
        return result

    def _in_batch(self, key: str, library_type: Optional[str]) -> bool:
        if self._include_libraries:
            return key in self._include_libraries
        return library_type != LIVE_TV_TYPE

    def _record_library_result(
        self, server: str, library_id: Any, library_name: str, outcome: str, message: str, style: str
    ) -> None:
        try:
            status_map = self.get_data("library_status") or {}
            if not isinstance(status_map, dict):
                status_map = {}
            variant, index = self._get_cover_style_parts(style)
            status_map[f"{server}-{library_id}"] = {
                "ok": outcome == "uploaded",
                "outcome": outcome,
                "name": library_name,
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                "style": style_label(index, variant),
                "message": message,
            }
            self.save_data("library_status", status_map)
        except Exception as error:
            logger.debug(f"记录媒体库生成结果失败: {error}")

    def _update_all_libraries(
        self, library_key: Optional[str] = None, send_notification: bool = True, mode: str = "update"
    ) -> str:
        if not self._enabled:
            return "插件未启用"
        if not self._servers:
            self._refresh_missing_servers()
        if not self._servers:
            return "未配置媒体服务器"
        if not self._update_lock.acquire(blocking=False):
            return "已有媒体库封面更新任务正在执行"

        if not self._task.get("running"):
            self._event.clear()
        default_style = self._cover_style
        library_styles = dict(self._library_styles)
        self._run_style = default_style
        self._task = {"running": True, "total": 0, "done": 0, "current": ""}
        counts = {"uploaded": 0, "failed": 0, "local": 0, "skipped": 0}
        stopped = False
        latest_saved_path: Optional[Path] = None
        detail_lines: List[str] = []

        try:
            targets = []
            for server, service in self._servers.items():
                libraries = get_server_libraries(service)
                for library in libraries or []:
                    library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
                    key = f"{server}-{library_id}"
                    if library_key:
                        if key != library_key:
                            continue
                    elif not self._in_batch(key, library.get("CollectionType")):
                        continue
                    targets.append((server, service, library, library_id, key))

            self._task["total"] = len(targets)
            self._publish_event("task_state")

            for server, service, library, library_id, key in targets:
                if self._event.is_set():
                    stopped = True
                    break
                # 批量/定时更新尊重单库锁定开关；手动指定单库时允许用户主动更新
                if not library_key and self._get_library_override(key).get("locked"):
                    counts["skipped"] += 1
                    self._record_library_result(
                        server, library_id, library["Name"], "skipped", "封面已锁定，跳过批量更新", self._library_style(key)
                    )
                    self._task["done"] = sum(counts.values())
                    self._publish_event("task_state")
                    continue

                self._task["current"] = f"{server}：{library['Name']}"
                self._publish_event("task_state")
                self._failure_reason = ""
                self._run_style = library_styles.get(key) or default_style
                saved_path: Optional[Path] = None
                try:
                    outcome, message, saved_path = self._update_library(service, library, mode=mode)
                except Exception as error:
                    logger.error(f"媒体库 {server}：{library['Name']} 更新异常: {error}", exc_info=True)
                    outcome, message = "failed", str(error)
                if self._event.is_set() and outcome == "failed":
                    stopped = True
                    break
                if saved_path:
                    latest_saved_path = saved_path
                self._record_library_result(server, library_id, library["Name"], outcome, message, self._run_style)
                counts[outcome] += 1
                self._task["done"] = sum(counts.values())
                self._publish_event("task_state")
                status_icon = {"uploaded": "✅", "local": "💾", "skipped": "⏭️", "failed": "❌"}.get(outcome, "•")
                detail_lines.append(f"{status_icon} {library['Name']}：{message or '已更新'}")
        finally:
            if stopped:
                tips = f"封面更新已停止，已处理 {sum(counts.values())} 个媒体库"
            elif not any(counts.values()):
                tips = "没有需要更新的媒体库"
            else:
                tips = f"封面更新结束：成功 {counts['uploaded']} 个，失败 {counts['failed']} 个"
                if counts["local"]:
                    tips += f"，仅本地保存 {counts['local']} 个"
                if counts["skipped"]:
                    tips += f"，已跳过 {counts['skipped']} 个"
            logger.info(tips)
            try:
                self.save_data(
                    "last_run",
                    {"time": datetime.datetime.now().strftime("%m-%d %H:%M"), "message": tips},
                )
            except Exception:
                pass
            self._monitor_sort = ""
            self._run_style = None
            self._current_updating_items.clear()
            self._event.clear()
            self._task = {"running": False}
            self._update_lock.release()
            self._publish_event("task_state")

        if send_notification and self._notify:
            self._send_rich_notification(tips, detail_lines, latest_saved_path)
        return tips

    def _send_rich_notification(
        self, summary: str, detail_lines: List[str], latest_saved_path: Optional[Path]
    ) -> None:
        """利用 MoviePilot V3 `post_message(..., native_image=True)` 发送带最新封面原图的富媒体通知。"""
        body = summary
        if detail_lines:
            body += "\n" + "\n".join(detail_lines[:10])
            if len(detail_lines) > 10:
                body += f"\n…等共 {len(detail_lines)} 个媒体库"
        preview_img = (
            self._storage.extract_first_frame_jpeg(latest_saved_path) if latest_saved_path else None
        )
        try:
            if preview_img and preview_img.is_file():
                self.post_message(
                    mtype=NotificationType.Plugin,
                    title="动态封面工坊",
                    text=body,
                    image=preview_img,
                    native_image=True,
                )
            else:
                self.post_message(
                    mtype=NotificationType.Plugin,
                    title="动态封面工坊",
                    text=body,
                )
        except Exception as error:
            logger.warning(f"发送封面更新通知失败: {error}")

    @staticmethod
    def _cover_owner(service: Any, library_id: Any) -> str:
        identity = [service.name, getattr(service.instance, "_host", ""), str(library_id)]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]

    def _zspace_upload_state(self, service: Any):
        key = "zspace_upload_" + hashlib.sha256(service.name.encode()).hexdigest()[:16]
        config = getattr(service, "config", None)
        if hasattr(config, "model_dump"):
            config = config.model_dump(mode="json")
        signature = hashlib.sha256(
            json.dumps(
                [config, getattr(service.instance, "_host", ""), getattr(service.instance, "user", None)],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        state = self.get_data(key) or {}
        if not isinstance(state, dict) or state.get("signature") != signature or not isinstance(state.get("libraries"), list):
            state = {"signature": signature, "libraries": []}
            self.save_data(key, state)
        return key, state

    def _retry_cover(self, service: Any, library: Dict[str, Any]) -> Optional[Path]:
        owner = self._cover_owner(service, library["Id"])
        name = self._storage.sanitize_filename(library["Name"])
        covers = self._storage.list_saved_covers(self._covers_output or "")
        for cover in covers:
            if cover["owner"] == owner:
                return self._storage.resolve_saved_cover_path(cover["name"], self._covers_output or "")
        try:
            configs = self.mediaserver_helper.get_configs(include_disabled=True)
        except Exception:
            return None
        if set(configs) != {service.name}:
            return None
        matches = [item for item in self._all_libraries if self._storage.sanitize_filename(item["library"]) == name]
        if len(matches) == 1 and matches[0]["value"] == f"{service.name}-{library['Id']}":
            for cover in covers:
                if not cover["owner"] and cover["library"] == name:
                    return self._storage.resolve_saved_cover_path(cover["name"], self._covers_output or "")
        return None

    def _confirm_zspace_404(self, service: Any, library_id: Any, key: str, state: Dict[str, Any]) -> None:
        if str(library_id) in state["libraries"]:
            return
        try:
            url = f"{api_root(service)}Items/{library_id}/Images/Primary?maxWidth=8&api_key=[APIKEY]"
            res = service.instance.get_data(url=url)
            if res is not None and res.status_code == 200 and res.content:
                if res.headers.get("Content-Type", "").lower().startswith("image/"):
                    self.save_data(key, {**state, "libraries": [*state["libraries"], str(library_id)]})
        except Exception:
            pass

    def _update_library(self, service: Any, library: Dict[str, Any], mode: str = "update") -> Tuple[str, str, Optional[Path]]:
        self._pending_history = []
        library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
        is_zspace = service.type == "zspace"
        saved: Optional[Path] = None
        z_key = ""
        z_state: Dict[str, Any] = {}
        missing: List[str] = []

        if is_zspace:
            z_key, z_state = self._zspace_upload_state(service)
            missing = z_state["libraries"]
            if mode == "retry":
                saved = self._retry_cover(service, library)
            elif mode != "local" and (str(library_id) in missing or len(missing) >= 2):
                if mode == "scheduled" and self._zspace_scheduled_local:
                    mode = "local"
                else:
                    return "skipped", "已跳过生成：极空间封面上传曾返回 404，可仅生成 GIF 或重试上传", None

        if saved:
            image_data = base64.b64encode(saved.read_bytes()).decode("ascii")
        else:
            if mode == "local":
                _, index = self._get_cover_style_parts(self._run_style)
                self._run_style = f"animated_{index}"
                if not shutil.which("ffmpeg"):
                    return "failed", "生成 GIF 需要 ffmpeg", None
            try:
                self._prepare_user_fonts()
            except Exception as error:
                logger.warning(f"初始化字体失败，将尝试继续生成：{error}")
            image_data = self._build_library_image(service, library)
            if not image_data:
                return "failed", self._failure_reason or "封面生成失败", None
            if mode == "local" and not image_data.startswith("R0lG"):
                return "failed", "未能生成 GIF，请检查动图编码日志", None
            if mode == "local" or self._save_recent_covers:
                owner = self._cover_owner(service, library_id) if is_zspace else ""
                saved = self._storage.save_image_to_local(
                    image_data,
                    library["Name"],
                    owner,
                    covers_output=self._covers_output or "",
                    history_limit=self._covers_history_limit_per_library,
                )

        if mode == "local":
            if saved:
                return "local", f"GIF 已保存到 {saved}", saved
            return "failed", "GIF 已生成，但写入本地失败", None

        ext = self._storage.cover_extension(image_data)
        status, reason = set_library_image(service, library, image_data, ext)
        if status not in (200, 204):
            self._failure_reason = reason
            if is_zspace and status == 404:
                self._confirm_zspace_404(service, library_id, z_key, z_state)
            detail = f"；成品已保存到 {saved}" if saved else ""
            return "failed", (reason or "上传失败") + detail, saved

        if is_zspace and missing and (mode == "retry" or str(library_id) in missing):
            self.save_data(z_key, {**z_state, "libraries": []})
        for item_id in reversed(self._pending_history):
            self.update_cover_history(server=service.name, library_id=library_id, item_id=item_id)
        self._pending_history = []
        return "uploaded", "", saved

    def _find_library(self, library_key: str):
        fallback = None
        for server, service in (self._servers or {}).items():
            for library in get_server_libraries(service) or []:
                library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
                key = f"{server}-{library_id}"
                if library_key and key == library_key:
                    return service, library
                if not fallback and self._in_batch(key, library.get("CollectionType")):
                    fallback = (service, library)
        return None if library_key else fallback

    def _run_preview(self, library_key: str, task: Dict[str, Any]) -> None:
        if not self._update_lock.acquire(blocking=False):
            if self._task is task:
                self._task = {"running": False}
                self._publish_event("task_state")
            return
        folder = None
        message = ""
        try:
            found = self._find_library(library_key)
            if not found:
                message = "预览没有生成：没有找到可用的媒体库"
                return
            service, library = found
            name = library["Name"]
            self._preview_mode = True
            try:
                self._prepare_user_fonts()
            except Exception as error:
                logger.warning(f"预览：准备字体失败: {error}")
            self._preview_stocked = False
            token = secrets.token_urlsafe(18)
            folder = self._storage.preview_root() / token
            folder.mkdir(parents=True, exist_ok=True)
            done: List[int] = []
            for index in range(1, STYLE_COUNT + 1):
                if self._event.is_set():
                    break
                self._run_style = f"animated_{index}"
                task["current"] = f"预览 {name}：{style_info(index).name}"
                self._publish_event("task_state")
                self._failure_reason = ""
                try:
                    image_data = self._build_library_image(service, library)
                    if image_data and self._storage.store_preview(folder, index, image_data):
                        done.append(index)
                except Exception as error:
                    logger.error(f"预览：{style_info(index).name} 生成失败: {error}", exc_info=True)
                task["done"] = index
                self._publish_event("task_state")
            if not done:
                shutil.rmtree(folder, ignore_errors=True)
                message = "预览已停止" if self._event.is_set() else f"预览没有生成：{self._failure_reason or '媒体库里没有可用的图片'}"
                return
            previous = self._local_preview_meta()
            self.save_data("local_preview", {
                "token": token,
                "library": name,
                "key": library_key,
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                "styles": done,
                "digest": self._storage.styles_digest(),
            })
            if previous and previous["token"] != token:
                shutil.rmtree(self._storage.preview_root() / previous["token"], ignore_errors=True)
            message = f"预览已生成：用「{name}」生成了 {len(done)} 款，媒体库封面没有改动"
        except Exception as error:
            logger.error(f"生成预览失败: {error}", exc_info=True)
            message = f"预览生成失败: {error}"
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        finally:
            self._preview_mode = False
            self._preview_stocked = False
            self._run_style = None
            self._current_updating_items.clear()
            self._event.clear()
            self._task = {"running": False}
            if message:
                try:
                    self.save_data("last_run", {"time": datetime.datetime.now().strftime("%m-%d %H:%M"), "message": message})
                except Exception:
                    pass
            self._update_lock.release()
            self._publish_event("task_state")

    def _library_work_dir(self, library_name: str) -> Path:
        return Path(self._covers_path) / self._storage.sanitize_filename(library_name)

    def _check_custom_image(self, library_name: str, override_dir: str = "") -> Optional[List[str]]:
        safe_name = self._storage.sanitize_filename(library_name)
        candidate_dirs: List[Path] = []
        if override_dir:
            candidate_dirs.append(Path(override_dir).expanduser())
        # 其次检查通过 Web/App 上传到该库专属目录的素材
        candidate_dirs.append(self._storage.uploaded_custom_root() / safe_name)
        if self._covers_input:
            candidate_dirs.append(Path(self._covers_input).expanduser() / safe_name)
        for directory in candidate_dirs:
            if not directory.is_dir():
                continue
            images = sorted(
                str(directory / f)
                for f in os.listdir(directory)
                if f.lower().endswith((".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"))
            )
            if images:
                return images
        return None

    def _stage_custom_images(self, library_name: str, images: List[str]) -> None:
        work_dir = self._library_work_dir(library_name)
        work_dir.mkdir(parents=True, exist_ok=True)
        clear_numbered_images(work_dir)
        required = self._get_required_items()
        chosen = random.sample(images, min(required, len(images)))
        for idx, source in enumerate(chosen, start=1):
            shutil.copy(source, work_dir / f"{idx}.jpg")

    def _get_title_from_config(self, library_name: str) -> Tuple[str, str, Optional[str]]:
        title_config, _ = parse_title_config(self._title_config or "")
        target = str(library_name).strip()
        match = title_config.get(str(library_name))
        if match is None:
            for name, values in title_config.items():
                if name.strip().lower() == target.lower():
                    match = values
                    break
        if match is None:
            return library_name, "", None
        return (
            match[0] or library_name,
            match[1] if len(match) > 1 else "",
            match[2] if len(match) > 2 and match[2] else None,
        )

    def _prepare_user_fonts(self) -> None:
        self._zh_font_path = self._en_font_path = ""
        if self._zh_font_custom or self._zh_font_preset != AUTO_FONT:
            resolved = self._fonts.resolve_font("主标题", self._zh_font_preset, self._zh_font_custom, "zh")
            self._zh_font_path = str(resolved) if resolved else ""
        if self._en_font_custom or self._en_font_preset != AUTO_FONT:
            resolved = self._fonts.resolve_font("副标题", self._en_font_preset, self._en_font_custom, "en")
            self._en_font_path = str(resolved) if resolved else ""

    def _build_library_image(self, service: Any, library: Dict[str, Any]):
        library_name = library["Name"]
        library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
        lib_key = f"{service.name}-{library_id}"
        override = self._get_library_override(lib_key)
        zh_title, en_title, config_bg_color = self._get_title_from_config(library_name)
        effective_bg_color = override["bg_color"] or config_bg_color
        title = (zh_title, en_title)

        if self._preview_mode and self._preview_stocked:
            return self._generate_cover(service.name, library_name, title, effective_bg_color, bool(override["bg_color"]))

        custom_images = self._check_custom_image(library_name, override["custom_dir"])
        if custom_images:
            logger.info(f"媒体库 {service.name}：{library_name} 从自定义素材生成封面")
            self._stage_custom_images(library_name, custom_images)
            image_data = self._generate_cover(
                service.name, library_name, title, effective_bg_color, bool(override["bg_color"])
            )
        else:
            image_data = self._generate_from_server(
                service,
                library,
                title,
                sort_override=override["sort_by"],
                bg_color=effective_bg_color,
                force_bg_color=bool(override["bg_color"]),
            )
        self._preview_stocked = self._preview_mode and bool(image_data)
        return image_data

    def _generate_from_server(
        self,
        service: Any,
        library: Dict[str, Any],
        title: Tuple[str, str],
        *,
        sort_override: str = "",
        bg_color: Optional[str] = None,
        force_bg_color: bool = False,
    ):
        required_items = self._get_required_items()
        effective_sort = sort_override or self._sort_by or "Random"
        selector = CandidateSelector(
            service=service,
            library=library,
            style_index=self._current_index(),
            preview_mode=self._preview_mode,
            use_primary=self._use_primary,
            sort_by=effective_sort,
            monitor_sort=self._monitor_sort,
            stop_event=self._event,
        )
        library_type = library.get("CollectionType")
        library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")

        if library_type == LIVE_TV_TYPE:
            return self._handle_live_tv(selector, service, library, title, required_items, bg_color, force_bg_color)
        if library_type in ("boxsets", "playlists"):
            return self._handle_collection_library(
                selector, service, library, library_id, library_type, title, required_items, bg_color, force_bg_color
            )

        include_types = (
            "MusicAlbum,Audio"
            if library_type == "music"
            else ("Movie,Episode" if effective_sort == "DateCreated" else "Movie,Series")
        )
        keep_order = effective_sort == "DateCreated" or bool(self._monitor_sort)
        is_gaze = (not self._preview_mode) and (self._current_index() == 16)
        pool_cap = 44 if (is_gaze and not keep_order) else SELECTION_POOL_MAX
        pool_factor = 2 if keep_order else (5 if is_gaze else SELECTION_POOL_FACTOR)
        pool_size = min(pool_cap, required_items * pool_factor)
        scans_episodes = include_types == "Movie,Episode" or (
            bool(self._monitor_sort) and include_types == "Movie,Series"
        )

        items: List[Dict[str, Any]] = []
        offset = 0
        stale = 0
        for _ in range(20):
            if self._event.is_set():
                return False
            batch = selector.get_items_batch(library_id, offset=offset, limit=50, include_types=include_types)
            if not batch:
                break
            valid = selector.filter_valid_items(batch)
            items.extend(valid)
            if len(items) >= pool_size:
                break
            stale = 0 if valid else stale + 1
            if scans_episodes and stale >= STALE_EPISODE_BATCHES:
                break
            offset += 50

        if len(items) < pool_size and scans_episodes:
            offset = 0
            for _ in range(20):
                if self._event.is_set():
                    return False
                batch = selector.get_items_batch(
                    library_id, offset=offset, limit=50, include_types="Movie,Series", exact_types=True
                )
                if not batch:
                    break
                items.extend(selector.filter_valid_items(batch))
                if len(items) >= pool_size:
                    break
                offset += 50

        if not items:
            self._failure_reason = "媒体库里没有可用的图片"
            return False
        if effective_sort == "Random" and not self._monitor_sort:
            items.sort(key=lambda item: 0 if all(image_sets(item)) else 1)
        chosen = selector.choose_items(items[:pool_size], required_items, keep_order)
        return self._finish_grid_image(selector, service, library, title, chosen, bg_color, force_bg_color)

    def _handle_live_tv(
        self, selector: CandidateSelector, service: Any, library: Dict[str, Any], title, required: int, bg_color, force_bg
    ):
        valid_items = []
        common = "api_key=[APIKEY]&UserId=[USER]&EnableImages=true&Limit=100"
        for url in (
            f"{api_root(service)}LiveTv/Programs?{common}&IsAiring=true",
            f"{api_root(service)}LiveTv/Channels?{common}",
        ):
            if self._event.is_set():
                return False
            try:
                res = service.instance.get_data(url=url)
                items = res.json().get("Items", []) if res else []
            except Exception:
                items = []
            random.shuffle(items)
            valid_items.extend(selector.filter_valid_items(items))
            if len(valid_items) >= required:
                break
        if not valid_items:
            self._failure_reason = "没有找到节目或频道图片，可以使用自定义图片目录"
            return False
        return self._finish_grid_image(selector, service, library, title, valid_items[:required], bg_color, force_bg)

    def _handle_collection_library(
        self, selector: CandidateSelector, service: Any, library: Dict[str, Any], library_id, lib_type, title, required: int, bg_color, force_bg
    ):
        include_types = "BoxSet,Movie" if lib_type == "boxsets" else "Playlist,Movie,Series,Episode,Audio"
        groups = selector.get_items_batch(library_id, include_types=include_types)
        pool_size = min(SELECTION_POOL_MAX, required * SELECTION_POOL_FACTOR)
        valid_items = selector.filter_valid_items(groups)
        if len(valid_items) < pool_size:
            for grp in groups:
                if len(valid_items) >= pool_size or self._event.is_set():
                    break
                children = selector.get_items_batch(grp["Id"], include_types=include_types)
                valid_items.extend(selector.filter_valid_items(children))
        if not valid_items:
            self._failure_reason = "媒体库里没有可用的图片"
            return False
        chosen = selector.choose_items(valid_items[:pool_size], required, False)
        return self._finish_grid_image(selector, service, library, title, chosen, bg_color, force_bg)

    def _finish_grid_image(
        self, selector: CandidateSelector, service: Any, library: Dict[str, Any], title, items, bg_color, force_bg
    ):
        work_dir = self._library_work_dir(library["Name"])
        count, used_ids = selector.download_materials(items, work_dir)
        if count < 1:
            self._failure_reason = "素材图片下载失败，请检查媒体服务器的连接"
            return False
        image_data = self._generate_cover(service.name, library["Name"], title, bg_color, force_bg)
        if not image_data:
            return False
        self._pending_history = [] if self._preview_mode else used_ids
        return image_data

    def health_check(self) -> bool:
        try:
            if not self._resolution_config:
                self._resolution_config = ResolutionConfig(self._resolution)
            return True
        except Exception as error:
            logger.error(f"健康检查失败: {error}")
            return False

    @memory_efficient_operation
    def _generate_cover(
        self,
        server: str,
        library_name: str,
        title: Tuple[str, str],
        config_bg_color: Optional[str] = None,
        force_bg_color: bool = False,
    ):
        if not self.health_check():
            return False
        style = self._current_style()
        animated = style in ANIMATED_STYLES
        if animated and not shutil.which("ffmpeg"):
            logger.warning("未找到 ffmpeg，改为生成静态封面")
            animated = False
        index = self._current_index()
        info = style_info(index)

        fonts = self._fonts.title_fonts(
            title,
            info.type,
            zh_preset=self._zh_font_preset,
            en_preset=self._en_font_preset,
            zh_custom=self._zh_font_custom,
            en_custom=self._en_font_custom,
            zh_font_path=self._zh_font_path,
            en_font_path=self._en_font_path,
        )
        if not fonts:
            self._failure_reason = "字体下载失败，请检查网络或在设置里指定字体"
            return False

        letter_percent = lambda v: None if v is None else v / 100.0
        spec = apply_overrides(
            info.type,
            main_size=self._optional_number(self._zh_font_size),
            sub_size=self._optional_number(self._en_font_size),
            scale=self._to_number(self._title_scale, 1.0, float),
            offset_y=self._optional_number(self._zh_font_offset),
            spacing=self._optional_number(self._title_spacing),
            sub_line_gap=self._optional_number(self._en_line_spacing),
            main_tracking=letter_percent(self._optional_number(self._zh_letter_spacing)),
            sub_tracking=letter_percent(self._optional_number(self._en_letter_spacing)),
        )

        display_font = None
        if info.display:
            display_path = self._fonts.resolve_font("展示", info.display, "", "style")
            display_font = str(display_path) if display_path else None

        library_dir = self._library_work_dir(library_name)
        if not library_dir.is_dir() or not any(
            entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS for entry in library_dir.iterdir()
        ):
            self._failure_reason = self._failure_reason or "没有可用的素材图片"
            return False

        if animated and self._preview_mode:
            width, height = PREVIEW_SIZE
        elif animated:
            width, height = (int(v) for v in self._animation_resolution.split("x"))
        else:
            width, height = int(self._resolution_config.width), int(self._resolution_config.height)

        bg_mode = "config" if force_bg_color else self._bg_color_mode
        return create_cover(
            index,
            animated,
            library_dir,
            title,
            fonts,
            spec,
            (width, height),
            image_count=self._style_item_count(),
            blur_size=50 if self._blur_size is None else self._blur_size,
            color_ratio=0.8 if self._color_ratio is None else self._color_ratio,
            bg_color_config={
                "mode": bg_mode,
                "custom_color": self._custom_bg_color,
                "config_color": config_bg_color,
            },
            animation_duration=12 if self._preview_mode else self._animation_duration,
            animation_fps=12 if self._preview_mode else self._animation_fps,
            animation_reduce_colors="medium" if self._preview_mode else self._animation_reduce_colors,
            stop_event=self._event,
            display_font=display_font,
        )

    # ------------------------------------------------------------------
    # 入库去重历史记录
    # ------------------------------------------------------------------

    def clean_cover_history(self, save: bool = True) -> List[Dict[str, Any]]:
        history = self.get_data("cover_history") or []
        cleaned = []
        for item in history:
            try:
                cleaned.append({
                    "server": item["server"],
                    "library_id": str(item["library_id"]),
                    "item_id": str(item["item_id"]),
                    "timestamp": float(item["timestamp"]),
                })
            except (KeyError, ValueError, TypeError):
                continue
        if save:
            self.save_data("cover_history", cleaned)
        return cleaned

    def update_cover_history(self, server: str, library_id: Any, item_id: Any):
        now = time.time()
        item_id_s = str(item_id)
        library_id_s = str(library_id)
        grouped = defaultdict(list)
        for item in self.clean_cover_history(save=False):
            grouped[(item["server"], item["library_id"])].append(item)
        key = (server, library_id_s)
        items = grouped[key]
        existing = next((i for i in items if str(i["item_id"]) == item_id_s), None)
        if existing:
            if existing["timestamp"] >= max(i["timestamp"] for i in items):
                return
            existing["timestamp"] = now
        else:
            items.append({"server": server, "library_id": library_id_s, "item_id": item_id_s, "timestamp": now})
        grouped[key] = sorted(items, key=lambda x: x["timestamp"], reverse=True)[:9]
        new_history = [item for lst in grouped.values() for item in lst]
        self.save_data("cover_history", new_history)
        return [item for item in new_history if str(item.get("library_id")) == library_id_s]
