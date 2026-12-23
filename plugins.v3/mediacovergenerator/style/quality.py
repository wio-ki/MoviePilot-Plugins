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

# 选图算法版本标识：v13 升级为「先高召回识别人脸 -> 围绕人脸无损自由定裁剪框」+ 04/16 严格人脸优先门槛
QUALITY_ALGO_VERSION = "v13"
CROP_BOX_SIDECAR = ".mcg_crops.json"

# 04 预告 / 16 窥视在 16:9 画布上的真实 1:1 窗口占比（禁止缩放/压扁/拉糊！）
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
    计算在源图上的「1:1 原比例零压缩、零放大、零压扁」固定裁剪窗口尺寸 (win_w, win_h)：
    等价于将源图按原始比例铺满 16:9 画布底图后，用固定形状的 04 斜窗或 16 杏仁眼在源图上自由平移裁切！
    严格保证 (win_w * src_aspect) / win_h == target_aspect 且 win_w <= 1.0, win_h <= 1.0。
    """
    src_a = max(1e-4, float(src_aspect))
    tgt_a = max(1e-4, float(target_aspect))
    canvas_a = 16.0 / 9.0
    if src_a >= canvas_a:
        # 源图等于或宽于 16:9：按画布高度 1:1 对齐，不缩放不压缩
        win_h = float(canvas_h_frac)
        win_w = win_h * tgt_a / src_a
    else:
        # 源图窄于 16:9：按画布宽度 1:1 对齐，保证等比不拉伸
        win_w = float(canvas_w_frac)
        win_h = win_w * src_a / tgt_a
    # 仅在极端非标比例超界时等比收敛，永远严守精确目标宽高比、绝不压扁变形！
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


def find_best_slant_window(
    image: Image.Image,
    key=None,
    window_aspect: float = TRAILER_WINDOW_ASPECT,
    faces=None,
) -> CropPlacement:
    """
    为 04 预告（右侧平行四边形斜窗，skew=0.205 + 右下角播放键）执行「主角优先无损自由裁图」：
    先按面积+实焦锐度锁定第一主角与并列双主角，严守等比零压扁与高清下限，围绕主角自由定框并绝不舍主角保配角！
    """
    n, raw_m, safe_m, rim_m, sweet_m, raw_ig, safe_ig = _get_slant_grids()
    w_img, h_img = image.size
    src_aspect = w_img / float(max(1, h_img))
    is_poster = src_aspect < POSTER_ASPECT

    if faces is None:
        faces = _detect_crop_faces(image, key)
    heads = _extract_detailed_heads(faces, image=image)

    base_w, base_h = _native_cutout_size(
        src_aspect, TRAILER_CANVAS_W_FRAC, TRAILER_CANVAS_H_FRAC, window_aspect
    )
    max_sx0 = max(0.0, 1.0 - base_w)
    max_sy0 = max(0.0, (0.86 if is_poster else 1.0) - base_h)

    best_box = (
        max_sx0 * 0.5,
        max_sy0 * 0.35,
        max_sx0 * 0.5 + base_w,
        max_sy0 * 0.35 + base_h,
    )
    best_meta = (0.5, 0.42, False, 0, 0.0, 0.0, 0.0, False, False, 1.0)

    if heads:
        best_box, stats = _solve_protagonist_crop_window(
            heads,
            src_aspect=src_aspect,
            is_poster=is_poster,
            target_aspect=window_aspect,
            canvas_w_frac=TRAILER_CANVAS_W_FRAC,
            canvas_h_frac=TRAILER_CANVAS_H_FRAC,
            grid_rows=n,
            grid_cols=n,
            raw_ig=raw_ig,
            safe_ig=safe_ig,
            require_eyes=False,
            ideal_v=0.38,
            ideal_head_h=0.36,
            max_head_h_ok=0.64,
            min_head_h_ok=0.16,
            max_y_limit=(0.88 if is_poster else 1.0),
            skew_frac=TRAILER_SKEW_FRAC,
        )
        inc, min_safe, min_raw, _min_eyes, lead_hh, clipped, bleed, used_zoom = stats
        best_meta = (0.5, 0.42, True, inc, min_safe, min_raw, lead_hh, clipped, bleed, used_zoom)
    else:
        win_w, win_h = base_w, base_h
        max_sx, max_sy = max_sx0, max_sy0
        # 无脸场景同样严守 1:1 零缩放零压缩 + 肤色防切头感知：
        # 固定尺寸斜窗在整幅 16:9 画面自由二维平移（29×13 网格），同步避免把漏检侧脸/人头切在顶边或左右斜边上！
        sal = _saliency_map_no_face(image, is_poster)
        sh, sw = sal.shape
        sm_rgb_nf = np.asarray(image.convert("RGB").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
        src_skin_nf = _skin_mask_rgb(sm_rgb_nf).astype(np.float32)
        use_skin_guard = 0.008 <= float(src_skin_nf.mean()) <= 0.30
        best_obj = -1e9
        xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 29).tolist()
        ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 13).tolist()
        for sx in xs:
            ix0, ix1 = int(round(sx * sw)), max(int(round(sx * sw)) + 2, int(round((sx + win_w) * sw)))
            for sy in ys:
                iy0, iy1 = int(round(sy * sh)), max(int(round(sy * sh)) + 2, int(round((sy + win_h) * sh)))
                patch = Image.fromarray(np.clip(sal[iy0:iy1, ix0:ix1] * 255.0, 0, 255).astype(np.uint8), mode="L")
                p_grid = np.asarray(patch.resize((n, n), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                in_sweet = float((p_grid * sweet_m).sum() / max(1e-4, sweet_m.sum()))
                on_rim = float((p_grid * rim_m).sum() / max(1e-4, rim_m.sum()))
                obj = in_sweet - 0.56 * on_rim - 0.18 * sy
                if use_skin_guard:
                    sk_p = Image.fromarray((src_skin_nf[iy0:iy1, ix0:ix1] * 255.0).astype(np.uint8), mode="L")
                    sk_g = np.asarray(sk_p.resize((n, n), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                    c_top, c_side = _measure_slant_directional_cuts(sk_g)
                    sweet_sk = float((sk_g * sweet_m).sum() / max(1e-4, sweet_m.sum()))
                    obj += 0.35 * sweet_sk - 2.80 * c_top - 2.10 * c_side
                if obj > best_obj:
                    best_obj = obj
                    best_box = (sx, sy, sx + win_w, sy + win_h)
                    best_meta = (0.5, 0.42, False, 0, 0.0, 0.0, 0.0, False, False, 1.0)

    # 实测平行四边形斜窗内部像素质量（扣除斜切掉的三角形外角！）
    crop_px = (best_box[0] * w_img, best_box[1] * h_img, best_box[2] * w_img, best_box[3] * h_img)
    patch_sm = image.convert("RGB").resize((n, n), Image.Resampling.BILINEAR, box=crop_px)
    p_rgb = np.asarray(patch_sm, dtype=np.float32)
    p_luma = p_rgb[..., 0] * 0.2126 + p_rgb[..., 1] * 0.7152 + p_rgb[..., 2] * 0.0722
    p_hsv = np.asarray(patch_sm.convert("HSV"), dtype=np.float32) / 255.0
    p_hue, p_sat = p_hsv[..., 0], p_hsv[..., 1]
    vis_bool = raw_m > 0.5
    vis_pix = p_luma[vis_bool]
    vis_sat = p_sat[vis_bool]
    vis_hue = p_hue[vis_bool]
    crop_brightness = float(vis_pix.mean()) if vis_pix.size else 0.0
    crop_contrast = float(vis_pix.std()) if vis_pix.size else 0.0
    crop_p50 = float(np.percentile(vis_pix, 50)) if vis_pix.size else 0.0
    crop_drab_frac = float(((vis_pix < 84.0) & ((vis_sat < 0.36) | ((vis_hue >= 0.13) & (vis_hue <= 0.42)))).mean()) if vis_pix.size else 0.0
    crop_vivid_frac = float(((vis_sat >= 0.32) & (vis_pix >= 70.0) & (vis_pix <= 228.0)).mean()) if vis_pix.size else 0.0

    # 清晰度与主体聚焦度（192×192 精确平行四边形内部）
    hi_n = 192
    hi_gray = image.convert("L").resize((hi_n, hi_n), Image.Resampling.BILINEAR, box=crop_px)
    hi_lap = np.asarray(
        hi_gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    hi_safe = np.asarray(
        Image.fromarray((safe_m * 255).astype(np.uint8), mode="L").resize((hi_n, hi_n), Image.Resampling.NEAREST)
    ) > 128
    crop_sharpness = float(hi_lap[hi_safe].var()) if hi_safe.any() else float(hi_lap.var())

    p_gx = np.abs(np.diff(p_luma, axis=1, prepend=p_luma[:, :1]))
    p_gy = np.abs(np.diff(p_luma, axis=0, prepend=p_luma[:1, :]))
    p_edge = p_gx + p_gy
    core_e = float((p_edge * sweet_m).sum() / max(1e-4, sweet_m.sum()))
    rim_e = float((p_edge * rim_m).sum() / max(1e-4, rim_m.sum()))
    subject_focus = core_e / max(1.0, rim_e)

    hi_luma_sm = p_luma[vis_bool]
    hi_sat_sm = p_sat[vis_bool]
    hi_edge_sm = p_edge[vis_bool]
    white_frac = float(((hi_luma_sm >= 214.0) & (hi_sat_sm < 0.16) & (hi_edge_sm < 18.0)).mean()) if hi_luma_sm.size else 0.0
    crop_colorfulness = _region_colorfulness(p_rgb[vis_bool]) if vis_bool.any() else 0.0
    empty_frac = float((hi_edge_sm < 7.5).mean()) if hi_edge_sm.size else 0.0

    # 斜边切脸/切主体残留检测 + 四向边缘肤色滑窗峰值检测（仅在孤立肤色前景下生效，避免暖色夕阳/木桌/米墙误判！）
    rim_bool = rim_m > 0.5
    p_skin = _skin_mask_rgb(p_rgb)
    skin_total = float(p_skin[vis_bool].mean()) if vis_bool.any() else 0.0
    rim_skin = float(p_skin[rim_bool].mean()) if rim_bool.any() else 0.0
    if 0.015 <= skin_total <= 0.34:
        raw_top_cut, raw_side_cut = _measure_slant_directional_cuts(p_skin)
        top_skin_cut = raw_top_cut if raw_top_cut >= max(0.28, skin_total * 1.55) else 0.0
        side_skin_cut = raw_side_cut if raw_side_cut >= max(0.30, skin_total * 1.60) else 0.0
    else:
        top_skin_cut, side_skin_cut = 0.0, 0.0
    rim_slice = 0.0
    if 0.01 <= skin_total <= 0.32 and rim_skin > 0.095 and rim_skin > skin_total * 1.15:
        rim_slice = min(1.0, (rim_skin - 0.08) * 3.8)
    if rim_e > core_e * 1.32 and core_e > 4.0:
        rim_slice = max(rim_slice, min(1.0, (rim_e / max(1.0, core_e) - 1.25) * 1.2))

    fx, fy, has_face, included, head_vis, raw_vis, head_h_crop, clipped, bleed, used_zoom = best_meta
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
        scrim_overlap=0.0,
        crop_sharpness=crop_sharpness,
        crop_brightness=crop_brightness,
        crop_contrast=crop_contrast,
        subject_focus=subject_focus,
        white_frac=white_frac,
        zoom=used_zoom,
        crop_drab_frac=crop_drab_frac,
        crop_vivid_frac=crop_vivid_frac,
        crop_p50=crop_p50,
        crop_colorfulness=crop_colorfulness,
        rim_slice=rim_slice,
        empty_frac=empty_frac,
        top_skin_cut=top_skin_cut,
        side_skin_cut=side_skin_cut,
        crop_skin_frac=skin_total,
    )


def find_best_eye_window(
    image: Image.Image,
    key=None,
    eye_aspect: float = EYE_BOX_ASPECT,
    faces=None,
) -> EyePlacement:
    """
    为 16 · 窥视（杏仁眼窗）执行「主角优先无损自由裁图」：
    先按面积+实焦锐度锁定第一主角与并列双主角，严守杏仁眼宽高比（2.5055，零压扁）与高清下限（零拉糊），
    围绕主角自由定位居中，绝不舍主角保配角，且自动剔除尖锐眼角多余半张脸！
    """
    rows, cols, raw_m, safe_m, rim_m, sweet_m, raw_ig, safe_ig = _get_eye_grids()
    w_img, h_img = image.size
    src_aspect = w_img / float(max(1, h_img))
    is_poster = src_aspect < POSTER_ASPECT

    if faces is None:
        faces = _detect_crop_faces(image, key)
    heads = _extract_detailed_heads(faces, image=image)

    base_w, base_h = _native_cutout_size(
        src_aspect, EYE_CANVAS_W_FRAC, EYE_CANVAS_H_FRAC, eye_aspect
    )
    max_sx0 = max(0.0, 1.0 - base_w)
    max_sy0 = max(0.0, (0.78 if is_poster else 1.0) - base_h)

    best_box = (max_sx0 * 0.5, max_sy0 * 0.32, max_sx0 * 0.5 + base_w, max_sy0 * 0.32 + base_h)
    best_meta = (False, 0, 0.0, 0.0, 0.0, 0.0, False, False, 1.0)

    if heads:
        best_box, stats = _solve_protagonist_crop_window(
            heads,
            src_aspect=src_aspect,
            is_poster=is_poster,
            target_aspect=eye_aspect,
            canvas_w_frac=EYE_CANVAS_W_FRAC,
            canvas_h_frac=EYE_CANVAS_H_FRAC,
            grid_rows=rows,
            grid_cols=cols,
            raw_ig=raw_ig,
            safe_ig=safe_ig,
            require_eyes=True,
            ideal_v=0.47,
            ideal_head_h=0.50,
            max_head_h_ok=0.74,
            min_head_h_ok=0.22,
            max_y_limit=(0.82 if is_poster else 1.0),
        )
        inc, min_safe, min_raw, min_eyes, lead_hh, clipped, bleed, used_zoom = stats
        best_meta = (True, inc, min_safe, min_raw, min_eyes, lead_hh, clipped, bleed, used_zoom)
    else:
        win_w, win_h = base_w, base_h
        max_sx, max_sy = max_sx0, max_sy0
        # 无脸场景同样严守 1:1 零缩放零压缩 + 强肤色防切头感知：
        # 绝不允许因中下部手部/雨丝/衣服亮度高就把杏仁眼窗往下拉导致上眼睑削掉人头！
        sal = _saliency_map_no_face(image, is_poster)
        sh, sw = sal.shape
        sm_rgb_nf = np.asarray(image.convert("RGB").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
        src_skin_nf = _skin_mask_rgb(sm_rgb_nf).astype(np.float32)
        use_skin_guard = 0.008 <= float(src_skin_nf.mean()) <= 0.30
        best_obj = -1e9
        xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 17).tolist()
        ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 21).tolist()
        for sx in xs:
            for sy in ys:
                ix0, ix1 = int(round(sx * sw)), max(int(round(sx * sw)) + 1, int(round((sx + win_w) * sw)))
                iy0, iy1 = int(round(sy * sh)), max(int(round(sy * sh)) + 1, int(round((sy + win_h) * sh)))
                patch = Image.fromarray(np.clip(sal[iy0:iy1, ix0:ix1] * 255.0, 0, 255).astype(np.uint8), mode="L")
                p_grid = np.asarray(patch.resize((cols, rows), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                in_sweet = float((p_grid * sweet_m).sum() / max(1e-4, sweet_m.sum()))
                on_rim = float((p_grid * rim_m).sum() / max(1e-4, rim_m.sum()))
                # 自然偏上取景先验（-0.26*sy）：影视剧照人物头部居于中上部，绝不无故下移切头
                obj = in_sweet - 0.58 * on_rim - 0.26 * sy
                if use_skin_guard:
                    sk_p = Image.fromarray((src_skin_nf[iy0:iy1, ix0:ix1] * 255.0).astype(np.uint8), mode="L")
                    sk_g = np.asarray(sk_p.resize((cols, rows), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                    c_top, c_side = _measure_eye_directional_cuts(sk_g)
                    sweet_sk = float((sk_g * sweet_m).sum() / max(1e-4, sweet_m.sum()))
                    obj += 0.38 * sweet_sk - 3.40 * c_top - 2.40 * c_side
                if obj > best_obj:
                    best_obj = obj
                    best_box = (sx, sy, sx + win_w, sy + win_h)
                    best_meta = (False, 0, 0.0, 0.0, 0.0, 0.0, False, False, 1.0)

    crop_px = (
        best_box[0] * w_img, best_box[1] * h_img,
        best_box[2] * w_img, best_box[3] * h_img,
    )
    eye_patch = image.convert("RGB").resize((cols, rows), Image.Resampling.BILINEAR, box=crop_px)
    ep_rgb = np.asarray(eye_patch, dtype=np.float32)
    ep_luma = ep_rgb[..., 0] * 0.2126 + ep_rgb[..., 1] * 0.7152 + ep_rgb[..., 2] * 0.0722
    ep_hsv = np.asarray(eye_patch.convert("HSV"), dtype=np.float32) / 255.0
    ep_hue, ep_sat = ep_hsv[..., 0], ep_hsv[..., 1]
    raw_bool = raw_m > 0.5
    eye_pixels = ep_luma[raw_bool]
    eye_sats = ep_sat[raw_bool]
    eye_hues = ep_hue[raw_bool]
    eye_brightness = float(eye_pixels.mean()) if eye_pixels.size else 0.0
    eye_contrast = float(eye_pixels.std()) if eye_pixels.size else 0.0
    eye_p50 = float(np.percentile(eye_pixels, 50)) if eye_pixels.size else 0.0
    eye_drab_frac = float(((eye_pixels < 84.0) & ((eye_sats < 0.36) | ((eye_hues >= 0.13) & (eye_hues <= 0.42)))).mean()) if eye_pixels.size else 0.0
    eye_vivid_frac = float(((eye_sats >= 0.32) & (eye_pixels >= 70.0) & (eye_pixels <= 228.0)).mean()) if eye_pixels.size else 0.0
    white_frac = float((eye_pixels >= 225.0).mean()) if eye_pixels.size else 0.0
    bright_bg_frac = float(((eye_pixels >= 204.0) & (eye_sats < 0.22)).mean()) if eye_pixels.size else 0.0

    eye_hi = image.convert("L").resize((256, 144), Image.Resampling.BILINEAR, box=crop_px)
    eye_lap = np.asarray(
        eye_hi.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    eye_sharpness = float(eye_lap[20:124, 36:220].var())

    ep_gx = np.abs(np.diff(ep_luma, axis=1, prepend=ep_luma[:, :1]))
    ep_gy = np.abs(np.diff(ep_luma, axis=0, prepend=ep_luma[:1, :]))
    ep_edge = ep_gx + ep_gy
    core_e = float((ep_edge * sweet_m).sum() / max(1e-4, sweet_m.sum()))
    rim_e = float((ep_edge * rim_m).sum() / max(1e-4, rim_m.sum()))
    salience_focus = core_e / max(1.0, rim_e)
    eye_colorfulness = _region_colorfulness(ep_rgb[raw_bool]) if raw_bool.any() else 0.0
    eye_empty_frac = float((ep_edge[raw_bool] < 7.5).mean()) if raw_bool.any() else 0.0

    # 眼睑/尖锐眼角切脸与路人残影防线 + 四向边缘肤色滑窗峰值检测（仅在孤立肤色前景下生效，绝不误伤暖色夕阳/木桌/米墙！）
    rim_bool = rim_m > 0.5
    ep_skin = _skin_mask_rgb(ep_rgb)
    eye_skin_total = float(ep_skin[raw_bool].mean()) if raw_bool.any() else 0.0
    eye_rim_skin = float(ep_skin[rim_bool].mean()) if rim_bool.any() else 0.0
    if 0.015 <= eye_skin_total <= 0.34:
        raw_top_cut, raw_side_cut = _measure_eye_directional_cuts(ep_skin)
        top_skin_cut = raw_top_cut if raw_top_cut >= max(0.28, eye_skin_total * 1.55) else 0.0
        side_skin_cut = raw_side_cut if raw_side_cut >= max(0.28, eye_skin_total * 1.55) else 0.0
    else:
        top_skin_cut, side_skin_cut = 0.0, 0.0
    corner_slice = 0.0
    if 0.01 <= eye_skin_total <= 0.32 and eye_rim_skin > 0.085 and eye_rim_skin > eye_skin_total * 1.12:
        corner_slice = min(1.0, (eye_rim_skin - 0.075) * 4.2)
    if rim_e > core_e * 1.35 and core_e > 4.0:
        corner_slice = max(corner_slice, min(1.0, (rim_e / max(1.0, core_e) - 1.28) * 1.2))

    has_face, included, head_vis, raw_vis, eye_vis, head_h_eye, head_clipped, body_bleed, used_zoom = best_meta
    return EyePlacement(
        box=best_box,
        has_face=has_face,
        head_vis=head_vis,
        raw_vis=raw_vis,
        eye_vis=eye_vis,
        head_h_eye=head_h_eye,
        head_clipped=head_clipped,
        body_bleed=body_bleed,
        face_count=len(heads),
        included_faces=included,
        eye_brightness=eye_brightness,
        eye_contrast=eye_contrast,
        white_frac=white_frac,
        bright_bg_frac=bright_bg_frac,
        salience_focus=salience_focus,
        zoom=used_zoom,
        eye_sharpness=eye_sharpness,
        eye_drab_frac=eye_drab_frac,
        eye_vivid_frac=eye_vivid_frac,
        eye_p50=eye_p50,
        eye_colorfulness=eye_colorfulness,
        corner_slice=corner_slice,
        eye_empty_frac=eye_empty_frac,
        top_skin_cut=top_skin_cut,
        side_skin_cut=side_skin_cut,
        eye_skin_frac=eye_skin_total,
    )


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
    if src_aspect < POSTER_ASPECT:
        return proposals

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
    ai_score: Optional[float] = None      # 1.0~10.0 AI 原图高级感评分
    ai_note: str = ""                     # 不超过 12 字的 AI 原图简评
    crop_ai_score: Optional[float] = None # 1.0~10.0 AI 裁图成品实际观感评分（04 预告 / 16 窥视专用）
    crop_ai_note: str = ""                # 不超过 12 字的 AI 裁图成品简评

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
    if a.border_whiteness >= 0.24 or a.bot_slab_white_frac > 0.40 or a.top_slab_white_frac > 0.40:
        bonus -= 0.52
    if a.bot_slab_black_frac > 0.58:
        bonus -= 0.36
    if a.colorfulness >= 32.0:
        bonus += 0.26 + min(0.14, (a.colorfulness - 32.0) / 90.0)
    if a.studio_white_frac > 0.22:
        bonus -= 0.68
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.90
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.52
        extra.append("源图人物贴边裁切")
    if (not a.poster) and a.drab_murky_frac >= 0.40 and a.bokeh_ratio < 1.25:
        bonus -= 0.85
    if (not a.poster) and a.bokeh_ratio < 0.80:
        bonus -= 0.65
    return bonus, extra


def _synergy_02_titan(a: Assessment) -> Tuple[float, List[str]]:
    """02 巨幕：16:9 满幅高质感影院实景剧照（左下标题暗区 + 右下小窗），严拒棚拍白底、纯色蓝幕与大字拼贴。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.50:
        bonus += 0.34
    elif a.aspect < 1.15:
        bonus -= 0.48
    if a.studio_white_frac > 0.18 or a.bright_border_frac > 0.38:
        bonus -= 0.95
        extra.append("棚拍白底缺少影院感")
    elif a.studio_white_frac > 0.10:
        bonus -= 0.35
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.15
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam or a.overlay_text_score > 0.22:
        bonus -= 0.72
        extra.append("疑似拼贴或底部大字杂乱")
    if a.code_screen:
        bonus -= 1.20
    if a.dark_frac > 0.50:
        bonus -= 0.45
    if a.bokeh_ratio >= 1.28 and a.focal_sharpness >= 320.0:
        bonus += min(0.55, 0.22 + (a.bokeh_ratio - 1.20) * 0.28)
    if a.focal_sharpness >= 680 and a.contrast >= 46.0 and a.dynamic_range >= 150.0:
        bonus += 0.34
    if a.upper_focus >= 1.04:
        bonus += 0.22
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.34 <= fcx <= 0.76 and 0.14 <= fcy <= 0.56:
            bonus += 0.52 + (0.18 if a.face_sharpness >= 260.0 else 0.0)
        elif fcx < 0.32 and fcy > 0.52:
            bonus -= 0.45
        elif fcx > 0.74 and fcy > 0.64:
            bonus -= 0.32
    if a.source_face_edge_clip:
        bonus -= 0.38
        extra.append("源图人物贴边裁切")
    if a.bottom_left_clutter < 0.85:
        bonus += 0.38
    elif a.bottom_left_clutter > 1.25:
        bonus -= 0.28
    if a.bottom_right_clutter < 1.08:
        bonus += 0.12
    if 28.0 <= a.colorfulness <= 82.0 and a.sat_p80 >= 0.34:
        bonus += 0.24
    elif a.colorfulness > 96.0 and a.sat_p80 > 0.78:
        bonus -= 0.36
    return bonus, extra


