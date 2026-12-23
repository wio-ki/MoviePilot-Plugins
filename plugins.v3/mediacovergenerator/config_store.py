"""
动态封面工坊配置解析、单库覆写持久化、方案导入导出与入库去重历史服务。
"""

from __future__ import annotations

import datetime
import re
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from app.sdk.logging import logger

from app.plugins.mediacovergenerator.constants import (
    ALL_STYLES,
    ANIMATED_STYLES,
    ANIMATION_FORMATS,
    ANIMATION_RESOLUTIONS,
    DEFAULT_ANIMATION_FORMAT,
    DEFAULT_ANIMATION_RESOLUTION,
    DEFAULT_MAX_CACHE_MB,
    PLUGIN_VERSION,
    STATIC_STYLES,
    STYLE_COUNT,
    VALID_SORT_OVERRIDES,
)
from app.plugins.mediacovergenerator.services.fonts import AUTO_FONT
from app.plugins.mediacovergenerator.services.media_source import parse_title_config
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig

EXPORTABLE_CONFIG_KEYS = (
    "transfer_monitor",
    "notify",
    "cron",
    "rotate_style",
    "rotate_styles",
    "delay",
    "sort_by",
    "ai_aesthetic",
    "title_config",
    "cover_style",
    "cover_style_base",
    "cover_style_variant",
    "zh_font_preset",
    "en_font_preset",
    "zh_font_custom",
    "en_font_custom",
    "zh_font_size",
    "en_font_size",
    "zh_font_offset",
    "title_spacing",
    "en_line_spacing",
    "zh_letter_spacing",
    "en_letter_spacing",
    "blur_size",
    "color_ratio",
    "title_scale",
    "use_primary",
    "resolution",
    "bg_color_mode",
    "custom_bg_color",
    "animation_duration",
    "animation_fps",
    "animation_resolution",
    "animation_format",
    "animation_reduce_colors",
    "animation_image_count",
    "save_recent_covers",
    "zspace_scheduled_local",
    "covers_history_limit_per_library",
    "covers_page_history_limit",
    "max_cache_mb",
)


def to_number(value: Any, default: Any, cast_type: type) -> Any:
    """安全将配置项转换为目标数值类型，失败返回默认值。"""
    if value is None or value == "":
        return default
    try:
        return cast_type(float(value)) if cast_type is int else cast_type(value)
    except (TypeError, ValueError):
        return default


def clamp_value(value: Any, minimum: Any, maximum: Any, default_value: Any, name: str, cast_type: type) -> Any:
    """将配置数值限制在合法区间内。"""
    try:
        parsed = cast_type(value)
    except (ValueError, TypeError):
        logger.warning(f"{name} 配置值非法 ({value})，已回退默认值 {default_value}")
        return default_value
    return max(minimum, min(maximum, parsed))


def optional_number(value: Any) -> Optional[float]:
    """将可选数值配置项转为 float 或 None。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compose_cover_style(base_style: str, variant: str) -> str:
    """由静态基础风格与动静形态合成标准风格键。"""
    base = base_style if base_style in STATIC_STYLES else "static_1"
    mode = variant if variant in ("static", "animated") else "animated"
    suffix = base.split("_")[-1]
    return base if mode == "static" else f"animated_{suffix}"


def resolve_cover_style_ui(cover_style: str) -> Tuple[str, str]:
    """拆分风格键为 (static_N, variant)。"""
    if cover_style in ANIMATED_STYLES:
        return f"static_{cover_style.split('_')[-1]}", "animated"
    if cover_style in ALL_STYLES:
        return cover_style, "static"
    return "static_1", "animated"


def get_cover_style_parts(style: Optional[str], fallback: str = "animated_1") -> Tuple[str, int]:
    """解析风格键为 (variant, index)。"""
    raw = (style or fallback or "animated_1").strip()
    variant = "animated" if raw.startswith("animated_") else "static"
    try:
        index = int(raw.split("_")[-1])
    except (TypeError, ValueError):
        index = 1
    return variant, max(1, min(STYLE_COUNT, index))


def sanitize_rotate_styles(raw: Any) -> List[int]:
    """规范化自定义轮换风格编号列表（去重保序，仅保留 1..STYLE_COUNT；空列表表示全量轮换）。"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        items: List[Any] = [part.strip() for part in re.split(r"[,，、\s]+", raw.strip()) if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return []

    result: List[int] = []
    seen = set()
    for entry in items:
        if isinstance(entry, bool):
            continue
        num: Optional[int] = None
        if isinstance(entry, int):
            num = entry
        elif isinstance(entry, float) and entry.is_integer():
            num = int(entry)
        elif isinstance(entry, str):
            text = entry.strip()
            if text.isdigit():
                num = int(text)
            else:
                match = re.fullmatch(r"(?:animated|static|style)_(\d{1,2})", text, re.IGNORECASE)
                if match:
                    num = int(match.group(1))
        if num is not None and 1 <= num <= STYLE_COUNT and num not in seen:
            seen.add(num)
            result.append(num)
    return result


