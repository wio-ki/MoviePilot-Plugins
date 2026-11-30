import base64
import hmac
import importlib.util
import secrets
import datetime
import hashlib
import json
import mimetypes
import os
import re
import threading
import time
import shutil
import random
from collections import OrderedDict, defaultdict
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse, quote
from typing import Any, Dict, List, Optional, Tuple
import pytz
import yaml

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from PIL import Image, ImageFont

from app import schemas
from app.chain.mediaserver import MediaServerChain
from app.plugins import _PluginBase
from app.schemas.types import EventType, NotificationType

try:
    # MoviePilot V3
    from app.sdk.config import settings
    from app.sdk.events import eventmanager, Event
    from app.sdk.services import MediaServerHelper
    from app.sdk.logging import logger
    from app.sdk.media import MediaInfo
    from app.sdk.network import RequestUtils, UrlUtils
except ImportError:
    # MoviePilot V2
    from app.core.config import settings
    from app.core.event import eventmanager, Event
    from app.helper.mediaserver import MediaServerHelper
    from app.log import logger
    from app.schemas import MediaInfo
    from app.utils.http import RequestUtils
    from app.utils.url import UrlUtils

from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, TypeSpec, apply_overrides, style_info
from app.plugins.mediacovergenerator.style.covers import create_cover
from app.plugins.mediacovergenerator.style.framing import ALT_SUFFIX, IMAGE_EXTENSIONS
from app.plugins.mediacovergenerator.style.typography import is_cjk_text
from app.plugins.mediacovergenerator.style.quality import (ACCEPT_SCORE, GOOD_WIDE_SCORE, GOOD_WIDE_SCORE_ANIME,
                                                           POSTER_BONUS, Assessment, assess, rank)
from app.plugins.mediacovergenerator.ui import (
    STYLE_COUNT,
    PAGE_TABS,
    TITLE_EXAMPLE,
    build_form,
    build_page,
    default_form_model,
    node,
    style_label,
)
from app.plugins.mediacovergenerator.ui_presets import TYPOGRAPHY_PRESETS
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig
from app.plugins.mediacovergenerator.utils.network_helper import NetworkHelper, validate_font_file
from app.plugins.mediacovergenerator.utils.performance_helper import memory_efficient_operation
from app.plugins.mediacovergenerator.utils.preview_motion import prepare_lossless_motion

STATIC_STYLES = {f"static_{index}" for index in range(1, STYLE_COUNT + 1)}
ANIMATED_STYLES = {f"animated_{index}" for index in range(1, STYLE_COUNT + 1)}
ALL_STYLES = STATIC_STYLES | ANIMATED_STYLES

# 插件保存的封面文件名：时间戳[__媒体库名].扩展名（旧版本只有时间戳）
COVER_NAME_PATTERN = re.compile(
    r"^\d{4}(?:-\d{2}){5}(?:-\d{6}-(?P<owner>[0-9a-f]{16}))?(?:__(?P<library>.+))?\.(jpg|jpeg|png|gif|apng|webp)$",
    re.IGNORECASE,
)
LIVE_TV_TYPE = "livetv"
# 极影视（极空间）走 Emby 兼容接口
EMBY_COMPATIBLE_TYPES = ("emby", "zspace")
SUPPORTED_SERVER_TYPES = EMBY_COMPATIBLE_TYPES + ("jellyfin",)
SERVER_TYPE_NAMES = {"emby": "Emby", "zspace": "极影视", "jellyfin": "Jellyfin", "plex": "Plex",
                     "trimemedia": "飞牛影视", "ugreen": "绿联影视", "navidrome": "Navidrome"}
# 下载的素材：N.jpg 是这个条目的首选图，N.alt.jpg 是另一种比例的图
NUMBERED_IMAGE_PATTERN = re.compile(r"^[1-9][0-9]*(\.alt)?\.jpg$", re.IGNORECASE)
# 素材的长边上限。封面最大 1920 宽，再大只会多花下载时间
MATERIAL_MAX_SIZE = 1920
# 字体选「跟随风格」时，字体、字号、字距都由风格决定
AUTO_FONT = "auto"
FONT_BASE_URL = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/fonts/"
EXAMPLE_BASE_URL = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/images/"
EXAMPLE_NAME_PATTERN = re.compile(r"^(?:style_(\d{1,2})(?:_motion)?|type_[a-z]{2,16})\.webp$")
FONT_FILES = {
    "glowbold": "glowbold.otf",
    "glowheavy": "glowheavy.otf",
    "glowcond": "glowcond.otf",
    "serifblack": "serifblack.otf",
    "notoblack": "notoblack.otf",
    "notolight": "notolight.otf",
    "smiley": "smiley.ttf",
    "pangmen": "pangmen.ttf",
    "interbold": "interbold.ttf",
    "interblack": "interblack.ttf",
    "intersemi": "intersemi.ttf",
    "anton": "anton.ttf",
    "dmserif": "dmserif.ttf",
    "poppinsxb": "poppinsxb.ttf",
    "poppinssemi": "poppinssemi.ttf",
    "kronaone": "kronaone.ttf",
    "michroma": "michroma.ttf",
    "CaveatBrush": "caveatbrush.ttf",
    "EmblemaOne": "EmblemaOne.woff2",
    "Melete": "Melete.otf",
    "JosefinSans": "josefinsans.woff2",
    "LilitaOne": "lilitaone.woff2",
}
# 字体下载失败时退回这些体积较小的字体，不让封面因为缺字体而生成失败
FONT_FALLBACKS = {
    "glowbold": "smiley", "glowheavy": "smiley", "glowcond": "smiley", "serifblack": "smiley",
    "notoblack": "smiley", "notolight": "smiley", "pangmen": "smiley", "smiley": "notoblack",
    "interbold": "JosefinSans", "interblack": "JosefinSans", "intersemi": "JosefinSans",
    "anton": "JosefinSans", "dmserif": "JosefinSans", "poppinsxb": "JosefinSans", "poppinssemi": "JosefinSans",
    "kronaone": "JosefinSans", "michroma": "JosefinSans", "CaveatBrush": "JosefinSans",
}
# 字库最全的字体：风格字体缺字时（比如繁体、日文片名）换成它，不出现方框
WIDEST_FONT = "glowbold"
ANIMATION_RESOLUTIONS = ("320x180", "400x225", "480x270")
DEFAULT_ANIMATION_RESOLUTION = "400x225"
HISTORY_PAGE_SIZE = 8
# 选图：候选是需要数量的几倍，最多多少个，评分用的小图尺寸
SELECTION_POOL_FACTOR = 4
SELECTION_POOL_MAX = 36
SELECTION_PREVIEW_SIZE = 480
# 动画：条目的类型或媒体库的名字里有这些词。动画的背景图多是宣传图，和海报一样能用
ANIME_GENRES = ("动画", "动漫", "animation", "anime", "アニメ", "cartoon", "卡通")
ANIME_LIBRARY = re.compile(r"动漫|动画|番剧|新番|日番|卡通|anime|animation|アニメ|cartoon", re.IGNORECASE)
# 最新入库的单集连续这么多批都没有新的剧，就不再往后翻，直接用整部剧补足
STALE_EPISODE_BATCHES = 3
# 本地预览不上传，保留足够像素供高密度屏幕显示
PREVIEW_SIZE = (480, 270)
LIBRARY_CACHE_SECONDS = 120
THUMBNAIL_CACHE_SIZE = 256


def _api_root(service) -> str:
    """MoviePilot 会把 [HOST] 替换为带尾斜杠的服务器地址（含反代子路径）。"""
    return "[HOST]" if service.type == "jellyfin" else "[HOST]emby/"