def _synergy_03_notfound(a: Assessment) -> Tuple[float, List[str]]:
    """03 404：黑底巨大白色镂空 404（三字透图）+ 全屏 16:9 完整横图展示，追求中央高饱和明快画幅。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.45:
        bonus += 0.28
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.05
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.10
    if a.split_seam or a.overlay_text_score > 0.24:
        bonus -= 0.62
    if a.stroke_404_luma < 64.0:
        bonus -= 0.95
        extra.append("中央透字区过暗")
    elif a.stroke_404_luma > 204.0:
        bonus -= 0.72
        extra.append("中央透字区发白")
    elif 88.0 <= a.stroke_404_luma <= 174.0:
        bonus += 0.56
    if a.stroke_404_left_luma > 200.0 or a.stroke_404_right_luma > 200.0 or a.studio_white_frac > 0.20:
        bonus -= 0.88
        extra.append("404两侧透图过白易融进白字")
    elif a.stroke_404_left_luma < 45.0 and a.stroke_404_right_luma < 45.0:
        bonus -= 0.42
    if a.stroke_404_sat >= 0.34 and a.colorfulness >= 36.0:
        bonus += 0.50 + min(0.22, (a.colorfulness - 36.0) / 75.0)
    elif a.colorfulness < 22.0:
        bonus -= 0.44
    if a.stroke_404_energy >= 0.98:
        bonus += 0.28
    if a.dark_frac > 0.50:
        bonus -= 0.45
    return bonus, extra


def _synergy_04_trailer(a: Assessment) -> Tuple[float, List[str]]:
    """04 预告：右侧平行四边形斜窗（skew=0.205 + 右下播放键），严格考核斜窗裁切成品自身构图与美感。"""
    bonus, extra = _score_strict_crop(
        a.slant_fit, style_name="斜窗", min_sharp=350.0, min_luma=56.0, max_luma=184.0, scrim_check=False
    )
    sf = a.slant_fit
    if sf is not None:
        if sf.top_skin_cut >= 0.26:
            bonus -= 3.20
            extra.append("斜窗顶边疑似削切人头")
        elif sf.top_skin_cut >= 0.16:
            bonus -= 1.25
        if sf.side_skin_cut >= 0.28:
            bonus -= 2.60
            extra.append("斜窗左右斜边疑似切出残脸")
        elif sf.side_skin_cut >= 0.18:
            bonus -= 1.05
        # 04 预告严格人脸优先门槛：未识别到清晰完整人脸的画面大幅降权（纯风景库仍可按相对分回退，剧集/电影库彻底杜绝无头躯干！）
        if not sf.has_face:
            bonus -= 2.80
            extra.append("未识别到清晰完整人脸")
        elif sf.included_faces <= 2 and (not sf.head_clipped) and (not sf.body_bleed):
            bonus += 0.55
        if sf.rim_slice > 0.35:
            bonus -= 0.95 * sf.rim_slice
            extra.append("斜窗边缘疑似切到人物或强主体")
        if sf.empty_frac > 0.78:
            bonus -= 0.85
            extra.append("斜窗裁切后画面偏空洞")
        if sf.crop_colorfulness >= 32.0:
            bonus += 0.28
        elif sf.crop_colorfulness < 18.0:
            bonus -= 0.48
    if a.aspect >= 1.35:
        bonus += 0.18
    if a.colorfulness >= 34.0:
        bonus += 0.24
    if a.studio_white_frac > 0.20:
        bonus -= 0.65
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.90
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.65
        extra.append("源图人物贴边裁切")
    if a.drab_murky_frac >= 0.40 and a.bokeh_ratio < 1.25:
        bonus -= 0.85
    if a.bokeh_ratio < 0.80:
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
    if a.border_whiteness >= 0.24 or a.bot_slab_white_frac > 0.40 or a.top_slab_white_frac > 0.40:
        bonus -= 0.52
    if a.bot_slab_black_frac > 0.58:
        bonus -= 0.36
    if a.colorfulness >= 32.0:
        bonus += 0.26
    if a.studio_white_frac > 0.22:
        bonus -= 0.68
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.90
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.52
        extra.append("源图人物贴边裁切")
    if (not a.poster) and a.drab_murky_frac >= 0.40 and a.bokeh_ratio < 1.25:
        bonus -= 0.85
    if (not a.poster) and a.bokeh_ratio < 0.80:
        bonus -= 0.65
    return bonus, extra


def _synergy_06_depth(a: Assessment) -> Tuple[float, List[str]]:
    """06 景深：16:9 横版大卡叠放 + 后排露出顶部色彩条带，看重上缘彩度与立体景深层次。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.48:
        bonus += 0.28
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.studio_white_frac > 0.20 or a.bright_border_frac > 0.40:
        bonus -= 0.82
        extra.append("棚拍白底破坏景深暗调层次")
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.08
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam or a.overlay_text_score > 0.22:
        bonus -= 0.68
    if a.code_screen:
        bonus -= 1.15
    if a.top_brightness < 30.0:
        bonus -= 0.56
    elif 56.0 <= a.top_brightness <= 186.0 and a.top_colorfulness >= 28.0:
        bonus += 0.48 + min(0.28, (a.top_colorfulness - 28.0) / 62.0)
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.32 <= fcx <= 0.78 and 0.16 <= fcy <= 0.60:
            bonus += 0.46 + (0.16 if a.face_sharpness >= 260.0 else 0.0)
        elif fcx < 0.32 and fcy > 0.56:
            bonus -= 0.38
    if a.source_face_edge_clip:
        bonus -= 0.34
    if a.bottom_left_clutter < 0.90:
        bonus += 0.24
    if a.focal_sharpness >= 620 and a.contrast >= 46.0:
        bonus += 0.24
    if a.bokeh_ratio >= 1.32:
        bonus += 0.22
    if a.dark_frac > 0.52:
        bonus -= 0.40
    return bonus, extra