def _sanitize_media_items(raw: Any, limit: int) -> List[Dict[str, str]]:
    """规范化单库钉选或排除的媒体条目列表（按 ID 去重并裁剪长度）。"""
    if not isinstance(raw, list):
        return []
    result: List[Dict[str, str]] = []
    seen = set()
    for entry in raw:
        if isinstance(entry, str):
            item_id = entry.strip()[:128]
            item_name = item_id
            year, mtype = "", ""
        elif isinstance(entry, dict):
            item_id = str(entry.get("id") or "").strip()[:128]
            item_name = str(entry.get("name") or item_id).strip()[:256]
            year = str(entry.get("year") or "").strip()[:16]
            mtype = str(entry.get("type") or "").strip()[:32]
        else:
            continue
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        result.append({"id": item_id, "name": item_name, "year": year, "type": mtype})
        if len(result) >= limit:
            break
    return result


def sanitize_library_override(payload: Dict[str, Any]) -> Dict[str, Any]:
    """规范化单个媒体库的独立覆写配置（含选片锁图与排除列表）。"""
    sort_by = str(payload.get("sort_by") or "").strip()
    if sort_by not in VALID_SORT_OVERRIDES:
        sort_by = ""
    bg_color = str(payload.get("bg_color") or "").strip()[:64]
    if bg_color and not re.fullmatch(r"#[0-9a-fA-F]{6}", bg_color):
        bg_color = ""
    pinned = _sanitize_media_items(payload.get("pinned_items"), 12)
    pinned_ids = {item["id"] for item in pinned}
    excluded = [
        item for item in _sanitize_media_items(payload.get("excluded_items"), 50)
        if item["id"] not in pinned_ids
    ]
    return {
        "sort_by": sort_by,
        "bg_color": bg_color,
        "locked": bool(payload.get("locked", False)),
        "custom_dir": str(payload.get("custom_dir") or "").strip()[:512],
        "pinned_items": pinned,
        "excluded_items": excluded,
        "rotate_styles": sanitize_rotate_styles(payload.get("rotate_styles")),
    }


