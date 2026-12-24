"""
字体解析、预设管理、字符集检测与安全下载服务。
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from PIL import ImageFont

from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.network import UrlUtils

from app.plugins.mediacovergenerator.security import resolve_safe_local_font, validate_uploaded_font
from app.plugins.mediacovergenerator.style.catalog import TypeSpec
from app.plugins.mediacovergenerator.style.typography import is_cjk_text
from app.plugins.mediacovergenerator.utils.network_helper import NetworkHelper, validate_font_file

AUTO_FONT = "auto"
FONT_BASE_URL = "https://raw.githubusercontent.com/wio-ki/MoviePilot-Plugins/main/fonts/"
WIDEST_FONT = "glowbold"

FONT_FILES: Dict[str, str] = {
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

FONT_FALLBACKS: Dict[str, str] = {
    "glowbold": "smiley",
    "glowheavy": "smiley",
    "glowcond": "smiley",
    "serifblack": "smiley",
    "notoblack": "smiley",
    "notolight": "smiley",
    "pangmen": "smiley",
    "smiley": "notoblack",
    "interbold": "JosefinSans",
    "interblack": "JosefinSans",
    "intersemi": "JosefinSans",
    "anton": "JosefinSans",
    "dmserif": "JosefinSans",
    "poppinsxb": "JosefinSans",
    "poppinssemi": "JosefinSans",
    "kronaone": "JosefinSans",
    "michroma": "JosefinSans",
    "CaveatBrush": "JosefinSans",
}

FONT_SPECS: List[Dict[str, Any]] = [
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


def download_strategies(url: str) -> List[Tuple[str, str, Any]]:
    """构造按优先级排列的下载策略（GitHub 镜像站 -> 系统代理 -> 直连）。"""
    strategies: List[Tuple[str, str, Any]] = []
    hostname = urlparse(url).hostname or ""
    is_github_url = bool(re.search(r"(^|\.)github\.com$|(^|\.)raw\.githubusercontent\.com$", hostname))
    if is_github_url and getattr(settings, "GITHUB_PROXY", None):
        strategies.append(("GitHub镜像站", f"{UrlUtils.standardize_base_url(settings.GITHUB_PROXY)}{url}", None))
    proxies = getattr(settings, "PROXY", None)
    if proxies:
        strategies.append(("系统代理", url, proxies))
    strategies.append(("直连", url, None))
    return strategies


class FontService:
    """管理封面插件的字体查找、下载、字符集回退和上传。"""

    def __init__(self, data_path: Path, plugin_dir: Path) -> None:
        self.data_path = data_path
        self.plugin_dir = plugin_dir
        self.font_dir = data_path / "fonts"
        self.font_dir.mkdir(parents=True, exist_ok=True)

    def search_dirs(self) -> List[Path]:
        """返回本地字体查找目录列表。"""
        dirs = [self.font_dir, self.plugin_dir.parent.parent / "fonts"]
        unique: List[Path] = []
        seen = set()
        for directory in dirs:
            key = str(directory)
            if key in seen:
                continue
            seen.add(key)
            if directory.is_dir():
                unique.append(directory)
        return unique

    def find_font_file(self, aliases: List[str], exts: List[str]) -> Optional[str]:
        """按别名和后缀匹配本地已有字体文件，跳过自定义下载文件。"""
        normalized_aliases = [item.lower() for item in aliases if item]
        normalized_compact = [re.sub(r"[\s_\-]+", "", item) for item in normalized_aliases]
        normalized_exts = [item.lower() for item in exts]
        for directory in self.search_dirs():
            candidates = sorted(directory.iterdir(), key=lambda p: p.name.lower())
            for font_file in candidates:
                if not font_file.is_file():
                    continue
                if font_file.suffix.lower() not in normalized_exts:
                    continue
                stem = font_file.stem.lower()
                if stem.endswith("_custom") or stem.startswith("uploaded_"):
                    continue
                name = font_file.name.lower()
                stem_compact = re.sub(r"[\s_\-]+", "", stem)
                name_compact = re.sub(r"[\s_\-]+", "", name)
                if any(
                    alias in stem or alias in name or compact in stem_compact or compact in name_compact
                    for alias, compact in zip(normalized_aliases, normalized_compact)
                ):
                    return str(font_file)
        return None

    def get_presets(
        self, *, resolve_files: bool = True
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Dict[str, Optional[str]], Dict[str, Optional[str]]]:
        """返回中英文字体预设选项及本地文件映射。"""
        items: List[Dict[str, str]] = []
        paths: Dict[str, Optional[str]] = {}
        exts = [".ttf", ".otf", ".woff2", ".woff"]
        for spec in FONT_SPECS:
            suffix = "" if spec["cjk"] else "（仅英文）"
            items.append({"title": f"{spec['title']}{suffix}", "value": spec["value"]})
            if spec["value"] == AUTO_FONT or not resolve_files:
                continue
            aliases = [*spec["aliases"], spec["value"].lower(), spec["title"].lower()]
            paths[spec["value"]] = self.find_font_file(aliases, exts)
        return items, list(items), paths, dict(paths)

    @staticmethod
    def detect_source(value: str) -> Optional[str]:
        """识别自定义字体输入是 URL 还是本地路径。"""
        value = (value or "").strip()
        if not value:
            return None
        if re.match(r"^https?://[^\s]+$", value, re.IGNORECASE):
            return "url"
        if os.path.isabs(value) or value.startswith((".", "~", "/")) or re.search(r"[\\/]", value):
            return "path"
        return None

    @staticmethod
    def file_extension_from_url(url: str, fallback_ext: str = ".ttf") -> str:
        """从下载 URL 中提取字体扩展名。"""
        try:
            path_part = urlparse(url).path
            if path_part:
                _, ext = os.path.splitext(os.path.basename(path_part))
                if ext.lower() in {".ttf", ".otf", ".woff", ".woff2", ".ttc"}:
                    return ext.lower()
        except Exception as error:
            logger.debug(f"解析字体 URL 扩展名失败 '{url}': {error}")
        return fallback_ext

    def download_safely(self, font_url: str, font_path: Path, retries: int = 1, timeout: int = 60) -> bool:
        """按策略安全下载字体并完成 FreeType 完整性验证。"""
        logger.info(f"开始下载字体（{timeout} 秒超时）: {font_url} -> {font_path}")
        network_helper = NetworkHelper(timeout=timeout, max_retries=retries)
        for strategy_name, target_url, strategy_proxies in download_strategies(font_url):
            temp_path = font_path.with_suffix(f".{secrets.token_hex(6)}.temp")
            try:
                if network_helper.download_file_sync(target_url, temp_path, proxies=strategy_proxies):
                    if validate_font_file(temp_path):
                        temp_path.replace(font_path)
                        logger.info(f"字体下载成功: 使用策略 {strategy_name}")
                        return True
                    logger.warning(f"策略 {strategy_name} 下载的字体文件验证失败")
                else:
                    logger.warning(f"策略 {strategy_name} 下载失败")
            except Exception as error:
                logger.warning(f"策略 {strategy_name} 下载出错: {error}")
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        logger.error(f"所有下载策略均失败，无法下载字体: {font_url}")
        return False

    def resolve_font(self, lang: str, preset: str, custom: str, slot: str) -> Optional[Path]:
        """解析字体文件：白名单本地路径 -> URL 下载 -> 内置预设 -> 备用字体。"""
        self.font_dir.mkdir(parents=True, exist_ok=True)
        source = self.detect_source(custom)
        if source == "path":
            safe_local = resolve_safe_local_font(custom, self.data_path, self.plugin_dir)
            if safe_local and validate_font_file(safe_local):
                logger.debug(f"{lang}字体: 使用本地安全路径 {safe_local}")
                return safe_local
            logger.warning(f"{lang}字体: 本地路径不在允许目录内或不是有效字体 {custom}")

        if source == "url":
            url = custom.strip()
            base_name = f"{slot}_custom"
        elif preset in FONT_FILES:
            url = FONT_BASE_URL + FONT_FILES[preset]
            base_name = preset
            _, _, paths, _ = self.get_presets()
            local = paths.get(preset)
            if local and validate_font_file(Path(local)):
                logger.debug(f"{lang}字体: 使用已有字体 {local}")
                return Path(local)
        else:
            return None

        target = self.font_dir / f"{base_name}{self.file_extension_from_url(url)}"
        hash_file = self.font_dir / f"{base_name}_url.hash"
        url_hash = hashlib.md5(url.encode("utf-8")).hexdigest()
        try:
            changed = not hash_file.exists() or hash_file.read_text(encoding="utf-8") != url_hash
        except Exception as error:
            logger.warning(f"读取字体哈希失败 {hash_file}: {error}")
            changed = True

        is_valid = validate_font_file(target)
        if not changed and is_valid:
            return target

        if self.download_safely(url, target):
            try:
                hash_file.write_text(url_hash, encoding="utf-8")
            except Exception as error:
                logger.warning(f"写入字体哈希失败 {hash_file}: {error}")
            return target

        if is_valid:
            logger.warning(f"下载失败，继续使用已有字体文件 {target}")
            return target
        fallback = FONT_FALLBACKS.get(preset) if source != "url" else None
        if fallback:
            return self._fallback_font(fallback, FONT_BASE_URL + FONT_FILES[fallback])
        return None

    def _fallback_font(self, preset: str, url: str) -> Optional[Path]:
        _, _, paths, _ = self.get_presets()
        local = paths.get(preset)
        if local and validate_font_file(Path(local)):
            logger.warning(f"默认字体不可用，改用备用字体 {preset}")
            return Path(local)
        target = self.font_dir / f"{preset}{self.file_extension_from_url(url)}"
        if self.download_safely(url, target):
            logger.warning(f"默认字体不可用，改用备用字体 {preset}")
            return target
        return None

    @staticmethod
    def font_supports_text(font_path: str | Path, text: str) -> bool:
        """判断字体是否完整支持标题中的中日韩字符，避免出现 .notdef 方框。"""
        characters = [char for char in str(text or "") if ord(char) >= 0x2E80][:16]
        if not characters:
            return True
        try:
            font = ImageFont.truetype(str(font_path), 48)
            missing = font.getmask("\U0010FFFF")
            missing_key = (missing.size, bytes(missing))
            return not any(
                (font.getmask(char).size, bytes(font.getmask(char))) == missing_key
                for char in characters
            )
        except Exception as error:
            logger.debug(f"检查字体字符集失败 {font_path}: {error}")
            return True

    def title_fonts(
        self,
        title: Tuple[str, str],
        spec: TypeSpec,
        *,
        zh_preset: str,
        en_preset: str,
        zh_custom: str,
        en_custom: str,
        zh_font_path: str,
        en_font_path: str,
    ) -> Optional[Tuple[str, str]]:
        """解析主副标题最终使用的字体路径，缺字时自动切到宽字库字体。"""
        main_text, sub_text = title
        own_main = bool(zh_custom) or zh_preset != AUTO_FONT
        own_sub = bool(en_custom) or en_preset != AUTO_FONT

        def preset_font(preset_key: str) -> Optional[str]:
            resolved = self.resolve_font("字体", preset_key, "", "style")
            return str(resolved) if resolved else None

        sub_font = (str(en_font_path) if en_font_path else None) if own_sub else preset_font(spec.sub_font)
        if own_main:
            main_font = str(zh_font_path) if zh_font_path else None
            if (
                zh_preset == "pangmen"
                and not zh_custom
                and sub_font
                and str(main_text or "").strip()
                and not is_cjk_text(main_text)
            ):
                main_font = sub_font
        else:
            main_preset = spec.main_font if is_cjk_text(main_text) else spec.main_font_latin
            main_font = preset_font(main_preset)

        if not main_font or not sub_font:
            return None

        if not self.font_supports_text(main_font, main_text):
            logger.warning(f"主标题字体不支持「{main_text}」，已自动回退到可用字体")
            main_font = next(
                (
                    font
                    for font in (sub_font, preset_font(spec.main_font), preset_font(WIDEST_FONT))
                    if font and self.font_supports_text(font, main_text)
                ),
                main_font,
            )
        if not self.font_supports_text(sub_font, sub_text):
            logger.info(f"副标题字体不支持「{sub_text}」，已自动回退到可用字体")
            sub_font = next(
                (
                    font
                    for font in (main_font, preset_font(spec.main_font), preset_font(WIDEST_FONT))
                    if font and self.font_supports_text(font, sub_text)
                ),
                sub_font,
            )
        return main_font, sub_font

    def clean_downloaded_fonts(self) -> int:
        """清理插件数据目录内下载的字体缓存。"""
        if not self.font_dir.exists():
            return 0
        removed = 0
        for entry in self.font_dir.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_file():
                    entry.unlink(missing_ok=True)
                    removed += 1
                elif entry.is_dir():
                    shutil.rmtree(entry)
                    removed += 1
            except Exception as error:
                logger.warning(f"清理字体失败 {entry}: {error}")
        logger.info(f"清理字体完成，共清理 {removed} 项")
        return removed

    def save_uploaded_font(self, raw: bytes, filename: str, slot: str = "zh") -> Path:
        """校验并保存用户从 Web/App 上传的自定义字体文件到字体目录（保留清晰原名，便于多字体浏览选择）。"""
        ext, content = validate_uploaded_font(raw, filename)
        raw_stem = Path(filename or "custom").stem
        safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_stem).strip(" ._")[:64] or "custom"
        self.font_dir.mkdir(parents=True, exist_ok=True)
        name_stem = safe_stem if safe_stem.lower().startswith("uploaded_") else f"uploaded_{safe_stem}"
        target = self.font_dir / f"{name_stem}{ext}"
        temp_path = self.font_dir / f".upload-{secrets.token_hex(8)}.tmp"
        try:
            temp_path.write_bytes(content)
            if not validate_font_file(temp_path):
                raise ValueError("字体校验未通过")
            temp_path.replace(target)
            return target
        finally:
            temp_path.unlink(missing_ok=True)