class MediaCoverGenerator(_PluginBase):
    # 插件名称
    plugin_name = "动态封面工坊"
    # 插件描述
    plugin_desc = "让媒体库封面动起来：16 款 GIF 动态风格，Hills、yamby、小幻影视都能播放，支持 Emby/Jellyfin"
    # 插件图标（前端按地址缓存图标，换图时要换文件名）
    plugin_icon = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/icons/animated-cover.png"
    # 插件版本
    plugin_version = "2.6.0"
    # 插件作者
    plugin_author = "Kioo"
    # 作者主页
    author_url = "https://github.com/wio-ki"
    # 插件配置项ID前缀
    plugin_config_prefix = "mediacovergenerator_"
    # 加载顺序
    plugin_order = 2
    # 可使用的用户级别
    auth_level = 1

    # 退出事件
    _event = threading.Event()

    # 私有属性
    _scheduler = None
    mschain = None
    mediaserver_helper = None
    _enabled = False
    _update_now = False
    _transfer_monitor = True
    _notify = False
    _cron = None
    _delay = 60
    _rotate_style = False
    # 详情页里的插件宠物「咔嗒」
    _show_sidebar_nav = False
    _servers = None
    _selected_servers = []
    _all_libraries = []
    _include_libraries = []
    _sort_by = 'Random'
    _monitor_sort = ''
    _current_updating_items = set()
    _covers_output = ''
    _covers_input = ''
    # 正在生成本地预览：用固定的预览参数，不记入封面历史
    _preview_mode = False
    _zh_font_url = ''
    _en_font_url = ''
    _zh_font_path = ''
    _en_font_path = ''
    _title_config = ''
    _current_config = {}
    _cover_style = 'animated_1'
    _cover_style_base = 'static_1'
    _cover_style_variant = 'animated'
    _library_styles = {}
    _style_target = ''
    _font_path = ''
    _covers_path = ''
    _tab = 'style-tab'
    _zh_font_size = None
    _en_font_size = None
    _blur_size = 50
    _color_ratio = 0.8
    _use_primary = "auto"
    _seen_keys = set()
    _zh_font_custom = ''
    _en_font_custom = ''
    _zh_font_preset = AUTO_FONT
    _en_font_preset = AUTO_FONT
    _zh_font_offset = ''
    _title_spacing = ''
    _en_line_spacing = ''
    _zh_letter_spacing = None
    _en_letter_spacing = None
    _title_scale = 1.0
    _resolution = '720p'
    _custom_width = 1920
    _custom_height = 1080
    _resolution_config = None
    _animation_duration = 12
    _animation_fps = 15
    _animation_resolution = DEFAULT_ANIMATION_RESOLUTION
    _animation_reduce_colors = 'medium'
    _animation_image_count = 6
    _style_naming_v2 = True
    _sanitize_log_cache = set()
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

    def __init__(self):
        super().__init__()
        self._event = threading.Event()
        self._update_lock = threading.Lock()
        self._current_updating_items = set()
        self._seen_keys = set()
        self._sanitize_log_cache = set()
        self._run_style = None
        self._pending_history: List[Any] = []
        self._preview_stocked = False
        self._task: Dict[str, Any] = {"running": False}
        self._monitor_lock = threading.Lock()
        self._monitor_pending: Dict[str, Any] = {}
        self._monitor_timer = None
        self._monitor_batch_updated: set = set()
        self._thumbnail_cache: "OrderedDict[Tuple[Any, ...], bytes]" = OrderedDict()
        self._thumbnail_lock = threading.Lock()
        self._example_lock = threading.Lock()
        self._example_downloads: set = set()
        self._example_failures: Dict[str, float] = {}
        self._generation_lock = threading.Lock()
        self._library_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
        self._server_retry_at = 0.0
        self._history_visible = HISTORY_PAGE_SIZE
        self._clean_armed = ""

    def init_plugin(self, config: dict = None):
        # 重新加载前先停止旧任务；旧任务还在收尾时保留停止信号，由它结束时清除
        self.stop_service()
        self.mschain = MediaServerChain()
        self.mediaserver_helper = MediaServerHelper()
        self._servers = {}
        self._all_libraries = []
        self._library_cache = {}
        self._server_retry_at = 0.0
        self._monitor_sort = ''
        if not self._update_lock.locked():
            self._current_updating_items.clear()
            self._event.clear()
        data_path = self.get_data_path()
        (data_path / 'fonts').mkdir(parents=True, exist_ok=True)
        (data_path / 'input').mkdir(parents=True, exist_ok=True)
        self._covers_path = data_path / 'input'
        self._font_path = data_path / 'fonts'
        self._library_styles = self.__load_library_styles()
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

            # 样式命名升级兼容（仅对旧配置执行一次迁移）
            if not config.get("style_naming_v2"):
                if self._cover_style == 'single_1':
                    self._cover_style = 'static_1'
                elif self._cover_style == 'single_2':
                    self._cover_style = 'static_2'
                elif self._cover_style == 'multi_1':
                    self._cover_style = 'static_3'
            default_base, default_variant = self.__resolve_cover_style_ui(self._cover_style)
            self._cover_style_base = config.get("cover_style_base", default_base)
            self._cover_style_variant = config.get("cover_style_variant", default_variant)
            self._cover_style = self.__compose_cover_style(self._cover_style_base, self._cover_style_variant)
            self._zh_font_size = config.get("zh_font_size")
            self._en_font_size = config.get("en_font_size")
            self._blur_size = self.__to_number(config.get("blur_size"), 50, int)
            self._color_ratio = self.__to_number(config.get("color_ratio"), 0.8, float)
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
            self._title_scale = self.__to_number(config.get("title_scale"), 1.0, float)
            self._resolution = config.get("resolution", "720p")
            self._custom_width = config.get("custom_width", 1920)
            self._custom_height = config.get("custom_height", 1080)
            self._animation_duration = self.__clamp_value(
                self.__to_number(config.get("animation_duration"), 12, int), 1, 60, 12, "animation_duration", int)
            self._animation_fps = self.__clamp_value(
                self.__to_number(config.get("animation_fps"), 15, int), 1, 30, 15, "animation_fps", int)
            self._animation_resolution = config.get("animation_resolution", DEFAULT_ANIMATION_RESOLUTION)
            animation_reduce_colors = config.get("animation_reduce_colors", "medium")
            if isinstance(animation_reduce_colors, bool):
                self._animation_reduce_colors = "medium" if animation_reduce_colors else "off"
            elif animation_reduce_colors in ["off", "medium", "strong"]:
                self._animation_reduce_colors = animation_reduce_colors
            else:
                self._animation_reduce_colors = "medium"

            self._animation_image_count = config.get("animation_image_count", config.get("animated_2_image_count", 6))
            self._clean_images = config.get("clean_images", False)
            self._clean_fonts = config.get("clean_fonts", False)
            self._save_recent_covers = config.get("save_recent_covers", True)
            self._covers_history_limit_per_library = self.__clamp_value(
                config.get("covers_history_limit_per_library", 10),
                1,
                100,
                10,
                "covers_history_limit_per_library[init_plugin]",
                int,
            )
            self._covers_page_history_limit = self.__clamp_value(
                config.get("covers_page_history_limit", 50),
                1,
                500,
                50,
                "covers_page_history_limit[init_plugin]",
                int,
            )

        self._enabled = bool(self._enabled)
        self._transfer_monitor = bool(self._transfer_monitor)
        if isinstance(self._selected_servers, str):
            self._selected_servers = [self._selected_servers] if self._selected_servers.strip() else []
        if not isinstance(self._selected_servers, (list, tuple)):
            self._selected_servers = []
        self._selected_servers = list(dict.fromkeys(
            name for name in (self._selected_servers or []) if isinstance(name, str) and name.strip()
        ))
        self._include_libraries = self._include_libraries or []
        try:
            self._delay = max(0, int(self._delay or 0))
        except (TypeError, ValueError):
            logger.warning(f"入库延迟配置非法 ({self._delay})，已回退为 60 秒")
            self._delay = 60

        if self._resolution not in ["1080p", "720p", "480p"]:
            self._resolution = "720p"
        if self._animation_resolution not in ANIMATION_RESOLUTIONS:
            self._animation_resolution = DEFAULT_ANIMATION_RESOLUTION

        self._animation_image_count = self.__clamp_value(
            self._animation_image_count, 3, 12, 6, "animation_image_count[init_plugin]", int,
        )
        self._bg_color_mode = (config or {}).get("bg_color_mode", "auto")
        self._custom_bg_color = (config or {}).get("custom_bg_color", "")

        # 旧版本提供过实际不存在的字体预设，这里回退到跟随风格
        valid_fonts = {spec["value"] for spec in self.__font_specs()}
        if self._zh_font_preset not in valid_fonts:
            self._zh_font_preset = AUTO_FONT
        if self._en_font_preset not in valid_fonts:
            self._en_font_preset = AUTO_FONT
        typography_migrated = bool(config) and not config.get("covers_v3") and self.__migrate_redesign(config)
        if config and not config.get("covers_v5"):
            # 1.5.0 再次重做了全部风格和字体
            typography_migrated = self.__reset_typography()
            logger.info("封面风格和字体已全部更新，字体排版改为跟随风格，可以在设置的「字体排版」页调整")
        if config and not config.get("covers_v6"):
            # 1.7.0 起每个画框自动选海报或背景图。旧版的「海报」选项会把海报裁进宽画幅，这里改回自动一次
            self._use_primary = "auto"
            typography_migrated = True

        self._title_config_error = ""
        if self._title_config:
            self.__load_title_config(self._title_config)

        # 初始化分辨率配置（确保安全初始化）
        try:
            self._resolution_config = ResolutionConfig(self._resolution)
        except Exception as e:
            logger.warning(f"分辨率配置初始化失败，使用默认配置: {e}")
            self._resolution_config = ResolutionConfig("720p")

        if self._selected_servers:
            self.__refresh_missing_servers()
            self._all_libraries = []
            for server, service in self._servers.items():
                try:
                    if not service.instance.is_inactive():
                        self._all_libraries.extend(self.__get_all_libraries(server, service))
                    else:
                        logger.info(f"媒体服务器 {server} 未连接")
                except Exception as error:
                    # 媒体服务器不可用不应该影响插件加载
                    logger.warning(f"读取媒体服务器 {server} 的媒体库失败: {error}")
            for server in self._servers:
                libraries = [item for item in self._all_libraries if item["server"] == server]
                if libraries:
                    self._library_cache[server] = (time.monotonic(), libraries)
            # 每次加载都写一行当前状态，免得日志里最后一条还是保存前的「未选择媒体服务器」
            missing = [name for name in self._selected_servers if name not in self._servers]
            logger.info(f"已选择媒体服务器 {'、'.join(self._servers) or '无'}，读取到 {len(self._all_libraries)} 个媒体库"
                        + (f"；{'、'.join(missing)} 在 MoviePilot 中找不到或未启用" if missing else "")
                        + ("" if self._enabled else "；插件未启用"))
        else:
            hint = self.__server_hint()
            logger.info(f"未选择媒体服务器：{hint}" if hint else "未选择媒体服务器，请在插件设置的「基础」页选择并保存")

        cleanup_triggered = False
        if self._clean_images:
            self.__clean_generated_images()
            self._clean_images = False
            cleanup_triggered = True
        if self._clean_fonts:
            self.__clean_downloaded_fonts()
            self._clean_fonts = False
            cleanup_triggered = True
        if cleanup_triggered or typography_migrated:
            self.__update_config()

        if self._update_now:
            self._scheduler = BackgroundScheduler(timezone=settings.TZ)
            self._scheduler.add_job(func=self.__update_all_libraries, trigger='date',
                                    run_date=datetime.datetime.now(
                                        tz=pytz.timezone(settings.TZ)) + datetime.timedelta(seconds=3)
                                    )
            logger.info(f"媒体库封面更新服务启动，立即运行一次")
            # 关闭一次性开关
            self._update_now = False
            # 保存配置
            self.__update_config()
            # 启动服务
            if self._scheduler.get_jobs():
                self._scheduler.print_jobs()
                self._scheduler.start()

    @staticmethod
    def __to_number(value, default, cast_type):
        """把表单值转成数字；空值或非法值返回默认值。"""
        if value is None or value == "":
            return default
        try:
            return cast_type(float(value)) if cast_type is int else cast_type(value)
        except (TypeError, ValueError):
            logger.warning(f"配置值非法 ({value})，已回退默认值 {default}")
            return default

    def __clamp_value(self, value, minimum, maximum, default_value, name, cast_type):
        try:
            parsed = cast_type(value)
        except (ValueError, TypeError):
            logger.warning(f"{name} 配置值非法 ({value})，已回退默认值 {default_value}")
            return default_value

        if parsed < minimum or parsed > maximum:
            clamped = max(minimum, min(maximum, parsed))
            logger.warning(f"{name} 配置值超出范围 ({parsed})，已限制为 {clamped}")
            return clamped

        return parsed

    def __compose_cover_style(self, base_style: str, variant: str) -> str:
        base = base_style if base_style in STATIC_STYLES else "static_1"
        mode = variant if variant in ["static", "animated"] else "animated"
        suffix = base.split("_")[-1]
        return base if mode == "static" else f"animated_{suffix}"

    def __resolve_cover_style_ui(self, cover_style: str) -> Tuple[str, str]:
        if cover_style in ANIMATED_STYLES:
            return f"static_{cover_style.split('_')[-1]}", "animated"
        if cover_style in ALL_STYLES:
            return cover_style, "static"
        return "static_1", "animated"

    def __load_library_styles(self) -> Dict[str, str]:
        """媒体库单独设置的风格存在插件数据里，这样保存设置页时不会被表单内容覆盖。"""
        stored = self.get_data("library_styles")
        if not isinstance(stored, dict):
            return {}
        return {str(key): style for key, style in stored.items() if style in ALL_STYLES}

    def __library_style(self, key: str) -> str:
        """媒体库实际使用的风格：单独设置过的用自己的，其余跟随默认风格。"""
        return self._library_styles.get(key) or self._cover_style

    def __set_library_style(self, key: str, style: Optional[str]):
        """保存媒体库的单独风格；style 为空表示恢复跟随默认。"""
        if style:
            self._library_styles[key] = style
        else:
            self._library_styles.pop(key, None)
        self.save_data("library_styles", self._library_styles)
        logger.info(f"【MediaCoverGenerator】媒体库 {key} 的风格已设为: {style or '跟随默认'}")

    def __current_style(self) -> str:
        """当前生成使用的风格。任务开始时固定下来，运行中切换风格不影响正在处理的媒体库。"""
        return self._run_style or self._cover_style

    def __current_index(self) -> int:
        try:
            return max(1, min(STYLE_COUNT, int(self.__current_style().split("_")[-1])))
        except (TypeError, ValueError):
            return 1

    def __style_item_count(self) -> int:
        """静态封面用满一屏；动图还要加上轮播用的图，转场时才有新内容。"""
        slots = style_info(self.__current_index()).slots
        if self.__current_style() in ANIMATED_STYLES:
            return max(slots, int(self._animation_image_count))
        return slots

    def __get_required_items(self) -> int:
        """这一轮要准备多少个条目的素材。预览的全部风格共用一批素材，要够最多的那款用。"""
        if self._preview_mode:
            return max(max(entry.slots for entry in STYLE_CATALOG), int(self._animation_image_count))
        return self.__style_item_count()

    def __prefer_primary(self) -> bool:
        """优先下载海报还是背景图。默认跟随风格：竖向构图用海报，满幅构图用背景图。"""
        if self._use_primary in (None, "", "auto"):
            return style_info(self.__current_index()).poster
        return bool(self._use_primary)

    def __update_config(self):
        """
        更新配置
        """
        self._cover_style = self.__compose_cover_style(self._cover_style_base, self._cover_style_variant)
        self._animation_image_count = self.__clamp_value(
            self._animation_image_count, 3, 12, 6, "animation_image_count[save]", int,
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

    def get_state(self) -> bool:
        return self._enabled

    def __font_search_dirs(self) -> List[Path]:
        dirs: List[Path] = []
        if self._font_path:
            dirs.append(Path(self._font_path))
        repo_font_dir = Path(__file__).resolve().parents[2] / "fonts"
        dirs.append(repo_font_dir)
        unique_dirs: List[Path] = []
        seen = set()
        for directory in dirs:
            key = str(directory)
            if key in seen:
                continue
            seen.add(key)
            if directory.exists() and directory.is_dir():
                unique_dirs.append(directory)
        return unique_dirs

    def __find_font_file(self, aliases: List[str], exts: List[str]) -> Optional[str]:
        normalized_aliases = [item.lower() for item in aliases if item]
        normalized_aliases_compact = [re.sub(r'[\s_\-]+', '', item) for item in normalized_aliases]
        normalized_exts = [item.lower() for item in exts]
        for directory in self.__font_search_dirs():
            candidates = sorted(directory.iterdir(), key=lambda p: p.name.lower())
            for font_file in candidates:
                if not font_file.is_file():
                    continue
                suffix = font_file.suffix.lower()
                if suffix not in normalized_exts:
                    continue
                stem = font_file.stem.lower()
                # 自定义链接下载的字体不能冒充预设字体
                if stem.endswith("_custom"):
                    continue
                name = font_file.name.lower()
                stem_compact = re.sub(r'[\s_\-]+', '', stem)
                name_compact = re.sub(r'[\s_\-]+', '', name)
                if any(
                    alias in stem or alias in name or compact in stem_compact or compact in name_compact
                    for alias, compact in zip(normalized_aliases, normalized_aliases_compact)
                ):
                    return str(font_file)
        return None

    @staticmethod
    def __font_specs() -> List[Dict[str, Any]]:
        return [
            {"title": "跟随风格", "value": AUTO_FONT, "cjk": True, "aliases": []},
            {"title": "未来荧黑 Bold", "value": "glowbold", "cjk": True, "aliases": ["glowbold"]},
            {"title": "未来荧黑 Heavy", "value": "glowheavy", "cjk": True, "aliases": ["glowheavy"]},
            {"title": "未来荧黑长体 Heavy", "value": "glowcond", "cjk": True, "aliases": ["glowcond"]},
            {"title": "思源宋体 Black", "value": "serifblack", "cjk": True, "aliases": ["serifblack"]},
            {"title": "思源黑体 Black", "value": "notoblack", "cjk": True, "aliases": ["notoblack"]},
            {"title": "思源黑体 Light", "value": "notolight", "cjk": True, "aliases": ["notolight"]},
            {"title": "得意黑", "value": "smiley", "cjk": True, "aliases": ["smiley", "得意黑"]},
            {"title": "庞门正道粗书体", "value": "pangmen", "cjk": True, "aliases": ["pangmen", "庞门正道粗书体"]},
            {"title": "Inter Bold", "value": "interbold", "cjk": False, "aliases": ["interbold"]},
            {"title": "Inter Black", "value": "interblack", "cjk": False, "aliases": ["interblack"]},
            {"title": "Inter SemiBold", "value": "intersemi", "cjk": False, "aliases": ["intersemi"]},
            {"title": "Anton", "value": "anton", "cjk": False, "aliases": ["anton"]},
            {"title": "DM Serif Display", "value": "dmserif", "cjk": False, "aliases": ["dmserif"]},
            {"title": "Poppins ExtraBold", "value": "poppinsxb", "cjk": False, "aliases": ["poppinsxb"]},
            {"title": "Poppins SemiBold", "value": "poppinssemi", "cjk": False, "aliases": ["poppinssemi"]},
            {"title": "Krona One", "value": "kronaone", "cjk": False, "aliases": ["kronaone", "krona_one"]},
            {"title": "Michroma", "value": "michroma", "cjk": False, "aliases": ["michroma"]},
            {"title": "CaveatBrush", "value": "CaveatBrush", "cjk": False, "aliases": ["caveatbrush", "caveat_brush"]},
            {"title": "EmblemaOne", "value": "EmblemaOne", "cjk": False, "aliases": ["emblemaone", "emblema_one"]},
            {"title": "Melete", "value": "Melete", "cjk": False, "aliases": ["melete", "multi_1_en"]},
            {"title": "JosefinSans", "value": "JosefinSans", "cjk": False, "aliases": ["josefinsans", "josefin_sans"]},
            {"title": "LilitaOne", "value": "LilitaOne", "cjk": False, "aliases": ["lilitaone", "lilita_one"]},
        ]

    def __reset_typography(self) -> bool:
        """
        风格重做后，旧的字体选择、字号和字距是给旧构图调的，升级时清空，跟随新风格。
        用户自己提供的字体链接或路径保留。
        """
        self._zh_font_preset = AUTO_FONT
        self._en_font_preset = AUTO_FONT
        self._zh_font_size = self._en_font_size = None
        self._zh_font_offset = self._title_spacing = self._en_line_spacing = None
        self._zh_letter_spacing = self._en_letter_spacing = None
        self._title_scale = 1.0
        return True

    def __migrate_redesign(self, config: dict) -> bool:
        """
        从 1.3.0 之前升级：字体排版清空，动图的旧默认值换成适合 GIF 的新默认值。
        """
        self.__reset_typography()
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
        logger.info("封面风格已全部更新，字体排版改为跟随风格，可以在设置的「字体排版」页调整")
        return True

    def __get_font_presets(self, *, resolve_files: bool = True) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Dict[str, Optional[str]], Dict[str, Optional[str]]]:
        items: List[Dict[str, str]] = []
        paths: Dict[str, Optional[str]] = {}
        exts = [".ttf", ".otf", ".woff2", ".woff"]
        for spec in self.__font_specs():
            suffix = "" if spec["cjk"] else "（仅英文）"
            items.append({"title": f"{spec['title']}{suffix}", "value": spec["value"]})
            if spec["value"] == AUTO_FONT or not resolve_files:
                continue
            aliases = [*spec["aliases"], spec["value"].lower(), spec["title"].lower()]
            paths[spec["value"]] = self.__find_font_file(aliases, exts)
        return items, list(items), paths, dict(paths)

    def __clean_generated_images(self):
        removed = 0
        data_path = self.get_data_path()
        # 插件自己的目录可以整体清空
        owned_dirs: List[Path] = [data_path / "covers", data_path / "output", data_path / "preview"]
        if self._covers_path:
            owned_dirs.append(Path(self._covers_path))

        handled = set()
        for cache_dir in owned_dirs:
            if not cache_dir.is_dir():
                continue
            cache_key = str(cache_dir.resolve())
            if cache_key in handled:
                continue
            handled.add(cache_key)
            for entry in cache_dir.iterdir():
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink(missing_ok=True)
                    removed += 1
                except Exception as e:
                    logger.warning(f"清理图片失败 {entry}: {e}")

        # 用户指定的保存目录里可能有别的文件，只删除插件生成的封面
        if self._covers_output:
            custom_dir = Path(self._covers_output).expanduser()
            if custom_dir.is_dir() and str(custom_dir.resolve()) not in handled:
                for entry in custom_dir.iterdir():
                    if not entry.is_file() or not COVER_NAME_PATTERN.match(entry.name):
                        continue
                    try:
                        entry.unlink(missing_ok=True)
                        removed += 1
                    except Exception as e:
                        logger.warning(f"清理图片失败 {entry}: {e}")

        with self._thumbnail_lock:
            self._thumbnail_cache.clear()
        logger.info(f"清理图片完成，共清理 {removed} 项")

    def __clean_downloaded_fonts(self):
        if not self._font_path or not Path(self._font_path).exists():
            logger.info("清理字体：未找到字体目录，跳过")
            return
        removed = 0
        for entry in Path(self._font_path).iterdir():
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_file():
                    entry.unlink(missing_ok=True)
                    removed += 1
                elif entry.is_dir():
                    shutil.rmtree(entry)
                    removed += 1
            except Exception as e:
                logger.warning(f"清理字体失败 {entry}: {e}")
        self._zh_font_path = ""
        self._en_font_path = ""
        logger.info(f"清理字体完成，共清理 {removed} 项")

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
        """联邦产物就绪时声明 Vue 渲染模式（Web 端与 MoviePilot-App 三端通用），否则回退 Vuetify JSON。"""
        entry = Path(__file__).parent / "dist" / "assets" / "remoteEntry.js"
        if entry.is_file():
            return "vue", "dist/assets"
        return "vuetify", ""

    def get_sidebar_nav(self) -> List[Dict[str, Any]]:
        """可选的侧栏快捷入口，默认关闭，开启后同时出现在 Web 侧栏与 App 导航。"""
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
        """
        向 Web 和 App 的智能助手注册带原有互动的「咔嗒」舞台形象。
        """
        image = Path(__file__).parent / "dist" / "assets" / "kada-avatar.png"
        if not image.is_file():
            return []
        avatar = "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode("ascii")
        return [
            {
                "key": "kada",
                "name": "咔嗒",
                "description": "会走路的场记板，可以摸、拖动、喂爆米花，点聊天按钮打开助手。",
                "mode": "stage",
                "bubbles": "host",
                "component": "AgentPet",
                "api_version": 1,
                "preview": avatar,
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        """
        获取插件API
        [{
            "path": "/xx",
            "endpoint": self.xxx,
            "methods": ["GET", "POST"],
            "summary": "API说明"
        }]
        """
        actions = [
            ("/clean_images", self.api_clean_images, "立即清理封面图片缓存"),
            ("/clean_fonts", self.api_clean_fonts, "立即清理字体缓存"),
            ("/delete_saved_cover", self.api_delete_saved_cover, "删除一张已保存封面"),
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
            ("/generate_preview", self.api_generate_preview, "用媒体库的真实图片生成风格预览"),
            ("/clear_preview", self.api_clear_preview, "删除本地预览，恢复示例图"),
        ]
        response_model = self.__response_model()
        reads = [
            ("/state", self.api_state, "获取封面工坊详情页状态"),
            ("/task_state", self.api_task_state, "轮询封面生成实时进度"),
            ("/agent_pet_state", self.api_agent_pet_state, "获取助手咔嗒的封面任务状态"),
            ("/form_meta", self.api_form_meta, "获取封面工坊配置页元数据"),
            ("/form_libraries", self.api_form_libraries, "获取媒体库选项及标题模板"),
        ]
        result = [
            {"path": path, "endpoint": endpoint, "methods": [method], "auth": "bear",
             "response_model": response_model, "summary": summary}
            for method, routes in (("POST", actions), ("GET", reads))
            for path, endpoint, summary in routes
        ]
        result.extend([
            {"path": "/cover_file", "endpoint": self.api_saved_cover_image, "methods": ["GET"],
             "auth": "bear", "response_model": None, "summary": "下载已保存封面原图"},
            {"path": "/saved_cover_image", "endpoint": self.api_saved_cover_image, "methods": ["GET"],
             "auth": "apikey", "response_model": None, "summary": "获取已保存封面图片"},
        ])
        # 图片标签带不了登录凭据，动态预览走匿名路由，靠每次生成都换的随机令牌保护，只能取到生成好的预览。
        # 不支持匿名路由的 MoviePilot 版本不注册，页面上仍有内嵌的静态预览
        if self.__supports_anonymous_route():
            for path, endpoint, summary in (
                ("/example", self.api_example, "获取风格示例图"),
                ("/thumb", self.api_thumb, "获取封面缩略图"),
                ("/cover_raw", self.api_cover_raw, "获取历史封面原图预览"),
                ("/local_preview", self.api_local_preview, "获取本地生成的风格预览"),
            ):
                result.append({
                    "path": path, "endpoint": endpoint, "methods": ["GET"],
                    "allow_anonymous": True, "response_model": None, "summary": summary,
                })
        return result

    @staticmethod
    def __supports_anonymous_route() -> bool:
        return importlib.util.find_spec("app.adapters.web.plugin.routes") is not None

    @staticmethod
    def __response_model():
        response_model = getattr(schemas, "Response", None)
        if response_model is None:
            return None
        try:
            return response_model[Any]
        except TypeError:
            # V2 的 Response 不是泛型
            return response_model

    @classmethod
    def __api_response(cls, success: bool, message: str = "", data: Any = None):
        """同时满足 V3 的严格响应信封和 V2 的普通响应模型。"""
        return cls.__response_model()(success=success, message=message, data=data)

    def __api_prefix(self) -> str:
        plugin_id = getattr(self, "plugin_id", None) or self.__class__.__name__
        return f"plugin/{plugin_id}"

    def __source_plugin_slug(self) -> str:
        source = getattr(self, "plugin_source_id", None) or self.__class__.__name__
        return str(source).lower()

    def __asset_base(self) -> str:
        if self.__supports_anonymous_route():
            return f"/api/v1/{self.__api_prefix()}/example?v={self.plugin_version}&name="
        return EXAMPLE_BASE_URL

    def __set_page_tab(self, tab: str):
        """记住操作发生的页签，操作后页面刷新时停留在原处。"""
        valid_tabs = {item[0] for item in PAGE_TABS}
        if tab in valid_tabs:
            self._page_tab = tab

    def __confirm_clean(self, what: str) -> bool:
        """批量操作会影响多个文件或媒体库，第二次点击才执行。"""
        if self._clean_armed != what:
            self._clean_armed = what
            return False
        self._clean_armed = ""
        return True

    def api_clean_images(self, tab: str = "", confirmed: bool = False):
        self.__set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self.__confirm_clean("images"):
            return self.__api_response(True, "")
        try:
            logger.info("【MediaCoverGenerator】收到立即清理图片缓存请求")
            self.__clean_generated_images()
            self._clean_images = False
            self.__update_config()
            return self.__api_response(True, "图片缓存清理完成")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】立即清理图片失败: {e}", exc_info=True)
            return self.__api_response(False, f"图片缓存清理失败: {e}")

    def api_clean_fonts(self, tab: str = "", confirmed: bool = False):
        self.__set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self.__confirm_clean("fonts"):
            return self.__api_response(True, "")
        try:
            logger.info("【MediaCoverGenerator】收到立即清理字体缓存请求")
            self.__clean_downloaded_fonts()
            self._clean_fonts = False
            self.__update_config()
            return self.__api_response(True, "字体缓存清理完成")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】立即清理字体失败: {e}", exc_info=True)
            return self.__api_response(False, f"字体缓存清理失败: {e}")

    def api_delete_saved_cover(self, file: str = "", tab: str = ""):
        self.__set_page_tab(tab)
        try:
            target_file = self.__resolve_saved_cover_path(file)
            if not target_file:
                return self.__api_response(False, "文件不存在或不是插件生成的封面")
            target_file.unlink(missing_ok=True)
            logger.info(f"【MediaCoverGenerator】已删除封面文件: {target_file}")
            return self.__api_response(True, "封面文件删除成功")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】删除封面文件失败: {e}", exc_info=True)
            return self.__api_response(False, f"封面文件删除失败: {e}")

    def api_generate_now(self, library: str = "", tab: str = "", mode: str = "update"):
        """启动后台生成并立即返回，进度显示在详情页。"""
        self.__set_page_tab(tab)
        if mode not in ("update", "local", "retry"):
            return self.__api_response(False, "未知的封面操作")
        if mode != "update" and not any(
            item["value"] == library and getattr((self._servers or {}).get(item["server"]), "type", "") == "zspace"
            for item in self._all_libraries
        ):
            return self.__api_response(False, "请选择一个极空间媒体库")
        error = self.__start_generation(library, mode=mode)
        return self.__api_response(not error, error or "封面生成任务已在后台启动")

    def __start_generation(self, library: str = "", prepare=None, mode: str = "update") -> str:
        # 检查、批量改风格和标记任务必须连续完成，避免两个生成请求同时通过检查。
        with self._generation_lock:
            return self.__prepare_generation(library, prepare, mode)

    def __prepare_generation(self, library: str, prepare, mode: str) -> str:
        if not self._enabled:
            return "插件未启用，请先在设置页启用插件并保存"
        if not self._selected_servers:
            return "未选择媒体服务器，请先在设置页选择并保存"
        if not self._servers:
            self.__refresh_missing_servers()
        if not self._servers:
            return "已保存媒体服务器选择，但暂不可用，请检查 MoviePilot 媒体服务器设置"
        if self.__is_running():
            return "已有封面生成任务正在运行"

        if prepare:
            prepare()

        # 先清除信号再标记运行中：任务线程启动的这段时间里点「停止」也不会丢失
        self._event.clear()
        task = {"running": True, "total": 0, "done": 0, "current": ""}
        self._task = task
        try:
            threading.Thread(
                target=self.__run_in_background,
                args=((library or "").strip() or None, task, mode),
                name="MediaCoverGenerator",
                daemon=True,
            ).start()
        except Exception:
            self._task = {"running": False}
            raise
        logger.info(f"【MediaCoverGenerator】已启动后台生成，风格: {self._cover_style}，媒体库: {library or '全部'}")
        return ""

    def api_reset_library_styles(self, tab: str = "", confirmed: bool = False):
        self.__set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self.__confirm_clean("reset_styles"):
            return self.__api_response(True, "")
        count = len(self._library_styles)
        self._library_styles = {}
        self.save_data("library_styles", self._library_styles)
        self._style_target = ""
        message = f"已让 {count} 个媒体库恢复跟随默认风格" if count else "没有单独设置风格的媒体库"
        logger.info(f"【MediaCoverGenerator】{message}")
        return self.__api_response(True, message)

    def api_assign_styles(self, tab: str = "", generate: bool = False, confirmed: bool = False):
        self.__set_page_tab(tab)
        if confirmed:
            self._clean_armed = ""
        elif not self.__confirm_clean("assign_generate" if generate else "assign_styles"):
            return self.__api_response(True, "")
        if not self._all_libraries:
            return self.__api_response(False, "还没有读取到媒体库，请先在设置中选择媒体服务器并保存")
        libraries = [item for item in self._all_libraries if self.__in_batch(item["value"], item.get("type"))]

        def assign():
            styles = dict(self._library_styles)
            styles.update({item["value"]: f"animated_{index % STYLE_COUNT + 1}"
                           for index, item in enumerate(libraries)})
            self.save_data("library_styles", styles)
            self._library_styles = styles
            logger.info(f"【MediaCoverGenerator】已按顺序给 {len(libraries)} 个媒体库分配动态风格")

        if generate:
            error = self.__start_generation(prepare=assign)
            if error:
                return self.__api_response(False, error)
        else:
            assign()
        message = f"已按 1 到 {STYLE_COUNT} 的顺序给 {len(libraries)} 个媒体库分配动态风格"
        return self.__api_response(True, message + ("，已开始生成" if generate else ""))

    def __run_in_background(self, library_key: Optional[str], task: Dict[str, Any], mode: str):
        try:
            self.__update_all_libraries(library_key=library_key, mode=mode)
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】后台生成失败: {e}", exc_info=True)
        finally:
            # 任务没能真正开始时才需要复位；这里只认自己的状态，不能覆盖下一个任务
            if self._task is task:
                self._task = {"running": False}

    def __is_running(self) -> bool:
        return self._update_lock.locked() or bool(self._task.get("running"))

    def api_stop_task(self, tab: str = ""):
        self.__set_page_tab(tab)
        _, message = self.stop_task()
        return self.__api_response(True, message)

    def api_refresh(self, tab: str = ""):
        self.__set_page_tab(tab)
        self._clean_armed = ""
        return self.__api_response(True, "")

    def api_history_more(self, tab: str = ""):
        self.__set_page_tab(tab)
        self._history_visible += HISTORY_PAGE_SIZE * 2
        return self.__api_response(True, "")

    def __apply_style(self, target_style: str):
        self._cover_style = target_style
        self._cover_style_base, self._cover_style_variant = self.__resolve_cover_style_ui(target_style)
        self.__update_config()
        logger.info(f"【MediaCoverGenerator】已保存封面风格: {target_style}")

    def api_set_cover_style(self, style: str = "", tab: str = ""):
        self.__set_page_tab(tab)
        target_style = (style or "").strip()
        if target_style not in ALL_STYLES:
            return self.__api_response(False, f"不支持的风格: {target_style}")
        try:
            self.__apply_style(target_style)
            return self.__api_response(True, f"已保存风格: {target_style}")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】保存封面风格失败: {e}", exc_info=True)
            return self.__api_response(False, f"保存风格失败: {e}")

    def __get_cover_style_parts(self, style: Optional[str] = None) -> Tuple[str, int]:
        style = (style or self._cover_style or "animated_1").strip()
        variant = "animated" if style.startswith("animated_") else "static"
        try:
            index = int(style.split("_")[-1])
        except (TypeError, ValueError):
            index = 1
        return variant, max(1, min(STYLE_COUNT, index))

    def __save_target_style(self, library: str, style: str):
        """library 为空时保存默认风格，否则只保存这个媒体库的风格。"""
        if library:
            self.__set_library_style(library, style)
        else:
            self.__apply_style(style)

    def api_select_style(self, index: int = 1, tab: str = "", library: str = ""):
        self.__set_page_tab(tab)
        try:
            key = (library or "").strip()
            self._style_target = key
            variant, _ = self.__get_cover_style_parts(self.__library_style(key))
            self.__save_target_style(key, f"{variant}_{max(1, min(STYLE_COUNT, int(index)))}")
            return self.__api_response(True, "风格已切换")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】选择风格失败: {e}", exc_info=True)
            return self.__api_response(False, f"选择风格失败: {e}")

    def api_set_style_variant(self, variant: str = "animated", tab: str = "", library: str = ""):
        self.__set_page_tab(tab)
        try:
            key = (library or "").strip()
            self._style_target = key
            _, index = self.__get_cover_style_parts(self.__library_style(key))
            safe_variant = "static" if variant == "static" else "animated"
            self.__save_target_style(key, f"{safe_variant}_{index}")
            return self.__api_response(True, "已切换")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】切换静态/动态失败: {e}", exc_info=True)
            return self.__api_response(False, f"切换失败: {e}")

    def api_style_target(self, library: str = "", tab: str = ""):
        self.__set_page_tab(tab)
        self._style_target = (library or "").strip()
        return self.__api_response(True, "")

    def api_clear_library_style(self, library: str = "", tab: str = ""):
        self.__set_page_tab(tab)
        try:
            self.__set_library_style((library or "").strip(), None)
            return self.__api_response(True, "已恢复跟随默认风格")
        except Exception as e:
            logger.error(f"【MediaCoverGenerator】恢复默认风格失败: {e}", exc_info=True)
            return self.__api_response(False, f"恢复失败: {e}")

    def api_generate_preview(self, library: str = "", tab: str = ""):
        """用媒体库的真实图片生成全部风格的预览。只生成不上传，不会改动媒体库封面。"""
        self.__set_page_tab(tab)
        if not self._enabled:
            return self.__api_response(False, "插件未启用，请先在设置页启用插件并保存")
        if not self._servers:
            return self.__api_response(False, "媒体服务器连接信息为空，请检查设置并保存后重试")
        if self.__is_running():
            return self.__api_response(False, "已有封面生成任务正在运行")
        self._event.clear()
        task = {"running": True, "total": STYLE_COUNT, "done": 0, "current": "准备预览素材"}
        self._task = task
        threading.Thread(target=self.__run_preview, args=((library or "").strip(), task),
                         name="MediaCoverGeneratorPreview", daemon=True).start()
        return self.__api_response(True, "预览正在后台生成，不会改动媒体库封面")

    def api_clear_preview(self, tab: str = ""):
        self.__set_page_tab(tab)
        meta = self.__local_preview_meta()
        if meta:
            shutil.rmtree(self.__preview_root() / meta["token"], ignore_errors=True)
        self.save_data("local_preview", {})
        return self.__api_response(True, "已恢复示例图")

    def api_example(self, name: str = "", v: str = ""):
        from fastapi.responses import FileResponse, RedirectResponse, Response
        match = EXAMPLE_NAME_PATTERN.fullmatch(name)
        if not match or (match.group(1) is not None and not 1 <= int(match.group(1)) <= STYLE_COUNT):
            return Response(status_code=404)
        for root in (Path(__file__).parent / "examples", self.__example_cache_dir()):
            target = root / name
            if target.is_file() and target.resolve().parent == root.resolve():
                return FileResponse(str(target), media_type="image/webp",
                                    headers={"Cache-Control": "public, max-age=604800"})
        self.__queue_example_download(name)
        return RedirectResponse(EXAMPLE_BASE_URL + name, status_code=302, headers={"Cache-Control": "no-store"})

    def __example_cache_dir(self) -> Path:
        """示例图缓存按插件版本分目录，升级后旧图自然失效，重新下载当前版本的示例。"""
        return self.get_data_path() / "examples" / self.plugin_version

    def __queue_example_download(self, name: str):
        with self._example_lock:
            if name in self._example_downloads or time.monotonic() < self._example_failures.get(name, 0):
                return
            self._example_downloads.add(name)
        try:
            threading.Thread(target=self.__download_example, args=(name,),
                             name="MediaCoverGeneratorExample", daemon=True).start()
        except Exception as error:
            with self._example_lock:
                self._example_downloads.discard(name)
                self._example_failures[name] = time.monotonic() + 600
            logger.warning(f"启动示例图下载失败 {name}: {error}")

    def __download_example(self, name: str):
        # 独立下载避免网络助手的字体错误日志影响可选示例图；限制流大小也避免坏响应耗尽磁盘。
        success = False
        temporary = None
        try:
            import requests
            target = self.__example_cache_dir() / name
            temporary = target.with_suffix(f".{secrets.token_hex(8)}.temp")
            target.parent.mkdir(parents=True, exist_ok=True)
            for strategy, url, proxies in self.__download_strategies(EXAMPLE_BASE_URL + name):
                try:
                    with requests.get(url, stream=True, timeout=(15, 30), proxies=proxies,
                                      headers={"User-Agent": "MoviePilot-MediaCoverGenerator/2.1"}) as response:
                        response.raise_for_status()
                        size = 0
                        with temporary.open("wb") as output:
                            for chunk in response.iter_content(chunk_size=64 * 1024):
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
        except Exception as error:
            logger.warning(f"缓存示例图失败 {name}: {error}")
        finally:
            try:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            except OSError:
                pass
            with self._example_lock:
                self._example_downloads.discard(name)
                if success:
                    self._example_failures.pop(name, None)
                else:
                    self._example_failures[name] = time.monotonic() + 600
            if not success:
                logger.warning(f"示例图 {name} 暂不可用，10 分钟后再尝试缓存")

    def api_thumb(self, token: str = "", file: str = "", w: str = "640"):
        from fastapi.responses import Response
        if not hmac.compare_digest(str(token).encode("utf-8"), self.__pet_token().encode("utf-8")):
            return Response(status_code=404)
        target = self.__resolve_saved_cover_path(file)
        if not target:
            return Response(status_code=404)
        try:
            width = int(w)
        except (TypeError, ValueError):
            width = 640
        if width not in (320, 480, 640, 960):
            width = 640
        data = self.__thumbnail_bytes(target, (width, width * 9 // 16), 82)
        if not data:
            return Response(status_code=404)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})

    def __thumb_url(self, cover: Dict[str, Any], width: int) -> str:
        return (f"/api/v1/{self.__api_prefix()}/thumb?token={quote(self.__pet_token(), safe='')}"
                f"&file={quote(cover['name'], safe='')}&w={width}&v={int(cover['mtime_ts'])}")

    def __cover_raw_url(self, cover: Dict[str, Any]) -> str:
        return (f"/api/v1/{self.__api_prefix()}/cover_raw?token={quote(self.__pet_token(), safe='')}"
                f"&file={quote(cover['name'], safe='')}&v={int(cover['mtime_ts'])}")

    def api_cover_raw(self, token: str = "", file: str = ""):
        from fastapi.responses import FileResponse, Response
        if not hmac.compare_digest(str(token).encode("utf-8"), self.__pet_token().encode("utf-8")):
            return Response(status_code=404)
        target = self.__resolve_saved_cover_path(file)
        if not target:
            return Response(status_code=404)
        mime_type, _ = mimetypes.guess_type(str(target))
        return FileResponse(
            path=str(target),
            media_type=mime_type or "image/jpeg",
            headers={"Cache-Control": "private, max-age=604800"},
        )

    def api_local_preview(self, token: str = "", index: int = 0, still: int = 0, webp: int = 0):
        """路径只由保存的令牌和序号组成，不接受外部传入的路径。"""
        from fastapi.responses import FileResponse, Response
        meta = self.__local_preview_meta()
        if not meta or not hmac.compare_digest(str(token), meta["token"]) or index not in meta["styles"]:
            return Response(status_code=404)
        extension, mime = ("jpg", "image/jpeg") if still == 1 else (
            ("webp", "image/webp") if webp == 1 else ("gif", "image/gif")
        )
        target = self.__preview_root() / meta["token"] / f"style_{index}.{extension}"
        if not target.is_file():
            return Response(status_code=404)
        return FileResponse(path=str(target), media_type=mime,
                            headers={"Cache-Control": "private, max-age=86400, immutable"})

    def api_agent_pet_state(self) -> Dict[str, Any]:
        """
        通过宿主的鉴权 API 获取舞台状态，不下发旧版匿名轮询令牌。
        """
        task = dict(self._task)
        if self._update_lock.locked():
            task["running"] = True
        _, last_message = self.__run_summary()
        return self.__api_response(True, "", self.__pet_state(task, last_message))

    def __pet_token(self) -> str:
        token = getattr(self, "_pet_token_cache", None)
        if token:
            return token
        try:
            value = self.get_data("pet_token")
            if isinstance(value, str) and re.fullmatch(r"[\w-]{16,64}", value):
                token = value
            else:
                token = secrets.token_urlsafe(16)
                self.save_data("pet_token", token)
        except Exception:
            token = secrets.token_urlsafe(16)
        self._pet_token_cache = token
        return token

    def __pet_state(self, task, last_message) -> Dict[str, Any]:
        """供页面和咔嗒轮询共用的插件状态。"""
        failed = re.search(r"失败\s*(\d+)", last_message or "")
        current = str(task.get("current") or "")
        return {
            "enabled": bool(self._enabled),
            "noServer": not self._selected_servers,
            "running": bool(task.get("running")),
            "done": int(task.get("done") or 0),
            "total": int(task.get("total") or 0),
            "failed": int(failed.group(1)) if failed else 0,
            "style": style_info(self.__current_index()).name,
            "library": current.split("：", 1)[-1].replace("（入库更新）", "").strip(),
            "auto": "（入库更新）" in current,
            "ts": round(time.time(), 3),
        }

    def __preview_root(self) -> Path:
        return self.get_data_path() / "preview"

    def __local_preview_meta(self) -> Optional[Dict[str, Any]]:
        meta = self.get_data("local_preview")
        if not isinstance(meta, dict) or not meta.get("token") or not re.fullmatch(r"[\w-]+", str(meta["token"])):
            return None
        styles = [int(item) for item in meta.get("styles") or [] if isinstance(item, int) or str(item).isdigit()]
        if not styles or not (self.__preview_root() / meta["token"]).is_dir():
            return None
        return {**meta, "styles": styles}

    def __local_preview_context(self) -> Optional[Dict[str, Any]]:
        """支持匿名路由时按需加载图片，旧版本仍内嵌静态图。"""
        meta = self.__local_preview_meta()
        if not meta:
            return None
        folder = self.__preview_root() / meta["token"]
        styles: Dict[int, Dict[str, Optional[str]]] = {}
        anonymous = self.__supports_anonymous_route()
        for index in meta["styles"]:
            still_path = folder / f"style_{index}.jpg"
            if anonymous:
                try:
                    revision = still_path.stat().st_mtime_ns
                except OSError:
                    continue
                still = (f"/api/v1/{self.__api_prefix()}/local_preview?token={meta['token']}"
                         f"&index={index}&still=1&v={revision}")
            else:
                still = self.__thumbnail(still_path, (320, 180), 62)
            if not still:
                continue
            asset_url = f"/api/v1/{self.__api_prefix()}/local_preview?token={meta['token']}&index={index}"
            gif = motion = None
            if anonymous:
                try:
                    revision = (folder / f"style_{index}.gif").stat().st_mtime_ns
                    gif = f"{asset_url}&v={revision}"
                except OSError:
                    pass
                try:
                    revision = (folder / f"style_{index}.webp").stat().st_mtime_ns
                    motion = f"{asset_url}&webp=1&v={revision}"
                except OSError:
                    pass
            styles[index] = {
                "still": still,
                "gif": gif,
                "motion": motion,
            }
        if not styles:
            return None
        # 预览是用当时的风格代码画的，风格更新以后它就过期了，页面上要说一声
        return {"library": meta.get("library") or "", "time": meta.get("time") or "", "styles": styles,
                "stale": meta.get("digest") != self.__styles_digest()}

    def __styles_digest(self) -> str:
        """风格代码的摘要，用来判断本地预览是不是更新前生成的。"""
        digest = getattr(self, "_styles_digest_cache", None)
        if not digest:
            hasher = hashlib.md5()
            for name in ("catalog.py", "covers.py", "poster_covers.py", "typography.py"):
                try:
                    hasher.update((Path(__file__).parent / "style" / name).read_bytes())
                except OSError:
                    pass
            digest = self._styles_digest_cache = hasher.hexdigest()[:10]
        return digest

    def __run_preview(self, library_key: str, task: Dict[str, Any]):
        if not self._update_lock.acquire(blocking=False):
            if self._task is task:
                self._task = {"running": False}
            return
        folder = None
        message = ""
        try:
            found = self.__find_library(library_key)
            if not found:
                message = "预览没有生成：没有找到可用的媒体库"
                return
            service, library = found
            name = library["Name"]
            self._preview_mode = True
            try:
                self.__get_fonts()
            except Exception as error:
                logger.warning(f"预览：准备字体失败: {error}")
            self._preview_stocked = False
            token = secrets.token_urlsafe(18)
            folder = self.__preview_root() / token
            folder.mkdir(parents=True, exist_ok=True)
            done: List[int] = []
            for index in range(1, STYLE_COUNT + 1):
                if self._event.is_set():
                    break
                self._run_style = f"animated_{index}"
                task["current"] = f"预览 {name}：{style_info(index).name}"
                self._failure_reason = ""
                try:
                    image_data = self.__build_library_image(service, library)
                    if image_data and self.__store_preview(folder, index, image_data):
                        done.append(index)
                    else:
                        logger.warning(f"预览：{style_info(index).name} 没有生成：{self._failure_reason}")
                except Exception as error:
                    logger.error(f"预览：{style_info(index).name} 生成失败: {error}", exc_info=True)
                task["done"] = index
            if not done:
                shutil.rmtree(folder, ignore_errors=True)
                message = "预览已停止" if self._event.is_set() else f"预览没有生成：{self._failure_reason or '媒体库里没有可用的图片'}"
                return
            previous = self.__local_preview_meta()
            self.save_data("local_preview", {
                "token": token, "library": name, "key": library_key,
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"), "styles": done,
                "digest": self.__styles_digest(),
            })
            if previous and previous["token"] != token:
                shutil.rmtree(self.__preview_root() / previous["token"], ignore_errors=True)
            message = f"预览已生成：用「{name}」生成了 {len(done)} 款，媒体库封面没有改动"
            logger.info(message)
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
                except Exception as error:
                    logger.debug(f"记录预览结果失败: {error}")
            self._update_lock.release()

    def __find_library(self, library_key: str):
        """按键找到媒体库；没有指定时取第一个参与批量更新的媒体库。"""
        fallback = None
        for server, service in (self._servers or {}).items():
            for library in self.__get_server_libraries(service) or []:
                library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
                key = f"{server}-{library_id}"
                if library_key and key == library_key:
                    return service, library
                if not fallback and self.__in_batch(key, library.get("CollectionType")):
                    fallback = (service, library)
        return None if library_key else fallback

    @staticmethod
    def __store_preview(folder: Path, index: int, image_base64: str) -> bool:
        raw = base64.b64decode(image_base64)
        with Image.open(BytesIO(raw)) as image:
            still = image.convert("RGB")
            still.save(folder / f"style_{index}.jpg", quality=88)
        if raw[:3] == b"GIF":
            source = folder / f"style_{index}.gif"
            source.write_bytes(raw)
            try:
                prepare_lossless_motion(source)
            except (OSError, ValueError, RuntimeError) as error:
                logger.warning(f"预览：风格 {index} 的无损缓存未生成，保留原 GIF：{error}")
        return True

    def api_saved_cover_image(self, file: str = ""):
        target_file = self.__resolve_saved_cover_path(file)
        if not target_file:
            return self.__api_response(False, "图片不存在")
        mime_type, _ = mimetypes.guess_type(str(target_file))
        if not mime_type:
            mime_type = "image/jpeg"
        from fastapi.responses import FileResponse
        return FileResponse(path=str(target_file), media_type=mime_type)

    def get_service(self) -> List[Dict[str, Any]]:
        """
        注册插件公共服务
        """
        services = []
        if self._enabled and self._cron:
            try:
                trigger = CronTrigger.from_crontab(self._cron)
            except (TypeError, ValueError) as error:
                logger.error(f"定时更新封面 Cron 配置无效: {error}")
            else:
                services.append({
                    "id": "MediaCoverGenerator",
                    "name": "媒体库封面更新服务",
                    "trigger": trigger,
                    "func": self.__scheduled_update,
                    "kwargs": {}
                })

        # 总是显示停止按钮，以便中断长时间运行的任务
        services.append({
            "id": "StopMediaCoverGenerator",
            "name": "停止当前更新任务",
            "trigger": None,
            "func": self.stop_task,
            "kwargs": {}
        })
        return services

    def __scheduled_update(self):
        """
        定时任务的入口。开启轮换时默认风格与单独设置的风格各进一款，保留静态或动态类型。
        保存后的风格也用于后续入库更新。
        """
        if self._rotate_style and not self.__is_running():
            variant, index = self.__get_cover_style_parts()
            next_index = index % STYLE_COUNT + 1
            self._cover_style = f"{variant}_{next_index}"
            self._cover_style_base, self._cover_style_variant = self.__resolve_cover_style_ui(self._cover_style)
            self.__update_config()
            styles = {}
            for key, style in self._library_styles.items():
                own_variant, own_index = self.__get_cover_style_parts(style)
                styles[key] = f"{own_variant}_{own_index % STYLE_COUNT + 1}"
            self.save_data("library_styles", styles)
            self._library_styles = styles
            logger.info(f"定时轮换风格：默认使用「{style_info(next_index).name}」，{len(styles)} 个单独设置的媒体库各进一款")
        return self.__update_all_libraries(mode="scheduled")

    def stop_task(self):
        """
        手动停止当前正在执行的任务
        """
        if not self.__is_running():
            return True, "当前没有正在执行的封面更新任务"
        if not self._event.is_set():
            logger.info("正在发送停止任务信号...")
            self._event.set()
            return True, "已发送停止信号，请等待当前操作清理完成"
        return True, "任务正在停止中"

    def __server_configs(self) -> List[Any]:
        try:
            return [config for config in self.mediaserver_helper.get_configs().values()
                    if config.type in SUPPORTED_SERVER_TYPES]
        except Exception as error:
            logger.warning(f"读取媒体服务器配置失败: {error}")
            return []

    def __refresh_missing_servers(self) -> None:
        """
        宿主服务初始化完成后重试解析已保存的服务器，不改写用户选择。
        """
        now = time.monotonic()
        if self._servers or not self._selected_servers or now < self._server_retry_at:
            return
        self._server_retry_at = now + 15
        try:
            self._servers = self.mediaserver_helper.get_services(name_filters=self._selected_servers) or {}
        except Exception as error:
            logger.warning(f"重新读取已选媒体服务器失败：{error}")

    def __server_hint(self) -> str:
        """MoviePilot 里配了服务器、插件却一个都选不了时，说明原因。"""
        if self.__server_configs():
            return ""
        try:
            configs = list(self.mediaserver_helper.get_configs(include_disabled=True).values())
        except TypeError:
            # 旧版 MoviePilot 的 get_configs 没有 include_disabled 参数
            configs = list(self.mediaserver_helper.get_configs().values())
        except Exception as error:
            logger.debug(f"读取媒体服务器配置失败: {error}")
            return ""
        if not configs:
            return "MoviePilot 里还没有配置媒体服务器，请先在「设定 → 媒体服务器」中添加"
        disabled = [config.name for config in configs
                    if config.type in SUPPORTED_SERVER_TYPES and getattr(config, "enabled", True) is False]
        if disabled:
            return f"媒体服务器 {'、'.join(disabled)} 在 MoviePilot 中未启用，请先在「设定 → 媒体服务器」中启用"
        labels = [(config.name, SERVER_TYPE_NAMES.get(config.type, config.type)) for config in configs]
        others = "、".join(name if name == label else f"{name}（{label}）" for name, label in labels)
        return f"本插件支持 Emby、Jellyfin 和极影视，MoviePilot 里配置的 {others} 不受支持"

    def __libraries_for_form(self, servers: Optional[List[str]] = None) -> List[Dict[str, str]]:
        """列出所有已配置服务器的媒体库，这样勾选新服务器后无需先保存就能选媒体库。"""
        result: List[Dict[str, str]] = []
        now = time.monotonic()
        for config in self.__server_configs():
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
                    libraries = self.__get_all_libraries(name, service)
            except Exception as error:
                logger.warning(f"读取媒体服务器 {name} 的媒体库失败: {error}")
            if not libraries and cached:
                libraries = cached[1]
            self._library_cache[name] = (now if libraries else now - LIBRARY_CACHE_SECONDS + 15, libraries)
            result.extend(libraries)
        return result

    def __title_config_from_libraries(self, libraries: List[Dict[str, str]], existing: Optional[str] = None) -> str:
        """在现有标题配置后补上尚未配置的媒体库，已有内容保持不变。"""
        existing_text = ((self._title_config or "") if existing is None else existing).rstrip()
        configured = set(self.__load_title_config(existing_text)) if existing_text else set()
        blocks = [existing_text] if existing_text else []
        seen = set()
        labels = {
            "电影": "MOVIES", "电视剧": "TV SHOWS", "国产剧": "CHINESE DRAMAS",
            "国漫": "CHINESE ANIMATION", "韩剧": "KOREAN DRAMAS", "美剧": "US TV SHOWS",
            "日番": "ANIME", "日剧": "JAPANESE DRAMAS", "泰剧": "THAI DRAMAS",
            "综艺": "VARIETY SHOWS", "合集": "COLLECTIONS", "纪录片": "DOCUMENTARIES",
            "动画": "ANIMATION", "音乐": "MUSIC",
        }
        categories = {"movies": "MOVIES", "tvshows": "TV SHOWS", "music": "MUSIC",
                      "boxsets": "COLLECTIONS", "homevideos": "HOME VIDEOS"}
        for library in libraries:
            name = library.get("library") or library.get("name") or ""
            if not name or name in configured or name in seen:
                continue
            seen.add(name)
            quoted_name = json.dumps(name, ensure_ascii=False)
            subtitle = labels.get(name.strip()) or (name.strip().upper() if name.isascii() else
                       categories.get(str(library.get("type") or "").lower(), "MEDIA LIBRARY"))
            blocks.append(f'{quoted_name}:\n  - {quoted_name}\n  - {json.dumps(subtitle, ensure_ascii=False)}')
        return "\n".join(blocks) + "\n" if blocks else ""

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """
        拼装插件配置页面
        """
        if self.get_render_mode()[0] == "vue":
            return [], default_form_model()
        self._page_tab = "style"
        self._style_target = ""
        self._history_visible = HISTORY_PAGE_SIZE
        self._clean_armed = ""
        zh_font_items, en_font_items, _, _ = self.__get_font_presets()
        libraries = self.__libraries_for_form()
        library_items = [
            {"title": library["name"], "value": library["value"], "server": library["server"]}
            for library in libraries
        ]
        ctx = {
            "asset_base": self.__asset_base(),
            "server_items": [{"title": config.name, "value": config.name} for config in self.__server_configs()],
            "server_hint": self.__server_hint() or "支持 Emby、Jellyfin 和极影视",
            # 媒体库选项跟随已选服务器变化，表达式在前端按当前表单值计算
            "library_items_expr": "{{ %s.filter(item => (selected_servers || []).includes(item.server)) }}"
                                  % json.dumps(library_items, ensure_ascii=False),
            "title_from_libraries": self.__title_config_from_libraries(libraries),
            "zh_font_items": zh_font_items,
            "en_font_items": en_font_items,
        }
        return build_form(ctx), default_form_model()

    def __run_summary(self) -> Tuple[str, str]:
        last_run = self.get_data("last_run") or {}
        if not isinstance(last_run, dict) or not last_run.get("time"):
            return "", ""
        return str(last_run.get("time")), str(last_run.get("message") or "")

    def get_dashboard_meta(self) -> Optional[List[Dict[str, str]]]:
        """在首页的组件选择中注册咔嗒。"""
        return [{"key": "kada", "name": "动态封面工坊 · 咔嗒"}]

    def get_dashboard(self, key: str, **kwargs) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], Optional[List[dict]]]]:
        """首页只带一张示例图和轻量状态，宠物沿用详情页的匿名地址。"""
        if key != "kada":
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
        # 默认风格直接读配置，避免媒体库单独生成时临时风格覆盖首页预览。
        _variant, index = self.__get_cover_style_parts(self._cover_style)
        info = style_info(index)
        asset_base = self.__asset_base()
        task = dict(self._task)
        if self._update_lock.locked():
            task["running"] = True
        last_time, last_message = self.__run_summary()
        lines = [f"当前风格 · {info.name}", f"{len(self._all_libraries or [])} 个媒体库"]
        if task.get("running"):
            lines.append(f"正在生成 {int(task.get('done') or 0)}/{int(task.get('total') or 0)}")
        elif last_time:
            lines.append(f"上次更新 {last_time}")
        elements = [node("div", cls="d-flex align-center ga-3", content=[
            node("img", src=f"{asset_base}style_{index}.webp", alt=info.name, width=120,
                 style="width:120px;border-radius:8px;flex-shrink:0"),
            node("div", cls="text-caption", content=[node("div", text=line) for line in lines]),
        ])]
        return ({"cols": 12, "md": 6, "lg": 4},
                {"refresh": 20, "border": True, "title": "动态封面工坊", "subtitle": "媒体库动态封面"}, elements)

    def get_widgets(self) -> List[Dict[str, Any]]:
        """声明 MoviePilot App（iOS / Android / HarmonyOS）原生桌面小组件。"""
        return [
            {
                "key": "overview",
                "name": "动态封面工坊",
                "description": "实时查看当前封面风格、媒体库数量与封面生成进度",
                "kind": "custom",
            }
        ]

    def get_widget_data(self, key: str = "overview") -> Optional[Dict[str, Any]]:
        """返回 App 桌面小组件快照与声明式布局树（严格满足 ≤5 层、≤40 节点、静态资源白名单）。"""
        if key and key not in ("overview", "default", "kada"):
            return None
        variant, index = self.__get_cover_style_parts(self._cover_style)
        info = style_info(index)
        task = dict(self._task)
        running = bool(task.get("running") or self._update_lock.locked())
        done = int(task.get("done") or 0)
        total = max(1, int(task.get("total") or 1))
        last_time, last_message = self.__run_summary()
        total_libs = len(self._all_libraries or [])
        own_count = sum(1 for item in (self._all_libraries or []) if self._library_styles.get(item.get("value")))
        variant_label = "动态" if variant == "animated" else "静态"
        artwork_path = f"/api/v1/plugin/file/{self.__source_plugin_slug()}/examples/style_{index}.webp"

        status_text = (
            f"正在生成 {done}/{int(task.get('total') or 0)}" if running and task.get("total")
            else ("正在生成…" if running else (f"上次更新 {last_time}" if last_time else "准备就绪"))
        )
        children: List[Dict[str, Any]] = [
            {
                "type": "row",
                "gap": 8,
                "align": "center",
                "children": [
                    {
                        "type": "image",
                        "url": artwork_path,
                        "width": 96,
                        "height": 54,
                        "cornerRadius": 8,
                    },
                    {
                        "type": "column",
                        "gap": 3,
                        "children": [
                            {
                                "type": "text",
                                "text": f"{index:02d} {info.name} · {variant_label}",
                                "size": "md",
                                "weight": "bold",
                                "maxLines": 1,
                            },
                            {
                                "type": "text",
                                "text": f"{total_libs} 个媒体库" + (f" · {own_count} 个独享" if own_count else ""),
                                "size": "sm",
                                "tone": "secondary",
                                "maxLines": 1,
                            },
                            {
                                "type": "badge",
                                "text": status_text,
                                "tone": "accent" if running else ("success" if self._enabled else "warning"),
                            },
                        ],
                    },
                ],
            }
        ]
        if running:
            ratio = min(1.0, max(0.05, done / total)) if task.get("total") else 0.15
            current_lib = str(task.get("current") or "").split("：", 1)[-1].replace("（入库更新）", "").strip()
            children.append({
                "type": "progress",
                "label": f"正在处理：{current_lib}" if current_lib else "正在生成封面…",
                "value": round(ratio, 3),
                "valueText": f"{done}/{int(task.get('total') or 0)}" if task.get("total") else "进行中",
                "tone": "accent",
            })
        elif last_message:
            children.append({
                "type": "text",
                "text": last_message,
                "size": "xs",
                "tone": "secondary",
                "maxLines": 1,
            })

        return {
            "kind": "custom",
            "title": "动态封面工坊",
            "subtitle": f"{index:02d} {info.name} · {variant_label}",
            "accentHex": "#2FA97C",
            "artworkPath": artwork_path,
            "updatedAt": time.time(),
            "metrics": [
                {"id": "style", "label": "当前风格", "value": f"{index:02d} {info.name}", "subValue": variant_label, "tone": "accent"},
                {"id": "libs", "label": "媒体库", "value": str(total_libs), "subValue": f"{own_count} 独享" if own_count else "统一风格", "tone": "default"},
                {"id": "state", "label": "运行状态", "value": "生成中" if running else ("已启用" if self._enabled else "未启用"), "subValue": last_time or "尚未运行", "tone": "success" if self._enabled else "warning"},
            ],
            "items": [
                {"id": "summary", "title": last_message or status_text, "trailing": last_time or ""}
            ],
            "layout": {
                "type": "column",
                "gap": 6,
                "children": children,
            },
        }

    @staticmethod
    def __style_catalog_payload() -> List[Dict[str, Any]]:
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

    def __page_checks(self) -> List[Dict[str, Any]]:
        checks = [{
            "ok": self._enabled,
            "title": "插件已启用" if self._enabled else "插件未启用",
            "note": "" if self._enabled else "在设置中启用后才能生成封面",
        }]
        if not self._selected_servers:
            checks.append({"ok": False, "title": "未选择媒体服务器",
                           "note": self.__server_hint() or "在设置的「基础」页选择"})
        for server in self._selected_servers:
            service = (self._servers or {}).get(server)
            connected = False
            try:
                connected = bool(service) and not service.instance.is_inactive()
            except Exception as error:
                logger.debug(f"检查媒体服务器 {server} 失败: {error}")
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
        _, _, zh_paths, en_paths = self.__get_font_presets()
        spec = style_info(self.__current_index()).type
        main_choice = self._zh_font_custom or self._zh_font_preset
        sub_choice = self._en_font_custom or self._en_font_preset
        zh_ready = self._zh_font_custom or zh_paths.get(spec.main_font if main_choice == AUTO_FONT else main_choice)
        en_ready = self._en_font_custom or en_paths.get(spec.sub_font if sub_choice == AUTO_FONT else sub_choice)
        checks.append({
            "ok": True,
            "title": "字体已就绪" if zh_ready and en_ready else "字体将在首次生成时下载",
            "note": f"主标题 {'跟随风格' if main_choice == AUTO_FONT else main_choice}，"
                    f"副标题 {'跟随风格' if sub_choice == AUTO_FONT else sub_choice}",
        })
        has_ffmpeg = bool(shutil.which("ffmpeg"))
        checks.append({
            "ok": has_ffmpeg,
            "title": "ffmpeg 可用" if has_ffmpeg else "未找到 ffmpeg",
            "note": "" if has_ffmpeg else "动态封面需要 ffmpeg，没有时会自动生成静态封面",
        })
        return checks

    def __dir_size(self, directory: Path, pattern: Optional[re.Pattern] = None) -> int:
        total = 0
        try:
            for root, _dirs, files in os.walk(directory):
                for name in files:
                    if pattern and not pattern.match(name):
                        continue
                    try:
                        total += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        continue
        except OSError:
            return total
        return total

    def __cache_sizes(self) -> Tuple[str, str]:
        data_path = self.get_data_path()
        image_bytes = sum(self.__dir_size(data_path / name) for name in ("input", "output", "covers", "preview"))
        if self._covers_output:
            custom_dir = Path(self._covers_output).expanduser()
            if custom_dir.is_dir() and custom_dir.resolve() != (data_path / "output").resolve():
                image_bytes += self.__dir_size(custom_dir, COVER_NAME_PATTERN)
        return self.__format_size(image_bytes), self.__format_size(self.__dir_size(data_path / "fonts"))

    def __history_view(self, all_covers, *, for_json: bool, anonymous: bool, visible: int) -> Dict[str, Any]:
        limit = self.__clamp_value(self._covers_page_history_limit, 1, 500, 50,
                                   "covers_page_history_limit[get_page]", int)
        history = []
        if visible:
            for cover in all_covers[:min(limit, visible)]:
                source = self.__thumb_url(cover, 640) if anonymous else self.__thumbnail(cover["file"])
                if not source:
                    continue
                encoded_name = quote(cover["name"], safe="")
                if for_json:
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
                        "src": source,
                        "raw_url": self.__cover_raw_url(cover) if anonymous else source,
                        "download_api_path": f"/api/v1/{self.__api_prefix()}/cover_file?file={encoded_name}",
                        "mime_type": mime_type or ("image/gif" if ext == ".gif" else "image/jpeg"),
                        "is_animated": ext in (".gif", ".apng", ".webp"),
                    })
                else:
                    history.append({**cover, "src": source, "encoded_name": encoded_name})
        return {"history": history, "history_total": min(limit, len(all_covers))}

    def __library_view(self, *, all_covers=(), anonymous: bool = False, discover: bool = False) -> Dict[str, Any]:
        if discover and self._selected_servers and not self._all_libraries:
            self.__refresh_missing_servers()
            self._all_libraries = self.__libraries_for_form(self._selected_servers)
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
            cover = latest_by_library.get(self.__sanitize_filename(library_name))
            entry_dict: Dict[str, Any] = {
                "name": library_name,
                "server": library.get("server", ""),
                "key": key,
                "encoded_key": quote(key, safe=""),
                "zspace": getattr((self._servers or {}).get(library.get("server")), "type", "") == "zspace",
                "active": self.__in_batch(key, library.get("type")),
                "status": status_map.get(key),
                "thumb": (self.__thumb_url(cover, 480) if anonymous else
                          self.__thumbnail(cover["file"], (224, 126), 60)) if cover else None,
                "raw_url": (self.__cover_raw_url(cover) if anonymous else None) if cover else None,
                "own_style": self._library_styles.get(key) or "",
            }
            if entry_dict["own_style"]:
                own_variant, own_index = self.__get_cover_style_parts(entry_dict["own_style"])
                entry_dict["own_variant"], entry_dict["own_index"] = own_variant, own_index
            libraries.append(entry_dict)
        style_target = self._style_target if any(item["key"] == self._style_target for item in libraries) else ""
        return {
            "libraries": libraries,
            "library_active": sum(1 for library in libraries if library["active"]),
            "style_target": style_target,
            "libraries_pending": bool(self._selected_servers and not self._all_libraries),
        }

    def __maintenance_view(self) -> Dict[str, Any]:
        image_cache, font_cache = self.__cache_sizes()
        return {"checks": self.__page_checks(), "cache_images": image_cache, "cache_fonts": font_cache}

    def __page_warnings(self) -> List[str]:
        warnings = []
        if not self._enabled:
            warnings.append("插件尚未启用，请在设置中启用并保存")
        if not self._selected_servers:
            warnings.append(self.__server_hint() or "还没有选择媒体服务器，请在设置中选择并保存")
        elif not self._servers:
            warnings.append("已保存媒体服务器选择，但暂不可用；请确认 MoviePilot 中的服务器已启用并连接")
        if self._title_config_error:
            warnings.append("标题配置无法解析，暂时只会使用媒体库名称作为标题")
        return warnings

    def __build_page_state(self, *, for_json: bool = False, history_limit_override: int = 0,
                           summary_only: bool = False, include_preview: bool = True) -> Dict[str, Any]:
        if not summary_only and self._selected_servers and not self._servers:
            self.__refresh_missing_servers()
        style_variant, style_index = self.__get_cover_style_parts()
        page_tab = self._page_tab if self._page_tab in {item[0] for item in PAGE_TABS} else "style"
        anonymous = self.__supports_anonymous_route()
        all_covers = () if summary_only else self.__list_saved_covers()
        library_view = self.__library_view(all_covers=all_covers, anonymous=anonymous, discover=not summary_only)

        # 先读运行状态再读结果：任务恰好在两次读取之间结束时，也不会显示空闲却配上一轮的结果
        task = dict(self._task)
        if self._update_lock.locked():
            task["running"] = True
        current_raw = str(task.get("current") or "")
        task["library"] = current_raw.split("：", 1)[-1].replace("（入库更新）", "").strip()
        last_time, last_message = self.__run_summary()
        local_preview = self.__local_preview_context() if include_preview and (for_json or page_tab == "style") else None
        if for_json and local_preview and isinstance(local_preview.get("styles"), dict):
            local_preview = {
                **local_preview,
                "styles": {str(k): v for k, v in local_preview["styles"].items()},
            }

        state: Dict[str, Any] = {
            "plugin_version": self.plugin_version,
            "source_plugin_slug": self.__source_plugin_slug(),
            "asset_base": self.__asset_base(),
            "static_asset_base": f"/api/v1/plugin/file/{self.__source_plugin_slug()}/examples/",
            "rotate_style": bool(self._rotate_style),
            "cron": self._cron or "",
            "anonymous": anonymous,
            "local_preview": local_preview,
            "api_prefix": self.__api_prefix(),
            "enabled": self._enabled,
            "warnings": self.__page_warnings(),
            "style_index": style_index,
            "style_variant": style_variant,
            "style_count": STYLE_COUNT,
            "task": task,
            "page_tab": page_tab,
            "last_run_text": last_time,
            "last_result": last_message,
            "history_limit": self._covers_history_limit_per_library,
            "clean_armed": self._clean_armed,
            **library_view,
        }
        if not summary_only:
            visible = (history_limit_override or self._history_visible) if (for_json or anonymous or page_tab == "history") else 0
            state.update(self.__history_view(all_covers, for_json=for_json, anonymous=anonymous, visible=visible))
            state.update(self.__maintenance_view())
        if for_json:
            state["styles"] = self.__style_catalog_payload()
        else:
            state["hero_image"] = self.__thumbnail(all_covers[0]["file"], (160, 90), 50) if all_covers else None
        return state

    def api_state(self, history_limit: int = 0, view: str = "full"):
        """按界面提供快照，保留旧联邦产物使用的完整状态。"""
        try:
            if view == "history":
                data = self.__history_view(self.__list_saved_covers(), for_json=True,
                                           anonymous=self.__supports_anonymous_route(),
                                           visible=max(1, history_limit or HISTORY_PAGE_SIZE))
            elif view == "maintain":
                data = self.__maintenance_view()
            elif view in ("libraries", "targets"):
                data = self.__library_view(all_covers=self.__list_saved_covers() if view == "libraries" else (),
                                           anonymous=self.__supports_anonymous_route(), discover=True)
                data["warnings"] = self.__page_warnings()
            elif view in ("full", "summary", "dashboard"):
                data = self.__build_page_state(for_json=True, history_limit_override=max(0, history_limit),
                                               summary_only=view != "full", include_preview=view != "dashboard")
            else:
                return self.__api_response(False, "未知的详情视图")
            return self.__api_response(True, "", data)
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】读取状态快照失败: {error}", exc_info=True)
            return self.__api_response(False, f"读取状态失败: {error}")

    def api_task_state(self):
        """后台生成期间的高频轻量进度接口（避免重复扫描缩略图与目录体积）。"""
        task = dict(self._task)
        if self._update_lock.locked():
            task["running"] = True
        current_raw = str(task.get("current") or "")
        task["library"] = current_raw.split("：", 1)[-1].replace("（入库更新）", "").strip()
        last_time, last_message = self.__run_summary()
        status_map = self.get_data("library_status") or {}
        if not isinstance(status_map, dict):
            status_map = {}
        return self.__api_response(True, "", {
            "running": bool(task.get("running")),
            "done": int(task.get("done") or 0),
            "total": int(task.get("total") or 0),
            "current": current_raw,
            "library": task["library"],
            "last_run_text": last_time,
            "last_result": last_message,
            "library_status": status_map,
        })

    def api_form_meta(self, include_config: bool = True, view: str = "full"):
        """Vue 联邦配置页使用的选项与示例元数据。"""
        try:
            if view not in ("full", "basic", "advanced"):
                return self.__api_response(False, "未知的设置视图")
            data: Dict[str, Any] = {}
            if view in ("full", "basic"):
                configs = self.__server_configs()
                names = dict.fromkeys([*(item.name for item in configs), *self._selected_servers])
                data.update({
                    "plugin_version": self.plugin_version,
                    "source_plugin_slug": self.__source_plugin_slug(),
                    "server_items": [{"title": name, "value": name} for name in names],
                    "server_hint": (self.__server_hint() if not configs else "") or "支持 Emby、Jellyfin 和极影视",
                    "style_count": STYLE_COUNT,
                })
                if include_config:
                    data["saved_config"] = self.get_config(getattr(self, "plugin_id", None)) or {}
                    data["default_model"] = default_form_model()
            if view in ("full", "advanced"):
                zh_font_items, en_font_items, _, _ = self.__get_font_presets(resolve_files=False)
                data.update({
                    "asset_base": self.__asset_base(),
                    "static_asset_base": f"/api/v1/plugin/file/{self.__source_plugin_slug()}/examples/",
                    "title_example": TITLE_EXAMPLE,
                    "zh_font_items": zh_font_items,
                    "en_font_items": en_font_items,
                    "styles": self.__style_catalog_payload(),
                    "typography_presets": TYPOGRAPHY_PRESETS,
                })
            if view == "full" and "default_model" not in data:
                data["default_model"] = default_form_model()
            return self.__api_response(True, "", data)
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】读取配置元数据失败: {error}", exc_info=True)
            return self.__api_response(False, f"读取配置元数据失败: {error}")

    def api_form_libraries(self, servers: Optional[str] = None):
        """
        在设置首屏之外读取媒体库，并为各库提供可独立合并的标题块。
        """
        selected = None
        if servers is not None:
            try:
                selected = json.loads(servers)
                if not isinstance(selected, list) or not all(isinstance(name, str) for name in selected):
                    raise ValueError()
            except ValueError:
                return self.__api_response(False, "媒体服务器选项无效")
        libraries = self.__libraries_for_form(selected) if selected != [] else []
        return self.__api_response(True, "", {"library_items": [
            {"title": item["name"], "value": item["value"], "server": item["server"],
             "name": item["library"], "template": self.__title_config_from_libraries([item], existing="")}
            for item in libraries
        ]})

    def get_page(self) -> List[dict]:
        if self.get_render_mode()[0] == "vue":
            return []
        return build_page(self.__build_page_state(for_json=False))

    def __list_saved_covers(self) -> List[Dict[str, Any]]:
        """列出插件保存的封面（不读取图片内容），按时间倒序。"""
        items: List[Dict[str, Any]] = []
        seen = set()
        for directory in self.__get_saved_cover_dirs():
            if str(directory) in seen or not directory.is_dir():
                continue
            seen.add(str(directory))
            try:
                entries = list(directory.iterdir())
            except OSError as error:
                logger.debug(f"读取封面目录失败 {directory}: {error}")
                continue
            for file_path in entries:
                match = COVER_NAME_PATTERN.match(file_path.name)
                if not match or not file_path.is_file():
                    continue
                try:
                    stat = file_path.stat()
                except OSError:
                    continue
                library = match["library"] or ""
                items.append({
                    "name": file_path.name,
                    "file": file_path,
                    "library": library,
                    "owner": match["owner"],
                    "title": library or "历史封面",
                    "mtime_ts": float(stat.st_mtime),
                    "mtime": datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%m-%d %H:%M"),
                    "size": self.__format_size(stat.st_size),
                })
        items.sort(key=lambda item: item["mtime_ts"], reverse=True)
        return items

    def __thumbnail(self, file_path: Path, size: Tuple[int, int] = (320, 180), quality: int = 65) -> Optional[str]:
        data = self.__thumbnail_bytes(file_path, size, quality)
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("utf-8") if data else None

    def __thumbnail_bytes(self, file_path: Path, size: Tuple[int, int] = (320, 180), quality: int = 65) -> Optional[bytes]:
        """缓存 JPEG 字节，让匿名图片路由和旧版页面共用解码结果。"""
        try:
            cache_key = (str(file_path), file_path.stat().st_mtime, size)
        except OSError:
            return None
        with self._thumbnail_lock:
            cached = self._thumbnail_cache.get(cache_key)
            if cached:
                self._thumbnail_cache.move_to_end(cache_key)
                return cached
        try:
            with Image.open(file_path) as image:
                if getattr(image, "is_animated", False):
                    image.seek(0)
                thumb = image.convert("RGB")
                thumb.thumbnail(size)
                buffer = BytesIO()
                thumb.save(buffer, format="JPEG", quality=quality)
        except Exception as error:
            logger.debug(f"生成缩略图失败 {file_path}: {error}")
            return None
        source = buffer.getvalue()
        with self._thumbnail_lock:
            self._thumbnail_cache[cache_key] = source
            while len(self._thumbnail_cache) > THUMBNAIL_CACHE_SIZE:
                self._thumbnail_cache.popitem(last=False)
        return source

    @staticmethod
    def __format_size(size_bytes: int) -> str:
        try:
            size = float(size_bytes)
        except (TypeError, ValueError):
            return "0 B"
        units = ["B", "KB", "MB", "GB"]
        for unit in units:
            if size < 1024 or unit == units[-1]:
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} {unit}"
            size /= 1024
        return f"{int(size_bytes)} B"

    def __get_saved_cover_dirs(self) -> List[Path]:
        result: List[Path] = []
        if self._covers_output:
            result.append(Path(self._covers_output).expanduser())
        data_path = self.get_data_path()
        default_output = data_path / "output"
        result.append(default_output)
        unique: List[Path] = []
        seen = set()
        for directory in result:
            key = str(directory)
            if key in seen:
                continue
            seen.add(key)
            unique.append(directory)
        return unique

    def __resolve_saved_cover_path(self, raw_name: str) -> Optional[Path]:
        """只接受文件名，且必须是保存目录下插件生成的封面。"""
        raw_name = str(raw_name or "").strip()
        name = Path(raw_name).name
        if name != raw_name or "/" in name or "\\" in name or not COVER_NAME_PATTERN.fullmatch(name):
            return None
        for directory in self.__get_saved_cover_dirs():
            candidate = directory / name
            if candidate.is_file() and candidate.resolve().parent == directory.resolve():
                return candidate
        return None

    def __get_recent_cover_output_dir(self) -> Path:
        if self._covers_output:
            return Path(self._covers_output).expanduser()
        return self.get_data_path() / "output"

    @eventmanager.register(EventType.PluginAction)
    def update_covers(self, event: Event):
        """
        远程全量同步
        """
        if not event:
            return
        event_data = event.event_data
        if not event_data or event_data.get("action") != "update_covers":
            return
        channel, user = event_data.get("channel"), event_data.get("user")
        if not self._enabled:
            self.post_message(channel=channel, title="媒体库封面插件未启用", userid=user)
            return
        self.post_message(channel=channel, title="开始更新媒体库封面 ...", userid=user)

        def run():
            tips = self.__update_all_libraries(send_notification=False)
            self.post_message(channel=channel, title=tips, userid=user)

        # 全量更新可能持续很久，不占用事件线程
        threading.Thread(target=run, name="MediaCoverGenerator", daemon=True).start()

    def __schedule_monitor(self, key: str, handler) -> None:
        """
        入库事件先进入队列，延迟结束后统一处理。

        批量入库时事件线程不会被长时间占用，同一媒体的多次入库也只处理一次。
        """
        with self._monitor_lock:
            self._monitor_pending[key] = handler
            if self._monitor_timer is None:
                logger.info(f"将在 {self._delay} 秒后更新入库媒体所在媒体库的封面")
                timer = threading.Timer(self._delay, self.__flush_monitor)
                timer.daemon = True
                self._monitor_timer = timer
                timer.start()

    def __flush_monitor(self):
        with self._monitor_lock:
            handlers = list(self._monitor_pending.values())
            self._monitor_pending.clear()
            self._monitor_timer = None
        self._monitor_batch_updated = set()
        for handler in handlers:
            if not self._enabled or not self._transfer_monitor:
                return
            try:
                handler()
            except Exception as error:
                logger.error(f"入库监控处理失败: {error}", exc_info=True)

    @eventmanager.register(EventType.TransferComplete)
    def update_library_cover(self, event: Event):
        """
        媒体整理完成后，更新所在库封面
        """
        if not self._enabled or not self._transfer_monitor:
            return
        event_data = event.event_data
        if not event_data:
            return
        mediainfo: MediaInfo = event_data.get("mediainfo")
        if not mediainfo:
            return
        self.__schedule_monitor(f"transfer:{mediainfo.title_year}", lambda: self.__handle_transfer(mediainfo))

    def __handle_transfer(self, mediainfo: MediaInfo):
        try:
            # Query the item in media server
            existsinfo = self.mschain.media_exists(mediainfo=mediainfo)
            if not existsinfo or not existsinfo.itemid:
                self.mschain.sync()
                existsinfo = self.mschain.media_exists(mediainfo=mediainfo)
                if not existsinfo or not existsinfo.itemid:
                    logger.warning(f"{mediainfo.title_year} 不存在媒体库中，可能服务器还未扫描完成，建议设置合适的延迟时间")
                    return

            # Get item details including backdrop
            iteminfo = self.mschain.iteminfo(server=existsinfo.server, item_id=existsinfo.itemid)
            if not iteminfo:
                logger.warning(f"获取 {mediainfo.title_year} 详情失败")
                return

            self.__update_library_cover_item(
                server=existsinfo.server,
                item_id=existsinfo.itemid,
                iteminfo=iteminfo,
                title_year=mediainfo.title_year,
            )
        except Exception as error:
            logger.error(f"入库监控查询 {mediainfo.title_year} 失败: {error}", exc_info=True)

    @eventmanager.register(EventType.WebhookMessage)
    def update_library_cover_webhook(self, event: Event):
        """Update a library cover when Emby reports a new item via Webhook."""
        if not self._enabled or not self._transfer_monitor:
            return

        event_info = getattr(event, "event_data", None)
        if not event_info:
            return
        event_type = getattr(event_info, "event", None)
        if isinstance(event_info, dict):
            event_type = event_info.get("event")
            get_value = event_info.get
        else:
            get_value = lambda key, default=None: getattr(event_info, key, default)
        if event_type != "library.new":
            return

        server = get_value("server_name")
        item_id = get_value("item_id")
        if not server or not item_id or not self._servers or server not in self._servers:
            logger.debug("忽略缺少媒体服务器或媒体项 ID 的新入库 Webhook")
            return
        item_name = get_value("item_name")
        self.__schedule_monitor(
            f"webhook:{server}:{item_id}",
            lambda: self.__handle_webhook(server, item_id, item_name),
        )

    def __handle_webhook(self, server, item_id, item_name):
        try:
            iteminfo = self.mschain.iteminfo(server=server, item_id=item_id)
            if not iteminfo:
                logger.warning(f"Webhook 新入库媒体 {item_name or item_id} 详情获取失败")
                return

            title_year = item_name or getattr(iteminfo, "name", None) or str(item_id)
            self.__update_library_cover_item(
                server=server,
                item_id=item_id,
                iteminfo=iteminfo,
                title_year=title_year,
            )
        except Exception as error:
            logger.error(f"Webhook 入库监控更新失败: {error}", exc_info=True)

    def __update_library_cover_item(self, server, item_id, iteminfo, title_year):
        """Resolve an item to its library and update that library cover."""
        library_id = None
        library = {}
        service = self._servers.get(server) if self._servers else None
        libraries = []
        if service:
            libraries = self.__get_server_libraries(service)
        if libraries:
            # V3 MediaServerItem exposes its library ID; use it before path matching.
            item_library_id = getattr(iteminfo, "library", None)
            if isinstance(iteminfo, dict):
                item_library_id = iteminfo.get("library") or iteminfo.get("LibraryId")
            if item_library_id:
                library = next(
                    (
                        candidate for candidate in libraries
                        if str(candidate.get("Id") or candidate.get("ItemId"))
                        == str(item_library_id)
                    ),
                    None,
                )
            if not library:
                item_path = getattr(iteminfo, "path", None)
                if isinstance(iteminfo, dict):
                    item_path = iteminfo.get("path") or iteminfo.get("Path")
                library = next(
                    (
                        candidate for candidate in libraries
                        if candidate.get('Locations', [])
                        and any(
                            self.__path_is_under(item_path, path)
                            for path in candidate.get('Locations', [])
                        )
                    ),
                    None,
                )

        if not library:
            logger.warning(f"找不到 {title_year} 所在媒体库")
            return
        if service.type in EMBY_COMPATIBLE_TYPES:
            library_id = library.get("Id")
        else:
            library_id = library.get("ItemId")
        if self._include_libraries and f"{server}-{library_id}" not in self._include_libraries:
            logger.info(f"{server}：{library['Name']} 不在列表中，跳过更新封面")
            return

        update_key = (server, str(library_id))
        if update_key in self._monitor_batch_updated:
            # 更新时已按最新入库排序，同一批事件里每个媒体库更新一次就够了
            logger.info(f"媒体库 {server}：{library['Name']} 本批已更新，跳过 {title_year}")
            return
        if update_key in self._current_updating_items:
            logger.info(f"媒体库 {server}：{library['Name']} 的项目 {title_year} 正在更新中，跳过此次更新")
            return
        # self.clean_cover_history(save=True)
        old_history = self.get_data('cover_history') or []
        # 新增去重判断逻辑
        latest_item = max(
            (
                item for item in old_history
                if isinstance(item, dict)
                and str(item.get("server")) == str(server)
                and str(item.get("library_id")) == str(library_id)
                and item.get("timestamp") is not None
            ),
            key=lambda x: float(x.get("timestamp", 0)),
            default=None
        )
        if latest_item and str(latest_item.get("item_id")) == str(item_id):
            logger.info(f"媒体 {title_year} 在库中是最新记录，不更新封面图")
            return

        if not self._update_lock.acquire(blocking=False):
            logger.info(f"媒体库 {server} 正在执行全量更新，跳过入库监控任务 {title_year}")
            return False
        self._monitor_sort = 'DateCreated'
        run_style = self.__library_style(f"{server}-{library_id}")
        self._run_style = run_style
        self._current_updating_items.add(update_key)
        self._task = {"running": True, "total": 1, "done": 0, "current": f"{server}：{library['Name']}（入库更新）"}
        self._failure_reason = ""
        outcome, message = "failed", "入库更新中断"
        try:
            outcome, message = self.__update_library(service, library)
            if outcome == "uploaded":
                self.update_cover_history(server=server, library_id=library_id, item_id=item_id)
            if outcome in ("uploaded", "skipped"):
                self._monitor_batch_updated.add(update_key)
        except Exception as error:
            logger.error(f"入库监控更新媒体库 {library['Name']} 失败: {error}", exc_info=True)
            outcome, message = "failed", str(error)
        finally:
            self.__record_library_result(server, library_id, library['Name'], outcome, message, run_style)
            self._monitor_sort = ''
            self._run_style = None
            self._current_updating_items.discard(update_key)
            self._task = {"running": False}
            # 停止信号只针对当前任务，不能留给下一次入库更新
            self._event.clear()
            self._update_lock.release()
        logger.info(f"媒体库 {server}：{library['Name']} 入库更新：{message or '已上传'}")
        return outcome == "uploaded"

    def __record_library_result(self, server, library_id, library_name, outcome: str, message: str, style: str):
        """记录每个媒体库最近一次的生成结果，显示在详情页。"""
        try:
            status_map = self.get_data("library_status") or {}
            if not isinstance(status_map, dict):
                status_map = {}
            variant, index = self.__get_cover_style_parts(style)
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

    def __update_all_libraries(self, library_key: Optional[str] = None, send_notification: bool = True,
                               mode: str = "update"):
        """
        更新媒体库封面。library_key 为空时更新全部（受「批量更新的媒体库」限制）。
        无论结果如何都返回一句结果说明。
        """
        if not self._enabled:
            return "插件未启用"
        if not self._servers:
            self.__refresh_missing_servers()
        # 所有媒体服务器
        if not self._servers:
            return "未配置媒体服务器"
        if not self._update_lock.acquire(blocking=False):
            logger.warning("已有媒体库封面更新任务正在执行，跳过本次任务")
            return "已有媒体库封面更新任务正在执行"
        logger.info("开始更新媒体库封面 ...")
        # 手动启动时信号已在接口里清除，这里再清一次会吞掉启动瞬间发出的停止请求
        if not self._task.get("running"):
            self._event.clear()
        # 任务开始时固定下来，运行中改设置不影响这一轮
        default_style = self._cover_style
        library_styles = dict(self._library_styles)
        self._run_style = default_style
        self._task = {"running": True, "total": 0, "done": 0, "current": ""}
        counts = {"uploaded": 0, "failed": 0, "local": 0, "skipped": 0}
        stopped = False
        try:
            variant, index = self.__get_cover_style_parts(default_style)
            logger.info(f"默认风格 {style_label(index, variant)}，{len(library_styles)} 个媒体库单独设置")
            targets = []
            for server, service in self._servers.items():
                libraries = self.__get_server_libraries(service)
                if not libraries:
                    logger.warning(f"服务器 {server} 的媒体库列表获取失败")
                    continue
                for library in libraries:
                    library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
                    key = f"{server}-{library_id}"
                    if library_key:
                        if key != library_key:
                            continue
                    elif not self.__in_batch(key, library.get("CollectionType")):
                        logger.info(f"{server}：{library['Name']} 不在列表中，跳过更新封面")
                        continue
                    targets.append((server, service, library, library_id))
            self._task["total"] = len(targets)

            for server, service, library, library_id in targets:
                if self._event.is_set():
                    stopped = True
                    break
                self._task["current"] = f"{server}：{library['Name']}"
                self._failure_reason = ""
                self._run_style = library_styles.get(f"{server}-{library_id}") or default_style
                try:
                    outcome, message = self.__update_library(service, library, mode)
                except Exception as error:
                    logger.error(f"媒体库 {server}：{library['Name']} 更新异常: {error}", exc_info=True)
                    outcome, message = "failed", str(error)
                if self._event.is_set() and outcome == "failed":
                    stopped = True
                    break
                self.__record_library_result(server, library_id, library['Name'], outcome, message, self._run_style)
                log = logger.warning if outcome == "failed" else logger.info
                log(f"媒体库 {server}：{library['Name']}：{message or '封面已上传'}")
                counts[outcome] += 1
                self._task["done"] = sum(counts.values())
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
            # 先写结果再释放锁，页面看到任务结束时一定能读到这一轮的结果
            try:
                self.save_data("last_run", {
                    "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                    "message": tips,
                })
            except Exception as error:
                logger.debug(f"记录运行结果失败: {error}")
            self._monitor_sort = ''
            self._run_style = None
            self._current_updating_items.clear()
            self._event.clear()
            self._task = {"running": False}
            self._update_lock.release()

        if send_notification and self._notify:
            self.post_message(mtype=NotificationType.Plugin, title="媒体库封面更新", text=tips)
        return tips

    def __in_batch(self, key: str, library_type: Optional[str]) -> bool:
        """
        判断媒体库是否参与批量更新。

        电视直播的封面常常是手动设置的，而自动取到的多半只是台标，
        所以「全部媒体库」不包含它，需要单独勾选或单独点生成。
        """
        if self._include_libraries:
            return key in self._include_libraries
        return library_type != LIVE_TV_TYPE

    @staticmethod
    def __cover_owner(service, library_id) -> str:
        # 同名库可能来自不同服务器，重试时必须按来源取成品。
        identity = [service.name, getattr(service.instance, "_host", ""), str(library_id)]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]

    def __zspace_upload_state(self, service):
        key = "zspace_upload_" + hashlib.sha256(service.name.encode()).hexdigest()[:16]
        config = getattr(service, "config", None)
        if hasattr(config, "model_dump"):
            config = config.model_dump(mode="json")
        signature = hashlib.sha256(json.dumps([config, getattr(service.instance, "_host", ""),
                                               getattr(service.instance, "user", None)],
                                              sort_keys=True, default=str).encode()).hexdigest()
        state = self.get_data(key) or {}
        if (not isinstance(state, dict) or state.get("signature") != signature
                or not isinstance(state.get("libraries"), list)):
            new_state = {"signature": signature, "libraries": []}
            if state:
                self.save_data(key, new_state)
            state = new_state
        return key, state

    def __retry_cover(self, service, library):
        owner = self.__cover_owner(service, library["Id"])
        name = self.__sanitize_filename(library["Name"])
        covers = self.__list_saved_covers()
        for cover in covers:
            if cover["owner"] == owner:
                return self.__resolve_saved_cover_path(cover["name"])
        # 旧成品没有来源标记。多服务器或同名库时重新生成，避免把另一个库的图传上去。
        try:
            configs = self.mediaserver_helper.get_configs(include_disabled=True)
        except (AttributeError, TypeError):
            return None
        if set(configs) != {service.name}:
            return None
        matches = [item for item in self._all_libraries if self.__sanitize_filename(item["library"]) == name]
        if len(matches) == 1 and matches[0]["value"] == f"{service.name}-{library['Id']}":
            for cover in covers:
                if not cover["owner"] and cover["library"] == name:
                    return self.__resolve_saved_cover_path(cover["name"])
        return None

    def __confirm_zspace_404(self, service, library_id, key, state):
        """只在真实上传返回 404 后验证同一张库封面可读，再记录这个 ID。"""
        if str(library_id) in state["libraries"]:
            return
        try:
            url = f"{_api_root(service)}Items/{library_id}/Images/Primary?maxWidth=8&api_key=[APIKEY]"
            res = service.instance.get_data(url=url)
            if res is not None and res.status_code == 200 and res.content:
                if res.headers.get("Content-Type", "").lower().startswith("image/"):
                    self.save_data(key, {**state, "libraries": [*state["libraries"], str(library_id)]})
        except Exception as error:
            logger.debug(f"未能确认极空间封面是否可读：{error}")

    def __update_library(self, service, library, mode="update"):
        self._pending_history = []
        library_id = library.get("Id") if service.type in EMBY_COMPATIBLE_TYPES else library.get("ItemId")
        is_zspace = service.type == "zspace"
        saved = None
        if is_zspace:
            key, state = self.__zspace_upload_state(service)
            missing = state["libraries"]
            if mode == "retry":
                saved = self.__retry_cover(service, library)
            elif mode != "local" and (str(library_id) in missing or len(missing) >= 2):
                if mode == "scheduled" and self._zspace_scheduled_local:
                    mode = "local"
                else:
                    return "skipped", "已跳过生成：极空间封面上传曾返回 404，可仅生成 GIF 或重试上传"
        if saved:
            image_data = base64.b64encode(saved.read_bytes()).decode("ascii")
        else:
            if mode == "local":
                _, index = self.__get_cover_style_parts(self._run_style)
                self._run_style = f"animated_{index}"
                if not shutil.which("ffmpeg"):
                    return "failed", "生成 GIF 需要 ffmpeg"
            try:
                self.__get_fonts()
            except Exception as error:
                logger.warning(f"初始化字体失败，将尝试继续生成：{error}")
            image_data = self.__build_library_image(service, library)
            if not image_data:
                return "failed", self._failure_reason or "封面生成失败"
            if mode == "local" and not image_data.startswith("R0lG"):
                return "failed", "未能生成 GIF，请检查动图编码日志"
            if mode == "local" or self._save_recent_covers:
                owner = self.__cover_owner(service, library_id) if is_zspace else ""
                saved = self.__save_image_to_local(image_data, library["Name"], owner)
        if mode == "local":
            if saved:
                return "local", f"GIF 已保存到 {saved}"
            return "failed", "GIF 已生成，但写入本地失败，请检查保存目录和权限"

        status = self.__set_library_image(service, library, image_data)
        if status not in (200, 204):
            if is_zspace and status == 404:
                self.__confirm_zspace_404(service, library_id, key, state)
            detail = f"；成品已保存到 {saved}" if saved else ""
            return "failed", self._failure_reason + detail
        if is_zspace and missing and (mode == "retry" or str(library_id) in missing):
            self.save_data(key, {**state, "libraries": []})
        for item_id in reversed(self._pending_history):
            self.update_cover_history(server=service.name, library_id=library_id, item_id=item_id)
        self._pending_history = []
        return "uploaded", ""

    def __build_library_image(self, service, library):
        """准备素材并生成封面图片，不上传。"""
        library_name = library['Name']
        logger.info(f"媒体库 {service.name}：{library_name} 开始准备更新封面")
        # 从配置获取标题和背景颜色
        zh_title, en_title, config_bg_color = self.__get_title_from_config(library_name)
        title = (zh_title, en_title)
        # 预览的全部风格用同一批素材，才看得出风格之间的差别
        if self._preview_mode and self._preview_stocked:
            return self.__generate_cover(service.name, library_name, title, config_bg_color)
        custom_images = self.__check_custom_image(library_name)
        if custom_images:
            logger.info(f"媒体库 {service.name}：{library_name} 从自定义路径获取封面")
            self.__stage_custom_images(library_name, custom_images)
            image_data = self.__generate_cover(service.name, library_name, title, config_bg_color)
        else:
            image_data = self.__generate_from_server(service, library, title)
        self._preview_stocked = self._preview_mode and bool(image_data)
        return image_data

    def __check_custom_image(self, library_name):
        if not self._covers_input:
            return None

        # 使用安全的文件名
        safe_library_name = self.__sanitize_filename(library_name)
        library_dir = os.path.join(self._covers_input, safe_library_name)
        if not os.path.isdir(library_dir):
            return None

        images = sorted([
            os.path.join(library_dir, f)
            for f in os.listdir(library_dir)
            if f.lower().endswith((".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"))
        ])

        return images if images else None

    def __library_work_dir(self, library_name) -> Path:
        return Path(self._covers_path) / self.__sanitize_filename(library_name)

    @staticmethod
    def __clear_numbered_images(directory: Path):
        """清除上一轮的编号素材，避免本轮数量不足时混入旧图。"""
        if not directory.is_dir():
            return
        for entry in directory.iterdir():
            if entry.is_file() and NUMBERED_IMAGE_PATTERN.match(entry.name):
                entry.unlink(missing_ok=True)

    def __stage_custom_images(self, library_name, images: List[str]):
        """把自定义图片随机抽样复制到工作目录，不改动用户的目录。"""
        work_dir = self.__library_work_dir(library_name)
        work_dir.mkdir(parents=True, exist_ok=True)
        self.__clear_numbered_images(work_dir)
        required = self.__get_required_items()
        chosen = random.sample(images, min(required, len(images)))
        for index, source in enumerate(chosen, start=1):
            shutil.copy(source, work_dir / f"{index}.jpg")

    def __font_supports_text(self, font_path, text: str) -> bool:
        """判断字体是否包含文字里的中日韩字符；缺字时 PIL 会绘制 .notdef 方框。"""
        characters = [char for char in str(text or "") if ord(char) >= 0x2E80][:16]
        if not characters:
            return True
        try:
            font = ImageFont.truetype(str(font_path), 48)
            missing = font.getmask("\U0010FFFF")
            missing_key = (missing.size, bytes(missing))
            # 缺一个字也算不支持，否则「電影」这样只缺一半的标题会画出方框
            return not any((font.getmask(char).size, bytes(font.getmask(char))) == missing_key
                           for char in characters)
        except Exception as error:
            logger.debug(f"检查字体字符集失败 {font_path}: {error}")
            return True

    def __title_fonts(self, title, spec: TypeSpec) -> Optional[Tuple[str, str]]:
        """
        确定这个标题实际使用的字体。没有指定字体时按风格的设计取用，只下载这个标题用得到的字体。
        所选字体缺字时换成能显示的字体，避免出现方框。
        """
        main_text, sub_text = title
        own_main = bool(self._zh_font_custom) or self._zh_font_preset != AUTO_FONT
        own_sub = bool(self._en_font_custom) or self._en_font_preset != AUTO_FONT

        def preset_font(preset):
            path = self.__resolve_font("字体", preset, "", "style")
            return str(path) if path else None

        sub_font = (str(self._en_font_path) if self._en_font_path else None) if own_sub else preset_font(spec.sub_font)
        if own_main:
            main_font = str(self._zh_font_path) if self._zh_font_path else None
            # 粗书体的英文字形很细，纯英文的主标题用副标题字体更好看
            if (self._zh_font_preset == "pangmen" and not self._zh_font_custom and sub_font
                    and str(main_text or "").strip() and not is_cjk_text(main_text)):
                main_font = sub_font
        else:
            main_preset = spec.main_font if is_cjk_text(main_text) else spec.main_font_latin
            main_font = preset_font(main_preset)
        if not main_font or not sub_font:
            return None

        if not self.__font_supports_text(main_font, main_text):
            logger.warning(f"主标题字体不支持「{main_text}」，已改用其他字体")
            main_font = next((font for font in (sub_font, preset_font(spec.main_font), preset_font(WIDEST_FONT))
                              if font and self.__font_supports_text(font, main_text)), main_font)
        if not self.__font_supports_text(sub_font, sub_text):
            logger.info(f"副标题字体不支持「{sub_text}」，已改用其他字体")
            sub_font = next((font for font in (main_font, preset_font(spec.main_font), preset_font(WIDEST_FONT))
                             if font and self.__font_supports_text(font, sub_text)), sub_font)
        return main_font, sub_font

    @staticmethod
    def __optional_number(value) -> Optional[float]:
        """设置项留空时返回 None，表示跟随风格。0 是合法取值。"""
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            logger.warning(f"配置值非法 ({value})，已改为跟随风格")
            return None

    @memory_efficient_operation
    def __generate_cover(self, server, library_name, title, config_bg_color=None):
        logger.info(f"媒体库 {server}：{library_name} 正在生成封面图 ...")

        # 执行健康检查
        if not self.health_check():
            logger.error("插件健康检查失败，无法生成封面")
            return False

        style = self.__current_style()
        animated = style in ANIMATED_STYLES
        if animated and not shutil.which("ffmpeg"):
            logger.warning("未找到 ffmpeg，无法生成动态封面，这次改为生成静态封面")
            animated = False
        index = self.__current_index()
        info = style_info(index)

        fonts = self.__title_fonts(title, info.type)
        if not fonts:
            self._failure_reason = "字体下载失败，请检查网络或在设置里指定字体"
            logger.error("字体路径未设置或无效，无法生成封面")
            return False

        letter_percent = lambda value: None if value is None else value / 100.0  # noqa: E731
        spec = apply_overrides(
            info.type,
            main_size=self.__optional_number(self._zh_font_size),
            sub_size=self.__optional_number(self._en_font_size),
            scale=self.__to_number(self._title_scale, 1.0, float),
            offset_y=self.__optional_number(self._zh_font_offset),
            spacing=self.__optional_number(self._title_spacing),
            sub_line_gap=self.__optional_number(self._en_line_spacing),
            main_tracking=letter_percent(self.__optional_number(self._zh_letter_spacing)),
            sub_tracking=letter_percent(self.__optional_number(self._en_letter_spacing)),
        )

        display_font = None
        if info.display:
            # 下载失败也不要紧，风格会退回标题字体
            display_path = self.__resolve_font("展示", info.display, "", "style")
            display_font = str(display_path) if display_path else None

        library_dir = self.__library_work_dir(library_name)
        required = self.__style_item_count()
        if not self.__has_material(library_dir):
            logger.warning(f"素材目录里没有图片 {library_dir}")
            self._failure_reason = self._failure_reason or "没有可用的素材图片"
            return False

        if animated and self._preview_mode:
            width, height = PREVIEW_SIZE
        elif animated:
            width, height = (int(value) for value in self._animation_resolution.split("x"))
        else:
            width, height = int(self._resolution_config.width), int(self._resolution_config.height)
        logger.info(f"当前风格 {info.name}，画布 {width}x{height}")

        return create_cover(
            index, animated, library_dir, title, fonts, spec, (width, height),
            image_count=required,
            # 0 是合法取值，只有未填写时才使用默认值
            blur_size=50 if self._blur_size is None else self._blur_size,
            color_ratio=0.8 if self._color_ratio is None else self._color_ratio,
            bg_color_config={
                "mode": self._bg_color_mode,
                "custom_color": self._custom_bg_color,
                "config_color": config_bg_color,
            },
            animation_duration=12 if self._preview_mode else self._animation_duration,
            animation_fps=12 if self._preview_mode else self._animation_fps,
            animation_reduce_colors="medium" if self._preview_mode else self._animation_reduce_colors,
            stop_event=self._event,
            display_font=display_font,
        )

    def __generate_from_server(self, service, library, title):

        logger.info(f"媒体库 {service.name}：{library['Name']} 开始筛选媒体项")
        required_items = self.__get_required_items()

        # 获取项目集合
        items = []
        offset = 0
        batch_size = 50  # 每次获取的项目数量
        max_attempts = 20  # 最大尝试次数，防止无限循环

        library_type = library.get('CollectionType')
        if service.type in EMBY_COMPATIBLE_TYPES:
            library_id = library.get("Id")
        else:
            library_id = library.get("ItemId")
        parent_id = library_id

        # 处理合集类型的特殊情况
        if library_type == "boxsets":
            return self.__handle_boxset_library(service, library, title)
        elif library_type == "playlists":
            return self.__handle_playlist_library(service, library, title)
        elif library_type == LIVE_TV_TYPE:
            return self.__handle_live_tv_library(service, library, title)
        elif library_type == "music":
            include_types = 'MusicAlbum,Audio'
        else:
            # 按最新入库排序时也要包含 Episode，展示剧集的最新动态；其他排序取 Series 的海报
            include_types = "Movie,Episode" if self._sort_by == "DateCreated" else "Movie,Series"
            logger.debug(f"媒体库筛选类型: {include_types}, 排序方式: {self._sort_by}")
        self._seen_keys = set()
        self._anime_library = bool(ANIME_LIBRARY.search(str(library.get("Name") or "")))
        self._image_sizes = {}
        # 多拉一些候选，打分后挑最适合做封面的；按入库时间排序时只往后多看一点，保持「最新」的意思
        # 风格 16「窥视」需严格确保人物完整头部不切头落入杏仁眼窗，额外放宽随机候选池以便精挑细选
        keep_order = self._sort_by == "DateCreated" or bool(self._monitor_sort)
        is_gaze = (not self._preview_mode) and (self.__current_index() == 16)
        pool_cap = 44 if (is_gaze and not keep_order) else SELECTION_POOL_MAX
        pool_factor = 2 if keep_order else (5 if is_gaze else SELECTION_POOL_FACTOR)
        pool_size = min(pool_cap, required_items * pool_factor)
        # 实际查询的类型：入库监控触发时 __get_items_batch 会把整部剧换成单集
        scans_episodes = include_types == "Movie,Episode" or (bool(self._monitor_sort) and include_types == "Movie,Series")
        stale = 0
        for attempt in range(max_attempts):
            if self._event.is_set():
                logger.info("检测到停止信号，中断媒体项获取 ...")
                return False

            batch_items = self.__get_items_batch(service, parent_id,
                                              offset=offset, limit=batch_size,
                                              include_types=include_types)

            if not batch_items:
                break  # 没有更多项目可获取

            # 筛选有效项目（有所需图片的项目）
            valid_items = self.__filter_valid_items(batch_items)
            items.extend(valid_items)

            # 候选够多就停止获取
            if len(items) >= pool_size:
                break
            # 一次入库几百集同一部剧时，后面几十批也全是它，翻下去只是白白请求
            stale = 0 if valid_items else stale + 1
            if scans_episodes and stale >= STALE_EPISODE_BATCHES:
                break

            offset += batch_size

        if len(items) < pool_size and scans_episodes:
            # 最新入库的全是同一部剧的单集时（一次入库几百集），去重后只剩一两个条目。
            # 剩下的用整部剧和电影补足，仍然按入库时间从新到旧
            newest = len(items)
            offset = 0
            for attempt in range(max_attempts):
                if self._event.is_set():
                    logger.info("检测到停止信号，中断媒体项获取 ...")
                    return False
                batch_items = self.__get_items_batch(service, parent_id, offset=offset, limit=batch_size,
                                                     include_types="Movie,Series", exact_types=True)
                if not batch_items:
                    break
                items.extend(self.__filter_valid_items(batch_items))
                if len(items) >= pool_size:
                    break
                offset += batch_size
            if len(items) > newest:
                logger.info(f"媒体库 {service.name}：{library['Name']} 最新入库的单集只来自 {newest} 部剧，"
                            f"已用媒体库里的其他剧集和电影补足")

        # 使用获取到的有效项目更新封面
        if len(items) > 0:
            logger.info(f"媒体库 {service.name}：{library['Name']} 找到 {len(items)} 个有效项目")
            if self._sort_by == "Random" and not self._monitor_sort:
                # 顺序本来就是随机的，优先用海报和背景图都有的条目，取景的余地更大
                items.sort(key=lambda item: 0 if all(self.__image_sets(item)) else 1)
            chosen = self.__choose_items(service, library, items[:pool_size], required_items, keep_order)
            return self.__update_grid_image(service, library, title, chosen)
        else:
            self._failure_reason = "媒体库里没有可用的图片"
            logger.warning(f"媒体库 {service.name}：{library['Name']} 无法找到有效的图片项目 (筛选类型: {include_types})")
            return False

    def __native_size(self, service, candidate) -> Optional[Tuple[int, int]]:
        """
        媒体服务器上原图的尺寸。老剧常见几百像素的小海报，缩成小图打分时看不出来，要看原图。
        每个条目只问一次（海报和背景图在同一个列表里），失败时返回 None，只按小图判断。
        """
        item_id, image_path = candidate[0], str(candidate[1])
        sizes = getattr(self, "_image_sizes", None)
        if sizes is None:
            sizes = self._image_sizes = {}
        if item_id not in sizes:
            sizes[item_id] = {}
            try:
                response = service.instance.get_data(url=f'{_api_root(service)}Items/{item_id}/Images?api_key=[APIKEY]')
                if response is not None and response.status_code == 200:
                    for info in response.json() or []:
                        width, height = int(info.get("Width") or 0), int(info.get("Height") or 0)
                        if width and height:
                            key = (str(info.get("ImageType")), int(info.get("ImageIndex") or 0))
                            sizes[item_id][key] = (width, height)
            except Exception as error:
                logger.debug(f"读取原图尺寸失败，只看小图：{error}")
        kind, _sep, index = image_path.partition("/")
        return sizes[item_id].get((kind, int(index) if index.isdigit() else 0))

    def __is_animation(self, item) -> bool:
        """条目是动画：类型里有动画，或者所在媒体库就是动画库。"""
        if getattr(self, "_anime_library", False):
            return True
        genres = [str(genre).lower() for genre in (item.get("Genres") or [])]
        return any(word in genre for genre in genres for word in ANIME_GENRES)

    def __assess_candidate(self, service, candidate, style_index: Optional[int] = None):
        """下载一张小图打分（传入当前风格编号以叠加 1+1>2 构图协同分）。失败时返回 None，按合格处理。"""
        if not candidate:
            return None
        url = (f'{_api_root(service)}Items/{candidate[0]}/Images/{candidate[1]}?tag={candidate[2]}&api_key=[APIKEY]'
               f'&maxWidth={SELECTION_PREVIEW_SIZE}&maxHeight={SELECTION_PREVIEW_SIZE}')
        try:
            response = service.instance.get_data(url=url)
            if response is not None and response.status_code == 200 and response.content:
                native = self.__native_size(service, candidate)
                with Image.open(BytesIO(response.content)) as opened:
                    return assess(opened.convert("RGB"), key=url, requested=SELECTION_PREVIEW_SIZE,
                                  native=native, style_index=style_index)
        except Exception as error:
            logger.debug(f"选图评分失败，按合格处理：{error}")
        return None

    def __assess_item(self, service, item, wants_poster: bool, style_index: Optional[int] = None):
        """
        结合当前封面风格，给一个条目的海报和多张候选背景图分别打分，选出与当前风格最相得益彰的一张：
        - 摆海报的风格优先评竖版海报（校验 2:3 比例、鲜明主色相、锐度与对比度）
        - 摆横图的风格优先从该条目多张背景图（最多 3 张 Backdrop）中择优选出最惊艳且最契合当前风格的画面；
          若首张背景图已经非常出色则跳过多余请求，不够出彩时自动试看 Backdrop/1、Backdrop/2 择优！
        - 全部横图都不理想时再评竖版海报兜底，并保留其完整视觉 DNA（色相/色彩丰富度）供后续 MMR 防撞色重排。
        决定写在 item["_mcg_use"]（tall=仅用海报）与 item["_mcg_wide"]（胜出的最佳背景图候选）。
        """
        from dataclasses import replace as _replace

        item.pop("_mcg_use", None)
        item.pop("_mcg_wide", None)
        tall, wide = self.__image_sets(item)
        if not tall and not wide:
            return None
        if self._use_primary not in (None, "", "auto"):
            # 用户指定了只用海报或只用背景图
            chosen_list = (tall or wide) if self._use_primary else (wide or tall)
            return self.__assess_candidate(service, chosen_list[0], style_index=style_index)
        if wants_poster and not self._preview_mode:
            return self.__assess_candidate(service, (tall or wide)[0], style_index=style_index)

        good_wide = GOOD_WIDE_SCORE_ANIME if self.__is_animation(item) else GOOD_WIDE_SCORE
        # 多背景图择优：先看第 1 张，若尚未达到「王牌级惊艳」则自动探查备选剧照（风格 16 窥视最多看 4 张以寻得零切头主角帧！）
        best_wide_cand = wide[0] if wide else None
        wide_result = self.__assess_candidate(service, wide[0], style_index=style_index) if wide else None
        if style_index == 16:
            ef0 = wide_result.eye_fit if wide_result is not None else None
            already_great = bool(
                ef0 is not None and ef0.has_face and (not ef0.head_clipped)
                and ef0.head_vis >= 0.90 and wide_result.score >= 1.80
            )
            max_probe = 4
        else:
            already_great = bool(wide_result is not None and wide_result.score >= good_wide + 0.65)
            max_probe = 3
        if len(wide) > 1 and wide_result is not None and not already_great:
            for alt_cand in wide[1:max_probe]:
                if self._event.is_set():
                    break
                alt_res = self.__assess_candidate(service, alt_cand, style_index=style_index)
                if alt_res is not None and alt_res.score > wide_result.score + 0.08:
                    wide_result = alt_res
                    best_wide_cand = alt_cand
                    if style_index == 16 and alt_res.eye_fit and alt_res.eye_fit.has_face and (not alt_res.eye_fit.head_clipped) and alt_res.eye_fit.head_vis >= 0.90 and alt_res.score >= 1.90:
                        break
        if best_wide_cand and wide and best_wide_cand != wide[0]:
            item["_mcg_wide"] = best_wide_cand

        if wide and (wide_result is None or wide_result.score >= good_wide):
            return wide_result
        if not tall:
            return wide_result
        tall_result = self.__assess_candidate(service, tall[0], style_index=style_index)
        if tall_result is None:
            return wide_result

        def poster_only(score, reasons):
            if wide:
                item["_mcg_use"] = "tall"
            return _replace(tall_result, score=score, reasons=reasons)

        poster_reasons = [f"海报{tall_result.describe()}"] if tall_result.reasons else []
        if wide_result is None:
            return poster_only(min(tall_result.score - POSTER_BONUS, 0.0) - 0.1, poster_reasons)
        wide_note = [f"背景图{wide_result.describe() if wide_result.reasons else '平平'}"]
        if tall_result.score >= GOOD_WIDE_SCORE:
            return poster_only(min(tall_result.score - POSTER_BONUS, 0.0) - 0.1, poster_reasons + wide_note)
        if wide_result.score >= ACCEPT_SCORE and wide_result.score >= tall_result.score - POSTER_BONUS:
            return _replace(wide_result, score=min(wide_result.score, -0.3), reasons=wide_note + poster_reasons)
        return poster_only(tall_result.score - POSTER_BONUS - 0.3, poster_reasons + wide_note)

    def __choose_items(self, service, library, items, required, keep_order):
        """
        结合当前风格几何与视觉气质给每个候选打分，并通过 MMR 色相与光影多样性重排挑出最出彩的组合：
        - 第一张严格锁定该风格综合最高分的王牌神图（静态封面和动图首帧）；
        - 后续轮换图兼顾高画质与鲜明色相差异，杜绝撞色发闷。
        """
        info = style_info(self.__current_index())
        style_index = None if self._preview_mode else info.index
        minimum = max(entry.slots for entry in STYLE_CATALOG) if self._preview_mode else info.slots
        assessed = []
        for item in items:
            if self._event.is_set():
                break
            assessed.append((item, self.__assess_item(service, item, info.poster, style_index=style_index)))
        if len(assessed) <= 1:
            return [item for item, _result in assessed] or items
        chosen, skipped = rank(assessed, required, keep_order=keep_order, minimum=minimum, style_index=style_index)
        swapped = sum(1 for item, _result in chosen if item.get("_mcg_use") == "tall")
        alt_bd = sum(1 for item, _result in chosen if item.get("_mcg_wide"))
        notes = []
        if swapped:
            notes.append(f"{swapped} 个背景图不够好、改用海报")
        if alt_bd:
            notes.append(f"{alt_bd} 个启用了更佳的备选剧照")
        note = f"，其中{'，'.join(notes)}" if notes else ""
        dropped = [(item, result) for item, result in skipped if result is not None and result.score < ACCEPT_SCORE]
        if dropped:
            details = "；".join(f"{item.get('Name') or item.get('Id')}（{result.describe()}）" for item, result in dropped[:8])
            logger.info(f"媒体库 {library['Name']}（风格 {info.index}·{info.name}）：从 {len(assessed)} 个候选里选了 {len(chosen)} 个{note}，没用的：{details}")
        else:
            logger.info(f"媒体库 {library['Name']}（风格 {info.index}·{info.name}）：从 {len(assessed)} 个候选里选了 {len(chosen)} 个{note}")
        return [item for item, _result in chosen]

    def __handle_live_tv_library(self, service, library, title):
        """电视直播优先用正在播出节目的海报，没有时用频道图片（通常是台标）。"""
        required_items = self.__get_required_items()
        self._seen_keys = set()
        valid_items = []
        common = 'api_key=[APIKEY]&UserId=[USER]&EnableImages=true&Limit=100'
        for url in (
            f'{_api_root(service)}LiveTv/Programs?{common}&IsAiring=true',
            f'{_api_root(service)}LiveTv/Channels?{common}',
        ):
            if self._event.is_set():
                return False
            try:
                res = service.instance.get_data(url=url)
                items = res.json().get("Items", []) if res else []
            except Exception as err:
                logger.warning(f"获取电视直播内容失败：{str(err)}")
                items = []
            random.shuffle(items)
            valid_items.extend(self.__filter_valid_items(items))
            if len(valid_items) >= required_items:
                break

        if not valid_items:
            self._failure_reason = "没有找到节目或频道图片，可以使用自定义图片目录"
            logger.warning(f"媒体库 {service.name}：{library['Name']} {self._failure_reason}")
            return False
        return self.__update_grid_image(service, library, title, valid_items[:required_items])

    def __handle_boxset_library(self, service, library, title):

        include_types = 'BoxSet,Movie'
        if service.type in EMBY_COMPATIBLE_TYPES:
            library_id = library.get("Id")
        else:
            library_id = library.get("ItemId")
        parent_id = library_id
        boxsets = self.__get_items_batch(service, parent_id,
                                      include_types=include_types)

        required_items = self.__get_required_items()
        # 和普通媒体库一样多拉候选，打分后再选
        pool_size = min(SELECTION_POOL_MAX, required_items * SELECTION_POOL_FACTOR)
        valid_items = []

        # 首先检查BoxSet本身是否有合适的图片
        self._seen_keys = set()

        valid_boxsets = self.__filter_valid_items(boxsets)
        valid_items.extend(valid_boxsets)

        # 如果BoxSet本身没有足够的图片，则获取其中的电影
        if len(valid_items) < pool_size:
            for boxset in boxsets:
                if len(valid_items) >= pool_size:
                    break

                # 获取此BoxSet中的电影
                movies = self.__get_items_batch(service,
                                             parent_id=boxset['Id'],
                                             include_types=include_types)

                valid_movies = self.__filter_valid_items(movies)
                valid_items.extend(valid_movies)

                if len(valid_items) >= pool_size:
                    break

        # 使用获取到的有效项目更新封面
        if len(valid_items) > 0:
            chosen = self.__choose_items(service, library, valid_items[:pool_size], required_items, False)
            return self.__update_grid_image(service, library, title, chosen)
        else:
            logger.warning(f"媒体库 {service.name}：{library['Name']} 无法找到有效的图片项目")
            return False

    def __handle_playlist_library(self, service, library, title):
        """
        播放列表图片获取
        """
        include_types = 'Playlist,Movie,Series,Episode,Audio'
        if service.type in EMBY_COMPATIBLE_TYPES:
            library_id = library.get("Id")
        else:
            library_id = library.get("ItemId")
        parent_id = library_id
        playlists = self.__get_items_batch(service, parent_id,
                                      include_types=include_types)

        required_items = self.__get_required_items()
        # 和普通媒体库一样多拉候选，打分后再选
        pool_size = min(SELECTION_POOL_MAX, required_items * SELECTION_POOL_FACTOR)
        valid_items = []

        # 首先检查 playlist 本身是否有合适的图片
        self._seen_keys = set()

        valid_playlists = self.__filter_valid_items(playlists)
        valid_items.extend(valid_playlists)

        # 如果 playlist 本身没有足够的图片，则获取其中的电影
        if len(valid_items) < pool_size:
            for playlist in playlists:
                if len(valid_items) >= pool_size:
                    break

                # 获取此 playlist 中的电影
                movies = self.__get_items_batch(service,
                                             parent_id=playlist['Id'],
                                             include_types=include_types)

                valid_movies = self.__filter_valid_items(movies)
                valid_items.extend(valid_movies)

                if len(valid_items) >= pool_size:
                    break

        # 使用获取到的有效项目更新封面
        if len(valid_items) > 0:
            chosen = self.__choose_items(service, library, valid_items[:pool_size], required_items, False)
            return self.__update_grid_image(service, library, title, chosen)
        else:
            logger.warning(f"无法为播放列表 {service.name}：{library['Name']} 找到有效的图片项目")
            return False

    def __get_items_batch(self, service, parent_id, offset=0, limit=20, include_types=None, exact_types=False):
        # 调用API获取项目
        try:
            if not service:
                return []

            sort_by = self._sort_by or 'Random'
            if not include_types:
                include_types = 'Movie,Series'
            if self._monitor_sort:
                sort_by = 'DateCreated'
                # 入库更新时包含 Episode 以获取最新内容；音乐、合集、播放列表保持原有类型
                if not exact_types and include_types in ('Movie,Series', 'Movie,Episode'):
                    include_types = 'Movie,Episode'

            url = f'{_api_root(service)}Items/?api_key=[APIKEY]' \
                  f'&ParentId={parent_id}&SortBy={sort_by}&Limit={limit}' \
                  f'&StartIndex={offset}&IncludeItemTypes={include_types}' \
                  f'&Recursive=True&SortOrder=Descending&Fields=Genres,ProductionYear'

            res = service.instance.get_data(url=url)
            if res:
                return res.json().get("Items", [])
            return []
        except Exception as err:
            logger.error(f"获取媒体项失败：{str(err)}")
            return []

    def __filter_valid_items(self, items):
        """筛选有效的项目（包含所需图片的项目），并按图片标签去重"""
        valid_items = []

        for item in items:
            # 1) 根据当前样式计算真实会使用的图片URL
            image_url = self.__get_image_url(item)
            if not image_url:
                continue

            # 2) 两层去重：
            #    - content_key: 内容层（如同一剧集的多集使用同一Series图）
            #    - image_key:   图片层（同一图片tag或同一路径）
            content_key = self.__build_content_key(item)
            image_key = self.__build_image_key(image_url)

            if not content_key and not image_key:
                continue

            if (content_key and content_key in self._seen_keys) or (image_key and image_key in self._seen_keys):
                continue

            # 3) 加入有效列表并记录已处理的 Key
            valid_items.append(item)
            if content_key:
                self._seen_keys.add(content_key)
            if image_key:
                self._seen_keys.add(image_key)

        return valid_items

    def __build_content_key(self, item: dict) -> Optional[str]:
        """构建内容去重Key，尽量让同一来源内容只入选一次。"""
        item_type = item.get("Type")

        if item_type == "Episode":
            if item.get("SeriesId"):
                return f"series:{item.get('SeriesId')}"
            if item.get("ParentBackdropItemId"):
                return f"parent:{item.get('ParentBackdropItemId')}"

        if item_type in ["MusicAlbum", "Audio"]:
            if item.get("AlbumId"):
                return f"album:{item.get('AlbumId')}"
            if item.get("ParentBackdropItemId"):
                return f"parent:{item.get('ParentBackdropItemId')}"

        if item_type == "Series" and item.get("Id"):
            return f"series:{item.get('Id')}"

        if item.get("Id"):
            return f"item:{item.get('Id')}"

        return None

    def __build_image_key(self, image_url: str) -> Optional[str]:
        """构建图片去重Key，忽略api_key，避免同图重复。"""
        if not image_url:
            return None

        try:
            # 统一移除 api_key 参数，避免同图不同密钥导致重复
            normalized = re.sub(r"([?&])api_key=[^&]*", "", image_url).rstrip("?&")

            # 优先用路径 + tag 作为去重关键字（能精准区分图像版本）
            # 例如: /Items/{id}/Images/Backdrop/0?tag=xxx
            tag_match = re.search(r"[?&]tag=([^&]+)", image_url)
            tag = tag_match.group(1) if tag_match else ""

            parsed = urlparse(normalized)
            path = parsed.path if parsed.path else normalized
            return f"img:{path}|tag:{tag}"
        except Exception:
            return f"img:{image_url}"



    def __update_grid_image(self, service, library, title, items):
        """下载素材并生成封面"""
        logger.info(f"媒体库 {service.name}：{library['Name']} 从媒体项获取图片")

        used_ids = []
        count = 0
        self.__clear_numbered_images(self.__library_work_dir(library['Name']))
        for item in items:
            if self._event.is_set():
                logger.info("检测到停止信号，中断图片下载 ...")
                return False
            urls = self.__material_urls(service, item)
            if not urls:
                continue
            number = count + 1
            first = next((index for index, url in enumerate(urls)
                          if self.__download_image(service, url, library['Name'], count=number)), None)
            if first is None:
                continue
            count = number
            # 另一种比例的图只是锦上添花，下载失败不影响这个条目
            for url in urls[first + 1:]:
                if self.__download_image(service, url, library['Name'], count=number, alt=True, retries=1):
                    break
            item_id = self.__get_item_id(item)
            if item_id:
                used_ids.append(item_id)

        if count < 1:
            self._failure_reason = "素材图片下载失败，请检查媒体服务器的连接"
            return False

        # 从配置获取点缀色
        title_result = self.__get_title_from_config(library['Name'])
        config_bg_color = title_result[2] if len(title_result) == 3 else None
        image_data = self.__generate_cover(service.name, library['Name'], title, config_bg_color)
        if not image_data:
            return False
        # 预览只是看效果，不算这些图用过
        self._pending_history = [] if self._preview_mode else used_ids
        return image_data

    def __load_title_config(self, yaml_str: str) -> dict:
        try:
            # 先处理转义换行，再处理真实换行
            yaml_str = yaml_str.replace('\\r\\n', '\n')
            yaml_str = yaml_str.replace('\\r', '\n')
            yaml_str = yaml_str.replace('\\n', '\n')
            yaml_str = yaml_str.replace('\r\n', '\n')
            yaml_str = yaml_str.replace('\r', '\n')
            # 替换制表符为两个空格，统一缩进
            yaml_str = yaml_str.replace("\t", "  ")

            # 只调整顶格的「媒体库名:」行。列表项里的标题可以包含冒号，不能当作键处理
            processed_lines = []
            for line in yaml_str.split('\n'):
                if line and not line[0].isspace() and not line.startswith(('#', '-')):
                    normalized = line.replace("：", ":", 1) if ":" not in line else line
                    key_part, separator, value_part = normalized.partition(':')
                    key_part = key_part.strip()
                    if separator and key_part and key_part[0] not in "\"'":
                        # 数字开头或含特殊字符的媒体库名加引号，确保被解析为字符串
                        if key_part[0].isdigit() or any(char in key_part for char in " -.()[]"):
                            key_part = json.dumps(key_part, ensure_ascii=False)
                        line = f"{key_part}:{value_part}"
                processed_lines.append(line)

            title_config = yaml.safe_load('\n'.join(processed_lines)) or {}
            if not isinstance(title_config, dict):
                self._title_config_error = "标题配置应为「媒体库名称: 标题列表」的形式"
                return {}
            filtered = {}
            for key, value in title_config.items():
                if isinstance(value, list) and len(value) >= 2:
                    # YAML 会把纯数字解析为数字，这里统一转成字符串
                    texts = ["" if part is None else str(part) for part in value[:3]]
                    filtered[str(key)] = texts
                    if len(value) > 3:
                        logger.info(f"配置项 {key} 包含多行，只使用前三行")
                else:
                    logger.warning(f"标题配置项格式不正确，已忽略: {key} -> {value}")
            self._title_config_error = ""
            return filtered
        except Exception as e:
            # 整体 YAML 无法解析（比如语法错误），返回空配置
            logger.warning(f"YAML 解析失败，使用空配置: {e}")
            self._title_config_error = str(e).split("\n")[0]
            return {}

    def __get_title_from_config(self, library_name):
        """
        从 yaml 配置中获取媒体库的主副标题和背景颜色
        """
        title_config = self.__load_title_config(self._title_config) if self._title_config else {}
        target = str(library_name).strip()
        match = title_config.get(str(library_name))
        if match is None:
            for name, values in title_config.items():
                if name.strip().lower() == target.lower():
                    match = values
                    break
        if match is None:
            return library_name, '', None
        return (
            match[0] or library_name,
            match[1] if len(match) > 1 else '',
            match[2] if len(match) > 2 and match[2] else None,
        )

    def __get_server_libraries(self, service):
        if not service:
            return []
        libraries = []
        try:
            if service.type in EMBY_COMPATIBLE_TYPES:
                url = f'{_api_root(service)}Library/VirtualFolders/Query?api_key=[APIKEY]'
            else:
                url = f'{_api_root(service)}Library/VirtualFolders?api_key=[APIKEY]'
            res = service.instance.get_data(url=url)
            if res:
                data = res.json()
                libraries = data.get("Items", []) if service.type in EMBY_COMPATIBLE_TYPES else data
                if service.type == "zspace":
                    # 新固件可能只填 ItemId，查询条目和上传封面都需要用它作为库 Id。
                    libraries = [
                        {**library, "Id": library.get("Id") or library["ItemId"]}
                        for library in libraries or []
                        if isinstance(library, dict) and (library.get("Id") or library.get("ItemId"))
                    ]
        except Exception as err:
            logger.error(f"获取媒体库列表失败：{str(err)}")
        # 旧版极影视返回 404。没有可用虚拟文件夹时，从用户视图读取全部媒体库。
        return [*libraries, *self.__get_view_libraries(service, libraries, live_tv_only=bool(libraries))]

    def __get_view_libraries(self, service, libraries, live_tv_only: bool = True) -> List[Dict[str, Any]]:
        """电视直播不是虚拟文件夹，VirtualFolders 接口查不到，要从用户视图里补上。"""
        try:
            res = service.instance.get_data(url=f'{_api_root(service)}Users/[USER]/Views?api_key=[APIKEY]')
            if not res:
                return []
            known_ids = {str(library.get("Id") or library.get("ItemId")) for library in libraries}
            views = []
            for item in res.json().get("Items", []):
                item_id = item.get("Id")
                collection_type = item.get("CollectionType") or ""
                if not item_id or str(item_id) in known_ids:
                    continue
                if live_tv_only and collection_type != LIVE_TV_TYPE:
                    continue
                views.append({
                    "Name": item.get("Name") or ("电视直播" if collection_type == LIVE_TV_TYPE else ""),
                    "Id": item_id,
                    "ItemId": item_id,
                    "CollectionType": collection_type,
                    "Locations": [],
                })
            return views
        except Exception as err:
            # 视图只用于补充电视直播，失败时不影响普通媒体库
            logger.debug(f"获取媒体库视图失败：{str(err)}")
            return []

    @staticmethod
    def __normalize_library_path(path):
        """Normalize Emby paths so UNC and local path representations can match."""
        if path is None:
            return ""

        normalized = str(path).strip().replace("\\", "/")
        if normalized.startswith("//"):
            # Emby may return //server/share/... while VirtualFolders uses /share/...
            unc_parts = [part for part in normalized[2:].split("/") if part]
            normalized = "/" + "/".join(unc_parts[1:]) if len(unc_parts) > 1 else "/"

        normalized = re.sub(r"/+", "/", normalized)
        if len(normalized) > 1:
            normalized = normalized.rstrip("/")
        return normalized

    @classmethod
    def __path_is_under(cls, item_path, library_path):
        """Return whether an item belongs to a library directory."""
        item_path = cls.__normalize_library_path(item_path)
        library_path = cls.__normalize_library_path(library_path)
        if not item_path or not library_path:
            return False
        return item_path == library_path or item_path.startswith(library_path + "/")

    def __get_all_libraries(self, server, service):
        try:
            lib_items = []
            libraries = self.__get_server_libraries(service)
            for library in libraries:
                if service.type in EMBY_COMPATIBLE_TYPES:
                    library_id = library.get("Id")
                else:
                    library_id = library.get("ItemId")
                if library['Name'] and library_id:
                    lib_item = {
                        "name": f"{server}: {library['Name']}",
                        "value": f"{server}-{library_id}",
                        "server": server,
                        "library": library['Name'],
                        "type": library.get("CollectionType") or "",
                    }
                    lib_items.append(lib_item)
            return lib_items
        except Exception as err:
            logger.error(f"获取所有媒体库失败：{str(err)}")
            return []

    @staticmethod
    def __image_sets(item) -> Tuple[List[Tuple[Any, str, Any]], List[Tuple[Any, str, Any]]]:
        """条目可用的图片：(竖版海报, 横版图)，每项是 (条目 ID, 图片路径, tag)，按优先级排列。"""
        item_type = item.get("Type")
        parent_tags = item.get("ParentBackdropImageTags") or []
        own_backdrops = item.get("BackdropImageTags") or []
        image_tags = item.get("ImageTags") or {}

        own_primary = (item.get("Id"), "Primary", image_tags.get("Primary"))
        series_primary = (item.get("SeriesId"), "Primary", item.get("SeriesPrimaryImageTag"))
        wide = [
            *[(item.get("Id"), f"Backdrop/{idx}", tag) for idx, tag in enumerate(own_backdrops[:4])],
            *[(item.get("ParentBackdropItemId"), f"Backdrop/{idx}", tag) for idx, tag in enumerate(parent_tags[:2])],
            # 有些条目没有背景图，只有 16:9 的缩略图
            (item.get("Id"), "Thumb", image_tags.get("Thumb")),
            (item.get("ParentThumbItemId"), "Thumb", item.get("ParentThumbImageTag")),
            (item.get("SeriesId"), "Thumb", item.get("SeriesThumbImageTag")),
        ]
        if item_type in ("MusicAlbum", "Audio"):
            tall = [
                (item.get("PrimaryImageItemId"), "Primary", item.get("PrimaryImageTag")),
                (item.get("AlbumId"), "Primary", item.get("AlbumPrimaryImageTag")),
                own_primary,
            ]
        elif item_type == "Episode":
            # 单集的 Primary 是 16:9 的剧照，算横版图；竖版海报要用整部剧的
            tall = [series_primary]
            wide.append(own_primary)
        else:
            tall = [own_primary]

        def usable(candidates):
            return [candidate for candidate in candidates if candidate[0] and candidate[2]]

        return usable(tall), usable(wide)

    def __image_candidates(self, item) -> List[Tuple[Any, str, Any]]:
        """按首选顺序列出条目的图片：(条目 ID, 图片路径, tag)。"""
        tall, wide = self.__image_sets(item)
        return [*tall, *wide] if self.__prefer_primary() else [*wide, *tall]

    @staticmethod
    def __image_path(candidate: Tuple[Any, str, Any], sized: bool = False) -> str:
        item_id, image_path, tag = candidate
        url = f'Items/{item_id}/Images/{image_path}?tag={tag}&api_key=[APIKEY]'
        if sized:
            url += f'&maxWidth={MATERIAL_MAX_SIZE}&maxHeight={MATERIAL_MAX_SIZE}'
        return url

    def __get_image_url(self, item):
        """
        从媒体项信息中获取图片URL
        """
        candidates = self.__image_candidates(item)
        return self.__image_path(candidates[0]) if candidates else None

    def __material_urls(self, service, item) -> List[str]:
        """
        这个条目要下载的图。第一张可用的是首选图，之后第一张可用的是另一种比例的备用图。
        用户指定只用海报或只用背景图时，只有另一种完全没有才用。
        """
        tall, wide = self.__image_sets(item)
        # 选图时若挑中了更出色的备选背景图（Backdrop/1 或 Backdrop/2），将其置顶优先下载
        best_wide = item.get("_mcg_wide")
        if best_wide and wide:
            wide = [best_wide] + [cand for cand in wide if cand != best_wide]
        # 选图时已经判定这个条目的背景图不够好：只用海报
        if item.get("_mcg_use") == "tall" and tall:
            wide = []
        if self._use_primary in (None, "", "auto"):
            first, second = (tall, wide) if self.__prefer_primary() else (wide, tall)
            # 备用图要是另一种比例：首选图都下载失败时才轮到同类的下一张
            ordered = [*first[:1], *second[:1], *first[1:], *second[1:]]
        elif self._use_primary:
            ordered = tall or wide
        else:
            ordered = wide or tall
        return [_api_root(service) + self.__image_path(candidate, sized=True) for candidate in ordered]

    def __get_item_id(self, item):
        """
        从媒体项信息中获取项目ID
        """
        candidates = self.__image_candidates(item)
        return candidates[0][0] if candidates else None

    def __download_image(self, service, imageurl, library_name, count=None, retries=3, delay=1, alt=False):
        """
        下载图片到 self._covers_path/library_name/，文件名为 {count}.jpg，备用图为 {count}.alt.jpg。
        只有通过校验的图片才会落盘，媒体服务器返回错误页时不会污染素材目录。
        """
        try:
            subdir = self.__library_work_dir(library_name)
            subdir.mkdir(parents=True, exist_ok=True)
            suffix = ALT_SUFFIX if alt else ""
            filename = f"{count}{suffix}.jpg" if count is not None else f"img_{int(time.time())}.jpg"
            filepath = subdir / filename
            temp_path = subdir / f"{filename}.part"

            for attempt in range(1, retries + 1):
                if '[HOST]' in imageurl:
                    if not service:
                        return None
                    response = service.instance.get_data(url=imageurl)
                else:
                    response = RequestUtils().get_res(url=imageurl)

                if response is not None and response.status_code == 200 and response.content:
                    temp_path.write_bytes(response.content)
                    try:
                        with Image.open(temp_path) as image:
                            image.verify()
                        temp_path.replace(filepath)
                        return str(filepath)
                    except Exception as error:
                        logger.warning(f"下载到的图片无法解析：{error}")
                        temp_path.unlink(missing_ok=True)

                if attempt < retries:
                    logger.warning(f"第 {attempt} 次尝试下载失败：{self.__loggable_url(imageurl)}")
                    time.sleep(delay)

            logger.warning(f"图片下载失败（尝试 {retries} 次）：{self.__loggable_url(imageurl)}")
            return None

        except Exception as err:
            logger.error(f"下载图片异常：{str(err)}")
            return None

    @staticmethod
    def __loggable_url(url: str) -> str:
        """日志里不写密钥。"""
        return re.sub(r"(api_key=)[^&]*", r"\1***", str(url))

    @staticmethod
    def __cover_extension(image_base64: str) -> str:
        for prefix, extension in (("R0lG", "gif"), ("UklG", "webp"), ("/9j/", "jpg")):
            if image_base64.startswith(prefix):
                return extension
        return "png"

    def __save_image_to_local(self, image_base64, library_name: str, owner: str) -> Optional[Path]:
        """先写临时文件，完整写入后才使封面对历史页和重试任务可见。"""
        temp_path = None
        try:
            local_path = self.__get_recent_cover_output_dir()
            local_path.mkdir(parents=True, exist_ok=True)

            safe_library = self.__sanitize_filename(library_name) or "library"
            now = datetime.datetime.now()
            timestamp = now.strftime("%Y-%m-%d-%H-%M-%S")
            if owner:
                timestamp += f"-{now.microsecond:06d}-{owner}"
            ext = self.__cover_extension(image_base64)
            file_path = local_path / f"{timestamp}__{safe_library}.{ext}"
            temp_path = local_path / f".mcg-{secrets.token_hex(12)}.tmp"
            with temp_path.open("xb") as tmp:
                tmp.write(base64.b64decode(image_base64, validate=True))
            temp_path.replace(file_path)
            logger.info(f"图片已保存到本地: {file_path}")
            self.__trim_saved_cover_history(local_path)
            return file_path
        except Exception as err:
            logger.error(f"保存图片到本地失败: {str(err)}")
            return None
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)

    def __trim_saved_cover_history(self, local_path: Path):
        """按媒体库分别保留最新的若干张，只处理插件生成的文件。"""
        limit = self.__clamp_value(
            self._covers_history_limit_per_library,
            1,
            100,
            10,
            "covers_history_limit_per_library[trim]",
            int,
        )
        grouped: Dict[str, List[Path]] = defaultdict(list)
        try:
            for file_path in Path(local_path).iterdir():
                match = COVER_NAME_PATTERN.match(file_path.name)
                if match and file_path.is_file():
                    grouped[match["owner"] or match["library"] or ""].append(file_path)
            for files in grouped.values():
                if len(files) <= limit:
                    continue
                files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
                for old_file in files[limit:]:
                    old_file.unlink(missing_ok=True)
                    logger.info(f"已按历史数量限制删除旧封面: {old_file}")
        except Exception as e:
            logger.warning(f"清理历史封面失败: {e}")


    def __set_library_image(self, service, library, image_base64) -> Optional[int]:
        """返回服务器的真实上传状态，连接失败时记录原因。"""
        try:
            if service.type in EMBY_COMPATIBLE_TYPES:
                library_id = library.get("Id")
            else:
                library_id = library.get("ItemId")

            url = f'{_api_root(service)}Items/{library_id}/Images/Primary?api_key=[APIKEY]'
            extension = self.__cover_extension(image_base64)
            content_type = "image/jpeg" if extension == "jpg" else f"image/{extension}"
            if extension == "gif" and service.type in EMBY_COMPATIBLE_TYPES:
                # Emby 以 PNG 类型存放时，兼容客户端可直接取回原始动图。
                content_type = "image/png"

            res = service.instance.post_data(
                url=url,
                data=image_base64,
                headers={
                    "Content-Type": content_type
                }
            )

            status = res.status_code if res is not None else None
            if status not in (200, 204):
                self._failure_reason = {
                    None: "封面上传未收到响应，请检查连接或超时",
                    401: "封面上传认证失败（401）",
                    403: "当前账号无权上传封面（403）",
                }.get(status, f"媒体服务器拒绝了封面上传（{status}）")
            return status
        except Exception as err:
            self._failure_reason = f"上传封面时出错：{err}"
            logger.error(f"设置「{library['Name']}」封面失败：{str(err)}")
        return None

    def clean_cover_history(self, save=True):
        history = self.get_data('cover_history') or []
        cleaned = []

        for item in history:
            try:
                cleaned_item = {
                    "server": item["server"],
                    "library_id": str(item["library_id"]),
                    "item_id": str(item["item_id"]),
                    "timestamp": float(item["timestamp"])
                }
                cleaned.append(cleaned_item)
            except (KeyError, ValueError, TypeError):
                # 如果字段缺失或格式错误则跳过该项
                continue

        if save:
            self.save_data('cover_history', cleaned)

        return cleaned


    def update_cover_history(self, server, library_id, item_id):
        now = time.time()
        item_id = str(item_id)
        library_id = str(library_id)

        history_item = {
            "server": server,
            "library_id": library_id,
            "item_id": item_id,
            "timestamp": now
        }

        # 用于分组管理：(server, library_id) => list of items；跳过字段不完整的旧记录
        grouped = defaultdict(list)
        for item in self.clean_cover_history(save=False):
            key = (item["server"], item["library_id"])
            grouped[key].append(item)
        key = (server, library_id)
        items = grouped[key]

        # 查找是否已有该 item_id
        existing = next((i for i in items if str(i["item_id"]) == item_id), None)

        if existing:
            # 若已存在且是最新的，跳过
            if existing["timestamp"] >= max(i["timestamp"] for i in items):
                return
            else:
                existing["timestamp"] = now
        else:
            items.append(history_item)

        # 排序 + 截取前9
        grouped[key] = sorted(items, key=lambda x: x["timestamp"], reverse=True)[:9]

        # 重新整合所有分组的数据
        new_history = []
        for item_list in grouped.values():
            new_history.extend(item_list)

        self.save_data('cover_history', new_history)
        return [
            item for item in new_history
            if str(item.get("library_id")) == str(library_id)
        ]

    @staticmethod
    def __has_material(library_dir: Path) -> bool:
        """目录里有没有能用的图。数量不够没关系，风格会循环使用已有的图。"""
        library_dir = Path(library_dir)
        return library_dir.is_dir() and any(
            entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS for entry in library_dir.iterdir())

    @staticmethod
    def __detect_font_source(value: str) -> Optional[str]:
        value = (value or "").strip()
        if not value:
            return None
        if re.match(r'^https?://[^\s]+$', value, re.IGNORECASE):
            return 'url'
        if os.path.isabs(value) or value.startswith(('.', '~', '/')) or re.search(r'[\\/]', value):
            return 'path'
        return None

    def __get_fonts(self):
        """提前准备用户指定的字体。跟随风格的字体在生成时按标题内容取用，用不到的不会下载。"""
        Path(self._font_path).mkdir(parents=True, exist_ok=True)
        self._zh_font_path = self._en_font_path = ""
        if self._zh_font_custom or self._zh_font_preset != AUTO_FONT:
            self._zh_font_path = self.__resolve_font("主标题", self._zh_font_preset, self._zh_font_custom, "zh") or ""
        if self._en_font_custom or self._en_font_preset != AUTO_FONT:
            self._en_font_path = self.__resolve_font("副标题", self._en_font_preset, self._en_font_custom, "en") or ""

    def __resolve_font(self, lang: str, preset: str, custom: str, slot: str) -> Optional[Path]:
        """取得一个字体文件：优先本地，其次下载，下载失败时退回备用字体。"""
        font_dir = Path(self._font_path)
        font_dir.mkdir(parents=True, exist_ok=True)
        source = self.__detect_font_source(custom)
        if source == 'path':
            local = Path(custom.strip())
            if validate_font_file(local):
                logger.debug(f"{lang}字体: 使用本地指定路径 {local}")
                return local
            logger.warning(f"{lang}字体: 本地指定路径 {local} 无效或文件不存在")

        if source == 'url':
            url = custom.strip()
            base_name = f"{slot}_custom"
        elif preset in FONT_FILES:
            url = FONT_BASE_URL + FONT_FILES[preset]
            base_name = preset
            _, _, paths, _ = self.__get_font_presets()
            local = paths.get(preset)
            if local and validate_font_file(Path(local)):
                logger.debug(f"{lang}字体: 使用已有字体 {local}")
                return Path(local)
        else:
            return None

        target = font_dir / f"{base_name}{self.get_file_extension_from_url(url, fallback_ext='.ttf')}"
        hash_file = font_dir / f"{base_name}_url.hash"
        url_hash = hashlib.md5(url.encode()).hexdigest()
        try:
            changed = not hash_file.exists() or hash_file.read_text() != url_hash
        except Exception as error:
            logger.warning(f"读取哈希文件失败 {hash_file}: {error}。将重新下载。")
            changed = True
        is_valid = validate_font_file(target)
        if not changed and is_valid:
            return target

        logger.info(f"{lang}字体需要下载: {url}")
        if self.download_font_safely_with_timeout(url, target):
            try:
                hash_file.write_text(url_hash)
            except Exception as error:
                logger.error(f"写入哈希文件失败 {hash_file}: {error}")
            return target

        logger.critical(f"无法获取{lang}字体: {url}")
        if is_valid:
            logger.warning(f"下载失败，继续使用已有的字体文件 {target}")
            return target
        fallback = FONT_FALLBACKS.get(preset) if source != 'url' else None
        if fallback:
            return self.__fallback_font(fallback, FONT_BASE_URL + FONT_FILES[fallback])
        return None

    def __fallback_font(self, preset: str, url: str) -> Optional[Path]:
        """默认字体下载失败时改用备用字体，优先用本地已有的文件。"""
        _, _, paths, _ = self.__get_font_presets()
        local = paths.get(preset)
        if local and validate_font_file(Path(local)):
            logger.warning(f"默认字体不可用，本次改用 {preset}，下次生成时会重新尝试下载")
            return Path(local)
        target = Path(self._font_path) / f"{preset}{self.get_file_extension_from_url(url, fallback_ext='.ttf')}"
        if self.download_font_safely_with_timeout(url, target):
            logger.warning(f"默认字体不可用，本次改用 {preset}，下次生成时会重新尝试下载")
            return target
        return None

    def __sanitize_filename(self, filename: str) -> str:
        """
        将媒体库名称转换为安全的文件名，特别处理数字或字母开头的名称
        """
        if not filename:
            return "unknown"

        # 移除或替换不安全的字符
        # 替换Windows和Unix系统中不允许的字符
        unsafe_chars = r'[<>:"/\\|?*]'
        safe_name = re.sub(unsafe_chars, '_', filename)

        # 移除前后空格
        safe_name = safe_name.strip()

        # 如果名称为空，使用默认名称
        if not safe_name:
            return "unknown"

        # 确保不以点开头（在某些系统中是隐藏文件）
        if safe_name.startswith('.'):
            safe_name = '_' + safe_name[1:]

        # 限制长度（避免路径过长）
        if len(safe_name) > 100:
            safe_name = safe_name[:100]

        if safe_name != filename and filename not in self._sanitize_log_cache:
            self._sanitize_log_cache.add(filename)
            logger.debug(f"文件名安全化: '{filename}' -> '{safe_name}'")
        return safe_name

    def health_check(self) -> bool:
        """
        插件健康检查，确保关键组件正常
        """
        try:
            # 检查分辨率配置
            if not hasattr(self, '_resolution_config') or self._resolution_config is None:
                logger.warning("分辨率配置缺失，重新初始化")
                # 使用用户设置的分辨率，而不是硬编码的1080p
                if self._resolution == "custom":
                    self._resolution_config = ResolutionConfig((self._custom_width, self._custom_height))
                else:
                    self._resolution_config = ResolutionConfig(self._resolution)

            logger.info("插件健康检查通过")
            return True

        except Exception as e:
            logger.error(f"健康检查失败: {e}")
            return False

    def download_font_safely_with_timeout(self, font_url: str, font_path: Path, timeout: int = 60) -> bool:
        """
        带超时的安全字体下载方法，避免首次下载时阻塞过久
        """
        try:
            logger.info(f"开始下载字体（{timeout} 秒收不到数据算超时）: {font_url}")
            return self.download_font_safely(font_url, font_path, retries=1, timeout=timeout)

        except Exception as e:
            logger.error(f"字体下载过程中出现异常: {e}")
            return False

    @staticmethod
    def __download_strategies(url: str) -> List[Tuple[str, str, Any]]:
        strategies = []
        is_github_url = bool(re.search(r"(^|\.)github\.com$|(^|\.)raw\.githubusercontent\.com$", urlparse(url).hostname or ""))
        if is_github_url and getattr(settings, "GITHUB_PROXY", None):
            strategies.append(("GitHub镜像站", f"{UrlUtils.standardize_base_url(settings.GITHUB_PROXY)}{url}", None))
        proxies = getattr(settings, "PROXY", None)
        if proxies:
            strategies.append(("系统代理", url, proxies))
        strategies.append(("直连", url, None))
        return strategies

    def download_font_safely(self, font_url: str, font_path: Path, retries: int = 2, timeout: int = 30):
        """
        从链接下载字体文件到指定目录，使用优化的网络助手
        :param font_url: 字体文件URL
        :param font_path: 保存路径
        :param retries: 每种策略的最大重试次数（减少重试次数）
        :param timeout: 读取超时（两次收到数据之间最多等多久）
        :return: 是否下载成功
        """
        logger.info(f"准备下载字体: {font_url} -> {font_path}")

        # 使用优化的网络助手进行下载
        network_helper = NetworkHelper(timeout=timeout, max_retries=retries)

        strategies = self.__download_strategies(font_url)

        # 遍历所有策略
        for strategy_name, target_url, strategy_proxies in strategies:
            logger.info(f"尝试使用策略：{strategy_name} 下载字体: {target_url}")

            # 创建临时文件路径
            temp_path = font_path.with_suffix('.temp')

            try:
                # 使用网络助手下载
                if network_helper.download_file_sync(target_url, temp_path, proxies=strategy_proxies):
                    # 验证下载的字体文件
                    if validate_font_file(temp_path):
                        # 验证通过后，将临时文件移动到正确位置
                        temp_path.replace(font_path)
                        logger.info(f"字体下载成功: 使用策略 {strategy_name}")
                        return True
                    else:
                        logger.warning(f"下载的字体文件验证失败，可能已损坏")
                        if temp_path.exists():
                            temp_path.unlink()
                else:
                    logger.warning(f"策略 {strategy_name} 下载失败")

            except Exception as e:
                logger.warning(f"策略 {strategy_name} 下载出错: {e}")
                # 清理可能的临时文件
                if temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass

        # 所有策略都失败
        logger.error(f"所有下载策略均失败，无法下载字体，建议手动下载字体: {font_url}")
        return False

    def get_file_extension_from_url(self, url: str, fallback_ext: str = ".ttf") -> str:
        """
        从链接获取字体扩展名扩展名
        """
        try:
            parsed_url = urlparse(url)
            path_part = parsed_url.path
            if path_part:
                filename = os.path.basename(path_part)
                _ , ext = os.path.splitext(filename)
                return ext if ext else fallback_ext
            else:
                logger.warning(f"无法从URL中提取路径部分: {url}. 使用备用扩展名: {fallback_ext}")
                return fallback_ext
        except Exception as e:
            logger.error(f"解析URL时出错 '{url}': {e}. 使用备用扩展名: {fallback_ext}")
            return fallback_ext

    def stop_service(self):
        """
        停止服务
        """
        try:
            if self._update_lock.locked():
                self._event.set()
            with self._monitor_lock:
                if self._monitor_timer:
                    self._monitor_timer.cancel()
                    self._monitor_timer = None
                self._monitor_pending.clear()
            if self._scheduler:
                self._scheduler.remove_all_jobs()
                if self._scheduler.running:
                    # 不等待正在运行的任务，否则保存配置会被长时间阻塞
                    self._scheduler.shutdown(wait=False)
                self._scheduler = None
        except Exception as e:
            logger.error(f"停止服务失败: {str(e)}")