def apply_config_to_plugin(plugin: Any, config: Optional[dict]) -> bool:
    """
    将配置字典加载、校验并回写至插件属性，返回是否存在需要持久化修正的脏字段。
    """
    dirty = False
    cfg = config or {}
    plugin._zspace_scheduled_local = bool(cfg.get("zspace_scheduled_local", False))

    if config:
        plugin._enabled = bool(cfg.get("enabled", False))
        plugin._update_now = bool(cfg.get("update_now", False))
        plugin._transfer_monitor = bool(cfg.get("transfer_monitor", True))
        plugin._notify = bool(cfg.get("notify", False))
        plugin._cron = cfg.get("cron") or ""
        plugin._rotate_style = bool(cfg.get("rotate_style", False))
        plugin._rotate_styles = sanitize_rotate_styles(cfg.get("rotate_styles"))
        plugin._delay = clamp_value(to_number(cfg.get("delay"), 60, int), 0, 3600, 60, "delay", int)
        plugin._selected_servers = list(cfg.get("selected_servers") or [])
        plugin._include_libraries = list(cfg.get("include_libraries") or [])
        plugin._sort_by = cfg.get("sort_by") or "Random"
        plugin._ai_aesthetic = bool(cfg.get("ai_aesthetic", False))
        plugin._covers_output = str(cfg.get("covers_output") or "")
        plugin._covers_input = str(cfg.get("covers_input") or "")
        plugin._title_config = str(cfg.get("title_config") or "")
        plugin._zh_font_url = str(cfg.get("zh_font_url") or "")
        plugin._en_font_url = str(cfg.get("en_font_url") or "")
        plugin._zh_font_path = str(cfg.get("zh_font_path") or "")
        plugin._en_font_path = str(cfg.get("en_font_path") or "")

        raw_style = str(cfg.get("cover_style") or "animated_1")
        default_base, default_variant = resolve_cover_style_ui(raw_style)
        plugin._cover_style_base = str(cfg.get("cover_style_base") or default_base)
        plugin._cover_style_variant = str(cfg.get("cover_style_variant") or default_variant)
        plugin._cover_style = compose_cover_style(plugin._cover_style_base, plugin._cover_style_variant)

        plugin._zh_font_size = cfg.get("zh_font_size")
        plugin._en_font_size = cfg.get("en_font_size")
        plugin._blur_size = clamp_value(to_number(cfg.get("blur_size"), 50, int), 0, 200, 50, "blur_size", int)
        plugin._color_ratio = clamp_value(to_number(cfg.get("color_ratio"), 0.8, float), 0.0, 1.0, 0.8, "color_ratio", float)
        plugin._use_primary = cfg.get("use_primary", "auto")
        plugin._zh_font_custom = str(cfg.get("zh_font_custom") or "")
        plugin._en_font_custom = str(cfg.get("en_font_custom") or "")
        plugin._zh_font_preset = str(cfg.get("zh_font_preset") or AUTO_FONT)
        plugin._en_font_preset = str(cfg.get("en_font_preset") or AUTO_FONT)
        plugin._zh_font_offset = cfg.get("zh_font_offset")
        plugin._title_spacing = cfg.get("title_spacing")
        plugin._en_line_spacing = cfg.get("en_line_spacing")
        plugin._zh_letter_spacing = cfg.get("zh_letter_spacing")
        plugin._en_letter_spacing = cfg.get("en_letter_spacing")
        plugin._title_scale = clamp_value(to_number(cfg.get("title_scale"), 1.0, float), 0.5, 2.0, 1.0, "title_scale", float)
        plugin._resolution = str(cfg.get("resolution") or "720p")
        plugin._custom_width = to_number(cfg.get("custom_width"), 1920, int)
        plugin._custom_height = to_number(cfg.get("custom_height"), 1080, int)
        plugin._animation_duration = clamp_value(
            to_number(cfg.get("animation_duration"), 12, int), 1, 60, 12, "animation_duration", int
        )
        plugin._animation_fps = clamp_value(
            to_number(cfg.get("animation_fps"), 15, int), 1, 30, 15, "animation_fps", int
        )
        anim_res = str(cfg.get("animation_resolution") or DEFAULT_ANIMATION_RESOLUTION)
        plugin._animation_resolution = anim_res if anim_res in ANIMATION_RESOLUTIONS else DEFAULT_ANIMATION_RESOLUTION
        anim_fmt = str(cfg.get("animation_format") or DEFAULT_ANIMATION_FORMAT).strip().lower()
        plugin._animation_format = anim_fmt if anim_fmt in ANIMATION_FORMATS else DEFAULT_ANIMATION_FORMAT

        reduce_colors = cfg.get("animation_reduce_colors", "medium")
        if isinstance(reduce_colors, bool):
            plugin._animation_reduce_colors = "medium" if reduce_colors else "off"
        elif reduce_colors in ("off", "medium", "strong"):
            plugin._animation_reduce_colors = reduce_colors
        else:
            plugin._animation_reduce_colors = "medium"

        plugin._animation_image_count = clamp_value(
            to_number(cfg.get("animation_image_count"), 6, int), 3, 12, 6, "animation_image_count", int
        )
        plugin._clean_images = bool(cfg.get("clean_images", False))
        plugin._clean_fonts = bool(cfg.get("clean_fonts", False))
        plugin._save_recent_covers = bool(cfg.get("save_recent_covers", True))
        plugin._covers_history_limit_per_library = clamp_value(
            to_number(cfg.get("covers_history_limit_per_library"), 10, int),
            1,
            100,
            10,
            "covers_history_limit_per_library",
            int,
        )
        plugin._covers_page_history_limit = clamp_value(
            to_number(cfg.get("covers_page_history_limit"), 50, int),
            1,
            500,
            50,
            "covers_page_history_limit",
            int,
        )
        plugin._max_cache_mb = clamp_value(
            to_number(cfg.get("max_cache_mb"), DEFAULT_MAX_CACHE_MB, int),
            0,
            4096,
            DEFAULT_MAX_CACHE_MB,
            "max_cache_mb",
            int,
        )
        plugin._bg_color_mode = str(cfg.get("bg_color_mode") or "auto")
        if plugin._bg_color_mode not in ("auto", "custom", "image", "config"):
            plugin._bg_color_mode = "auto"
        plugin._custom_bg_color = str(cfg.get("custom_bg_color") or "")

        if cfg.get("all_libraries") and isinstance(cfg.get("all_libraries"), list):
            plugin._all_libraries = cfg["all_libraries"]

        try:
            plugin._resolution_config = ResolutionConfig(plugin._resolution)
        except Exception:
            plugin._resolution = "720p"
            plugin._resolution_config = ResolutionConfig("720p")
            dirty = True

        _, plugin._title_config_error = parse_title_config(plugin._title_config or "")

        # 对历史配置里遗留的非法字段做一次性清洗
        if "style_naming_v2" in cfg or "covers_v3" in cfg:
            dirty = True
    return dirty