def _synergy_07_detail(a: Assessment) -> Tuple[float, List[str]]:
    """07 详情：左上 16:9 大主卡 + 底排 4 张缩略图，强调缩略图下的高明快辨识度与明暗反差。"""
    bonus = 0.0
    extra: List[str] = []
    if 1.50 <= a.aspect <= 1.95:
        bonus += 0.34
    elif a.aspect >= 1.38:
        bonus += 0.16
    elif a.aspect < 1.15:
        bonus -= 0.42
    if a.studio_white_frac > 0.18 or a.bright_border_frac > 0.36:
        bonus -= 0.95
        extra.append("白底易与主卡白边融为一体")
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.08
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.split_seam or a.overlay_text_score > 0.22:
        bonus -= 0.65
    if a.code_screen:
        bonus -= 1.15
    if 76.0 <= a.brightness <= 172.0 and a.contrast >= 50.0:
        bonus += 0.48
    elif a.brightness < 58.0 or a.dark_frac > 0.46:
        bonus -= 0.48
    if 34.0 <= a.colorfulness <= 86.0:
        bonus += 0.34
    if a.focal_sharpness >= 600:
        bonus += 0.22
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if fcx > 0.74 and fcy > 0.66:
            bonus -= 0.36
        elif 0.18 <= fcx <= 0.72 and 0.14 <= fcy <= 0.64:
            bonus += 0.38 + (0.16 if a.face_sharpness >= 260.0 else 0.0)
    if a.source_face_edge_clip:
        bonus -= 0.34
    if a.text_density > 0.22:
        bonus -= 0.32
    return bonus, extra


