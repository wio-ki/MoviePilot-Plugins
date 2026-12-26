"""
动态封面工坊后台任务编排、并发预览、入库防抖、极空间重试与 WYSIWYG 实时单帧预览服务。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import random
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps

from app.schemas.types import NotificationType
from app.sdk.logging import logger
from app.sdk.media import MediaInfo

from app.plugins.mediacovergenerator.config_store import (
    get_cover_style_parts,
    optional_number,
    sanitize_rotate_styles,
    to_number,
    update_cover_history,
)
from app.plugins.mediacovergenerator.constants import (
    ALL_STYLES,
    ANIMATED_STYLES,
    LIVE_PREVIEW_SIZE,
    MIN_MONITOR_DELAY_SECONDS,
    MONITOR_PENDING_MAX,
    ONCE_JOB_MONITOR,
    PREVIEW_SIZE,
    STYLE_COUNT,
    style_label,
)
from app.plugins.mediacovergenerator.host_compat import build_rich_notification
from app.plugins.mediacovergenerator.models import LivePreviewRequest
from app.plugins.mediacovergenerator.services.ai_curator import AIAestheticCurator
from app.plugins.mediacovergenerator.services.selection_memory import RecentPicksStore, style_bucket
from app.plugins.mediacovergenerator.services.fonts import AUTO_FONT
from app.plugins.mediacovergenerator.services.media_source import (
    CONCURRENT_WORKERS,
    LIVE_TV_TYPE,
    MIXED_COLLECTION_TYPES,
    MIXED_FALLBACK_ITEM_TYPES,
    SELECTION_POOL_FACTOR,
    SELECTION_POOL_MAX,
    STALE_EPISODE_BATCHES,
    UNSUPPORTED_COLLECTION_TYPES,
    CandidateSelector,
    build_content_key,
    clear_numbered_images,
    collection_type_label,
    fetch_items_by_ids,
    get_server_adapter,
    resolve_builtin_library_profile,
    resolve_library_item_types,
    get_server_libraries,
    image_sets,
    parse_title_config,
    path_is_under,
    set_library_image,
)
from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, apply_overrides, style_info
from app.plugins.mediacovergenerator.style.covers import create_cover, render_single_frame
from app.plugins.mediacovergenerator.style.framing import ALT_SUFFIX, IMAGE_EXTENSIONS
from app.plugins.mediacovergenerator.style.quality import (
    CROP_DETAIL_STYLES,
    QUALITY_ALGO_VERSION,
    assess_base,
    attach_crop_fits,
    rank,
    save_crop_boxes,
    score_for_style,
)
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig
from app.plugins.mediacovergenerator.utils.performance_helper import memory_efficient_operation


class CoverOrchestrator:
    """负责封面生成、入库监控防抖、并发风格预览与单帧 WYSIWYG 渲染编排。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._ai_curator: Optional[AIAestheticCurator] = None
        self._recent_picks: Optional[RecentPicksStore] = None

    def _resolve_data_path(self) -> Optional[Path]:
        storage = getattr(self.plugin, "_storage", None)
        data_path = getattr(storage, "data_path", None)
        if data_path is None and hasattr(self.plugin, "get_data_path"):
            try:
                data_path = self.plugin.get_data_path()
            except Exception:
                data_path = None
        return Path(data_path) if data_path else None

    def _get_recent_picks(self) -> RecentPicksStore:
        if self._recent_picks is None:
            self._recent_picks = RecentPicksStore(data_path=self._resolve_data_path())
        return self._recent_picks

    def _get_ai_curator(self) -> Optional[AIAestheticCurator]:
        if not bool(getattr(self.plugin, "_ai_aesthetic", False)):
            return None
        if self._ai_curator is None:
            self._ai_curator = AIAestheticCurator(data_path=self._resolve_data_path())
        return self._ai_curator

    # ------------------------------------------------------------------
    # 后台任务启动与状态快照
    # ------------------------------------------------------------------

    def is_running(self) -> bool:
        p = self.plugin
        return p._update_lock.locked() or bool(p._task.get("running"))

    def start_generation(self, library: str = "", prepare=None, mode: str = "update") -> str:
        with self.plugin._generation_lock:
            return self._prepare_generation(library, prepare, mode)

    def _prepare_generation(self, library: str, prepare, mode: str) -> str:
        p = self.plugin
        if not p._enabled:
            return "插件未启用，请先在设置页启用插件并保存"
        if not p._selected_servers:
            return "未选择媒体服务器，请先在设置页选择并保存"
        if not p._servers:
            p._refresh_missing_servers()
        if not p._servers:
            return "已保存媒体服务器选择，但暂不可用，请检查 MoviePilot 媒体服务器设置"
        if self.is_running():
            return "已有封面生成任务正在运行"
        if prepare:
            prepare()
        p._event.clear()
        task = {"running": True, "total": 0, "done": 0, "current": ""}
        p._task = task
        p._publish_event("task_state")
        try:
            threading.Thread(
                target=self._run_in_background,
                args=((library or "").strip() or None, task, mode),
                name=f"{p._instance_id()}-Worker",
                daemon=True,
            ).start()
        except Exception:
            p._task = {"running": False}
            p._publish_event("task_state")
            raise
        logger.info(f"【MediaCoverGenerator】已启动后台生成，风格: {p._cover_style}，媒体库: {library or '全部'}")
        return ""

    def _run_in_background(self, library_key: Optional[str], task: Dict[str, Any], mode: str) -> None:
        p = self.plugin
        try:
            self.update_all_libraries(library_key=library_key, mode=mode)
        except Exception as error:
            logger.error(f"【MediaCoverGenerator】后台生成失败: {error}", exc_info=True)
        finally:
            if p._task is task:
                p._task = {"running": False}
                p._publish_event("task_state")

    def start_preview(self, library: str = "") -> Tuple[bool, str]:
        p = self.plugin
        with p._generation_lock:
            if not p._enabled:
                return False, "插件未启用，请先在设置页启用插件并保存"
            if not p._servers:
                p._refresh_missing_servers()
            if not p._servers:
                return False, "媒体服务器连接信息为空，请检查设置并保存后重试"
            if self.is_running():
                return False, "已有封面生成任务正在运行"
            p._event.clear()
            task = {"running": True, "total": STYLE_COUNT, "done": 0, "current": "准备预览素材"}
            p._task = task
            p._publish_event("task_state")
            try:
                threading.Thread(
                    target=self._run_preview,
                    args=((library or "").strip(), task),
                    name=f"{p._instance_id()}-Preview",
                    daemon=True,
                ).start()
            except Exception:
                p._task = {"running": False}
                p._publish_event("task_state")
                raise
        return True, "预览正在后台生成，不会改动媒体库封面"

    # ------------------------------------------------------------------
    # 风格轮换
    # ------------------------------------------------------------------

    @staticmethod
    def _next_rotation_index(current_index: int, pool: List[int]) -> int:
        """按自定义顺序轮换列表计算下一款风格编号；pool 为空时按 1..STYLE_COUNT 全量依次循环。"""
        if not pool:
            return current_index % STYLE_COUNT + 1
        if current_index in pool:
            return pool[(pool.index(current_index) + 1) % len(pool)]
        return pool[0]

    def rotate_styles_once(self) -> Tuple[str, int]:
        p = self.plugin
        global_pool = sanitize_rotate_styles(getattr(p, "_rotate_styles", None))
        old_variant, old_index = p._get_cover_style_parts()
        next_index = self._next_rotation_index(old_index, global_pool)
        p._cover_style = f"{old_variant}_{next_index}"
        p._cover_style_base = f"static_{next_index}"
        p._cover_style_variant = old_variant
        p._update_config()

        styles: Dict[str, str] = {}
        rotated_libs = 0
        custom_pool_libs = 0
        skipped_locked = 0
        candidate_keys = list(p._library_styles.keys())
        for ov_key, ov_val in (getattr(p, "_library_overrides", None) or {}).items():
            if isinstance(ov_val, dict) and sanitize_rotate_styles(ov_val.get("rotate_styles")) and ov_key not in p._library_styles:
                candidate_keys.append(ov_key)

        for key in candidate_keys:
            existing_style = p._library_styles.get(key)
            ov = p._get_library_override(key)
            if ov.get("locked"):
                if existing_style:
                    styles[key] = existing_style
                skipped_locked += 1
                continue
            lib_pool = sanitize_rotate_styles(ov.get("rotate_styles"))
            if lib_pool:
                custom_pool_libs += 1
                if existing_style:
                    own_variant, own_index = get_cover_style_parts(existing_style)
                    next_lib_index = self._next_rotation_index(own_index, lib_pool)
                else:
                    own_variant = old_variant
                    next_lib_index = (
                        self._next_rotation_index(old_index, lib_pool) if old_index in lib_pool else lib_pool[0]
                    )
                styles[key] = f"{own_variant}_{next_lib_index}"
                rotated_libs += 1
            elif existing_style:
                own_variant, own_index = get_cover_style_parts(existing_style)
                styles[key] = f"{own_variant}_{self._next_rotation_index(own_index, global_pool)}"
                rotated_libs += 1

        p.save_data("library_styles", styles)
        p._library_styles = styles
        pool_desc = f"按序 {len(global_pool)} 款 {'→'.join(f'{i:02d}' for i in global_pool)}" if global_pool else f"全量 01-{STYLE_COUNT:02d}"
        custom_desc = f"（含 {custom_pool_libs} 个独立池库）" if custom_pool_libs else ""
        lock_desc = f"，跳过 {skipped_locked} 个锁定库" if skipped_locked else ""
        logger.info(
            f"轮换风格（{pool_desc}）：默认使用「{style_info(next_index).name}」，"
            f"{rotated_libs} 个媒体库各进一款{custom_desc}{lock_desc}"
        )
        return p._cover_style, next_index

    # ------------------------------------------------------------------
    # 入库监控防抖、批量按库合并与防卡死保护
    # ------------------------------------------------------------------

    def _effective_monitor_delay(self) -> int:
        return max(MIN_MONITOR_DELAY_SECONDS, min(3600, int(getattr(self.plugin, "_delay", 60) or 60)))

    def _arm_monitor_timer(self, delay_seconds: float) -> None:
        """滑动窗口防抖：每次新入库事件重置单一定时器，杜绝批量入库时并发线程风暴。"""
        p = self.plugin
        safe_delay = max(float(MIN_MONITOR_DELAY_SECONDS), float(delay_seconds))
        with p._monitor_lock:
            if p._monitor_fallback_timer is not None:
                p._monitor_fallback_timer.cancel()
                p._monitor_fallback_timer = None
        if p._schedule_once_job(
            ONCE_JOB_MONITOR,
            p._run_monitor_flush,
            "动态封面工坊入库合并刷新",
            delay_seconds=safe_delay,
        ):
            return
        with p._monitor_lock:
            if p._monitor_fallback_timer is not None:
                p._monitor_fallback_timer.cancel()
            timer = threading.Timer(safe_delay, p._run_monitor_flush)
            timer.name = f"{p._instance_id()}-MonitorDebounce"
            timer.daemon = True
            p._monitor_fallback_timer = timer
            timer.start()

    def schedule_monitor(self, key: str, event_spec: Any) -> None:
        p = self.plugin
        eff_delay = self._effective_monitor_delay()
        with p._monitor_lock:
            if key in p._monitor_pending:
                del p._monitor_pending[key]
            p._monitor_pending[key] = event_spec
            while len(p._monitor_pending) > MONITOR_PENDING_MAX:
                oldest = next(iter(p._monitor_pending))
                del p._monitor_pending[oldest]
            pending_count = len(p._monitor_pending)
        if pending_count == 1 or pending_count % 10 == 0 or pending_count == MONITOR_PENDING_MAX:
            logger.info(f"入库防抖合并：将在静默 {eff_delay} 秒后统一刷新受影响媒体库（当前已合并 {pending_count} 项）")
        else:
            logger.debug(f"入库防抖合并：已合并 {pending_count} 项，重置静默计时 {eff_delay} 秒")
        self._arm_monitor_timer(eff_delay)

    def _resolve_event_to_library(
        self,
        spec: Dict[str, Any],
        libs_cache: Dict[str, List[Dict[str, Any]]],
        sync_state: Dict[str, bool],
    ) -> Optional[Tuple[str, Any, Dict[str, Any], Any, str]]:
        """将单条入库事件解析为 (server, service, library, item_id, lib_key)；整批最多触发一次 mschain.sync()。"""
        p = self.plugin
        kind = spec.get("kind")
        server = ""
        item_id: Any = None
        iteminfo: Any = None
        title_year = ""

        if kind == "transfer":
            mediainfo: MediaInfo = spec["mediainfo"]
            title_year = mediainfo.title_year
            existsinfo = p.mschain.media_exists(mediainfo=mediainfo)
            if (not existsinfo or not existsinfo.itemid) and not sync_state["synced"]:
                sync_state["synced"] = True
                p.mschain.sync()
                existsinfo = p.mschain.media_exists(mediainfo=mediainfo)
            if not existsinfo or not existsinfo.itemid:
                logger.warning(f"{title_year} 暂未在媒体服务器就绪，跳过本次入库刷新（可适当调大入库更新延迟）")
                return None
            server = existsinfo.server
            item_id = existsinfo.itemid
            iteminfo = p.mschain.iteminfo(server=server, item_id=item_id)
        elif kind == "webhook":
            server = str(spec.get("server") or "")
            item_id = spec.get("item_id")
            iteminfo = p.mschain.iteminfo(server=server, item_id=item_id)
            title_year = spec.get("item_name") or getattr(iteminfo, "name", None) or str(item_id)
        else:
            return None

        if not iteminfo or not server:
            return None
        service = (p._servers or {}).get(server)
        adapter = get_server_adapter(service) if service else None
        if not service or not adapter:
            return None

        if server not in libs_cache:
            libs_cache[server] = get_server_libraries(service) or []
        libraries = libs_cache[server]

        library = None
        if libraries:
            item_library_id = (
                iteminfo.get("library") or iteminfo.get("LibraryId")
                if isinstance(iteminfo, dict)
                else getattr(iteminfo, "library", None)
            )
            if item_library_id:
                library = next((c for c in libraries if str(adapter.library_id(c)) == str(item_library_id)), None)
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
                        if c.get("Locations") and any(path_is_under(item_path, loc) for loc in c.get("Locations", []))
                    ),
                    None,
                )
        if not library:
            logger.warning(f"找不到 {title_year} 所在媒体库")
            return None

        library_id = adapter.library_id(library)
        lib_key = f"{server}-{library_id}"
        return server, service, library, item_id, lib_key

    def flush_monitor(self) -> None:
        """两阶段合并刷新：先按媒体库去重（整批最多同步一次媒体库），再串行逐库各更新一次，杜绝批量入库卡死。"""
        p = self.plugin
        if not p._enabled or not p._transfer_monitor:
            with p._monitor_lock:
                p._monitor_pending.clear()
            return
        if not p._monitor_flush_lock.acquire(blocking=False):
            return

        eff_delay = self._effective_monitor_delay()
        rearm_delay: Optional[float] = None
        try:
            if p._update_lock.locked():
                with p._monitor_lock:
                    has_pending = bool(p._monitor_pending)
                if has_pending:
                    logger.info("当前已有封面任务运行中，延后执行入库合并刷新")
                    rearm_delay = max(15, eff_delay)
                return

            with p._monitor_lock:
                pending_items = list(p._monitor_pending.items())
                p._monitor_pending.clear()
                if p._monitor_fallback_timer is not None:
                    p._monitor_fallback_timer.cancel()
                    p._monitor_fallback_timer = None
            if not pending_items:
                return

            # 阶段一：批量解析并按 (server, library_id) 合并去重
            libs_cache: Dict[str, List[Dict[str, Any]]] = {}
            sync_state = {"synced": False}
            old_history = p.get_data("cover_history") or []
            latest_by_lib: Dict[Tuple[str, str], str] = {}
            latest_ts_by_lib: Dict[Tuple[str, str], float] = {}
            for entry in old_history:
                if not isinstance(entry, dict) or entry.get("timestamp") is None:
                    continue
                hk = (str(entry.get("server")), str(entry.get("library_id")))
                ts = float(entry.get("timestamp", 0))
                if ts >= latest_ts_by_lib.get(hk, -1.0):
                    latest_ts_by_lib[hk] = ts
                    latest_by_lib[hk] = str(entry.get("item_id"))

            now_mono = time.monotonic()
            cooldown_sec = max(30, eff_delay)
            targets: Dict[Tuple[str, str], Tuple[Any, Dict[str, Any], Any, str]] = {}

            for _key, spec in pending_items:
                if not p._enabled or not p._transfer_monitor:
                    return
                if not isinstance(spec, dict):
                    continue
                try:
                    resolved = self._resolve_event_to_library(spec, libs_cache, sync_state)
                except Exception as error:
                    logger.error(f"入库监控解析事件失败: {error}", exc_info=True)
                    continue
                if not resolved:
                    continue
                server, service, library, item_id, lib_key = resolved
                adapter = get_server_adapter(service)
                library_id = str(adapter.library_id(library)) if adapter else ""
                update_key = (server, library_id)
                if update_key in targets or update_key in p._current_updating_items:
                    continue
                if p._include_libraries and lib_key not in p._include_libraries:
                    continue
                if p._get_library_override(lib_key).get("locked"):
                    logger.info(f"媒体库 {server}：{library['Name']} 封面已锁定，跳过入库自动更新")
                    continue
                last_done = p._monitor_lib_last_updated.get(update_key, 0.0)
                if last_done and (now_mono - last_done) < cooldown_sec:
                    logger.info(
                        f"媒体库 {server}：{library['Name']} 刚刚完成入库刷新（冷却 {cooldown_sec}s 内），跳过重复生成"
                    )
                    continue
                if latest_by_lib.get(update_key) == str(item_id):
                    continue
                targets[update_key] = (service, library, item_id, lib_key)

            if not targets:
                return

            # 阶段二：获取全局生成锁，按去重后的媒体库逐一刷新一次
            if not p._update_lock.acquire(blocking=False):
                with p._monitor_lock:
                    for k, v in pending_items:
                        if k not in p._monitor_pending and len(p._monitor_pending) < MONITOR_PENDING_MAX:
                            p._monitor_pending[k] = v
                rearm_delay = max(15, eff_delay)
                return

            total = len(targets)
            logger.info(f"入库合并完成：{len(pending_items)} 条入库事件已合并为 {total} 个媒体库，开始逐库刷新封面")
            p._event.clear()
            p._task = {"running": True, "total": total, "done": 0, "current": "入库自动更新", "library": ""}
            p._publish_event("task_state")
            try:
                for idx, (update_key, (service, library, item_id, lib_key)) in enumerate(targets.items(), start=1):
                    if p._event.is_set() or not p._enabled or not p._transfer_monitor:
                        break
                    server, library_id = update_key
                    p._monitor_sort = "DateCreated"
                    run_style = p._library_style(lib_key)
                    p._run_style = run_style
                    p._current_updating_items.add(update_key)
                    p._task = {
                        "running": True,
                        "total": total,
                        "done": idx - 1,
                        "current": f"{server}：{library['Name']}（入库更新）",
                        "library": library["Name"],
                    }
                    p._publish_event("task_state")
                    p._failure_reason = ""
                    outcome, message = "failed", "入库更新中断"
                    try:
                        outcome, message, _saved = self.update_library(service, library, mode="auto")
                        if outcome == "uploaded":
                            update_cover_history(p, server=server, library_id=library_id, item_id=item_id)
                        if outcome in ("uploaded", "skipped"):
                            p._monitor_lib_last_updated[update_key] = time.monotonic()
                    except Exception as error:
                        logger.error(f"入库监控更新媒体库 {library['Name']} 失败: {error}", exc_info=True)
                        outcome, message = "failed", str(error)
                    finally:
                        if outcome == "failed":
                            lib_type = str(library.get("CollectionType") or "").strip().lower()
                            logger.warning(
                                f"入库监控更新媒体库 {server}：{library['Name']}"
                                f"（类型：{collection_type_label(lib_type)}）失败：{message or '未知原因'}"
                            )
                        self.record_library_result(server, library_id, library["Name"], outcome, message, run_style)
                        p._monitor_sort = ""
                        p._run_style = None
                        p._current_updating_items.discard(update_key)
                        p._task["done"] = idx
                        p._publish_event("task_state")
            finally:
                p._monitor_sort = ""
                p._run_style = None
                p._task = {"running": False}
                p._event.clear()
                p._update_lock.release()
                p._publish_event("task_state")
        finally:
            p._monitor_flush_lock.release()
            with p._monitor_lock:
                has_more = bool(p._monitor_pending)
            if has_more and p._enabled and p._transfer_monitor:
                self._arm_monitor_timer(rearm_delay if rearm_delay is not None else self._effective_monitor_delay())

    # ------------------------------------------------------------------
    # 批量更新与 V3 富媒体通知
    # ------------------------------------------------------------------

    def record_library_result(
        self, server: str, library_id: Any, library_name: str, outcome: str, message: str, style: str
    ) -> None:
        p = self.plugin
        try:
            status_map = p.get_data("library_status") or {}
            if not isinstance(status_map, dict):
                status_map = {}
            variant, index = get_cover_style_parts(style)
            status_map[f"{server}-{library_id}"] = {
                "ok": outcome == "uploaded",
                "outcome": outcome,
                "name": library_name,
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                "style": style_label(index, variant),
                "message": message,
            }
            p.save_data("library_status", status_map)
        except Exception as error:
            logger.debug(f"记录媒体库生成结果失败: {error}")

    def update_all_libraries(
        self, library_key: Optional[str] = None, send_notification: bool = True, mode: str = "update"
    ) -> str:
        p = self.plugin
        if not p._enabled:
            logger.warning("跳过封面更新：插件未启用")
            return "插件未启用"
        if not p._servers:
            p._refresh_missing_servers()
        if not p._servers:
            logger.warning("跳过封面更新：未配置媒体服务器或所选服务器暂不可用")
            return "未配置媒体服务器"
        if not p._update_lock.acquire(blocking=False):
            logger.warning("跳过封面更新：已有媒体库封面更新任务正在执行")
            return "已有媒体库封面更新任务正在执行"

        if not p._task.get("running"):
            p._event.clear()
        default_style = p._cover_style
        library_styles = dict(p._library_styles)
        p._run_style = default_style
        p._task = {"running": True, "total": 0, "done": 0, "current": ""}
        counts = {"uploaded": 0, "failed": 0, "local": 0, "skipped": 0}
        stopped = False
        latest_saved_path: Optional[Path] = None
        detail_entries: List[Tuple[str, str]] = []
        failed_details: List[str] = []
        # 批量更新多库时记录本批次已用条目，避免共享片源库（如电影/4K/合集）在首帧撞图，单库更新保持空表
        self._batch_lead_counts: Optional[Dict[str, int]] = {} if not library_key else None
        self._batch_any_counts: Optional[Dict[str, int]] = {} if not library_key else None

        try:
            targets = []
            for server, service in p._servers.items():
                adapter = get_server_adapter(service)
                libraries = get_server_libraries(service)
                for library in libraries or []:
                    library_id = adapter.library_id(library)
                    key = f"{server}-{library_id}"
                    if library_key:
                        if key != library_key:
                            continue
                    elif not p._in_batch(key, library.get("CollectionType")):
                        continue
                    targets.append((server, service, library, library_id, key))

            p._task["total"] = len(targets)
            p._publish_event("task_state")

            for server, service, library, library_id, key in targets:
                if p._event.is_set():
                    stopped = True
                    break
                if not library_key and p._get_library_override(key).get("locked"):
                    counts["skipped"] += 1
                    self.record_library_result(
                        server, library_id, library["Name"], "skipped", "封面已锁定，跳过批量更新", p._library_style(key)
                    )
                    p._task["done"] = sum(counts.values())
                    p._publish_event("task_state")
                    continue

                p._task["current"] = f"{server}：{library['Name']}"
                p._publish_event("task_state")
                p._failure_reason = ""
                p._run_style = library_styles.get(key) or default_style
                saved_path: Optional[Path] = None
                try:
                    outcome, message, saved_path = self.update_library(service, library, mode=mode)
                except Exception as error:
                    logger.error(f"媒体库 {server}：{library['Name']} 更新异常: {error}", exc_info=True)
                    outcome, message = "failed", str(error)
                if p._event.is_set() and outcome == "failed":
                    stopped = True
                    break
                if saved_path:
                    latest_saved_path = saved_path
                self.record_library_result(server, library_id, library["Name"], outcome, message, p._run_style)
                counts[outcome] += 1
                p._task["done"] = sum(counts.values())
                p._publish_event("task_state")
                if outcome == "failed":
                    variant, style_idx = get_cover_style_parts(p._run_style)
                    lib_type = str(library.get("CollectionType") or "").strip().lower()
                    reason = message or "未知原因"
                    logger.warning(
                        f"媒体库 {server}：{library['Name']}"
                        f"（类型：{collection_type_label(lib_type)}，风格：{style_label(style_idx, variant)}）"
                        f"封面更新失败：{reason}"
                    )
                    failed_details.append(f"{library['Name']}（{reason}）")
                elif outcome == "skipped" and message:
                    logger.info(f"媒体库 {server}：{library['Name']} 已跳过：{message}")
                elif outcome == "local" and message:
                    logger.info(f"媒体库 {server}：{library['Name']} 仅本地保存：{message}")
                status_icon = {"uploaded": "✅", "local": "💾", "skipped": "⏭️", "failed": "❌"}.get(outcome, "•")
                detail_entries.append((f"{status_icon} {library['Name']}", message or "已更新"))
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
            if failed_details:
                logger.warning(f"失败媒体库明细（共 {len(failed_details)} 个）：{'；'.join(failed_details)}")
            try:
                p.save_data(
                    "last_run",
                    {"time": datetime.datetime.now().strftime("%m-%d %H:%M"), "message": tips},
                )
            except Exception:
                pass
            if p._max_cache_mb > 0:
                try:
                    p._storage.enforce_disk_quota(p._max_cache_mb, p._covers_output or "")
                except Exception as error:
                    logger.debug(f"执行缓存容量配额清理失败：{error}")
            p._monitor_sort = ""
            p._run_style = None
            self._batch_lead_counts = None
            self._batch_any_counts = None
            p._current_updating_items.clear()
            p._event.clear()
            p._task = {"running": False}
            p._update_lock.release()
            p._publish_event("task_state")

        if send_notification and p._notify:
            self._send_rich_notification(
                tips,
                detail_entries,
                latest_saved_path,
                counts=counts,
                failed_details=failed_details,
                default_style=default_style,
            )
        return tips

    def _send_rich_notification(
        self,
        summary: str,
        detail_entries: List[Tuple[str, str]],
        latest_saved_path: Optional[Path],
        *,
        counts: Optional[Dict[str, int]] = None,
        failed_details: Optional[List[str]] = None,
        default_style: str = "",
    ) -> None:
        """结合 V3.3+ `NotificationContent` / `notice_type` / `template_vars` 与 `native_image=True` 发送富媒体通知。"""
        p = self.plugin
        lines = [f"{name}：{msg}" for name, msg in detail_entries[:10]]
        body = summary
        if lines:
            body += "\n" + "\n".join(lines)
            if len(detail_entries) > 10:
                body += f"\n…等共 {len(detail_entries)} 个媒体库"

        sections: List[Tuple[Optional[str], Optional[str]]] = []
        collapse_details = len(detail_entries) > 4
        if detail_entries:
            if collapse_details:
                # 媒体库较多时按官方 FAQ #23 合并为可折叠明细块（Telegram 渲染为 <blockquote expandable>），防刷屏
                detail_lines = [f"{name}：{msg}" for name, msg in detail_entries[:18]]
                if len(detail_entries) > 18:
                    detail_lines.append(f"…其余 {len(detail_entries) - 18} 个媒体库已处理")
                sections.append(("媒体库明细", "\n".join(detail_lines)))
            else:
                sections.append(("媒体库明细", None))
                for name, msg in detail_entries:
                    sections.append((name, msg))

        c = counts or {}
        uploaded_cnt = int(c.get("uploaded") or 0)
        failed_cnt = int(c.get("failed") or 0)
        local_cnt = int(c.get("local") or 0)
        skipped_cnt = int(c.get("skipped") or 0)
        variant, style_idx = get_cover_style_parts(default_style or p._cover_style)
        style_text = style_label(style_idx, variant)
        fields: List[Tuple[str, str, bool]] = [
            ("成功更新", f"{uploaded_cnt} 个", False),
            ("失败数量" if failed_cnt else "默认风格", f"{failed_cnt} 个" if failed_cnt else style_text, False),
        ]
        if failed_cnt:
            fields.append(("默认风格", style_text, False))
        if local_cnt:
            fields.append(("仅本地保存", f"{local_cnt} 个", False))
        if skipped_cnt:
            fields.append(("已跳过", f"{skipped_cnt} 个", False))

        notice_type = "cover_failed" if failed_cnt > 0 else "cover_batch_done"
        footer = "动态封面工坊 · 异常提醒" if failed_cnt > 0 else "动态封面工坊 · 自动更新"
        rich_content = build_rich_notification(
            "动态封面工坊",
            summary,
            sections,
            fields=fields,
            footer=footer,
            collapsed_details=collapse_details,
        )
        preview_img = p._storage.extract_first_frame_jpeg(latest_saved_path) if latest_saved_path else None
        extra_kwargs: Dict[str, Any] = {
            "notice_type": notice_type,
            "template_vars": {
                "summary": summary,
                "uploaded": uploaded_cnt,
                "failed": failed_cnt,
                "local": local_cnt,
                "skipped": skipped_cnt,
                "style": style_text,
                "failed_libraries": "；".join((failed_details or [])[:6]),
            },
        }
        if rich_content is not None:
            extra_kwargs["rich_content"] = rich_content
        base_kwargs: Dict[str, Any] = {
            "mtype": NotificationType.Plugin,
            "title": "动态封面工坊",
            "text": body,
        }
        if preview_img and preview_img.is_file():
            base_kwargs["image"] = preview_img
            base_kwargs["native_image"] = True
        try:
            p.post_message(**base_kwargs, **extra_kwargs)
        except TypeError:
            # 兼容不支持 notice_type / template_vars 的旧版 MoviePilot 宿主
            fallback_kwargs = {"rich_content": rich_content} if rich_content is not None else {}
            try:
                p.post_message(**base_kwargs, **fallback_kwargs)
            except Exception as error:
                logger.warning(f"发送封面更新通知失败: {error}")
        except Exception as error:
            logger.warning(f"发送封面更新通知失败: {error}")

    # ------------------------------------------------------------------
    # 单库生成与极空间容错策略
    # ------------------------------------------------------------------

    @staticmethod
    def cover_owner(service: Any, library_id: Any) -> str:
        identity = [service.name, getattr(service.instance, "_host", ""), str(library_id)]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]

    def _zspace_upload_state(self, service: Any):
        p = self.plugin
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
        state = p.get_data(key) or {}
        if not isinstance(state, dict) or state.get("signature") != signature or not isinstance(state.get("libraries"), list):
            state = {"signature": signature, "libraries": []}
            p.save_data(key, state)
        return key, state

    def _retry_cover(self, service: Any, library: Dict[str, Any]) -> Optional[Path]:
        p = self.plugin
        owner = self.cover_owner(service, library["Id"])
        name = p._storage.sanitize_filename(library["Name"])
        covers = p._storage.list_saved_covers(p._covers_output or "")
        for cover in covers:
            if cover["owner"] == owner:
                return p._storage.resolve_saved_cover_path(cover["name"], p._covers_output or "")
        try:
            configs = p.mediaserver_helper.get_configs(include_disabled=True)
        except Exception:
            return None
        if set(configs) != {service.name}:
            return None
        matches = [item for item in p._all_libraries if p._storage.sanitize_filename(item["library"]) == name]
        if len(matches) == 1 and matches[0]["value"] == f"{service.name}-{library['Id']}":
            for cover in covers:
                if not cover["owner"] and cover["library"] == name:
                    return p._storage.resolve_saved_cover_path(cover["name"], p._covers_output or "")
        return None

    def _confirm_zspace_404(self, service: Any, library_id: Any, key: str, state: Dict[str, Any]) -> None:
        if str(library_id) in state["libraries"]:
            return
        try:
            adapter = get_server_adapter(service)
            url = f"{adapter.api_root()}Items/{library_id}/Images/Primary?maxWidth=8&api_key=[APIKEY]"
            res = service.instance.get_data(url=url)
            if res is not None and res.status_code == 200 and res.content:
                if res.headers.get("Content-Type", "").lower().startswith("image/"):
                    self.plugin.save_data(key, {**state, "libraries": [*state["libraries"], str(library_id)]})
        except Exception:
            pass

    def update_library(self, service: Any, library: Dict[str, Any], mode: str = "update") -> Tuple[str, str, Optional[Path]]:
        p = self.plugin
        p._pending_history = []
        adapter = get_server_adapter(service)
        library_id = adapter.library_id(library)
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
                if mode == "scheduled" and p._zspace_scheduled_local:
                    mode = "local"
                else:
                    return "skipped", "已跳过生成：极空间封面上传曾返回 404，可仅生成本地动图或重试上传", None

        if saved:
            image_data = base64.b64encode(saved.read_bytes()).decode("ascii")
        else:
            if mode == "local":
                _, index = get_cover_style_parts(p._run_style or p._cover_style)
                p._run_style = f"animated_{index}"
                if not shutil.which("ffmpeg"):
                    return "failed", "生成动图需要 ffmpeg", None
            try:
                self.prepare_user_fonts()
            except Exception as error:
                logger.warning(f"初始化字体失败，将尝试继续生成：{error}")
            image_data = self._build_library_image(service, library)
            if not image_data:
                return "failed", p._failure_reason or "封面生成失败", None
            if mode == "local" and not (image_data.startswith("R0lG") or image_data.startswith("UklG")):
                return "failed", "未能生成动图，请检查动图编码日志", None
            if mode == "local" or p._save_recent_covers:
                owner = self.cover_owner(service, library_id) if is_zspace else ""
                saved = p._storage.save_image_to_local(
                    image_data,
                    library["Name"],
                    owner,
                    covers_output=p._covers_output or "",
                    history_limit=p._covers_history_limit_per_library,
                )

        if mode == "local":
            if saved:
                return "local", f"动图已保存到 {saved}", saved
            return "failed", "动图已生成，但写入本地失败", None

        ext = p._storage.cover_extension(image_data)
        status, reason = set_library_image(service, library, image_data, ext)
        if status not in (200, 204):
            p._failure_reason = reason
            if is_zspace and status == 404:
                self._confirm_zspace_404(service, library_id, z_key, z_state)
            detail = f"；成品已保存到 {saved}" if saved else ""
            return "failed", (reason or "上传失败") + detail, saved

        if is_zspace and missing and (mode == "retry" or str(library_id) in missing):
            p.save_data(z_key, {**z_state, "libraries": []})
        for item_id in reversed(p._pending_history):
            update_cover_history(p, server=service.name, library_id=library_id, item_id=item_id)
        p._pending_history = []
        return "uploaded", "", saved

    def find_library(self, library_key: str):
        p = self.plugin
        fallback = None
        for server, service in (p._servers or {}).items():
            adapter = get_server_adapter(service)
            for library in get_server_libraries(service) or []:
                library_id = adapter.library_id(library)
                key = f"{server}-{library_id}"
                if library_key and key == library_key:
                    return service, library
                if not fallback and p._in_batch(key, library.get("CollectionType")):
                    fallback = (service, library)
        return None if library_key else fallback

    # ------------------------------------------------------------------
    # 16 款本地风格预览（单次拉池 + 逐款毫秒重排 + 并集去重下载 + 受控并发）
    # ------------------------------------------------------------------

    @staticmethod
    def _link_or_copy(src: Path, dst: Path) -> None:
        """优先用硬链接共享 inode（零拷贝且命中 faces.py LRU 缓存），跨分区时自动退回 copy2。"""
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def _stage_preview_custom_styles(
        self,
        custom_images: List[str],
        ordered_indices: List[int],
        stage_root: Path,
        *,
        lib_key: str = "",
    ) -> Dict[int, Path]:
        """对本地自定义素材库仅解码一次基础特征，再按 16 款专属算法 + 防重复记忆各自挑出最适配排序。"""
        p = self.plugin
        sample_paths = [Path(fp) for fp in custom_images[:48] if Path(fp).is_file()]
        if not sample_paths:
            return {}

        base_map: Dict[Path, Any] = {}
        crop_map: Dict[Path, Any] = {}
        need_crop_detail = any(i in CROP_DETAIL_STYLES for i in ordered_indices)
        ai_curator = self._get_ai_curator()
        custom_poster_entries: List[Tuple[str, bytes]] = []
        custom_wide_entries: List[Tuple[str, bytes]] = []
        custom_ai_keys: Dict[Path, str] = {}

        for fp in sample_paths:
            if p._event.is_set():
                break
            try:
                with Image.open(fp) as opened:
                    rgb = ImageOps.exif_transpose(opened).convert("RGB")
                    base = assess_base(rgb, key=str(fp))
                    base_map[fp] = base
                    if need_crop_detail and base is not None:
                        crop_map[fp] = attach_crop_fits(base, rgb, key=str(fp))
                    if ai_curator is not None and base is not None and base.base_score >= -2.20:
                        ck = ai_curator.file_cache_key(fp)
                        custom_ai_keys[fp] = ck
                        if ai_curator.get_cached(ck) is None:
                            raw_b = fp.read_bytes()
                            if base.poster:
                                custom_poster_entries.append((ck, raw_b))
                            else:
                                custom_wide_entries.append((ck, raw_b))
            except Exception as err:
                logger.debug(f"预览自定义素材评估失败 {fp.name}：{err}")
                base_map[fp] = None

        custom_ai_scores: Dict[str, Dict[str, Any]] = {}
        if ai_curator is not None and custom_ai_keys:
            for ck in custom_ai_keys.values():
                hit = ai_curator.get_cached(ck)
                if hit is not None:
                    custom_ai_scores[ck] = hit
            if ai_curator.is_available() and not p._event.is_set():
                if custom_poster_entries:
                    custom_ai_scores.update(
                        ai_curator.curate_poster_batch(custom_poster_entries, library_name="自定义素材", stop_event=p._event)
                    )
                if custom_wide_entries:
                    custom_ai_scores.update(
                        ai_curator.curate_batch(custom_wide_entries, library_name="自定义素材", stop_event=p._event)
                    )

        recent_picks = self._get_recent_picks()
        style_dirs: Dict[int, Path] = {}
        chosen_keys_by_style: Dict[int, List[str]] = {}
        wide_lead_counts: Dict[str, int] = {}
        wide_any_counts: Dict[str, int] = {}
        poster_lead_counts: Dict[str, int] = {}
        poster_any_counts: Dict[str, int] = {}
        for idx in ordered_indices:
            if p._event.is_set():
                break
            info = style_info(idx)
            req = max(info.slots, int(p._animation_image_count))
            scored = []
            for fp in sample_paths:
                src_base = crop_map.get(fp) if idx in CROP_DETAIL_STYLES else base_map.get(fp)
                if src_base is not None:
                    ai_meta = custom_ai_scores.get(custom_ai_keys.get(fp, "")) if idx != 16 else None
                    res = score_for_style(
                        src_base,
                        idx,
                        ai_score=float(ai_meta["score"]) if ai_meta else None,
                        ai_note=str(ai_meta.get("note") or "") if ai_meta else "",
                        ai_kind=str(ai_meta.get("kind") or "") if ai_meta else "",
                    )
                else:
                    res = None
                scored.append((fp, res))
            l_counts = poster_lead_counts if info.poster else wide_lead_counts
            a_counts = poster_any_counts if info.poster else wide_any_counts
            r_lead, r_any = recent_picks.get_penalties(lib_key, idx) if lib_key else ({}, {})
            chosen, _ = rank(
                scored,
                req,
                keep_order=False,
                minimum=info.slots,
                style_index=idx,
                prior_lead_counts=l_counts,
                prior_any_counts=a_counts,
                recent_lead_pen=r_lead,
                recent_any_pen=r_any,
                key_fn=lambda fp_item: str(fp_item),
            )
            chosen_paths = [fp for fp, _ in chosen]
            if not chosen_paths:
                continue
            chosen_keys_by_style[idx] = [str(fp) for fp in chosen_paths]
            lead_k = str(chosen_paths[0])
            l_counts[lead_k] = l_counts.get(lead_k, 0) + 1
            for fp_u in chosen_paths:
                ku = str(fp_u)
                a_counts[ku] = a_counts.get(ku, 0) + 1
            s_dir = stage_root / f"s_{idx}"
            s_dir.mkdir(parents=True, exist_ok=True)
            for slot_no, src_fp in enumerate(chosen_paths, start=1):
                self._link_or_copy(src_fp, s_dir / f"{slot_no}.jpg")
            style_dirs[idx] = s_dir

        if lib_key and chosen_keys_by_style:
            recorded_buckets: set[str] = set()
            first_idx = ordered_indices[0]
            if first_idx in chosen_keys_by_style:
                recent_picks.record_picks(lib_key, first_idx, chosen_keys_by_style[first_idx], update_all_runs=True)
                recorded_buckets.add(style_bucket(first_idx))
            for idx in ordered_indices:
                b = style_bucket(idx)
                if b not in recorded_buckets and idx in chosen_keys_by_style:
                    recent_picks.record_picks(lib_key, idx, chosen_keys_by_style[idx], update_all_runs=False)
                    recorded_buckets.add(b)
        return style_dirs

    def _collect_preview_pool(
        self,
        service: Any,
        library: Dict[str, Any],
        override: Dict[str, Any],
        pinned_ids: List[str],
        excluded_ids: set,
    ) -> Tuple[Optional[CandidateSelector], List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        """单次从媒体服务器拉取最多 44 个去重候选条目，供 16 款风格在同一公平池上各自重排。"""
        p = self.plugin
        effective_sort = override["sort_by"] or p._sort_by or "Random"
        selector = CandidateSelector(
            service=service,
            library=library,
            style_index=p._current_index(),
            preview_mode=True,
            use_primary=p._use_primary,
            sort_by=effective_sort,
            monitor_sort=p._monitor_sort,
            stop_event=p._event,
            assessment_cache=p._assessment_cache,
            ai_curator=self._get_ai_curator(),
        )
        library_type = str(library.get("CollectionType") or "").strip().lower()
        library_id = get_server_adapter(service).library_id(library)

        if library_type in UNSUPPORTED_COLLECTION_TYPES:
            p._failure_reason = (
                f"暂不支持媒体库类型「{collection_type_label(library_type)}」，可使用自定义素材目录"
            )
            return None, [], [], False

        if library_type == LIVE_TV_TYPE:
            adapter = get_server_adapter(service)
            valid_items: List[Dict[str, Any]] = []
            common = "api_key=[APIKEY]&UserId=[USER]&EnableImages=true&Limit=100"
            for url in (
                f"{adapter.api_root()}LiveTv/Programs?{common}&IsAiring=true",
                f"{adapter.api_root()}LiveTv/Channels?{common}",
            ):
                if p._event.is_set():
                    return None, [], [], False
                try:
                    res = service.instance.get_data(url=url)
                    batch = res.json().get("Items", []) if res else []
                except Exception:
                    batch = []
                random.shuffle(batch)
                valid_items.extend(selector.filter_valid_items(batch))
                if len(valid_items) >= 24:
                    break
            if not valid_items:
                p._failure_reason = "没有找到节目或频道图片，可在「媒体库」页上传自定义素材"
                return None, [], [], False
            return selector, valid_items[:24], [], True

        ex_set = set(excluded_ids or ())
        clean_pins = [iid for iid in (pinned_ids or ()) if iid and iid not in ex_set]
        pinned_raw = fetch_items_by_ids(service, clean_pins) if clean_pins else []

        # 预览 16 款统一拉取最多 40 个去重候选（为 6 槽封面的 6.6 倍，既保证 16 款充分去重轮换，又显著缩短大库初次冷启动耗时）
        keep_order = False
        pool_size = 40
        items: List[Dict[str, Any]] = []
        raw_fetched = 0

        if library_type in ("boxsets", "playlists"):
            include_types = "BoxSet,Movie" if library_type == "boxsets" else "Playlist,Movie,Series,Episode,Audio,Video,Photo"
            groups = selector.get_items_batch(library_id, include_types=include_types)
            raw_fetched = len(groups)
            items = selector.filter_valid_items(groups)
            if len(items) < pool_size:
                for grp in groups:
                    if len(items) >= pool_size or p._event.is_set():
                        break
                    children = selector.get_items_batch(grp["Id"], include_types=include_types)
                    raw_fetched += len(children)
                    items.extend(selector.filter_valid_items(children))
            keep_order = False
        else:
            include_types = resolve_library_item_types(library_type, sort_by=effective_sort)
            scans_episodes = include_types == "Movie,Episode" or (
                bool(p._monitor_sort) and include_types == "Movie,Series"
            )
            offset = 0
            stale = 0
            for _ in range(20):
                if p._event.is_set():
                    return None, [], [], False
                batch = selector.get_items_batch(library_id, offset=offset, limit=50, include_types=include_types)
                if not batch:
                    break
                raw_fetched += len(batch)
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
                    if p._event.is_set():
                        return None, [], [], False
                    batch = selector.get_items_batch(
                        library_id, offset=offset, limit=50, include_types="Movie,Series", exact_types=True
                    )
                    if not batch:
                        break
                    raw_fetched += len(batch)
                    items.extend(selector.filter_valid_items(batch))
                    if len(items) >= pool_size:
                        break
                    offset += 50

            if not items and library_type in MIXED_COLLECTION_TYPES:
                offset = 0
                for _ in range(20):
                    if p._event.is_set():
                        return None, [], [], False
                    batch = selector.get_items_batch(
                        library_id,
                        offset=offset,
                        limit=50,
                        include_types=MIXED_FALLBACK_ITEM_TYPES,
                        exact_types=True,
                    )
                    if not batch:
                        break
                    raw_fetched += len(batch)
                    items.extend(selector.filter_valid_items(batch))
                    if len(items) >= pool_size:
                        break
                    offset += 50

        valid_before_exclude = len(items)
        if ex_set:
            items = [item for item in items if not self._is_excluded_item(item, ex_set)]

        pinned_id_set = {str(item.get("Id") or "") for item in pinned_raw}
        if pinned_id_set:
            items = [
                item for item in items
                if str(item.get("Id") or "") not in pinned_id_set
                and str(item.get("SeriesId") or "") not in pinned_id_set
            ]

        if not items and not pinned_raw:
            p._failure_reason = self._diagnose_empty_library(
                selector,
                library_id,
                library_type,
                raw_fetched=raw_fetched,
                valid_before_exclude=valid_before_exclude,
                has_excluded=bool(ex_set),
            )
            return None, [], [], False

        if effective_sort == "Random" and not p._monitor_sort:
            items.sort(key=lambda item: 0 if all(image_sets(item)) else 1)

        return selector, items[:pool_size], pinned_raw, keep_order

    def _stage_preview_server_styles(
        self,
        service: Any,
        library: Dict[str, Any],
        override: Dict[str, Any],
        pinned_ids: List[str],
        excluded_ids: set,
        ordered_indices: List[int],
        stage_root: Path,
        task: Dict[str, Any],
    ) -> Dict[int, Path]:
        """
        单次拉取候选池 -> 跨 16 款共享基础特征缓存逐款重排 -> 并集去重下载原图 ->
        通过硬链接装配 16 个互不干扰的独立素材目录，供并发渲染安全消费。
        """
        p = self.plugin
        name = library["Name"]
        selector, pool_items, pinned_raw, keep_order = self._collect_preview_pool(
            service, library, override, pinned_ids, excluded_ids
        )
        if selector is None:
            return {}

        task["current"] = f"为 16 款风格精选素材：{name}"
        p._publish_event("task_state")

        library_type = str(library.get("CollectionType") or "").strip().lower()
        selected_urls_by_style: Dict[int, List[Tuple[List[str], Optional[Tuple[float, float, float, float]]]]] = {}

        # 统一先做一次多模态 AI 竖图+横图审美把关（整库 16 款风格 100% 共享，永久按图缓存）
        if library_type != LIVE_TV_TYPE and pool_items and not p._event.is_set():
            ai_cur = self._get_ai_curator()
            if ai_cur is not None and ai_cur.is_available():
                task["current"] = f"AI 审美精选海报与剧照：{name}"
                p._publish_event("task_state")
                selector.curate_poster_pool(pool_items, max_uncached=32)
                selector.curate_wide_pool(pool_items, max_uncached=32)
                task["current"] = f"为 16 款风格精选素材：{name}"
                p._publish_event("task_state")

        # 选图阶段先评估 12 款非细节裁图风格（填充基础缓存），再统一评估 01/04/05/16 四款精准裁图风格；
        # 横图风格与竖版海报风格各自维护独立跨款去重账本，并结合单库历史轮换记忆避免连续预览/生成撞图！
        lib_key = f"{service.name}-{get_server_adapter(service).library_id(library)}"
        recent_picks = self._get_recent_picks()
        selection_order = [i for i in ordered_indices if i not in CROP_DETAIL_STYLES] + [
            i for i in ordered_indices if i in CROP_DETAIL_STYLES
        ]
        wide_lead_counts: Dict[str, int] = {}
        wide_any_counts: Dict[str, int] = {}
        poster_lead_counts: Dict[str, int] = {}
        poster_any_counts: Dict[str, int] = {}
        chosen_keys_by_style: Dict[int, List[str]] = {}

        for idx in selection_order:
            if p._event.is_set():
                break
            info = style_info(idx)
            req_count = max(info.slots, int(p._animation_image_count))

            if library_type == LIVE_TV_TYPE:
                if pool_items:
                    shift = (idx * 2) % len(pool_items)
                    rotated = pool_items[shift:] + pool_items[:shift]
                    chosen_items = [dict(it) for it in rotated[:req_count]]
                else:
                    chosen_items = []
            else:
                pinned_copies: List[Dict[str, Any]] = []
                for raw_pin in pinned_raw:
                    if p._event.is_set():
                        break
                    pin_copy = dict(raw_pin)
                    if not selector.material_urls(pin_copy, style_index=idx):
                        continue
                    try:
                        selector._assess_item(pin_copy, info.poster, idx)
                    except Exception:
                        pass
                    pinned_copies.append(pin_copy)

                remaining = max(0, req_count - len(pinned_copies))
                extra_min = max(0, info.slots - len(pinned_copies))
                extra_pool = [dict(it) for it in pool_items]
                # 01/05（竖版/竖条裁图）与 04/16（双轨裁图）先按已缓存基础分 + 题材/亮度快速初筛，避免对低分或题材违和图跑重型裁图
                if idx in CROP_DETAIL_STYLES and not keep_order:
                    from app.plugins.mediacovergenerator.style.v25_scorer import genre_dark_tier_v25

                    def _cached_base_rank(it: Dict[str, Any], s_id: int = idx, wants_p: bool = info.poster) -> float:
                        t_list, w_list = image_sets(it)
                        if s_id in (4, 16):
                            cands = [*t_list[:1], *w_list[:1]]
                        else:
                            cands = t_list[:1] if wants_p else w_list[:2]
                        if not cands:
                            return -9.0
                        svc_name = getattr(selector.service, "name", "")
                        best_b = -5.0
                        if s_id == 16:
                            raw_g = it.get("Genres")
                            gs = [str(g) for g in raw_g if g] if isinstance(raw_g, (list, tuple)) else []
                            yr_i = selector._item_year(it)
                            g_tier = genre_dark_tier_v25(gs, yr_i)
                        else:
                            g_tier = 0.0
                        for cand in cands:
                            bk = f"{svc_name}:{cand[0]}:{cand[1]}:{cand[2]}:base:{QUALITY_ALGO_VERSION}"
                            hit = selector._local_base_cache.get(bk)
                            ai_meta = selector._ai_scores.get(selector._candidate_ai_key(cand))
                            if hit is not None:
                                adj = (
                                    hit.base_score
                                    - (0.65 if hit.studio_white_frac > 0.34 else 0.0)
                                    - (0.95 if hit.garish_flat_bg_frac > 0.18 else 0.0)
                                    - (1.50 if getattr(hit, "code_screen", False) else 0.0)
                                )
                                if s_id == 16:
                                    adj = g_tier * 3.0 + (1.40 if (24.0 <= hit.brightness <= 96.0) else (-2.40 if hit.brightness > 125.0 else 0.0))
                                elif ai_meta is not None:
                                    ai_s = float(ai_meta.get("score") or 6.0)
                                    adj += (ai_s - 6.0) * 0.75
                                if adj > best_b:
                                    best_b = adj
                        return best_b

                    if idx == 16:
                        dark_ok = [
                            it for it in extra_pool
                            if genre_dark_tier_v25(
                                [str(g) for g in (it.get("Genres") or ()) if g],
                                selector._item_year(it),
                            ) >= 0.0
                        ]
                        if len(dark_ok) >= 4:
                            extra_pool = dark_ok
                            cap_k = 14
                        else:
                            cap_k = 8
                    else:
                        cap_k = 16

                    if len(extra_pool) > cap_k:
                        extra_pool.sort(key=_cached_base_rank, reverse=True)
                        extra_pool = extra_pool[:cap_k]

                l_counts = poster_lead_counts if info.poster else wide_lead_counts
                a_counts = poster_any_counts if info.poster else wide_any_counts
                r_lead, r_any = recent_picks.get_penalties(lib_key, idx)
                extra_chosen = (
                    selector.choose_items(
                        extra_pool,
                        remaining,
                        keep_order,
                        style_index=idx,
                        minimum=extra_min,
                        prior_lead_counts=l_counts,
                        prior_any_counts=a_counts,
                        recent_lead_pen=r_lead,
                        recent_any_pen=r_any,
                    )
                    if (remaining > 0 and extra_pool)
                    else []
                )
                chosen_items = (pinned_copies + extra_chosen)[:req_count]
                if extra_chosen:
                    ck_list = [k for k in (build_content_key(it_u) for it_u in extra_chosen) if k]
                    if ck_list:
                        chosen_keys_by_style[idx] = ck_list
                    lead_k = build_content_key(extra_chosen[0])
                    if lead_k:
                        l_counts[lead_k] = l_counts.get(lead_k, 0) + 1
                    for it_u in extra_chosen:
                        ku = build_content_key(it_u)
                        if ku:
                            a_counts[ku] = a_counts.get(ku, 0) + 1

            box_field = f"_mcg_crop_box_{idx}"
            entries_for_style = []
            for it in chosen_items:
                u_list = selector.material_urls(it, style_index=idx)
                if u_list:
                    entries_for_style.append((u_list, it.get(box_field) if idx in (4, 16) else None))
            if entries_for_style:
                selected_urls_by_style[idx] = entries_for_style

        # 选图阶段结束后立即释放临时缩略图字节缓存，为并发 WebP 编码腾出容器内存
        selector._thumb_bytes_cache.clear()
        selector._local_base_cache.clear()

        if not selected_urls_by_style or p._event.is_set():
            return {}

        # 收集 16 款所有首选图与备选比例图的 URL 并集，每张 1920px 原图全过程仅下载一次
        pool_dir = stage_root / "_pool"
        pool_dir.mkdir(parents=True, exist_ok=True)
        unique_urls: List[str] = []
        seen_urls: set = set()
        for idx in ordered_indices:
            for urls, _crop_box in selected_urls_by_style.get(idx, ()):
                for url in urls[:2]:
                    if url not in seen_urls:
                        seen_urls.add(url)
                        unique_urls.append(url)

        task["current"] = f"下载精选素材（{len(unique_urls)} 张去重原图）：{name}"
        p._publish_event("task_state")

        def _url_cache_path(url: str) -> Path:
            digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
            return pool_dir / f"{digest}.jpg"

        downloaded: Dict[str, Path] = {}
        dl_lock = threading.Lock()

        def _fetch_one(url: str) -> Tuple[str, Optional[Path]]:
            if p._event.is_set():
                return url, None
            dst = _url_cache_path(url)
            ok = selector.download_url_to_path(url, dst, retries=2, delay=1)
            return url, (dst if ok else None)

        if len(unique_urls) <= 2:
            for url in unique_urls:
                _, path = _fetch_one(url)
                if path is not None:
                    downloaded[url] = path
        else:
            workers = min(CONCURRENT_WORKERS, len(unique_urls))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcg-prev-dl") as dl_pool:
                futs = [dl_pool.submit(_fetch_one, url) for url in unique_urls]
                for fut in as_completed(futs):
                    if p._event.is_set():
                        break
                    try:
                        url, path = fut.result()
                        if path is not None:
                            with dl_lock:
                                downloaded[url] = path
                    except Exception as err:
                        logger.debug(f"预览并集素材下载异常：{err}")

        def _resolve_url(url: str) -> Optional[Path]:
            hit = downloaded.get(url)
            if hit is not None and hit.is_file():
                return hit
            dst = _url_cache_path(url)
            if selector.download_url_to_path(url, dst, retries=1, delay=1):
                downloaded[url] = dst
                return dst
            return None

        style_dirs: Dict[int, Path] = {}
        for idx in ordered_indices:
            if p._event.is_set():
                break
            entries_list = selected_urls_by_style.get(idx)
            if not entries_list:
                continue
            s_dir = stage_root / f"s_{idx}"
            s_dir.mkdir(parents=True, exist_ok=True)
            slot_no = 0
            crop_boxes_for_dir: Dict[int, Tuple[float, float, float, float]] = {}
            for urls, crop_box in entries_list:
                primary_path = None
                primary_pos = -1
                for pos, url in enumerate(urls):
                    cand_path = downloaded.get(url) if pos < 2 else _resolve_url(url)
                    if cand_path is not None and cand_path.is_file():
                        primary_path = cand_path
                        primary_pos = pos
                        break
                if primary_path is None:
                    continue
                slot_no += 1
                self._link_or_copy(primary_path, s_dir / f"{slot_no}.jpg")
                if crop_box is not None and idx in (4, 16):
                    crop_boxes_for_dir[slot_no] = crop_box
                for alt_url in urls[primary_pos + 1 :]:
                    alt_path = downloaded.get(alt_url)
                    if alt_path is not None and alt_path.is_file():
                        self._link_or_copy(alt_path, s_dir / f"{slot_no}{ALT_SUFFIX}.jpg")
                        break
            if slot_no > 0:
                if crop_boxes_for_dir and idx in (4, 16):
                    save_crop_boxes(s_dir, idx, crop_boxes_for_dir)
                style_dirs[idx] = s_dir

        if chosen_keys_by_style and not p._event.is_set():
            recorded_buckets: set[str] = set()
            first_idx = ordered_indices[0]
            if first_idx in chosen_keys_by_style:
                recent_picks.record_picks(lib_key, first_idx, chosen_keys_by_style[first_idx], update_all_runs=True)
                recorded_buckets.add(style_bucket(first_idx))
            for idx in ordered_indices:
                b = style_bucket(idx)
                if b not in recorded_buckets and idx in chosen_keys_by_style:
                    recent_picks.record_picks(lib_key, idx, chosen_keys_by_style[idx], update_all_runs=False)
                    recorded_buckets.add(b)

        return style_dirs

    def _run_preview(self, library_key: str, task: Dict[str, Any]) -> None:
        p = self.plugin
        if not p._update_lock.acquire(blocking=False):
            if p._task is task:
                p._task = {"running": False}
                p._publish_event("task_state")
            return
        folder = None
        stage_root = None
        message = ""
        try:
            found = self.find_library(library_key)
            if not found:
                message = "预览没有生成：没有找到可用的媒体库"
                return
            service, library = found
            name = library["Name"]
            p._preview_mode = True
            p._failure_reason = ""
            try:
                self.prepare_user_fonts()
            except Exception as error:
                logger.warning(f"预览：准备字体失败: {error}")

            adapter = get_server_adapter(service)
            lib_id = adapter.library_id(library)
            lib_key = f"{service.name}-{lib_id}"
            override = p._get_library_override(lib_key)
            collection_type = str(library.get("CollectionType") or "")
            zh_title, en_title, config_bg_color = self.get_title_from_config(name, collection_type)
            effective_bg_color = override["bg_color"] or config_bg_color
            title = (zh_title, en_title)
            pinned_ids = [
                str(entry.get("id") or "").strip()
                for entry in (override.get("pinned_items") or [])
                if isinstance(entry, dict) and entry.get("id")
            ]
            excluded_ids = {
                str(entry.get("id") or "").strip()
                for entry in (override.get("excluded_items") or [])
                if isinstance(entry, dict) and entry.get("id")
            }

            p._preview_stocked = False
            task["current"] = f"准备预览素材：{name}"
            p._publish_event("task_state")

            batch = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
            folder = p._storage.preview_root() / batch
            folder.mkdir(parents=True, exist_ok=True)
            stage_root = folder / "_stage"
            stage_root.mkdir(parents=True, exist_ok=True)
            done: List[int] = []

            # 优先生成当前选中风格与首屏前 4 款，再 2 线程并发补齐其余风格
            _, current_idx = p._get_cover_style_parts()
            ordered_indices = list(dict.fromkeys([current_idx, 1, 2, 3, 4, *range(1, STYLE_COUNT + 1)]))

            custom_images = self._check_custom_image(name, override["custom_dir"])
            if custom_images:
                custom_key = f"custom:{p._storage.sanitize_filename(name)}"
                style_dirs = self._stage_preview_custom_styles(
                    custom_images, ordered_indices, stage_root, lib_key=custom_key
                )
            else:
                style_dirs = self._stage_preview_server_styles(
                    service, library, override, pinned_ids, excluded_ids, ordered_indices, stage_root, task
                )

            # 若该库尚无本地工作目录缓存，顺手把当前选中风格的精选素材同步过去以支持实时单帧调参
            work_dir = self._library_work_dir(name)
            cur_stage = style_dirs.get(current_idx) or next(iter(style_dirs.values()), None)
            if cur_stage is not None and (
                not work_dir.is_dir()
                or not any(f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS for f in work_dir.iterdir())
            ):
                work_dir.mkdir(parents=True, exist_ok=True)
                for src_img in cur_stage.iterdir():
                    if src_img.is_file():
                        shutil.copy2(src_img, work_dir / src_img.name)

            # 第一款先串行渲染以完成字体与解码预热，其余 15 款各自读取独立目录 2 线程并发渲染
            first_index = ordered_indices[0]
            if first_index in style_dirs and not p._event.is_set():
                task["current"] = f"预览 {name}：{style_info(first_index).name}"
                p._publish_event("task_state")
                try:
                    first_img = self.generate_cover(
                        service.name,
                        name,
                        title,
                        effective_bg_color,
                        bool(effective_bg_color),
                        style_override=f"animated_{first_index}",
                        material_dir=style_dirs[first_index],
                    )
                    if first_img and p._storage.store_preview(folder, first_index, first_img):
                        done.append(first_index)
                except Exception as err:
                    logger.error(f"预览：{style_info(first_index).name} 生成失败: {err}", exc_info=True)
                task["done"] = 1
                p._publish_event("task_state")

            remaining = [idx for idx in ordered_indices[1:] if idx in style_dirs]
            if remaining and not p._event.is_set():
                done_lock = threading.Lock()

                def render_one(style_idx: int) -> Tuple[int, bool]:
                    if p._event.is_set():
                        return style_idx, False
                    try:
                        img_data = self.generate_cover(
                            service.name,
                            name,
                            title,
                            effective_bg_color,
                            bool(effective_bg_color),
                            style_override=f"animated_{style_idx}",
                            material_dir=style_dirs[style_idx],
                        )
                        if img_data and p._storage.store_preview(folder, style_idx, img_data):
                            return style_idx, True
                    except Exception as err:
                        logger.error(f"预览：{style_info(style_idx).name} 生成失败: {err}", exc_info=True)
                    return style_idx, False

                render_workers = min(3, max(2, (os.cpu_count() or 2) - 1))
                with ThreadPoolExecutor(max_workers=render_workers, thread_name_prefix="mcg-preview") as pool:
                    futures = {pool.submit(render_one, idx): idx for idx in remaining}
                    for fut in as_completed(futures):
                        idx, ok = fut.result()
                        with done_lock:
                            if ok:
                                done.append(idx)
                            task["done"] = min(STYLE_COUNT, task["done"] + 1)
                            task["current"] = f"预览 {name}：{style_info(idx).name}"
                        p._publish_event("task_state")

            done.sort()
            if not done:
                shutil.rmtree(folder, ignore_errors=True)
                message = "预览已停止" if p._event.is_set() else f"预览没有生成：{p._failure_reason or '媒体库里没有可用的图片'}"
                if not p._event.is_set():
                    logger.warning(f"媒体库 {service.name}：{name} {message}")
                return

            previous = p._local_preview_meta()
            p.save_data("local_preview", {
                "batch": batch,
                "library": name,
                "key": library_key,
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                "styles": done,
                "digest": p._storage.styles_digest(),
            })
            if previous:
                prev_batch = previous.get("batch") or previous.get("token")
                if prev_batch and prev_batch != batch:
                    shutil.rmtree(p._storage.preview_root() / prev_batch, ignore_errors=True)
            message = f"预览已生成：用「{name}」生成了 {len(done)} 款，媒体库封面没有改动"
        except Exception as error:
            logger.error(f"生成预览失败: {error}", exc_info=True)
            message = f"预览生成失败: {error}"
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        finally:
            if stage_root is not None:
                shutil.rmtree(stage_root, ignore_errors=True)
            p._preview_mode = False
            p._preview_stocked = False
            p._run_style = None
            p._current_updating_items.clear()
            p._event.clear()
            p._task = {"running": False}
            if message:
                try:
                    p.save_data("last_run", {"time": datetime.datetime.now().strftime("%m-%d %H:%M"), "message": message})
                except Exception:
                    pass
            p._update_lock.release()
            p._publish_event("task_state")

    # ------------------------------------------------------------------
    # 单帧实时 WYSIWYG 排版预览（毫秒级）
    # ------------------------------------------------------------------

    def render_live_preview(self, req: LivePreviewRequest) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """复用已缓存素材在毫秒级渲染单帧静态预览图，供配置页实时所见即所得调参。"""
        started = time.monotonic()
        p = self.plugin
        index = max(1, min(STYLE_COUNT, int(req.style_index or 1)))
        info = style_info(index)

        # 确定目标媒体库与可用素材目录
        lib_name = ""
        lib_key = ""
        collection_type = ""
        if req.library:
            matched = next((item for item in p._all_libraries if item["value"] == req.library), None)
            if matched:
                lib_name = matched.get("library") or matched["name"]
                lib_key = matched.get("value") or ""
                collection_type = str(matched.get("type") or "")
            else:
                lib_name = req.library
        elif p._all_libraries:
            first_lib = p._all_libraries[0]
            lib_name = first_lib.get("library") or first_lib["name"]
            lib_key = first_lib.get("value") or ""
            collection_type = str(first_lib.get("type") or "")

        material_dir: Optional[Path] = None
        source_kind = "cache"
        candidates: List[Path] = []
        if lib_name:
            candidates.append(self._library_work_dir(lib_name))
            candidates.append(p._storage.uploaded_custom_root() / p._storage.sanitize_filename(lib_name))
        # 回退到任意已有素材缓存的媒体库目录
        input_root = Path(p._covers_path)
        if input_root.is_dir():
            for child in sorted(input_root.iterdir()):
                if child.is_dir():
                    candidates.append(child)
        # 最终回退到内置风格示例图目录，保证新安装无素材时也能实时预览排版
        examples_dir = p._plugin_dir / "examples"

        for directory in candidates:
            if directory.is_dir() and any(
                f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS for f in directory.iterdir()
            ):
                material_dir = directory
                break
        if material_dir is None and examples_dir.is_dir():
            material_dir = examples_dir
            source_kind = "examples"
        if material_dir is None:
            return False, "暂无可用于实时预览的素材，请先生成一次封面或上传自定义素材", None

        cfg_zh, cfg_en, cfg_color = self.get_title_from_config(lib_name or "电影", collection_type)
        override_color = p._get_library_override(lib_key).get("bg_color") if lib_key else ""
        effective_color = override_color or cfg_color
        title = (
            req.zh_title if req.zh_title is not None else (cfg_zh or lib_name or "电影"),
            req.en_title if req.en_title is not None else (cfg_en or "MOVIES"),
        )

        zh_preset = req.zh_font_preset if req.zh_font_preset is not None else p._zh_font_preset
        en_preset = req.en_font_preset if req.en_font_preset is not None else p._en_font_preset
        zh_custom = req.zh_font_custom if req.zh_font_custom is not None else p._zh_font_custom
        en_custom = req.en_font_custom if req.en_font_custom is not None else p._en_font_custom

        zh_font_path = ""
        if zh_custom or zh_preset != AUTO_FONT:
            resolved_zh = p._fonts.resolve_font("主标题", zh_preset, zh_custom, "zh")
            zh_font_path = str(resolved_zh) if resolved_zh else ""
        en_font_path = ""
        if en_custom or en_preset != AUTO_FONT:
            resolved_en = p._fonts.resolve_font("副标题", en_preset, en_custom, "en")
            en_font_path = str(resolved_en) if resolved_en else ""

        fonts = p._fonts.title_fonts(
            title,
            info.type,
            zh_preset=zh_preset,
            en_preset=en_preset,
            zh_custom=zh_custom,
            en_custom=en_custom,
            zh_font_path=zh_font_path,
            en_font_path=en_font_path,
        )
        if not fonts:
            return False, "预览字体加载失败，请检查字体设置", None

        letter_pct = lambda v: None if v is None else v / 100.0
        zh_size = req.zh_font_size if req.zh_font_size is not None else optional_number(p._zh_font_size)
        en_size = req.en_font_size if req.en_font_size is not None else optional_number(p._en_font_size)
        spec = apply_overrides(
            info.type,
            main_size=None if (zh_size is not None and zh_size <= 0) else zh_size,
            sub_size=None if (en_size is not None and en_size <= 0) else en_size,
            scale=req.title_scale if req.title_scale is not None else to_number(p._title_scale, 1.0, float),
            offset_y=req.zh_font_offset if req.zh_font_offset is not None else optional_number(p._zh_font_offset),
            spacing=req.title_spacing if req.title_spacing is not None else optional_number(p._title_spacing),
            sub_line_gap=req.en_line_spacing if req.en_line_spacing is not None else optional_number(p._en_line_spacing),
            main_tracking=letter_pct(
                req.zh_letter_spacing if req.zh_letter_spacing is not None else optional_number(p._zh_letter_spacing)
            ),
            sub_tracking=letter_pct(
                req.en_letter_spacing if req.en_letter_spacing is not None else optional_number(p._en_letter_spacing)
            ),
        )
        display_font = None
        if info.display:
            dp = p._fonts.resolve_font("展示", info.display, "", "style")
            display_font = str(dp) if dp else None

        img_b64 = render_single_frame(
            index=index,
            library_dir=material_dir,
            title=title,
            fonts=fonts,
            spec=spec,
            size=LIVE_PREVIEW_SIZE,
            blur_size=req.blur_size if req.blur_size is not None else (50 if p._blur_size is None else p._blur_size),
            color_ratio=req.color_ratio if req.color_ratio is not None else (0.8 if p._color_ratio is None else p._color_ratio),
            bg_color_config={
                "mode": "config" if effective_color else (req.bg_color_mode or p._bg_color_mode),
                "custom_color": req.custom_bg_color if req.custom_bg_color is not None else p._custom_bg_color,
                "config_color": effective_color,
            },
            display_font=display_font,
        )
        if not img_b64:
            return False, "实时单帧渲染失败", None
        elapsed = int((time.monotonic() - started) * 1000)
        return True, "", {
            "data_url": f"data:image/jpeg;base64,{img_b64}",
            "style_index": index,
            "library": lib_name or "示例",
            "elapsed_ms": elapsed,
            "source": source_kind,
        }

    # ------------------------------------------------------------------
    # 素材拉取与封面渲染核心
    # ------------------------------------------------------------------

    def _library_work_dir(self, library_name: str) -> Path:
        return Path(self.plugin._covers_path) / self.plugin._storage.sanitize_filename(library_name)

    def _check_custom_image(self, library_name: str, override_dir: str = "") -> Optional[List[str]]:
        p = self.plugin
        safe_name = p._storage.sanitize_filename(library_name)
        candidate_dirs: List[Path] = []
        if override_dir:
            candidate_dirs.append(Path(override_dir).expanduser())
        candidate_dirs.append(p._storage.uploaded_custom_root() / safe_name)
        if p._covers_input:
            candidate_dirs.append(Path(p._covers_input).expanduser() / safe_name)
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
        required = self.plugin._get_required_items()
        style_idx = self.plugin._current_index()
        custom_key = f"custom:{self.plugin._storage.sanitize_filename(library_name)}"
        recent_picks = self._get_recent_picks()
        r_lead, r_any = recent_picks.get_penalties(custom_key, style_idx)
        # 优先从未在上一轮使用过的新鲜自定义素材中抽取，素材较少时再按最久未用补齐，防审美疲劳
        shuffled = list(images)
        random.shuffle(shuffled)
        shuffled.sort(key=lambda fp: (r_any.get(str(fp), 0.0) + 0.3 * r_lead.get(str(fp), 0.0)))
        chosen = shuffled[: min(required, len(shuffled))]
        for idx, source in enumerate(chosen, start=1):
            shutil.copy(source, work_dir / f"{idx}.jpg")
        if chosen:
            recent_picks.record_picks(custom_key, style_idx, [str(fp) for fp in chosen], update_all_runs=True)

    def get_title_from_config(
        self, library_name: str, collection_type: str = ""
    ) -> Tuple[str, str, Optional[str]]:
        title_config, _ = parse_title_config(self.plugin._title_config or "")
        target = str(library_name).strip()
        match = title_config.get(str(library_name))
        if match is None:
            for name, values in title_config.items():
                if name.strip().lower() == target.lower():
                    match = values
                    break
        if match is None:
            # 未手动配置的库仅套用内置中文/英文媒体库副标题（不自动套用模板点缀色）
            main_t, sub_t = resolve_builtin_library_profile(library_name, collection_type)
            return main_t or library_name, sub_t, None
        color = match[2].strip() if len(match) > 2 and match[2] else ""
        return (
            match[0] or library_name,
            match[1] if len(match) > 1 else "",
            color or None,
        )

    def prepare_user_fonts(self) -> None:
        p = self.plugin
        p._zh_font_path = p._en_font_path = ""
        if p._zh_font_custom or p._zh_font_preset != AUTO_FONT:
            resolved = p._fonts.resolve_font("主标题", p._zh_font_preset, p._zh_font_custom, "zh")
            p._zh_font_path = str(resolved) if resolved else ""
        if p._en_font_custom or p._en_font_preset != AUTO_FONT:
            resolved = p._fonts.resolve_font("副标题", p._en_font_preset, p._en_font_custom, "en")
            p._en_font_path = str(resolved) if resolved else ""

    def _build_library_image(self, service: Any, library: Dict[str, Any]):
        p = self.plugin
        library_name = library["Name"]
        adapter = get_server_adapter(service)
        library_id = adapter.library_id(library)
        lib_key = f"{service.name}-{library_id}"
        override = p._get_library_override(lib_key)
        collection_type = str(library.get("CollectionType") or "")
        zh_title, en_title, config_bg_color = self.get_title_from_config(library_name, collection_type)
        effective_bg_color = override["bg_color"] or config_bg_color
        title = (zh_title, en_title)
        pinned_ids = [
            str(entry.get("id") or "").strip()
            for entry in (override.get("pinned_items") or [])
            if isinstance(entry, dict) and entry.get("id")
        ]
        excluded_ids = {
            str(entry.get("id") or "").strip()
            for entry in (override.get("excluded_items") or [])
            if isinstance(entry, dict) and entry.get("id")
        }

        if p._preview_mode and p._preview_stocked:
            return self.generate_cover(service.name, library_name, title, effective_bg_color, bool(effective_bg_color))

        custom_images = self._check_custom_image(library_name, override["custom_dir"])
        if custom_images:
            logger.info(f"媒体库 {service.name}：{library_name} 从自定义素材生成封面")
            self._stage_custom_images(library_name, custom_images)
            image_data = self.generate_cover(
                service.name, library_name, title, effective_bg_color, bool(effective_bg_color)
            )
        else:
            image_data = self._generate_from_server(
                service,
                library,
                title,
                sort_override=override["sort_by"],
                bg_color=effective_bg_color,
                force_bg_color=bool(effective_bg_color),
                pinned_ids=pinned_ids,
                excluded_ids=excluded_ids,
            )
        p._preview_stocked = p._preview_mode and bool(image_data)
        return image_data

    @staticmethod
    def _is_excluded_item(item: Dict[str, Any], excluded_ids: set) -> bool:
        if not excluded_ids:
            return False
        iid = str(item.get("Id") or "").strip()
        sid = str(item.get("SeriesId") or "").strip()
        return (iid in excluded_ids) or (bool(sid) and sid in excluded_ids)

    def _prepare_pinned_items(
        self,
        selector: CandidateSelector,
        service: Any,
        pinned_ids: List[str],
        excluded_ids: set,
    ) -> List[Dict[str, Any]]:
        """拉取单库钉选的代表作并保留用户顺序，运行构图/人脸取景评估但不因低分淘汰。"""
        clean_ids = [iid for iid in pinned_ids if iid and iid not in excluded_ids]
        if not clean_ids:
            return []
        fetched = fetch_items_by_ids(service, clean_ids)
        if not fetched:
            return []
        info = style_info(selector.style_index)
        s_idx = info.index
        ready: List[Dict[str, Any]] = []
        for item in fetched:
            if selector.stop_event.is_set():
                break
            if not selector.material_urls(item):
                continue
            try:
                selector._assess_item(item, info.poster, s_idx)
            except Exception:
                pass
            ready.append(item)
        if ready:
            names = "、".join(str(x.get("Name") or x.get("Id")) for x in ready[:4])
            logger.info(f"媒体库 {selector.library.get('Name')} 启用 {len(ready)} 个钉选代表作：{names}")
        return ready

    def _generate_from_server(
        self,
        service: Any,
        library: Dict[str, Any],
        title: Tuple[str, str],
        *,
        sort_override: str = "",
        bg_color: Optional[str] = None,
        force_bg_color: bool = False,
        pinned_ids: Optional[List[str]] = None,
        excluded_ids: Optional[set] = None,
    ):
        p = self.plugin
        required_items = p._get_required_items()
        effective_sort = sort_override or p._sort_by or "Random"
        selector = CandidateSelector(
            service=service,
            library=library,
            style_index=p._current_index(),
            preview_mode=p._preview_mode,
            use_primary=p._use_primary,
            sort_by=effective_sort,
            monitor_sort=p._monitor_sort,
            stop_event=p._event,
            assessment_cache=p._assessment_cache,
            ai_curator=self._get_ai_curator(),
        )
        library_type = str(library.get("CollectionType") or "").strip().lower()
        library_id = get_server_adapter(service).library_id(library)

        if library_type == LIVE_TV_TYPE:
            return self._handle_live_tv(selector, service, library, title, required_items, bg_color, force_bg_color)
        if library_type in UNSUPPORTED_COLLECTION_TYPES:
            p._failure_reason = (
                f"暂不支持媒体库类型「{collection_type_label(library_type)}」，可使用自定义素材目录"
            )
            return False
        ex_set = set(excluded_ids or ())
        pin_list = list(pinned_ids or ())
        if library_type in ("boxsets", "playlists"):
            return self._handle_collection_library(
                selector,
                service,
                library,
                library_id,
                library_type,
                title,
                required_items,
                bg_color,
                force_bg_color,
                pinned_ids=pin_list,
                excluded_ids=ex_set,
            )

        include_types = resolve_library_item_types(library_type, sort_by=effective_sort)
        keep_order = effective_sort == "DateCreated" or bool(p._monitor_sort)
        is_crop_detail = p._current_index() in CROP_DETAIL_STYLES
        pool_cap = 56 if not keep_order else 40
        pool_factor = 4 if keep_order else 5
        pool_size = min(pool_cap, max(32 if not keep_order else 24, required_items * pool_factor))
        scans_episodes = include_types == "Movie,Episode" or (
            bool(p._monitor_sort) and include_types == "Movie,Series"
        )

        items: List[Dict[str, Any]] = []
        raw_fetched = 0
        offset = 0
        stale = 0
        for _ in range(20):
            if p._event.is_set():
                return False
            batch = selector.get_items_batch(library_id, offset=offset, limit=50, include_types=include_types)
            if not batch:
                break
            raw_fetched += len(batch)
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
                if p._event.is_set():
                    return False
                batch = selector.get_items_batch(
                    library_id, offset=offset, limit=50, include_types="Movie,Series", exact_types=True
                )
                if not batch:
                    break
                raw_fetched += len(batch)
                items.extend(selector.filter_valid_items(batch))
                if len(items) >= pool_size:
                    break
                offset += 50

        # 混合内容库（CollectionType 为空或 mixed）若未查到影视条目，继续尝试拉取视频/照片/音频素材
        if not items and library_type in MIXED_COLLECTION_TYPES:
            offset = 0
            for _ in range(20):
                if p._event.is_set():
                    return False
                batch = selector.get_items_batch(
                    library_id,
                    offset=offset,
                    limit=50,
                    include_types=MIXED_FALLBACK_ITEM_TYPES,
                    exact_types=True,
                )
                if not batch:
                    break
                raw_fetched += len(batch)
                items.extend(selector.filter_valid_items(batch))
                if len(items) >= pool_size:
                    break
                offset += 50

        valid_before_exclude = len(items)
        if ex_set:
            items = [item for item in items if not self._is_excluded_item(item, ex_set)]

        pinned_ready = self._prepare_pinned_items(selector, service, pin_list, ex_set)
        pinned_id_set = {str(item.get("Id") or "") for item in pinned_ready}
        if pinned_id_set:
            items = [
                item for item in items
                if str(item.get("Id") or "") not in pinned_id_set
                and str(item.get("SeriesId") or "") not in pinned_id_set
            ]

        if not items and not pinned_ready:
            p._failure_reason = self._diagnose_empty_library(
                selector,
                library_id,
                library_type,
                raw_fetched=raw_fetched,
                valid_before_exclude=valid_before_exclude,
                has_excluded=bool(ex_set),
            )
            return False
        if effective_sort == "Random" and not p._monitor_sort:
            items.sort(key=lambda item: 0 if all(image_sets(item)) else 1)

        remaining = max(0, required_items - len(pinned_ready))
        batch_leads = getattr(self, "_batch_lead_counts", None)
        batch_anys = getattr(self, "_batch_any_counts", None)
        lib_key = f"{service.name}-{library_id}"
        r_lead, r_any = self._get_recent_picks().get_penalties(lib_key, p._current_index())
        extra_chosen = (
            selector.choose_items(
                items[:pool_size],
                remaining,
                keep_order,
                prior_lead_counts=batch_leads,
                prior_any_counts=batch_anys,
                recent_lead_pen=r_lead,
                recent_any_pen=r_any,
            )
            if (remaining > 0 and items)
            else []
        )
        if extra_chosen and batch_leads is not None and batch_anys is not None:
            lk = build_content_key(extra_chosen[0])
            if lk:
                batch_leads[lk] = batch_leads.get(lk, 0) + 1
            for it_u in extra_chosen:
                ku = build_content_key(it_u)
                if ku:
                    batch_anys[ku] = batch_anys.get(ku, 0) + 1
        chosen = (pinned_ready + extra_chosen)[:required_items]
        return self._finish_grid_image(selector, service, library, title, chosen, bg_color, force_bg_color)

    @staticmethod
    def _diagnose_empty_library(
        selector: CandidateSelector,
        library_id: Any,
        library_type: str,
        *,
        raw_fetched: int,
        valid_before_exclude: int,
        has_excluded: bool,
    ) -> str:
        """区分空库、无可用图片、被排除名单过滤、类型不支持与服务器查询失败，避免笼统提示误导排查。"""
        if selector.last_error and raw_fetched == 0:
            return f"从媒体服务器读取媒体库条目失败：{selector.last_error}"
        if valid_before_exclude > 0 and has_excluded:
            return "媒体库可用图片已全部被排除名单过滤，请调整单库排除设置"
        if raw_fetched > 0:
            return "媒体库里有条目，但都没有可用的海报、背景图或缩略图（可检查元数据刮削或使用自定义素材）"

        probe_count, probe_types, probe_err = selector.probe_library_content(library_id)
        if probe_err:
            return f"从媒体服务器读取媒体库条目失败：{probe_err}"
        if probe_count == 0:
            if library_type == "boxsets":
                return "合集库里暂无可用的合集条目"
            if library_type == "playlists":
                return "播放列表里暂无可用的条目"
            return "媒体库为空，暂未扫描到任何媒体条目"
        detected = "、".join(probe_types[:5]) if probe_types else "未知类型"
        return (
            f"当前暂不支持媒体库类型「{collection_type_label(library_type)}」内的条目"
            f"（检测到：{detected}），可使用自定义素材目录"
        )

    def _handle_live_tv(
        self, selector: CandidateSelector, service: Any, library: Dict[str, Any], title, required: int, bg_color, force_bg
    ):
        p = self.plugin
        adapter = get_server_adapter(service)
        valid_items = []
        common = "api_key=[APIKEY]&UserId=[USER]&EnableImages=true&Limit=100"
        for url in (
            f"{adapter.api_root()}LiveTv/Programs?{common}&IsAiring=true",
            f"{adapter.api_root()}LiveTv/Channels?{common}",
        ):
            if p._event.is_set():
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
            p._failure_reason = "没有找到节目或频道图片，可在「媒体库」页上传自定义素材"
            return False
        return self._finish_grid_image(selector, service, library, title, valid_items[:required], bg_color, force_bg)

    def _handle_collection_library(
        self,
        selector: CandidateSelector,
        service: Any,
        library: Dict[str, Any],
        library_id,
        lib_type,
        title,
        required: int,
        bg_color,
        force_bg,
        *,
        pinned_ids: Optional[List[str]] = None,
        excluded_ids: Optional[set] = None,
    ):
        p = self.plugin
        ex_set = set(excluded_ids or ())
        include_types = "BoxSet,Movie" if lib_type == "boxsets" else "Playlist,Movie,Series,Episode,Audio,Video,Photo"
        groups = selector.get_items_batch(library_id, include_types=include_types)
        raw_fetched = len(groups)
        pool_size = min(SELECTION_POOL_MAX, required * SELECTION_POOL_FACTOR)
        valid_items = selector.filter_valid_items(groups)
        if len(valid_items) < pool_size:
            for grp in groups:
                if len(valid_items) >= pool_size or p._event.is_set():
                    break
                children = selector.get_items_batch(grp["Id"], include_types=include_types)
                raw_fetched += len(children)
                valid_items.extend(selector.filter_valid_items(children))
        valid_before_exclude = len(valid_items)
        if ex_set:
            valid_items = [item for item in valid_items if not self._is_excluded_item(item, ex_set)]
        pinned_ready = self._prepare_pinned_items(selector, service, list(pinned_ids or ()), ex_set)
        pinned_id_set = {str(item.get("Id") or "") for item in pinned_ready}
        if pinned_id_set:
            valid_items = [item for item in valid_items if str(item.get("Id") or "") not in pinned_id_set]
        if not valid_items and not pinned_ready:
            p._failure_reason = self._diagnose_empty_library(
                selector,
                library_id,
                lib_type,
                raw_fetched=raw_fetched,
                valid_before_exclude=valid_before_exclude,
                has_excluded=bool(ex_set),
            )
            return False
        remaining = max(0, required - len(pinned_ready))
        batch_leads = getattr(self, "_batch_lead_counts", None)
        batch_anys = getattr(self, "_batch_any_counts", None)
        lib_key = f"{service.name}-{library_id}"
        r_lead, r_any = self._get_recent_picks().get_penalties(lib_key, p._current_index())
        extra = (
            selector.choose_items(
                valid_items[:pool_size],
                remaining,
                False,
                prior_lead_counts=batch_leads,
                prior_any_counts=batch_anys,
                recent_lead_pen=r_lead,
                recent_any_pen=r_any,
            )
            if (remaining > 0 and valid_items)
            else []
        )
        if extra and batch_leads is not None and batch_anys is not None:
            lk = build_content_key(extra[0])
            if lk:
                batch_leads[lk] = batch_leads.get(lk, 0) + 1
            for it_u in extra:
                ku = build_content_key(it_u)
                if ku:
                    batch_anys[ku] = batch_anys.get(ku, 0) + 1
        chosen = (pinned_ready + extra)[:required]
        return self._finish_grid_image(selector, service, library, title, chosen, bg_color, force_bg)

    def _finish_grid_image(
        self, selector: CandidateSelector, service: Any, library: Dict[str, Any], title, items, bg_color, force_bg
    ):
        p = self.plugin
        work_dir = self._library_work_dir(library["Name"])
        count, used_ids = selector.download_materials(items, work_dir)
        if count < 1:
            p._failure_reason = "素材图片下载失败，请检查媒体服务器的连接"
            return False
        image_data = self.generate_cover(service.name, library["Name"], title, bg_color, force_bg)
        if not image_data:
            return False
        lib_id = get_server_adapter(service).library_id(library)
        lib_key = f"{service.name}-{lib_id}"
        used_keys = [k for k in (build_content_key(it) for it in items) if k]
        if used_keys:
            self._get_recent_picks().record_picks(lib_key, selector.style_index, used_keys, update_all_runs=True)
        p._pending_history = [] if p._preview_mode else used_ids
        return image_data

    @memory_efficient_operation
    def generate_cover(
        self,
        server: str,
        library_name: str,
        title: Tuple[str, str],
        config_bg_color: Optional[str] = None,
        force_bg_color: bool = False,
        *,
        style_override: Optional[str] = None,
        material_dir: Optional[Path] = None,
    ):
        p = self.plugin
        if not p.health_check():
            return False
        style = style_override or p._current_style()
        animated = style in ANIMATED_STYLES
        if animated and not shutil.which("ffmpeg"):
            logger.warning("未找到 ffmpeg，改为生成静态封面")
            animated = False
        _variant, index = get_cover_style_parts(style)
        info = style_info(index)

        fonts = p._fonts.title_fonts(
            title,
            info.type,
            zh_preset=p._zh_font_preset,
            en_preset=p._en_font_preset,
            zh_custom=p._zh_font_custom,
            en_custom=p._en_font_custom,
            zh_font_path=p._zh_font_path,
            en_font_path=p._en_font_path,
        )
        if not fonts:
            p._failure_reason = "字体下载失败，请检查网络或在设置里指定字体"
            return False

        letter_percent = lambda v: None if v is None else v / 100.0
        spec = apply_overrides(
            info.type,
            main_size=optional_number(p._zh_font_size),
            sub_size=optional_number(p._en_font_size),
            scale=to_number(p._title_scale, 1.0, float),
            offset_y=optional_number(p._zh_font_offset),
            spacing=optional_number(p._title_spacing),
            sub_line_gap=optional_number(p._en_line_spacing),
            main_tracking=letter_percent(optional_number(p._zh_letter_spacing)),
            sub_tracking=letter_percent(optional_number(p._en_letter_spacing)),
        )

        display_font = None
        if info.display:
            display_path = p._fonts.resolve_font("展示", info.display, "", "style")
            display_font = str(display_path) if display_path else None

        library_dir = Path(material_dir) if material_dir is not None else self._library_work_dir(library_name)
        if not library_dir.is_dir() or not any(
            entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS for entry in library_dir.iterdir()
        ):
            p._failure_reason = p._failure_reason or "没有可用的素材图片"
            return False

        if animated and p._preview_mode:
            width, height = PREVIEW_SIZE
        elif animated:
            width, height = (int(v) for v in p._animation_resolution.split("x"))
        else:
            width, height = int(p._resolution_config.width), int(p._resolution_config.height)

        bg_mode = "config" if (force_bg_color or config_bg_color) else p._bg_color_mode
        item_count = max(info.slots, int(p._animation_image_count)) if animated else info.slots
        anim_format = "webp" if p._preview_mode else p._animation_format

        return create_cover(
            index,
            animated,
            library_dir,
            title,
            fonts,
            spec,
            (width, height),
            image_count=item_count,
            blur_size=50 if p._blur_size is None else p._blur_size,
            color_ratio=0.8 if p._color_ratio is None else p._color_ratio,
            bg_color_config={
                "mode": bg_mode,
                "custom_color": p._custom_bg_color,
                "config_color": config_bg_color,
            },
            animation_duration=10 if p._preview_mode else p._animation_duration,
            animation_fps=10 if p._preview_mode else p._animation_fps,
            animation_reduce_colors="medium" if p._preview_mode else p._animation_reduce_colors,
            animation_format=anim_format,
            stop_event=p._event,
            display_font=display_font,
            fast_preview=bool(p._preview_mode),
        )
