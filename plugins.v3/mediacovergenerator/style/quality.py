"""
选图与精准取景引擎（v4）：
一、严格裁图四款（01 序幕 · 04 预告 · 05 环幕 · 16 窥视）—— 选图与渲染 1:1 共用同一套精准几何裁图引擎：
  - `find_best_rect_crop()`：01 序幕（0.604 竖条）与 05 环幕（0.848 近方卡）共用；检查全部可见人物，强制左右留白边距、
    顶部头发余量、底部标题暗幕避让与旁人断臂/半肩残影拦截（`body_bleed`），无脸图校验裁切窗内真实锐度与主体聚焦度；
  - `find_best_slant_window()`：04 预告（斜率 0.205 平行四边形斜窗 + 右下播放键）专用；用精确斜切多边形积分图确保全部
    人脸稳落斜窗安全核心内，杜绝斜边削脸与播放键遮挡；
  - `find_best_eye_window()`：16 窥视（杏仁眼窗）严格升级版；要求全部入眼人物 `raw_cov >= 0.985` 零眼睑削头，拦截
    无头衣领/躯干穿帮与刺眼白底棚拍图，确保画面贴合暗黑血脉氛围；
  - 4 款裁图样式共享同一份 384px 含侧脸检测缓存（`crop384`），预览全跑 16 款时只需检测一次，其余 3 款毫秒级复用。

二、其余 12 款整图样式（02/03/06/07/08/09/10/11/12/13/14/15）—— 零瑕疵影院美学精选：
  - 拦截纯白/浅灰棚拍抠图底色（`studio_white_frac` + `bright_border_frac`）；
  - 拦截上下大块死黑/死白横幅色块（`bot_slab_black_frac` / `bot_slab_white_frac`）；
  - 拦截多格拼接海报的硬切分缝（`split_seam`）；
  - 拦截原图本身已贴边削额/削脸的人像（`source_face_edge_clip`）与过度拥挤群像；
  - 拦截仅靠边框/字幕拉高全局锐度但主体发虚的伪高清截图（`interior_sharpness_med`）；
  - 03 404 分区校验左右两个「4」透字区防发白消失；13 焦距校验右上角白色 EVF 镜头参数可读性；
  - 8×8 低频结构指纹 + 色相闭环 MMR 排布，防撞色更防构图雷同。
"""
from dataclasses import dataclass, field, replace as dc_replace
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from app.plugins.mediacovergenerator.style.faces import detect_faces

# 选图算法版本标识：v25.1（v25 冻结参数 + 384px 真人正脸提速防漏检 + 持久化磁盘缓存）
QUALITY_ALGO_VERSION = "v25.1"
CROP_BOX_SIDECAR = ".mcg_crops.json"

# 16 窥视暗黑/恐怖/悬疑题材亲和关键词与明亮甜宠冲突关键词
_DARK_MOOD_GENRES = (
    "恐怖", "惊悚", "悬疑", "犯罪", "黑暗", "血腥", "灵异", "丧尸", "僵尸", "鬼怪", "暗黑", "黑帮", "惊栗",
    "horror", "thriller", "mystery", "crime", "noir", "slasher", "gore", "zombie",
)
_BRIGHT_CLASH_GENRES = (
    "喜剧", "爱情", "家庭", "儿童", "少儿", "音乐", "歌舞", "综艺", "真人秀", "脱口秀",
    "comedy", "romance", "family", "kids", "children", "musical", "variety", "reality",
)

# 04 预告 / 16 窥视在 16:9 画布上的真实 1:1 窗口占比（横图按 1:1 画布比例，竖图采用全宽优先等比裁剪）
TRAILER_CANVAS_W_FRAC = 0.872 - 0.492 + 0.098  # 0.4780（1920px 下 918px）
TRAILER_CANVAS_H_FRAC = 0.925 - 0.075          # 0.8500（1080px 下 918px）
EYE_CANVAS_W_FRAC = 0.930 - 0.070              # 0.8600（1920px 下 1651px）
EYE_CANVAS_H_FRAC = 0.690 - 0.080              # 0.6100（1080px 下 659px）


def _native_cutout_size(
    src_aspect: float,
    canvas_w_frac: float,
    canvas_h_frac: float,
    target_aspect: float,
) -> Tuple[float, float]:
    """
    计算在源图上的零变形等比裁剪窗口尺寸 (win_w, win_h)：
    - 横图（>= POSTER_ASPECT）：按 16:9 画布底图 1:1 原比例裁切；
    - 竖版海报（< POSTER_ASPECT）：采用【全宽优先等比裁剪】（win_w = min(1.0, tgt_a / src_a)），
      彻底避免把竖图强行缩小到 47.8% 半宽导致放大发糊与切脸！
    严格保证 (win_w * src_aspect) / win_h == target_aspect 且 win_w <= 1.0, win_h <= 1.0。
    """
    src_a = max(1e-4, float(src_aspect))
    tgt_a = max(1e-4, float(target_aspect))
    if src_a < POSTER_ASPECT:
        win_w = min(1.0, tgt_a / src_a)
        win_h = win_w * src_a / tgt_a
        if win_h > 1.0:
            win_h = 1.0
            win_w = win_h * tgt_a / src_a
        return (min(1.0, max(0.05, win_w)), min(1.0, max(0.05, win_h)))
    canvas_a = 16.0 / 9.0
    if src_a >= canvas_a:
        win_h = float(canvas_h_frac)
        win_w = win_h * tgt_a / src_a
    else:
        win_w = float(canvas_w_frac)
        win_h = win_w * src_a / tgt_a
    if win_w > 1.0:
        win_w = 1.0
        win_h = win_w * src_a / tgt_a
    if win_h > 1.0:
        win_h = 1.0
        win_w = win_h * tgt_a / src_a
    return (min(1.0, max(0.05, win_w)), min(1.0, max(0.05, win_h)))


def _valid_norm_box(box: Any) -> Optional[Tuple[float, float, float, float]]:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    except (TypeError, ValueError):
        return None
    if not (0.0 <= x0 < x1 <= 1.0001 and 0.0 <= y0 < y1 <= 1.0001):
        return None
    if (x1 - x0) < 0.08 or (y1 - y0) < 0.08:
        return None
    return (max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1))


def save_crop_boxes(directory: Path, style_index: int, boxes_by_slot: Dict[int, Tuple[float, float, float, float]]) -> None:
    """将 04/16 经选图与 AI 裁图审核锁定的精确裁剪框原子写入素材目录旁挂文件，确保渲染 1:1 严格对齐。"""
    sidecar = Path(directory) / CROP_BOX_SIDECAR
    try:
        existing: Dict[str, Any] = {}
        if sidecar.is_file():
            raw = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        style_key = str(int(style_index))
        clean_map: Dict[str, List[float]] = {}
        for slot, box in (boxes_by_slot or {}).items():
            valid = _valid_norm_box(box)
            if valid is not None:
                clean_map[str(int(slot))] = [round(v, 5) for v in valid]
        if clean_map:
            existing[style_key] = clean_map
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            tmp = sidecar.parent / f"{CROP_BOX_SIDECAR}.tmp"
            tmp.write_text(json.dumps(existing, separators=(",", ":")), encoding="utf-8")
            tmp.replace(sidecar)
        elif style_key in existing:
            existing.pop(style_key, None)
            if existing:
                sidecar.write_text(json.dumps(existing, separators=(",", ":")), encoding="utf-8")
            else:
                sidecar.unlink(missing_ok=True)
    except Exception:
        pass


def load_saved_crop_box(
    key: Any,
    style_index: int,
    *,
    src_size: Optional[Tuple[int, int]] = None,
    target_aspect: Optional[float] = None,
) -> Optional[Tuple[float, float, float, float]]:
    """渲染阶段按素材路径读取选图阶段锁定的裁剪框；同时校验像素宽高比防任何拉伸压缩变形。"""
    if not key:
        return None
    raw_path = key[0] if isinstance(key, (tuple, list)) and key else (key if isinstance(key, str) else "")
    if not raw_path:
        return None
    try:
        p = Path(raw_path)
        stem = p.stem
        if not stem.isdigit():
            return None
        sidecar = p.parent / CROP_BOX_SIDECAR
        if not sidecar.is_file():
            return None
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        style_map = data.get(str(int(style_index)))
        if not isinstance(style_map, dict):
            return None
        box = _valid_norm_box(style_map.get(stem))
        if box is not None and src_size is not None and target_aspect is not None:
            sw, sh = max(1, int(src_size[0])), max(1, int(src_size[1]))
            box_aspect = ((box[2] - box[0]) * sw) / max(1e-4, (box[3] - box[1]) * sh)
            if abs(box_aspect - float(target_aspect)) / max(1e-4, float(target_aspect)) > 0.025:
                return None
        return box
    except Exception:
        return None

# 评估用的尺寸：清晰度和特征检测都和尺寸有关，统一缩到这个宽度再算
ASSESS_WIDTH = 480
# 普通整图风格快速人脸检测宽度；4 款裁图风格（01/04/05/16）统一采用 480px 全侧脸高精度检测
FACE_WIDTH = 256
EYE_FACE_WIDTH = 640
CROP_FACE_WIDTH = 640
# 低于这个分数的图，候选够用时不用
ACCEPT_SCORE = -0.8
# 竖版海报的基础加分
POSTER_BONUS = 0.8
# 背景图到这个分数才算好看
GOOD_WIDE_SCORE = 0.3
# 动画的背景图：没有明显毛病就用
GOOD_WIDE_SCORE_ANIME = -0.2
# 原图长边低于前一个值算分辨率低，低于后一个值略微扣分：(海报, 横图)
LOW_RESOLUTION = ((600, 900), (960, 1280))
# 宽高比低于这个值算竖版海报
POSTER_ASPECT = 0.9

# 风格 01 / 04 / 05 / 16 精确裁图几何常数（选图与渲染严格共用！）
GALLERY_ACTIVE_ASPECT = (0.34 * 16.0) / 9.0          # 0.6044
TRAILER_WINDOW_ASPECT = ((0.872 - 0.492 + 0.098) * 16.0) / (0.85 * 9.0)  # 0.9997 (~1.00)
TRAILER_SKEW_FRAC = 0.098 / (0.872 - 0.492 + 0.098)  # 0.2050
SURROUND_CARD_ASPECT = (0.415 * 16.0) / (0.87 * 9.0) # 0.8480

# 风格 16「窥视」精确杏仁眼几何参数（选图评估与 GazeVeins 渲染共用同一套几何！）
EYE_CX = 0.50
EYE_CY = 0.385
EYE_RX = 0.415
EYE_RY = 0.290
EYE_POW = 1.18
EYE_BOX_FRAC = (0.070, 0.080, 0.930, 0.690)
EYE_BOX_ASPECT = ((EYE_BOX_FRAC[2] - EYE_BOX_FRAC[0]) * 16.0) / ((EYE_BOX_FRAC[3] - EYE_BOX_FRAC[1]) * 9.0)

# 需要极高多图色相/结构分离度的风格
_HIGH_DIVERSITY_STYLES = frozenset({1, 5, 6, 8, 9, 10, 11, 12, 14, 15})
_MEDIUM_DIVERSITY_STYLES = frozenset({3, 4, 7, 16})
# 明确要求干净无字背景图的款式（对带片名文字的 Emby Thumb 施加更强降权；01/05 已切换为竖版官方海报优先）
_CLEAN_BACKDROP_STYLES = frozenset({3, 4, 13, 15, 16})
# 严格裁图四款（共享 480px 全侧脸精准几何评估）
CROP_DETAIL_STYLES = frozenset({1, 4, 5, 16})
# 兼容导出
_POSTER_FACE_STYLES = frozenset({8, 11, 14})

_EYE_GRIDS = None
_SLANT_GRIDS = None
_ARCH_MASK_CACHE = None


def _integral_2d(mat: np.ndarray) -> np.ndarray:
    rows, cols = mat.shape
    ig = np.zeros((rows + 1, cols + 1), dtype=np.float64)
    ig[1:, 1:] = mat.cumsum(axis=0).cumsum(axis=1)
    return ig


def _get_eye_grids():
    """预计算 64×36 杏仁眼窗精确可见度与严格安全区积分图（留足眼睑内缩余量，彻底消灭削额头）。"""
    global _EYE_GRIDS
    if _EYE_GRIDS is not None:
        return _EYE_GRIDS
    rows, cols = 36, 64
    u = (np.arange(cols, dtype=np.float32) + 0.5) / cols
    v = (np.arange(rows, dtype=np.float32) + 0.5) / rows
    uu, vv = np.meshgrid(u, v)

    x0_b, y0_b, x1_b, y1_b = EYE_BOX_FRAC
    cx_p = x0_b + uu * (x1_b - x0_b)
    cy_p = y0_b + vv * (y1_b - y0_b)
    nx = (cx_p - EYE_CX) / EYE_RX
    dy = cy_p - EYE_CY
    inside_x = np.abs(nx) < 1.0
    bound = EYE_RY * np.power(np.maximum(0.0, 1.0 - nx * nx), EYE_POW)
    inward = np.where(inside_x, bound - np.abs(dy), -1.0)

    raw_m = (inward > 0.0).astype(np.float32)
    # 严格内缩 0.044 且横向限 |nx| <= 0.84，避免人物挤进尖锐眼角或贴着弧形眼睑被削头
    safe_m = ((inward >= 0.044) & (np.abs(nx) <= 0.84)).astype(np.float32)
    rim_m = np.clip(raw_m - safe_m, 0.0, 1.0)
    sweet_m = safe_m * np.exp(-(((uu - 0.50) / 0.26) ** 2 + ((vv - 0.50) / 0.30) ** 2))

    _EYE_GRIDS = (rows, cols, raw_m, safe_m, rim_m, sweet_m, _integral_2d(raw_m), _integral_2d(safe_m))
    return _EYE_GRIDS


def _get_slant_grids():
    """预计算 48×48 风格 04（预告）平行四边形斜窗精确可见度与安全区积分图（扣除右下角播放键）。"""
    global _SLANT_GRIDS
    if _SLANT_GRIDS is not None:
        return _SLANT_GRIDS
    n = 48
    u = (np.arange(n, dtype=np.float32) + 0.5) / n
    v = (np.arange(n, dtype=np.float32) + 0.5) / n
    uu, vv = np.meshgrid(u, v)

    u_left = TRAILER_SKEW_FRAC * (1.0 - vv)
    u_right = 1.0 - TRAILER_SKEW_FRAC * vv
    raw_m = ((uu >= u_left) & (uu <= u_right)).astype(np.float32)
    # 右下角播放键（位于平行四边形底边右侧）精确避让区
    play_zone = (uu >= 0.55) & (uu <= 0.85) & (vv >= 0.72) & (vv <= 1.00)
    safe_m = (
        (uu >= u_left + 0.055)
        & (uu <= u_right - 0.055)
        & (vv >= 0.04)
        & (vv <= 0.93)
        & (~play_zone)
    ).astype(np.float32)
    rim_m = np.clip(raw_m - safe_m, 0.0, 1.0)
    sweet_m = safe_m * np.exp(-(((uu - 0.50) / 0.28) ** 2 + ((vv - 0.42) / 0.34) ** 2))

    _SLANT_GRIDS = (n, raw_m, safe_m, rim_m, sweet_m, _integral_2d(raw_m), _integral_2d(safe_m))
    return _SLANT_GRIDS


def _get_arch_masks():
    """预计算风格 11（月洞）2:3 半圆拱龛（ARCH=0.44）的 36×24 切角遮罩与积分图。"""
    global _ARCH_MASK_CACHE
    if _ARCH_MASK_CACHE is not None:
        return _ARCH_MASK_CACHE
    rows, cols = 36, 24
    u = (np.arange(cols, dtype=np.float32) + 0.5) / cols
    v = (np.arange(rows, dtype=np.float32) + 0.5) / rows
    uu, vv = np.meshgrid(u, v)
    rx = 0.44
    ry = rx * (2.0 / 3.0)
    cut_left = (uu < rx) & (vv < ry) & ((((uu - rx) / rx) ** 2 + ((vv - ry) / ry) ** 2) > 1.0)
    cut_right = (uu > 1.0 - rx) & (vv < ry) & ((((uu - (1.0 - rx)) / rx) ** 2 + ((vv - ry) / ry) ** 2) > 1.0)
    cut = (cut_left | cut_right).astype(np.float32)
    inside = 1.0 - cut
    _ARCH_MASK_CACHE = (rows, cols, cut, inside, _integral_2d(cut))
    return _ARCH_MASK_CACHE


def _box_integral_mean(ig: np.ndarray, rows: int, cols: int, u0: float, v0: float, u1: float, v1: float) -> float:
    """查询任意归一化矩形 (u0, v0, u1, v1) 在积分图上的覆盖均值，超出 [0,1] 的部分记为 0。"""
    cu0, cu1 = max(0.0, min(1.0, u0)), max(0.0, min(1.0, u1))
    cv0, cv1 = max(0.0, min(1.0, v0)), max(0.0, min(1.0, v1))
    total_area = max(1e-6, (u1 - u0) * (v1 - v0))
    if cu1 <= cu0 or cv1 <= cv0:
        return 0.0
    in_frac = ((cu1 - cu0) * (cv1 - cv0)) / total_area
    c0, c1 = int(cu0 * cols), int(math.ceil(cu1 * cols))
    r0, r1 = int(cv0 * rows), int(math.ceil(cv1 * rows))
    c0, c1 = max(0, min(cols, c0)), max(0, min(cols, c1))
    r0, r1 = max(0, min(rows, r0)), max(0, min(rows, r1))
    if c1 <= c0 or r1 <= r0:
        return 0.0
    cell_sum = ig[r1, c1] - ig[r0, c1] - ig[r1, c0] + ig[r0, c0]
    cell_area = float((c1 - c0) * (r1 - r0))
    return float(min(1.0, (cell_sum / max(1.0, cell_area)) * in_frac))


def _rect_overlap_frac(a0, a1, a2, a3, b0, b1, b2, b3) -> float:
    """矩形 A 与 B 的相交面积占 A 面积的比例。"""
    ix0, ix1 = max(a0, b0), min(a2, b2)
    iy0, iy1 = max(a1, b1), min(a3, b3)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    area_a = max(1e-6, (a2 - a0) * (a3 - a1))
    return float(((ix1 - ix0) * (iy1 - iy0)) / area_a)


def _extract_detailed_heads(faces, image: Optional[Image.Image] = None) -> List[Tuple[float, ...]]:
    """
    从 640px 含侧脸/倾角检测结果中提取全部有效人物，并按【主角重要度】排序（heads[0] 必为第一主角）：
    主角重要度综合「人脸面积（前景最大）+ 人脸实焦锐度（景深实焦）+ 视觉重心」，
    杜绝把背景虚化小配角错当主角！
    返回：(hx0, hy0, hx1, hy1, ex0, ey0, ex1, ey1, bx0, by0, bx1, by1, weight, fh)
    """
    if not faces:
        return []
    max_area = max((f[2] - f[0]) * (f[3] - f[1]) for f in faces) or 1e-6

    # 计算每张人脸内部的真实对焦锐度，前景实焦主角 >> 后景虚化配角
    lap_map = None
    if image is not None:
        try:
            w_i, h_i = image.size
            sc_l = min(1.0, 320.0 / float(max(1, w_i, h_i)))
            lw = max(16, int(round(w_i * sc_l)))
            lh = max(16, int(round(h_i * sc_l)))
            g_im = image.convert("L").resize((lw, lh), Image.Resampling.BILINEAR)
            lap_map = np.asarray(
                g_im.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
                dtype=np.float32,
            ) - 128.0
        except Exception:
            lap_map = None

    raw_items = []
    max_sharp = 1.0
    for x0, y0, x1, y1, _kind in faces:
        fw, fh = max(1e-4, x1 - x0), max(1e-4, y1 - y0)
        area = fw * fh
        area_r = area / max_area
        if area_r < 0.14 and fh < 0.065:
            continue
        f_sharp = 1.0
        if lap_map is not None:
            lh, lw = lap_map.shape
            ix0 = max(0, min(lw - 2, int(round(x0 * lw))))
            ix1 = max(ix0 + 2, min(lw, int(round(x1 * lw))))
            iy0 = max(0, min(lh - 2, int(round(y0 * lh))))
            iy1 = max(iy0 + 2, min(lh, int(round(y1 * lh))))
            patch = lap_map[iy0:iy1, ix0:ix1]
            if patch.size >= 9:
                f_sharp = max(1.0, float(patch.var()))
        if f_sharp > max_sharp:
            max_sharp = f_sharp
        raw_items.append((x0, y0, x1, y1, fw, fh, area_r, f_sharp))

    if not raw_items:
        return []

    scored = []
    max_protag = 1e-6
    for x0, y0, x1, y1, fw, fh, area_r, f_sharp in raw_items:
        sharp_r = (f_sharp / max_sharp) if lap_map is not None else 1.0
        fcx = (x0 + x1) * 0.5
        fcy = (y0 + y1) * 0.5
        dist_c = math.hypot((fcx - 0.50) / 0.48, (fcy - 0.36) / 0.42)
        center_prox = max(0.0, 1.0 - min(1.0, dist_c))
        protag = 0.64 * (area_r ** 0.78) + 0.24 * (sharp_r ** 0.50) + 0.12 * center_prox
        if protag > max_protag:
            max_protag = protag
        scored.append((x0, y0, x1, y1, fw, fh, protag))

    heads = []
    for x0, y0, x1, y1, fw, fh, protag in scored:
        weight = protag / max_protag
        hx0 = max(0.0, x0 - fw * 0.24)
        hx1 = min(1.0, x1 + fw * 0.24)
        hy0 = max(0.0, y0 - fh * 0.42)
        hy1 = min(1.0, y1 + fh * 0.14)
        ex0, ex1 = x0 + fw * 0.12, x1 - fw * 0.12
        ey0, ey1 = y0 + fh * 0.12, y0 + fh * 0.52
        # 肩膀、衣领与手臂残影包络：孤立单主角时确保旁人身体一丝都不探入画面！
        bx0 = max(0.0, x0 - fw * 1.35)
        bx1 = min(1.0, x1 + fw * 1.35)
        by0 = max(0.0, y0 - fh * 0.42)
        by1 = min(1.0, y1 + fh * 2.20)
        heads.append((hx0, hy0, hx1, hy1, ex0, ey0, ex1, ey1, bx0, by0, bx1, by1, weight, fh))
    heads.sort(key=lambda item: -item[12])
    return heads[:6]


def _has_colead(heads: List[Tuple[float, ...]]) -> bool:
    """判断第二张人脸是否为与第一主角旗鼓相当的「并列双主角」（而非后景小配角）。"""
    if len(heads) < 2:
        return False
    w0, fh0 = heads[0][12], max(1e-4, heads[0][13])
    w1, fh1 = heads[1][12], heads[1][13]
    return (w1 / max(1e-4, w0)) >= 0.74 and (fh1 / fh0) >= 0.72