def serialize_plugin_config(plugin: Any) -> Dict[str, Any]:
    """将插件运行时属性序列化为持久化配置字典。"""
    plugin._cover_style = compose_cover_style(plugin._cover_style_base, plugin._cover_style_variant)
    plugin._animation_image_count = clamp_value(
        plugin._animation_image_count, 3, 12, 6, "animation_image_count[save]", int
    )
    return {
        "enabled": bool(plugin._enabled),
        "update_now": bool(plugin._update_now),
        "transfer_monitor": bool(plugin._transfer_monitor),
        "notify": bool(plugin._notify),
        "cron": plugin._cron or "",
        "rotate_style": bool(plugin._rotate_style),
        "rotate_styles": sanitize_rotate_styles(getattr(plugin, "_rotate_styles", None)),
        "delay": int(plugin._delay or 60),
        "selected_servers": list(plugin._selected_servers or []),
        "include_libraries": list(plugin._include_libraries or []),
        "all_libraries": list(plugin._all_libraries or []),
        "sort_by": plugin._sort_by or "Random",
        "ai_aesthetic": bool(getattr(plugin, "_ai_aesthetic", False)),
        "covers_output": plugin._covers_output or "",
        "covers_input": plugin._covers_input or "",
        "title_config": plugin._title_config or "",
        "zh_font_url": str(plugin._zh_font_url or ""),
        "en_font_url": str(plugin._en_font_url or ""),
        "zh_font_path": str(plugin._zh_font_path or ""),
        "en_font_path": str(plugin._en_font_path or ""),
        "cover_style": plugin._cover_style,
        "cover_style_base": plugin._cover_style_base,
        "cover_style_variant": plugin._cover_style_variant,
        "zh_font_size": plugin._zh_font_size,
        "en_font_size": plugin._en_font_size,
        "blur_size": plugin._blur_size,
        "color_ratio": plugin._color_ratio,
        "use_primary": plugin._use_primary,
        "zh_font_custom": plugin._zh_font_custom,
        "en_font_custom": plugin._en_font_custom,
        "zh_font_preset": plugin._zh_font_preset,
        "en_font_preset": plugin._en_font_preset,
        "zh_font_offset": plugin._zh_font_offset,
        "title_spacing": plugin._title_spacing,
        "en_line_spacing": plugin._en_line_spacing,
        "zh_letter_spacing": plugin._zh_letter_spacing,
        "en_letter_spacing": plugin._en_letter_spacing,
        "title_scale": plugin._title_scale,
        "resolution": plugin._resolution,
        "animation_duration": plugin._animation_duration,
        "animation_fps": plugin._animation_fps,
        "animation_resolution": plugin._animation_resolution,
        "animation_format": plugin._animation_format,
        "animation_reduce_colors": plugin._animation_reduce_colors,
        "animation_image_count": plugin._animation_image_count,
        "bg_color_mode": plugin._bg_color_mode,
        "custom_bg_color": plugin._custom_bg_color,
        "clean_images": bool(plugin._clean_images),
        "clean_fonts": bool(plugin._clean_fonts),
        "save_recent_covers": bool(plugin._save_recent_covers),
        "zspace_scheduled_local": bool(plugin._zspace_scheduled_local),
        "covers_history_limit_per_library": int(plugin._covers_history_limit_per_library),
        "covers_page_history_limit": int(plugin._covers_page_history_limit),
        "max_cache_mb": int(plugin._max_cache_mb),
    }