def _synergy_08_fan(a: Assessment) -> Tuple[float, List[str]]:
    """08 扇面：8 张竖版海报沿圆弧展开，偏好色彩通透、构图完整、无黑框无灰蒙的典藏海报。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.60 <= a.aspect <= 0.74:
        bonus += 0.44
    elif 0.54 <= a.aspect <= 0.82:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.50
    if a.top_brightness < 36.0:
        bonus -= 0.40
    elif 56.0 <= a.top_brightness <= 194.0 and a.top_colorfulness >= 26.0:
        bonus += 0.36
    if a.upper_focus >= 1.00:
        bonus += 0.16
    if a.face_cx is not None and a.face_cy is not None:
        if 0.22 <= a.face_cx <= 0.78 and 0.14 <= a.face_cy <= 0.56:
            bonus += 0.34
    if a.source_face_edge_clip:
        bonus -= 0.38
        extra.append("海报人物贴边削额")
    if a.colorfulness >= 34.0 and a.sat_p80 >= 0.40:
        bonus += 0.32 + min(0.14, (a.colorfulness - 34.0) / 85.0)
    elif a.colorfulness < 22.0 or a.sat_p80 < 0.25:
        bonus -= 0.46
        extra.append("色调偏灰暗沉")
    if a.border_blackness >= 0.42 or a.edge_blackness >= 0.52 or a.bot_slab_black_frac > 0.58:
        bonus -= 0.38
    if a.split_seam:
        bonus -= 0.45
        extra.append("拼接分格海报")
    if a.sharpness >= 620:
        bonus += 0.18
    return bonus, extra


def _synergy_09_lenticular(a: Assessment) -> Tuple[float, List[str]]:
    """09 百叶：右侧完整竖版海报 + 左侧 OKLCH 三色调立体百叶窗。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.42
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.split_seam:
        bonus -= 0.55
        extra.append("拼接分格海报")
    if a.bot_slab_white_frac > 0.42 or a.top_slab_white_frac > 0.42:
        bonus -= 0.48
        extra.append("带大面积白条横幅")
    if a.bot_slab_black_frac > 0.58:
        bonus -= 0.38
    if a.source_face_edge_clip:
        bonus -= 0.36
        extra.append("海报人物贴边削额")
    if a.hue is not None and a.colorfulness >= 34.0:
        bonus += 0.38 + min(0.22, (a.colorfulness - 34.0) / 75.0)
        if a.sat_p80 >= 0.46:
            bonus += 0.16
    elif a.hue is None or a.colorfulness < 22.0:
        bonus -= 0.44
    if 62.0 <= a.brightness <= 182.0 and a.contrast >= 46.0:
        bonus += 0.28
    if a.border_blackness >= 0.42 or a.edge_blackness >= 0.54:
        bonus -= 0.30
    if a.sharpness >= 650:
        bonus += 0.18
    return bonus, extra


