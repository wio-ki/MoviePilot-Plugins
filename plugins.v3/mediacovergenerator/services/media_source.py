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
    CROP_BOX_SIDECAR,
    CROP_DETAIL_STYLES,
    GOOD_WIDE_SCORE,
    GOOD_WIDE_SCORE_ANIME,
    POSTER_ASPECT,
    POSTER_BONUS,
    QUALITY_ALGO_VERSION,
    assess,
    assess_base,
    attach_crop_fits,
    generate_crop_proposals,
    rank,
    save_crop_boxes,
    score_for_style,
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
CONCURRENT_WORKERS = 4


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


# 常见中英文媒体库「开箱即用」英文副标题字典（全面覆盖 Emby / Jellyfin / Plex / 极影视 常见分类）
BUILTIN_LIBRARY_PROFILES: Dict[str, str] = {
    # —— 电影 ——
    "电影": "MOVIES",
    "影片": "MOVIES",
    "影库": "MOVIES",
    "热门电影": "MOVIES",
    "最新电影": "MOVIES",
    "精选电影": "MOVIES",
    "我的电影": "MOVIES",
    "全部电影": "MOVIES",
    "未分类电影": "MOVIES",
    "其他电影": "MOVIES",
    "其它电影": "MOVIES",
    "华语电影": "CHINESE CINEMA",
    "国产电影": "CHINESE CINEMA",
    "中文电影": "CHINESE CINEMA",
    "内地电影": "CHINESE CINEMA",
    "大陆电影": "CHINESE CINEMA",
    "华语片": "CHINESE CINEMA",
    "国产片": "CHINESE CINEMA",
    "港台电影": "HK & TW CINEMA",
    "香港电影": "HK CINEMA",
    "港片": "HK CINEMA",
    "港产片": "HK CINEMA",
    "台湾电影": "TW CINEMA",
    "外语电影": "WORLD CINEMA",
    "外国电影": "WORLD CINEMA",
    "海外电影": "WORLD CINEMA",
    "国际电影": "WORLD CINEMA",
    "欧美电影": "WESTERN CINEMA",
    "美国电影": "WESTERN CINEMA",
    "好莱坞": "HOLLYWOOD",
    "好莱坞电影": "HOLLYWOOD",
    "欧洲电影": "EUROPEAN CINEMA",
    "英国电影": "BRITISH CINEMA",
    "法国电影": "FRENCH CINEMA",
    "法语电影": "FRENCH CINEMA",
    "日韩电影": "ASIAN CINEMA",
    "亚洲电影": "ASIAN CINEMA",
    "日本电影": "JAPANESE CINEMA",
    "日影": "JAPANESE CINEMA",
    "韩国电影": "KOREAN CINEMA",
    "韩影": "KOREAN CINEMA",
    "印度电影": "INDIAN CINEMA",
    "宝莱坞": "INDIAN CINEMA",
    "经典电影": "CLASSIC CINEMA",
    "经典老片": "CLASSIC CINEMA",
    "怀旧电影": "CLASSIC CINEMA",
    "豆瓣top250": "TOP 250 CINEMA",
    "imdb250": "TOP 250 CINEMA",
    "高分经典": "CLASSIC CINEMA",
    "高分电影": "TOP RATED",
    "口碑电影": "TOP RATED",
    "获奖电影": "AWARD WINNERS",
    "奥斯卡": "OSCAR WINNERS",
    "院线电影": "NOW PLAYING",
    "院线热映": "NOW PLAYING",
    "院线新片": "NOW PLAYING",
    "新片": "NOW PLAYING",
    "热映电影": "NOW PLAYING",
    "动画电影": "ANIMATED FILMS",
    "动漫电影": "ANIME FILMS",
    "剧场版": "ANIME FILMS",
    "动画剧场版": "ANIMATED FILMS",
    "皮克斯": "PIXAR FILMS",
    "吉卜力": "STUDIO GHIBLI",
    "迪士尼": "DISNEY FILMS",
    "科幻电影": "SCI-FI FILMS",
    "科幻片": "SCI-FI FILMS",
    "动作电影": "ACTION FILMS",
    "动作片": "ACTION FILMS",
    "武侠电影": "MARTIAL ARTS",
    "功夫片": "MARTIAL ARTS",
    "喜剧电影": "COMEDY FILMS",
    "喜剧片": "COMEDY FILMS",
    "悬疑电影": "MYSTERY & THRILLER",
    "悬疑片": "MYSTERY & THRILLER",
    "推理电影": "MYSTERY & THRILLER",
    "犯罪电影": "CRIME FILMS",
    "恐怖电影": "HORROR FILMS",
    "恐怖片": "HORROR FILMS",
    "惊悚电影": "THRILLER FILMS",
    "惊悚片": "THRILLER FILMS",
    "爱情电影": "ROMANCE FILMS",
    "爱情片": "ROMANCE FILMS",
    "浪漫电影": "ROMANCE FILMS",
    "战争电影": "WAR FILMS",
    "战争片": "WAR FILMS",
    "历史电影": "HISTORICAL FILMS",
    "奇幻电影": "FANTASY FILMS",
    "魔幻电影": "FANTASY FILMS",
    "漫威": "MARVEL UNIVERSE",
    "漫威电影": "MARVEL UNIVERSE",
    "漫威宇宙": "MARVEL UNIVERSE",
    "mcu": "MARVEL UNIVERSE",
    "dc": "DC UNIVERSE",
    "dc电影": "DC UNIVERSE",
    "dc宇宙": "DC UNIVERSE",
    "4k": "4K ULTRA HD",
    "4k电影": "4K ULTRA HD",
    "uhd": "4K ULTRA HD",
    "超清电影": "4K ULTRA HD",
    "杜比视界": "DOLBY VISION",
    "hdr电影": "4K HDR CINEMA",
    "高码率": "4K ULTRA HD",
    "4k原盘": "4K REMUX",
    "原盘": "BLU-RAY REMUX",
    "原盘电影": "BLU-RAY REMUX",
    "蓝光原盘": "BLU-RAY REMUX",
    "蓝光电影": "BLU-RAY CINEMA",
    "remux": "BLU-RAY REMUX",
    "bdmv": "BLU-RAY REMUX",
    "iso原盘": "BLU-RAY REMUX",
    "3d电影": "3D CINEMA",
    "3d": "3D CINEMA",
    "短片": "SHORT FILMS",
    "微电影": "SHORT FILMS",
    "movies": "MOVIES",
    "movie": "MOVIES",
    "films": "FILMS",
    "cinema": "CINEMA",
    # —— 剧集 ——
    "电视剧": "TV SHOWS",
    "电视": "TV SHOWS",
    "剧集": "TV SERIES",
    "连续剧": "TV SERIES",
    "热门剧集": "TV SERIES",
    "精选剧集": "TV SERIES",
    "我的剧集": "TV SERIES",
    "全部剧集": "TV SERIES",
    "未分类剧集": "TV SERIES",
    "其他剧集": "TV SERIES",
    "其它剧集": "TV SERIES",
    "4k剧集": "4K TV SERIES",
    "4k电视剧": "4K TV SERIES",
    "国产剧": "CHINESE DRAMAS",
    "国产电视剧": "CHINESE DRAMAS",
    "国产连续剧": "CHINESE DRAMAS",
    "华语剧": "CHINESE DRAMAS",
    "华语电视剧": "CHINESE DRAMAS",
    "陆剧": "CHINESE DRAMAS",
    "大陆剧": "CHINESE DRAMAS",
    "内地剧": "CHINESE DRAMAS",
    "古装剧": "HISTORICAL DRAMAS",
    "武侠剧": "WUXIA DRAMAS",
    "仙侠剧": "XIANXIA DRAMAS",
    "历史剧": "HISTORICAL DRAMAS",
    "港台剧": "HK & TW DRAMAS",
    "港台电视剧": "HK & TW DRAMAS",
    "港剧": "HK DRAMAS",
    "香港剧": "HK DRAMAS",
    "tvb": "TVB DRAMAS",
    "tvb剧": "TVB DRAMAS",
    "粤语剧": "HK DRAMAS",
    "台剧": "TW DRAMAS",
    "台湾剧": "TW DRAMAS",
    "美剧": "US TV SERIES",
    "美国剧": "US TV SERIES",
    "美国电视剧": "US TV SERIES",
    "欧美剧": "WESTERN SERIES",
    "欧美电视剧": "WESTERN SERIES",
    "外语剧": "WORLD SERIES",
    "海外剧": "WORLD SERIES",
    "英剧": "BRITISH SERIES",
    "英国剧": "BRITISH SERIES",
    "bbc剧": "BRITISH SERIES",
    "日剧": "J-DRAMA",
    "日本剧": "J-DRAMA",
    "日本电视剧": "J-DRAMA",
    "韩剧": "K-DRAMA",
    "韩国剧": "K-DRAMA",
    "韩国电视剧": "K-DRAMA",
    "日韩剧": "J & K DRAMAS",
    "亚洲剧": "ASIAN DRAMAS",
    "泰剧": "THAI DRAMAS",
    "泰国剧": "THAI DRAMAS",
    "东南亚剧": "ASIAN DRAMAS",
    "网飞": "NETFLIX ORIGINALS",
    "奈飞": "NETFLIX ORIGINALS",
    "netflix": "NETFLIX ORIGINALS",
    "netflix剧集": "NETFLIX ORIGINALS",
    "hbo": "HBO ORIGINALS",
    "appletv": "APPLE TV+",
    "流媒体剧": "STREAMING SERIES",
    "迷你剧": "LIMITED SERIES",
    "限定剧": "LIMITED SERIES",
    "短剧": "SHORT DRAMAS",
    "微短剧": "SHORT DRAMAS",
    "竖屏短剧": "SHORT DRAMAS",
    "网络短剧": "SHORT DRAMAS",
    "爽剧": "SHORT DRAMAS",
    "tvshows": "TV SHOWS",
    "tvseries": "TV SERIES",
    "series": "TV SERIES",
    "dramas": "DRAMAS",
    "kdrama": "K-DRAMA",
    "jdrama": "J-DRAMA",
    # —— 动漫 / 番剧 ——
    "动漫": "ANIME",
    "二次元": "ANIME",
    "动漫合集": "ANIME",
    "动画": "ANIMATION",
    "动画片": "ANIMATION",
    "欧美动画": "ANIMATION",
    "欧美动漫": "ANIMATION",
    "美漫": "WESTERN ANIMATION",
    "卡通": "CARTOONS",
    "番剧": "ANIME SERIES",
    "追番": "ANIME SERIES",
    "连载番剧": "ANIME SERIES",
    "完结番剧": "ANIME SERIES",
    "完结动漫": "ANIME SERIES",
    "新番": "SEASONAL ANIME",
    "当季新番": "SEASONAL ANIME",
    "本季新番": "SEASONAL ANIME",
    "季度新番": "SEASONAL ANIME",
    "日番": "JAPANESE ANIME",
    "日漫": "JAPANESE ANIME",
    "日本动漫": "JAPANESE ANIME",
    "日本动画": "JAPANESE ANIME",
    "日本番剧": "JAPANESE ANIME",
    "国漫": "DONGHUA",
    "国产动漫": "DONGHUA",
    "国产动画": "DONGHUA",
    "中国动漫": "DONGHUA",
    "国产番剧": "DONGHUA",
    "3d国漫": "DONGHUA",
    "ova": "ANIME OVA",
    "oad": "ANIME OVA",
    "里番": "ANIME VAULT",
    "成人动漫": "ANIME VAULT",
    "特摄": "TOKUSATSU",
    "特摄剧": "TOKUSATSU",
    "奥特曼": "TOKUSATSU",
    "假面骑士": "TOKUSATSU",
    "超级战队": "TOKUSATSU",
    "布袋戏": "PUPPETRY",
    "anime": "ANIME",
    "animation": "ANIMATION",
    "donghua": "DONGHUA",
    # —— 纪录片 / 科教 ——
    "纪录片": "DOCUMENTARIES",
    "记录片": "DOCUMENTARIES",
    "高清纪录片": "DOCUMENTARIES",
    "4k纪录片": "4K DOCUMENTARIES",
    "人文纪录片": "DOCUMENTARIES",
    "自然纪录片": "NATURE & WILDLIFE",
    "历史纪录片": "HISTORY DOCS",
    "美食纪录片": "FOOD & CULTURE",
    "探索纪录": "DISCOVERY",
    "bbc纪录片": "BBC DOCUMENTARIES",
    "国家地理": "NATIONAL GEOGRAPHIC",
    "discovery": "DISCOVERY",
    "nhk纪录片": "NHK DOCUMENTARIES",
    "科普": "SCIENCE & TALKS",
    "科学": "SCIENCE",
    "公开课": "OPEN COURSES",
    "ted": "TED TALKS",
    "documentaries": "DOCUMENTARIES",
    "documentary": "DOCUMENTARIES",
    # —— 综艺 / 演出 ——
    "综艺": "VARIETY SHOWS",
    "综艺节目": "VARIETY SHOWS",
    "国产综艺": "VARIETY SHOWS",
    "华语综艺": "VARIETY SHOWS",
    "日韩综艺": "ASIAN VARIETY",
    "韩综": "K-VARIETY",
    "日综": "J-VARIETY",
    "欧美综艺": "WESTERN VARIETY",
    "真人秀": "REALITY TV",
    "选秀": "REALITY TV",
    "恋综": "REALITY TV",
    "脱口秀": "STAND-UP & TALK",
    "单口喜剧": "STAND-UP COMEDY",
    "相声": "COMEDY & STAGE",
    "小品": "COMEDY & STAGE",
    "曲艺": "TRADITIONAL ARTS",
    "戏曲": "CHINESE OPERA",
    "晚会": "GALA & SPECIALS",
    "春晚": "GALA & SPECIALS",
    "颁奖礼": "AWARD SHOWS",
    "跨年晚会": "GALA & SPECIALS",
    "演唱会": "CONCERTS & LIVE",
    "音乐会": "CONCERTS & LIVE",
    "演奏会": "CONCERTS & LIVE",
    "舞台剧": "STAGE & THEATER",
    "话剧": "STAGE & THEATER",
    "音乐剧": "MUSICALS",
    "歌剧": "OPERA",
    "现场演出": "LIVE SESSIONS",
    "live": "LIVE SESSIONS",
    "variety": "VARIETY SHOWS",
    "concerts": "CONCERTS & LIVE",
    # —— 儿童 / 家庭 ——
    "儿童": "KIDS & FAMILY",
    "少儿": "KIDS & FAMILY",
    "儿童动画": "KIDS ANIMATION",
    "少儿动画": "KIDS ANIMATION",
    "儿童电影": "KIDS MOVIES",
    "动漫少儿": "KIDS & FAMILY",
    "亲子": "FAMILY",
    "合家欢": "FAMILY",
    "家庭": "FAMILY",
    "家庭影院": "FAMILY CINEMA",
    "早教": "EARLY LEARNING",
    "幼教": "EARLY LEARNING",
    "启蒙": "EARLY LEARNING",
    "绘本": "STORYBOOKS",
    "儿歌": "KIDS SONGS",
    "kids": "KIDS & FAMILY",
    "family": "FAMILY",
    # —— 音乐 / 音频 / 阅读 ——
    "音乐": "MUSIC",
    "无损音乐": "LOSSLESS MUSIC",
    "hifi": "HI-FI AUDIO",
    "hifi音乐": "HI-FI AUDIO",
    "流行音乐": "POP MUSIC",
    "古典音乐": "CLASSICAL MUSIC",
    "纯音乐": "INSTRUMENTAL",
    "原声带": "SOUNDTRACKS",
    "ost": "SOUNDTRACKS",
    "mv": "MUSIC VIDEOS",
    "音乐视频": "MUSIC VIDEOS",
    "音乐录影带": "MUSIC VIDEOS",
    "音乐现场": "MUSIC LIVE",
    "有声书": "AUDIOBOOKS",
    "有声读物": "AUDIOBOOKS",
    "有声小说": "AUDIOBOOKS",
    "评书": "STORYTELLING",
    "广播剧": "AUDIO DRAMAS",
    "播客": "PODCASTS",
    "podcast": "PODCASTS",
    "电子书": "E-BOOKS",
    "书籍": "BOOKS",
    "图书": "BOOKS",
    "漫画": "COMICS & MANGA",
    "轻小说": "LIGHT NOVELS",
    "music": "MUSIC",
    "musicvideos": "MUSIC VIDEOS",
    "audiobooks": "AUDIOBOOKS",
    "books": "BOOKS",
    "comics": "COMICS",
    # —— 体育 / 健身 / 游戏 ——
    "体育": "SPORTS",
    "体育赛事": "SPORTS",
    "赛事": "SPORTS",
    "足球": "FOOTBALL",
    "篮球": "BASKETBALL",
    "nba": "NBA BASKETBALL",
    "英超": "PREMIER LEAGUE",
    "欧冠": "CHAMPIONS LEAGUE",
    "f1": "FORMULA 1",
    "网球": "TENNIS",
    "格斗": "COMBAT SPORTS",
    "ufc": "UFC FIGHTS",
    "wwe": "PRO WRESTLING",
    "奥运会": "OLYMPICS",
    "健身": "FITNESS",
    "运动": "SPORTS & FITNESS",
    "瑜伽": "YOGA & WELLNESS",
    "舞蹈": "DANCE",
    "电竞": "ESPORTS",
    "游戏": "GAMING",
    "游戏实况": "GAMING",
    "游戏视频": "GAMING",
    "sports": "SPORTS",
    "gaming": "GAMING",
    # —— 学习 / 兴趣 / 生活 / 通用 ——
    "学习": "LEARNING",
    "教育": "EDUCATION",
    "网课": "ONLINE COURSES",
    "教学": "TUTORIALS",
    "教程": "TUTORIALS",
    "编程": "PROGRAMMING",
    "技能": "SKILLS",
    "课程": "COURSES",
    "培训": "TRAINING",
    "讲座": "LECTURES",
    "美食": "FOOD & COOKING",
    "烹饪": "COOKING",
    "美食视频": "FOOD & COOKING",
    "旅行": "TRAVEL & SCENERY",
    "旅游": "TRAVEL & SCENERY",
    "风光": "SCENERY",
    "航拍": "AERIAL VIEWS",
    "延时摄影": "TIMELAPSE",
    "科技": "TECH & REVIEWS",
    "数码": "TECH & REVIEWS",
    "评测": "REVIEWS",
    "汽车": "AUTOMOTIVE",
    "机车": "MOTORCYCLES",
    "宠物": "PETS & ANIMALS",
    "萌宠": "PETS & ANIMALS",
    "演示片": "DEMO & TEST",
    "测试片": "DEMO & TEST",
    "演示视频": "DEMO & TEST",
    "测试视频": "DEMO & TEST",
    "hdr测试": "HDR DEMO",
    "杜比测试": "DOLBY DEMO",
    "合集": "COLLECTIONS",
    "系列": "COLLECTIONS",
    "电影合集": "COLLECTIONS",
    "系列合集": "COLLECTIONS",
    "专题": "SPECIALS",
    "精选合集": "COLLECTIONS",
    "导演合集": "DIRECTORS CUT",
    "播放列表": "PLAYLISTS",
    "片单": "PLAYLISTS",
    "收藏": "FAVORITES",
    "我的收藏": "FAVORITES",
    "待看": "WATCHLIST",
    "稍后再看": "WATCHLIST",
    "电视直播": "LIVE TV",
    "直播": "LIVE TV",
    "iptv": "LIVE TV",
    "电视频道": "LIVE TV",
    "家庭视频": "HOME VIDEOS",
    "个人视频": "HOME VIDEOS",
    "自拍视频": "HOME VIDEOS",
    "生活记录": "LIFE MOMENTS",
    "成长记录": "GROWING UP",
    "宝宝视频": "FAMILY MOMENTS",
    "vlog": "VLOG",
    "家庭相册": "FAMILY ALBUM",
    "照片": "PHOTOS",
    "相册": "PHOTOS",
    "摄影": "PHOTOGRAPHY",
    "图库": "GALLERY",
    "壁纸": "WALLPAPERS",
    "混合内容": "MIXED MEDIA",
    "综合": "MIXED MEDIA",
    "综合媒体": "MIXED MEDIA",
    "其他": "MIXED MEDIA",
    "其它": "MIXED MEDIA",
    "未分类": "UNSORTED MEDIA",
    # —— 私密 / 成人分区（克制中性英文副标） ——
    "私密": "PRIVATE VAULT",
    "成人": "ADULT VAULT",
    "福利": "PRIVATE VAULT",
    "里库": "PRIVATE VAULT",
    "写真": "PORTRAITS",
    "小姐姐": "PRIVATE VAULT",
    "18+": "PRIVATE VAULT",
    "nsfw": "PRIVATE VAULT",
    "av": "PRIVATE VAULT",
    "步兵": "PRIVATE VAULT",
    "骑兵": "PRIVATE VAULT",
    "日本有码": "PRIVATE VAULT",
    "日本无码": "PRIVATE VAULT",
    "国产自拍": "PRIVATE VAULT",
    "传媒": "PRIVATE VAULT",
    "collections": "COLLECTIONS",
    "playlists": "PLAYLISTS",
    "livetv": "LIVE TV",
    "homevideos": "HOME VIDEOS",
    "homemovies": "HOME VIDEOS",
    "photos": "PHOTOS",
    "courses": "COURSES",
    "shorts": "SHORT FILMS",
    "tv": "TV SHOWS",
    "shows": "TV SHOWS",
    "television": "TV SHOWS",
    "children": "KIDS & FAMILY",
    "recordings": "RECORDINGS",
    "mixed": "MIXED MEDIA",
    "standup": "STAND-UP COMEDY",
    "scifi": "SCI-FI",
    "日韩动漫": "ANIME",
    "国产剧集": "CHINESE DRAMAS",
    "欧美剧集": "WESTERN SERIES",
    "日韩剧集": "J & K DRAMAS",
    "华语剧集": "CHINESE DRAMAS",
    "经典剧集": "CLASSIC SERIES",
    "热播剧": "TRENDING SERIES",
    "热播剧集": "TRENDING SERIES",
    "完结剧": "TV SERIES",
    "连载剧": "ONGOING SERIES",
    "韩漫": "KOREAN ANIME",
    "蓝光": "BLU-RAY",
    "4k影院": "4K ULTRA HD",
    "4k合集": "4K ULTRA HD",
    "imax": "IMAX CINEMA",
    "音乐mv": "MUSIC VIDEOS",
    "演唱会合集": "CONCERTS & LIVE",
    "家庭录像": "HOME VIDEOS",
    "家庭照片": "FAMILY PHOTOS",
    "手机相册": "PHOTOS",
    "旅游视频": "TRAVEL & SCENERY",
    "旅行记录": "TRAVEL & SCENERY",
    "学习资料": "LEARNING",
    "教程视频": "TUTORIALS",
    "健身视频": "FITNESS",
    "体育直播": "LIVE SPORTS",
    "短视频": "SHORT VIDEOS",
    "搞笑": "COMEDY CLIPS",
    "相声小品": "COMEDY & STAGE",
    "戏曲曲艺": "TRADITIONAL ARTS",
    "科技数码": "TECH & REVIEWS",
    "美食探店": "FOOD & CULTURE",
    "军事": "MILITARY & HISTORY",
    "天文": "SPACE & SCIENCE",
    "宇宙": "SPACE & SCIENCE",
    "自然": "NATURE & WILDLIFE",
    "动物": "WILDLIFE",
    "海洋": "OCEAN & NATURE",
}