def _detect_peer_skin_heads(
    rgb: Image.Image,
    faces: List[Tuple[float, float, float, float, str]],
) -> List[Tuple[float, float, float, float, str]]:
    """
    主脸肤色自校准连通块补检（<0.5ms）：
    专门补抓 LBP 级联模型容易漏掉的「暗光 3/4 侧脸」与「浅景深虚化旁人」（如雨中双人侧脸、前景主拍背景虚化搭档），
    同时通过主脸真实肤色校验 + 全局暖墙门限 + 人脸长宽比/充实度过滤，确保单人暖色背景/动漫图零误报！
    """
    if not faces:
        return []
    sm = rgb.resize((96, 54), Image.Resampling.BILINEAR)
    ycc = np.asarray(sm.convert("YCbCr"), dtype=np.float32)
    Y, Cb, Cr = ycc[..., 0], ycc[..., 1], ycc[..., 2]
    arr = np.asarray(sm, dtype=np.float32)
    R, G, B = arr[..., 0], arr[..., 1], arr[..., 2]
    base_skin = (
        (Y >= 40.0) & (Y <= 240.0)
        & (Cb >= 77.0) & (Cb <= 128.0)
        & (Cr >= 132.0) & (Cr <= 174.0)
        & (R > G) & (R > B)
        & ((R - np.minimum(G, B)) >= 10.0)
    )

    # 采集全部已检出人脸的真实肤色色度锚点（兼容多肤色同框剧照，避免仅按白皙主脸锚定而漏检深肤色搭档）
    anchors = []
    primary = max(faces, key=lambda f: (f[2] - f[0]) * (f[3] - f[1]))
    pcy = (primary[1] + primary[3]) * 0.5
    for fx0, fy0, fx1, fy1, _fk in faces:
        fw_a, fh_a = max(1e-4, fx1 - fx0), max(1e-4, fy1 - fy0)
        ix0, ix1 = max(0, int((fx0 + fw_a * 0.20) * 96)), min(96, int((fx1 - fw_a * 0.20) * 96))
        iy0, iy1 = max(0, int((fy0 + fh_a * 0.20) * 54)), min(54, int((fy1 - fh_a * 0.20) * 54))
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        f_mask = base_skin[iy0:iy1, ix0:ix1]
        if float(f_mask.mean()) >= 0.30:
            anchors.append((
                float(np.median(Cb[iy0:iy1, ix0:ix1][f_mask])),
                float(np.median(Cr[iy0:iy1, ix0:ix1][f_mask])),
            ))
    if not anchors:
        return []

    dist_c = np.full(Cb.shape, 999.0, dtype=np.float32)
    for cb_m, cr_m in anchors:
        dist_c = np.minimum(dist_c, np.hypot(Cb - cb_m, Cr - cr_m))
    m = (base_skin & (dist_c <= 17.5)).astype(np.float32)
    # 排除整片暖色木墙/金色火光背景，避免误报
    if float(m.mean()) > 0.22:
        return []

    # 屏蔽所有已检出人脸及其正下方颈肩区域，只寻找尚未被发现的旁人头部
    for fx0, fy0, fx1, fy1, _fk in faces:
        fw_f, fh_f = max(1e-4, fx1 - fx0), max(1e-4, fy1 - fy0)
        m[
            max(0, int((fy0 - fh_f * 0.50) * 54)):min(54, int((fy1 + fh_f * 2.10) * 54)),
            max(0, int((fx0 - fw_f * 0.85) * 96)):min(96, int((fx1 + fw_f * 0.85) * 96)),
        ] = 0.0

    m_sm = np.asarray(
        Image.fromarray((m * 255.0).astype(np.uint8), mode="L").filter(ImageFilter.BoxBlur(1)),
        dtype=np.float32,
    ) / 255.0
    bw_bin = m_sm >= 0.48
    H, W = bw_bin.shape
    vis = np.zeros((H, W), dtype=bool)
    face_cys = [(f[1] + f[3]) * 0.5 for f in faces]
    peers: List[Tuple[float, float, float, float, str]] = []

    for r in range(H):
        for c in range(W):
            if not bw_bin[r, c] or vis[r, c]:
                continue
            stack = [(r, c)]
            vis[r, c] = True
            pts = []
            while stack:
                rr, cc = stack.pop()
                pts.append((rr, cc))
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = rr + dr, cc + dc
                    if 0 <= nr < H and 0 <= nc < W and bw_bin[nr, nc] and not vis[nr, nc]:
                        vis[nr, nc] = True
                        stack.append((nr, nc))
            if len(pts) < 10:
                continue
            r_min = min(pt[0] for pt in pts)
            r_max = max(pt[0] for pt in pts)
            c_min = min(pt[1] for pt in pts)
            c_max = max(pt[1] for pt in pts)
            bw_px = float(c_max - c_min + 1)
            bh_px = float(r_max - r_min + 1)
            blob_asp = bw_px / max(1.0, bh_px)
            fill = len(pts) / max(1.0, bw_px * bh_px)
            x0, x1 = c_min / float(W), (c_max + 1) / float(W)
            y0, y1 = r_min / float(H), (r_max + 1) / float(H)
            bw_f, bh_f = x1 - x0, y1 - y0
            bcy = (y0 + y1) * 0.5
            # 紧凑、近似人脸长宽比、且位于已检出人物同水平视线带内的次要人物头脸块（过滤横梁装饰条与底部手部）
            if (
                0.065 <= bh_f <= 0.46
                and 0.035 <= bw_f <= 0.25
                and 0.34 <= blob_asp <= 1.85
                and fill >= 0.44
                and any(abs(bcy - fcy) <= 0.24 for fcy in face_cys)
                and 0.04 <= bcy <= 0.62
            ):
                peers.append((x0, y0, x1, y1, "peer_skin"))
    return peers


def _detect_crop_faces(image: Image.Image, key=None) -> List[Tuple[float, float, float, float, str]]:
    """
    统一 544px BICUBIC 全侧脸/倾角高精度检测 + 暗场逆光二遍自适应提亮补检 + 主脸肤色自校准旁人补检，
    由 faces.py 统一做一次锐利 BICUBIC 缩放，彻底消除选图与渲染两阶段缩图差异，并过滤衣领/白大褂误检。
    """
    w_img, h_img = image.size
    rgb = image.convert("RGB")
    try:
        faces = list(detect_faces(rgb, key, strong_only=False, all_profiles=True))
    except Exception:
        faces = []
    # 二遍暗场/逆光补检：当原图未检出人脸且画面整体偏暗或对比偏柔和时，自动提亮暗部再检一次
    if not faces and (w_img / float(max(1, h_img))) >= POSTER_ASPECT:
        try:
            scale = min(1.0, 544.0 / float(max(w_img, h_img, 1)))
            tw = max(1, int(round(w_img * scale)))
            th = max(1, int(round(h_img * scale)))
            thumb = rgb.resize((tw, th), Image.Resampling.BICUBIC) if scale < 0.999 else rgb
            arr = np.asarray(thumb, dtype=np.float32)
            mean_l = float((arr[..., 0] * 0.2126 + arr[..., 1] * 0.7152 + arr[..., 2] * 0.0722).mean())
            if mean_l < 155.0:
                boosted = ImageOps.autocontrast(thumb, cutoff=2)
                if mean_l < 110.0:
                    b_arr = np.asarray(boosted, dtype=np.float32) / 255.0
                    boosted = Image.fromarray(np.clip((b_arr ** 0.72) * 255.0, 0, 255).astype(np.uint8), mode="RGB")
                faces2 = list(detect_faces(boosted, None, strong_only=False, all_profiles=True))
                if faces2:
                    faces = faces2
        except Exception:
            pass
    if faces:
        try:
            peers = _detect_peer_skin_heads(rgb, faces)
            if peers:
                faces.extend(peers)
        except Exception:
            pass
    return faces


def _saliency_map_no_face(image: Image.Image, is_poster: bool) -> np.ndarray:
    """
    无脸场景显著度图（抗散景光斑 + 侧脸人像肤色辅助版）：
    先在 240×135 高清灰度图上提取 3×3 高频细节拉普拉斯能量再降采样到 96×54，
    同时结合受限肤色概率线索辅助定位 Haar 漏检的纯侧脸/背影人物，避免裁到空白散景或死角。
    """
    rgb_full = image.convert("RGB")
    hi_gray = rgb_full.convert("L").resize((240, 135), Image.Resampling.BILINEAR)
    hi_lap = np.abs(
        np.asarray(
            hi_gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
            dtype=np.float32,
        ) - 128.0
    )
    hi_energy = np.clip(hi_lap / 42.0, 0.0, 1.5)
    sharp_96 = np.asarray(
        Image.fromarray(np.clip(hi_energy * 170.0, 0, 255).astype(np.uint8), mode="L").resize(
            (96, 54), Image.Resampling.BOX
        ),
        dtype=np.float32,
    ) / 170.0

    sm_s = rgb_full.resize((96, 54), Image.Resampling.BILINEAR)
    hsv = np.asarray(sm_s.convert("HSV"), dtype=np.float32) / 255.0
    val, sat = hsv[..., 2], hsv[..., 1]
    gx = np.abs(np.diff(val, axis=1, prepend=val[:, :1]))
    gy = np.abs(np.diff(val, axis=0, prepend=val[:1, :]))
    edge = gx + gy

    # 受限人像肤色辅助（仅当肤色区域 < 22% 时生效，绝不被大面积暖墙误导）
    skin_boost = np.zeros_like(sharp_96)
    try:
        ycc = np.asarray(sm_s.convert("YCbCr"), dtype=np.float32)
        arr_s = np.asarray(sm_s, dtype=np.float32)
        Y, Cb, Cr = ycc[..., 0], ycc[..., 1], ycc[..., 2]
        R, G, B = arr_s[..., 0], arr_s[..., 1], arr_s[..., 2]
        skin_m = (
            (Y >= 42.0) & (Y <= 238.0)
            & (Cb >= 78.0) & (Cb <= 127.0)
            & (Cr >= 133.0) & (Cr <= 173.0)
            & (R > G) & (R > B)
            & ((R - np.minimum(G, B)) >= 12.0)
        )
        skin_frac = float(skin_m.mean())
        if 0.008 <= skin_frac <= 0.22:
            skin_sm = np.asarray(
                Image.fromarray((skin_m.astype(np.uint8) * 255), mode="L").filter(ImageFilter.BoxBlur(1)),
                dtype=np.float32,
            ) / 255.0
            # 只给清晰实焦的肤色区域加分（虚化背景皮肤不加分）
            skin_boost = skin_sm * np.clip(sharp_96 * 1.4, 0.2, 1.0) * 0.42
    except Exception:
        pass

    sal = sharp_96 * 1.35 + edge * 0.42 + sat * 0.14 + skin_boost
    sh, sw = sal.shape
    y_bias = np.linspace(1.22, 0.68, sh, dtype=np.float32)[:, None]
    x_norm = (np.linspace(0.0, 1.0, sw, dtype=np.float32) - 0.5) * 2.0
    x_bias = (1.0 - 0.18 * (x_norm ** 2))[None, :]
    sal = sal * y_bias * x_bias
    if is_poster:
        sal[int(sh * 0.72):, :] *= 0.25
    return sal


def _skin_mask_rgb(rgb_arr: np.ndarray) -> np.ndarray:
    """轻量 YCbCr+RGB 肤色像素掩膜（兼容电影冷调雨夜肤色，同时严格排除蓝雨/绿植），用于防切头与防眼角削脸。"""
    R, G, B = rgb_arr[..., 0], rgb_arr[..., 1], rgb_arr[..., 2]
    Y = 0.299 * R + 0.587 * G + 0.114 * B
    Cb = 128.0 - 0.168736 * R - 0.331264 * G + 0.5 * B
    Cr = 128.0 + 0.5 * R - 0.418688 * G - 0.081312 * B
    return (
        (Y >= 40.0) & (Y <= 242.0)
        & (Cb >= 76.0) & (Cb <= 133.0)
        & (Cr >= 131.0) & (Cr <= 175.0)
        & (R > G + 3.0) & (R >= B - 6.0)
        & ((R - np.minimum(G, B)) >= 10.0)
    )


_EYE_DIR_MASKS = None
_SLANT_DIR_MASKS = None


def _get_eye_dir_masks():
    """预计算 16 窥视杏仁眼（36×64）上眼睑弧线带与左右尖角区域掩膜，用于精准检出切人头与眼角切残脸。"""
    global _EYE_DIR_MASKS
    if _EYE_DIR_MASKS is not None:
        return _EYE_DIR_MASKS
    rows, cols = 36, 64
    u = (np.arange(cols, dtype=np.float32) + 0.5) / cols
    v = (np.arange(rows, dtype=np.float32) + 0.5) / rows
    uu, vv = np.meshgrid(u, v)
    x0_b, y0_b, x1_b, y1_b = EYE_BOX_FRAC
    cx_p = x0_b + uu * (x1_b - x0_b)
    cy_p = y0_b + vv * (y1_b - y0_b)
    nx = (cx_p - EYE_CX) / EYE_RX
    dy = cy_p - EYE_CY
    inside_x = np.abs(nx) < 1.0
    bound = EYE_RY * np.power(np.maximum(0.0, 1.0 - nx * nx), EYE_POW)
    inward = np.where(inside_x, bound - np.abs(dy), -1.0)

    # 上眼睑内侧紧贴弧线带（专门抓被上眼睑直接削掉额头/鼻子/嘴巴的切头图！）
    top_band = (inward > 0.0) & (inward <= 0.068) & (dy < 0.0) & (np.abs(nx) <= 0.84)
    # 左右尖锐眼角区（上半 74%，专门抓眼角切出半张路人脸/次脸）
    left_tip = (inward > 0.0) & (nx <= -0.60) & (vv < 0.74)
    right_tip = (inward > 0.0) & (nx >= 0.60) & (vv < 0.74)
    _EYE_DIR_MASKS = (top_band, left_tip, right_tip)
    return _EYE_DIR_MASKS


def _measure_eye_directional_cuts(skin_grid: np.ndarray) -> Tuple[float, float]:
    """
    在 36×64 杏仁眼肤色二值/浮点图上计算：
    - top_skin_cut：上眼睑弧线带 8 列滑窗峰值肤色密度（单人额头/面颊撞上眼睑即飙升至 0.35~0.90，头发/背景接近 0）
    - side_skin_cut：左右尖锐眼角区肤色占比最大值（捕捉眼角切出半张残脸）
    """
    top_band, left_tip, right_tip = _get_eye_dir_masks()
    s = skin_grid.astype(np.float32)
    col_skin = (s * top_band).sum(axis=0)
    col_cnt = top_band.sum(axis=0).astype(np.float32)
    win = 5
    cs_s = np.concatenate(([0.0], np.cumsum(col_skin)))
    cs_c = np.concatenate(([0.0], np.cumsum(col_cnt)))
    w_s = cs_s[win:] - cs_s[:-win]
    w_c = cs_c[win:] - cs_c[:-win]
    valid = w_c >= 5.0
    top_cut = float(np.max(w_s[valid] / w_c[valid])) if valid.any() else 0.0
    left_cut = float(s[left_tip].mean()) if left_tip.any() else 0.0
    right_cut = float(s[right_tip].mean()) if right_tip.any() else 0.0
    return top_cut, max(left_cut, right_cut)


def _get_slant_dir_masks():
    """预计算 04 预告平行四边形斜窗（48×48）顶边带与左右斜边带掩膜。"""
    global _SLANT_DIR_MASKS
    if _SLANT_DIR_MASKS is not None:
        return _SLANT_DIR_MASKS
    n = 48
    u = (np.arange(n, dtype=np.float32) + 0.5) / n
    v = (np.arange(n, dtype=np.float32) + 0.5) / n
    uu, vv = np.meshgrid(u, v)
    u_left = TRAILER_SKEW_FRAC * (1.0 - vv)
    u_right = 1.0 - TRAILER_SKEW_FRAC * vv
    inside = (uu >= u_left) & (uu <= u_right)
    top_band = inside & (vv <= 0.11)
    left_band = inside & (uu <= u_left + 0.095) & (vv < 0.76)
    right_band = inside & (uu >= u_right - 0.095) & (vv < 0.76)
    _SLANT_DIR_MASKS = (top_band, left_band, right_band)
    return _SLANT_DIR_MASKS


def _measure_slant_directional_cuts(skin_grid: np.ndarray) -> Tuple[float, float]:
    """计算 04 斜窗顶边与左右斜边的滑窗峰值肤色截断度，抓出 LBP 漏检侧脸被斜边削脸的画面。"""
    top_band, left_band, right_band = _get_slant_dir_masks()
    s = skin_grid.astype(np.float32)
    # 顶边 7 列滑窗峰值
    col_s = (s * top_band).sum(axis=0)
    col_c = top_band.sum(axis=0).astype(np.float32)
    w_t = 7
    cs_s = np.concatenate(([0.0], np.cumsum(col_s)))
    cs_c = np.concatenate(([0.0], np.cumsum(col_c)))
    ws, wc = cs_s[w_t:] - cs_s[:-w_t], cs_c[w_t:] - cs_c[:-w_t]
    vt = wc >= 10.0
    top_cut = float(np.max(ws[vt] / wc[vt])) if vt.any() else 0.0
    # 左右斜边 8 行滑窗峰值
    side_cut = 0.0
    for band in (left_band, right_band):
        row_s = (s * band).sum(axis=1)
        row_c = band.sum(axis=1).astype(np.float32)
        w_r = 8
        rs_s = np.concatenate(([0.0], np.cumsum(row_s)))
        rs_c = np.concatenate(([0.0], np.cumsum(row_c)))
        rws, rwc = rs_s[w_r:] - rs_s[:-w_r], rs_c[w_r:] - rs_c[:-w_r]
        vr = rwc >= 10.0
        if vr.any():
            side_cut = max(side_cut, float(np.max(rws[vr] / rwc[vr])))
    return top_cut, side_cut


@dataclass
class CropPlacement:
    """严格裁图风格（01 序幕 / 04 预告 / 05 环幕）的精准取景与防切头评估结果。"""
    box: Tuple[float, float, float, float]  # 原图裁剪比例 (x0, y0, x1, y1)
    focus_x: float = 0.5                    # 裁切框内主体横向焦点 (0~1)，供 01 序幕收窄条锁脸
    focus_y: float = 0.38
    has_face: bool = False
    face_count: int = 0
    included_faces: int = 0
    head_vis: float = 0.0
    raw_vis: float = 0.0
    head_h_crop: float = 0.0
    head_clipped: bool = False
    body_bleed: bool = False
    scrim_overlap: float = 0.0
    crop_sharpness: float = 0.0
    crop_brightness: float = 0.0
    crop_contrast: float = 0.0
    subject_focus: float = 1.0
    white_frac: float = 0.0
    zoom: float = 1.0
    crop_drab_frac: float = 0.0
    crop_vivid_frac: float = 0.0
    crop_p50: float = 100.0
    crop_colorfulness: float = 0.0
    rim_slice: float = 0.0
    empty_frac: float = 0.0
    top_skin_cut: float = 0.0
    side_skin_cut: float = 0.0
    crop_skin_frac: float = 0.0
    text_intrusion: float = 0.0
    crop_sat_mean: float = 0.0
    crop_extreme_sat: float = 0.0


@dataclass
class EyePlacement:
    """风格 16「窥视」最佳杏仁眼窗取景与严格防切头适配结果。"""
    box: Tuple[float, float, float, float]
    has_face: bool = False
    head_vis: float = 0.0
    raw_vis: float = 0.0
    eye_vis: float = 0.0
    head_h_eye: float = 0.0
    head_clipped: bool = False
    body_bleed: bool = False
    face_count: int = 0
    included_faces: int = 0
    eye_brightness: float = 0.0
    eye_contrast: float = 0.0
    white_frac: float = 0.0
    bright_bg_frac: float = 0.0
    salience_focus: float = 1.0
    zoom: float = 1.0
    eye_sharpness: float = 0.0
    eye_drab_frac: float = 0.0
    eye_vivid_frac: float = 0.0
    eye_p50: float = 100.0
    eye_colorfulness: float = 0.0
    corner_slice: float = 0.0
    eye_empty_frac: float = 0.0
    top_skin_cut: float = 0.0
    side_skin_cut: float = 0.0
    eye_skin_frac: float = 0.0
    text_intrusion: float = 0.0
    eye_sat_mean: float = 0.0
    eye_extreme_sat: float = 0.0


def _poster_text_intrusion(image: Image.Image, box: Tuple[float, float, float, float], is_poster: bool) -> float:
    """估算竖版海报裁切框内闯入片名大字/演职员文字区的程度（0..1），优先避开海报底部 28% 高对比笔画区。"""
    if not is_poster:
        return 0.0
    bx0, by0, bx1, by1 = box
    # 竖版海报片名大字多在底部 y >= 0.68 或顶边 y <= 0.14；检测裁切窗落入这些带内的高对比笔画密度
    overlap_bot = max(0.0, by1 - 0.68) / max(1e-4, by1 - by0)
    if overlap_bot <= 0.02 and by0 >= 0.10:
        return 0.0
    try:
        w_img, h_img = image.size
        crop_px = (bx0 * w_img, by0 * h_img, bx1 * w_img, by1 * h_img)
        g = image.convert("L").resize((120, 120), Image.Resampling.BILINEAR, box=crop_px)
        lap = np.abs(
            np.asarray(
                g.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
                dtype=np.float32,
            ) - 128.0
        )
        # 裁切框最底 22%（对应原图底部片名区）的极端锐利笔画密度
        bot_band = lap[int(120 * 0.76):, :]
        top_band = lap[:int(120 * 0.16), :]
        bot_stroke = float((bot_band > 46.0).mean()) if overlap_bot > 0.04 else 0.0
        top_stroke = float((top_band > 46.0).mean()) if by0 < 0.08 else 0.0
        raw_t = max(bot_stroke * min(1.0, overlap_bot * 2.5), top_stroke * 0.65)
        return float(min(1.0, max(0.0, (raw_t - 0.07) * 4.2)))
    except Exception:
        return 0.0