def _synergy_10_diptych(a: Assessment) -> Tuple[float, List[str]]:
    """10 对开：左侧精确 2:3 满出血海报 + 右侧大片 OKLCH 单色块。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.62 <= a.aspect <= 0.72:
        bonus += 0.46
    elif 0.56 <= a.aspect <= 0.80:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.56
    if a.border_whiteness >= 0.24 or a.edge_whiteness >= 0.36 or a.bot_slab_white_frac > 0.42:
        bonus -= 0.58
        extra.append("白边破坏满出血对开接缝")
    elif a.border_whiteness < 0.10 and a.edge_whiteness < 0.12:
        bonus += 0.18
    if a.border_blackness >= 0.38 or a.edge_blackness >= 0.50 or a.bot_slab_black_frac > 0.55:
        bonus -= 0.42
    if a.split_seam:
        bonus -= 0.52
        extra.append("拼接分格海报")
    if a.source_face_edge_clip:
        bonus -= 0.40
        extra.append("海报人物贴边削额")
    if a.hue is not None and a.colorfulness >= 36.0 and (a.saturation_mean >= 0.26 or a.sat_p80 >= 0.50):
        bonus += 0.42 + min(0.20, (a.colorfulness - 36.0) / 75.0)
    elif a.hue is None or a.colorfulness < 22.0:
        bonus -= 0.44
    if 56.0 <= a.brightness <= 180.0 and a.contrast >= 46.0:
        bonus += 0.26
    return bonus, extra


def _synergy_11_moongate(a: Assessment) -> Tuple[float, List[str]]:
    """11 月洞：深色美术馆墙 + 左侧顶天半圆拱龛（ARCH=0.44）装裱海报。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.42
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.arch_face_cut >= 0.10:
        bonus -= 0.75
        extra.append("人物靠拱角易被半圆拱顶削头")
    elif a.face_cx is not None and a.face_cy is not None:
        if 0.24 <= a.face_cx <= 0.76 and 0.18 <= a.face_cy <= 0.62:
            bonus += 0.42
    # 典雅壁龛拒绝拥挤大合照与大面积白底/大字横幅
    if a.face_count >= 5:
        bonus -= 0.55
        extra.append("群像人物过多显拥挤")
    if a.bot_slab_white_frac > 0.36 or a.top_slab_white_frac > 0.36 or a.studio_white_frac > 0.24:
        bonus -= 0.60
        extra.append("大面积白底或大字横幅破坏壁龛质感")
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.38
    if a.arch_corner_busy < 0.94 and a.center_col_focus >= 1.02:
        bonus += 0.36
    elif a.arch_corner_busy > 1.32:
        bonus -= 0.36
    if 54.0 <= a.brightness <= 168.0 and a.contrast >= 46.0:
        bonus += 0.28
    elif a.brightness > 186.0 or a.border_whiteness > 0.28:
        bonus -= 0.42
    if a.hue is not None and a.colorfulness >= 30.0:
        bonus += 0.28
    return bonus, extra