# 关键词匹配规则（按特异性从高到低排列；纯 ASCII 短词会使用词边界匹配避免误伤）
BUILTIN_LIBRARY_KEYWORD_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("原盘", "remux", "bdmv", "蓝光"), "BLU-RAY REMUX"),
    (("4k", "uhd", "杜比", "dolby", "hdr", "高码率"), "4K ULTRA HD"),
    (("短剧", "微短剧", "爽剧", "竖屏剧"), "SHORT DRAMAS"),
    (("动画电影", "动漫电影", "剧场版", "皮克斯", "吉卜力", "迪士尼"), "ANIMATED FILMS"),
    (("国漫", "国产动画", "国产动漫", "中国动漫", "国产番剧"), "DONGHUA"),
    (("日番", "日漫", "日本动漫", "日本动画", "日本番剧"), "JAPANESE ANIME"),
    (("特摄", "奥特曼", "假面骑士"), "TOKUSATSU"),
    (("动漫", "动画", "番剧", "新番", "追番", "二次元", "anime", "cartoon"), "ANIME"),
    (("纪录", "记录", "国家地理", "探索", "bbc", "nhk", "discovery", "documentary"), "DOCUMENTARIES"),
    (("脱口秀", "相声", "小品", "曲艺", "戏曲"), "COMEDY & STAGE"),
    (("综艺", "真人秀", "选秀", "恋综", "韩综", "日综", "晚会", "variety"), "VARIETY SHOWS"),
    (("早教", "幼教", "启蒙", "绘本", "儿歌"), "EARLY LEARNING"),
    (("儿童", "少儿", "亲子", "合家欢", "kids"), "KIDS & FAMILY"),
    (("演唱", "音乐会", "演奏会", "舞台剧", "话剧", "音乐剧", "歌剧", "现场", "concert"), "CONCERTS & LIVE"),
    (("音乐视频", "音乐录影带", "music video"), "MUSIC VIDEOS"),
    (("音乐", "无损", "flac", "hifi", "原声", "music"), "MUSIC"),
    (("有声", "评书", "广播剧", "播客", "audiobook", "podcast"), "AUDIOBOOKS"),
    (("电子书", "书籍", "图书", "漫画", "轻小说", "ebook", "manga", "comic"), "BOOKS & COMICS"),
    (("体育", "赛事", "足球", "篮球", "nba", "英超", "欧冠", "网球", "格斗", "ufc", "wwe", "奥运", "sport"), "SPORTS"),
    (("健身", "瑜伽", "舞蹈", "fitness", "dance"), "FITNESS & DANCE"),
    (("电竞", "游戏", "esport", "gaming"), "GAMING & ESPORTS"),
    (("学习", "教育", "网课", "教学", "教程", "课程", "培训", "讲座", "公开课", "编程", "course", "tutorial"), "LEARNING"),
    (("美食", "烹饪", "cooking"), "FOOD & COOKING"),
    (("旅行", "旅游", "风光", "航拍", "延时摄影", "travel"), "TRAVEL & SCENERY"),
    (("演示片", "测试片", "演示视频", "测试视频"), "DEMO & TEST"),
    (("漫威", "marvel"), "MARVEL UNIVERSE"),
    (("华语电影", "国产电影", "中文电影", "内地电影", "大陆电影", "港片", "港产片", "中影"), "CHINESE CINEMA"),
    (("港台电影", "香港电影", "台湾电影"), "HK & TW CINEMA"),
    (("欧美电影", "好莱坞", "美国电影", "欧洲电影"), "WESTERN CINEMA"),
    (("外语电影", "外国电影", "海外电影"), "WORLD CINEMA"),
    (("日韩电影", "日本电影", "韩国电影", "亚洲电影"), "ASIAN CINEMA"),
    (("国产剧", "华语剧", "陆剧", "大陆剧", "内地剧", "古装", "武侠", "仙侠"), "CHINESE DRAMAS"),
    (("港剧", "港台剧", "台剧", "tvb", "粤语剧"), "HK & TW DRAMAS"),
    (("美剧", "欧美剧", "英剧", "网飞", "奈飞", "netflix", "hbo"), "WESTERN SERIES"),
    (("韩剧", "韩国剧"), "K-DRAMA"),
    (("日剧", "日本剧"), "J-DRAMA"),
    (("日韩剧", "亚洲剧"), "J & K DRAMAS"),
    (("泰剧", "泰国剧", "东南亚剧"), "THAI DRAMAS"),
    (("悬疑", "惊悚", "恐怖", "犯罪", "推理", "thriller", "horror"), "THRILLER & MYSTERY"),
    (("科幻", "太空", "sci-fi", "scifi"), "SCI-FI"),
    (("家庭视频", "生活记录", "成长记录", "宝宝", "相册", "照片", "摄影", "vlog", "homevideo", "photo"), "HOME VIDEOS"),
    (("私密", "成人", "福利", "里库", "写真", "小姐姐", "18+", "nsfw", "步兵", "骑兵", "有码", "无码"), "PRIVATE VAULT"),
    (("电影", "影院", "大片", "影库", "movie", "film", "cinema"), "MOVIES"),
    (("剧集", "电视剧", "连续剧", "series", "drama"), "TV SHOWS"),
    (("合集", "系列", "专题", "collection", "boxset"), "COLLECTIONS"),
    (("播放列表", "片单", "playlist"), "PLAYLISTS"),
    (("直播", "iptv", "livetv"), "LIVE TV"),
]