def find_best_rect_crop(
    image: Image.Image,
    key=None,
    target_aspect: float = GALLERY_ACTIVE_ASPECT,
    *,
    safe_x: float = 0.065,
    safe_top: float = 0.035,
    scrim_y: float = 0.60,
    allow_zoom: bool = True,
    faces=None,
) -> CropPlacement:
    """
    为 01 序幕（0.604 竖条）与 05 环幕（0.848 近方卡）寻找严格无切头、无断臂残留、
    避开底部标题暗幕且主体清晰的最佳裁剪框；选图与最终渲染 1:1 共用！
    """
    w_img, h_img = image.size
    src_aspect = w_img / float(max(1, h_img))
    is_poster = src_aspect < POSTER_ASPECT

    if faces is None:
        faces = _detect_crop_faces(image, key)
    heads = _extract_detailed_heads(faces)

    base_w = min(1.0, target_aspect / max(1e-4, src_aspect))
    base_h = min(1.0, src_aspect / max(1e-4, target_aspect))

    best_box = (
        max(0.0, (1.0 - base_w) * 0.5),
        max(0.0, (1.0 - base_h) * 0.32),
        min(1.0, max(0.0, (1.0 - base_w) * 0.5) + base_w),
        min(1.0, max(0.0, (1.0 - base_h) * 0.32) + base_h),
    )
    best_meta = (0.5, 0.38, False, 0, 0.0, 0.0, 0.0, False, False, 0.0, 1.0)

    if heads:
        # 双模式严格求解：
        # Mode A（全员完整）：尽可能把全部人物（如双人照 2/2）完整包入安全区，以群组中心对称居中；
        # Mode B（纯净独人）：若多人相距太远装不下，则适度拉近并偏移，让画面只留 1 位主角且旁人头+肩臂 0 残影！
        zooms = (1.0, 1.10, 1.22, 1.36, 1.50) if (allow_zoom and not is_poster) else (1.0,)
        best_obj = -1e9
        total_h = len(heads)
        for zoom in zooms:
            win_w, win_h = base_w / zoom, base_h / zoom
            max_sx = max(0.0, 1.0 - win_w)
            max_sy = max(0.0, (0.90 if is_poster else 1.0) - win_h)
            xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 21).tolist()
            ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 11).tolist()
            crop_area = max(1e-6, win_w * win_h)

            for sx in xs:
                ex_win = sx + win_w
                for sy in ys:
                    ey_win = sy + win_h
                    obj = 0.0
                    any_clipped = False
                    any_bleed = False
                    included = 0
                    min_safe = 1.0
                    min_raw = 1.0
                    max_scrim = 0.0
                    max_head_h = 0.0
                    primary_fx = None
                    primary_fy = None
                    grp_u0, grp_u1, grp_v0, grp_v1 = 1.0, 0.0, 1.0, 0.0

                    for idx_h, hd in enumerate(heads):
                        hx0, hy0, hx1, hy1, _ex0, _ey0, _ex1, _ey1, bx0, by0, bx1, by1, hw, _fh = hd
                        u0, u1 = (hx0 - sx) / win_w, (hx1 - sx) / win_w
                        v0, v1 = (hy0 - sy) / win_h, (hy1 - sy) / win_h
                        raw_cov = _rect_overlap_frac(u0, v0, u1, v1, 0.0, 0.0, 1.0, 1.0)

                        if raw_cov <= 0.002:
                            # 头部完全在框外：严格检查肩臂/西装残影是否探入裁切框！
                            ibx0, ibx1 = max(sx, bx0), min(ex_win, bx1)
                            iby0, iby1 = max(sy, by0), min(ey_win, by1)
                            if ibx1 > ibx0 and iby1 > iby0:
                                bleed_frac = ((ibx1 - ibx0) * (iby1 - iby0)) / crop_area
                                if bleed_frac > 0.018:
                                    any_bleed = True
                                    obj -= 4.2 * max(0.6, hw) * min(2.2, bleed_frac / 0.04)
                            continue

                        safe_cov = _rect_overlap_frac(
                            u0, v0, u1, v1,
                            safe_x, safe_top, 1.0 - safe_x, min(0.96, scrim_y + 0.08),
                        )
                        scrim_ov = max(0.0, min(1.0, v1) - scrim_y) / max(1e-4, v1 - v0)
                        head_h = v1 - v0
                        hcx = (u0 + u1) * 0.5
                        hcy = (v0 + v1) * 0.5

                        cleanly_in = (
                            raw_cov >= 0.99
                            and safe_cov >= 0.89
                            and u0 >= safe_x * 0.58
                            and u1 <= 1.0 - safe_x * 0.58
                            and v0 >= safe_top * 0.45
                        )
                        if cleanly_in:
                            included += 1
                            min_safe = min(min_safe, safe_cov)
                            min_raw = min(min_raw, raw_cov)
                            max_scrim = max(max_scrim, scrim_ov)
                            max_head_h = max(max_head_h, head_h)
                            grp_u0 = min(grp_u0, u0)
                            grp_u1 = max(grp_u1, u1)
                            grp_v0 = min(grp_v0, v0)
                            grp_v1 = max(grp_v1, v1)
                            obj += (1.2 if idx_h == 0 else 0.9 * hw) * safe_cov
                            obj -= 2.4 * scrim_ov
                            if head_h > 0.58:
                                obj -= 2.2 * (head_h - 0.58)
                            elif head_h < 0.14:
                                obj -= 0.7 * (0.14 - head_h)
                            if primary_fx is None:
                                primary_fx, primary_fy = hcx, hcy
                        else:
                            any_clipped = True
                            min_safe = min(min_safe, safe_cov)
                            min_raw = min(min_raw, raw_cov)
                            max_scrim = max(max_scrim, scrim_ov)
                            obj -= 7.2 * max(0.65, hw) * (1.18 - 0.5 * safe_cov)

                    # 群组对称居中（双人完整入窗时围绕两人整体中点居中，绝不偏心把另一人挤向边缘！）
                    if included >= 1:
                        grp_cx = (grp_u0 + grp_u1) * 0.5
                        grp_cy = (grp_v0 + grp_v1) * 0.5
                        obj -= 0.85 * abs(grp_cx - 0.50) + 0.65 * abs(grp_cy - 0.34)

                    # 严格双模式奖惩：全员完整 > 纯净独人（零残影） >> 残缺/余人穿帮！
                    if (not any_clipped) and (not any_bleed) and included == total_h:
                        obj += 5.2 + (0.45 if total_h == 2 else 0.0)
                    elif (not any_clipped) and (not any_bleed) and included == 1:
                        obj += 4.3
                    elif included == 0:
                        obj -= 6.0
                    else:
                        # 多人照只包进部分人且仍有残影/裁剪 -> 明确标为残缺
                        if included > 1 and included < total_h:
                            any_bleed = True
                            obj -= 3.5

                    obj -= 0.34 * (zoom - 1.0)
                    if is_poster:
                        # 竖版海报默认略偏上方取景，自然裁掉底边大字片名同时保留完整人物
                        obj -= 0.24 * sy

                    if obj > best_obj:
                        best_obj = obj
                        best_box = (sx, sy, ex_win, ey_win)
                        fx = float(np.clip(primary_fx, 0.18, 0.82)) if primary_fx is not None else 0.5
                        fy = float(np.clip(primary_fy, 0.18, 0.58)) if primary_fy is not None else 0.36
                        best_meta = (
                            fx, fy, True, included,
                            (min_safe if included > 0 else 0.0),
                            (min_raw if included > 0 else 0.0),
                            max_head_h,
                            any_clipped or (included == 0),
                            any_bleed,
                            max_scrim,
                            zoom,
                        )
    else:
        sal = _saliency_map_no_face(image, is_poster)
        sh, sw = sal.shape
        # 只在安全内框内统计主体能量，避免贴边杂物拉偏窗口
        best_obj = -1e9
        max_sx = max(0.0, 1.0 - base_w)
        max_sy = max(0.0, (0.82 if is_poster else 1.0) - base_h)
        xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 25).tolist()
        ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 11).tolist()
        for sx in xs:
            ix0 = int(round(sx * sw))
            ix1 = max(ix0 + 2, int(round((sx + base_w) * sw)))
            for sy in ys:
                iy0 = int(round(sy * sh))
                iy1 = max(iy0 + 2, int(round((sy + base_h) * sh)))
                patch = sal[iy0:iy1, ix0:ix1]
                ph, pw = patch.shape
                up_h = max(1, int(round(ph * min(0.85, scrim_y + 0.08))))
                upper = patch[:up_h, :]
                cx0, cx1 = int(pw * 0.16), max(int(pw * 0.16) + 1, int(pw * 0.84))
                core = float(upper[:, cx0:cx1].mean())
                full = float(patch.mean())
                center_bias = abs((sx + base_w * 0.5) - 0.5) * 0.06
                obj = core * 1.15 + full * 0.35 - center_bias - 0.04 * sy
                if obj > best_obj:
                    best_obj = obj
                    best_box = (sx, sy, sx + base_w, sy + base_h)
                    col_prof = upper.mean(axis=0)
                    fx = float(np.clip((int(np.argmax(col_prof)) + 0.5) / max(1, pw), 0.25, 0.75))
                    best_meta = (fx, 0.36, False, 0, 0.0, 0.0, 0.0, False, False, 0.0, 1.0)

    # 在实际选出的裁切窗口上实测清晰度、亮度、对比度、主体聚焦度与棚拍白底占比！
    crop_px = (best_box[0] * w_img, best_box[1] * h_img, best_box[2] * w_img, best_box[3] * h_img)
    eval_h = 180
    eval_w = max(32, int(round(eval_h * target_aspect)))
    crop_im = image.convert("RGB").resize((eval_w, eval_h), Image.Resampling.BILINEAR, box=crop_px)
    c_rgb = np.asarray(crop_im, dtype=np.float32)
    c_luma = c_rgb[..., 0] * 0.2126 + c_rgb[..., 1] * 0.7152 + c_rgb[..., 2] * 0.0722
    c_hsv = np.asarray(crop_im.convert("HSV"), dtype=np.float32) / 255.0
    c_hue, c_sat = c_hsv[..., 0], c_hsv[..., 1]
    crop_p50 = float(np.percentile(c_luma, 50)) if c_luma.size else 0.0
    crop_drab_frac = float(((c_luma < 84.0) & ((c_sat < 0.36) | ((c_hue >= 0.13) & (c_hue <= 0.42)))).mean()) if c_luma.size else 0.0
    crop_vivid_frac = float(((c_sat >= 0.32) & (c_luma >= 70.0) & (c_luma <= 228.0)).mean()) if c_luma.size else 0.0
    c_gray = crop_im.convert("L")
    c_lap = np.asarray(
        c_gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    c_abs = np.abs(c_lap)

    up_lim = max(12, int(round(eval_h * min(0.86, scrim_y + 0.10))))
    upper_lap = c_lap[6:up_lim, 4:max(5, eval_w - 4)]
    upper_luma = c_luma[6:up_lim, :]
    crop_sharpness = float(upper_lap.var()) if upper_lap.size else 0.0
    crop_brightness = float(upper_luma.mean()) if upper_luma.size else 0.0
    crop_contrast = float(upper_luma.std()) if upper_luma.size else 0.0

    # 主体聚焦比：中上核心区边缘能量 vs 周边边缘能量（拦截纯模糊草地/虚空背景！）
    cy0, cy1 = int(eval_h * 0.12), max(int(eval_h * 0.12) + 4, int(eval_h * min(0.70, scrim_y + 0.04)))
    cx0, cx1 = int(eval_w * 0.18), max(int(eval_w * 0.18) + 4, int(eval_w * 0.82))
    core_mask = np.zeros((eval_h, eval_w), dtype=bool)
    core_mask[cy0:cy1, cx0:cx1] = True
    core_e = float(c_abs[core_mask].mean()) if core_mask.any() else 0.0
    outer_e = float(c_abs[~core_mask].mean()) if (~core_mask).any() else core_e
    subject_focus = core_e / max(1.0, outer_e)

    white_frac = float(((c_luma >= 214.0) & (c_sat < 0.16) & (c_abs < 14.0)).mean())

    fx, fy, has_face, included, head_vis, raw_vis, head_h_crop, clipped, bleed, scrim_ov, used_zoom = best_meta
    return CropPlacement(
        box=best_box,
        focus_x=fx,
        focus_y=fy,
        has_face=has_face,
        face_count=len(heads),
        included_faces=included,
        head_vis=head_vis,
        raw_vis=raw_vis,
        head_h_crop=head_h_crop,
        head_clipped=clipped,
        body_bleed=bleed,
        scrim_overlap=scrim_ov,
        crop_sharpness=crop_sharpness,
        crop_brightness=crop_brightness,
        crop_contrast=crop_contrast,
        subject_focus=subject_focus,
        white_frac=white_frac,
        zoom=used_zoom,
        crop_drab_frac=crop_drab_frac,
        crop_vivid_frac=crop_vivid_frac,
        crop_p50=crop_p50,
    )


def _protagonist_candidate_boxes(
    heads: List[Tuple[float, ...]],
    win_w: float,
    win_h: float,
    max_sx: float,
    max_sy: float,
    target_v: float,
    skew_frac: float = 0.0,
) -> List[Tuple[float, float]]:
    """
    彻底重写的主角锚定自由裁剪候选生成器：
    只生成【必定完整包住第一主角 lead_0】的候选位置！
    1. Plan A（单主角纯净聚焦）：围绕第一主角居中 + 顶部理想留白（自动补偿斜窗中心偏移），
       并在存在邻近配角时按真实斜边/眼角几何把窗口向「远离配角的一侧」推开，把旁人干净推出窗外；
    2. Plan B（主角 + 第 2 人双人同框）：围绕两人共同外接包围盒中心对称锚定；
    3. Plan C（3 人紧凑全员）：仅当共 3 人时尝试围绕全体中心锚定；
    4. 局部补充扫描：仅扫描包含第一主角中心的局部网格，彻底杜绝“舍主角保配角”！
    """
    lead0 = heads[0]
    l0_cx = (lead0[0] + lead0[2]) * 0.5
    l0_cy = (lead0[1] + lead0[3]) * 0.5
    # 斜窗在人脸高度 target_v 处的真实几何中线（skew > 0 时中线略偏右）
    mid_u = 0.50 + skew_frac * (0.50 - target_v)

    def _clamp(sx_v: float, sy_v: float) -> Tuple[float, float]:
        return (max(0.0, min(max_sx, float(sx_v))), max(0.0, min(max_sy, float(sy_v))))

    raw_pts: List[Tuple[float, float]] = []

    # Plan A：以第一主角 lead_0 为绝对中心自由微调（含头顶紧贴安全线位）
    a_sx = l0_cx - win_w * mid_u
    a_sy = l0_cy - win_h * target_v
    a_top_sy = lead0[1] - win_h * 0.08
    for dx in (-0.14, -0.08, -0.04, -0.015, 0.0, 0.015, 0.04, 0.08, 0.14):
        for dy in (-0.06, -0.02, 0.0, 0.03, 0.07):
            raw_pts.append(_clamp(a_sx + dx * win_w, a_sy + dy * win_h))
        raw_pts.append(_clamp(a_sx + dx * win_w, a_top_sy))

    # 关键策略：按真实左/右斜边（或眼角）位置把旁人干净推出边界，绝不连带把主角推到斜边上！
    for other in heads[1:]:
        o_cx = (other[0] + other[2]) * 0.5
        o_cy = (other[1] + other[3]) * 0.5
        o_v = max(0.05, min(0.95, (o_cy - a_sy) / max(1e-4, win_h)))
        left_inset = skew_frac * (1.0 - o_v) * win_w
        right_inset = skew_frac * o_v * win_w
        if o_cx < l0_cx:
            # 左边界（在配角高度处 = sx + left_inset）刚好越过配角右脸（other[2]）
            for margin in (0.005, 0.020, 0.040):
                push_sx = other[2] + margin - left_inset
                if push_sx + left_inset < lead0[0] + 0.01:
                    raw_pts.append(_clamp(push_sx, a_sy))
                    raw_pts.append(_clamp(push_sx, a_top_sy))
        else:
            # 右边界（在配角高度处 = sx + win_w - right_inset）刚好越过配角左脸（other[0]）
            for margin in (0.005, 0.020, 0.040):
                push_sx = other[0] - margin - (win_w - right_inset)
                if push_sx + (win_w - right_inset) > lead0[2] - 0.01:
                    raw_pts.append(_clamp(push_sx, a_sy))
                    raw_pts.append(_clamp(push_sx, a_top_sy))

    # Plan B（主角 + 第 2 人）与 Plan C（<=3 人全员）
    extra_groups = []
    if len(heads) >= 2:
        extra_groups.append([lead0, heads[1]])
    if len(heads) == 3:
        extra_groups.append(heads[:3])
    for grp in extra_groups:
        gx0 = min(h[0] for h in grp)
        gy0 = min(h[1] for h in grp)
        gx1 = max(h[2] for h in grp)
        gy1 = max(h[3] for h in grp)
        gcx, gcy = (gx0 + gx1) * 0.5, (gy0 + gy1) * 0.5
        b_sx, b_sy = gcx - win_w * mid_u, gcy - win_h * target_v
        b_top_sy = gy0 - win_h * 0.08
        for dx in (-0.06, -0.02, 0.0, 0.02, 0.06):
            for dy in (-0.04, 0.0, 0.04):
                raw_pts.append(_clamp(b_sx + dx * win_w, b_sy + dy * win_h))
            raw_pts.append(_clamp(b_sx + dx * win_w, b_top_sy))

    # 在覆盖第一主角的可行区间内补做轻量均匀扫描（绝不扫离主角的配角区！）
    lo_sx = max(0.0, lead0[2] - win_w * 0.90)
    hi_sx = min(max_sx, lead0[0] - win_w * 0.08)
    lo_sy = max(0.0, lead0[3] - win_h * 0.88)
    hi_sy = min(max_sy, lead0[1] - win_h * 0.03)
    if hi_sx >= lo_sx and hi_sy >= lo_sy:
        for gx in np.linspace(lo_sx, hi_sx, 11).tolist():
            for gy in np.linspace(lo_sy, hi_sy, 7).tolist():
                raw_pts.append((float(gx), float(gy)))

    seen = set()
    uniq: List[Tuple[float, float]] = []
    for ax, ay in raw_pts:
        key_a = (int(round(ax * 250)), int(round(ay * 250)))
        if key_a not in seen:
            seen.add(key_a)
            uniq.append((ax, ay))
    return uniq


def _solve_protagonist_crop_window(
    heads: List[Tuple[float, ...]],
    *,
    src_aspect: float,
    is_poster: bool,
    target_aspect: float,
    canvas_w_frac: float,
    canvas_h_frac: float,
    grid_rows: int,
    grid_cols: int,
    raw_ig: np.ndarray,
    safe_ig: np.ndarray,
    require_eyes: bool,
    ideal_v: float,
    ideal_head_h: float,
    max_head_h_ok: float,
    min_head_h_ok: float,
    max_y_limit: float,
    skew_frac: float = 0.0,
) -> Tuple[Tuple[float, float, float, float], Tuple[Any, ...]]:
    """
    04 预告 & 16 窥视共用的全新「主角优先无损自由裁图求解器」：
    - 铁律 1（主角绝对必保）：第一主角 heads[0] 必须 100% 完整落入安全核心区；任何漏掉或削切第一主角的框直接 -14.0 否决，
      彻底根绝“舍主角保配角”！
    - 铁律 2（零压扁零拉糊）：所有自由尺度严守精确目标宽高比（误差 < 0.1%）并守住高清下限（0.64~1.16），
      自由移动空间不再死锁在固定区域！
    - 铁律 3（零半张脸穿帮）：若采用单主角聚焦则旁人脸部必须 100% 干净在窗外，且不对被前景主角遮挡的远景小配角虚构肩宽误判；
      若双人同框则两人 100% 完整且第 3/4 人零穿帮。
      若某张紧贴群像无论如何绕主角定框都必切旁人半脸，则如实标记 head_clipped=True 交由选图果断淘汰！
    """
    base_w, base_h = _native_cutout_size(src_aspect, canvas_w_frac, canvas_h_frac, target_aspect)
    max_scale = min(1.16, 1.0 / max(1e-4, base_w), max_y_limit / max(1e-4, base_h))
    min_scale = 1.0 if is_poster else 0.64
    raw_scales = [1.0] if is_poster else [1.0, max_scale, 0.90, 0.82, 0.74, min_scale]
    scales: List[float] = []
    for sc in raw_scales:
        sc_c = max(min_scale, min(max_scale, float(sc)))
        if all(abs(sc_c - prev) > 0.035 for prev in scales):
            scales.append(sc_c)

    colead = _has_colead(heads)
    total_h = len(heads)
    lead0_fh = max(1e-4, heads[0][13])
    l0_hx0, l0_hy0, l0_hx1, l0_hy1 = heads[0][0], heads[0][1], heads[0][2], heads[0][3]
    l0_cx = (l0_hx0 + l0_hx1) * 0.5
    best_obj = -1e9
    best_box = (
        max(0.0, (1.0 - base_w) * 0.5),
        max(0.0, (max_y_limit - base_h) * 0.32),
        min(1.0, max(0.0, (1.0 - base_w) * 0.5) + base_w),
        min(1.0, max(0.0, (max_y_limit - base_h) * 0.32) + base_h),
    )
    best_stats = (0, 0.0, 0.0, 0.0, 0.0, True, False, 1.0)

    raw_thresh = 0.93 if require_eyes else 0.94
    safe_thresh = 0.80 if require_eyes else 0.82
    mid_u = 0.50 + skew_frac * (0.50 - ideal_v)

    for sc in scales:
        win_w, win_h = base_w * sc, base_h * sc
        max_sx = max(0.0, 1.0 - win_w)
        max_sy = max(0.0, max_y_limit - win_h)
        positions = _protagonist_candidate_boxes(
            heads, win_w, win_h, max_sx, max_sy, ideal_v, skew_frac=skew_frac
        )

        for sx, sy in positions:
            obj = 0.0
            protag_ok = False
            colead_ok = False
            any_clipped = False
            any_bleed = False
            included = 0
            min_safe = 1.0
            min_raw = 1.0
            min_eyes = 1.0
            lead0_head_h = 0.0
            grp_u0, grp_u1, grp_v0, grp_v1 = 1.0, 0.0, 1.0, 0.0

            for idx_h, hd in enumerate(heads):
                hx0, hy0, hx1, hy1, ex0, ey0, ex1, ey1, bx0, by0, bx1, by1, hw, o_fh = hd
                u0, u1 = (hx0 - sx) / win_w, (hx1 - sx) / win_w
                v0, v1 = (hy0 - sy) / win_h, (hy1 - sy) / win_h
                raw_cov = _box_integral_mean(raw_ig, grid_rows, grid_cols, u0, v0, u1, v1)

                if idx_h == 0:
                    # 铁律 1：第一主角必须 100% 完整落入安全核心区！
                    safe_cov = _box_integral_mean(safe_ig, grid_rows, grid_cols, u0, v0, u1, v1)
                    if require_eyes:
                        eu0, eu1 = (ex0 - sx) / win_w, (ex1 - sx) / win_w
                        ev0, ev1 = (ey0 - sy) / win_h, (ey1 - sy) / win_h
                        eyes_cov = _box_integral_mean(safe_ig, grid_rows, grid_cols, eu0, ev0, eu1, ev1)
                    else:
                        eyes_cov = safe_cov
                    head_h = v1 - v0
                    lead0_head_h = head_h
                    clean0 = (raw_cov >= raw_thresh) and (safe_cov >= safe_thresh) and ((not require_eyes) or eyes_cov >= 0.97)
                    if clean0:
                        protag_ok = True
                        included += 1
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        min_eyes = min(min_eyes, eyes_cov)
                        grp_u0, grp_u1 = min(grp_u0, u0), max(grp_u1, u1)
                        grp_v0, grp_v1 = min(grp_v0, v0), max(grp_v1, v1)
                        obj += 2.20 * (0.60 * safe_cov + 0.40 * eyes_cov)
                        if head_h > max_head_h_ok:
                            obj -= 2.2 * (head_h - max_head_h_ok)
                        elif head_h < min_head_h_ok:
                            obj -= 1.2 * (min_head_h_ok - head_h)
                        else:
                            obj -= 0.35 * abs(head_h - ideal_head_h)
                    else:
                        any_clipped = True
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        min_eyes = min(min_eyes, eyes_cov)
                        # 毁灭性重罚：绝不允许舍弃或削切第一主角去凑配角人数！
                        obj -= 14.0 + 4.0 * (1.0 - safe_cov)
                    continue

                # 其余人物（双主角之二或背景配角）：
                # 若头部完全在窗外（仅容忍 <= 2.2% 外扩发丝边距轻擦边界，绝不放过半张脸），检查真实近景肩臂穿帮
                if raw_cov <= 0.022:
                    is_peer_depth = (o_fh / lead0_fh) >= 0.74
                    if is_peer_depth:
                        # 同景深并列搭档：检查实际肩胸（±0.55 脸宽，且扣除主角自身占区），杜绝断臂/半肩穿帮！
                        o_fw = max(1e-4, (hx1 - hx0) / 1.48)
                        o_cx = (hx0 + hx1) * 0.5
                        tbx0, tbx1 = max(0.0, o_cx - o_fw * 1.05), min(1.0, o_cx + o_fw * 1.05)
                        tby0, tby1 = hy1, min(1.0, hy1 + o_fh * 1.40)
                        if o_cx < l0_cx:
                            tbx1 = min(tbx1, l0_hx0)
                        else:
                            tbx0 = max(tbx0, l0_hx1)
                        if tbx1 > tbx0 + 1e-3 and tby1 > tby0 + 1e-3:
                            bu0, bu1 = (tbx0 - sx) / win_w, (tbx1 - sx) / win_w
                            bv0, bv1 = (tby0 - sy) / win_h, (tby1 - sy) / win_h
                            body_cov = _box_integral_mean(raw_ig, grid_rows, grid_cols, bu0, bv0, bu1, bv1)
                            if body_cov > 0.14:
                                any_bleed = True
                                obj -= 4.2 * max(0.65, hw)
                    else:
                        # 后景小配角：其肩膀在景深后方（常被前景主角遮挡），仅当其近颈躯干大面积深入窗内才算穿帮
                        o_fw = max(1e-4, (hx1 - hx0) / 1.48)
                        o_cx = (hx0 + hx1) * 0.5
                        tbx0, tbx1 = max(0.0, o_cx - o_fw * 0.65), min(1.0, o_cx + o_fw * 0.65)
                        tby0, tby1 = hy1, min(1.0, hy1 + o_fh * 1.10)
                        if o_cx < l0_cx:
                            tbx1 = min(tbx1, l0_hx0 - 0.01)
                        else:
                            tbx0 = max(tbx0, l0_hx1 + 0.01)
                        if tbx1 > tbx0 + 1e-3 and tby1 > tby0 + 1e-3:
                            bu0, bu1 = (tbx0 - sx) / win_w, (tbx1 - sx) / win_w
                            bv0, bv1 = (tby0 - sy) / win_h, (tby1 - sy) / win_h
                            body_cov = _box_integral_mean(raw_ig, grid_rows, grid_cols, bu0, bv0, bu1, bv1)
                            if body_cov > 0.30:
                                any_bleed = True
                                obj -= 3.0 * max(0.55, hw)
                    continue

                safe_cov = _box_integral_mean(safe_ig, grid_rows, grid_cols, u0, v0, u1, v1)
                if require_eyes:
                    eu0, eu1 = (ex0 - sx) / win_w, (ex1 - sx) / win_w
                    ev0, ev1 = (ey0 - sy) / win_h, (ey1 - sy) / win_h
                    eyes_cov = _box_integral_mean(safe_ig, grid_rows, grid_cols, eu0, ev0, eu1, ev1)
                else:
                    eyes_cov = safe_cov
                head_h = v1 - v0
                clean_i = (raw_cov >= raw_thresh) and (safe_cov >= safe_thresh) and ((not require_eyes) or eyes_cov >= 0.97)
                if clean_i:
                    included += 1
                    if idx_h == 1 and colead:
                        colead_ok = True
                    min_safe = min(min_safe, safe_cov)
                    min_raw = min(min_raw, raw_cov)
                    min_eyes = min(min_eyes, eyes_cov)
                    grp_u0, grp_u1 = min(grp_u0, u0), max(grp_u1, u1)
                    grp_v0, grp_v1 = min(grp_v0, v0), max(grp_v1, v1)
                    obj += 0.95 * hw * (0.60 * safe_cov + 0.40 * eyes_cov)
                else:
                    any_clipped = True
                    min_safe = min(min_safe, safe_cov)
                    min_raw = min(min_raw, raw_cov)
                    min_eyes = min(min_eyes, eyes_cov)
                    obj -= 8.5 * max(0.70, hw) * (1.20 - 0.5 * safe_cov)

            # 构图对称居中（围绕完整入窗的主角/双主角中心，自动贴合斜窗真实视觉中线！）
            if protag_ok and included >= 1:
                grp_cx = (grp_u0 + grp_u1) * 0.5
                grp_cy = (grp_v0 + grp_v1) * 0.5
                obj -= 1.20 * abs(grp_cx - mid_u) + 0.85 * abs(grp_cy - ideal_v)

            # 仅在【第一主角完整 + 0 切脸 + 0 肩臂穿帮】时授予高额构图奖励！
            if protag_ok and (not any_clipped) and (not any_bleed):
                if colead:
                    if colead_ok and included == 2:
                        obj += 6.8
                    elif included == total_h and total_h <= 3:
                        obj += 6.2
                    elif included == 1:
                        obj += 5.4
                    else:
                        obj += 4.2
                else:
                    # 1 主角 + 后景配角：优先纯净聚焦第一主角（若 2/3 人同框完全不切脸也可加分，绝不为凑人头牺牲主角！）
                    if included == 1:
                        obj += 6.6
                    elif included == 2:
                        obj += 6.5
                    elif included == total_h and total_h <= 3:
                        obj += 5.6
                    else:
                        obj += 4.0
            elif not protag_ok:
                obj -= 6.0

            obj -= 0.22 * abs(1.0 - sc)
            if is_poster:
                obj -= 0.24 * sy

            if obj > best_obj:
                best_obj = obj
                best_box = (sx, sy, sx + win_w, sy + win_h)
                best_stats = (
                    included,
                    (min_safe if included > 0 else 0.0),
                    (min_raw if included > 0 else 0.0),
                    (min_eyes if included > 0 else 0.0),
                    lead0_head_h,
                    any_clipped or (not protag_ok) or (included == 0),
                    any_bleed,
                    1.0 / sc,
                )

    return best_box, best_stats


def _fit_dict_to_crop_placement(fit: Dict[str, Any]) -> CropPlacement:
    box_raw = fit.get("box") or (0.0, 0.0, 1.0, 1.0)
    box = (float(box_raw[0]), float(box_raw[1]), float(box_raw[2]), float(box_raw[3]))
    return CropPlacement(
        box=box,
        focus_x=0.5,
        focus_y=0.42,
        has_face=bool(fit.get("has_face")),
        face_count=int(fit.get("face_count", 0)),
        included_faces=int(fit.get("included_faces", 0)),
        head_vis=float(fit.get("head_vis", 0.0)),
        raw_vis=float(fit.get("raw_vis", 0.0)),
        head_h_crop=float(fit.get("head_h", 0.0)),
        head_clipped=bool(fit.get("head_clipped")),
        body_bleed=bool(fit.get("body_bleed")),
        scrim_overlap=0.0,
        crop_sharpness=float(fit.get("crop_sharp", 0.0)),
        crop_brightness=float(fit.get("crop_luma", 0.0)),
        crop_contrast=float(fit.get("crop_contrast", 0.0)),
        subject_focus=float(fit.get("subj_focus", 1.0)),
        white_frac=float(fit.get("white_frac", 0.0)),
        zoom=float(fit.get("zoom", 1.0)),
        crop_drab_frac=0.0,
        crop_vivid_frac=float(fit.get("crop_vivid_c", 0.0)),
        crop_p50=float(fit.get("crop_p50", 0.0)),
        crop_colorfulness=float(fit.get("crop_chroma", 0.0)) * 255.0,
        rim_slice=float(fit.get("rim_slice", 0.0)),
        empty_frac=float(fit.get("empty_frac", 0.0)),
        top_skin_cut=float(fit.get("top_skin_cut", 0.0)),
        side_skin_cut=float(fit.get("side_skin_cut", 0.0)),
        crop_skin_frac=0.0,
        text_intrusion=float(fit.get("poly_text_in", 0.0)),
        crop_sat_mean=float(fit.get("crop_chroma", 0.0)),
        crop_extreme_sat=float(fit.get("crop_ex_sat", 0.0)),
    )


def _fit_dict_to_eye_placement(fit: Dict[str, Any]) -> EyePlacement:
    box_raw = fit.get("box") or (0.0, 0.0, 1.0, 1.0)
    box = (float(box_raw[0]), float(box_raw[1]), float(box_raw[2]), float(box_raw[3]))
    return EyePlacement(
        box=box,
        has_face=bool(fit.get("has_face")),
        head_vis=float(fit.get("head_vis", 0.0)),
        raw_vis=float(fit.get("raw_vis", 0.0)),
        eye_vis=float(fit.get("eye_vis", 0.0)),
        head_h_eye=float(fit.get("head_h", 0.0)),
        head_clipped=bool(fit.get("head_clipped")),
        body_bleed=bool(fit.get("body_bleed")),
        face_count=int(fit.get("face_count", 0)),
        included_faces=int(fit.get("included_faces", 0)),
        eye_brightness=float(fit.get("crop_luma", 0.0)),
        eye_contrast=float(fit.get("crop_contrast", 0.0)),
        white_frac=float(fit.get("white_frac", 0.0)),
        bright_bg_frac=float(fit.get("white_frac", 0.0)),
        salience_focus=float(fit.get("subj_focus", 1.0)),
        zoom=float(fit.get("zoom", 1.0)),
        eye_sharpness=float(fit.get("crop_sharp", 0.0)),
        eye_drab_frac=0.0,
        eye_vivid_frac=float(fit.get("crop_vivid_c", 0.0)),
        eye_p50=float(fit.get("crop_p50", 0.0)),
        eye_colorfulness=float(fit.get("crop_chroma", 0.0)) * 255.0,
        corner_slice=float(fit.get("rim_slice", 0.0)),
        eye_empty_frac=float(fit.get("empty_frac", 0.0)),
        top_skin_cut=float(fit.get("top_skin_cut", 0.0)),
        side_skin_cut=float(fit.get("side_skin_cut", 0.0)),
        eye_skin_frac=0.0,
        text_intrusion=float(fit.get("poly_text_in", 0.0)),
        eye_sat_mean=float(fit.get("crop_chroma", 0.0)),
        eye_extreme_sat=float(fit.get("crop_ex_sat", 0.0)),
    )


def find_best_slant_window(
    image: Image.Image,
    key=None,
    window_aspect: float = TRAILER_WINDOW_ASPECT,
    faces=None,
) -> CropPlacement:
    """
    04 预告（右侧平行四边形斜窗，skew=0.205 + 右下角播放键）v25 几何求解器：
    直连 v25_scorer（filter_faces_v25 + compute_title_map_v25 + solve_crop04_v25），
    确保选图阶段与渲染兜底阶段 100% 使用同一套校准后的无损斜窗几何算法！
    """
    from app.plugins.mediacovergenerator.style.v25_scorer import (
        compute_title_map_v25,
        detect_faces_raw_v25,
        extract_heads_v25,
        filter_faces_v25,
        solve_crop04_v25,
    )

    rgb = image.convert("RGB")
    is_poster = (rgb.width / float(max(1, rgb.height))) < POSTER_ASPECT
    raw_f = list(faces) if faces is not None else detect_faces_raw_v25(rgb, key)
    clean_f = filter_faces_v25(raw_f, rgb, is_poster)
    heads = extract_heads_v25(clean_f, rgb)
    tmap = compute_title_map_v25(rgb, heads, is_poster)
    fits = solve_crop04_v25(rgb, heads, tmap)
    return _fit_dict_to_crop_placement(fits[0])


def find_best_eye_window(
    image: Image.Image,
    key=None,
    eye_aspect: float = EYE_BOX_ASPECT,
    faces=None,
) -> EyePlacement:
    """
    16 窥视（真双弧杏仁眼窗）v25 几何求解器：
    直连 v25_scorer（filter_faces_v25 + compute_title_map_v25 + solve_crop16_v25），
    防止无头躯干穿帮、防止上下红弧削额头下巴，并确保选图与渲染兜底 1:1 对齐。
    """
    from app.plugins.mediacovergenerator.style.v25_scorer import (
        compute_title_map_v25,
        detect_faces_raw_v25,
        extract_heads_v25,
        filter_faces_v25,
        solve_crop16_v25,
    )

    rgb = image.convert("RGB")
    is_poster = (rgb.width / float(max(1, rgb.height))) < POSTER_ASPECT
    raw_f = list(faces) if faces is not None else detect_faces_raw_v25(rgb, key)
    clean_f = filter_faces_v25(raw_f, rgb, is_poster)
    heads = extract_heads_v25(clean_f, rgb)
    tmap = compute_title_map_v25(rgb, heads, is_poster)
    fit = solve_crop16_v25(rgb, heads, tmap)
    return _fit_dict_to_eye_placement(fit)


def _box_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return float(inter / max(1e-6, area_a + area_b - inter))


def generate_crop_proposals(
    image: Image.Image,
    style_index: int,
    primary_box: Tuple[float, float, float, float],
    *,
    has_face: bool = False,
    face_count: int = 0,
    used_zoom: float = 1.0,
    key=None,
) -> List[Tuple[float, float, float, float]]:
    """
    为 04 预告 / 16 窥视生成 1~2 套严格 1:1 零缩放零压缩、但位置显著不同的固定形状候选裁剪框：
    - 绝不放大/缩小/压扁图像，所有候选框与主框具有完全相同的原生像素尺寸 (win_w, win_h)；
    - 仅在整幅 16:9 横图上自由平移寻找第二处有构图价值的取景位（如另一位主角、左/中/右不同位置、或上/中不同构图），
      供 AI 实审挑出裁出来最惊艳的那一处！
    """
    proposals: List[Tuple[float, float, float, float]] = [primary_box]
    w_img, h_img = image.size
    src_aspect = w_img / float(max(1, h_img))

    if int(style_index) == 4:
        win_w, win_h = _native_cutout_size(
            src_aspect, TRAILER_CANVAS_W_FRAC, TRAILER_CANVAS_H_FRAC, TRAILER_WINDOW_ASPECT
        )
    else:
        win_w, win_h = _native_cutout_size(
            src_aspect, EYE_CANVAS_W_FRAC, EYE_CANVAS_H_FRAC, EYE_BOX_ASPECT
        )

    max_sx = max(0.0, 1.0 - win_w)
    max_sy = max(0.0, 1.0 - win_h)

    def _slide_box(sx: float, sy: float) -> Tuple[float, float, float, float]:
        sx = max(0.0, min(max_sx, float(sx)))
        sy = max(0.0, min(max_sy, float(sy)))
        return (sx, sy, sx + win_w, sy + win_h)

    psx, psy = float(primary_box[0]), float(primary_box[1])

    # 竖版海报：纵向有充足空间（如 04 高度 67%，16 高度 27%），生成避开底部片名与中上部备选位供 AI 择优
    if src_aspect < POSTER_ASPECT:
        alt_p: List[Tuple[float, float, float, float]] = []
        if psy > 0.04:
            alt_p.append(_slide_box(max_sx * 0.5, 0.0))
        if psy < max_sy * 0.45 and max_sy > 0.12:
            alt_p.append(_slide_box(max_sx * 0.5, min(max_sy * 0.65, psy + 0.14)))
        for cand_box in alt_p:
            if all(_box_iou(cand_box, prev) < 0.80 for prev in proposals):
                proposals.append(cand_box)
                if len(proposals) >= 2:
                    break
        return proposals
    pcx = psx + win_w * 0.5
    pcy = psy + win_h * 0.5
    alt_candidates: List[Tuple[float, float, float, float]] = []

    if int(style_index) == 4:
        # 04 预告横向自由空间大（16:9 下 sx∈[0, 0.522]）：优先尝试锁定另一主角/居中构图/次显著横向峰
        if has_face and face_count >= 2:
            faces = _detect_crop_faces(image, key)
            heads = _extract_detailed_heads(faces)
            if len(heads) >= 2:
                # 备选：以最大单人主角为中心平移，或以全体中心平移
                h0 = heads[0]
                alt_candidates.append(_slide_box((h0[0] + h0[2]) * 0.5 - win_w * 0.5, (h0[1] + h0[3]) * 0.5 - win_h * 0.36))
                grp_cx = sum((h[0] + h[2]) * 0.5 for h in heads[:2]) * 0.5
                grp_cy = sum((h[1] + h[3]) * 0.5 for h in heads[:2]) * 0.5
                alt_candidates.append(_slide_box(grp_cx - win_w * 0.5, grp_cy - win_h * 0.38))
        # 若主框偏左或偏右，优先补充「整幅 16:9 横图视觉居中」位（官方剧照双人/主角最常居于中央，避免单脸偏置误切另一位主角），
        # 再补充另一侧显著视觉峰（严守 1:1 尺寸不变，零缩放零压缩！）
        center_sx = max_sx * 0.5
        if abs(psx - center_sx) > 0.07:
            alt_candidates.append(_slide_box(center_sx, min(psy, max_sy * 0.25)))
        sal = _saliency_map_no_face(image, False)
        sh, sw = sal.shape
        col_e = sal[: int(sh * 0.78), :].mean(axis=0)
        masked = col_e.copy()
        m0 = max(0, int((pcx - 0.20) * sw))
        m1 = min(sw, int((pcx + 0.20) * sw))
        masked[m0:m1] = 0.0
        if float(masked.max()) > float(col_e.max()) * 0.78:
            sec_cx = (int(np.argmax(masked)) + 0.5) / float(sw)
            alt_candidates.append(_slide_box(sec_cx - win_w * 0.5, psy))
        alt_candidates.append(_slide_box(center_sx, max_sy * 0.30))
        iou_lim = 0.78
    else:
        # 16 窥视纵向自由空间大（16:9 下 sy∈[0, 0.390], sx∈[0, 0.140]）：优先尝试上移保头顶与左右居中平移，绝不盲目下移削头！
        if psy > 0.05:
            alt_candidates.append(_slide_box(max_sx * 0.5, max(0.0, psy - 0.14)))
            if psy > 0.16:
                alt_candidates.append(_slide_box(max_sx * 0.5, 0.0))
        if max_sx > 0.05:
            alt_sx = max_sx * 0.5 if abs(psx - max_sx * 0.5) > 0.03 else (max_sx if psx < max_sx * 0.5 else 0.0)
            alt_candidates.append(_slide_box(alt_sx, psy))
        if (not has_face) and psy < 0.04 and max_sy > 0.12:
            alt_candidates.append(_slide_box(max_sx * 0.5, min(max_sy, psy + 0.08)))
        iou_lim = 0.84

    for cand_box in alt_candidates:
        if all(_box_iou(cand_box, prev) < iou_lim for prev in proposals):
            proposals.append(cand_box)
            if len(proposals) >= 2:
                break
    return proposals


@dataclass
class Assessment:
    score: float
    reasons: List[str] = field(default_factory=list)
    brightness: float = 0.0
    sharpness: float = 0.0
    largest_face: float = 0.0
    colorfulness: float = 0.0
    poster: bool = False
    # 扩展视觉 DNA（全部带默认值，100% 向后兼容）
    hue: Optional[float] = None
    contrast: float = 0.0
    highlights: float = 0.0
    aspect: float = 1.0
    center_focus: float = 1.0
    center_brightness: float = 0.0
    face_cx: Optional[float] = None
    face_cy: Optional[float] = None
    bokeh_ratio: float = 1.0
    bottom_left_clutter: float = 1.0
    letterbox: float = 0.0
    base_score: float = 0.0
    eye_fit: Optional[EyePlacement] = None
    # v2 空间与色彩 DNA
    dynamic_range: float = 0.0
    saturation_mean: float = 0.0
    top_colorfulness: float = 0.0
    top_brightness: float = 0.0
    bottom_colorfulness: float = 0.0
    bottom_brightness: float = 0.0
    right_edge_energy: float = 1.0
    right_edge_color: float = 0.0
    border_whiteness: float = 0.0
    border_blackness: float = 0.0
    upper_focus: float = 1.0
    center_col_focus: float = 1.0
    arch_corner_busy: float = 1.0
    reticle_sharpness: float = 0.0
    reticle_brightness: float = 0.0
    reticle_contrast: float = 0.0
    bottom_right_clutter: float = 1.0
    stroke_404_luma: float = 0.0
    stroke_404_sat: float = 0.0
    stroke_404_energy: float = 1.0
    text_density: float = 0.0
    # v3 视觉指纹 + 细框/彩度指标
    visual_sig: Optional[Tuple[float, ...]] = None
    sat_p80: float = 0.0
    edge_whiteness: float = 0.0
    edge_blackness: float = 0.0
    wide_face_cx: Optional[float] = None
    wide_face_cy: Optional[float] = None
    arch_face_cut: float = 0.0
    # v4 严格裁图对象（01/04/05 与 16 共用 384px 高精度检测）
    slit_fit: Optional[CropPlacement] = None
    slant_fit: Optional[CropPlacement] = None
    surround_fit: Optional[CropPlacement] = None
    # v4 零瑕疵整图检测 DNA
    studio_white_frac: float = 0.0      # 纯白/浅灰光滑棚拍底色占比
    bright_border_frac: float = 0.0     # 四周泛白低饱和底边占比
    bot_slab_black_frac: float = 0.0    # 底部 35% 死黑大色块占比
    bot_slab_white_frac: float = 0.0    # 底部 35% 死白/浅色大横幅占比
    top_slab_white_frac: float = 0.0    # 顶部 28% 死白大横幅占比
    split_seam: bool = False            # 多格拼接图硬切分缝检测
    source_face_edge_clip: bool = False # 原图人物头部已贴边/被源图裁切
    face_count: int = 0                 # 检出有效人数
    interior_sharpness_med: float = 0.0 # 中央 4×4 区块清晰度中位数（防字幕/边框伪高清）
    stroke_404_left_luma: float = 0.0   # 03 404 左「4」区亮度
    stroke_404_right_luma: float = 0.0  # 03 404 右「4」区亮度
    hud_top_right_luma: float = 0.0     # 13 焦距右上白色 EVF 参数底亮
    garish_flat_bg_frac: float = 0.0    # 刺眼纯色棚拍/蓝幕绿幕背景占比（如剧照纯蓝底幕）
    # v7 16:9 宽图高级摄影美学 DNA
    focal_sharpness: float = 0.0        # 对焦主体清晰度（兼容大光圈浅景深虚化剧照，不再误杀高 bokeh 剧照）
    face_sharpness: float = 0.0         # 主角人脸区域实际锐度
    dark_frac: float = 0.0              # 极暗像素（luma<30）占比
    overlay_text_score: float = 0.0     # 底部大字片名/画中画拼贴杂乱度
    code_screen: bool = False           # 密集代码或纯文字屏标记
    # v8 亮眼大片 vs 平庸日常照辨别 DNA
    luma_p50: float = 100.0             # 全图中位亮度（识破“单块高光拉高均值但大半画面暗沉”的日常抓拍）
    drab_murky_frac: float = 0.0        # 暗沉泥灰 / 杂乱暗绿褐阴影占比（排除温暖电影琥珀暗调）
    vivid_pop_frac: float = 0.0         # 通透明亮且具色彩活度的吸睛像素占比
    color_harmony: float = 0.0          # 双色对比高级电影调色和谐度（0~1）
    # v9 多模态 AI 审美把关结果（由 services/ai_curator.py 按图永久缓存注入）
    ai_score: Optional[float] = None      # 1.0~10.0 AI 原图高级感评分（竖图海报 + 横图背景全覆盖）
    ai_note: str = ""                     # 不超过 12 字的 AI 原图简评
    crop_ai_score: Optional[float] = None # 1.0~10.0 AI 裁图成品实际观感评分（04 预告 / 16 窥视竖横双轨）
    crop_ai_note: str = ""                # 不超过 12 字的 AI 裁图成品简评
    # v14 用户真实审美校准 DNA（色调高级克制 + 大片呼吸感 + 现代视觉先验 + 题材氛围匹配）
    refined_tone_frac: float = 0.0        # 高级克制通透色调占比（S<=0.52 且 luma∈[45,238]）
    extreme_sat_frac: float = 0.0         # 刺眼荧光高饱和占比（S>0.82 且 V>0.40）
    neon_oversat_frac: float = 0.0        # 廉价高饱和占比（S>0.70 且 V>0.45）
    tacky_warm_frac: float = 0.0          # 土味刺眼大红大黄高饱和占比
    top1_share: float = 0.0               # 主色相集中度
    palette_cohesion: float = 0.0         # 单/双色调色统一性
    clutter_ratio: float = 0.0            # 4×4 空间拥挤杂乱度
    grad_p90: float = 0.0                 # 90 分位局部边缘锐利度（区分现代电影柔光 vs 老线稿噪点）
    extreme_edge_frac: float = 0.0        # 极端硬边锯齿/粗黑描边占比
    very_dark_frac: float = 0.0           # 死黑像素（luma<18）占比
    bright_frac: float = 0.0              # 通透明亮像素（luma>200）占比
    smooth_bg_frac: float = 0.0           # 平滑低频区域占比
    grad_mean: float = 0.0                # 平均局部梯度
    production_year: Optional[int] = None # 影视发行年份（温和现代精修先验）
    dark_genre_match: bool = False        # 16 窥视暗黑/恐怖/惊悚/悬疑题材命中
    light_genre_clash: bool = False       # 16 窥视甜宠/喜剧/合家欢冲突题材命中
    # v25 冻结校准打分与多窗裁图数据（全部带默认值，100% 向后兼容）
    v25_local_score: float = 0.0
    v25_tier: str = "ok"
    v25_meta: Optional[Dict[str, float]] = None
    genres: Tuple[str, ...] = ()
    ai_kind: str = ""
    crop_ai_kind: str = ""
    slant_v25_fit: Optional[Dict[str, Any]] = None
    slant_alt_v25_fits: Tuple[Dict[str, Any], ...] = ()
    eye_v25_fit: Optional[Dict[str, Any]] = None

    def describe(self):
        return "、".join(self.reasons) if self.reasons else "合适"


def _prepare(image):
    image = image.convert("RGB")
    raw_w = max(1, image.width)
    raw_h = max(1, image.height)
    width = ASSESS_WIDTH
    if raw_w / float(raw_h) < POSTER_ASPECT:
        width = max(16, int(round(ASSESS_WIDTH * raw_w / float(raw_h))))
    if raw_w != width:
        height = max(16, int(round(raw_h * width / float(raw_w))))
        image = image.resize((width, height), Image.Resampling.BILINEAR)
    elif raw_h < 16 or raw_w < 16:
        image = image.resize((max(16, raw_w), max(16, raw_h)), Image.Resampling.BILINEAR)
    return image


def _resolution(image, requested, native):
    if native and min(native) > 0:
        return max(native)
    if requested and max(image.size) < requested * 0.96:
        return max(image.size)
    return None


def _region_colorfulness(rgb_patch: np.ndarray) -> float:
    if rgb_patch.size == 0:
        return 0.0
    rg = rgb_patch[..., 0] - rgb_patch[..., 1]
    yb = (rgb_patch[..., 0] + rgb_patch[..., 1]) * 0.5 - rgb_patch[..., 2]
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _visual_signature(gray: Image.Image) -> Optional[Tuple[float, ...]]:
    grid = np.asarray(gray.resize((8, 8), Image.Resampling.BILINEAR), dtype=np.float32).ravel()
    centered = grid - float(grid.mean())
    norm = float(np.linalg.norm(centered))
    if norm < 1e-3:
        return None
    unit = centered / norm
    return tuple(round(float(v), 4) for v in unit)


def _visual_similarity(sig1: Optional[Tuple[float, ...]], sig2: Optional[Tuple[float, ...]]) -> float:
    if not sig1 or not sig2 or len(sig1) != 64 or len(sig2) != 64:
        return 0.0
    a = np.asarray(sig1, dtype=np.float32)
    b = np.asarray(sig2, dtype=np.float32)
    direct = float(np.dot(a, b))
    mirrored = float(np.dot(a, b.reshape(8, 8)[:, ::-1].ravel()))
    return max(0.0, direct, mirrored * 0.90)


def _dominant_hue(image) -> Optional[float]:
    small = image.copy()
    small.thumbnail((72, 72))
    hsv = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
    hue, sat, val = hsv[..., 0].ravel(), hsv[..., 1].ravel(), hsv[..., 2].ravel()
    weight = (sat ** 1.4) * np.clip((val - 0.12) / 0.45, 0.0, 1.0)
    skin = (hue < 0.11) & (sat > 0.12) & (sat < 0.62) & (val > 0.30)
    weight = np.where(skin, weight * 0.32, weight)
    if float(weight.sum()) < 0.032 * weight.size:
        return None
    bins = 36
    idx = (hue * bins).astype(np.int64) % bins
    hist = np.bincount(idx, weights=weight, minlength=bins)
    spread = hist + 0.6 * (np.roll(hist, 1) + np.roll(hist, -1)) + 0.25 * (np.roll(hist, 2) + np.roll(hist, -2))
    peak = int(np.argmax(spread))
    near = np.abs((idx - peak + bins // 2) % bins - bins // 2) <= 1
    chosen = weight[near]
    angle = hue[near] * 2.0 * math.pi
    mean = math.atan2(float((chosen * np.sin(angle)).sum()), float((chosen * np.cos(angle)).sum()))
    return (math.degrees(mean)) % 360.0


def _detect_letterbox(luma: np.ndarray) -> float:
    h, w = luma.shape
    if h < 40 or w < 40:
        return 0.0

    def _band_frac(arr_1d_mean, arr_1d_std):
        n = len(arr_1d_mean)
        lim = int(n * 0.28)
        top = 0
        while top < lim and arr_1d_mean[top] < 13.5 and arr_1d_std[top] < 6.5:
            top += 1
        bot = 0
        while bot < lim and arr_1d_mean[n - 1 - bot] < 13.5 and arr_1d_std[n - 1 - bot] < 6.5:
            bot += 1
        if top >= n * 0.065 and bot >= n * 0.065:
            return (top + bot) / float(n)
        return 0.0

    tb = _band_frac(luma.mean(axis=1), luma.std(axis=1))
    lr = _band_frac(luma.mean(axis=0), luma.std(axis=0))
    return max(tb, lr)


def _detect_split_seam(rgb: np.ndarray, luma: np.ndarray) -> bool:
    """检测多格拼接图（如上下两张剧照硬拼的海报）的贯穿式 1px 硬切分缝。"""
    h, w = luma.shape
    if h < 64 or w < 64:
        return False
    # 水平贯穿分缝（检查 y ∈ [0.18, 0.82]）
    y0, y1 = int(h * 0.18), int(h * 0.82)
    diff_y_rgb = np.abs(np.diff(rgb[y0:y1, :, :], axis=0)).mean(axis=(1, 2))
    diff_y_luma = np.abs(np.diff(luma[y0:y1, :], axis=0))
    if diff_y_rgb.size > 4:
        med_y = max(2.0, float(np.median(diff_y_rgb)))
        span_frac_y = (diff_y_luma > 24.0).mean(axis=1)
        if np.any((diff_y_rgb > max(28.0, med_y * 4.2)) & (span_frac_y > 0.72)):
            return True
    # 垂直贯穿分缝（检查 x ∈ [0.22, 0.78]）
    x0, x1 = int(w * 0.22), int(w * 0.78)
    diff_x_rgb = np.abs(np.diff(rgb[:, x0:x1, :], axis=1)).mean(axis=(0, 2))
    diff_x_luma = np.abs(np.diff(luma[:, x0:x1], axis=1))
    if diff_x_rgb.size > 4:
        med_x = max(2.0, float(np.median(diff_x_rgb)))
        span_frac_x = (diff_x_luma > 24.0).mean(axis=0)
        if np.any((diff_x_rgb > max(28.0, med_x * 4.2)) & (span_frac_x > 0.72)):
            return True
    return False


def _hue_distance(h1: Optional[float], h2: Optional[float]) -> float:
    if h1 is None or h2 is None:
        return 55.0
    diff = abs(h1 - h2) % 360.0
    return min(diff, 360.0 - diff)


def _build_head_boxes(faces) -> List[Tuple[float, float, float, float, float]]:
    if not faces:
        return []
    largest = max((f[2] - f[0]) for f in faces) or 1.0
    heads = []
    for x0, y0, x1, y1, _kind in faces:
        fw, fh = max(1e-4, x1 - x0), max(1e-4, y1 - y0)
        hx0 = max(0.0, x0 - fw * 0.22)
        hy0 = max(0.0, y0 - fh * 0.42)
        hx1 = min(1.0, x1 + fw * 0.22)
        hy1 = min(1.0, y1 + fh * 0.20)
        heads.append((hx0, hy0, hx1, hy1, (fw / largest) ** 1.5))
    heads.sort(key=lambda item: -item[4])
    return heads


def _framing_profiles(small: Image.Image, src_aspect: float) -> Tuple[np.ndarray, np.ndarray]:
    thumb = small.convert("HSV").resize((64, 64), Image.Resampling.BILINEAR)
    data = np.asarray(thumb, dtype=np.float32)
    value, saturation = data[..., 2], data[..., 1]
    grad_x = np.abs(np.diff(value, axis=1, prepend=value[:, :1]))
    grad_y = np.abs(np.diff(value, axis=0, prepend=value[:1, :]))
    energy = grad_x + grad_y + saturation * 0.12
    if src_aspect < 1.0:
        energy = energy * np.linspace(1.0, 0.45, 64, dtype=np.float32).reshape(64, 1)
    return energy.sum(axis=0), energy.sum(axis=1)


def _simulate_wide169_window(profiles, heads, src_aspect: float) -> Tuple[float, float, float, float, Optional[float], Optional[float]]:
    """快速对齐 16:9（1.778）裁剪窗口坐标，用于 02 巨幕 / 13 焦距精准测算。"""
    target = 16.0 / 9.0
    axis = 0 if src_aspect >= target else 1
    length = target / max(1e-4, src_aspect) if axis == 0 else src_aspect / target
    length = min(1.0, max(0.05, length))
    if length >= 0.96:
        margin = (1.0 - length) * 0.5
        box = (margin, 0.0, 1.0 - margin, 1.0) if axis == 0 else (0.0, margin, 1.0, 1.0 - margin)
    else:
        positions = np.linspace(0.0, 1.0 - length, 31)
        ends = np.clip(positions + length, 0.0, 1.0)
        profile = profiles[axis]
        cumulative = np.concatenate([[0.0], np.cumsum(profile)])
        total = max(1e-6, float(cumulative[-1]))
        content = (
            np.interp(ends * len(profile), np.arange(len(cumulative)), cumulative)
            - np.interp(positions * len(profile), np.arange(len(cumulative)), cumulative)
        ) / total
        if heads:
            ideal = 0.5 if axis == 0 else 0.36
            score = content * 0.1
            wsum = sum(h[4] for h in heads) or 1.0
            for hd in heads:
                lo, hi, wt = hd[axis], hd[axis + 2], hd[4] / wsum
                span = max(1e-6, hi - lo)
                cov = np.clip(np.minimum(ends, hi) - np.maximum(positions, lo), 0.0, None) / span
                score = score + wt * (cov ** 2 - 2.0 * cov * (1.0 - cov))
            top = heads[0]
            center = (top[axis] + top[axis + 2]) * 0.5
            score = score - 0.2 * np.abs((center - positions) / length - ideal)
        else:
            middle = (1.0 - length) * (0.5 if axis == 0 else 0.4)
            score = content - 0.15 * np.abs(positions - middle) / max(1e-6, 1.0 - length)
        start = float(positions[int(np.argmax(score))])
        box = (start, 0.0, min(1.0, start + length), 1.0) if axis == 0 else (0.0, start, 1.0, min(1.0, start + length))
    wx0, wy0, wx1, wy1 = box
    if not heads:
        return wx0, wy0, wx1, wy1, None, None
    main = heads[0]
    wcx = ((main[0] + main[2]) * 0.5 - wx0) / max(1e-4, wx1 - wx0)
    wcy = ((main[1] + main[3]) * 0.5 - wy0) / max(1e-4, wy1 - wy0)
    return wx0, wy0, wx1, wy1, float(wcx), float(wcy)


def _slice_box(arr: np.ndarray, wx0: float, wy0: float, wx1: float, wy1: float) -> np.ndarray:
    h, w = arr.shape[:2]
    x0 = max(0, min(w - 1, int(round(wx0 * w))))
    x1 = max(x0 + 1, min(w, int(round(wx1 * w))))
    y0 = max(0, min(h - 1, int(round(wy0 * h))))
    y1 = max(y0 + 1, min(h, int(round(wy1 * h))))
    return arr[y0:y1, x0:x1]


# ----------------------------------------------------------------
# 16 款动态封面样式：逐款严格裁图 / 零瑕疵整图协同评分函数（无副作用）
# ----------------------------------------------------------------


def _score_strict_crop(
    fit: Optional[CropPlacement],
    *,
    style_name: str,
    min_sharp: float = 340.0,
    min_luma: float = 54.0,
    max_luma: float = 186.0,
    scrim_check: bool = True,
    is_poster: bool = False,
) -> Tuple[float, List[str]]:
    """01 序幕 / 04 预告 / 05 环幕共用的严格裁图纪律评分内核。"""
    if fit is None:
        return 0.0, []
    bonus = 0.0
    extra: List[str] = []

    # 1. 裁切窗内部清晰度与曝光质量（拦截模糊草地/死黑/过曝棚拍）
    if fit.crop_sharpness < min_sharp * 0.72:
        bonus -= 1.25
        extra.append(f"{style_name}裁切区发糊")
    elif fit.crop_sharpness < min_sharp:
        bonus -= 0.50
    elif fit.crop_sharpness >= 750.0:
        bonus += 0.28

    if fit.crop_brightness < min_luma:
        bonus -= 0.75
        extra.append(f"{style_name}裁切区偏暗")
    elif fit.crop_brightness > max_luma:
        bonus -= 0.55
    elif (min_luma + 14.0) <= fit.crop_brightness <= (max_luma - 14.0) and fit.crop_contrast >= 40.0:
        bonus += 0.34

    if fit.crop_contrast < 30.0:
        bonus -= 0.55

    if fit.white_frac > 0.24:
        bonus -= 0.90
        extra.append(f"{style_name}裁切窗纯白棚拍底")
    elif fit.white_frac > 0.14:
        bonus -= 0.38

    # 1.5 横图裁切窗高级感与亮眼度质检（正式竖版海报原本具有高级设计感，不误伤暗调典藏海报）
    if not is_poster:
        if fit.crop_drab_frac >= 0.38:
            bonus -= 1.25 + min(0.95, (fit.crop_drab_frac - 0.38) * 3.5)
            extra.append(f"{style_name}裁切区暗沉杂乱偏日常")
        elif fit.crop_drab_frac >= 0.30 and fit.crop_p50 < 62.0:
            bonus -= 0.72
            extra.append(f"{style_name}裁切区中调偏暗不够亮眼")

        if fit.crop_vivid_frac < 0.12 and fit.crop_contrast < 52.0:
            bonus -= 0.75
            extra.append(f"{style_name}裁切区色调平淡偏日常")
        elif fit.crop_drab_frac < 0.22 and fit.crop_p50 >= 84.0 and fit.crop_vivid_frac >= 0.18:
            bonus += 0.48
    elif fit.crop_drab_frac < 0.26 and fit.crop_vivid_frac >= 0.18:
        bonus += 0.24

    # 2. 严格人脸与断臂残影纪律
    if fit.has_face:
        if (not fit.head_clipped) and (not fit.body_bleed) and fit.included_faces >= 1 and fit.head_vis >= 0.84:
            if scrim_check and fit.scrim_overlap > 0.18:
                bonus -= 0.95
                extra.append("人物偏低易被底部标题遮挡")
            else:
                # 单人或紧凑双人且全部完整入窗（含从多人横图中无穿帮精准孤立出 1~2 位主角）：黄金满分！
                if fit.included_faces <= 2 and 0.16 <= fit.head_h_crop <= 0.62:
                    bonus += 1.75
                elif fit.included_faces == 3:
                    bonus += 0.95
                else:
                    bonus += 0.55
        else:
            if fit.head_clipped:
                bonus -= 2.35
                extra.append(f"{style_name}裁切边缘易削人物头部")
            if fit.body_bleed:
                bonus -= 1.35
                extra.append(f"{style_name}裁切边缘残留旁人肩臂")
            if scrim_check and fit.scrim_overlap > 0.18:
                bonus -= 0.65
                if "人物偏低易被底部标题遮挡" not in extra:
                    extra.append("人物偏低易被底部标题遮挡")
        if fit.included_faces >= 4:
            bonus -= 0.85
        if fit.zoom > 1.55:
            bonus -= 0.20 * (fit.zoom - 1.55)
    else:
        # 无脸场景：必须有清晰聚焦的中心主体，绝不选空草地/虚空背景！
        if fit.subject_focus >= 1.24 and fit.crop_sharpness >= 460.0 and fit.crop_contrast >= 38.0:
            bonus += 0.48
        elif fit.subject_focus < 1.04 or fit.crop_sharpness < 360.0:
            bonus -= 1.15
            extra.append(f"{style_name}裁切区缺少清晰主体")
    return bonus, extra


def _synergy_01_gallery(a: Assessment) -> Tuple[float, List[str]]:
    """01 序幕：6 条满屏竖幅画廊（0.604 竖条），优先 2:3 官方竖版海报满格贴合并严控防削头/防挡脸。"""
    bonus, extra = _score_strict_crop(
        a.slit_fit,
        style_name="竖条",
        min_sharp=340.0,
        min_luma=52.0,
        max_luma=186.0,
        scrim_check=True,
        is_poster=a.poster,
    )
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.44
    elif 0.52 <= a.aspect <= 0.85:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.30
    # 01 序幕收窄条极窄（宽比 0.235），单人聚焦海报在展开与收窄状态下都绝不切到旁人半脸
    if a.slit_fit is not None and a.slit_fit.has_face and not a.slit_fit.head_clipped:
        if a.slit_fit.face_count == 1:
            bonus += 0.55
        elif a.slit_fit.face_count >= 3:
            bonus -= 0.45
    if a.split_seam:
        bonus -= 0.55
        extra.append("拼接分格海报")
    if a.border_whiteness >= 0.28 or a.bot_slab_white_frac > 0.48 or a.top_slab_white_frac > 0.48:
        bonus -= 0.45
    if a.bot_slab_black_frac > 0.62:
        bonus -= 0.30
    if a.studio_white_frac > 0.38:
        bonus -= 0.48
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.90
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.45
        extra.append("源图人物贴边裁切")
    return bonus, extra


def _synergy_02_titan(a: Assessment) -> Tuple[float, List[str]]:
    """02 巨幕（v14）：16:9 满幅高质感影院实景剧照（左下标题暗区 + 右下小窗），聚焦画幅构图与留白，不误伤清透亮调大片。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.50:
        bonus += 0.34
    elif a.aspect < 1.15:
        bonus -= 0.48
    if a.studio_white_frac > 0.36:
        bonus -= 0.65
        extra.append("纯白棚拍底缺少影院感")
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.05
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam:
        bonus -= 0.65
        extra.append("多图硬拼接剧照")
    if a.code_screen:
        bonus -= 1.20
    if a.bokeh_ratio >= 1.32 and a.focal_sharpness >= 320.0:
        bonus += min(0.42, 0.16 + (a.bokeh_ratio - 1.25) * 0.22)
    if a.upper_focus >= 1.04:
        bonus += 0.18
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.34 <= fcx <= 0.78 and 0.14 <= fcy <= 0.58:
            bonus += 0.44 + (0.14 if a.face_sharpness >= 260.0 else 0.0)
        elif fcx < 0.30 and fcy > 0.54:
            bonus -= 0.42
        elif fcx > 0.76 and fcy > 0.66:
            bonus -= 0.28
    if a.source_face_edge_clip:
        bonus -= 0.34
        extra.append("源图人物贴边裁切")
    if a.bottom_left_clutter < 0.85:
        bonus += 0.30
    elif a.bottom_left_clutter > 1.30:
        bonus -= 0.22
    if a.bottom_right_clutter < 1.08:
        bonus += 0.10
    return bonus, extra


def _synergy_03_notfound(a: Assessment) -> Tuple[float, List[str]]:
    """03 404（v14）：黑底巨大白色镂空 404（三字透图）+ 全屏 16:9 完整横图展示，确保中央透字区不死黑不纯白。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.45:
        bonus += 0.28
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 0.95
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.10
    if a.split_seam:
        bonus -= 0.55
    if a.stroke_404_luma < 56.0:
        bonus -= 0.82
        extra.append("中央透字区过暗")
    elif a.stroke_404_luma > 218.0:
        bonus -= 0.58
        extra.append("中央透字区过白")
    elif 82.0 <= a.stroke_404_luma <= 186.0:
        bonus += 0.42
    if a.stroke_404_left_luma > 218.0 or a.stroke_404_right_luma > 218.0 or a.studio_white_frac > 0.34:
        bonus -= 0.65
        extra.append("404两侧透图过白易融进白字")
    elif a.stroke_404_left_luma < 40.0 and a.stroke_404_right_luma < 40.0:
        bonus -= 0.36
    if a.stroke_404_energy >= 0.98:
        bonus += 0.22
    return bonus, extra


def _synergy_04_trailer(a: Assessment) -> Tuple[float, List[str]]:
    """
    04 预告（v14）：右侧平行四边形斜窗（skew=0.205 + 右下播放键）。
    核心审美原则：
    1. 选图好看 + 色调亮眼高级是前提，其次裁切位置得当；
    2. 竖版海报审美下限高且 2:3 裁 1:1 天然契合，优先竖图；若竖图切头、片名文字闯入或本身差，自然回退亮眼横图。
    """
    bonus = 0.0
    extra: List[str] = []
    sf = a.slant_fit

    # 竖版海报审美下限优势：补偿横图在 assess_base 中的均值高差，确保干净好看的竖版海报在 04 预告稳定占先；
    # 若竖图出现切头(-2.10)、片名文字闯入(-1.35)或暗沉(-0.95)，仍会自然回退到亮眼横图。
    if a.poster:
        bonus += 1.35
    elif a.aspect >= 1.35:
        bonus += 0.12

    if sf is not None:
        # 1. 04 预告强调「色调亮眼高级」：偏暗发灰扣分，明快通透且低刺眼高饱和加分
        if sf.crop_p50 >= 95.0 and sf.crop_brightness >= 92.0 and sf.crop_extreme_sat < 0.04:
            bonus += 0.46
        elif sf.crop_brightness < 58.0 or sf.crop_p50 < 52.0:
            bonus -= 0.95
            extra.append("斜窗画面偏暗发灰")
        if sf.crop_extreme_sat > 0.04:
            bonus -= min(0.85, (sf.crop_extreme_sat - 0.04) * 9.0)
            extra.append("斜窗色调偏刺眼土气")
        if sf.crop_contrast < 28.0:
            bonus -= 0.45
        if sf.crop_sharpness < 200.0:
            bonus -= 0.75
            extra.append("斜窗裁切区偏糊")

        # 2. 竖图片名文字闯入斜窗拦截
        if sf.text_intrusion >= 0.25:
            bonus -= min(1.35, sf.text_intrusion * 1.65)
            extra.append("竖图片名文字闯入斜窗")

        # 3. 防切头、防路人残影、防边缘切脸
        if sf.top_skin_cut >= 0.26:
            bonus -= 2.40
            extra.append("斜窗顶边疑似削切人头")
        elif sf.top_skin_cut >= 0.16:
            bonus -= 0.95
        if sf.side_skin_cut >= 0.28:
            bonus -= 2.10
            extra.append("斜窗左右斜边疑似切出残脸")
        elif sf.side_skin_cut >= 0.18:
            bonus -= 0.85

        if sf.has_face:
            if (not sf.head_clipped) and (not sf.body_bleed) and sf.included_faces >= 1 and sf.head_vis >= 0.80:
                if sf.included_faces <= 2:
                    bonus += 0.68
                elif sf.included_faces == 3:
                    bonus += 0.32
                else:
                    bonus -= 0.55
            else:
                if sf.head_clipped:
                    bonus -= 2.10
                    extra.append("斜窗边缘易削人物头部")
                if sf.body_bleed:
                    bonus -= 1.25
                    extra.append("斜窗边缘残留旁人肩臂")
        else:
            # 竖版精修艺术海报/动漫大片允许无正脸检测，仅轻度扣分；横图无脸扣分更严
            if a.poster:
                if sf.subject_focus < 0.95 or sf.empty_frac > 0.82:
                    bonus -= 0.85
            else:
                bonus -= 1.40
                extra.append("横图斜窗未识别到清晰人脸")

        if sf.rim_slice > 0.38:
            bonus -= 0.75 * sf.rim_slice
        if sf.empty_frac > 0.80:
            bonus -= 0.75
            extra.append("斜窗裁切后偏单调空洞")

    if a.garish_flat_bg_frac > 0.18:
        bonus -= 0.95
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.split_seam:
        bonus -= 0.65
    return bonus, extra


def _synergy_05_surround(a: Assessment) -> Tuple[float, List[str]]:
    """05 环幕：3D 弧形巨幕（0.848 近方竖卡 + 底部居中标题暗幕），优先 2:3 官方竖版海报满格贴合并严控防削头。"""
    bonus, extra = _score_strict_crop(
        a.surround_fit,
        style_name="弧卡",
        min_sharp=340.0,
        min_luma=56.0,
        max_luma=188.0,
        scrim_check=True,
        is_poster=a.poster,
    )
    if 0.58 <= a.aspect <= 0.78:
        bonus += 0.44
    elif 0.52 <= a.aspect <= 0.88:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.30
    if a.split_seam:
        bonus -= 0.55
        extra.append("拼接分格海报")
    if a.border_whiteness >= 0.28 or a.bot_slab_white_frac > 0.48 or a.top_slab_white_frac > 0.48:
        bonus -= 0.45
    if a.bot_slab_black_frac > 0.62:
        bonus -= 0.30
    if a.studio_white_frac > 0.38:
        bonus -= 0.48
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.90
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.45
        extra.append("源图人物贴边裁切")
    return bonus, extra


def _synergy_06_depth(a: Assessment) -> Tuple[float, List[str]]:
    """06 景深（v14）：16:9 横版大卡叠放 + 后排露出顶部条带，看重上缘通透感与立体景深层次。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.48:
        bonus += 0.28
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.studio_white_frac > 0.36:
        bonus -= 0.60
        extra.append("棚拍白底破坏景深层次")
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.00
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam:
        bonus -= 0.60
    if a.code_screen:
        bonus -= 1.15
    if a.top_brightness < 28.0:
        bonus -= 0.45
    elif 56.0 <= a.top_brightness <= 200.0 and a.extreme_sat_frac < 0.04:
        bonus += 0.32
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.32 <= fcx <= 0.78 and 0.16 <= fcy <= 0.60:
            bonus += 0.40 + (0.14 if a.face_sharpness >= 260.0 else 0.0)
        elif fcx < 0.32 and fcy > 0.56:
            bonus -= 0.34
    if a.source_face_edge_clip:
        bonus -= 0.32
    if a.bottom_left_clutter < 0.90:
        bonus += 0.20
    if a.bokeh_ratio >= 1.32:
        bonus += 0.20
    return bonus, extra


def _synergy_07_detail(a: Assessment) -> Tuple[float, List[str]]:
    """07 详情（v14）：左上 16:9 大主卡 + 底排 4 张缩略图，强调缩略图下的主体辨识度与画面纯净感。"""
    bonus = 0.0
    extra: List[str] = []
    if 1.50 <= a.aspect <= 1.95:
        bonus += 0.32
    elif a.aspect >= 1.38:
        bonus += 0.16
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.studio_white_frac > 0.34:
        bonus -= 0.65
        extra.append("纯白底易与主卡白边融为一体")
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.00
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam:
        bonus -= 0.60
    if a.code_screen:
        bonus -= 1.15
    if 76.0 <= a.brightness <= 192.0 and a.contrast >= 44.0:
        bonus += 0.32
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if fcx > 0.76 and fcy > 0.66:
            bonus -= 0.32
        elif 0.18 <= fcx <= 0.74 and 0.14 <= fcy <= 0.64:
            bonus += 0.34 + (0.14 if a.face_sharpness >= 260.0 else 0.0)
    if a.source_face_edge_clip:
        bonus -= 0.32
    return bonus, extra


def _synergy_08_fan(a: Assessment) -> Tuple[float, List[str]]:
    """08 扇面：8 张竖版海报沿圆弧展开，以新版基础高级色调分为主，轻量化补充比例与去拥挤协同。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.60 <= a.aspect <= 0.74:
        bonus += 0.32
    elif a.aspect > 1.0:
        bonus -= 0.50
    if a.face_cx is not None and a.face_cy is not None and 0.20 <= a.face_cx <= 0.80 and 0.12 <= a.face_cy <= 0.62:
        bonus += 0.20
    if a.source_face_edge_clip:
        bonus -= 0.30
    if a.split_seam:
        bonus -= 0.50
        extra.append("拼接分格海报")
    return bonus, extra


def _synergy_09_lenticular(a: Assessment) -> Tuple[float, List[str]]:
    """09 百叶：右侧完整竖版海报 + 左侧三色调立体百叶窗，拒绝高饱和老土色污染高级底色。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.32
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.split_seam:
        bonus -= 0.52
        extra.append("拼接分格海报")
    if a.source_face_edge_clip:
        bonus -= 0.28
    if a.palette_cohesion >= 0.90 and a.extreme_sat_frac < 0.03:
        bonus += 0.22
    return bonus, extra


def _synergy_10_diptych(a: Assessment) -> Tuple[float, List[str]]:
    """10 对开：左侧精确 2:3 满出血海报 + 右侧大片单色块。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.62 <= a.aspect <= 0.72:
        bonus += 0.34
    elif a.aspect > 1.0:
        bonus -= 0.56
    if a.border_whiteness >= 0.34 and a.edge_whiteness >= 0.48:
        bonus -= 0.42
        extra.append("白边破坏满出血对开接缝")
    if a.split_seam:
        bonus -= 0.52
        extra.append("拼接分格海报")
    if a.source_face_edge_clip:
        bonus -= 0.30
    if a.palette_cohesion >= 0.90 and a.extreme_sat_frac < 0.03:
        bonus += 0.22
    return bonus, extra


def _synergy_11_moongate(a: Assessment) -> Tuple[float, List[str]]:
    """11 月洞：深色美术馆墙 + 左侧顶天半圆拱龛装裱海报。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.32
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.arch_face_cut >= 0.12:
        bonus -= 0.65
        extra.append("人物靠拱角易被半圆拱顶削头")
    elif a.face_cx is not None and a.face_cy is not None and 0.24 <= a.face_cx <= 0.76 and 0.16 <= a.face_cy <= 0.64:
        bonus += 0.26
    if a.face_count >= 5:
        bonus -= 0.45
        extra.append("群像人物过多显拥挤")
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.30
    return bonus, extra


def _synergy_12_hanging(a: Assessment) -> Tuple[float, List[str]]:
    """12 展墙：极浅奶白纸墙上悬挂装裱海报。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.32
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.border_whiteness >= 0.36 and a.edge_whiteness >= 0.48:
        bonus -= 0.52
        extra.append("白边易融进浅色展墙")
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.28
    return bonus, extra


def _synergy_13_aperture(a: Assessment) -> Tuple[float, List[str]]:
    """13 焦距（v14）：现代微单取景器，偏爱浅景深电影剧照 + 清晰中央对焦框 + 右上参数可读性。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.48:
        bonus += 0.30
    elif a.aspect < 1.15:
        bonus -= 0.44
    if a.studio_white_frac > 0.36:
        bonus -= 0.65
        extra.append("纯白棚拍缺少实景取景质感")
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.00
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.20
    if a.split_seam:
        bonus -= 0.60
    if a.hud_top_right_luma > 204.0:
        bonus -= 0.45
        extra.append("右上过亮导致白色取景参数不清")
    elif a.hud_top_right_luma < 150.0:
        bonus += 0.24
    if a.reticle_sharpness >= 650.0:
        bonus += 0.32
    elif a.reticle_sharpness < 180.0:
        bonus -= 0.48
        extra.append("对焦框区域不够锐利")
    if a.bokeh_ratio >= 1.28:
        bonus += min(0.55, (a.bokeh_ratio - 1.12) * 0.50)
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.32 <= fcx <= 0.72 and 0.18 <= fcy <= 0.60:
            bonus += 0.44 + (0.16 if a.face_sharpness >= 240.0 else 0.0)
        elif fcx < 0.30 and fcy > 0.56:
            bonus -= 0.34
    if a.source_face_edge_clip:
        bonus -= 0.32
    if a.bottom_left_clutter < 0.88:
        bonus += 0.18
    return bonus, extra


def _synergy_14_layercard(a: Assessment) -> Tuple[float, List[str]]:
    """14 叠影：美术馆深色展墙 + 右侧三张旋转错层精装海报。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.32
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.28
    if a.face_cx is not None and a.face_cy is not None and 0.22 <= a.face_cx <= 0.78 and 0.12 <= a.face_cy <= 0.60:
        bonus += 0.22
    if a.palette_cohesion >= 0.90 and a.extreme_sat_frac < 0.03:
        bonus += 0.18
    return bonus, extra


def _synergy_15_filmstrip(a: Assessment) -> Tuple[float, List[str]]:
    """15 胶卷（v14）：斜倾 35mm 胶片带 + 镂空齿孔流光，偏爱宽银幕高级电影调色与宽容度。"""
    bonus = 0.0
    extra: List[str] = []
    if 1.50 <= a.aspect <= 2.35:
        bonus += 0.36
    elif a.aspect < 1.15:
        bonus -= 0.46
    if a.studio_white_frac > 0.36:
        bonus -= 0.62
        extra.append("白底棚拍缺少胶片电影感")
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.00
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.15
    if a.split_seam:
        bonus -= 0.58
    if a.dynamic_range >= 165.0 and a.contrast >= 44.0 and a.extreme_sat_frac < 0.03:
        bonus += 0.30
    if a.face_cy is not None and a.face_cy > 0.68:
        bonus -= 0.26
    if a.source_face_edge_clip:
        bonus -= 0.32
    return bonus, extra


def _synergy_16_gaze(a: Assessment) -> Tuple[float, List[str]]:
    """
    16 窥视（v14 暗黑血脉专属模型）：
    严格对齐用户审美铁律：
    1. 适合恐怖/惊悚/悬疑/暗黑犯罪片，适合色调灰暗深沉冷峻的图片，坚决淘汰色调过于明亮/甜宠阳光的图片；
    2. 竖图与横图同台竞争：2.5:1 宽扁眼窗下竖图若不切脸且暗黑质感佳可用，一旦太窄切脸则优先回退暗黑横图。
    """
    bonus = 0.0
    extra: List[str] = []
    ef = a.eye_fit

    # 1. 题材亲和度（恐怖/惊悚/悬疑/犯罪优先，甜宠喜剧/综艺降权）
    if a.dark_genre_match:
        bonus += 1.25
    elif a.light_genre_clash:
        bonus -= 0.80
        extra.append("题材偏轻松明亮与血脉眼窗违和")

    # 2. 撤销通用 assess_base 中“偏好明亮通透、惩罚暗调”的先验，让暗黑横图与暗黑海报公平同场竞争！
    if a.poster:
        # 抵消 POSTER_BONUS(+0.8) 对横图 backdrop_rank==0(+0.3) 的基础偏差，2.5:1 眼窗不人为偏袒竖图
        bonus -= 0.50
        if 75.0 <= a.luma_p50 <= 215.0 and a.dark_frac < 0.18:
            bonus -= 0.25
    else:
        if 105.0 <= a.luma_p50 <= 204.0 and a.dark_frac <= 0.10:
            bonus -= 0.78
        if a.highlights >= 190.0:
            bonus -= 0.30
        if a.brightness >= 26.0:
            if a.luma_p50 < 80.0 or a.brightness < 82.0:
                bonus += min(1.50, (84.0 - min(a.luma_p50, a.brightness)) / 34.0)
            if a.dark_frac > 0.14:
                bonus += min(1.15, (min(a.dark_frac, 0.72) - 0.14) * 3.8)
            if a.very_dark_frac > 0.06:
                bonus += min(0.85, (min(a.very_dark_frac, 0.45) - 0.06) * 4.5)
            if a.drab_murky_frac > 0.22:
                bonus += min(0.95, (min(a.drab_murky_frac, 0.65) - 0.22) * 3.5)
            if a.highlights < 145.0:
                bonus += 0.55
            if a.refined_tone_frac < 0.55:
                bonus += min(0.95, (0.55 - a.refined_tone_frac) * 1.80)

    if ef is not None:
        # 3. 眼窗内暗黑/灰暗冷峻影调核心分（彻底告别明亮阳光图！）
        if 30.0 <= ef.eye_brightness <= 108.0 and ef.eye_p50 <= 104.0:
            if ef.eye_contrast >= 32.0 and ef.eye_extreme_sat < 0.04:
                bonus += 1.15
                if ef.eye_sat_mean <= 0.44:
                    bonus += 0.32
            else:
                bonus += 0.55
        elif ef.eye_brightness < 24.0:
            bonus -= 1.10
            extra.append("眼窗内几乎死黑看不清主体")
        elif ef.eye_brightness > 138.0 or ef.eye_p50 > 136.0 or ef.white_frac > 0.08 or ef.bright_bg_frac > 0.16:
            over = max(ef.eye_brightness - 134.0, ef.eye_p50 - 134.0, 0.0)
            bonus -= 2.10 + min(1.40, over / 32.0)
            extra.append("色调过于明亮违和暗黑血脉眼窗")
        elif ef.eye_brightness > 116.0 or ef.eye_p50 > 114.0:
            bonus -= 0.85
            extra.append("画面偏明亮不够暗黑压抑")

        if ef.eye_extreme_sat > 0.04:
            bonus -= min(1.10, (ef.eye_extreme_sat - 0.04) * 11.0)
            extra.append("高饱和鲜艳色彩违和暗黑氛围")
        if ef.eye_contrast < 24.0:
            bonus -= 0.55
        if ef.eye_sharpness > 0.0 and ef.eye_sharpness < 180.0:
            bonus -= 0.85
            extra.append("眼窗内画质偏糊")

        # 竖图片名文字闯入杏仁眼拦截
        if ef.text_intrusion >= 0.22:
            bonus -= min(1.40, ef.text_intrusion * 1.75)
            extra.append("竖图片名文字闯入眼窗")

        # 4. 严格防切头/防竖图太窄切脸
        if ef.has_face:
            if (not ef.head_clipped) and (not ef.body_bleed) and ef.included_faces >= 1 and ef.head_vis >= 0.78 and ef.eye_vis >= 0.94:
                if ef.included_faces <= 2 and 0.20 <= ef.head_h_eye <= 0.80:
                    bonus += 1.65
                elif ef.included_faces == 3:
                    bonus += 0.45
                else:
                    bonus -= 0.95
            else:
                if ef.head_clipped:
                    # 竖图在 2.5:1 宽扁眼窗切脸时严罚，促使其优雅回退到暗黑横图
                    bonus -= 2.80 if a.poster else 2.25
                    extra.append("人物头部易被弯曲眼睑削掉")
                if ef.body_bleed:
                    bonus -= 1.65
                    extra.append("眼窗边缘残留无头躯干")
            if ef.head_h_eye > 0.86:
                bonus -= 0.95
            if ef.included_faces >= 4:
                bonus -= 1.40
                extra.append("多人合照挤进尖锐眼角")
        else:
            # 暗黑恐怖大片或无正脸悬疑静景仍允许入选，仅温和降权
            bonus -= 1.15
            if ef.salience_focus < 0.92 or ef.eye_empty_frac > 0.82:
                bonus -= 0.85

        if ef.top_skin_cut >= 0.28:
            bonus -= 2.80
            extra.append("上眼睑疑似削切人头/面部")
        elif ef.top_skin_cut >= 0.18:
            bonus -= 1.10
        if ef.side_skin_cut >= 0.28:
            bonus -= 2.20
            extra.append("尖锐眼角疑似切出人物残脸")
        elif ef.side_skin_cut >= 0.18:
            bonus -= 0.90
        if ef.corner_slice > 0.38:
            bonus -= 0.95 * ef.corner_slice

    if a.studio_white_frac > 0.16:
        bonus -= 1.25
    if a.garish_flat_bg_frac > 0.18:
        bonus -= 1.10
    if a.code_screen:
        bonus -= 1.50
    return bonus, extra


_SYNERGY_BY_STYLE: Dict[int, Callable[[Assessment], Tuple[float, List[str]]]] = {
    1: _synergy_01_gallery,
    2: _synergy_02_titan,
    3: _synergy_03_notfound,
    4: _synergy_04_trailer,
    5: _synergy_05_surround,
    6: _synergy_06_depth,
    7: _synergy_07_detail,
    8: _synergy_08_fan,
    9: _synergy_09_lenticular,
    10: _synergy_10_diptych,
    11: _synergy_11_moongate,
    12: _synergy_12_hanging,
    13: _synergy_13_aperture,
    14: _synergy_14_layercard,
    15: _synergy_15_filmstrip,
    16: _synergy_16_gaze,
}


def style_synergy(a: Assessment, style_index: Optional[int]) -> float:
    """兼容旧调用签名：返回单张素材相对指定风格（1..16）的纯协同分值，绝不原地修改 a。"""
    if not style_index:
        return 0.0
    if a.letterbox >= 0.14:
        return -0.35
    scorer = _SYNERGY_BY_STYLE.get(int(style_index))
    if scorer is None:
        return 0.0
    bonus, _extra = scorer(a)
    return float(bonus)


def score_for_style(
    base: Assessment,
    style_index: Optional[int],
    *,
    is_thumb: bool = False,
    backdrop_rank: Optional[int] = None,
    ai_score: Optional[float] = None,
    ai_note: str = "",
    ai_kind: str = "",
    crop_ai_score: Optional[float] = None,
    crop_ai_note: str = "",
    crop_ai_kind: str = "",
    ai_unverified_penalty: float = 0.0,
    show_max_v25_local: Optional[float] = None,
    show_max_ai_fused: Optional[float] = None,
    poster_ai_kind: str = "",
    source_ai_kind: str = "",
    crop_fit_override: Optional[Dict[str, Any]] = None,
) -> Assessment:
    """
    基于 v25 校准引擎（v23 本地 + v13/V15/v9 AI + 04/16 真形状多窗）纯算术计算单款最终得分，
    绝不原地污染缓存，100% 兼容 16 款风格与旧调用签名。
    """
    from app.plugins.mediacovergenerator.style.v25_scorer import (
        AI_PB_VETO_KINDS,
        THRESHOLDS_V25,
        score_crop04_ai_v25,
        score_crop04_local_v25,
        score_crop16_ai_v25,
        score_crop16_local_v25,
    )

    reasons = list(base.reasons)
    s_idx = int(style_index) if style_index is not None else None
    meta = base.v25_meta or {}
    genres_list = list(base.genres or ())

    # ---- 分支 A：04 预告（v25 紧凑 13 特征本地 + V15 年份感知 AI 精准融合） ----
    if s_idx == 4:
        fit = crop_fit_override or base.slant_v25_fit
        if fit is not None:
            show_max_ls = float(show_max_v25_local) if show_max_v25_local is not None else float(base.v25_local_score)
            raw_c4_ls, plugin_c4_ls, _lt, l_reasons = score_crop04_local_v25(
                float(base.v25_local_score), show_max_ls, base.poster, meta, fit
            )
            for m in l_reasons:
                if m not in reasons:
                    reasons.append(m)
            if crop_ai_score is not None:
                alpha_pb = THRESHOLDS_V25["ai_poster_alpha"] if base.poster else THRESHOLDS_V25["ai_backdrop_alpha"]
                src_pb_as = float(ai_score) if ai_score is not None else 6.5
                src_v13_fused = src_pb_as + alpha_pb * max(-6.0, min(6.0, float(base.v25_local_score)))
                show_max_af = float(show_max_ai_fused) if show_max_ai_fused is not None else src_v13_fused
                _af, score, _at, veto_msg = score_crop04_ai_v25(
                    s15=float(crop_ai_score),
                    k15=str(crop_ai_kind or "").strip().lower(),
                    n15=str(crop_ai_note or ""),
                    src_v13_fused=src_v13_fused,
                    show_max_v13_fused=show_max_af,
                    src_pb_as=src_pb_as,
                    src_pb_kind=str(source_ai_kind or ai_kind or "").strip().lower(),
                    poster_pb_kind=str(poster_ai_kind or "").strip().lower(),
                    local_c4_raw=raw_c4_ls,
                    is_poster=base.poster,
                    production_year=base.production_year,
                    meta=meta,
                    fit=fit,
                )
                if veto_msg and veto_msg not in reasons:
                    reasons.append(veto_msg)
            else:
                score = plugin_c4_ls
                if ai_unverified_penalty > 0.0:
                    score -= min(0.65, float(ai_unverified_penalty))
            if base.code_screen:
                score -= 1.50
            if base.garish_flat_bg_frac > 0.18:
                score -= 0.95
            if is_thumb and not base.poster:
                score -= 0.60
            return dc_replace(
                base,
                score=float(score),
                reasons=reasons,
                ai_score=ai_score,
                ai_note=ai_note,
                ai_kind=str(ai_kind or ""),
                crop_ai_score=crop_ai_score,
                crop_ai_note=crop_ai_note,
                crop_ai_kind=str(crop_ai_kind or ""),
            )

    # ---- 分支 B：16 窥视（v21/v24 100%-精准暗黑恐怖本地 + v9 AI 融合，含《怪物》非恐怖横图拦截） ----
    if s_idx == 16:
        fit = crop_fit_override or base.eye_v25_fit
        if fit is not None:
            raw_c16_ls, plugin_c16_ls, _lt16, l16_reasons = score_crop16_local_v25(
                meta, fit, genres_list, base.production_year, base.poster
            )
            for m in l16_reasons:
                if m not in reasons:
                    reasons.append(m)
            if crop_ai_score is not None:
                score, _at16, veto16 = score_crop16_ai_v25(
                    ai_score=float(crop_ai_score),
                    ai_note=str(crop_ai_note or ""),
                    local_c16_raw=raw_c16_ls,
                    is_poster=base.poster,
                    source_pb_kind=str(source_ai_kind or ai_kind or "").strip().lower(),
                    genres=genres_list,
                    production_year=base.production_year,
                    fit=fit,
                )
                if veto16 and veto16 not in reasons:
                    reasons.append(veto16)
            else:
                score = plugin_c16_ls
                if ai_unverified_penalty > 0.0:
                    score -= min(0.65, float(ai_unverified_penalty))
            if base.code_screen:
                score -= 1.50
            if is_thumb and not base.poster:
                score -= 0.70
            return dc_replace(
                base,
                score=float(score),
                reasons=reasons,
                ai_score=ai_score,
                ai_note=ai_note,
                ai_kind=str(ai_kind or ""),
                crop_ai_score=crop_ai_score,
                crop_ai_note=crop_ai_note,
                crop_ai_kind=str(crop_ai_kind or ""),
            )

    # ---- 分支 C：其余 14 款竖图/横图风格（v23 本地原型分 + v13 年份感知 AI 融合 + 风格专属协同） ----
    style_bonus = 0.0
    if s_idx is not None:
        if base.letterbox >= 0.14:
            style_bonus -= 0.35
        else:
            scorer = _SYNERGY_BY_STYLE.get(s_idx)
            if scorer is not None:
                bonus, extra = scorer(base)
                style_bonus += float(bonus)
                for msg in extra:
                    if msg not in reasons:
                        reasons.append(msg)

    if is_thumb and not base.poster:
        if s_idx is None:
            style_bonus -= 0.48
            msg = "带字缩略图不宜作背景底纹"
        elif s_idx in _CLEAN_BACKDROP_STYLES:
            style_bonus -= 0.65
            msg = "带字缩略图优先让位无字剧照"
        else:
            style_bonus -= 0.38
            msg = "含文字缩略图次选"
        if msg not in reasons:
            reasons.append(msg)
    elif (not base.poster) and backdrop_rank is not None:
        if backdrop_rank == 0:
            style_bonus += 0.28
        elif backdrop_rank >= 2:
            style_bonus -= 0.14

    if ai_score is not None:
        s_ai = float(ai_score)
        k_ai = str(ai_kind or "").strip().lower()
        alpha = THRESHOLDS_V25["ai_poster_alpha"] if base.poster else THRESHOLDS_V25["ai_backdrop_alpha"]
        ok_thr = THRESHOLDS_V25["ai_poster_ok"] if base.poster else THRESHOLDS_V25["ai_backdrop_ok"]
        great_thr = THRESHOLDS_V25["ai_poster_great"] if base.poster else THRESHOLDS_V25["ai_backdrop_great"]
        ai_fused = s_ai + alpha * max(-6.0, min(6.0, float(base.v25_local_score)))

        if k_ai in AI_PB_VETO_KINDS:
            score = min(-1.85, (ai_fused - ok_thr) * 0.45 - 1.80)
            tag_cn = {"still": "随手截图感拦截", "vintage": "老旧画风拦截", "empty": "无主体拦截"}[k_ai]
            ai_msg = f"{tag_cn}：{ai_note}" if ai_note else tag_cn
            if ai_msg not in reasons:
                reasons.append(ai_msg)
        elif (ai_fused >= great_thr or (k_ai == "elite" and s_ai >= 8.5)) and s_ai >= 7.8 and base.v25_local_score >= -0.5:
            score = 3.25 + (ai_fused - great_thr) * 0.70 + max(-0.75, min(0.55, style_bonus * 0.45))
        elif ai_fused >= ok_thr and s_ai >= 5.5:
            score = 0.50 + (ai_fused - ok_thr) * 0.85 + max(-0.75, min(0.55, style_bonus * 0.45))
        else:
            score = min(-0.95, (ai_fused - ok_thr) * 0.70 - 0.55) + min(0.0, style_bonus * 0.40)
            if s_ai <= 4.8:
                note_txt = f"：{ai_note}" if ai_note else ""
                ai_msg = f"AI审美淘汰({s_ai:.1f}/10{note_txt})"
                if ai_msg not in reasons:
                    reasons.append(ai_msg)
    else:
        score = float(base.base_score) + max(-1.20, min(0.85, style_bonus * 0.60))
        if ai_unverified_penalty > 0.0:
            score -= min(0.55, float(ai_unverified_penalty))

    return dc_replace(
        base,
        score=float(score),
        reasons=reasons,
        ai_score=ai_score,
        ai_note=ai_note,
        ai_kind=str(ai_kind or ""),
        crop_ai_score=crop_ai_score,
        crop_ai_note=crop_ai_note,
        crop_ai_kind=str(crop_ai_kind or ""),
    )


def attach_crop_fits(base: Assessment, image: Image.Image, key=None) -> Assessment:
    """
    为 01 序幕 / 04 预告 / 05 环幕 / 16 窥视 一次性叠加 v25 高精度人脸过滤 + 片名热图 + 真形状多窗裁图！
    """
    from app.plugins.mediacovergenerator.style.v25_scorer import (
        compute_title_map_v25,
        detect_faces_raw_v25,
        extract_heads_v25,
        filter_faces_v25,
        is_anime_genres_v25,
        solve_crop04_v25,
        solve_crop16_v25,
    )

    rgb_full = image.convert("RGB")
    small = _prepare(rgb_full)
    h2s = float((base.v25_meta or {}).get("hard_to_soft", 0.15))
    anime_hint = is_anime_genres_v25(list(base.genres)) or (h2s >= 0.155)
    raw_faces = detect_faces_raw_v25(small, key, is_anime_hint=anime_hint)
    clean_faces = filter_faces_v25(raw_faces, small, base.poster, hard_to_soft=h2s)
    heads = extract_heads_v25(clean_faces, small)
    tmap = compute_title_map_v25(small, heads, base.poster)

    slit_fit = find_best_rect_crop(
        small, key=key, target_aspect=GALLERY_ACTIVE_ASPECT,
        safe_x=0.06, safe_top=0.03, scrim_y=0.60, allow_zoom=True, faces=clean_faces,
    )
    surround_fit = find_best_rect_crop(
        small, key=key, target_aspect=SURROUND_CARD_ASPECT,
        safe_x=0.07, safe_top=0.04, scrim_y=0.58, allow_zoom=True, faces=clean_faces,
    )
    fits04 = solve_crop04_v25(small, heads, tmap)
    fit16 = solve_crop16_v25(small, heads, tmap)

    slant_v25_fit = fits04[0]
    slant_alt_v25_fits = tuple(fits04[1:]) if len(fits04) > 1 else ()
    slant_fit = _fit_dict_to_crop_placement(slant_v25_fit)
    eye_fit = _fit_dict_to_eye_placement(fit16)

    largest = base.largest_face
    face_cx = base.face_cx
    face_cy = base.face_cy
    face_count = max(base.face_count, len(heads))
    if clean_faces and not base.poster:
        primary = max(clean_faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
        largest = float(primary[3] - primary[1])
        face_cx = float((primary[0] + primary[2]) * 0.5)
        face_cy = float((primary[1] + primary[3]) * 0.5)

    return dc_replace(
        base,
        largest_face=largest,
        face_cx=face_cx,
        face_cy=face_cy,
        face_count=face_count,
        slit_fit=slit_fit,
        slant_fit=slant_fit,
        surround_fit=surround_fit,
        eye_fit=eye_fit,
        slant_v25_fit=slant_v25_fit,
        slant_alt_v25_fits=slant_alt_v25_fits,
        eye_v25_fit=fit16,
    )


# 向后兼容别名
attach_eye_fit = attach_crop_fits


def assess_base(
    image,
    key=None,
    requested=None,
    native=None,
    *,
    production_year: Optional[int] = None,
    genres: Optional[List[str]] = None,
) -> Assessment:
    """
    提取与封面风格无关的基础画质指标、v14 实证「色调高级 + 大片感」美学特征与 8×8 视觉结构指纹。
    同一候选图只需运行一次，即可在全部风格之间毫秒级复用。
    """
    small = _prepare(image)
    rgb = np.asarray(small, dtype=np.float32)
    h, w = rgb.shape[:2]
    luma = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
    brightness = float(luma.mean())
    p05, luma_p50, highlights, p95 = [float(v) for v in np.percentile(luma, (5, 50, 90, 95))]
    dynamic_range = p95 - p05
    blown_white = float((luma >= 246.0).mean())

    hsv_small = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
    hue_map = hsv_small[..., 0]
    sat_map = hsv_small[..., 1]
    saturation_mean = float(sat_map.mean())
    sat_p80 = float(np.percentile(sat_map, 80))

    # v8 亮眼大片 vs 普通日常照核心 DNA：
    # 1) drab_murky_frac：暗沉灰褐/泥绿灌木阴影占比（特意避开温暖高饱和电影琥珀/蓝调暗场）
    drab_murky_frac = float(((luma < 84.0) & ((sat_map < 0.36) | ((hue_map >= 0.13) & (hue_map <= 0.42)))).mean())
    # 2) vivid_pop_frac：通透明亮且具色彩活度的吸睛像素占比
    vivid_pop_frac = float(((sat_map >= 0.32) & (luma >= 70.0) & (luma <= 228.0)).mean())
    # 3) color_harmony：高雅电影双色对比调色检测（如暖金+冷青、落日橙+钢蓝等 >=90° 互补色双峰）
    color_harmony = 0.0
    lit_color_mask = (sat_map >= 0.26) & (luma >= 65.0) & (luma <= 232.0)
    if float(lit_color_mask.mean()) >= 0.12:
        hb12 = np.floor(hue_map[lit_color_mask] * 12.0).astype(np.int32) % 12
        hh12 = np.bincount(hb12, minlength=12).astype(np.float32)
        hh12 /= max(1.0, float(hh12.sum()))
        top1_h = int(np.argmax(hh12))
        best2_h = 0.0
        for j in range(12):
            dist_h = min(abs(j - top1_h), 12 - abs(j - top1_h))
            if dist_h >= 3 and float(hh12[j]) > best2_h:
                best2_h = float(hh12[j])
        if float(hh12[top1_h]) >= 0.14 and best2_h >= 0.10:
            color_harmony = min(1.0, (float(hh12[top1_h]) + best2_h) * 1.4)

    gray = small.convert("L")
    visual_sig = _visual_signature(gray)
    laplace = np.asarray(
        gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    sharpness = float(laplace.var())
    abs_lap = np.abs(laplace)
    global_energy = max(1.0, float(abs_lap.mean()))

    # 内部 4×4 区块锐度与高频密度统计：杜绝仅靠水印/边框伪高清，并精准捕获半屏暗影+半屏密集代码终端屏！
    iy0, iy1 = int(h * 0.12), max(int(h * 0.12) + 8, int(h * 0.88))
    ix0, ix1 = int(w * 0.12), max(int(w * 0.12) + 8, int(w * 0.88))
    inner_lap = laplace[iy0:iy1, ix0:ix1]
    inner_abs = abs_lap[iy0:iy1, ix0:ix1]
    bh_4 = max(2, inner_lap.shape[0] // 4)
    bw_4 = max(2, inner_lap.shape[1] // 4)
    block_vars = []
    block_hfs = []
    for r in range(4):
        for c in range(4):
            blk = inner_lap[r * bh_4:(r + 1) * bh_4, c * bw_4:(c + 1) * bw_4]
            if blk.size > 0:
                block_vars.append(float(blk.var()))
                block_hfs.append(float((inner_abs[r * bh_4:(r + 1) * bh_4, c * bw_4:(c + 1) * bw_4] > 32.0).mean()))
    interior_sharpness_med = float(np.median(block_vars)) if block_vars else sharpness
    code_text_blocks = sum(1 for bv, bhf in zip(block_vars, block_hfs) if bv > 1400.0 and bhf > 0.28)

    # 384px 真人/动漫分流人脸初筛：frontal(45×45) 仅需 ~120ms 且能检出海报中等/偏小人像，彻底杜绝 256px 下真人海报误报「无明确人物主体」
    from app.plugins.mediacovergenerator.style.v25_scorer import (
        extract_v25_base_features,
        is_anime_genres_v25,
        score_backdrop_v25,
        score_poster_v25,
    )

    anime_genre_hint = is_anime_genres_v25(genres)
    largest = 0.0
    face_cx: Optional[float] = None
    face_cy: Optional[float] = None
    faces = []
    thumb = small
    try:
        base_face_dim = 320.0 if anime_genre_hint else 384.0
        scale_det = min(1.0, base_face_dim / float(max(small.width, small.height, 1)))
        thumb_w = max(1, int(round(small.width * scale_det)))
        thumb_h = max(1, int(round(small.height * scale_det)))
        thumb = small.resize((thumb_w, thumb_h), Image.Resampling.BILINEAR) if scale_det < 0.999 else small
        faces = detect_faces(
            thumb,
            key,
            strong_only=True,
            skip_anime=(not anime_genre_hint),
            skip_rotated=True,
        )
    except Exception:
        faces = []

    source_face_edge_clip = False
    face_count = len(faces)
    if faces:
        primary = max(faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
        largest = float(primary[3] - primary[1])
        face_cx = float((primary[0] + primary[2]) * 0.5)
        face_cy = float((primary[1] + primary[3]) * 0.5)
        for fx0, fy0, fx1, fy1, _fk in faces:
            fh_f = fy1 - fy0
            if fh_f >= 0.09:
                # 若原图本身已经把人物额头/侧脸切在画面最边缘，标记瑕疵
                if (fy0 - fh_f * 0.22) < 0.01 or fx0 < 0.015 or fx1 > 0.985:
                    source_face_edge_clip = True
                    break

    aspect = image.width / float(max(1, image.height))
    poster = aspect < POSTER_ASPECT

    # 核心区域与浅景深特征
    y0c, y1c = int(h * 0.16), max(int(h * 0.16) + 1, int(h * 0.76))
    x0c, x1c = int(w * 0.20), max(int(w * 0.20) + 1, int(w * 0.80))
    center_luma = luma[y0c:y1c, x0c:x1c]
    center_brightness = float(center_luma.mean())
    center_lap = laplace[y0c:y1c, x0c:x1c]
    center_sharp = float(center_lap.var())
    center_energy = float(abs_lap[y0c:y1c, x0c:x1c].mean())

    mask_outer = np.ones((h, w), dtype=bool)
    mask_outer[y0c:y1c, x0c:x1c] = False
    outer_energy = float(abs_lap[mask_outer].mean()) if mask_outer.any() else center_energy
    outer_sharp = float(laplace[mask_outer].var()) if mask_outer.any() else center_sharp
    outer_clutter = float((abs_lap[mask_outer] > 24.0).mean()) if mask_outer.any() else 0.0
    center_focus = center_energy / max(1.0, outer_energy)
    bokeh_ratio = center_sharp / max(12.0, outer_sharp)

    # 本地电影光影聚光感 vs 日常杂乱绿植/平光评估（无需 AI 即可精准过滤普通日常照！）
    cw_c, ch_c = max(2, int(w * 0.18)), max(2, int(h * 0.18))
    corners_luma = float(np.mean([
        luma[:ch_c, :cw_c].mean(),
        luma[:ch_c, w - cw_c:].mean(),
        luma[h - ch_c:, :cw_c].mean(),
        luma[h - ch_c:, w - cw_c:].mean(),
    ]))
    vignette_lift = center_brightness - corners_luma
    casual_foliage_frac = float(
        ((hue_map >= 0.16) & (hue_map <= 0.44) & (sat_map >= 0.22) & (luma >= 40.0) & (luma <= 215.0) & (abs_lap >= 14.0)).mean()
    )

    # 顶/底/右 空间色彩与大色块横幅检测
    top_h = max(2, int(h * 0.24))
    bot_y = min(h - 2, int(h * 0.76))
    top_colorfulness = _region_colorfulness(rgb[:top_h, :])
    top_brightness = float(luma[:top_h, :].mean())
    bottom_colorfulness = _region_colorfulness(rgb[bot_y:, :])
    bottom_brightness = float(luma[bot_y:, :].mean())

    bot_slab = luma[min(h - 2, int(h * 0.65)):, :]
    top_slab = luma[:max(2, int(h * 0.28)), :]
    bot_slab_black_frac = float((bot_slab <= 22.0).mean()) if bot_slab.size else 0.0
    bot_slab_white_frac = float((bot_slab >= 220.0).mean()) if bot_slab.size else 0.0
    top_slab_white_frac = float((top_slab >= 220.0).mean()) if top_slab.size else 0.0

    right_x = min(w - 2, int(w * 0.70))
    right_edge_energy = float(abs_lap[:, right_x:].mean()) / global_energy
    right_edge_color = _region_colorfulness(rgb[:, right_x:])

    # 四周 6% 宽边框 + 3.5% 紧贴外框白边/黑框 + 棚拍白底检测
    def _border_mask(frac: float) -> np.ndarray:
        bwp = max(2, int(round(w * frac)))
        bhp = max(2, int(round(h * frac)))
        bm = np.zeros((h, w), dtype=bool)
        bm[:bhp, :] = True
        bm[max(0, h - bhp):, :] = True
        bm[:, :bwp] = True
        bm[:, max(0, w - bwp):] = True
        return bm

    bm6 = _border_mask(0.06)
    bm35 = _border_mask(0.035)
    bl6 = luma[bm6]
    bl35 = luma[bm35]
    border_whiteness = float((bl6 >= 232.0).mean()) if bl6.size else 0.0
    border_blackness = float((bl6 <= 18.0).mean()) if bl6.size else 0.0
    edge_whiteness = float((bl35 >= 232.0).mean()) if bl35.size else 0.0
    edge_blackness = float((bl35 <= 18.0).mean()) if bl35.size else 0.0

    # 纯白/浅灰棚拍底色占比 & 精准纯色蓝幕/绿幕平墙检测（仅当单一窄色相且亮度均匀 std<26.5 才判蓝幕，绝不误伤自然公园绿树！）
    studio_white_frac = float(((luma >= 214.0) & (sat_map < 0.16) & (abs_lap < 14.0)).mean())
    bright_border_frac = float(((luma[bm6] >= 212.0) & (sat_map[bm6] < 0.18)).mean()) if bl6.size else 0.0
    sf_mask = (sat_map >= 0.56) & (abs_lap < 11.5) & (luma >= 26.0) & (luma <= 218.0)
    garish_flat_bg_frac = 0.0
    if float(sf_mask.mean()) >= 0.14:
        sf_hues = hsv_small[..., 0][sf_mask]
        sf_luma = luma[sf_mask]
        h_bins = np.floor(sf_hues * 18.0).astype(np.int32) % 18
        h_counts = np.bincount(h_bins, minlength=18)
        h_merged = h_counts + np.roll(h_counts, 1) + np.roll(h_counts, -1)
        peak_bin = int(np.argmax(h_merged))
        in_peak = np.abs((h_bins - peak_bin + 9) % 18 - 9) <= 1
        peak_frac = float(in_peak.sum()) / float(max(1, h * w))
        if peak_frac >= 0.16:
            peak_luma_std = float(sf_luma[in_peak].std()) if in_peak.any() else 99.0
            if peak_luma_std < 26.5:
                garish_flat_bg_frac = peak_frac

    # 对焦主体清晰度（兼容 f/1.4 浅景深散景大片）与主角脸部锐度
    focal_sharpness = max(float(np.percentile(block_vars, 85)) if block_vars else sharpness, center_sharp)
    face_sharpness = 0.0
    if faces:
        pf = max(faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
        f_lap = _slice_box(laplace, pf[0], pf[1], pf[2], pf[3])
        if f_lap.size >= 16:
            face_sharpness = float(f_lap.var())
            focal_sharpness = max(focal_sharpness, face_sharpness)

    # 底部 34% 大字 Logo / 画中画拼贴杂乱度 & 极暗像素占比
    bot34_y = min(h - 2, int(h * 0.66))
    bot34_abs = abs_lap[bot34_y:, :]
    top55_abs = abs_lap[:max(2, int(h * 0.55)), :]
    bot34_hf = float((bot34_abs > 38.0).mean()) if bot34_abs.size else 0.0
    top55_hf = float((top55_abs > 38.0).mean()) if top55_abs.size else 0.01
    overlay_text_score = bot34_hf * (1.28 if (bot34_hf > top55_hf * 1.15 or bokeh_ratio < 0.96) else 0.72)
    dark_frac = float((luma < 30.0).mean())

    # 多格拼接分缝检测
    split_seam = _detect_split_seam(rgb, luma)

    # 上半部聚焦度 & 中央竖带聚焦度
    mid_y = max(2, int(h * 0.58))
    upper_e = float(abs_lap[:mid_y, :].mean())
    lower_e = float(abs_lap[mid_y:, :].mean()) if mid_y < h else upper_e
    upper_focus = upper_e / max(1.0, lower_e)

    col_x0, col_x1 = int(w * 0.28), max(int(w * 0.28) + 1, int(w * 0.72))
    col_in_e = float(abs_lap[:, col_x0:col_x1].mean())
    col_out_w = w - (col_x1 - col_x0)
    col_out_e = float((abs_lap[:, :col_x0].sum() + abs_lap[:, col_x1:].sum()) / max(1, h * col_out_w)) if col_out_w > 0 else col_in_e
    center_col_focus = col_in_e / max(1.0, col_out_e)

    # 11 月洞：精确 ARCH=0.44 半圆拱顶圆弧切角拥挤度 + 人物削头检测
    arch_rows, arch_cols, arch_cut_m, arch_in_m, arch_ig_cut = _get_arch_masks()
    lap_arch = np.asarray(
        Image.fromarray(np.clip(abs_lap, 0, 255).astype(np.uint8), mode="L").resize(
            (arch_cols, arch_rows), Image.Resampling.BILINEAR
        ),
        dtype=np.float32,
    )
    arch_cut_e = float((lap_arch * arch_cut_m).sum() / max(1.0, arch_cut_m.sum()))
    arch_mid_mask = arch_in_m.copy()
    arch_mid_mask[int(arch_rows * 0.72):, :] = 0.0
    arch_mid_e = float((lap_arch * arch_mid_mask).sum() / max(1.0, arch_mid_mask.sum()))
    arch_corner_busy = arch_cut_e / max(1.0, arch_mid_e)

    heads = _build_head_boxes(faces)
    arch_face_cut = 0.0
    if heads:
        main_h = heads[0]
        arch_face_cut = _box_integral_mean(arch_ig_cut, arch_rows, arch_cols, main_h[0], main_h[1], main_h[2], main_h[3])

    # 02 巨幕 / 13 焦距：对齐 16:9 实际裁切框的对焦框、右上 EVF 参数区与左下/右下杂乱度
    profiles = _framing_profiles(small, aspect)
    wx0, wy0, wx1, wy1, wide_face_cx, wide_face_cy = _simulate_wide169_window(profiles, heads, aspect)
    w_span_x = wx1 - wx0
    w_span_y = wy1 - wy0
    ret_lap = _slice_box(laplace, wx0 + w_span_x * 0.33, wy0 + w_span_y * 0.35, wx0 + w_span_x * 0.67, wy0 + w_span_y * 0.61)
    ret_luma = _slice_box(luma, wx0 + w_span_x * 0.33, wy0 + w_span_y * 0.35, wx0 + w_span_x * 0.67, wy0 + w_span_y * 0.61)
    reticle_sharpness = float(ret_lap.var()) if ret_lap.size else sharpness
    reticle_brightness = float(ret_luma.mean()) if ret_luma.size else brightness
    reticle_contrast = float(ret_luma.std()) if ret_luma.size else float(luma.std())

    bl_abs = _slice_box(abs_lap, wx0, wy0 + w_span_y * 0.56, wx0 + w_span_x * 0.46, wy1)
    br_abs = _slice_box(abs_lap, wx0 + w_span_x * 0.72, wy0 + w_span_y * 0.64, wx1, wy1)
    bottom_left_clutter = float(bl_abs.mean()) / global_energy if bl_abs.size else 1.0
    bottom_right_clutter = float(br_abs.mean()) / global_energy if br_abs.size else 1.0
    hud_tr = _slice_box(luma, wx0 + w_span_x * 0.62, wy0, wx0 + w_span_x * 0.98, wy0 + w_span_y * 0.22)
    hud_top_right_luma = float(hud_tr.mean()) if hud_tr.size else brightness

    # 03 404 中央及左右「4」透图区
    sx0_4, sx1_4 = int(w * 0.18), max(int(w * 0.18) + 2, int(w * 0.82))
    sy0_4, sy1_4 = int(h * 0.18), max(int(h * 0.18) + 2, int(h * 0.68))
    stroke_404_luma = float(luma[sy0_4:sy1_4, sx0_4:sx1_4].mean())
    stroke_404_sat = float(sat_map[sy0_4:sy1_4, sx0_4:sx1_4].mean())
    stroke_404_energy = float(abs_lap[sy0_4:sy1_4, sx0_4:sx1_4].mean()) / global_energy
    s4_left = _slice_box(luma, 0.16, 0.18, 0.40, 0.68)
    s4_right = _slice_box(luma, 0.60, 0.18, 0.84, 0.68)
    stroke_404_left_luma = float(s4_left.mean()) if s4_left.size else stroke_404_luma
    stroke_404_right_luma = float(s4_right.mean()) if s4_right.size else stroke_404_luma

    text_density = float(((abs_lap > 36.0) & (sat_map < 0.22)).mean())
    dense_hf_frac = float((abs_lap > 34.0).mean())
    # 有效色相多样性（exp 熵）：真实绿屏/黑白代码终端仅 1~2 种色相（<3.4），而自然绿树/多色动漫均 >6.0
    sat_hues = hsv_small[..., 0][sat_map > 0.20]
    if sat_hues.size > 100:
        hb16 = np.floor(sat_hues * 16.0).astype(np.int32) % 16
        hh = np.bincount(hb16, minlength=16).astype(np.float32)
        hh /= max(1.0, float(hh.sum()))
        nz = hh[hh > 0.0]
        hue_diversity = float(np.exp(-float((nz * np.log(nz)).sum())))
    else:
        hue_diversity = 1.0

    colorfulness = _region_colorfulness(rgb)
    hue = _dominant_hue(small)
    contrast = float(luma.std())
    letterbox = 0.0 if poster else _detect_letterbox(luma)

    # ---------- v14 实证「色调高级 + 大片感」视觉 DNA ----------
    val_map = hsv_small[..., 2]
    refined_tone_frac = float(((sat_map <= 0.52) & (luma >= 45.0) & (luma <= 238.0)).mean())
    extreme_sat_frac = float(((sat_map > 0.82) & (val_map > 0.40)).mean())
    neon_oversat_frac = float(((sat_map > 0.70) & (val_map > 0.45)).mean())
    tacky_warm_frac = float((((hue_map <= 0.17) | (hue_map >= 0.95)) & (sat_map > 0.65) & (val_map > 0.48)).mean())
    very_dark_frac = float((luma < 18.0).mean())
    bright_frac = float((luma > 200.0).mean())
    smooth_bg_frac = float((abs_lap < 6.0).mean())
    extreme_edge_frac = float((abs_lap > 60.0).mean())

    # 单/双色调色统一性（高级电影调色色相高度集中，非五颜六色彩虹杂乱）
    colored_pix = (sat_map > 0.22) & (val_map > 0.18)
    if int(colored_pix.sum()) > 80:
        hb18 = np.floor(hue_map[colored_pix] * 18.0).astype(np.int32) % 18
        hh18 = np.bincount(hb18, minlength=18).astype(np.float32)
        hh18 /= max(1.0, float(hh18.sum()))
        sm18 = hh18 + np.roll(hh18, 1) + np.roll(hh18, -1)
        top1_i = int(np.argmax(sm18))
        top1_share = float(sm18[top1_i])
        best_pair = top1_share
        for j in range(18):
            if min(abs(j - top1_i), 18 - abs(j - top1_i)) >= 3:
                best_pair = max(best_pair, top1_share + float(sm18[j]))
        palette_cohesion = min(1.0, best_pair)
    else:
        top1_share = 1.0
        palette_cohesion = 1.0

    # 局部梯度与 4×4 空间呼吸感/拥挤度
    gx_v = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
    gy_v = np.abs(np.diff(luma, axis=0, prepend=luma[:1, :]))
    grad_v = gx_v + gy_v
    grad_mean = float(grad_v.mean())
    grad_p90 = float(np.percentile(grad_v, 90))
    gbh, gbw = max(2, h // 4), max(2, w // 4)
    busy_blks = 0
    for r_i in range(4):
        for c_i in range(4):
            if float(grad_v[r_i * gbh : (r_i + 1) * gbh, c_i * gbw : (c_i + 1) * gbw].mean()) > 28.0:
                busy_blks += 1
    clutter_ratio = busy_blks / 16.0

    # 题材氛围标记（供 16 窥视暗黑恐怖偏好使用）
    genres_norm = [str(g).strip().lower() for g in (genres or []) if str(g).strip()]
    dark_genre_match = any(kw in g for g in genres_norm for kw in _DARK_MOOD_GENRES)
    light_genre_clash = (not dark_genre_match) and any(kw in g for g in genres_norm for kw in _BRIGHT_CLASH_GENRES)

    # 精准识别代码终端/纯文字屏（仅横图）
    code_screen = (
        (not poster)
        and (face_count == 0)
        and (
            (code_text_blocks >= 5 and hue_diversity < 3.4)
            or (
                dense_hf_frac > 0.36
                and interior_sharpness_med > 1600.0
                and (hue_diversity < 3.4 or dense_hf_frac > 0.50)
            )
        )
    )

    # ---------- v25 非线性原型感知本地美学打分（冻结权重，替换旧 v14 规则分） ----------
    faces_raw_v25 = list(faces)
    v25_fv = extract_v25_base_features(
        small,
        is_poster=poster,
        native=native,
        production_year=production_year,
        genres=genres,
        faces_raw=faces_raw_v25,
        overlay_text_score=overlay_text_score,
    )
    # 混合库（如「电影」）中偶有未带动画标签的插画/动画海报：仅当 frontal 未检出且边缘硬线占比像手绘动漫时补检一次 anime
    if poster and (not faces_raw_v25) and (not anime_genre_hint) and float(v25_fv.get("hard_to_soft", 0.0)) >= 0.165:
        try:
            anime_extra = detect_faces(
                thumb,
                f"anfb:{key or ''}",
                strong_only=True,
                skip_anime=False,
                skip_rotated=True,
            )
            if anime_extra:
                faces_raw_v25 = list(anime_extra)
                v25_fv = extract_v25_base_features(
                    small,
                    is_poster=poster,
                    native=native,
                    production_year=production_year,
                    genres=genres,
                    faces_raw=faces_raw_v25,
                    overlay_text_score=overlay_text_score,
                )
        except Exception:
            pass
    if poster:
        v25_raw, score, v25_tier, reasons = score_poster_v25(v25_fv)
    else:
        v25_raw, score, v25_tier, reasons = score_backdrop_v25(v25_fv)

    # 物理硬瑕疵护栏（黑边 / 代码屏 / 蓝绿幕 / 拼接分缝 / 超低清）
    long_side = _resolution(image, requested, native)
    if long_side:
        bad_res, meh_res = LOW_RESOLUTION[0 if poster else 1]
        if long_side < bad_res:
            score -= 0.90
            reasons.append(f"分辨率偏低（{int(long_side)}px）")
        elif long_side < meh_res:
            score -= 0.25 * (meh_res - long_side) / float(meh_res - bad_res)
    if letterbox >= 0.14:
        score -= 1.15
        reasons.append("带黑边")
    if split_seam:
        score -= 0.65
        reasons.append("多图硬拼分缝")
    if (not poster) and garish_flat_bg_frac > 0.16:
        score -= 1.45
        reasons.append("纯色蓝幕/棚拍背景欠佳")
    if code_screen:
        score -= 2.35
        reasons.append("疑似密集代码或纯文字屏")

    v25_meta = {
        k: round(float(v25_fv[k]), 5)
        for k in (
            "yr_old_pen", "yr_ancient", "bright_studio_keyart", "dark_blurry_ss",
            "hard_to_soft", "heavy_muddy_frac", "sat_mean", "pastel_airy_frac",
            "pure_white_frac", "hue_ent", "cf", "harsh_edge_frac", "busy_blocks",
            "bri", "p50", "sharp",
        )
        if k in v25_fv
    }

    base_score = float(score)
    return Assessment(
        score=base_score,
        reasons=reasons,
        brightness=brightness,
        sharpness=sharpness,
        largest_face=largest,
        colorfulness=colorfulness,
        poster=poster,
        hue=hue,
        contrast=contrast,
        highlights=highlights,
        aspect=aspect,
        center_focus=center_focus,
        center_brightness=center_brightness,
        face_cx=face_cx,
        face_cy=face_cy,
        bokeh_ratio=bokeh_ratio,
        bottom_left_clutter=bottom_left_clutter,
        letterbox=letterbox,
        base_score=base_score,
        eye_fit=None,
        dynamic_range=dynamic_range,
        saturation_mean=saturation_mean,
        top_colorfulness=top_colorfulness,
        top_brightness=top_brightness,
        bottom_colorfulness=bottom_colorfulness,
        bottom_brightness=bottom_brightness,
        right_edge_energy=right_edge_energy,
        right_edge_color=right_edge_color,
        border_whiteness=border_whiteness,
        border_blackness=border_blackness,
        upper_focus=upper_focus,
        center_col_focus=center_col_focus,
        arch_corner_busy=arch_corner_busy,
        reticle_sharpness=reticle_sharpness,
        reticle_brightness=reticle_brightness,
        reticle_contrast=reticle_contrast,
        bottom_right_clutter=bottom_right_clutter,
        stroke_404_luma=stroke_404_luma,
        stroke_404_sat=stroke_404_sat,
        stroke_404_energy=stroke_404_energy,
        text_density=text_density,
        visual_sig=visual_sig,
        sat_p80=sat_p80,
        edge_whiteness=edge_whiteness,
        edge_blackness=edge_blackness,
        wide_face_cx=wide_face_cx,
        wide_face_cy=wide_face_cy,
        arch_face_cut=arch_face_cut,
        studio_white_frac=studio_white_frac,
        bright_border_frac=bright_border_frac,
        bot_slab_black_frac=bot_slab_black_frac,
        bot_slab_white_frac=bot_slab_white_frac,
        top_slab_white_frac=top_slab_white_frac,
        split_seam=split_seam,
        source_face_edge_clip=source_face_edge_clip,
        face_count=face_count,
        interior_sharpness_med=interior_sharpness_med,
        stroke_404_left_luma=stroke_404_left_luma,
        stroke_404_right_luma=stroke_404_right_luma,
        hud_top_right_luma=hud_top_right_luma,
        garish_flat_bg_frac=garish_flat_bg_frac,
        focal_sharpness=focal_sharpness,
        face_sharpness=face_sharpness,
        dark_frac=dark_frac,
        overlay_text_score=overlay_text_score,
        code_screen=code_screen,
        luma_p50=luma_p50,
        drab_murky_frac=drab_murky_frac,
        vivid_pop_frac=vivid_pop_frac,
        color_harmony=color_harmony,
        refined_tone_frac=refined_tone_frac,
        extreme_sat_frac=extreme_sat_frac,
        neon_oversat_frac=neon_oversat_frac,
        tacky_warm_frac=tacky_warm_frac,
        top1_share=top1_share,
        palette_cohesion=palette_cohesion,
        clutter_ratio=clutter_ratio,
        grad_p90=grad_p90,
        extreme_edge_frac=extreme_edge_frac,
        very_dark_frac=very_dark_frac,
        bright_frac=bright_frac,
        smooth_bg_frac=smooth_bg_frac,
        grad_mean=grad_mean,
        production_year=production_year,
        dark_genre_match=dark_genre_match,
        light_genre_clash=light_genre_clash,
        v25_local_score=v25_raw,
        v25_tier=v25_tier,
        v25_meta=v25_meta,
        genres=tuple(str(g) for g in (genres or []) if g),
    )


def assess(
    image,
    key=None,
    requested=None,
    native=None,
    style_index: Optional[int] = None,
    *,
    is_thumb: bool = False,
) -> Assessment:
    """给素材打分，越高越适合做封面（100% 向后兼容旧签名）。"""
    base = assess_base(image, key=key, requested=requested, native=native)
    if style_index in CROP_DETAIL_STYLES:
        base = attach_crop_fits(base, image, key=key)
    return score_for_style(base, style_index, is_thumb=is_thumb)


def _slot_bonus(a: Assessment, style_index: Optional[int], slot_pos: int) -> float:
    """针对特定风格的次级槽位（第 2、3… 张）施加构图特化加权。"""
    if style_index == 14 and slot_pos in (1, 2):
        return min(0.28, max(0.0, (a.right_edge_color - 16.0) / 82.0))
    if style_index == 6 and slot_pos in (1, 2):
        if a.top_brightness >= 48.0:
            return min(0.26, max(0.0, (a.top_colorfulness - 20.0) / 80.0))
    if style_index == 8 and slot_pos >= 1:
        if a.top_brightness >= 50.0:
            return min(0.20, max(0.0, (a.top_colorfulness - 22.0) / 90.0))
    if style_index == 1 and slot_pos >= 1 and a.slit_fit is not None:
        if (not a.slit_fit.head_clipped) and (not a.slit_fit.body_bleed) and a.slit_fit.crop_brightness >= 62.0:
            return 0.22
    if style_index == 5 and slot_pos >= 1 and a.surround_fit is not None:
        if (not a.surround_fit.head_clipped) and a.surround_fit.crop_brightness >= 78.0:
            return 0.22
    return 0.0


def rank(
    candidates,
    required,
    keep_order=False,
    minimum=None,
    style_index: Optional[int] = None,
    *,
    prior_lead_counts: Optional[Dict[str, int]] = None,
    prior_any_counts: Optional[Dict[str, int]] = None,
    recent_lead_pen: Optional[Dict[str, float]] = None,
    recent_any_pen: Optional[Dict[str, float]] = None,
    key_fn: Optional[Callable[[Any], Optional[str]]] = None,
):
    """
    多图闭环 MMR 排布 + 跨轮防审美疲劳轮换：
    - 单款内部兼顾色相闭环分离、8×8 视觉结构去重、亮度跨度与次槽位偏好；
    - 跨轮防重复（recent_lead_pen / recent_any_pen）严格仅在合格优质池 `good` 内调节优先级：
      * 只要库里存在新鲜优质图（未在上一轮封面使用），新鲜图自动胜出，避免前后两次封面撞图；
      * 极小库优质素材不足时，依然只在 `good` 内按“最久未用”轮换，绝不退选 `rest` 里的差图！
    """
    minimum = required if minimum is None else min(minimum, required)
    indexed = list(enumerate(candidates))
    good = [entry for entry in indexed if entry[1][1] is None or entry[1][1].score >= ACCEPT_SCORE]
    rest = [entry for entry in indexed if entry not in good]

    # v25 优质池护栏：优先保留达到 v25 合格线（score >= 0.20，即 great/ok 档）的精选图；
    # 仅在极小库合格图不足 minimum 时，再从 ACCEPT_SCORE 以上边界图里平滑补齐，绝不牺牲质量！
    v25_tier_ok = [
        entry for entry in good
        if entry[1][1] is None or entry[1][1].score >= 0.20
    ]
    if len(v25_tier_ok) >= minimum:
        ok_set = {entry[0] for entry in v25_tier_ok}
        demoted = [entry for entry in good if entry[0] not in ok_set]
        good = v25_tier_ok
        rest = demoted + rest

    def _entry_key(entry) -> Optional[str]:
        if key_fn is None:
            return None
        try:
            return key_fn(entry[1][0])
        except Exception:
            return None

    def _lead_penalty(entry) -> float:
        if not prior_lead_counts and not prior_any_counts and not recent_lead_pen and not recent_any_pen:
            return 0.0
        k = _entry_key(entry)
        if not k:
            return 0.0
        p_lead = int((prior_lead_counts or {}).get(k, 0))
        p_any = int((prior_any_counts or {}).get(k, 0))
        r_lead = float((recent_lead_pen or {}).get(k, 0.0))
        r_any = float((recent_any_pen or {}).get(k, 0.0))
        return min(1.05, 0.68 * p_lead) + min(0.28, 0.10 * p_any) + max(r_lead, r_any)

    def _slot_penalty(entry) -> float:
        if not prior_any_counts and not recent_any_pen:
            return 0.0
        k = _entry_key(entry)
        if not k:
            return 0.0
        p_any = int((prior_any_counts or {}).get(k, 0))
        r_any = float((recent_any_pen or {}).get(k, 0.0))
        return min(0.55, 0.20 * p_any) + r_any

    def _is_recent(entry) -> bool:
        if not recent_lead_pen and not recent_any_pen:
            return False
        k = _entry_key(entry)
        if not k:
            return False
        return float((recent_lead_pen or {}).get(k, 0.0)) >= 1.5 or float((recent_any_pen or {}).get(k, 0.0)) >= 1.5

    total_cands = max(8.0, float(len(candidates)))

    def _recency_bonus(entry) -> float:
        if not keep_order:
            return 0.0
        return 0.55 * max(0.0, 1.0 - (entry[0] / total_cands))

    def by_score(entry):
        assessment = entry[1][1]
        pen = _lead_penalty(entry) if len(good) == 0 else _slot_penalty(entry)
        return -((assessment.score if assessment else 0.0) + _recency_bonus(entry) - 0.85 * pen)

    fresh_good = [entry for entry in good if not _is_recent(entry)]
    ref_pool = fresh_good if fresh_good else good
    top_raw = max(
        ((entry[1][1].score if entry[1][1] else 0.0) + _recency_bonus(entry) for entry in ref_pool),
        default=0.0,
    )

    def by_lead_score(entry):
        assessment = entry[1][1]
        base = (assessment.score if assessment else 0.0) + _recency_bonus(entry)
        # 首槽位质量护栏（在新鲜优质池基准 top_raw 内调节，既防止新鲜次图反超新鲜神图，
        # 又保证新鲜好图稳稳优先于上一轮刚用过的重复图！）
        tier_guard = -1.0 if ((not _is_recent(entry)) and base < (top_raw - 1.35)) else 0.0
        return -(base + tier_guard - _lead_penalty(entry))

    if len(good) <= 1 or required <= 1:
        chosen = sorted(good, key=by_lead_score)[:required]
    else:
        pool = sorted(good, key=by_lead_score)
        chosen = [pool.pop(0)]
        if style_index in _HIGH_DIVERSITY_STYLES:
            div_w, dup_pen, adj_w, sim_pen = 0.66, 0.52, 0.24, 0.64
        elif style_index in _MEDIUM_DIVERSITY_STYLES:
            div_w, dup_pen, adj_w, sim_pen = 0.44, 0.30, 0.16, 0.50
        else:
            div_w, dup_pen, adj_w, sim_pen = 0.36, 0.24, 0.12, 0.40

        while pool and len(chosen) < required:
            slot_pos = len(chosen)
            closing_slot = (slot_pos == required - 1) and (required >= 3)
            prev_a = chosen[-1][1][1]
            first_a = chosen[0][1][1]
            best_idx = 0
            best_val = -1e9
            for idx, entry in enumerate(pool):
                a = entry[1][1]
                q = (a.score if a is not None else 0.0) + _recency_bonus(entry) - _slot_penalty(entry)
                if a is None:
                    val = q
                else:
                    hue_dists = []
                    luma_dists = []
                    max_sim = 0.0
                    for sel in chosen:
                        sa = sel[1][1]
                        if sa is not None:
                            hue_dists.append(_hue_distance(a.hue, sa.hue))
                            luma_dists.append(abs(a.brightness - sa.brightness))
                            if a.visual_sig and sa.visual_sig:
                                s = _visual_similarity(a.visual_sig, sa.visual_sig)
                                if s > max_sim:
                                    max_sim = s
                    min_dh = min(hue_dists) if hue_dists else 90.0
                    min_dl = min(luma_dists) if luma_dists else 40.0

                    if min_dh < 26.0 and a.hue is not None:
                        hue_bonus = -dup_pen * (1.0 - min_dh / 26.0)
                    else:
                        hue_bonus = min(1.0, min_dh / 62.0) * div_w

                    adj_bonus = 0.0
                    if prev_a is not None:
                        if a.hue is None and prev_a.hue is None:
                            adj_bonus -= 0.14
                        else:
                            dh_prev = _hue_distance(a.hue, prev_a.hue)
                            if dh_prev < 32.0 and a.hue is not None and prev_a.hue is not None:
                                adj_bonus -= adj_w * (1.0 - dh_prev / 32.0)
                            else:
                                adj_bonus += min(1.0, dh_prev / 70.0) * adj_w * 0.65
                    if closing_slot and first_a is not None:
                        dh_close = _hue_distance(a.hue, first_a.hue)
                        if dh_close < 36.0 and a.hue is not None and first_a.hue is not None:
                            adj_bonus -= adj_w * 0.9 * (1.0 - dh_close / 36.0)

                    sim_penalty = 0.0
                    if max_sim > 0.72:
                        sim_penalty = sim_pen * (((max_sim - 0.72) / 0.28) ** 1.3)

                    luma_bonus = min(0.18, (min_dl / 80.0) * 0.18)
                    slot_extra = _slot_bonus(a, style_index, slot_pos)
                    val = q + hue_bonus + adj_bonus + luma_bonus + slot_extra - sim_penalty
                if val > best_val:
                    best_val = val
                    best_idx = idx
            chosen.append(pool.pop(best_idx))

    if len(chosen) < minimum:
        chosen += sorted(rest, key=by_score)[:minimum - len(chosen)]
    chosen_ids = {entry[0] for entry in chosen}
    skipped = [entry[1] for entry in indexed if entry[0] not in chosen_ids]
    return [entry[1] for entry in chosen], skipped