def export_preset_bundle(plugin: Any) -> Dict[str, Any]:
    """导出可迁移/可分享的风格与排版方案包（剥离服务器凭据与本机绝对路径）。"""
    full = serialize_plugin_config(plugin)
    safe_cfg = {k: full[k] for k in EXPORTABLE_CONFIG_KEYS if k in full}
    return {
        "schema_version": 1,
        "plugin_version": getattr(plugin, "plugin_version", PLUGIN_VERSION),
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "config": safe_cfg,
        "library_styles": dict(plugin._library_styles or {}),
        "library_overrides": {
            k: {ok: ov for ok, ov in v.items() if ok not in ("custom_dir", "pinned_items", "excluded_items")}
            for k, v in (plugin._library_overrides or {}).items()
            if isinstance(v, dict)
        },
    }


def import_preset_bundle(plugin: Any, bundle: Dict[str, Any], *, merge: bool = False) -> Tuple[bool, str]:
    """校验并导入风格方案包，仅覆盖安全白名单配置键与单库风格/覆写。"""
    if not isinstance(bundle, dict):
        return False, "方案数据格式无效，需为 JSON 对象"
    raw_cfg = bundle.get("config")
    if not isinstance(raw_cfg, dict):
        return False, "方案缺少 config 字段"

    current = serialize_plugin_config(plugin)
    applied_keys = 0
    for key in EXPORTABLE_CONFIG_KEYS:
        if key in raw_cfg:
            current[key] = raw_cfg[key]
            applied_keys += 1

    apply_config_to_plugin(plugin, current)

    raw_styles = bundle.get("library_styles")
    if isinstance(raw_styles, dict):
        new_styles = dict(plugin._library_styles) if merge else {}
        for lib_key, style_val in raw_styles.items():
            if isinstance(style_val, str) and style_val in ALL_STYLES:
                new_styles[str(lib_key)] = style_val
        plugin._library_styles = new_styles
        plugin.save_data("library_styles", new_styles)

    raw_overrides = bundle.get("library_overrides")
    if isinstance(raw_overrides, dict):
        new_overrides = dict(plugin._library_overrides) if merge else {}
        for lib_key, item in raw_overrides.items():
            if not isinstance(item, dict):
                continue
            cleaned = sanitize_library_override({**item, "custom_dir": ""})
            if any(cleaned.values()):
                new_overrides[str(lib_key)] = cleaned
        plugin._library_overrides = new_overrides
        plugin.save_data("library_overrides", new_overrides)

    plugin._update_config()
    return True, f"已导入方案（应用 {applied_keys} 项配置、{len(plugin._library_styles)} 个独享风格）"


def clean_cover_history(plugin: Any, save: bool = True) -> List[Dict[str, Any]]:
    """清洗并校验入库去重历史记录。"""
    history = plugin.get_data("cover_history") or []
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
        plugin.save_data("cover_history", cleaned)
    return cleaned


def update_cover_history(plugin: Any, server: str, library_id: Any, item_id: Any) -> List[Dict[str, Any]]:
    """记录单个媒体库最近使用过的媒体条目 ID（每库保留 9 条用于入库去重）。"""
    now = time.time()
    item_id_s = str(item_id)
    library_id_s = str(library_id)
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for item in clean_cover_history(plugin, save=False):
        grouped[(item["server"], item["library_id"])].append(item)
    key = (server, library_id_s)
    items = grouped[key]
    existing = next((i for i in items if str(i["item_id"]) == item_id_s), None)
    if existing:
        if existing["timestamp"] >= max(i["timestamp"] for i in items):
            return items
        existing["timestamp"] = now
    else:
        items.append({"server": server, "library_id": library_id_s, "item_id": item_id_s, "timestamp": now})
    grouped[key] = sorted(items, key=lambda x: x["timestamp"], reverse=True)[:9]
    new_history = [item for lst in grouped.values() for item in lst]
    plugin.save_data("cover_history", new_history)
    return [item for item in new_history if str(item.get("library_id")) == library_id_s]