_COLLECTION_TYPE_FALLBACKS: Dict[str, str] = {
    "movies": "MOVIES",
    "tvshows": "TV SHOWS",
    "music": "MUSIC",
    "musicvideos": "MUSIC VIDEOS",
    "boxsets": "COLLECTIONS",
    "playlists": "PLAYLISTS",
    "homevideos": "HOME VIDEOS",
    "photos": "PHOTOS",
    "livetv": "LIVE TV",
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


def _keyword_matches_library(keyword: str, lowered: str, compact: str) -> bool:
    """对纯 ASCII 关键词使用词边界匹配避免误伤（如 doc 误匹配 doctor），中文关键词走子串匹配。"""
    if keyword.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", lowered))
    return keyword in lowered or keyword in compact


def match_builtin_library_profile(library_name: str, collection_type: str = "") -> Tuple[str, str, bool]:
    """
    根据媒体库名称匹配内置「开箱即用」主标与英文副标，并返回 (main_title, subtitle, matched)。
    matched=True 表示内置模板词库或关键词规则直接收录了该媒体库；
    matched=False 表示内置模板未收录该自定义名称（仅回退到服务器类型或通用占位）。
    """
    raw = str(library_name or "").strip()
    lowered = raw.lower()
    compact = re.sub(r"[\s\-_/·•()（）\[\]【】]+", "", lowered)
    if compact in BUILTIN_LIBRARY_PROFILES:
        return raw, BUILTIN_LIBRARY_PROFILES[compact], True
    if lowered in BUILTIN_LIBRARY_PROFILES:
        return raw, BUILTIN_LIBRARY_PROFILES[lowered], True
    for keywords, sub in BUILTIN_LIBRARY_KEYWORD_RULES:
        if any(_keyword_matches_library(kw, lowered, compact) for kw in keywords):
            return raw, sub, True
    ctype = str(collection_type or "").strip().lower()
    if ctype in _COLLECTION_TYPE_FALLBACKS:
        return raw, _COLLECTION_TYPE_FALLBACKS[ctype], False
    if raw and raw.isascii():
        return raw, raw.upper(), False
    return raw, "MEDIA LIBRARY", False


def resolve_builtin_library_profile(library_name: str, collection_type: str = "") -> Tuple[str, str]:
    """根据媒体库名称与类型匹配内置「开箱即用」主标与英文副标。"""
    main_title, subtitle, _ = match_builtin_library_profile(library_name, collection_type)
    return main_title, subtitle


def title_config_from_libraries(
    libraries: List[Dict[str, str]],
    existing: str = "",
    *,
    only_builtin: bool = False,
) -> str:
    """在已有标题配置后补齐尚未配置的媒体库模板（自动带入内置英文副标，不预设点缀色）。"""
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
        _, subtitle, matched = match_builtin_library_profile(name, str(library.get("type") or ""))
        if only_builtin and not matched:
            continue
        quoted_name = json.dumps(name, ensure_ascii=False)
        blocks.append(
            f"{quoted_name}:\n"
            f"  - {quoted_name}\n"
            f"  - {json.dumps(subtitle, ensure_ascii=False)}"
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
        *[(item.get("Id"), f"Backdrop/{idx}", tag) for idx, tag in enumerate(own_backdrops[:5])],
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


def _is_thumb_candidate(candidate: Tuple[Any, str, Any]) -> bool:
    """判断候选是否为 Emby/Jellyfin 横版 Thumb（通常含片名 Logo 文字）。"""
    return bool(candidate) and str(candidate[1]).lower().startswith("thumb")


def _backdrop_rank(candidate: Tuple[Any, str, Any]) -> Optional[int]:
    """提取 Backdrop 序号（0 为 TMDB 票选最高的官方剧宣主图；非 Backdrop 返回 None）。"""
    if not candidate:
        return None
    kind = str(candidate[1] or "")
    if not kind.lower().startswith("backdrop"):
        return None
    _head, sep, tail = kind.partition("/")
    if sep and tail.isdigit():
        return int(tail)
    return 0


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
    """清理上一轮编号素材文件（N.jpg / N.alt.jpg）及旁挂裁剪框文件。"""
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.is_file() and (NUMBERED_IMAGE_PATTERN.match(entry.name) or entry.name == CROP_BOX_SIDECAR):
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
        ai_curator: Any = None,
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
        self.ai_curator = ai_curator
        self.seen_keys: set[str] = set()
        self.anime_library = bool(ANIME_LIBRARY.search(str(library.get("Name") or "")))
        self.last_error: str = ""
        self._sizes_lock = threading.Lock()
        self._image_sizes: Dict[Any, Dict[Tuple[str, int], Tuple[int, int]]] = {}
        self._assess_lock = threading.Lock()
        self._local_base_cache: Dict[str, Any] = {}
        self._thumb_bytes_cache: Dict[Tuple[Any, str, Any], bytes] = {}
        self._ai_scores: Dict[str, Dict[str, Any]] = {}
        self._ai_curated: bool = False
        self._ai_has_elite: bool = False
        self._ai_poster_curated: bool = False
        self._ai_poster_has_elite: bool = False
        self._crop_ai_curated: set[int] = set()
        self._crop_ai_scores: Dict[Tuple[int, str], Dict[str, Any]] = {}
        self._crop_boxes: Dict[Tuple[int, str], Tuple[float, float, float, float]] = {}
        self._crop_fits: Dict[Tuple[int, str], Dict[str, Any]] = {}
        self._crop_alt_windows: Dict[Tuple[int, str], Tuple[Tuple[float, float, float, float], Dict[str, Any], Dict[str, Any]]] = {}
        self._crop_ai_has_elite: Dict[int, bool] = {}

    @staticmethod
    def _item_year(item: Optional[Dict[str, Any]]) -> Optional[int]:
        if not isinstance(item, dict):
            return None
        raw_yr = item.get("ProductionYear")
        if raw_yr is None:
            return None
        try:
            yr_i = int(raw_yr)
            return yr_i if yr_i > 1900 else None
        except (TypeError, ValueError):
            return None

    def _candidate_ai_key(self, candidate: Tuple[Any, str, Any]) -> str:
        svc_name = getattr(self.service, "name", "")
        return f"{svc_name}:{candidate[0]}:{candidate[1]}:{candidate[2]}"

    def prefer_primary(self, style_index: Optional[int] = None) -> bool:
        if self.use_primary in (None, "", "auto"):
            idx = self.style_index if style_index is None else int(style_index)
            return style_info(idx).poster
        return bool(self.use_primary)

    def image_candidates(self, item: Dict[str, Any], style_index: Optional[int] = None) -> List[Tuple[Any, str, Any]]:
        tall, wide = image_sets(item)
        return [*tall, *wide] if self.prefer_primary(style_index) else [*wide, *tall]

    def get_item_id(self, item: Dict[str, Any]) -> Any:
        candidates = self.image_candidates(item)
        return candidates[0][0] if candidates else None

    def get_image_url(self, item: Dict[str, Any]) -> Optional[str]:
        candidates = self.image_candidates(item)
        return image_path(candidates[0]) if candidates else None

    def material_urls(self, item: Dict[str, Any], style_index: Optional[int] = None) -> List[str]:
        tall, wide = image_sets(item)
        best_tall = item.get("_mcg_tall")
        if best_tall and tall:
            tall = [best_tall] + [cand for cand in tall if cand != best_tall]
        best_wide = item.get("_mcg_wide")
        if best_wide and wide:
            wide = [best_wide] + [cand for cand in wide if cand != best_wide]
        eff_idx = int(self.style_index if style_index is None else style_index)
        use_override = item.get("_mcg_use")
        if use_override == "tall" and tall:
            if eff_idx in (4, 16):
                ordered = [*tall[:1], *wide[:1], *tall[1:], *wide[1:]]
            else:
                ordered = tall
        elif use_override == "wide" and wide:
            ordered = [*wide[:1], *tall[:1], *wide[1:], *tall[1:]]
        elif self.use_primary in (None, "", "auto"):
            first, second = (tall, wide) if self.prefer_primary(style_index) else (wide, tall)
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
            svc_name = getattr(self.service, "name", "")
            size_cache_key = f"{svc_name}:size:{item_id}"
            if self.assessment_cache is not None:
                disk_hit = self.assessment_cache.get(size_cache_key)
                if isinstance(disk_hit, dict):
                    with self._sizes_lock:
                        self._image_sizes.setdefault(item_id, disk_hit)
                        cached = self._image_sizes[item_id]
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
            if loaded and self.assessment_cache is not None:
                self.assessment_cache.set(size_cache_key, loaded, ttl=7 * 86400)
        kind, _sep, idx = img_kind.partition("/")
        return cached.get((kind, int(idx) if idx.isdigit() else 0))

    def _fetch_preview_bytes(self, candidate: Tuple[Any, str, Any]) -> Optional[bytes]:
        with self._assess_lock:
            cached = self._thumb_bytes_cache.get(candidate)
        if cached is not None:
            return cached
        url = (
            f"{api_root(self.service)}Items/{candidate[0]}/Images/{candidate[1]}"
            f"?tag={candidate[2]}&api_key=[APIKEY]&maxWidth={SELECTION_PREVIEW_SIZE}&maxHeight={SELECTION_PREVIEW_SIZE}"
        )
        response = self.service.instance.get_data(url=url)
        if response is not None and response.status_code == 200 and response.content:
            raw = response.content
            with self._assess_lock:
                if len(self._thumb_bytes_cache) < 260:
                    self._thumb_bytes_cache[candidate] = raw
            return raw
        return None

    def _load_base_assessment(
        self,
        candidate: Tuple[Any, str, Any],
        need_crop_detail: bool = False,
        item: Optional[Dict[str, Any]] = None,
    ):
        """
        加载或计算与风格无关的基础特征评估（跨 12 款整图风格共享缓存），
        01/04/05/16 四款严格裁图风格共享同一份 640px 含侧脸精准几何缓存（crop384）。
        """
        if not candidate or self.stop_event.is_set():
            return None
        svc_name = getattr(self.service, "name", "")
        base_key = f"{svc_name}:{candidate[0]}:{candidate[1]}:{candidate[2]}:base:{QUALITY_ALGO_VERSION}"
        crop_key = f"{svc_name}:{candidate[0]}:{candidate[1]}:{candidate[2]}:crop384:{QUALITY_ALGO_VERSION}"
        target_key = crop_key if need_crop_detail else base_key

        with self._assess_lock:
            local_hit = self._local_base_cache.get(target_key)
        if local_hit is not None:
            return local_hit

        if self.assessment_cache is not None:
            cached = self.assessment_cache.get(target_key)
            if cached is not None:
                with self._assess_lock:
                    self._local_base_cache[target_key] = cached
                return cached

        url = (
            f"{api_root(self.service)}Items/{candidate[0]}/Images/{candidate[1]}"
            f"?tag={candidate[2]}&api_key=[APIKEY]&maxWidth={SELECTION_PREVIEW_SIZE}&maxHeight={SELECTION_PREVIEW_SIZE}"
        )
        prod_year: Optional[int] = None
        genres: Optional[List[str]] = None
        if isinstance(item, dict):
            raw_yr = item.get("ProductionYear")
            if raw_yr is not None:
                try:
                    yr_i = int(raw_yr)
                    if yr_i > 1900:
                        prod_year = yr_i
                except (TypeError, ValueError):
                    pass
            raw_g = item.get("Genres")
            if isinstance(raw_g, (list, tuple)):
                genres = [str(g) for g in raw_g if g]

        try:
            raw = self._fetch_preview_bytes(candidate)
            if not raw:
                return None
            native = self._native_size(candidate)
            with Image.open(BytesIO(raw)) as opened:
                rgb = ImageOps.exif_transpose(opened).convert("RGB")
                with self._assess_lock:
                    base_res = self._local_base_cache.get(base_key)
                if base_res is None and self.assessment_cache is not None:
                    base_res = self.assessment_cache.get(base_key)
                if base_res is None:
                    base_res = assess_base(
                        rgb,
                        key=url,
                        requested=SELECTION_PREVIEW_SIZE,
                        native=native,
                        production_year=prod_year,
                        genres=genres,
                    )
                    if base_res is not None:
                        with self._assess_lock:
                            self._local_base_cache[base_key] = base_res
                        if self.assessment_cache is not None:
                            self.assessment_cache.set(base_key, base_res, ttl=30 * 86400)
                if base_res is None:
                    return None
                if not need_crop_detail:
                    return base_res
                # 暗调恐怖横图在通用 assess_base 中会因低亮度出现负分，但恰是 16 窥视的黄金候选；仅跳过明显残次图
                if (
                    getattr(base_res, "code_screen", False)
                    or base_res.brightness < 18.0
                    or (base_res.poster and base_res.base_score < -2.2)
                ):
                    return base_res
                crop_res = attach_crop_fits(base_res, rgb, key=url)
                if crop_res is not None:
                    with self._assess_lock:
                        self._local_base_cache[crop_key] = crop_res
                    if self.assessment_cache is not None:
                        self.assessment_cache.set(crop_key, crop_res, ttl=30 * 86400)
                return crop_res
        except Exception as error:
            logger.debug(f"选图评分失败，按合格处理：{error}")
        return None

    def curate_poster_pool(self, items: List[Dict[str, Any]], *, max_uncached: int = 32) -> int:
        """
        v25 竖版海报 AI 审美把关（带发行年份 `编号·发行年份` 标签的 2:3 拼图，按图永久缓存）。
        """
        if self._ai_poster_curated:
            return len(self._ai_scores)
        self._ai_poster_curated = True
        if not items or self.ai_curator is None or self.stop_event.is_set():
            return 0
        if not self.ai_curator.is_available():
            return 0

        def _precheck_poster(item: Dict[str, Any]) -> Optional[Tuple[float, Tuple[Any, str, Any], Optional[int]]]:
            if self.stop_event.is_set():
                return None
            tall, _wide = image_sets(item)
            if not tall:
                return None
            cand = tall[0]
            base = self._load_base_assessment(cand, need_crop_detail=False, item=item)
            if base is None or (not base.poster):
                return None
            if base.base_score < -2.20:
                return None
            return (float(base.base_score), cand, self._item_year(item))

        pool_cands: List[Tuple[float, Tuple[Any, str, Any], Optional[int]]] = []
        if len(items) <= 2:
            for it in items:
                hit = _precheck_poster(it)
                if hit is not None:
                    pool_cands.append(hit)
        else:
            workers = min(CONCURRENT_WORKERS, len(items))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-ai-p-pre") as pool:
                futs = [pool.submit(_precheck_poster, it) for it in items]
                for fut in futs:
                    if self.stop_event.is_set():
                        fut.cancel()
                        continue
                    try:
                        hit = fut.result()
                        if hit is not None:
                            pool_cands.append(hit)
                    except Exception:
                        pass

        if not pool_cands or self.stop_event.is_set():
            return 0

        pool_cands.sort(key=lambda x: -x[0])
        batch_entries: List[Tuple[str, bytes, Optional[int]]] = []
        poster_ai_keys: List[str] = []
        seen_ai_keys: set[str] = set()
        for _rscore, cand, yr in pool_cands:
            ai_key = self._candidate_ai_key(cand)
            if ai_key in seen_ai_keys:
                continue
            seen_ai_keys.add(ai_key)
            poster_ai_keys.append(ai_key)
            cached_hit = self.ai_curator.get_cached(ai_key)
            if cached_hit is not None:
                self._ai_scores[ai_key] = cached_hit
                continue
            raw = self._fetch_preview_bytes(cand)
            if raw:
                batch_entries.append((ai_key, raw, yr))
            if len(batch_entries) >= max_uncached:
                break

        if batch_entries and not self.stop_event.is_set():
            curated = self.ai_curator.curate_poster_batch(
                batch_entries,
                library_name=str(self.library.get("Name") or ""),
                stop_event=self.stop_event,
                max_uncached=max_uncached,
            )
            if curated:
                self._ai_scores.update(curated)

        elite_count = sum(
            1 for k in poster_ai_keys if float((self._ai_scores.get(k) or {}).get("score") or 0.0) >= 6.5
        )
        self._ai_poster_has_elite = elite_count >= 4
        return len(poster_ai_keys)

    def curate_wide_pool(self, items: List[Dict[str, Any]], *, max_uncached: int = 32) -> int:
        """
        v25 横版背景 AI 审美把关（带发行年份 `编号·发行年份` 标签的 16:9 拼图，最高优先级拦截随手截图感）。
        """
        if self._ai_curated:
            return len(self._ai_scores)
        self._ai_curated = True
        if not items or self.ai_curator is None or self.stop_event.is_set():
            return 0
        if not self.ai_curator.is_available():
            return 0

        per_item_limit = 2 if len(items) <= 16 else 1

        def _precheck_item(item: Dict[str, Any]) -> List[Tuple[float, Tuple[Any, str, Any], Optional[int]]]:
            if self.stop_event.is_set():
                return []
            _tall, wide = image_sets(item)
            backdrops = [c for c in wide if not _is_thumb_candidate(c)]
            if not backdrops:
                return []
            yr = self._item_year(item)
            picked: List[Tuple[float, Tuple[Any, str, Any], Optional[int]]] = []
            probe_lim = 3 if len(items) <= 16 else 2
            for cand in backdrops[:probe_lim]:
                if self.stop_event.is_set():
                    break
                base = self._load_base_assessment(cand, need_crop_detail=False, item=item)
                if base is None or base.poster:
                    continue
                if base.base_score < -2.40 or getattr(base, "code_screen", False) or base.garish_flat_bg_frac > 0.18:
                    continue
                b_rank = _backdrop_rank(cand)
                rank_score = float(base.base_score) + (0.28 if b_rank == 0 else (-0.12 if (b_rank or 0) >= 2 else 0.0))
                picked.append((rank_score, cand, yr))
                if len(picked) >= per_item_limit and b_rank == 0 and base.base_score >= 0.25:
                    break
            picked.sort(key=lambda x: -x[0])
            return picked[:per_item_limit]

        pool_cands: List[Tuple[float, Tuple[Any, str, Any], Optional[int]]] = []
        if len(items) <= 2:
            for it in items:
                pool_cands.extend(_precheck_item(it))
        else:
            workers = min(CONCURRENT_WORKERS, len(items))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-ai-pre") as pool:
                futs = [pool.submit(_precheck_item, it) for it in items]
                for fut in futs:
                    if self.stop_event.is_set():
                        fut.cancel()
                        continue
                    try:
                        pool_cands.extend(fut.result())
                    except Exception:
                        pass

        if not pool_cands or self.stop_event.is_set():
            return 0

        pool_cands.sort(key=lambda x: -x[0])
        batch_entries: List[Tuple[str, bytes, Optional[int]]] = []
        wide_ai_keys: List[str] = []
        seen_ai_keys: set[str] = set()
        for _rscore, cand, yr in pool_cands:
            ai_key = self._candidate_ai_key(cand)
            if ai_key in seen_ai_keys:
                continue
            seen_ai_keys.add(ai_key)
            wide_ai_keys.append(ai_key)
            cached_hit = self.ai_curator.get_cached(ai_key)
            if cached_hit is not None:
                self._ai_scores[ai_key] = cached_hit
                continue
            raw = self._fetch_preview_bytes(cand)
            if raw:
                batch_entries.append((ai_key, raw, yr))
            if len(batch_entries) >= max_uncached:
                break

        if batch_entries and not self.stop_event.is_set():
            curated = self.ai_curator.curate_batch(
                batch_entries,
                library_name=str(self.library.get("Name") or ""),
                stop_event=self.stop_event,
                max_uncached=max_uncached,
            )
            if curated:
                self._ai_scores.update(curated)

        elite_count = sum(
            1 for k in wide_ai_keys if float((self._ai_scores.get(k) or {}).get("score") or 0.0) >= 6.5
        )
        self._ai_has_elite = elite_count >= 4
        return len(wide_ai_keys)

    def curate_crop_pool(self, items: List[Dict[str, Any]], style_index: int, *, max_uncached: int = 32) -> int:
        """
        04 预告 / 16 窥视专属双轨 AI 裁图成品把关（v25）：
        1. 04 预告：竖图海报单窗 + 横图左/中/右多窗同台送审 V15（带发行年份标签），自动锁定最佳裁剪窗，
           并对同一张高颜值多人物横图记录第二不重叠惊艳窗以支持单图多裁！
        2. 16 窥视：严格按 v21/v24 暗黑恐怖血脉眼本地分初筛，送审 v9 成品把关，自动拦截明亮/鲜艳/随手截图感！
        """
        s_idx = int(style_index)
        if s_idx not in (4, 16) or s_idx in self._crop_ai_curated:
            return 0
        self._crop_ai_curated.add(s_idx)
        if not items or self.ai_curator is None or self.stop_event.is_set():
            return 0
        if not self.ai_curator.is_available():
            return 0

        from app.plugins.mediacovergenerator.style.v25_scorer import _box_iou_v25, genre_dark_tier_v25

        poster_cands: List[Tuple[float, Tuple[Any, str, Any], Any, Optional[int]]] = []
        wide_cands: List[Tuple[float, Tuple[Any, str, Any], Any, Optional[int]]] = []
        seen_ai: set[str] = set()

        # 并发计算裁图初筛候选（旧版单线程导致大库 04/16 耗时翻倍）；16 窥视先 0.01ms 过滤非暗黑/轻松喜剧题材
        bd_limit = 1 if self.preview_mode else 2

        def _pre_crop_item(it: Dict[str, Any]):
            if self.stop_event.is_set():
                return None, None
            yr = self._item_year(it)
            if s_idx == 16:
                raw_g = it.get("Genres")
                gs = [str(g) for g in raw_g if g] if isinstance(raw_g, (list, tuple)) else []
                if genre_dark_tier_v25(gs, yr) < 0.0:
                    return None, None
            tall, wide = image_sets(it)
            backdrops = [c for c in wide if not _is_thumb_candidate(c)]
            probe_list: List[Tuple[bool, Tuple[Any, str, Any]]] = []
            if tall:
                probe_list.append((True, tall[0]))
            for bd in backdrops[:bd_limit]:
                probe_list.append((False, bd))

            best_p: Optional[Tuple[float, Tuple[Any, str, Any], Any, Optional[int]]] = None
            best_w: Optional[Tuple[float, Tuple[Any, str, Any], Any, Optional[int]]] = None

            for is_p, cand in probe_list:
                if self.stop_event.is_set():
                    break
                ai_key = self._candidate_ai_key(cand)
                ai_meta = self._ai_scores.get(ai_key)
                if ai_meta is None:
                    ai_meta = self.ai_curator.get_cached(ai_key)
                    if ai_meta is not None:
                        self._ai_scores[ai_key] = ai_meta
                if s_idx == 4 and ai_meta is not None and str(ai_meta.get("kind") or "") in ("empty", "vintage") and float(ai_meta.get("score") or 0.0) <= 4.0:
                    continue
                crop_res = self._load_base_assessment(cand, need_crop_detail=True, item=it)
                if crop_res is None:
                    continue
                if getattr(crop_res, "code_screen", False) or crop_res.garish_flat_bg_frac > 0.18:
                    continue
                v25_fit = crop_res.slant_v25_fit if s_idx == 4 else crop_res.eye_v25_fit
                if v25_fit is None or v25_fit.get("is_blank_wall"):
                    continue
                loc = score_for_style(
                    crop_res,
                    s_idx,
                    backdrop_rank=_backdrop_rank(cand),
                    ai_score=float(ai_meta["score"]) if (ai_meta and s_idx != 16) else None,
                    ai_note=str(ai_meta.get("note") or "") if (ai_meta and s_idx != 16) else "",
                    ai_kind=str(ai_meta.get("kind") or "") if ai_meta else "",
                ).score
                if s_idx == 16 and loc < -1.2:
                    continue
                if is_p:
                    if best_p is None or loc > best_p[0]:
                        best_p = (loc, cand, crop_res, yr)
                else:
                    if best_w is None or loc > best_w[0]:
                        best_w = (loc, cand, crop_res, yr)
            return best_p, best_w

        if len(items) <= 2:
            raw_pairs = [_pre_crop_item(it) for it in items]
        else:
            workers = min(CONCURRENT_WORKERS, len(items))
            raw_pairs = []
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-crop-pre") as pool:
                futs = [pool.submit(_pre_crop_item, it) for it in items]
                for fut in futs:
                    if self.stop_event.is_set():
                        fut.cancel()
                        continue
                    try:
                        raw_pairs.append(fut.result())
                    except Exception:
                        pass

        for best_p, best_w in raw_pairs:
            if best_p is not None:
                ak = self._candidate_ai_key(best_p[1])
                if ak not in seen_ai:
                    seen_ai.add(ak)
                    poster_cands.append(best_p)
            if best_w is not None:
                ak = self._candidate_ai_key(best_w[1])
                if ak not in seen_ai:
                    seen_ai.add(ak)
                    wide_cands.append(best_w)

        poster_cands.sort(key=lambda x: -x[0])
        wide_cands.sort(key=lambda x: -x[0])

        if s_idx == 4:
            selected_pool = poster_cands[:16] + wide_cands[:10]
        else:
            selected_pool = wide_cands[:10] + poster_cands[:10]
        selected_pool.sort(key=lambda x: -x[0])
        top_cands = selected_pool[:22]

        if not top_cands or self.stop_event.is_set():
            return 0

        proposal_entries: List[Tuple[str, bytes, Tuple[float, float, float, float], Optional[int]]] = []
        cand_proposals: Dict[str, List[Tuple[str, Tuple[float, float, float, float], Dict[str, Any], int]]] = {}
        extra_budget = max(0, min(10, max_uncached - len(top_cands)))

        for _rscore, cand, crop_res, yr in top_cands:
            if self.stop_event.is_set():
                break
            raw = self._fetch_preview_bytes(cand)
            if not raw:
                continue
            ai_key = self._candidate_ai_key(cand)
            if s_idx == 4:
                fits_list: List[Dict[str, Any]] = []
                if crop_res.slant_v25_fit:
                    fits_list.append(crop_res.slant_v25_fit)
                if (not crop_res.poster) and crop_res.slant_alt_v25_fits and extra_budget > 0:
                    for alt_ft in crop_res.slant_alt_v25_fits[:2]:
                        if extra_budget <= 0:
                            break
                        if not alt_ft.get("is_blank_wall"):
                            fits_list.append(alt_ft)
                            extra_budget -= 1
            else:
                fits_list = [crop_res.eye_v25_fit] if crop_res.eye_v25_fit else []

            if not fits_list:
                continue
            plist: List[Tuple[str, Tuple[float, float, float, float], Dict[str, Any], int]] = []
            for p_idx, ft in enumerate(fits_list):
                b_raw = ft.get("box") or (0.0, 0.0, 1.0, 1.0)
                box = (float(b_raw[0]), float(b_raw[1]), float(b_raw[2]), float(b_raw[3]))
                ckey = self.ai_curator.crop_cache_key(ai_key, s_idx, box)
                plist.append((ckey, box, ft, p_idx))
                proposal_entries.append((ckey, raw, box, yr))
            cand_proposals[ai_key] = plist

        if not proposal_entries or self.stop_event.is_set():
            return 0

        crop_results = self.ai_curator.curate_crop_batch(
            proposal_entries,
            style_index=s_idx,
            library_name=str(self.library.get("Name") or ""),
            stop_event=self.stop_event,
            max_uncached=max_uncached,
        )
        if not crop_results:
            return 0

        elite_cnt = 0
        for ai_key, plist in cand_proposals.items():
            scored_wins: List[Tuple[float, Dict[str, Any], Tuple[float, float, float, float], Dict[str, Any]]] = []
            for ckey, box, ft, p_idx in plist:
                meta = crop_results.get(ckey)
                if meta is None:
                    continue
                val = float(meta["score"]) + (0.08 if p_idx == 0 else 0.0)
                if str(meta.get("kind") or "") in ("cut", "text", "empty", "tacky", "vintage", "bright", "headless"):
                    val -= 2.5
                scored_wins.append((val, meta, box, ft))
            if not scored_wins:
                continue
            scored_wins.sort(key=lambda x: -x[0])
            _v0, best_meta, best_box, best_ft = scored_wins[0]
            self._crop_ai_scores[(s_idx, ai_key)] = best_meta
            self._crop_boxes[(s_idx, ai_key)] = best_box
            self._crop_fits[(s_idx, ai_key)] = best_ft
            if float(best_meta.get("score") or 0.0) >= 6.6:
                elite_cnt += 1

            # 04 预告单图多窗（颜值优先）：同一张优质横图若存在第二个不重叠且同样高颜值（>=7.8 elite/ok）的独立窗口，予以保留！
            if s_idx == 4 and float(best_meta.get("score") or 0.0) >= 7.8 and str(best_meta.get("kind") or "") in ("elite", "ok"):
                b1_cx = (best_box[0] + best_box[2]) * 0.5
                for _v2, m2, b2, ft2 in scored_wins[1:]:
                    if float(m2.get("score") or 0.0) < 7.8 or str(m2.get("kind") or "") not in ("elite", "ok"):
                        continue
                    b2_cx = (b2[0] + b2[2]) * 0.5
                    if abs(b1_cx - b2_cx) >= 0.25 and _box_iou_v25(best_box, b2) <= 0.32:
                        self._crop_alt_windows[(4, ai_key)] = (b2, ft2, m2)
                        break

        self._crop_ai_has_elite[s_idx] = elite_cnt >= 3
        return len(self._crop_ai_scores)

    def _assess_candidate(
        self,
        candidate: Tuple[Any, str, Any],
        style_index: Optional[int],
        item: Optional[Dict[str, Any]] = None,
        *,
        show_max_v25_local: Optional[float] = None,
        show_max_ai_fused: Optional[float] = None,
        poster_ai_kind: str = "",
        crop_fit_override: Optional[Dict[str, Any]] = None,
        crop_meta_override: Optional[Dict[str, Any]] = None,
    ):
        if not candidate or self.stop_event.is_set():
            return None
        is_thumb = _is_thumb_candidate(candidate)
        need_crop = (style_index in CROP_DETAIL_STYLES) and (not is_thumb)
        base = self._load_base_assessment(candidate, need_crop_detail=need_crop, item=item)
        if base is None:
            return None
        b_rank = _backdrop_rank(candidate)
        ai_score: Optional[float] = None
        ai_note = ""
        ai_kind = ""
        source_ai_kind = ""
        crop_ai_score: Optional[float] = None
        crop_ai_note = ""
        crop_ai_kind = ""
        ai_unverified_penalty = 0.0
        fit_override = crop_fit_override

        if not is_thumb:
            ai_key = self._candidate_ai_key(candidate)
            meta = self._ai_scores.get(ai_key)
            if meta is None and self.ai_curator is not None:
                meta = self.ai_curator.get_cached(ai_key)
                if meta is not None:
                    self._ai_scores[ai_key] = meta
            if meta is not None:
                source_ai_kind = str(meta.get("kind") or "")
                # 16 窥视专属暗黑血脉美学：不采信通用明亮原图 AI 分，只传 source_ai_kind 拦截非恐怖横图截图感！
                if style_index != 16:
                    ai_score = float(meta["score"])
                    ai_note = str(meta.get("note") or "")
                    ai_kind = source_ai_kind
            else:
                has_el = self._ai_poster_has_elite if base.poster else self._ai_has_elite
                if has_el and style_index != 16:
                    ai_unverified_penalty = 0.50

            if style_index in (4, 16):
                cmeta = crop_meta_override if crop_meta_override is not None else self._crop_ai_scores.get((int(style_index), ai_key))
                if fit_override is None:
                    fit_override = self._crop_fits.get((int(style_index), ai_key))
                if cmeta is not None:
                    crop_ai_score = float(cmeta["score"])
                    crop_ai_note = str(cmeta.get("note") or "")
                    crop_ai_kind = str(cmeta.get("kind") or "")
                elif self._crop_ai_has_elite.get(int(style_index)):
                    ai_unverified_penalty = max(ai_unverified_penalty, 0.70)

        return score_for_style(
            base,
            style_index,
            is_thumb=is_thumb,
            backdrop_rank=b_rank,
            ai_score=ai_score,
            ai_note=ai_note,
            ai_kind=ai_kind,
            crop_ai_score=crop_ai_score,
            crop_ai_note=crop_ai_note,
            crop_ai_kind=crop_ai_kind,
            ai_unverified_penalty=ai_unverified_penalty,
            show_max_v25_local=show_max_v25_local,
            show_max_ai_fused=show_max_ai_fused,
            poster_ai_kind=poster_ai_kind,
            source_ai_kind=source_ai_kind,
            crop_fit_override=fit_override,
        )

    def _probe_candidates(
        self,
        candidates: List[Tuple[Any, str, Any]],
        style_index: Optional[int],
        *,
        item: Optional[Dict[str, Any]] = None,
        max_probe: int,
        early_stop_fn=None,
        switch_margin: float = 0.06,
        assess_kwargs: Optional[Dict[str, Any]] = None,
    ):
        """
        带损坏自动顺延、Backdrop/0 官方主图保护、早停与防抖切换阈值的候选探测。
        避免全量无上限请求 Emby，同时保证首张损坏时不会跳过后续可用候选。
        """
        best_cand = None
        best_res = None
        kw = assess_kwargs or {}
        for cand in candidates[:max_probe]:
            if self.stop_event.is_set():
                break
            res = self._assess_candidate(cand, style_index, item=item, **kw)
            if res is None:
                continue
            eff_margin = switch_margin
            if (
                best_cand is not None
                and best_res is not None
                and _backdrop_rank(best_cand) == 0
                and (_backdrop_rank(cand) or 0) > 0
                and (best_res.ai_score is None or best_res.ai_score >= 6.5)
            ):
                eff_margin = max(switch_margin, 0.25)
            if best_res is None or res.score > best_res.score + eff_margin:
                best_cand, best_res = cand, res
                if early_stop_fn is not None and early_stop_fn(best_res):
                    break
        return best_cand, best_res

    def _assess_item(self, item: Dict[str, Any], wants_poster: bool, style_index: Optional[int]):
        if self.stop_event.is_set():
            return None
        item.pop("_mcg_use", None)
        item.pop("_mcg_wide", None)
        item.pop("_mcg_tall", None)
        tall, wide = image_sets(item)
        if not tall and not wide:
            return None

        backdrops = [cand for cand in wide if not _is_thumb_candidate(cand)]
        thumbs = [cand for cand in wide if _is_thumb_candidate(cand)]

        if self.use_primary not in (None, "", "auto"):
            chosen_list = (tall or wide) if self.use_primary else (wide or tall)
            win_cand, win_res = self._probe_candidates(
                chosen_list, style_index, item=item, max_probe=3, switch_margin=0.06
            )
            if win_cand is not None:
                if tall and win_cand in tall and win_cand != tall[0]:
                    item["_mcg_tall"] = win_cand
                elif wide and win_cand in wide and win_cand != wide[0]:
                    item["_mcg_wide"] = win_cand
                if style_index in (4, 16):
                    s_i = int(style_index)
                    ai_k = self._candidate_ai_key(win_cand)
                    wbox = self._crop_boxes.get((s_i, ai_k))
                    if wbox is None and win_res is not None:
                        fobj = win_res.slant_fit if s_i == 4 else win_res.eye_fit
                        if fobj is not None:
                            wbox = fobj.box
                    if wbox is not None:
                        item[f"_mcg_crop_box_{s_i}"] = wbox
            return win_res

        # v25 双轨裁剪专属分支（04 预告 / 16 窥视）：
        # 先汇总整部作品的 show_max_v25_local / show_max_ai_fused / poster_ai_kind，再同台公平比拼竖图与横图！
        if style_index in (4, 16):
            s_i = int(style_index)
            item.pop("_mcg_multi_alt_4", None)
            extra_kw: Dict[str, Any] = {}
            if s_i == 4:
                p_ls = b_ls = None
                p_af = b_af = None
                p_kind = ""
                if tall:
                    pb0 = self._load_base_assessment(tall[0], need_crop_detail=False, item=item)
                    if pb0 is not None:
                        p_ls = float(pb0.v25_local_score)
                        pm = self._ai_scores.get(self._candidate_ai_key(tall[0]))
                        if pm is None and self.ai_curator is not None:
                            pm = self.ai_curator.get_cached(self._candidate_ai_key(tall[0]))
                        if pm is not None:
                            p_kind = str(pm.get("kind") or "")
                            p_af = float(pm["score"]) + 0.35 * max(-6.0, min(6.0, p_ls))
                if backdrops:
                    bb0 = self._load_base_assessment(backdrops[0], need_crop_detail=False, item=item)
                    if bb0 is not None:
                        b_ls = float(bb0.v25_local_score)
                        bm = self._ai_scores.get(self._candidate_ai_key(backdrops[0]))
                        if bm is None and self.ai_curator is not None:
                            bm = self.ai_curator.get_cached(self._candidate_ai_key(backdrops[0]))
                        if bm is not None:
                            b_af = float(bm["score"]) + 0.40 * max(-6.0, min(6.0, b_ls))
                ls_vals = [v for v in (p_ls, b_ls) if v is not None]
                af_vals = [v for v in (p_af, b_af) if v is not None]
                if ls_vals:
                    extra_kw["show_max_v25_local"] = max(ls_vals)
                if af_vals:
                    extra_kw["show_max_ai_fused"] = max(af_vals)
                extra_kw["poster_ai_kind"] = p_kind

            p_probe_lim = 1 if self.preview_mode else 2
            w_probe_lim = 1 if self.preview_mode else 3
            tall_cand, tall_res = (
                self._probe_candidates(tall, s_i, item=item, max_probe=p_probe_lim, switch_margin=0.04, assess_kwargs=extra_kw)
                if tall
                else (None, None)
            )
            # 预览模式 04 预告若主海报已达惊艳档（>=3.05）且非多窗场景，直接胜出免再对横图做重型裁图扫描
            skip_wide_crop = bool(self.preview_mode and s_i == 4 and tall_res is not None and tall_res.score >= 3.05)
            wide_cand, wide_res = (
                self._probe_candidates(backdrops, s_i, item=item, max_probe=w_probe_lim, switch_margin=0.06, assess_kwargs=extra_kw)
                if (backdrops and not skip_wide_crop)
                else (None, None)
            )
            if wide_res is None and thumbs:
                wide_cand, wide_res = self._probe_candidates(
                    thumbs, s_i, item=item, max_probe=1, switch_margin=0.06, assess_kwargs=extra_kw
                )

            use_tall = False
            if tall_res is not None and wide_res is not None:
                use_tall = tall_res.score >= wide_res.score
            elif tall_res is not None:
                use_tall = True

            win_cand = tall_cand if use_tall else wide_cand
            win_res = tall_res if use_tall else wide_res
            if win_cand is not None:
                item["_mcg_use"] = "tall" if use_tall else "wide"
                if tall_cand is not None and tall and tall_cand != tall[0]:
                    item["_mcg_tall"] = tall_cand
                if wide_cand is not None and wide and wide_cand != wide[0]:
                    item["_mcg_wide"] = wide_cand
                ai_k = self._candidate_ai_key(win_cand)
                win_box = self._crop_boxes.get((s_i, ai_k))
                if win_box is None and win_res is not None:
                    fit_obj = win_res.slant_fit if s_i == 4 else win_res.eye_fit
                    if fit_obj is not None:
                        win_box = fit_obj.box
                if win_box is not None:
                    item[f"_mcg_crop_box_{s_i}"] = win_box
                # 04 预告单图多窗：若胜出横图有第二不重叠高颜值窗口且主窗本身达到惊艳档，挂起供 choose_items 展开
                if s_i == 4 and (not use_tall) and win_res is not None and win_res.score >= 3.20:
                    alt_win = self._crop_alt_windows.get((4, ai_k))
                    if alt_win is not None:
                        item["_mcg_multi_alt_4"] = (win_cand, alt_win[0], alt_win[1], alt_win[2], extra_kw)
            return win_res

        if wants_poster:
            if tall:
                poster_cand, poster_res = self._probe_candidates(
                    tall, style_index, item=item, max_probe=(1 if self.preview_mode else 3), switch_margin=0.04
                )
                if poster_cand is not None and poster_cand != tall[0]:
                    item["_mcg_tall"] = poster_cand
            else:
                poster_cand, poster_res = self._probe_candidates(
                    backdrops,
                    style_index,
                    item=item,
                    max_probe=(2 if self.preview_mode else 3),
                    early_stop_fn=lambda r: r.score >= 0.85,
                    switch_margin=0.06,
                )
                if (poster_res is None or poster_res.score < GOOD_WIDE_SCORE) and thumbs:
                    t_cand, t_res = self._probe_candidates(
                        thumbs, style_index, item=item, max_probe=(1 if self.preview_mode else 2), switch_margin=0.06
                    )
                    if t_res is not None and (poster_res is None or t_res.score > poster_res.score + 0.08):
                        poster_cand, poster_res = t_cand, t_res
                if poster_cand is not None and wide and poster_cand != wide[0]:
                    item["_mcg_wide"] = poster_cand

            # 09 百叶、10 对开、14 叠影都会调用同条目横版背景图作为底纹纹理；
            # 优先从无字 Backdrop 中挑出最佳横图作 .alt.jpg 并给予轻微协同加分。
            if poster_res is not None and style_index in (9, 10, 14) and tall and wide:
                bg_pool = backdrops if backdrops else thumbs[:1]
                best_bg, bg_res = self._probe_candidates(
                    bg_pool,
                    None,
                    item=item,
                    max_probe=(1 if self.preview_mode else 3),
                    early_stop_fn=lambda r: r.score >= 0.75,
                    switch_margin=0.06,
                )
                if best_bg is not None and best_bg != wide[0]:
                    item["_mcg_wide"] = best_bg
                if bg_res is not None and bg_res.score >= 0.0 and not _is_thumb_candidate(best_bg):
                    bonus = 0.16 if style_index == 9 else (0.14 if style_index == 10 else 0.12)
                    return dc_replace(
                        poster_res,
                        score=poster_res.score + bonus,
                        reasons=list(poster_res.reasons),
                    )
            return poster_res

        good_wide = GOOD_WIDE_SCORE_ANIME if self._is_animation(item) else GOOD_WIDE_SCORE
        if style_index in (1, 5):
            def _wide_great(res) -> bool:
                fit = res.slit_fit if style_index == 1 else res.surround_fit
                return bool(
                    fit is not None
                    and fit.has_face
                    and (not fit.head_clipped)
                    and (not fit.body_bleed)
                    and fit.head_vis >= 0.90
                    and fit.scrim_overlap < 0.15
                    and res.score >= 1.65
                )
            max_probe = 1 if self.preview_mode else 3
        else:
            def _wide_great(res) -> bool:
                return bool(
                    (not res.code_screen)
                    and (not res.split_seam)
                    and res.garish_flat_bg_frac <= 0.14
                    and res.score >= (good_wide + (0.65 if self.preview_mode else 1.85))
                )
            max_probe = 2 if self.preview_mode else 4

        best_wide_cand, wide_result = self._probe_candidates(
            backdrops,
            style_index,
            item=item,
            max_probe=max_probe,
            early_stop_fn=_wide_great,
            switch_margin=0.06,
        )
        if (wide_result is None or wide_result.score < good_wide) and thumbs:
            thumb_cand, thumb_res = self._probe_candidates(
                thumbs,
                style_index,
                item=item,
                max_probe=(1 if self.preview_mode else 2),
                early_stop_fn=_wide_great,
                switch_margin=0.06,
            )
            if thumb_res is not None and (wide_result is None or thumb_res.score > wide_result.score + 0.08):
                best_wide_cand, wide_result = thumb_cand, thumb_res

        if best_wide_cand and wide and best_wide_cand != wide[0]:
            item["_mcg_wide"] = best_wide_cand

        if wide_result is not None and wide_result.score >= good_wide:
            return wide_result
        if not tall:
            return wide_result

        best_tall_cand, tall_result = self._probe_candidates(
            tall, style_index, item=item, max_probe=(1 if self.preview_mode else 3), switch_margin=0.04
        )
        if tall_result is None:
            return wide_result
        if best_tall_cand is not None and best_tall_cand != tall[0]:
            item["_mcg_tall"] = best_tall_cand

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

    def choose_items(
        self,
        items: List[Dict[str, Any]],
        required: int,
        keep_order: bool,
        *,
        style_index: Optional[int] = None,
        minimum: Optional[int] = None,
        prior_lead_counts: Optional[Dict[str, int]] = None,
        prior_any_counts: Optional[Dict[str, int]] = None,
        recent_lead_pen: Optional[Dict[str, float]] = None,
        recent_any_pen: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """有界并发评估全部候选条目的 v25 画质与构图协同分，并通过 MMR + 跨轮防重复记忆排布择优。"""
        s_idx = int(style_index if style_index is not None else self.style_index)
        info = style_info(s_idx)
        eff_min = info.slots if minimum is None else int(minimum)

        # v25 全链路多模态 AI 审美把关（带发行年份标注 + 04/16 真形状双轨裁图，按图永久缓存）
        if self.ai_curator is not None and len(items) > 1:
            if (info.poster or s_idx in (4, 16)) and (not self._ai_poster_curated):
                self.curate_poster_pool(items)
            if ((not info.poster) or s_idx in (4, 16)) and (not self._ai_curated):
                self.curate_wide_pool(items)
            if s_idx in (4, 16) and (s_idx not in self._crop_ai_curated):
                self.curate_crop_pool(items, s_idx)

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

        # 04 预告单图多窗展开：若某张高颜值横图同时具备第二个独立不重叠的惊艳窗（>=3.20），加入候选池共同排布
        if s_idx == 4 and len(assessed) >= 1:
            extra_multi: List[Tuple[Dict[str, Any], Any]] = []
            for item, res in assessed:
                alt_info = item.get("_mcg_multi_alt_4")
                if not alt_info or res is None or res.score < 3.20:
                    continue
                win_cand, alt_box, alt_fit, alt_meta, extra_kw = alt_info
                alt_res = self._assess_candidate(
                    win_cand,
                    4,
                    item=item,
                    crop_fit_override=alt_fit,
                    crop_meta_override=alt_meta,
                    **extra_kw,
                )
                if alt_res is not None and alt_res.score >= 3.20:
                    clone = dict(item)
                    clone.pop("_mcg_multi_alt_4", None)
                    clone["_mcg_crop_box_4"] = alt_box
                    clone["_mcg_multi_slot"] = 2
                    # 温和偏移（-0.12）使同一部剧的第二窗不会抢占首槽，只在其余图不及它时自动补位
                    extra_multi.append((clone, dc_replace(alt_res, score=alt_res.score - 0.12)))
            if extra_multi:
                assessed.extend(extra_multi)

        if len(assessed) <= 1:
            return [item for item, _ in assessed] or items

        chosen, skipped = rank(
            assessed,
            required,
            keep_order=keep_order,
            minimum=eff_min,
            style_index=s_idx,
            prior_lead_counts=prior_lead_counts,
            prior_any_counts=prior_any_counts,
            recent_lead_pen=recent_lead_pen,
            recent_any_pen=recent_any_pen,
            key_fn=build_content_key,
        )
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

    def download_url_to_path(
        self,
        imageurl: str,
        filepath: Path,
        *,
        retries: int = 2,
        delay: int = 1,
    ) -> bool:
        """下载单张素材并经 PIL verify 校验后原子落盘到指定路径（供预览并集去重下载复用）。"""
        try:
            filepath.parent.mkdir(parents=True, exist_ok=True)
            if filepath.is_file() and filepath.stat().st_size > 0:
                return True
            temp_path = filepath.parent / f"{filepath.name}.{threading.get_ident()}.part"
            for attempt in range(1, retries + 1):
                if self.stop_event.is_set():
                    return False
                if "[HOST]" in imageurl:
                    if not self.service:
                        return False
                    response = self.service.instance.get_data(url=imageurl)
                else:
                    response = RequestUtils().get_res(url=imageurl)
                if response is not None and response.status_code == 200 and response.content:
                    temp_path.write_bytes(response.content)
                    try:
                        with Image.open(temp_path) as image:
                            image.verify()
                        temp_path.replace(filepath)
                        return True
                    except Exception as error:
                        logger.warning(f"下载到的图片无法解析：{error}")
                        temp_path.unlink(missing_ok=True)
                if attempt < retries:
                    time.sleep(delay)
            return False
        except Exception as err:
            logger.debug(f"下载素材异常：{err}")
            return False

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
        slot_remap: Dict[int, int] = {}
        if len(succeeded) < len(prepared):
            for new_num, (old_num, _item_id) in enumerate(succeeded, start=1):
                slot_remap[old_num] = new_num
                if new_num == old_num:
                    continue
                for suffix in ("", ALT_SUFFIX):
                    src = work_dir / f"{old_num}{suffix}.jpg"
                    dst = work_dir / f"{new_num}{suffix}.jpg"
                    if src.is_file():
                        src.replace(dst)
        else:
            for old_num, _item_id in succeeded:
                slot_remap[old_num] = old_num

        # 若 04 预告 / 16 窥视锁定了精选裁剪框，随素材一起落盘 .mcg_crops.json 与渲染 1:1 对齐
        if self.style_index in (4, 16):
            boxes_by_slot: Dict[int, Tuple[float, float, float, float]] = {}
            box_field = f"_mcg_crop_box_{int(self.style_index)}"
            for pos, (_orig_i, item, _urls) in enumerate(prepared, start=1):
                final_slot = slot_remap.get(pos)
                if final_slot is not None and item.get(box_field):
                    boxes_by_slot[final_slot] = item[box_field]
            if boxes_by_slot:
                save_crop_boxes(work_dir, int(self.style_index), boxes_by_slot)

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
