"""
媒体服务器（Emby / Jellyfin / 极影视）媒体库查询、候选筛选、并发画质评分、素材下载与封面上传服务。
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace as dc_replace
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import yaml
from PIL import Image, ImageOps

from app.sdk.logging import logger
from app.sdk.network import RequestUtils

from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, style_info
from app.plugins.mediacovergenerator.style.framing import ALT_SUFFIX
from app.plugins.mediacovergenerator.style.quality import (
    ACCEPT_SCORE,
    GOOD_WIDE_SCORE,
    GOOD_WIDE_SCORE_ANIME,
    POSTER_ASPECT,
    POSTER_BONUS,
    QUALITY_ALGO_VERSION,
    assess,
    rank,
)

LIVE_TV_TYPE = "livetv"
HOME_VIDEOS_TYPES = frozenset({"homevideos", "photos"})
MUSIC_VIDEOS_TYPE = "musicvideos"
MIXED_COLLECTION_TYPES = frozenset({"", "mixed"})
UNSUPPORTED_COLLECTION_TYPES = frozenset({"books", "audiobooks", "games"})
COLLECTION_TYPE_LABELS = {
    "movies": "电影",
    "tvshows": "剧集",
    "music": "音乐",
    "musicvideos": "音乐视频",
    "homevideos": "家庭视频",
    "photos": "照片",
    "boxsets": "合集",
    "playlists": "播放列表",
    "livetv": "电视直播",
    "mixed": "混合内容",
    "books": "书籍",
    "audiobooks": "有声书",
    "games": "游戏",
}
MIXED_FALLBACK_ITEM_TYPES = "Video,Photo,MusicVideo,MusicAlbum,Audio"
EMBY_COMPATIBLE_TYPES = ("emby", "zspace")
SUPPORTED_SERVER_TYPES = EMBY_COMPATIBLE_TYPES + ("jellyfin",)
SERVER_TYPE_NAMES = {
    "emby": "Emby",
    "zspace": "极影视",
    "jellyfin": "Jellyfin",
    "plex": "Plex",
    "trimemedia": "飞牛影视",
    "ugreen": "绿联影视",
    "navidrome": "Navidrome",
}
NUMBERED_IMAGE_PATTERN = re.compile(r"^[1-9][0-9]*(\.alt)?\.jpg$", re.IGNORECASE)
MATERIAL_MAX_SIZE = 1920
SELECTION_POOL_FACTOR = 4
SELECTION_POOL_MAX = 36
SELECTION_PREVIEW_SIZE = 480
ANIME_GENRES = ("动画", "动漫", "animation", "anime", "アニメ", "cartoon", "卡通")
ANIME_LIBRARY = re.compile(r"动漫|动画|番剧|新番|日番|卡通|anime|animation|アニメ|cartoon", re.IGNORECASE)
STALE_EPISODE_BATCHES = 3
CONCURRENT_WORKERS = 3


class MediaServerAdapter:
    """媒体服务器协议适配抽象层，隔离 Emby / Jellyfin / 极影视 等服务端差异。"""

    server_type: str = "emby"

    def __init__(self, service: Any) -> None:
        self.service = service

    def api_root(self) -> str:
        return "[HOST]emby/"

    def library_id(self, library: Dict[str, Any]) -> Any:
        return library.get("Id") or library.get("ItemId")

    def virtual_folders_url(self) -> str:
        return f"{self.api_root()}Library/VirtualFolders/Query?api_key=[APIKEY]"

    def parse_virtual_folders(self, data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, dict):
            return list(data.get("Items") or [])
        return list(data or [])

    def upload_content_type(self, extension: str) -> str:
        if extension == "jpg":
            return "image/jpeg"
        if extension == "gif":
            # Emby / 极影视以 PNG MIME 接收 GIF 可保持各主流客户端直接拉取原始动图。
            return "image/png"
        return f"image/{extension}"


class EmbyAdapter(MediaServerAdapter):
    server_type = "emby"


class ZSpaceAdapter(MediaServerAdapter):
    server_type = "zspace"

    def parse_virtual_folders(self, data: Any) -> List[Dict[str, Any]]:
        raw = super().parse_virtual_folders(data)
        return [
            {**library, "Id": library.get("Id") or library["ItemId"]}
            for library in raw
            if isinstance(library, dict) and (library.get("Id") or library.get("ItemId"))
        ]


class JellyfinAdapter(MediaServerAdapter):
    server_type = "jellyfin"

    def api_root(self) -> str:
        return "[HOST]"

    def library_id(self, library: Dict[str, Any]) -> Any:
        return library.get("ItemId") or library.get("Id")

    def virtual_folders_url(self) -> str:
        return f"{self.api_root()}Library/VirtualFolders?api_key=[APIKEY]"

    def parse_virtual_folders(self, data: Any) -> List[Dict[str, Any]]:
        return list(data or []) if isinstance(data, list) else list((data or {}).get("Items") or [])

    def upload_content_type(self, extension: str) -> str:
        return "image/jpeg" if extension == "jpg" else f"image/{extension}"


_ADAPTER_REGISTRY: Dict[str, type[MediaServerAdapter]] = {
    "emby": EmbyAdapter,
    "zspace": ZSpaceAdapter,
    "jellyfin": JellyfinAdapter,
}


def get_server_adapter(service: Any) -> MediaServerAdapter:
    """根据服务类型返回对应的媒体服务器协议适配器。"""
    srv_type = str(getattr(service, "type", "emby") or "emby").lower()
    adapter_cls = _ADAPTER_REGISTRY.get(srv_type, EmbyAdapter)
    return adapter_cls(service)


def api_root(service: Any) -> str:
    """MoviePilot 会把 [HOST] 替换为带尾斜杠的服务器地址（含反代子路径）。"""
    return get_server_adapter(service).api_root()


def loggable_url(url: str) -> str:
    """脱敏日志中的媒体服务器 API 密钥。"""
    return re.sub(r"(api_key=)[^&]*", r"\1***", str(url))


def normalize_library_path(path: Any) -> str:
    """规范化 Emby/Jellyfin 返回的本地或 UNC 路径用于前缀匹配。"""
    if path is None:
        return ""
    normalized = str(path).strip().replace("\\", "/")
    if normalized.startswith("//"):
        unc_parts = [part for part in normalized[2:].split("/") if part]
        normalized = "/" + "/".join(unc_parts[1:]) if len(unc_parts) > 1 else "/"
    normalized = re.sub(r"/+", "/", normalized)
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return normalized


def path_is_under(item_path: Any, library_path: Any) -> bool:
    """判断条目路径是否归属某个媒体库根目录。"""
    item_norm = normalize_library_path(item_path)
    lib_norm = normalize_library_path(library_path)
    if not item_norm or not lib_norm:
        return False
    return item_norm == lib_norm or item_norm.startswith(lib_norm + "/")


def parse_title_config(yaml_str: str) -> Tuple[Dict[str, List[str]], str]:
    """解析标题 YAML 配置，返回 (解析后的字典, 错误信息)。"""
    if not yaml_str or not str(yaml_str).strip():
        return {}, ""
    try:
        normalized_text = (
            str(yaml_str)
            .replace("\\r\\n", "\n")
            .replace("\\r", "\n")
            .replace("\\n", "\n")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\t", "  ")
        )
        processed_lines = []
        for line in normalized_text.split("\n"):
            if line and not line[0].isspace() and not line.startswith(("#", "-")):
                normalized = line.replace("：", ":", 1) if ":" not in line else line
                key_part, separator, value_part = normalized.partition(":")
                key_part = key_part.strip()
                if separator and key_part and key_part[0] not in "\"'":
                    if key_part[0].isdigit() or any(char in key_part for char in " -.()[]"):
                        key_part = json.dumps(key_part, ensure_ascii=False)
                    line = f"{key_part}:{value_part}"
            processed_lines.append(line)

        title_config = yaml.safe_load("\n".join(processed_lines)) or {}
        if not isinstance(title_config, dict):
            return {}, "标题配置应为「媒体库名称: 标题列表」的形式"
        filtered: Dict[str, List[str]] = {}
        for key, value in title_config.items():
            if isinstance(value, list) and len(value) >= 2:
                filtered[str(key)] = ["" if part is None else str(part) for part in value[:3]]
            else:
                logger.warning(f"标题配置项格式不正确，已忽略: {key} -> {value}")
        return filtered, ""
    except Exception as error:
        logger.warning(f"YAML 解析失败，使用空配置: {error}")
        return {}, str(error).split("\n")[0]


# 常见中英文媒体库「开箱即用」副标题与专属点缀色字典
BUILTIN_LIBRARY_PROFILES: Dict[str, Tuple[str, str]] = {
    "电影": ("MOVIES", "#D4A359"),
    "华语电影": ("CHINESE CINEMA", "#C4635C"),
    "国产电影": ("CHINESE CINEMA", "#C4635C"),
    "华语片": ("CHINESE CINEMA", "#C4635C"),
    "外语电影": ("WORLD CINEMA", "#5C8EC4"),
    "欧美电影": ("WESTERN CINEMA", "#5C8EC4"),
    "日韩电影": ("ASIAN CINEMA", "#B5845C"),
    "亚洲电影": ("ASIAN CINEMA", "#B5845C"),
    "经典电影": ("CLASSIC CINEMA", "#C59B6D"),
    "高分电影": ("TOP RATED", "#D4A359"),
    "院线电影": ("NOW PLAYING", "#D97757"),
    "动画电影": ("ANIMATED FILMS", "#E57A9E"),
    "4k电影": ("4K ULTRA HD", "#E0A951"),
    "4k原盘": ("4K REMUX", "#E0A951"),
    "原盘电影": ("BLU-RAY REMUX", "#D4A359"),
    "蓝光原盘": ("BLU-RAY REMUX", "#D4A359"),
    "电视剧": ("TV SHOWS", "#58DDA3"),
    "剧集": ("TV SERIES", "#58DDA3"),
    "国产剧": ("CHINESE DRAMAS", "#D97757"),
    "华语剧": ("CHINESE DRAMAS", "#D97757"),
    "陆剧": ("CHINESE DRAMAS", "#D97757"),
    "港台剧": ("HK & TW DRAMAS", "#C98A5B"),
    "港剧": ("HK DRAMAS", "#C98A5B"),
    "台剧": ("TW DRAMAS", "#C98A5B"),
    "美剧": ("US TV SERIES", "#5B8DEF"),
    "欧美剧": ("WESTERN SERIES", "#5B8DEF"),
    "英剧": ("BRITISH SERIES", "#6C8EAD"),
    "日剧": ("J-DRAMA", "#E08E79"),
    "韩剧": ("K-DRAMA", "#D9789F"),
    "日韩剧": ("J & K DRAMAS", "#D9789F"),
    "泰剧": ("THAI DRAMAS", "#4DB6AC"),
    "短剧": ("SHORT DRAMAS", "#F59E0B"),
    "微短剧": ("SHORT DRAMAS", "#F59E0B"),
    "动漫": ("ANIME", "#E57A9E"),
    "动画": ("ANIMATION", "#E57A9E"),
    "番剧": ("ANIME SERIES", "#E57A9E"),
    "新番": ("SEASONAL ANIME", "#EC6B9A"),
    "日漫": ("JAPANESE ANIME", "#E57A9E"),
    "国漫": ("DONGHUA", "#E08B55"),
    "里番": ("ANIME VAULT", "#9B6B9E"),
    "纪录片": ("DOCUMENTARIES", "#6FA8DC"),
    "记录片": ("DOCUMENTARIES", "#6FA8DC"),
    "探索纪录": ("DISCOVERY", "#6FA8DC"),
    "综艺": ("VARIETY SHOWS", "#F28C52"),
    "真人秀": ("REALITY TV", "#F28C52"),
    "儿童": ("KIDS & FAMILY", "#66B3BA"),
    "少儿": ("KIDS & FAMILY", "#66B3BA"),
    "亲子": ("FAMILY", "#66B3BA"),
    "演唱会": ("CONCERTS & LIVE", "#9B7EDE"),
    "音乐": ("MUSIC", "#8E7CC3"),
    "mv": ("MUSIC VIDEOS", "#8E7CC3"),
    "体育": ("SPORTS", "#38BDF8"),
    "有声书": ("AUDIOBOOKS", "#A68A64"),
    "学习": ("LEARNING", "#5FA8D3"),
    "课程": ("COURSES", "#5FA8D3"),
    "合集": ("COLLECTIONS", "#B5845C"),
    "系列": ("COLLECTIONS", "#B5845C"),
    "播放列表": ("PLAYLISTS", "#58DDA3"),
    "电视直播": ("LIVE TV", "#EF6C57"),
    "家庭视频": ("HOME VIDEOS", "#81B29A"),
    "家庭相册": ("FAMILY ALBUM", "#81B29A"),
    "照片": ("PHOTOS", "#81B29A"),
    "相册": ("PHOTOS", "#81B29A"),
    "个人视频": ("HOME VIDEOS", "#81B29A"),
    "混合内容": ("MIXED MEDIA", "#81B29A"),
}

BUILTIN_LIBRARY_KEYWORD_RULES: List[Tuple[Tuple[str, ...], str, str]] = [
    (("4k", "remux", "uhd", "蓝光", "原盘", "杜比", "hdr"), "4K ULTRA HD", "#E0A951"),
    (("短剧", "微短剧", "爽剧"), "SHORT DRAMAS", "#F59E0B"),
    (("动画电影", "剧场版"), "ANIMATED FILMS", "#E57A9E"),
    (("国漫", "国产动画", "国产动漫"), "DONGHUA", "#E08B55"),
    (("动漫", "动画", "番剧", "新番", "日漫", "二次元", "anime", "cartoon"), "ANIME", "#E57A9E"),
    (("纪录", "记录", "自然", "bbc", "探索", "doc"), "DOCUMENTARIES", "#6FA8DC"),
    (("综艺", "真人秀", "脱口秀", "晚会", "variety"), "VARIETY SHOWS", "#F28C52"),
    (("儿童", "少儿", "亲子", "幼教", "早教", "kids"), "KIDS & FAMILY", "#66B3BA"),
    (("演唱", "现场", "concert", "live"), "CONCERTS & LIVE", "#9B7EDE"),
    (("音乐", "无损", "flac", "mv", "music"), "MUSIC", "#8E7CC3"),
    (("体育", "赛事", "足球", "篮球", "f1", "sport"), "SPORTS", "#38BDF8"),
    (("华语电影", "国产电影", "港片", "中影"), "CHINESE CINEMA", "#C4635C"),
    (("外语电影", "欧美电影", "好莱坞"), "WORLD CINEMA", "#5C8EC4"),
    (("国产剧", "华语剧", "陆剧", "古装"), "CHINESE DRAMAS", "#D97757"),
    (("美剧", "欧美剧", "英剧"), "WESTERN SERIES", "#5B8DEF"),
    (("日韩剧", "韩剧", "日剧"), "J & K DRAMAS", "#D9789F"),
    (("泰剧", "东南亚剧"), "ASIAN DRAMAS", "#4DB6AC"),
    (("悬疑", "惊悚", "恐怖", "犯罪"), "THRILLER & MYSTERY", "#C45B5B"),
    (("科幻", "太空", "sci-fi"), "SCI-FI", "#60A5FA"),
    (("家庭视频", "相册", "照片", "摄影", "vlog", "homevideo", "photo"), "HOME VIDEOS", "#81B29A"),
    (("电影", "影院", "大片", "movie", "film", "cinema"), "MOVIES", "#D4A359"),
    (("剧集", "电视", "连续剧", "series", "drama", "tv"), "TV SHOWS", "#58DDA3"),
    (("合集", "系列", "专题", "collection", "boxset"), "COLLECTIONS", "#B5845C"),
    (("直播", "iptv", "livetv"), "LIVE TV", "#EF6C57"),
]

_COLLECTION_TYPE_FALLBACKS: Dict[str, Tuple[str, str]] = {
    "movies": ("MOVIES", "#D4A359"),
    "tvshows": ("TV SHOWS", "#58DDA3"),
    "music": ("MUSIC", "#8E7CC3"),
    "musicvideos": ("MUSIC VIDEOS", "#8E7CC3"),
    "boxsets": ("COLLECTIONS", "#B5845C"),
    "playlists": ("PLAYLISTS", "#58DDA3"),
    "homevideos": ("HOME VIDEOS", "#81B29A"),
    "photos": ("PHOTOS", "#81B29A"),
    "livetv": ("LIVE TV", "#EF6C57"),
}


def resolve_library_item_types(
    collection_type: Optional[str], *, sort_by: str = "Random", for_search: bool = False
) -> str:
    """按媒体库 CollectionType 决定 Emby / Jellyfin 条目查询类型白名单。"""
    ctype = str(collection_type or "").strip().lower()
    if ctype == "music":
        return "MusicAlbum,Audio"
    if ctype == "homevideos":
        return "Video,Photo"
    if ctype == "photos":
        return "Photo,Video"
    if ctype == MUSIC_VIDEOS_TYPE:
        return "MusicVideo,Video"
    if for_search:
        if ctype == "boxsets":
            return "Movie,Series,BoxSet"
        if ctype == "playlists":
            return "Movie,Series,Video,Photo,MusicAlbum,Audio"
        if ctype in MIXED_COLLECTION_TYPES:
            return "Movie,Series,Video,Photo"
        return "Movie,Series"
    if sort_by == "DateCreated":
        return "Movie,Episode"
    return "Movie,Series"


def collection_type_label(collection_type: Optional[str]) -> str:
    """将 Emby/Jellyfin CollectionType 转为可读中文标签（带原始标识）。"""
    ctype = str(collection_type or "").strip().lower()
    if not ctype:
        return "混合/未分类"
    zh = COLLECTION_TYPE_LABELS.get(ctype)
    return f"{zh}（{ctype}）" if zh else ctype


def resolve_builtin_library_profile(library_name: str, collection_type: str = "") -> Tuple[str, str, str]:
    """根据媒体库名称与类型匹配内置「开箱即用」主标、英文副标与专属点缀色。"""
    raw = str(library_name or "").strip()
    lowered = raw.lower()
    compact = re.sub(r"[\s\-_/·•]+", "", lowered)
    if compact in BUILTIN_LIBRARY_PROFILES:
        sub, color = BUILTIN_LIBRARY_PROFILES[compact]
        return raw, sub, color
    if lowered in BUILTIN_LIBRARY_PROFILES:
        sub, color = BUILTIN_LIBRARY_PROFILES[lowered]
        return raw, sub, color
    for keywords, sub, color in BUILTIN_LIBRARY_KEYWORD_RULES:
        if any(kw in lowered or kw in compact for kw in keywords):
            return raw, sub, color
    ctype = str(collection_type or "").strip().lower()
    if ctype in _COLLECTION_TYPE_FALLBACKS:
        sub, color = _COLLECTION_TYPE_FALLBACKS[ctype]
        return raw, sub, color
    if raw and raw.isascii():
        return raw, raw.upper(), "#58DDA3"
    return raw, "MEDIA LIBRARY", "#58DDA3"


def title_config_from_libraries(
    libraries: List[Dict[str, str]],
    existing: str = "",
) -> str:
    """在已有标题配置后补齐尚未配置的媒体库模板（自动带入内置英文副标与配色）。"""
    existing_text = (existing or "").rstrip()
    configured_map, _ = parse_title_config(existing_text)
    configured = set(configured_map)
    blocks = [existing_text] if existing_text else []
    seen = set()
    for library in libraries:
        name = library.get("library") or library.get("name") or ""
        if not name or name in configured or name in seen:
            continue
        seen.add(name)
        quoted_name = json.dumps(name, ensure_ascii=False)
        _, subtitle, color = resolve_builtin_library_profile(name, str(library.get("type") or ""))
        blocks.append(
            f"{quoted_name}:\n"
            f"  - {quoted_name}\n"
            f"  - {json.dumps(subtitle, ensure_ascii=False)}\n"
            f"  - {json.dumps(color, ensure_ascii=False)}"
        )
    return "\n".join(blocks) + "\n" if blocks else ""

def get_server_libraries(service: Any) -> List[Dict[str, Any]]:
    """查询指定媒体服务器的全部虚拟媒体库（含极影视与直播台视图兜底）。"""
    if not service:
        return []
    adapter = get_server_adapter(service)
    libraries: List[Dict[str, Any]] = []
    try:
        res = service.instance.get_data(url=adapter.virtual_folders_url())
        if res:
            libraries = adapter.parse_virtual_folders(res.json())
    except Exception as err:
        logger.error(f"获取媒体库列表失败：{err}")
    return [*libraries, *_get_view_libraries(service, libraries, live_tv_only=bool(libraries))]


def _get_view_libraries(service: Any, libraries: List[Dict[str, Any]], live_tv_only: bool = True) -> List[Dict[str, Any]]:
    try:
        res = service.instance.get_data(url=f"{api_root(service)}Users/[USER]/Views?api_key=[APIKEY]")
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
        logger.debug(f"获取媒体库视图失败：{err}")
        return []


def get_all_libraries(server: str, service: Any) -> List[Dict[str, str]]:
    """把媒体服务器返回的库对象格式化为统一视图列表。"""
    try:
        adapter = get_server_adapter(service)
        lib_items: List[Dict[str, str]] = []
        for library in get_server_libraries(service):
            library_id = adapter.library_id(library)
            if library.get("Name") and library_id:
                lib_items.append({
                    "name": f"{server}: {library['Name']}",
                    "value": f"{server}-{library_id}",
                    "server": server,
                    "library": library["Name"],
                    "type": library.get("CollectionType") or "",
                })
        return lib_items
    except Exception as err:
        logger.error(f"获取所有媒体库失败：{err}")
        return []


def _item_primary_aspect(item: Dict[str, Any]) -> Optional[float]:
    """从条目元数据估算 Primary 图的宽高比（优先 PrimaryImageAspectRatio，其次 Width/Height）。"""
    ratio = item.get("PrimaryImageAspectRatio")
    try:
        val = float(ratio) if ratio is not None else 0.0
        if val > 0:
            return val
    except (TypeError, ValueError):
        pass
    try:
        width = float(item.get("Width") or 0)
        height = float(item.get("Height") or 0)
        if width > 0 and height > 0:
            return width / height
    except (TypeError, ValueError):
        pass
    return None


def image_sets(item: Dict[str, Any]) -> Tuple[List[Tuple[Any, str, Any]], List[Tuple[Any, str, Any]]]:
    """提取媒体条目可用的 (竖版海报候选, 横版剧照候选)。"""
    item_type = item.get("Type")
    parent_tags = item.get("ParentBackdropImageTags") or []
    own_backdrops = item.get("BackdropImageTags") or []
    image_tags = item.get("ImageTags") or {}

    own_primary = (item.get("Id"), "Primary", image_tags.get("Primary"))
    series_primary = (item.get("SeriesId"), "Primary", item.get("SeriesPrimaryImageTag"))
    wide = [
        *[(item.get("Id"), f"Backdrop/{idx}", tag) for idx, tag in enumerate(own_backdrops[:4])],
        *[(item.get("ParentBackdropItemId"), f"Backdrop/{idx}", tag) for idx, tag in enumerate(parent_tags[:2])],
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
        tall = [series_primary]
        wide.append(own_primary)
    elif item_type in ("Video", "Photo", "MusicVideo"):
        # 家庭视频与照片通常只有 Primary 图；按实际宽高比归入竖版或横版候选，避免横版素材被误按竖版海报扣分
        aspect = _item_primary_aspect(item)
        if aspect is not None and aspect < POSTER_ASPECT:
            tall = [own_primary]
        elif aspect is not None or item_type in ("Video", "MusicVideo"):
            tall = []
            wide.append(own_primary)
        else:
            tall = [own_primary]
    else:
        tall = [own_primary]

    def usable(candidates):
        return [candidate for candidate in candidates if candidate[0] and candidate[2]]

    return usable(tall), usable(wide)


def image_path(candidate: Tuple[Any, str, Any], sized: bool = False) -> str:
    item_id, img_kind, tag = candidate
    url = f"Items/{item_id}/Images/{img_kind}?tag={tag}&api_key=[APIKEY]"
    if sized:
        url += f"&maxWidth={MATERIAL_MAX_SIZE}&maxHeight={MATERIAL_MAX_SIZE}"
    return url


def build_content_key(item: Dict[str, Any]) -> Optional[str]:
    item_type = item.get("Type")
    if item_type == "Episode":
        if item.get("SeriesId"):
            return f"series:{item.get('SeriesId')}"
        if item.get("ParentBackdropItemId"):
            return f"parent:{item.get('ParentBackdropItemId')}"
    if item_type in ("MusicAlbum", "Audio"):
        if item.get("AlbumId"):
            return f"album:{item.get('AlbumId')}"
        if item.get("ParentBackdropItemId"):
            return f"parent:{item.get('ParentBackdropItemId')}"
    if item_type == "Series" and item.get("Id"):
        return f"series:{item.get('Id')}"
    if item.get("Id"):
        return f"item:{item.get('Id')}"
    return None


def build_image_key(image_url: str) -> Optional[str]:
    if not image_url:
        return None
    try:
        normalized = re.sub(r"([?&])api_key=[^&]*", "", image_url).rstrip("?&")
        tag_match = re.search(r"[?&]tag=([^&]+)", image_url)
        tag = tag_match.group(1) if tag_match else ""
        parsed = urlparse(normalized)
        path = parsed.path if parsed.path else normalized
        return f"img:{path}|tag:{tag}"
    except Exception:
        return f"img:{image_url}"


def clear_numbered_images(directory: Path) -> None:
    """清理上一轮编号素材文件（N.jpg / N.alt.jpg）。"""
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.is_file() and NUMBERED_IMAGE_PATTERN.match(entry.name):
            entry.unlink(missing_ok=True)


def set_library_image(service: Any, library: Dict[str, Any], image_base64: str, extension: str) -> Tuple[Optional[int], str]:
    """向媒体服务器上传媒体库主封面，返回 (HTTP状态码, 失败原因)。"""
    try:
        adapter = get_server_adapter(service)
        library_id = adapter.library_id(library)
        url = f"{adapter.api_root()}Items/{library_id}/Images/Primary?api_key=[APIKEY]"
        content_type = adapter.upload_content_type(extension)
        res = service.instance.post_data(url=url, data=image_base64, headers={"Content-Type": content_type})
        status = res.status_code if res is not None else None
        if status not in (200, 204):
            reason = {
                None: "封面上传未收到响应，请检查连接或超时",
                401: "封面上传认证失败（401）",
                403: "当前账号无权上传封面（403）",
            }.get(status, f"媒体服务器拒绝了封面上传（{status}）")
            return status, reason
        return status, ""
    except Exception as error:
        logger.error(f"设置「{library.get('Name')}」封面失败：{error}")
        return None, f"上传封面时出错：{error}"


class CandidateSelector:
    """
    单次媒体库生成上下文内的候选抓取、有界并发打分与并发素材下载器。
    """

    def __init__(
        self,
        *,
        service: Any,
        library: Dict[str, Any],
        style_index: int,
        preview_mode: bool,
        use_primary: Any,
        sort_by: str,
        monitor_sort: str,
        stop_event: threading.Event,
        assessment_cache: Any = None,
    ) -> None:
        self.service = service
        self.library = library
        self.style_index = style_index
        self.preview_mode = preview_mode
        self.use_primary = use_primary
        self.sort_by = sort_by or "Random"
        self.monitor_sort = monitor_sort or ""
        self.stop_event = stop_event
        self.assessment_cache = assessment_cache
        self.seen_keys: set[str] = set()
        self.anime_library = bool(ANIME_LIBRARY.search(str(library.get("Name") or "")))
        self.last_error: str = ""
        self._sizes_lock = threading.Lock()
        self._image_sizes: Dict[Any, Dict[Tuple[str, int], Tuple[int, int]]] = {}

    def prefer_primary(self) -> bool:
        if self.use_primary in (None, "", "auto"):
            return style_info(self.style_index).poster
        return bool(self.use_primary)

    def image_candidates(self, item: Dict[str, Any]) -> List[Tuple[Any, str, Any]]:
        tall, wide = image_sets(item)
        return [*tall, *wide] if self.prefer_primary() else [*wide, *tall]

    def get_item_id(self, item: Dict[str, Any]) -> Any:
        candidates = self.image_candidates(item)
        return candidates[0][0] if candidates else None

    def get_image_url(self, item: Dict[str, Any]) -> Optional[str]:
        candidates = self.image_candidates(item)
        return image_path(candidates[0]) if candidates else None

    def material_urls(self, item: Dict[str, Any]) -> List[str]:
        tall, wide = image_sets(item)
        best_wide = item.get("_mcg_wide")
        if best_wide and wide:
            wide = [best_wide] + [cand for cand in wide if cand != best_wide]
        if item.get("_mcg_use") == "tall" and tall:
            wide = []
        if self.use_primary in (None, "", "auto"):
            first, second = (tall, wide) if self.prefer_primary() else (wide, tall)
            ordered = [*first[:1], *second[:1], *first[1:], *second[1:]]
        elif self.use_primary:
            ordered = tall or wide
        else:
            ordered = wide or tall
        return [api_root(self.service) + image_path(candidate, sized=True) for candidate in ordered]

    def get_items_batch(
        self,
        parent_id: Any,
        offset: int = 0,
        limit: int = 20,
        include_types: Optional[str] = None,
        exact_types: bool = False,
    ) -> List[Dict[str, Any]]:
        try:
            if not self.service:
                return []
            sort_by = self.sort_by
            if not include_types:
                include_types = "Movie,Series"
            if self.monitor_sort:
                sort_by = "DateCreated"
                if not exact_types and include_types in ("Movie,Series", "Movie,Episode"):
                    include_types = "Movie,Episode"
            url = (
                f"{api_root(self.service)}Items/?api_key=[APIKEY]"
                f"&ParentId={parent_id}&SortBy={sort_by}&Limit={limit}"
                f"&StartIndex={offset}&IncludeItemTypes={include_types}"
                f"&Recursive=True&SortOrder=Descending&Fields=Genres,ProductionYear,Width,Height"
            )
            res = self.service.instance.get_data(url=url)
            if res is None:
                self.last_error = "媒体服务器无响应或连接超时"
                return []
            status = getattr(res, "status_code", 200)
            if status is not None and status >= 400:
                self.last_error = f"媒体服务器返回 HTTP {status}"
                return []
            return res.json().get("Items", [])
        except Exception as err:
            self.last_error = str(err)
            logger.error(f"获取媒体项失败：{err}")
            return []

    def probe_library_content(self, parent_id: Any, limit: int = 20) -> Tuple[int, List[str], str]:
        """当按白名单类型查不到条目时，探测媒体库内实际存在的非目录条目类型以区分空库与类型不支持。"""
        try:
            if not self.service:
                return 0, [], "媒体服务器未连接"
            url = (
                f"{api_root(self.service)}Items/?api_key=[APIKEY]"
                f"&ParentId={parent_id}&Recursive=True&IsFolder=false&Limit={limit}"
            )
            res = self.service.instance.get_data(url=url)
            if res is None:
                return 0, [], "媒体服务器无响应或连接超时"
            status = getattr(res, "status_code", 200)
            if status is not None and status >= 400:
                return 0, [], f"媒体服务器返回 HTTP {status}"
            raw_items = res.json().get("Items", [])
            found_types = sorted({str(item.get("Type") or "").strip() for item in raw_items if item.get("Type")})
            return len(raw_items), found_types, ""
        except Exception as err:
            return 0, [], str(err)

    def filter_valid_items(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        valid_items = []
        for item in items:
            img_url = self.get_image_url(item)
            if not img_url:
                continue
            content_key = build_content_key(item)
            image_key = build_image_key(img_url)
            if not content_key and not image_key:
                continue
            if (content_key and content_key in self.seen_keys) or (image_key and image_key in self.seen_keys):
                continue
            valid_items.append(item)
            if content_key:
                self.seen_keys.add(content_key)
            if image_key:
                self.seen_keys.add(image_key)
        return valid_items

    def _is_animation(self, item: Dict[str, Any]) -> bool:
        if self.anime_library:
            return True
        genres = [str(genre).lower() for genre in (item.get("Genres") or [])]
        return any(word in genre for genre in genres for word in ANIME_GENRES)

    def _native_size(self, candidate: Tuple[Any, str, Any]) -> Optional[Tuple[int, int]]:
        item_id, img_kind = candidate[0], str(candidate[1])
        with self._sizes_lock:
            cached = self._image_sizes.get(item_id)
        if cached is None:
            loaded: Dict[Tuple[str, int], Tuple[int, int]] = {}
            try:
                response = self.service.instance.get_data(
                    url=f"{api_root(self.service)}Items/{item_id}/Images?api_key=[APIKEY]"
                )
                if response is not None and response.status_code == 200:
                    for info in response.json() or []:
                        width, height = int(info.get("Width") or 0), int(info.get("Height") or 0)
                        if width and height:
                            loaded[(str(info.get("ImageType")), int(info.get("ImageIndex") or 0))] = (width, height)
            except Exception as error:
                logger.debug(f"读取原图尺寸失败，只看小图：{error}")
            with self._sizes_lock:
                self._image_sizes.setdefault(item_id, loaded)
                cached = self._image_sizes[item_id]
        kind, _sep, idx = img_kind.partition("/")
        return cached.get((kind, int(idx) if idx.isdigit() else 0))

    def _assess_candidate(self, candidate: Tuple[Any, str, Any], style_index: Optional[int]):
        if not candidate or self.stop_event.is_set():
            return None
        cache_key = (
            f"{getattr(self.service, 'name', '')}:{candidate[0]}:{candidate[1]}:{candidate[2]}"
            f":{style_index}:{QUALITY_ALGO_VERSION}"
        )
        if self.assessment_cache is not None:
            cached = self.assessment_cache.get(cache_key)
            if cached is not None:
                return cached
        url = (
            f"{api_root(self.service)}Items/{candidate[0]}/Images/{candidate[1]}"
            f"?tag={candidate[2]}&api_key=[APIKEY]&maxWidth={SELECTION_PREVIEW_SIZE}&maxHeight={SELECTION_PREVIEW_SIZE}"
        )
        try:
            response = self.service.instance.get_data(url=url)
            if response is not None and response.status_code == 200 and response.content:
                native = self._native_size(candidate)
                with Image.open(BytesIO(response.content)) as opened:
                    result = assess(
                        ImageOps.exif_transpose(opened).convert("RGB"),
                        key=url,
                        requested=SELECTION_PREVIEW_SIZE,
                        native=native,
                        style_index=style_index,
                    )
                    if result is not None and self.assessment_cache is not None:
                        self.assessment_cache.set(cache_key, result, ttl=86400)
                    return result
        except Exception as error:
            logger.debug(f"选图评分失败，按合格处理：{error}")
        return None

    def _assess_item(self, item: Dict[str, Any], wants_poster: bool, style_index: Optional[int]):
        if self.stop_event.is_set():
            return None
        item.pop("_mcg_use", None)
        item.pop("_mcg_wide", None)
        tall, wide = image_sets(item)
        if not tall and not wide:
            return None
        if self.use_primary not in (None, "", "auto"):
            chosen_list = (tall or wide) if self.use_primary else (wide or tall)
            return self._assess_candidate(chosen_list[0], style_index)
        if wants_poster and not self.preview_mode:
            poster_res = self._assess_candidate((tall or wide)[0], style_index)
            # 09 百叶与 10 对开除了前景完整海报外，还会调用同一条目的横版背景图作为百叶/右侧色块光影纹理；
            # 若条目同时具备优质干净横图，顺带挑出最佳横图作 .alt.jpg 并给予轻微协同加分。
            if poster_res is not None and style_index in (9, 10) and tall and wide:
                best_bg = wide[0]
                best_bg_score = -99.0
                for alt_bg in wide[:2]:
                    if self.stop_event.is_set():
                        break
                    bg_res = self._assess_candidate(alt_bg, None)
                    if bg_res is not None and bg_res.score > best_bg_score:
                        best_bg_score = bg_res.score
                        best_bg = alt_bg
                if best_bg != wide[0]:
                    item["_mcg_wide"] = best_bg
                if best_bg_score >= 0.0:
                    bonus = 0.16 if style_index == 9 else 0.14
                    return dc_replace(poster_res, score=poster_res.score + bonus)
            return poster_res

        good_wide = GOOD_WIDE_SCORE_ANIME if self._is_animation(item) else GOOD_WIDE_SCORE
        best_wide_cand = wide[0] if wide else None
        wide_result = self._assess_candidate(wide[0], style_index) if wide else None
        if style_index == 16:
            ef0 = wide_result.eye_fit if wide_result is not None else None
            already_great = bool(
                ef0 is not None
                and ef0.has_face
                and (not ef0.head_clipped)
                and ef0.head_vis >= 0.90
                and wide_result.score >= 1.80
            )
            max_probe = 4
        else:
            already_great = bool(wide_result is not None and wide_result.score >= good_wide + 0.65)
            max_probe = 3

        if len(wide) > 1 and wide_result is not None and not already_great:
            for alt_cand in wide[1:max_probe]:
                if self.stop_event.is_set():
                    break
                alt_res = self._assess_candidate(alt_cand, style_index)
                if alt_res is not None and alt_res.score > wide_result.score + 0.08:
                    wide_result = alt_res
                    best_wide_cand = alt_cand
                    if (
                        style_index == 16
                        and alt_res.eye_fit
                        and alt_res.eye_fit.has_face
                        and (not alt_res.eye_fit.head_clipped)
                        and alt_res.eye_fit.head_vis >= 0.90
                        and alt_res.score >= 1.90
                    ):
                        break
        if best_wide_cand and wide and best_wide_cand != wide[0]:
            item["_mcg_wide"] = best_wide_cand

        if wide and (wide_result is None or wide_result.score >= good_wide):
            return wide_result
        if not tall:
            return wide_result
        tall_result = self._assess_candidate(tall[0], style_index)
        if tall_result is None:
            return wide_result

        def poster_only(score, reasons):
            if wide:
                item["_mcg_use"] = "tall"
            return dc_replace(tall_result, score=score, reasons=reasons)

        tall_label = "主图" if item.get("Type") in ("Video", "Photo", "MusicVideo") else "海报"
        poster_reasons = [f"{tall_label}{tall_result.describe()}"] if tall_result.reasons else []
        if wide_result is None:
            if not tall_result.poster:
                return tall_result
            return poster_only(min(tall_result.score - POSTER_BONUS, 0.0) - 0.1, poster_reasons)
        wide_note = [f"背景图{wide_result.describe() if wide_result.reasons else '平平'}"]
        if tall_result.score >= GOOD_WIDE_SCORE:
            return poster_only(min(tall_result.score - POSTER_BONUS, 0.0) - 0.1, poster_reasons + wide_note)
        if wide_result.score >= ACCEPT_SCORE and wide_result.score >= tall_result.score - POSTER_BONUS:
            return dc_replace(wide_result, score=min(wide_result.score, -0.3), reasons=wide_note + poster_reasons)
        return poster_only(tall_result.score - POSTER_BONUS - 0.3, poster_reasons + wide_note)

    def choose_items(self, items: List[Dict[str, Any]], required: int, keep_order: bool) -> List[Dict[str, Any]]:
        """有界并发评估全部候选条目的画质与构图协同分，并通过 MMR 防撞色重排择优。"""
        info = style_info(self.style_index)
        s_idx = None if self.preview_mode else info.index
        minimum = max(entry.slots for entry in STYLE_CATALOG) if self.preview_mode else info.slots

        if len(items) <= 2:
            assessed = [
                (item, self._assess_item(item, info.poster, s_idx))
                for item in items
                if not self.stop_event.is_set()
            ]
        else:
            workers = min(CONCURRENT_WORKERS, len(items))
            results: List[Any] = [None] * len(items)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-assess") as pool:
                futures = [
                    (idx, pool.submit(self._assess_item, item, info.poster, s_idx))
                    for idx, item in enumerate(items)
                ]
                for idx, future in futures:
                    if self.stop_event.is_set():
                        future.cancel()
                        continue
                    try:
                        results[idx] = future.result()
                    except Exception as error:
                        logger.debug(f"并发候选评估异常：{error}")
            assessed = [(items[i], results[i]) for i in range(len(items)) if not self.stop_event.is_set()]

        if len(assessed) <= 1:
            return [item for item, _ in assessed] or items

        chosen, skipped = rank(assessed, required, keep_order=keep_order, minimum=minimum, style_index=s_idx)
        swapped = sum(1 for item, _ in chosen if item.get("_mcg_use") == "tall")
        alt_bd = sum(1 for item, _ in chosen if item.get("_mcg_wide"))
        notes = []
        if swapped:
            notes.append(f"{swapped} 个背景图不够好、改用海报")
        if alt_bd:
            notes.append(f"{alt_bd} 个启用了更佳的备选剧照")
        note = f"，其中{'，'.join(notes)}" if notes else ""
        dropped = [(item, res) for item, res in skipped if res is not None and res.score < ACCEPT_SCORE]
        if dropped:
            details = "；".join(
                f"{item.get('Name') or item.get('Id')}（{res.describe()}）" for item, res in dropped[:8]
            )
            logger.info(
                f"媒体库 {self.library['Name']}（风格 {info.index}·{info.name}）："
                f"从 {len(assessed)} 个候选里选了 {len(chosen)} 个{note}，没用的：{details}"
            )
        else:
            logger.info(
                f"媒体库 {self.library['Name']}（风格 {info.index}·{info.name}）："
                f"从 {len(assessed)} 个候选里选了 {len(chosen)} 个{note}"
            )
        return [item for item, _ in chosen]

    def download_image(
        self,
        imageurl: str,
        work_dir: Path,
        count: Optional[int] = None,
        retries: int = 3,
        delay: int = 1,
        alt: bool = False,
    ) -> Optional[str]:
        """下载单张素材并经 PIL verify 校验后原子落盘。"""
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            suffix = ALT_SUFFIX if alt else ""
            filename = f"{count}{suffix}.jpg" if count is not None else f"img_{int(time.time())}.jpg"
            filepath = work_dir / filename
            temp_path = work_dir / f"{filename}.{threading.get_ident()}.part"

            for attempt in range(1, retries + 1):
                if self.stop_event.is_set():
                    return None
                if "[HOST]" in imageurl:
                    if not self.service:
                        return None
                    response = self.service.instance.get_data(url=imageurl)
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
                    logger.warning(f"第 {attempt} 次尝试下载失败：{loggable_url(imageurl)}")
                    time.sleep(delay)
            logger.warning(f"图片下载失败（尝试 {retries} 次）：{loggable_url(imageurl)}")
            return None
        except Exception as err:
            logger.error(f"下载图片异常：{err}")
            return None

    def download_materials(self, items: List[Dict[str, Any]], work_dir: Path) -> Tuple[int, List[Any]]:
        """有界并发下载已选定条目的首选图及备选比例图，严格保留原排序编号。"""
        clear_numbered_images(work_dir)
        prepared = [(idx, item, self.material_urls(item)) for idx, item in enumerate(items)]
        prepared = [(idx, item, urls) for idx, item, urls in prepared if urls]
        if not prepared:
            return 0, []

        def fetch_one(slot: int, item: Dict[str, Any], urls: List[str]) -> Optional[Tuple[int, Any]]:
            if self.stop_event.is_set():
                return None
            first = next(
                (i for i, url in enumerate(urls) if self.download_image(url, work_dir, count=slot)),
                None,
            )
            if first is None:
                return None
            for url in urls[first + 1 :]:
                if self.stop_event.is_set():
                    break
                if self.download_image(url, work_dir, count=slot, alt=True, retries=1):
                    break
            return slot, self.get_item_id(item)

        if len(prepared) <= 2:
            raw_results = [fetch_one(pos + 1, item, urls) for pos, (_i, item, urls) in enumerate(prepared)]
        else:
            workers = min(CONCURRENT_WORKERS, len(prepared))
            raw_results = [None] * len(prepared)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-fetch") as pool:
                futures = [
                    (pos, pool.submit(fetch_one, pos + 1, item, urls))
                    for pos, (_i, item, urls) in enumerate(prepared)
                ]
                for pos, future in futures:
                    if self.stop_event.is_set():
                        future.cancel()
                        continue
                    try:
                        raw_results[pos] = future.result()
                    except Exception as error:
                        logger.debug(f"并发下载素材异常：{error}")

        # 若中间槽位失败，重新连续编号，确保下游 load_pictures 读取顺畅
        succeeded = [res for res in raw_results if res is not None]
        if len(succeeded) < len(prepared):
            for new_num, (old_num, _item_id) in enumerate(succeeded, start=1):
                if new_num == old_num:
                    continue
                for suffix in ("", ALT_SUFFIX):
                    src = work_dir / f"{old_num}{suffix}.jpg"
                    dst = work_dir / f"{new_num}{suffix}.jpg"
                    if src.is_file():
                        src.replace(dst)
        used_ids = [item_id for _slot, item_id in succeeded if item_id]
        return len(succeeded), used_ids


# ------------------------------------------------------------------
# 选片锁图 / 排除剧照：媒体库条目检索、按 ID 精确拉取与缩略图代理
# ------------------------------------------------------------------


def search_library_items(
    service: Any,
    library: Dict[str, Any],
    *,
    query: str = "",
    limit: int = 24,
) -> List[Dict[str, Any]]:
    """检索指定媒体库内的影视条目，供前端「选片锁图 / 排除」选择器与智能助手调用。"""
    if not service or not library:
        return []
    adapter = get_server_adapter(service)
    lib_id = adapter.library_id(library)
    if not lib_id:
        return []
    lib_type = str(library.get("CollectionType") or "").lower()
    if lib_type == LIVE_TV_TYPE or lib_type in UNSUPPORTED_COLLECTION_TYPES:
        return []
    include_types = resolve_library_item_types(lib_type, for_search=True)

    safe_limit = max(1, min(48, int(limit or 24)))
    params = [
        f"ParentId={lib_id}",
        "Recursive=true",
        f"IncludeItemTypes={include_types}",
        f"Limit={safe_limit}",
        "Fields=ProductionYear,BackdropImageTags,ImageTags",
        "EnableImages=true",
        "api_key=[APIKEY]",
    ]
    clean_query = str(query or "").strip()
    if clean_query:
        from urllib.parse import quote as _url_quote
        params.append(f"SearchTerm={_url_quote(clean_query)}")
        params.append("SortBy=SortName")
        params.append("SortOrder=Ascending")
    else:
        params.append("SortBy=DateCreated")
        params.append("SortOrder=Descending")

    url = f"{adapter.api_root()}Items/?{'&'.join(params)}"
    try:
        res = service.instance.get_data(url=url)
        raw_items = res.json().get("Items", []) if res else []
    except Exception as error:
        logger.warning(f"检索媒体库条目失败 ({library.get('Name')}): {error}")
        return []

    results: List[Dict[str, Any]] = []
    seen_ids = set()
    for item in raw_items:
        item_id = str(item.get("Id") or "").strip()
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        has_backdrop = bool(item.get("BackdropImageTags") or item.get("ParentBackdropImageTags"))
        has_poster = bool((item.get("ImageTags") or {}).get("Primary"))
        if not has_backdrop and not has_poster:
            continue
        year_val = item.get("ProductionYear")
        results.append({
            "id": item_id,
            "name": str(item.get("Name") or item_id).strip(),
            "year": str(year_val) if year_val else "",
            "type": str(item.get("Type") or ""),
            "has_backdrop": has_backdrop,
            "has_poster": has_poster,
        })
    return results


def fetch_items_by_ids(service: Any, item_ids: List[str]) -> List[Dict[str, Any]]:
    """按钉选顺序从媒体服务器精确拉取指定条目的完整图片元数据。"""
    cleaned = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
    if not service or not cleaned:
        return []
    adapter = get_server_adapter(service)
    ids_param = ",".join(dict.fromkeys(cleaned))
    url = (
        f"{adapter.api_root()}Items/"
        f"?Ids={ids_param}"
        f"&Fields=Overview,Genres,ProductionYear,SeriesId,BackdropImageTags,ImageTags,ParentBackdropItemId,ParentBackdropImageTags"
        f"&EnableImages=true&api_key=[APIKEY]"
    )
    try:
        res = service.instance.get_data(url=url)
        raw_items = res.json().get("Items", []) if res else []
    except Exception as error:
        logger.warning(f"按 ID 拉取钉选条目失败: {error}")
        return []
    by_id = {str(item.get("Id")): item for item in raw_items if item.get("Id")}
    return [by_id[iid] for iid in cleaned if iid in by_id]


def fetch_item_thumb_bytes(service: Any, item_id: str, max_width: int = 240) -> Optional[Tuple[bytes, str]]:
    """从媒体服务器拉取条目缩略图（优先 Backdrop 其次 Primary），供前端选片弹窗展示。"""
    if not service or not item_id:
        return None
    adapter = get_server_adapter(service)
    safe_id = re.sub(r"[^A-Za-z0-9_\-]", "", str(item_id))
    if not safe_id:
        return None
    for img_type in ("Backdrop", "Primary"):
        url = (
            f"{adapter.api_root()}Items/{safe_id}/Images/{img_type}"
            f"?maxWidth={max(120, min(480, int(max_width)))}&quality=82&api_key=[APIKEY]"
        )
        try:
            res = service.instance.get_data(url=url)
            if res and res.status_code == 200 and res.content:
                ctype = res.headers.get("Content-Type") or "image/jpeg"
                return res.content, ctype.split(";")[0].strip()
        except Exception:
            continue
    return None
