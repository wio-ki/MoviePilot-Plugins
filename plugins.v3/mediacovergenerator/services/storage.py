"""
封面历史、缩略图缓存、本地预览与自定义素材存储服务。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import os
import re
import secrets
import shutil
import threading
from collections import OrderedDict, defaultdict
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from app.sdk.logging import logger
from app.plugins.mediacovergenerator.security import validate_uploaded_image
from app.plugins.mediacovergenerator.utils.preview_motion import prepare_lossless_motion

COVER_NAME_PATTERN = re.compile(
    r"^\d{4}(?:-\d{2}){5}(?:-\d{6}-(?P<owner>[0-9a-f]{16}))?(?:__(?P<library>.+))?\.(jpg|jpeg|png|gif|apng|webp)$",
    re.IGNORECASE,
)
THUMBNAIL_CACHE_SIZE = 256
HISTORY_PAGE_SIZE = 8


class CoverStorageService:
    """管理封面保存目录、缩略图 LRU 缓存、本地预览和自定义素材上传。"""

    def __init__(self, data_path: Path, plugin_dir: Path) -> None:
        self.data_path = data_path
        self.plugin_dir = plugin_dir
        self._thumbnail_cache: "OrderedDict[Tuple[Any, ...], bytes]" = OrderedDict()
        self._thumbnail_lock = threading.Lock()
        self._sanitize_log_cache: set[str] = set()
        self._styles_digest_cache: Optional[str] = None

    def sanitize_filename(self, filename: str) -> str:
        """将媒体库名称安全化为合法文件名片段。"""
        if not filename:
            return "unknown"
        safe_name = re.sub(r'[<>:"/\\|?*]', "_", filename).strip()
        if not safe_name:
            return "unknown"
        if safe_name.startswith("."):
            safe_name = "_" + safe_name[1:]
        if len(safe_name) > 100:
            safe_name = safe_name[:100]
        if safe_name != filename and filename not in self._sanitize_log_cache:
            self._sanitize_log_cache.add(filename)
            logger.debug(f"文件名安全化: '{filename}' -> '{safe_name}'")
        return safe_name

    @staticmethod
    def format_size(size_bytes: int) -> str:
        """把字节数格式化为易读大小字符串。"""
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

    @staticmethod
    def dir_size(directory: Path, pattern: Optional[re.Pattern] = None) -> int:
        """递归统计目录大小（可选按文件名正则过滤）。"""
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

    @staticmethod
    def cover_extension(image_base64: str) -> str:
        """按 base64 文件头推断图片后缀。"""
        for prefix, extension in (("R0lG", "gif"), ("UklG", "webp"), ("/9j/", "jpg")):
            if image_base64.startswith(prefix):
                return extension
        return "png"

    def saved_cover_dirs(self, covers_output: str = "") -> List[Path]:
        """返回扫描历史封面的目录列表（去重）。"""
        candidates: List[Path] = []
        if covers_output:
            candidates.append(Path(covers_output).expanduser())
        candidates.append(self.data_path / "output")
        unique: List[Path] = []
        seen = set()
        for directory in candidates:
            key = str(directory)
            if key in seen:
                continue
            seen.add(key)
            unique.append(directory)
        return unique

    def recent_cover_output_dir(self, covers_output: str = "") -> Path:
        if covers_output:
            return Path(covers_output).expanduser()
        return self.data_path / "output"

    def resolve_saved_cover_path(self, raw_name: str, covers_output: str = "") -> Optional[Path]:
        """只接受文件名，严格防止路径穿越，且必须符合插件生成的封面命名规则。"""
        raw_name = str(raw_name or "").strip()
        name = Path(raw_name).name
        if name != raw_name or "/" in name or "\\" in name or not COVER_NAME_PATTERN.fullmatch(name):
            return None
        for directory in self.saved_cover_dirs(covers_output):
            candidate = directory / name
            try:
                if candidate.is_file() and candidate.resolve().parent == directory.resolve():
                    return candidate
            except OSError:
                continue
        return None

    def list_saved_covers(self, covers_output: str = "") -> List[Dict[str, Any]]:
        """列出插件保存的所有历史封面（按修改时间倒序）。"""
        items: List[Dict[str, Any]] = []
        seen = set()
        for directory in self.saved_cover_dirs(covers_output):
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
                    "size": self.format_size(stat.st_size),
                })
        items.sort(key=lambda item: item["mtime_ts"], reverse=True)
        return items

    def thumbnail_bytes(
        self,
        file_path: Path,
        size: Tuple[int, int] = (320, 180),
        quality: int = 65,
    ) -> Optional[bytes]:
        """生成并 LRU 缓存历史封面的首帧 JPEG 缩略图。"""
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

    def thumbnail_data_url(
        self,
        file_path: Path,
        size: Tuple[int, int] = (320, 180),
        quality: int = 65,
    ) -> Optional[str]:
        data = self.thumbnail_bytes(file_path, size, quality)
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("utf-8") if data else None

    def save_image_to_local(
        self,
        image_base64: str,
        library_name: str,
        owner: str,
        *,
        covers_output: str = "",
        history_limit: int = 10,
    ) -> Optional[Path]:
        """原子写入生成的封面到本地历史目录，并按库保留最新若干张。"""
        temp_path = None
        try:
            local_path = self.recent_cover_output_dir(covers_output)
            local_path.mkdir(parents=True, exist_ok=True)
            safe_library = self.sanitize_filename(library_name) or "library"
            now = datetime.datetime.now()
            timestamp = now.strftime("%Y-%m-%d-%H-%M-%S")
            if owner:
                timestamp += f"-{now.microsecond:06d}-{owner}"
            ext = self.cover_extension(image_base64)
            file_path = local_path / f"{timestamp}__{safe_library}.{ext}"
            temp_path = local_path / f".mcg-{secrets.token_hex(12)}.tmp"
            with temp_path.open("xb") as tmp:
                tmp.write(base64.b64decode(image_base64, validate=True))
            temp_path.replace(file_path)
            logger.info(f"封面已保存到本地: {file_path}")
            self.trim_saved_cover_history(local_path, history_limit)
            return file_path
        except Exception as err:
            logger.error(f"保存封面到本地失败: {err}")
            return None
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)

    @staticmethod
    def trim_saved_cover_history(local_path: Path, history_limit: int) -> None:
        """按媒体库分别裁剪超出数量上限的历史封面。"""
        limit = max(1, min(100, int(history_limit or 10)))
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
        except Exception as error:
            logger.warning(f"清理历史封面失败: {error}")

    def extract_first_frame_jpeg(self, source_path: Path) -> Optional[Path]:
        """提取封面的高清首帧 JPEG（用于 V3 富媒体通知原图直发）。"""
        try:
            if source_path.suffix.lower() in (".jpg", ".jpeg", ".png"):
                return source_path
            notify_path = self.data_path / "preview" / "notify_latest.jpg"
            notify_path.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(source_path) as image:
                if getattr(image, "is_animated", False):
                    image.seek(0)
                image.convert("RGB").save(notify_path, format="JPEG", quality=90)
            return notify_path
        except Exception as error:
            logger.debug(f"提取通知首帧图失败 {source_path}: {error}")
            return None

    def clean_generated_images(self, covers_path: Optional[Path], covers_output: str = "") -> int:
        """清理插件自有素材/输出/预览缓存，以及自定义输出目录中插件生成的文件。"""
        removed = 0
        owned_dirs: List[Path] = [
            self.data_path / "covers",
            self.data_path / "output",
            self.data_path / "preview",
        ]
        if covers_path:
            owned_dirs.append(Path(covers_path))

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
                except Exception as error:
                    logger.warning(f"清理图片失败 {entry}: {error}")

        if covers_output:
            custom_dir = Path(covers_output).expanduser()
            if custom_dir.is_dir() and str(custom_dir.resolve()) not in handled:
                for entry in custom_dir.iterdir():
                    if not entry.is_file() or not COVER_NAME_PATTERN.match(entry.name):
                        continue
                    try:
                        entry.unlink(missing_ok=True)
                        removed += 1
                    except Exception as error:
                        logger.warning(f"清理图片失败 {entry}: {error}")

        with self._thumbnail_lock:
            self._thumbnail_cache.clear()
        logger.info(f"清理图片完成，共清理 {removed} 项")
        return removed

    def cache_sizes(self, covers_output: str = "") -> Tuple[str, str]:
        """返回 (封面与素材总大小, 字体缓存总大小) 的可读文案。"""
        image_bytes = sum(
            self.dir_size(self.data_path / name) for name in ("input", "output", "covers", "preview", "custom", "examples")
        )
        if covers_output:
            custom_dir = Path(covers_output).expanduser()
            if custom_dir.is_dir() and custom_dir.resolve() != (self.data_path / "output").resolve():
                image_bytes += self.dir_size(custom_dir, COVER_NAME_PATTERN)
        return self.format_size(image_bytes), self.format_size(self.dir_size(self.data_path / "fonts"))

    def cache_breakdown(self, covers_output: str = "", quota_mb: int = 256) -> Dict[str, Any]:
        """统计各子目录磁盘占用与配额比例，便于维护页展示与容量治理。"""
        output_bytes = self.dir_size(self.data_path / "output")
        if covers_output:
            custom_dir = Path(covers_output).expanduser()
            if custom_dir.is_dir() and custom_dir.resolve() != (self.data_path / "output").resolve():
                output_bytes += self.dir_size(custom_dir, COVER_NAME_PATTERN)
        preview_bytes = self.dir_size(self.data_path / "preview")
        input_bytes = self.dir_size(self.data_path / "input") + self.dir_size(self.data_path / "custom")
        fonts_bytes = self.dir_size(self.data_path / "fonts")
        examples_bytes = self.dir_size(self.data_path / "examples")
        total = output_bytes + preview_bytes + input_bytes + fonts_bytes + examples_bytes
        quota_bytes = max(0, int(quota_mb or 0)) * 1024 * 1024
        usage_pct = round(min(100.0, (total / quota_bytes) * 100.0), 1) if quota_bytes > 0 else 0.0
        return {
            "total_bytes": total,
            "total_text": self.format_size(total),
            "quota_mb": max(0, int(quota_mb or 0)),
            "usage_percent": usage_pct,
            "output": self.format_size(output_bytes),
            "preview": self.format_size(preview_bytes),
            "input": self.format_size(input_bytes),
            "fonts": self.format_size(fonts_bytes),
            "examples_cache": self.format_size(examples_bytes),
        }

    def deduplicate_examples_cache(self) -> int:
        """
        回收运行数据目录中与插件源码内置 `examples/` 重复的示例图冗余缓存及空版本子目录。
        """
        cache_root = self.data_path / "examples"
        builtin_dir = self.plugin_dir / "examples"
        if not cache_root.is_dir() or not builtin_dir.is_dir():
            return 0
        builtin_names = {p.name for p in builtin_dir.iterdir() if p.is_file()}
        removed = 0
        for root, _dirs, files in os.walk(cache_root, topdown=False):
            root_path = Path(root)
            for fname in files:
                if fname in builtin_names:
                    try:
                        (root_path / fname).unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
            if root_path != cache_root:
                try:
                    if not any(root_path.iterdir()):
                        root_path.rmdir()
                except OSError:
                    pass
        if removed:
            logger.info(f"已自动清理与内置示例重复的缓存文件 {removed} 项")
        return removed

    def enforce_disk_quota(self, max_cache_mb: int, covers_output: str = "") -> int:
        """
        按总磁盘容量上限对历史封面执行 LRU 淘汰（每库至少保留最新 1 张，不删除字体）。
        """
        quota_bytes = max(0, int(max_cache_mb or 0)) * 1024 * 1024
        if quota_bytes <= 0:
            return 0
        managed_dirs = ("output", "preview", "input", "covers", "examples")
        current_bytes = sum(self.dir_size(self.data_path / d) for d in managed_dirs)
        if covers_output:
            custom_dir = Path(covers_output).expanduser()
            if custom_dir.is_dir() and custom_dir.resolve() != (self.data_path / "output").resolve():
                current_bytes += self.dir_size(custom_dir, COVER_NAME_PATTERN)
        if current_bytes <= quota_bytes:
            return 0

        covers = self.list_saved_covers(covers_output)
        # 每库保留最新 1 张不被配额回收
        protected: set[str] = set()
        seen_libs: set[str] = set()
        for cov in covers:
            lib_key = cov.get("owner") or cov.get("library") or ""
            if lib_key not in seen_libs:
                seen_libs.add(lib_key)
                protected.add(str(cov["file"]))

        removed = 0
        for cov in reversed(covers):
            if current_bytes <= quota_bytes:
                break
            fpath: Path = cov["file"]
            if str(fpath) in protected:
                continue
            try:
                fsize = fpath.stat().st_size
                fpath.unlink(missing_ok=True)
                current_bytes = max(0, current_bytes - fsize)
                removed += 1
            except OSError:
                continue
        if removed:
            logger.info(f"已按磁盘配额（{max_cache_mb} MB）LRU 清理旧历史封面 {removed} 张")
        return removed

    def preview_root(self) -> Path:
        return self.data_path / "preview"

    def styles_digest(self) -> str:
        """计算风格源码摘要，判断本地预览是否在风格升级前生成。"""
        if not self._styles_digest_cache:
            hasher = hashlib.md5()
            for name in ("catalog.py", "covers.py", "extra_covers.py", "poster_covers.py", "typography.py", "quality.py", "framing.py", "faces.py"):
                try:
                    hasher.update((self.plugin_dir / "style" / name).read_bytes())
                except OSError:
                    pass
            self._styles_digest_cache = hasher.hexdigest()[:10]
        return self._styles_digest_cache

    @staticmethod
    def store_preview(folder: Path, index: int, image_base64: str) -> bool:
        """
        写入单款本地预览的静态首帧 JPEG 与动态图。

        - 若编码产物已为 Animated WebP，直接落盘 `style_{index}.webp`（免重复存 GIF，体积直降 >60%）；
        - 若编码产物为 GIF，转为动态 WebP 成功后自动删除冗余 GIF 原件，失败时保留 GIF 兜底。
        """
        raw = base64.b64decode(image_base64)
        with Image.open(BytesIO(raw)) as image:
            if getattr(image, "is_animated", False):
                image.seek(0)
            still = image.convert("RGB")
            still.save(folder / f"style_{index}.jpg", quality=88)
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            (folder / f"style_{index}.webp").write_bytes(raw)
        elif raw[:3] == b"GIF":
            source = folder / f"style_{index}.gif"
            source.write_bytes(raw)
            try:
                webp_out = prepare_lossless_motion(source)
                if webp_out and Path(webp_out).is_file() and Path(webp_out).stat().st_size > 0:
                    source.unlink(missing_ok=True)
            except (OSError, ValueError, RuntimeError) as error:
                logger.warning(f"预览：风格 {index} 的动图 WebP 缓存未生成，保留原 GIF：{error}")
        return True

    def uploaded_custom_root(self) -> Path:
        """存放通过 Web/App 上传的单库自定义素材根目录。"""
        return self.data_path / "custom"

    def library_custom_dir(self, library_name: str, *, ensure: bool = False) -> Path:
        """返回指定媒体库专属的上传素材子目录（按媒体库名称隔离）。"""
        target_dir = self.uploaded_custom_root() / self.sanitize_filename(library_name)
        if ensure:
            target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir

    def save_uploaded_material(self, library_name: str, raw: bytes, filename: str) -> Path:
        """将用户上传的自定义素材图片保存到该媒体库专属素材子目录。"""
        ext, content = validate_uploaded_image(raw, filename)
        target_dir = self.library_custom_dir(library_name, ensure=True)
        raw_stem = Path(filename or "material").stem
        safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_stem).strip(" ._")[:48] or "material"
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        target = target_dir / f"{safe_stem}_{stamp}_{secrets.token_hex(2)}{ext}"
        temp_path = target_dir / f".upload-{secrets.token_hex(6)}.tmp"
        try:
            temp_path.write_bytes(content)
            temp_path.replace(target)
            return target
        finally:
            temp_path.unlink(missing_ok=True)
