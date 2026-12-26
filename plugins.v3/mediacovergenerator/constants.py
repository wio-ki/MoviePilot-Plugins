"""
动态封面工坊 V3 公共常量、风格文案与默认配置模型。

取代原 V2/Vuetify JSON 渲染模块（ui.py），仅保留纯 V3 配置常量与辅助函数。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from app.plugins.mediacovergenerator.style.catalog import STYLE_COUNT, style_info

PLUGIN_VERSION = "3.5.0"
ACCENT = "#2FA97C"

STATIC_STYLES = frozenset(f"static_{index}" for index in range(1, STYLE_COUNT + 1))
ANIMATED_STYLES = frozenset(f"animated_{index}" for index in range(1, STYLE_COUNT + 1))
ALL_STYLES = STATIC_STYLES | ANIMATED_STYLES

EXAMPLE_BASE_URL = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/images/"
EXAMPLE_NAME_PATTERN = re.compile(r"^(?:style_(\d{1,2})(?:_motion)?|type_[a-z]{2,16})\.webp$")

ANIMATION_RESOLUTIONS = ("320x180", "400x225", "480x270")
ANIMATION_FORMATS = ("gif", "webp")
DEFAULT_ANIMATION_RESOLUTION = "400x225"
DEFAULT_ANIMATION_FORMAT = "gif"
PREVIEW_SIZE = (480, 270)
LIVE_PREVIEW_SIZE = (640, 360)
LIBRARY_CACHE_SECONDS = 120
DEFAULT_MAX_CACHE_MB = 256
MIN_MONITOR_DELAY_SECONDS = 5
MONITOR_PENDING_MAX = 64

VALID_SORT_OVERRIDES = frozenset({"", "Random", "DateCreated", "PremiereDate"})
ONCE_JOB_UPDATE = "update_once"
ONCE_JOB_MONITOR = "monitor_flush"

PAGE_TABS: List[Tuple[str, str, str]] = [
    ("style", "风格", "mdi-palette-swatch-outline"),
    ("libraries", "媒体库", "mdi-folder-multiple-image"),
    ("history", "历史", "mdi-history"),
    ("maintain", "维护", "mdi-wrench-outline"),
]

TITLE_EXAMPLE = """# 按媒体库名称配置封面标题，名称需与媒体库完全一致
# 第三行点缀色可选
电影:
  - 电影
  - MOVIES
  - "#B5845C"
电视剧:
  - 电视剧
  - TV SHOWS
"""


def style_label(index: int, variant: str = "animated") -> str:
    """格式化风格展示名称，例如「01 序幕 · 动态」。"""
    info = style_info(index)
    suffix = "动态" if variant == "animated" else "静态"
    return f"{info.index:02d} {info.name} · {suffix}"


def default_form_model() -> Dict[str, Any]:
    """返回 V3 配置页默认数据结构。"""
    return {
        "enabled": True,
        "transfer_monitor": True,
        "notify": False,
        "cron": "",
        "rotate_style": False,
        "rotate_cron": "",
        "rotate_styles": [],
        "delay": 60,
        "selected_servers": [],
        "include_libraries": [],
        "sort_by": "Random",
        "ai_aesthetic": False,
        "title_config": "",
        "cover_style": "animated_1",
        "cover_style_base": "static_1",
        "cover_style_variant": "animated",
        "zh_font_preset": "auto",
        "en_font_preset": "auto",
        "zh_font_custom": "",
        "en_font_custom": "",
        "zh_font_size": None,
        "en_font_size": None,
        "zh_font_offset": None,
        "title_spacing": None,
        "en_line_spacing": None,
        "zh_letter_spacing": None,
        "en_letter_spacing": None,
        "blur_size": 50,
        "color_ratio": 0.8,
        "title_scale": 1.0,
        "use_primary": "auto",
        "resolution": "720p",
        "bg_color_mode": "auto",
        "custom_bg_color": "",
        "animation_duration": 12,
        "animation_fps": 15,
        "animation_resolution": DEFAULT_ANIMATION_RESOLUTION,
        "animation_format": DEFAULT_ANIMATION_FORMAT,
        "animation_reduce_colors": "medium",
        "animation_image_count": 6,
        "save_recent_covers": True,
        "zspace_scheduled_local": False,
        "covers_history_limit_per_library": 10,
        "covers_page_history_limit": 50,
        "max_cache_mb": DEFAULT_MAX_CACHE_MB,
        "covers_input": "",
        "covers_output": "",
    }