def _synergy_12_hanging(a: Assessment) -> Tuple[float, List[str]]:
    """12 展墙：极浅奶白纸墙（L=0.96）上悬挂装裱海报缓缓漫步。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.42
    elif a.aspect > 1.0:
        bonus -= 0.52
    # 浅纸墙最怕白边融墙，也怕底部大片死黑失衡（如黑底半幅海报）
    if a.border_whiteness >= 0.28 or a.edge_whiteness >= 0.38 or a.bot_slab_white_frac > 0.42:
        bonus -= 0.82
        extra.append("白边易融进浅色展墙")
    elif a.border_whiteness >= 0.16 or a.edge_whiteness >= 0.22:
        bonus -= 0.38
    elif a.border_whiteness < 0.08 and a.edge_whiteness < 0.10:
        bonus += 0.36
    if a.bot_slab_black_frac > 0.52:
        bonus -= 0.62
        extra.append("底部死黑色块过重失衡")
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.36
    if a.brightness > 182.0:
        bonus -= 0.50
    elif 54.0 <= a.brightness <= 164.0 and a.contrast >= 48.0:
        bonus += 0.36
    if a.hue is not None and a.colorfulness >= 34.0 and a.sat_p80 >= 0.40:
        bonus += 0.38 + min(0.18, (a.colorfulness - 34.0) / 80.0)
    elif a.hue is None or a.colorfulness < 22.0:
        bonus -= 0.42
    if a.sharpness >= 680:
        bonus += 0.18
    return bonus, extra


def _synergy_13_aperture(a: Assessment) -> Tuple[float, List[str]]:
    """13 焦距：现代微单取景器，极度偏爱真正的大光圈浅景深摄影剧照 + 锐利中央对焦框 + 右上暗底衬白参数。"""
    bonus = 0.0
    extra: List[str] = []
    if a.aspect >= 1.48:
        bonus += 0.30
    elif a.aspect < 1.15:
        bonus -= 0.44
    if a.studio_white_frac > 0.18 or a.bright_border_frac > 0.38:
        bonus -= 0.95
        extra.append("白底棚拍缺少实景取景质感")
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.10
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.20
    if a.split_seam or a.overlay_text_score > 0.22:
        bonus -= 0.68
    if a.hud_top_right_luma > 188.0:
        bonus -= 0.56
        extra.append("右上过亮导致白色取景参数不清")
    elif a.hud_top_right_luma < 145.0:
        bonus += 0.28
    if a.reticle_sharpness >= 700.0:
        bonus += 0.44
    elif a.reticle_sharpness < 200.0:
        bonus -= 0.56
        extra.append("对焦框区域不够锐利")
    if a.reticle_brightness < 38.0 or a.reticle_brightness > 214.0:
        bonus -= 0.48
    elif 56.0 <= a.reticle_brightness <= 174.0 and a.reticle_contrast >= 36.0:
        bonus += 0.34
    # 微单焦距灵魂：强烈奖励真正的前实后虚大光圈光学散景（如 f/1.4 电影感人像！）
    if a.bokeh_ratio >= 1.24:
        bonus += min(0.78, (a.bokeh_ratio - 1.08) * 0.68)
    elif a.bokeh_ratio < 0.95:
        bonus -= 0.28
    if a.focal_sharpness >= 720:
        bonus += 0.20
    fcx = a.wide_face_cx if a.wide_face_cx is not None else a.face_cx
    fcy = a.wide_face_cy if a.wide_face_cy is not None else a.face_cy
    if fcx is not None and fcy is not None:
        if 0.32 <= fcx <= 0.72 and 0.18 <= fcy <= 0.60:
            bonus += 0.54 + (0.20 if a.face_sharpness >= 240.0 else 0.0)
        elif fcx < 0.30 and fcy > 0.56:
            bonus -= 0.38
    if a.source_face_edge_clip:
        bonus -= 0.36
    if a.bottom_left_clutter < 0.88:
        bonus += 0.22
    if a.colorfulness > 96.0 and a.sat_p80 > 0.78:
        bonus -= 0.36
    return bonus, extra


def _synergy_14_layercard(a: Assessment) -> Tuple[float, List[str]]:
    """14 叠影：美术馆深色展墙 + 右侧三张旋转错层精装海报（后 2 张露右侧 28% 边幅）。"""
    bonus = 0.0
    extra: List[str] = []
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.42
    elif a.aspect > 1.0:
        bonus -= 0.52
    if a.split_seam:
        bonus -= 0.50
    if a.source_face_edge_clip:
        bonus -= 0.40
        extra.append("海报人物贴边削额")
    if a.bot_slab_black_frac > 0.58 or a.bot_slab_white_frac > 0.45:
        bonus -= 0.42
    if a.sharpness >= 700 and a.contrast >= 50.0:
        bonus += 0.34
    if a.hue is not None and a.colorfulness >= 34.0:
        bonus += 0.36 + min(0.18, (a.colorfulness - 34.0) / 80.0)
        if a.sat_p80 >= 0.45:
            bonus += 0.12
    elif a.hue is None or a.colorfulness < 22.0:
        bonus -= 0.42
    if a.right_edge_color >= 24.0 and a.right_edge_energy >= 0.78:
        bonus += 0.30
    elif a.right_edge_color < 10.0 and a.right_edge_energy < 0.55:
        bonus -= 0.30
    if a.edge_blackness >= 0.52:
        bonus -= 0.26
    if a.face_cx is not None and a.face_cy is not None:
        if 0.22 <= a.face_cx <= 0.78 and 0.12 <= a.face_cy <= 0.58:
            bonus += 0.34
    if 58.0 <= a.brightness <= 180.0:
        bonus += 0.20
    return bonus, extra


def _synergy_15_filmstrip(a: Assessment) -> Tuple[float, List[str]]:
    """15 胶卷：斜倾 35mm 胶片带 + 镂空齿孔流光，偏爱宽银幕浓郁胶片色彩、上下边彩流光与高动态范围。"""
    bonus = 0.0
    extra: List[str] = []
    if 1.50 <= a.aspect <= 2.35:
        bonus += 0.38
    elif a.aspect < 1.15:
        bonus -= 0.46
    if a.studio_white_frac > 0.18 or a.bright_border_frac > 0.38:
        bonus -= 0.88
        extra.append("白底棚拍缺少胶片暗房电影感")
    if a.garish_flat_bg_frac > 0.16:
        bonus -= 1.08
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.15
    if a.split_seam or a.overlay_text_score > 0.22:
        bonus -= 0.65
    edge_color = (a.top_colorfulness + a.bottom_colorfulness) * 0.5
    edge_bright = (a.top_brightness + a.bottom_brightness) * 0.5
    if edge_bright < 28.0:
        bonus -= 0.52
    elif 48.0 <= edge_bright <= 184.0 and edge_color >= 28.0:
        bonus += 0.52 + min(0.28, (edge_color - 28.0) / 60.0)
    if 36.0 <= a.colorfulness <= 88.0:
        bonus += 0.38 + min(0.20, (a.colorfulness - 36.0) / 68.0)
    if a.dynamic_range >= 165.0 and 62.0 <= a.brightness <= 174.0 and a.contrast >= 48.0:
        bonus += 0.36
    if a.focal_sharpness >= 620:
        bonus += 0.18
    if a.face_cy is not None and a.face_cy > 0.68:
        bonus -= 0.28
    if a.source_face_edge_clip:
        bonus -= 0.34
    if a.dark_frac > 0.50:
        bonus -= 0.38
    return bonus, extra


def _synergy_16_gaze(a: Assessment) -> Tuple[float, List[str]]:
    """16 窥视：漆黑血脉深渊 + 中央杏仁巨眼窗（严格零削头 + 零无头衣领 + 拒绝刺眼白底棚拍）。"""
    bonus = 0.0
    extra: List[str] = []
    ef = a.eye_fit
    if a.aspect >= 1.35:
        bonus += 0.20
    elif a.aspect < 0.9:
        bonus -= 0.38

    if ef is not None:
        # 严格暗调戏剧光影氛围：坚决拒绝刺眼纯白白大褂/纯白棚拍底色！
        if ef.eye_brightness < 42.0:
            bonus -= 1.00
            extra.append("眼窗内过暗")
        elif ef.eye_brightness > 144.0 or ef.white_frac > 0.10 or ef.bright_bg_frac > 0.18:
            bonus -= 2.40
            extra.append("眼窗底色偏白不贴合暗黑血脉")
        elif ef.eye_brightness > 130.0 or ef.white_frac > 0.06 or ef.bright_bg_frac > 0.10:
            bonus -= 0.75
        elif 50.0 <= ef.eye_brightness <= 124.0 and ef.eye_contrast >= 40.0:
            bonus += 0.68

        if ef.eye_contrast < 30.0:
            bonus -= 0.55

        if ef.eye_sharpness > 0.0:
            if ef.eye_sharpness < 260.0:
                bonus -= 0.95
                extra.append("眼窗内不够清晰")
            elif ef.eye_sharpness >= 750.0:
                bonus += 0.30

        if ef.has_face:
            if (not ef.head_clipped) and (not ef.body_bleed) and ef.included_faces >= 1 and ef.head_vis >= 0.80 and ef.eye_vis >= 0.96:
                if ef.included_faces <= 2 and 0.22 <= ef.head_h_eye <= 0.78:
                    bonus += 2.85
                elif ef.included_faces == 3:
                    bonus += 0.55
                else:
                    bonus += 0.35
            else:
                if ef.head_clipped:
                    bonus -= 3.25
                    extra.append("人物头部易被弯曲眼睑削掉")
                if ef.body_bleed:
                    bonus -= 2.05
                    extra.append("眼窗边缘残留无头躯干")
            if ef.head_h_eye > 0.84:
                bonus -= 1.15
                extra.append("脸部过大难以完整入眼")
            if ef.included_faces >= 4:
                bonus -= 1.80
                extra.append("多人合照易挤进尖锐眼角")
            if ef.zoom > 1.55:
                bonus -= 0.25 * (ef.zoom - 1.55)
        else:
            # 16 窥视强人脸优先硬门槛：彻底杜绝未识别出人脸的无头白大褂、只剩躯干或倒立怪构图进入前列！
            # （纯风景/无人物纪录片库因全体同扣分，rank() 仍会平稳按清晰度与构图选出最佳风景）
            bonus -= 3.40
            extra.append("未识别到清晰完整人脸")
            if ef.salience_focus < 0.98 or ef.eye_sharpness < 320.0:
                bonus -= 0.95
                extra.append("眼窗缺少清晰居中主体")

        # 绝对硬红线：上眼睑弧线带或尖锐眼角检测到高密度肤色截断 -> 本地直接一票否决切头/切半脸！
        if ef.top_skin_cut >= 0.28:
            bonus -= 3.65
            extra.append("上眼睑疑似削切人头/面部")
        elif ef.top_skin_cut >= 0.18:
            bonus -= 1.35
            extra.append("人头紧贴上眼睑有切头风险")
        if ef.side_skin_cut >= 0.28:
            bonus -= 2.65
            extra.append("尖锐眼角疑似切出人物残脸")
        elif ef.side_skin_cut >= 0.18:
            bonus -= 1.05

    if a.studio_white_frac > 0.16:
        bonus -= 0.95
    if a.garish_flat_bg_frac > 0.20:
        bonus -= 0.95
        extra.append("纯色蓝幕/棚拍背景欠佳")
    if a.code_screen:
        bonus -= 1.50
    if a.source_face_edge_clip:
        bonus -= 0.65
        extra.append("源图人物贴边裁切")
    if a.colorfulness >= 28.0:
        bonus += 0.14
    if ef is not None:
        if ef.corner_slice > 0.35:
            bonus -= 1.25 * ef.corner_slice
            extra.append("眼角或眼睑疑似切到人物残影")
        if ef.eye_empty_frac > 0.78:
            bonus -= 0.85
            extra.append("眼窗裁切后画面偏空洞")
        if ef.eye_colorfulness >= 30.0:
            bonus += 0.26
        elif ef.eye_colorfulness < 16.0:
            bonus -= 0.45
        if ef.eye_drab_frac >= 0.42:
            bonus -= 1.15 + min(0.85, (ef.eye_drab_frac - 0.42) * 3.2)
            extra.append("眼窗画面暗沉杂乱偏日常")
        elif ef.eye_drab_frac < 0.22 and ef.eye_vivid_frac >= 0.20:
            bonus += 0.42
        if ef.eye_vivid_frac < 0.11 and ef.eye_contrast < 50.0:
            bonus -= 0.72
            extra.append("眼窗色调平淡不够亮眼")
    if a.drab_murky_frac >= 0.40 and a.bokeh_ratio < 1.25:
        bonus -= 0.80
    if a.bokeh_ratio < 0.80:
        bonus -= 0.60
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
    crop_ai_score: Optional[float] = None,
    crop_ai_note: str = "",
    ai_unverified_penalty: float = 0.0,
) -> Assessment:
    """基于风格无关的 `base`（或已叠加 480px 裁图评估的对象）纯算术计算单款最终得分，绝不原地污染缓存。"""
    reasons = list(base.reasons)
    score = float(base.base_score)

    if style_index is not None:
        if base.letterbox >= 0.14:
            score -= 0.35
        else:
            scorer = _SYNERGY_BY_STYLE.get(int(style_index))
            if scorer is not None:
                bonus, extra = scorer(base)
                score += float(bonus)
                for msg in extra:
                    if msg not in reasons:
                        reasons.append(msg)

    if is_thumb and not base.poster:
        if style_index is None:
            score -= 0.48
            msg = "带字缩略图不宜作背景底纹"
        elif int(style_index) in _CLEAN_BACKDROP_STYLES:
            score -= 0.65
            msg = "带字缩略图优先让位无字剧照"
        else:
            score -= 0.38
            msg = "含文字缩略图次选"
        if msg not in reasons:
            reasons.append(msg)
    elif (not base.poster) and backdrop_rank is not None:
        if backdrop_rank == 0:
            score += 0.30
        elif backdrop_rank >= 2:
            score -= 0.14

    # 本地算法绝对主导，AI 仅在用户主动开启时作轻量辅助加权与明显瑕疵否决，绝不推翻本地几何硬规则！
    if ai_score is not None:
        s_ai = float(ai_score)
        if s_ai >= 9.0:
            score += 0.95
        elif s_ai >= 8.0:
            score += 0.55 + (s_ai - 8.0) * 0.40
        elif s_ai >= 7.0:
            score += 0.20 + (s_ai - 7.0) * 0.35
        elif s_ai >= 6.0:
            score += -0.10 + (s_ai - 6.0) * 0.30
        elif s_ai >= 5.0:
            score += -0.75 + (s_ai - 5.0) * 0.65
        else:
            score -= 1.65 + (5.0 - s_ai) * 0.40
        if s_ai <= 4.5:
            note_txt = f"：{ai_note}" if ai_note else ""
            ai_msg = f"AI辅助剔除日常/瑕疵图({s_ai:.0f}/10{note_txt})"
            if ai_msg not in reasons:
                reasons.append(ai_msg)
    elif (not base.poster) and ai_unverified_penalty > 0.0:
        score -= min(0.35, float(ai_unverified_penalty))

    # 04 预告 / 16 窥视：本地防切头几何硬红线优先！若本地已检测到切头/边缘削脸，AI 严禁加分洗白，只允许进一步淘汰！
    if crop_ai_score is not None and style_index in (4, 16):
        c_ai = float(crop_ai_score)
        fit_ref = base.slant_fit if int(style_index) == 4 else base.eye_fit
        local_hard_fail = bool(
            fit_ref is not None
            and (
                fit_ref.head_clipped
                or fit_ref.body_bleed
                or getattr(fit_ref, "top_skin_cut", 0.0) >= 0.24
                or getattr(fit_ref, "side_skin_cut", 0.0) >= 0.26
            )
        )
        if c_ai >= 9.0:
            c_delta = 1.15
        elif c_ai >= 8.0:
            c_delta = 0.70 + (c_ai - 8.0) * 0.45
        elif c_ai >= 7.0:
            c_delta = 0.25 + (c_ai - 7.0) * 0.45
        elif c_ai >= 6.0:
            c_delta = -0.15 + (c_ai - 6.0) * 0.40
        elif c_ai >= 5.0:
            c_delta = -0.95 + (c_ai - 5.0) * 0.80
        else:
            c_delta = -(2.20 + (5.0 - c_ai) * 0.45)
        if local_hard_fail and c_delta > 0.0:
            c_delta = 0.0
        score += c_delta
        if c_ai <= 4.5:
            cnote = f"：{crop_ai_note}" if crop_ai_note else ""
            cmsg = f"AI辅助淘汰不佳裁图({c_ai:.0f}/10{cnote})"
            if cmsg not in reasons:
                reasons.append(cmsg)

    return dc_replace(
        base,
        score=float(score),
        reasons=reasons,
        ai_score=ai_score,
        ai_note=ai_note,
        crop_ai_score=crop_ai_score,
        crop_ai_note=crop_ai_note,
    )


def attach_crop_fits(base: Assessment, image: Image.Image, key=None) -> Assessment:
    """
    为 01 序幕 / 04 预告 / 05 环幕 / 16 窥视 一次性叠加 480px 全侧脸 + 肤色补检精准裁图评估！
    竖版海报仅计算 01/05 两个竖向裁图窗口以节省耗时；横版剧照计算全部四款裁图窗口并与渲染 1:1 对齐。
    """
    rgb_full = image.convert("RGB")
    faces = _detect_crop_faces(rgb_full, key=key)
    small = _prepare(rgb_full)

    slit_fit = find_best_rect_crop(
        small, key=key, target_aspect=GALLERY_ACTIVE_ASPECT,
        safe_x=0.06, safe_top=0.03, scrim_y=0.60, allow_zoom=True, faces=faces,
    )
    surround_fit = find_best_rect_crop(
        small, key=key, target_aspect=SURROUND_CARD_ASPECT,
        safe_x=0.07, safe_top=0.04, scrim_y=0.58, allow_zoom=True, faces=faces,
    )
    if base.poster:
        slant_fit = None
        eye_fit = None
    else:
        slant_fit = find_best_slant_window(
            small, key=key, window_aspect=TRAILER_WINDOW_ASPECT, faces=faces,
        )
        eye_fit = find_best_eye_window(
            small, key=key, eye_aspect=EYE_BOX_ASPECT, faces=faces,
        )

    largest = base.largest_face
    face_cx = base.face_cx
    face_cy = base.face_cy
    base_score = float(base.base_score)
    reasons = list(base.reasons)
    face_count = max(base.face_count, len(_extract_detailed_heads(faces)))

    if faces and not base.poster:
        old_adj = 0.0
        if base.largest_face > 0.56:
            old_adj = -1.2
        elif 0.10 <= base.largest_face <= 0.42:
            old_adj = 0.52

        primary = max(faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
        largest = float(primary[3] - primary[1])
        face_cx = float((primary[0] + primary[2]) * 0.5)
        face_cy = float((primary[1] + primary[3]) * 0.5)

        new_adj = 0.0
        if largest > 0.56:
            new_adj = -1.2
            if "脸部特写过近" not in reasons:
                reasons.append("脸部特写过近")
        elif 0.10 <= largest <= 0.45:
            new_adj = 0.48
        base_score = base_score - old_adj + new_adj

    return dc_replace(
        base,
        score=base_score,
        base_score=base_score,
        reasons=reasons,
        largest_face=largest,
        face_cx=face_cx,
        face_cy=face_cy,
        face_count=face_count,
        slit_fit=slit_fit,
        slant_fit=slant_fit,
        surround_fit=surround_fit,
        eye_fit=eye_fit,
    )


# 向后兼容别名
attach_eye_fit = attach_crop_fits


def assess_base(image, key=None, requested=None, native=None) -> Assessment:
    """
    提取与封面风格无关的基础画质指标、零瑕疵整图检测特征与 8×8 视觉结构指纹。
    同一候选图只需运行一次，即可在 12 款整图风格之间毫秒级复用。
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

    # 轻量 256px 强匹配人脸检测
    largest = 0.0
    face_cx: Optional[float] = None
    face_cy: Optional[float] = None
    faces = []
    try:
        scale_det = min(1.0, FACE_WIDTH / float(max(small.width, small.height, 1)))
        thumb_w = max(1, int(round(small.width * scale_det)))
        thumb_h = max(1, int(round(small.height * scale_det)))
        thumb = small.resize((thumb_w, thumb_h), Image.Resampling.BILINEAR) if scale_det < 0.999 else small
        faces = detect_faces(thumb, key, strong_only=True)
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

    score, reasons = (POSTER_BONUS if poster else 0.0), []
    long_side = _resolution(image, requested, native)
    if long_side:
        bad, meh = LOW_RESOLUTION[0 if poster else 1]
        if long_side < bad:
            score -= 1.0
            reasons.append(f"分辨率低（{int(long_side)}px）")
        elif long_side < meh:
            score -= 0.3 * (meh - long_side) / float(meh - bad)

    if letterbox >= 0.14:
        score -= 1.25
        reasons.append("带黑边")

    if colorfulness < 14:
        score -= 0.65
        reasons.append("颜色寡淡")
    elif colorfulness < 24:
        score -= (24 - colorfulness) / 10.0 * 0.4
    elif colorfulness > 38:
        score += min(0.36, 0.16 + (min(colorfulness, 82.0) - 38.0) / 110.0)
        if (not poster) and colorfulness > 96.0 and sat_p80 > 0.78:
            score -= 0.38

    if brightness < 38:
        score -= 3.0
        reasons.append("太暗")
    elif brightness < 62:
        score -= (62 - brightness) / 24.0 * 1.5
        reasons.append("偏暗")
    elif brightness > 205:
        score -= 0.75
        reasons.append("底色太白")

    if blown_white > 0.32 and not poster:
        score -= 0.65
        reasons.append("大面积过曝发白")

    if dark_frac > 0.54 and brightness < 74.0 and not poster:
        score -= 0.62
        reasons.append("暗场占比过大")

    if highlights < 90 and brightness >= 38:
        score -= 0.5
        reasons.append("没有亮部")

    if contrast < 28 and brightness >= 38:
        score -= 0.65
        reasons.append("发灰")
    elif contrast < 34:
        score -= (34 - contrast) / 6.0 * 0.3
    elif contrast >= 52 and dynamic_range >= 150 and letterbox < 0.14:
        score += 0.18

    if dynamic_range < 75 and brightness >= 38:
        score -= 0.45
        if "发灰" not in reasons:
            reasons.append("层次偏平")

    # 区分「真大光圈浅景深虚化电影剧照」与「真模糊剧集截图」：不再误杀高 bokeh 电影感剧照！
    is_cinematic_bokeh = (not poster) and (bokeh_ratio >= 1.48) and (focal_sharpness >= 220.0)
    if is_cinematic_bokeh:
        score += 0.36
    elif sharpness < 260:
        score -= 1.6
        reasons.append("不清晰，像剧集截图")
    elif sharpness < 500:
        score -= (500 - sharpness) / 240.0 * 0.8
    elif sharpness > 900:
        score += 0.22

    # 伪高清检测：整图锐度仅来自水印/边框，中央主体实际偏糊（排除真浅景深）
    if (not is_cinematic_bokeh) and interior_sharpness_med < 105.0 and sharpness > 300.0 and (sharpness / max(1.0, interior_sharpness_med)) > 4.8:
        score -= 0.58
        reasons.append("主体偏虚不够通透")

    if garish_flat_bg_frac > 0.16 and not poster:
        score -= 1.45 + min(0.75, (garish_flat_bg_frac - 0.16) * 2.5)
        reasons.append("纯色蓝幕/棚拍背景欠佳")

    # 精准识别全屏或半屏绿屏/青色/黑白代码终端或纯文本界面（兼顾半屏暗影剪影+半屏代码，绝不误伤自然绿树或高清多色动漫！）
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
    if code_screen:
        score -= 2.45
        reasons.append("疑似密集代码或纯文字屏")
    elif text_density > 0.30 and not poster:
        score -= 0.48
        reasons.append("画面文字偏杂")

    if (not poster) and overlay_text_score > 0.25 and bokeh_ratio < 1.05:
        score -= 0.90 + min(0.45, max(0.0, (overlay_text_score - 0.25) * 2.4))
        reasons.append("底部大字或拼贴杂乱")

    if (not poster) and face_count >= 5:
        score -= 0.95
        reasons.append("群像人物过多显杂乱")
    elif (not poster) and face_count == 4:
        score -= 0.38

    # v12 本地算法深度拦截「普通日常照 / 杂乱绿植 / 平光琐碎截图」（不开 AI 也能稳定选出电影级高级横图！）
    if not poster:
        # 1) 暗沉泥灰 / 杂乱暗绿褐灌木类日常抓拍（放过有强主体散景且色彩绚丽的动漫大片）
        if drab_murky_frac >= 0.36 and (bokeh_ratio < 1.25 or luma_p50 < 66.0 or colorfulness < 55.0):
            score -= 0.85 + min(1.25, (drab_murky_frac - 0.34) * 4.5)
            reasons.append("画面暗沉杂乱偏日常")
            if luma_p50 < 60.0 and drab_murky_frac >= 0.38:
                score -= 0.55
        # 1.5) 杂乱碎叶/荷叶灌木类日常花絮照（高密度高频草绿黄绿且无景深虚化）
        if casual_foliage_frac >= 0.17 and bokeh_ratio < 1.32:
            score -= 0.85 + min(0.85, (casual_foliage_frac - 0.17) * 4.2)
            reasons.append("杂乱绿植背景偏日常")
        # 2) 周边背景比主角还杂乱（如凌乱荷叶丛、杂乱餐馆墙面、日常街景，缺少精修封面聚焦感）
        if bokeh_ratio < 0.88:
            score -= 0.55 + min(0.95, (0.88 - bokeh_ratio) * 2.1)
            reasons.append("背景杂乱缺乏主角聚焦")
        if outer_clutter > 0.34 and bokeh_ratio < 1.15:
            score -= 0.72
            if "背景杂乱缺乏主角聚焦" not in reasons:
                reasons.append("四周背景琐碎偏日常")
        # 3) 色调灰蒙平淡 / 室内平光缺乏电影影调层次的剧集截图
        if vivid_pop_frac < 0.14 and colorfulness < 36.0 and bokeh_ratio < 1.35:
            score -= 0.85
            reasons.append("色调平淡偏日常不够亮眼")
        elif vivid_pop_frac < 0.08 and colorfulness < 30.0:
            score -= 0.75
            if "色调平淡偏日常不够亮眼" not in reasons:
                reasons.append("色调平淡偏日常不够亮眼")
        if dynamic_range < 118.0 and contrast < 39.0 and vivid_pop_frac < 0.18 and bokeh_ratio < 1.25:
            score -= 0.68
            reasons.append("平光层次单调偏日常")
        # 4) 精修亮眼电影级封面大片奖励：自然聚光感 + 干净主体散景 + 高级色彩层次
        if (
            (not code_screen)
            and garish_flat_bg_frac <= 0.14
            and studio_white_frac <= 0.18
            and overlay_text_score <= 0.24
            and casual_foliage_frac < 0.16
            and bokeh_ratio >= 1.22
        ):
            if drab_murky_frac < 0.25 and luma_p50 >= 82.0 and vivid_pop_frac >= 0.20:
                score += 0.60 + (0.28 if (color_harmony >= 0.55 or vivid_pop_frac >= 0.34) else 0.0)
            elif drab_murky_frac < 0.14 and vivid_pop_frac >= 0.22:
                score += 0.36
            if vignette_lift >= 10.0 and dynamic_range >= 145.0:
                score += 0.38

    if faces and not poster:
        if largest > 0.56:
            score -= 1.2
            reasons.append("脸部特写过近")
        elif 0.10 <= largest <= 0.42:
            score += 0.48 + (0.14 if face_sharpness >= 260.0 else 0.0)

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
    key_fn: Optional[Callable[[Any], Optional[str]]] = None,
):
    """
    多图闭环 MMR 排布：
    - 单款内部兼顾色相闭环分离、8×8 视觉结构去重、亮度跨度与次槽位偏好；
    - 跨风格预览或批量更新多库时，通过质量优先的软频次衰减（仅在优质池 good 内温和调节，
      绝不因去重而退选低质/瑕疵图），让每一款封面都挑到本款专属最好看且彼此不撞图的代表画面！
    """
    minimum = required if minimum is None else min(minimum, required)
    indexed = list(enumerate(candidates))
    good = [entry for entry in indexed if entry[1][1] is None or entry[1][1].score >= ACCEPT_SCORE]
    rest = [entry for entry in indexed if entry not in good]

    # AI 审美硬底线护栏：
    # - 04/16 裁图款若已完成 AI 裁图成品实审，以【裁图成品评分】为第一硬门槛（>=6.5 分），确保只留裁出来真正好看的图；
    # - 其余横图款以原图 AI 审美评分（>=6.5 分）为硬门槛，杜绝日常照或未送审副图混入。
    def _effective_ai(a: Optional[Assessment]) -> Optional[float]:
        if a is None:
            return None
        if style_index in (4, 16) and a.crop_ai_score is not None:
            return float(a.crop_ai_score)
        return float(a.ai_score) if a.ai_score is not None else None

    if style_index in (4, 16):
        crop_verified_good = [
            entry for entry in good
            if entry[1][1] is not None and (not entry[1][1].poster)
            and entry[1][1].crop_ai_score is not None and entry[1][1].crop_ai_score >= 6.5
        ]
    else:
        crop_verified_good = []

    if len(crop_verified_good) >= minimum:
        verified_set = {entry[0] for entry in crop_verified_good}
        demoted = [entry for entry in good if entry[0] not in verified_set]
        good = crop_verified_good
        rest = demoted + rest
    else:
        ai_verified_good = [
            entry for entry in good
            if entry[1][1] is not None and (not entry[1][1].poster)
            and _effective_ai(entry[1][1]) is not None and _effective_ai(entry[1][1]) >= 6.5
        ]
        if len(ai_verified_good) >= minimum:
            verified_set = {entry[0] for entry in ai_verified_good}
            demoted = [entry for entry in good if entry[0] not in verified_set]
            good = ai_verified_good
            rest = demoted + rest
        else:
            ai_non_rejected = [
                entry for entry in good
                if entry[1][1] is None or _effective_ai(entry[1][1]) is None or _effective_ai(entry[1][1]) >= 6.0
            ]
            if len(ai_non_rejected) >= minimum and len(ai_non_rejected) < len(good):
                keep_set = {entry[0] for entry in ai_non_rejected}
                demoted = [entry for entry in good if entry[0] not in keep_set]
                good = ai_non_rejected
                rest = demoted + rest

    def _entry_key(entry) -> Optional[str]:
        if key_fn is None:
            return None
        try:
            return key_fn(entry[1][0])
        except Exception:
            return None

    def _lead_penalty(entry) -> float:
        if not prior_lead_counts and not prior_any_counts:
            return 0.0
        k = _entry_key(entry)
        if not k:
            return 0.0
        p_lead = int((prior_lead_counts or {}).get(k, 0))
        p_any = int((prior_any_counts or {}).get(k, 0))
        return min(1.05, 0.68 * p_lead) + min(0.28, 0.10 * p_any)

    def _slot_penalty(entry) -> float:
        if not prior_any_counts:
            return 0.0
        k = _entry_key(entry)
        if not k:
            return 0.0
        return min(0.55, 0.20 * int(prior_any_counts.get(k, 0)))

    total_cands = max(8.0, float(len(candidates)))

    def _recency_bonus(entry) -> float:
        if not keep_order:
            return 0.0
        # DateCreated / 入库监控模式：给最新条目温和的新鲜度加分（+0.55 平滑衰减），
        # 既保留“最新入库优先”，又不再盲目把构图平庸/裁脸/撞图的最新项硬塞到封面！
        return 0.55 * max(0.0, 1.0 - (entry[0] / total_cands))

    def by_score(entry):
        assessment = entry[1][1]
        return -((assessment.score if assessment else 0.0) + _recency_bonus(entry))

    top_raw = max(
        ((entry[1][1].score if entry[1][1] else 0.0) + _recency_bonus(entry) for entry in good),
        default=0.0,
    )

    def by_lead_score(entry):
        assessment = entry[1][1]
        base = (assessment.score if assessment else 0.0) + _recency_bonus(entry)
        # 首槽位质量优先护栏：跨款去重只在同一梯队高分大片（top_raw - 1.25 以内）内温和轮换，
        # 绝不让低一档的平庸图因为顶级图被前款用过就反超坐上第 1 槽位！
        tier_guard = -1.0 if base < (top_raw - 1.25) else 0.0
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
