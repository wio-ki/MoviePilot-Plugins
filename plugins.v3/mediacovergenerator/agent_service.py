"""
动态封面工坊 AI 智能体业务服务层（由 Agent 工具集调用，与插件主类解耦）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import yaml
from apscheduler.triggers.cron import CronTrigger

from app.sdk import scheduler as scheduler_sdk
from app.sdk.logging import logger

from app.plugins.mediacovergenerator.agent_tools import _resolve_style_index
from app.plugins.mediacovergenerator.config_store import sanitize_rotate_styles
from app.plugins.mediacovergenerator.constants import (
    ANIMATION_FORMATS,
    ANIMATION_RESOLUTIONS,
    STYLE_COUNT,
    VALID_SORT_OVERRIDES,
    style_label,
)
from app.plugins.mediacovergenerator.services.media_source import (
    parse_title_config,
    title_config_from_libraries,
)
from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, style_info
from app.plugins.mediacovergenerator.services.media_source import search_library_items
from app.plugins.mediacovergenerator.ui_presets import THEME_PACKS, TYPOGRAPHY_PRESETS, get_theme_pack
from app.plugins.mediacovergenerator.utils.image_manager import ResolutionConfig


class AgentBusinessService:
    """封装智能体工具所需的查询、换风格、全量配置修改、历史管理和维护业务逻辑。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    @staticmethod
    def _format_rotate_pool(pool: List[int]) -> str:
        clean = sanitize_rotate_styles(pool)
        if not clean:
            return f"默认顺序循环（01-{STYLE_COUNT:02d}）"
        labels = " → ".join(f"{idx:02d} {style_info(idx).name}" for idx in clean)
        return f"按序 {len(clean)} 款（{labels}）"

    @staticmethod
    def _parse_rotate_styles_input(raw: Any) -> Tuple[Optional[List[int]], Optional[str]]:
        if not isinstance(raw, list):
            return None, "rotate_styles 必须是风格编号或中文名列表（传空列表 [] 恢复全部 16 款轮换）。"
        resolved: List[int] = []
        seen = set()
        invalid: List[str] = []
        for entry in raw:
            idx = _resolve_style_index(entry)
            if idx is None:
                invalid.append(str(entry))
            elif idx not in seen:
                seen.add(idx)
                resolved.append(idx)
        if invalid:
            available = "、".join(f"{e.index:02d} {e.name}" for e in STYLE_CATALOG)
            return None, f"未识别轮换风格：{'、'.join(invalid)}。可选风格：{available}"
        return resolved, None

    def _apply_library_rotate_styles_map(
        self, mapping: Any, *, auto_enable: bool = True
    ) -> Tuple[List[str], Optional[str]]:
        """校验并批量保存多个媒体库的独立轮换风格范围。"""
        p = self.plugin
        if not isinstance(mapping, dict) or not mapping:
            return [], "library_rotate_styles 必须为非空对象，格式如 {'电影': ['1', '3', '5'], '日漫': ['2', '3', '8']}。"

        validated: List[Tuple[str, str, List[int]]] = []
        for lib_query, raw_styles in mapping.items():
            lib_name = str(lib_query or "").strip()
            resolved_key = p._resolve_library_key_by_name(lib_name)
            if not resolved_key:
                names = "、".join((item.get("library") or item["name"]) for item in p._all_libraries) or "无"
                return [], f"未找到名为「{lib_name}」的媒体库。可用媒体库：{names}"
            parsed_pool, err = self._parse_rotate_styles_input(raw_styles)
            if err:
                return [], f"媒体库「{lib_name}」的轮换范围无效：{err}"
            lib_label = next(
                (item.get("library") or item["name"] for item in p._all_libraries if item["value"] == resolved_key),
                lib_name,
            )
            validated.append((resolved_key, lib_label, parsed_pool or []))

        notices: List[str] = []
        any_non_empty = False
        for lib_key, lib_label, pool in validated:
            ov = p._get_library_override(lib_key)
            ov["rotate_styles"] = pool
            p._save_library_override(lib_key, ov)
            if pool:
                any_non_empty = True
                labels = "、".join(f"{idx:02d} {style_info(idx).name}" for idx in pool)
                notices.append(f"「{lib_label}」独立轮换={labels}")
            else:
                notices.append(f"「{lib_label}」已清除独立轮换池（恢复跟随全局）")

        if auto_enable and any_non_empty and not p._rotate_style:
            p._rotate_style = True
            p._update_config()
            notices.append("定时轮换风格=开（已自动开启）")
        p._publish_event("state_changed", {"reason": "library_rotate_styles"})
        return notices, None

    def describe_status(
        self,
        *,
        include_styles: bool = True,
        include_config: bool = False,
        include_history: bool = False,
        include_typography_presets: bool = False,
        history_limit: int = 15,
    ) -> str:
        p = self.plugin
        variant, index = p._get_cover_style_parts()
        info = style_info(index)
        task = p._snapshot_task()
        last_time, last_message = p._run_summary()
        status_map = p.get_data("library_status") or {}
        preview_meta = p._local_preview_meta()
        fmt_label = "动态 WebP" if p._animation_format == "webp" else "动态 GIF"
        rotate_pool = sanitize_rotate_styles(getattr(p, "_rotate_styles", None))
        custom_rotate_libs = sum(
            1
            for ov in (getattr(p, "_library_overrides", None) or {}).values()
            if isinstance(ov, dict) and sanitize_rotate_styles(ov.get("rotate_styles"))
        )
        custom_lib_suffix = f"，另有 {custom_rotate_libs} 个库设了独立轮换池" if custom_rotate_libs else ""
        rotate_cron = str(getattr(p, "_rotate_cron", "") or "").strip()
        rotate_summary = (
            f"已开启（计划：{rotate_cron or '未设 Cron'}；全局：{self._format_rotate_pool(rotate_pool)}{custom_lib_suffix}）"
            if p._rotate_style
            else "未开启"
        )
        lines = [
            f"插件状态：{'已启用' if p._enabled else '未启用'}（版本 v{p.plugin_version}）",
            f"默认风格：{index:02d} {info.name}（{fmt_label if variant == 'animated' else '静态高清'}）",
            f"风格轮换：{rotate_summary}",
            (
                f"运行状态：生成中 {task.get('done', 0)}/{task.get('total', 0)} {task.get('library', '')}"
                if task.get("running")
                else "运行状态：空闲"
            ),
            f"本地 16 款风格预览：{'已生成（' + str(preview_meta.get('library', '')) + '）' if preview_meta else '无（使用默认示例图）'}",
        ]
        if last_time:
            lines.append(f"上次运行：{last_time} · {last_message}")
        if p._all_libraries:
            lines.append(f"\n媒体库列表（共 {len(p._all_libraries)} 个）：")
            for item in p._all_libraries:
                key = item["value"]
                own = p._library_styles.get(key)
                ov = p._get_library_override(key)
                st = status_map.get(key) or {}
                style_desc = style_label(*p._get_cover_style_parts(own)[::-1]) if own else "跟随默认"
                flags = []
                if not p._in_batch(key, item.get("type")):
                    flags.append("未纳入批量")
                if ov["locked"]:
                    flags.append("已锁定")
                if ov["sort_by"]:
                    flags.append(f"排序={ov['sort_by']}")
                if ov["bg_color"]:
                    flags.append(f"点缀色={ov['bg_color']}")
                if ov["custom_dir"]:
                    flags.append(f"素材目录={ov['custom_dir']}")
                if ov.get("rotate_styles"):
                    lib_pool_str = " → ".join(f"{idx:02d} {style_info(idx).name}" for idx in ov["rotate_styles"])
                    flags.append(f"独立轮换={lib_pool_str}")
                flag_str = f" [{'、'.join(flags)}]" if flags else ""
                lib_type = str(item.get("type") or "").strip().lower()
                type_suffix = f"/{lib_type}" if lib_type and lib_type not in ("movies", "tvshows") else ""
                st_msg = str(st.get("message") or "").strip() if st else ""
                st_outcome = str(st.get("outcome") or "") if st else ""
                st_detail = f"（{st_msg}）" if st_msg and st_outcome != "uploaded" else ""
                st_str = f" | 最近：{st.get('time', '')} {st_outcome}{st_detail}" if st else ""
                lines.append(
                    f"- {item.get('library') or item['name']}（{item['server']}{type_suffix}）：{style_desc}{flag_str}{st_str}"
                )
        else:
            lines.append("当前未发现已连接媒体库。")

        if include_config:
            avail_servers = [cfg.name for cfg in p._server_configs()] if hasattr(p, "_server_configs") else []
            lines.extend([
                "\n当前完整配置：",
                f"- 基础：AI视觉审美选图={'开' if getattr(p, '_ai_aesthetic', False) else '关'} | 已选服务器={p._selected_servers or '无'}（可用：{avail_servers or '无'}） | 定时更新现有封面Cron={p._cron or '未设置'} | 定时轮换风格={'开' if p._rotate_style else '关'}(Cron={rotate_cron or '未设置'}) | 全库轮换顺序={self._format_rotate_pool(rotate_pool)} | 入库监控={'开' if p._transfer_monitor else '关'}(延迟{p._delay}s) | 完成通知={'开' if p._notify else '关'} | 全局排序={p._sort_by} | 极空间定时仅本地={'开' if p._zspace_scheduled_local else '关'}",
                f"- 纳入批量库：{p._include_libraries or '全部启用媒体库'}",
                f"- 外观：静态分辨率={p._resolution} | 优先主图={p._use_primary} | 模糊半径={p._blur_size} | 色彩融合={p._color_ratio} | 点缀色模式={p._bg_color_mode}({p._custom_bg_color or '默认'})",
                f"- 字体排版：中文预设={p._zh_font_preset} | 英文预设={p._en_font_preset} | 自定义中/英={p._zh_font_custom or '无'}/{p._en_font_custom or '无'} | 缩放={p._title_scale} | 字号中/英={p._zh_font_size}/{p._en_font_size} | 偏移={p._zh_font_offset} | 行距={p._title_spacing}/{p._en_line_spacing} | 字距={p._zh_letter_spacing}/{p._en_letter_spacing}",
                f"- 动图：格式={p._animation_format} | 时长={p._animation_duration}s | 帧率={p._animation_fps}fps | 分辨率={p._animation_resolution} | 降色={p._animation_reduce_colors} | 轮播张数={p._animation_image_count}",
                f"- 目录与历史：保存历史={'开' if p._save_recent_covers else '关'} | 单库保留={p._covers_history_limit_per_library} | 页面展示上限={p._covers_page_history_limit} | 容量上限={p._max_cache_mb}MB | 素材目录={p._covers_input or '默认'} | 输出目录={p._covers_output or '默认'}",
                f"- 标题配置：{'已配置（' + str(len((p._title_config or '').splitlines())) + ' 行）' if (p._title_config or '').strip() else '未配置（使用库原名）'}",
            ])

        if include_history:
            covers = p._storage.list_saved_covers(p._covers_output or "")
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

    def update_style(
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
        rotate_styles: Optional[List[str]] = None,
        library_rotate_styles: Optional[Dict[str, List[str]]] = None,
        theme_pack: Optional[str] = None,
        generate: bool = False,
        pin_titles: Optional[List[str]] = None,
        exclude_titles: Optional[List[str]] = None,
        clear_pins: bool = False,
        clear_excludes: bool = False,
    ) -> str:
        p = self.plugin
        if theme_pack:
            pack = get_theme_pack(theme_pack)
            if not pack:
                names = "、".join(f"{tp['name']}（{tp['id']}）" for tp in THEME_PACKS)
                return f"未找到整库主题套装「{theme_pack}」。可选主题：{names}"
            res = p.api_apply_theme_pack(pack_id=pack["id"], generate=bool(generate))
            return res.message or f"已套用主题「{pack['name']}」"

        rotate_notices: List[str] = []
        if library_rotate_styles is not None:
            lib_notices, err = self._apply_library_rotate_styles_map(library_rotate_styles, auto_enable=True)
            if err:
                return err
            rotate_notices.extend(lib_notices)

        if rotate_styles is not None:
            if library_name:
                lib_notices, err = self._apply_library_rotate_styles_map({library_name: rotate_styles}, auto_enable=True)
                if err:
                    return err
                rotate_notices.extend(lib_notices)
            else:
                parsed_pool, err = self._parse_rotate_styles_input(rotate_styles)
                if err:
                    return err
                p._rotate_styles = parsed_pool or []
                if p._rotate_styles and not p._rotate_style:
                    p._rotate_style = True
                    rotate_notices.append(f"已设置全局轮换范围为{self._format_rotate_pool(p._rotate_styles)}并开启定时轮换")
                else:
                    rotate_notices.append(f"已设置全局轮换范围为{self._format_rotate_pool(p._rotate_styles)}")
                p._update_config()
                p._publish_event("state_changed", {"reason": "rotate_styles_pool"})

        rotate_pool_notice = "；".join(rotate_notices)

        if batch_action:
            act = str(batch_action).strip().lower()
            if act == "reset_all":
                res = p.api_reset_library_styles(confirmed=True)
                return res.message or ("已让全部媒体库恢复跟随默认风格" if res.success else "操作失败")
            if act in ("assign_styles", "assign_and_generate"):
                res = p.api_assign_styles(generate=(act == "assign_and_generate"), confirmed=True)
                return res.message or ("已按顺序分配动态风格" if res.success else "操作失败")
            if act in ("rotate", "rotate_and_generate"):
                do_gen = (act == "rotate_and_generate") or bool(generate)
                res = p.api_rotate_styles(payload=None, generate=do_gen)
                base_msg = res.message or "风格已轮换"
                return f"{rotate_pool_notice}；{base_msg}" if rotate_pool_notice else base_msg
            return f"不支持的批量操作「{batch_action}」，可选：reset_all、assign_styles、assign_and_generate、rotate、rotate_and_generate。"

        if rotate_pool_notice and not any(
            [
                style_index is not None,
                variant is not None,
                reset_to_default,
                locked is not None,
                sort_by is not None,
                bg_color is not None,
                custom_dir is not None,
                pin_titles,
                exclude_titles,
                clear_pins,
                clear_excludes,
            ]
        ):
            if generate:
                res = p.api_rotate_styles(payload=None, generate=True)
                return f"{rotate_pool_notice}；{res.message or '已轮换并开始生成'}"
            return f"{rotate_pool_notice}。如需立即按新范围轮换并生成封面，可直接告诉我。"

        target_key = ""
        target_label = "全部媒体库（默认风格）"
        if library_name:
            resolved = p._resolve_library_key_by_name(library_name)
            if not resolved:
                names = "、".join((item.get("library") or item["name"]) for item in p._all_libraries) or "无"
                return f"未找到名为「{library_name}」的媒体库。可用媒体库：{names}"
            target_key = resolved
            target_label = next(
                (item.get("library") or item["name"] for item in p._all_libraries if item["value"] == target_key),
                library_name,
            )

        changes: List[str] = [rotate_pool_notice] if rotate_pool_notice else []
        if reset_to_default:
            if not target_key:
                res = p.api_reset_library_styles(confirmed=True)
                return res.message or "已让全部媒体库恢复跟随默认风格。"
            p._set_library_style(target_key, None)
            changes.append("恢复跟随默认风格")
        elif style_index is not None or variant is not None:
            cur_variant, cur_index = p._get_cover_style_parts(
                p._library_style(target_key) if target_key else p._cover_style
            )
            new_variant = variant or cur_variant
            new_index = style_index or cur_index
            new_style = f"{new_variant}_{new_index}"
            p._save_target_style(target_key, new_style)
            changes.append(f"风格改为 {new_index:02d} {style_info(new_index).name}（{'动态' if new_variant == 'animated' else '静态'}）")

        has_override_update = (
            any(v is not None for v in (locked, sort_by, bg_color, custom_dir))
            or bool(pin_titles)
            or bool(exclude_titles)
            or bool(clear_pins)
            or bool(clear_excludes)
        )
        if has_override_update:
            if not target_key:
                return "修改锁定、选片钉选/排除、单库排序、点缀色或自定义素材目录时，请指定目标媒体库名称（library_name）。"
            ov = p._get_library_override(target_key)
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
            if clear_pins:
                ov["pinned_items"] = []
                changes.append("已清空钉选代表作")
            if clear_excludes:
                ov["excluded_items"] = []
                changes.append("已清空排除名单")
            if pin_titles or exclude_titles:
                found_lib = p._orchestrator.find_library(target_key)
                if not found_lib:
                    return f"暂无法访问媒体库「{target_label}」来检索影片，请先检查媒体服务器连接。"
                service, lib_obj = found_lib
                if pin_titles:
                    pinned = list(ov.get("pinned_items") or [])
                    added_names = []
                    for q_title in pin_titles:
                        hits = search_library_items(service, lib_obj, query=str(q_title), limit=5)
                        if hits:
                            pick = hits[0]
                            pinned = [x for x in pinned if x.get("id") != pick["id"]]
                            pinned.append({"id": pick["id"], "name": pick["name"], "year": pick.get("year", ""), "type": pick.get("type", "")})
                            added_names.append(pick["name"])
                    ov["pinned_items"] = pinned
                    if added_names:
                        changes.append(f"已钉选代表作：{'、'.join(added_names)}")
                    else:
                        changes.append("未在库中匹配到要钉选的片名")
                if exclude_titles:
                    excluded = list(ov.get("excluded_items") or [])
                    ex_names = []
                    for q_title in exclude_titles:
                        hits = search_library_items(service, lib_obj, query=str(q_title), limit=5)
                        if hits:
                            pick = hits[0]
                            excluded = [x for x in excluded if x.get("id") != pick["id"]]
                            excluded.append({"id": pick["id"], "name": pick["name"], "year": pick.get("year", ""), "type": pick.get("type", "")})
                            ex_names.append(pick["name"])
                    ov["excluded_items"] = excluded
                    if ex_names:
                        changes.append(f"已排除剧照：{'、'.join(ex_names)}")
                    else:
                        changes.append("未在库中匹配到要排除的片名")
            p._save_library_override(target_key, ov)

        if not changes:
            return "未提供需要变更的风格、单库覆写或批量操作参数。"
        p._publish_event("state_changed", {"reason": "agent_update", "library": target_key})
        return f"已完成「{target_label}」设置：{'；'.join(changes)}。如需立即生效到媒体服务器，可继续让我生成封面。"

    def trigger_action(self, *, action: str, library_name: Optional[str] = None) -> str:
        p = self.plugin
        act = str(action or "generate").strip().lower()
        if act == "stop":
            _, msg = p.stop_task()
            return msg
        if act == "clear_preview":
            res = p.api_clear_preview()
            return res.message or ("已清除本地预览并恢复示例图" if res.success else "清除预览失败")
        target_key = ""
        if library_name:
            resolved = p._resolve_library_key_by_name(library_name)
            if not resolved:
                names = "、".join((item.get("library") or item["name"]) for item in p._all_libraries) or "无"
                return f"未找到名为「{library_name}」的媒体库。可用媒体库：{names}"
            target_key = resolved
        if act == "preview":
            res = p.api_generate_preview(library=target_key)
            return res.message or ("已开始生成 16 款风格预览" if res.success else "预览启动失败")
        if act in ("local", "retry"):
            res = p.api_generate_now(library=target_key, mode=act)
            return res.message or ("任务已启动" if res.success else "任务启动失败")
        if act != "generate":
            return f"不支持的操作「{action}」，可选：generate、local、retry、preview、clear_preview、stop。"
        err = p._orchestrator.start_generation(library=target_key)
        if err:
            return err
        return f"已在后台启动「{library_name or '全部启用媒体库'}」封面生成任务，完成后会自动更新。"

    def manage_history(
        self,
        *,
        action: str = "list",
        filename: Optional[str] = None,
        library_name: Optional[str] = None,
        limit: int = 20,
    ) -> str:
        p = self.plugin
        act = str(action or "list").strip().lower()
        if act == "list":
            covers = p._storage.list_saved_covers(p._covers_output or "")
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
            res = p.api_delete_saved_cover(file=fname)
            return res.message or ("历史封面已删除" if res.success else "删除失败")
        if act == "apply":
            target_key = ""
            if library_name:
                resolved = p._resolve_library_key_by_name(library_name)
                if not resolved:
                    return f"未找到名为「{library_name}」的媒体库。"
                target_key = resolved
            res = p.api_apply_saved_cover(file=fname, library=target_key)
            return res.message or ("历史封面已应用" if res.success else "应用失败")
        return f"不支持的历史封面操作「{action}」，可选：list、apply、delete。"

    def update_config(self, updates: Dict[str, Any]) -> str:
        p = self.plugin
        if not updates:
            return "未提供需要修改的配置项。"

        changes: List[str] = []
        need_scheduler_refresh = False
        need_server_refresh = False

        if "enabled" in updates:
            p._enabled = bool(updates["enabled"])
            need_scheduler_refresh = True
            changes.append(f"插件启用={'开' if p._enabled else '关'}")
        if "ai_aesthetic" in updates:
            p._ai_aesthetic = bool(updates["ai_aesthetic"])
            if p._ai_aesthetic:
                try:
                    from app.plugins.mediacovergenerator.services.ai_curator import AIAestheticCurator
                    has_vision = AIAestheticCurator.probe_host_vision_support()
                except Exception:
                    has_vision = False
                suffix = "（已检测到宿主视觉AI，二次命中缓存不消耗token）" if has_vision else "（当前宿主未启用视觉AI，将自动回退本地算法）"
                changes.append(f"AI视觉审美选图=开{suffix}")
            else:
                changes.append("AI视觉审美选图=关（仅用本地视觉算法）")
        if "transfer_monitor" in updates:
            p._transfer_monitor = bool(updates["transfer_monitor"])
            changes.append(f"入库自动更新={'开' if p._transfer_monitor else '关'}")
        if "notify" in updates:
            p._notify = bool(updates["notify"])
            changes.append(f"完成通知={'开' if p._notify else '关'}")
        if "cron" in updates:
            cron_val = str(updates["cron"] or "").strip()
            if cron_val:
                try:
                    CronTrigger.from_crontab(cron_val)
                except (TypeError, ValueError) as error:
                    return f"定时更新现有封面 Cron 表达式「{cron_val}」无效：{error}（需为 5 段：分 时 日 月 周）"
            p._cron = cron_val
            need_scheduler_refresh = True
            changes.append(f"定时更新现有封面Cron={cron_val or '已清除'}")
        if "rotate_style" in updates:
            p._rotate_style = bool(updates["rotate_style"])
            need_scheduler_refresh = True
            changes.append(f"定时轮换风格={'开' if p._rotate_style else '关'}")
        if "rotate_cron" in updates:
            rotate_cron_val = str(updates["rotate_cron"] or "").strip()
            if rotate_cron_val:
                try:
                    CronTrigger.from_crontab(rotate_cron_val)
                except (TypeError, ValueError) as error:
                    return f"定时轮换风格 Cron 表达式「{rotate_cron_val}」无效：{error}（需为 5 段：分 时 日 月 周）"
            p._rotate_cron = rotate_cron_val
            need_scheduler_refresh = True
            changes.append(f"定时轮换风格Cron={rotate_cron_val or '已清除'}")
            if rotate_cron_val and "rotate_style" not in updates and not p._rotate_style:
                p._rotate_style = True
                changes.append("定时轮换风格=开（已自动开启）")
        if "rotate_styles" in updates:
            parsed_pool, err = self._parse_rotate_styles_input(updates["rotate_styles"])
            if err:
                return err
            p._rotate_styles = parsed_pool or []
            changes.append(f"轮换风格范围={self._format_rotate_pool(p._rotate_styles)}")
            if p._rotate_styles and "rotate_style" not in updates and not p._rotate_style:
                p._rotate_style = True
                changes.append("定时轮换风格=开（已自动开启）")
        if "library_rotate_styles" in updates:
            auto_en = "rotate_style" not in updates
            lib_notices, err = self._apply_library_rotate_styles_map(updates["library_rotate_styles"], auto_enable=auto_en)
            if err:
                return err
            changes.extend(lib_notices)
        if "delay" in updates:
            p._delay = max(5, min(3600, int(updates["delay"])))
            changes.append(f"入库更新延迟={p._delay}秒")
        if "selected_servers" in updates:
            raw_servers = updates["selected_servers"]
            if not isinstance(raw_servers, list):
                return "selected_servers 必须是媒体服务器名称列表。"
            p._selected_servers = list(dict.fromkeys(str(s).strip() for s in raw_servers if str(s).strip()))
            need_server_refresh = True
            changes.append(f"媒体服务器={p._selected_servers or '已清空'}")
        if "sort_by" in updates:
            sort_val = str(updates["sort_by"] or "").strip()
            if sort_val not in ("Random", "DateCreated", "PremiereDate"):
                return f"不支持的全局排序「{sort_val}」，可选：Random、DateCreated、PremiereDate。"
            p._sort_by = sort_val
            changes.append(f"全局选图排序={sort_val}")
        if "zspace_scheduled_local" in updates:
            p._zspace_scheduled_local = bool(updates["zspace_scheduled_local"])
            changes.append(f"极空间定时仅本地={'开' if p._zspace_scheduled_local else '关'}")

        if need_server_refresh:
            p._reload_servers_and_libraries()

        if "include_libraries" in updates:
            raw_libs = updates["include_libraries"]
            if not isinstance(raw_libs, list):
                return "include_libraries 必须是列表。"
            resolved_keys: List[str] = []
            for entry in raw_libs:
                name = str(entry or "").strip()
                if not name:
                    continue
                matched = p._resolve_library_key_by_name(name)
                resolved_keys.append(matched or name)
            p._include_libraries = list(dict.fromkeys(resolved_keys))
            changes.append(f"纳入批量媒体库={p._include_libraries or '全部媒体库'}")

        if "resolution" in updates:
            res_val = str(updates["resolution"] or "").strip()
            if res_val not in ("1080p", "720p", "480p"):
                return "resolution 仅支持 1080p、720p 或 480p。"
            p._resolution = res_val
            try:
                p._resolution_config = ResolutionConfig(p._resolution)
            except Exception:
                p._resolution_config = ResolutionConfig("720p")
            changes.append(f"静态分辨率={res_val}")
        if "use_primary" in updates:
            up_val = str(updates["use_primary"]).strip().lower()
            if up_val not in ("auto", "true", "false"):
                return "use_primary 仅支持 auto、true 或 false。"
            p._use_primary = "auto" if up_val == "auto" else (up_val == "true")
            changes.append(f"优先主图={up_val}")
        if "blur_size" in updates:
            p._blur_size = max(0, min(200, int(updates["blur_size"])))
            changes.append(f"模糊半径={p._blur_size}")
        if "color_ratio" in updates:
            p._color_ratio = round(max(0.0, min(1.0, float(updates["color_ratio"]))), 2)
            changes.append(f"色彩融合={p._color_ratio}")
        if "bg_color_mode" in updates:
            mode_val = str(updates["bg_color_mode"] or "").strip().lower()
            if mode_val not in ("auto", "image", "custom"):
                return "bg_color_mode 仅支持 auto（风格默认）、image（从图片提取）或 custom（统一自定义颜色）。"
            p._bg_color_mode = mode_val
            changes.append(f"点缀色模式={mode_val}")
        if "custom_bg_color" in updates:
            color_val = str(updates["custom_bg_color"] or "").strip()
            if color_val and not re.fullmatch(r"#[0-9a-fA-F]{6}", color_val):
                return f"自定义点缀色「{color_val}」格式无效，请使用 #RRGGBB。"
            p._custom_bg_color = color_val
            if color_val and "bg_color_mode" not in updates:
                p._bg_color_mode = "custom"
            changes.append(f"自定义点缀色={color_val or '已清空'}")

        if "title_config" in updates:
            raw_yaml = str(updates["title_config"] or "")
            _, err = parse_title_config(raw_yaml)
            if err:
                return f"标题 YAML 配置校验失败：{err}"
            p._title_config = raw_yaml
            p._title_config_error = ""
            changes.append("已更新标题 YAML 配置")
        if updates.get("fill_title_template"):
            if not p._all_libraries:
                p._reload_servers_and_libraries()
            p._title_config = title_config_from_libraries(p._all_libraries, existing=p._title_config or "")
            _, p._title_config_error = parse_title_config(p._title_config or "")
            changes.append("已按当前媒体库自动填充标题配置模板")
        if isinstance(updates.get("set_library_title"), dict):
            spec = updates["set_library_title"]
            lib_name = str(spec.get("library") or "").strip()
            if not lib_name:
                return "set_library_title 必须包含 library 字段（媒体库名称）。"
            resolved = p._resolve_library_key_by_name(lib_name)
            if resolved:
                lib_name = next(
                    (item.get("library") or item["name"] for item in p._all_libraries if item["value"] == resolved),
                    lib_name,
                )
            parsed, _ = parse_title_config(p._title_config or "")
            existing = list(parsed.get(lib_name) or [])
            zh_title = str(spec["zh_title"]).strip() if "zh_title" in spec else (str(existing[0]) if len(existing) > 0 else lib_name)
            en_title = str(spec["en_title"]).strip() if "en_title" in spec else (str(existing[1]) if len(existing) > 1 else "")
            color = str(spec["color"]).strip() if "color" in spec else (str(existing[2]) if len(existing) > 2 else "")
            if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                return f"点缀色「{color}」格式无效，请使用 #RRGGBB。"
            entry_list = [zh_title, en_title]
            if color:
                entry_list.append(color)
            parsed[lib_name] = entry_list
            new_yaml = yaml.safe_dump(parsed, allow_unicode=True, sort_keys=False)
            _, err = parse_title_config(new_yaml)
            if err:
                return f"更新媒体库标题失败：{err}"
            p._title_config = new_yaml
            p._title_config_error = ""
            changes.append(f"已更新「{lib_name}」封面标题（中文={zh_title}，英文={en_title or '空'}{('，点缀色=' + color) if color else ''}）")

        if updates.get("reset_typography"):
            p._reset_typography()
            changes.append("已重置全部字体与排版微调为风格默认")
        if "typography_preset" in updates:
            query = str(updates["typography_preset"] or "").strip().lower()
            matched_preset = next(
                (item for item in TYPOGRAPHY_PRESETS if item["key"].lower() == query or item["name"].lower() == query),
                None,
            )
            if not matched_preset:
                opts = "、".join(f"{item['key']}({item['name']})" for item in TYPOGRAPHY_PRESETS)
                return f"未识别字体预设「{updates['typography_preset']}」，可选：{opts}"
            p._zh_font_preset = matched_preset["values"]["zh_font_preset"]
            p._en_font_preset = matched_preset["values"]["en_font_preset"]
            changes.append(f"字体预设改为「{matched_preset['name']}」")
        valid_fonts = {spec["value"] for spec in p._fonts.get_presets(resolve_files=False)[0]}
        if "zh_font_preset" in updates:
            val = str(updates["zh_font_preset"] or "").strip()
            if val not in valid_fonts:
                return f"中文字体预设「{val}」无效，可选：{', '.join(sorted(valid_fonts))}"
            p._zh_font_preset = val
            changes.append(f"中文字体预设={val}")
        if "en_font_preset" in updates:
            val = str(updates["en_font_preset"] or "").strip()
            if val not in valid_fonts:
                return f"英文字体预设「{val}」无效，可选：{', '.join(sorted(valid_fonts))}"
            p._en_font_preset = val
            changes.append(f"英文字体预设={val}")
        if "zh_font_custom" in updates:
            p._zh_font_custom = str(updates["zh_font_custom"] or "").strip()
            changes.append(f"自定义中文字体={p._zh_font_custom or '已清空'}")
        if "en_font_custom" in updates:
            p._en_font_custom = str(updates["en_font_custom"] or "").strip()
            changes.append(f"自定义英文字体={p._en_font_custom or '已清空'}")
        if "title_scale" in updates:
            p._title_scale = round(max(0.5, min(2.0, float(updates["title_scale"]))), 2)
            changes.append(f"标题缩放={p._title_scale}")
        for attr, field, label in (
            ("_zh_font_size", "zh_font_size", "中文字号"),
            ("_en_font_size", "en_font_size", "英文字号"),
        ):
            if field in updates:
                v = int(updates[field])
                setattr(p, attr, None if v <= 0 else v)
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
                setattr(p, attr, v)
                changes.append(f"{label}={v}")

        if "animation_duration" in updates:
            p._animation_duration = max(1, min(60, int(updates["animation_duration"])))
            changes.append(f"动图时长={p._animation_duration}秒")
        if "animation_fps" in updates:
            p._animation_fps = max(1, min(30, int(updates["animation_fps"])))
            changes.append(f"动图帧率={p._animation_fps}fps")
        if "animation_resolution" in updates:
            val = str(updates["animation_resolution"] or "").strip()
            if val not in ANIMATION_RESOLUTIONS:
                return f"animation_resolution 仅支持：{'、'.join(ANIMATION_RESOLUTIONS)}"
            p._animation_resolution = val
            changes.append(f"动图分辨率={val}")
        if "animation_format" in updates:
            val = str(updates["animation_format"] or "").strip().lower()
            if val not in ANIMATION_FORMATS:
                return f"animation_format 仅支持：{'、'.join(ANIMATION_FORMATS)}"
            p._animation_format = val
            changes.append(f"动图格式={val}")
        if "animation_reduce_colors" in updates:
            val = str(updates["animation_reduce_colors"] or "").strip().lower()
            if val not in ("off", "medium", "strong"):
                return "animation_reduce_colors 仅支持 off、medium 或 strong。"
            p._animation_reduce_colors = val
            changes.append(f"动图降色={val}")
        if "animation_image_count" in updates:
            p._animation_image_count = max(3, min(12, int(updates["animation_image_count"])))
            changes.append(f"动图轮播张数={p._animation_image_count}")

        if "save_recent_covers" in updates:
            p._save_recent_covers = bool(updates["save_recent_covers"])
            changes.append(f"保存历史封面={'开' if p._save_recent_covers else '关'}")
        if "covers_history_limit_per_library" in updates:
            p._covers_history_limit_per_library = max(1, min(100, int(updates["covers_history_limit_per_library"])))
            changes.append(f"单库历史保留上限={p._covers_history_limit_per_library}")
        if "covers_page_history_limit" in updates:
            p._covers_page_history_limit = max(1, min(500, int(updates["covers_page_history_limit"])))
            changes.append(f"历史页展示上限={p._covers_page_history_limit}")
        if "max_cache_mb" in updates:
            p._max_cache_mb = max(0, min(4096, int(updates["max_cache_mb"])))
            changes.append(f"磁盘容量配额={p._max_cache_mb}MB")
        if "covers_input" in updates:
            p._covers_input = str(updates["covers_input"] or "").strip()
            changes.append(f"自定义素材根目录={p._covers_input or '默认'}")
        if "covers_output" in updates:
            p._covers_output = str(updates["covers_output"] or "").strip()
            changes.append(f"历史封面输出目录={p._covers_output or '默认'}")

        if not changes:
            return "未检测到有效的配置变更。"

        p._update_config()
        if need_scheduler_refresh:
            try:
                scheduler_sdk.update_plugin_job(p._instance_id())
            except Exception as error:
                logger.debug(f"刷新插件定时任务失败：{error}")
        p._publish_event("state_changed", {"reason": "agent_config_update"})
        return f"已保存动态封面工坊配置：{'；'.join(changes)}。"

    def maintain(self, *, action: str) -> str:
        p = self.plugin
        act = str(action or "").strip().lower()
        if act == "clean_images":
            res = p.api_clean_images(confirmed=True)
            return res.message or ("图片缓存已清理" if res.success else "图片缓存清理失败")
        if act == "clean_fonts":
            res = p.api_clean_fonts(confirmed=True)
            return res.message or ("字体缓存已清理" if res.success else "字体缓存清理失败")
        if act == "refresh_servers":
            count = p._reload_servers_and_libraries()
            p._update_config()
            p._publish_event("state_changed", {"reason": "agent_refresh_servers"})
            return f"已刷新媒体服务器连接，共发现 {count} 个媒体库。"
        return f"不支持的维护操作「{action}」，可选：clean_images、clean_fonts、refresh_servers。"
