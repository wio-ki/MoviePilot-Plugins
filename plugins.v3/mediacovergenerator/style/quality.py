"""
选图：给候选素材做画质与空间构图深度评估，并为全部 16 款动态封面样式逐一量身定制专属选图算法与多图闭环多样性重排。

只用 numpy 和 Pillow，兼顾速度与准确度：
一、通用美感基线（先筛出真正高清、通透、有光影层次的好图）：
  1. 清晰度与分辨率：过滤低清老图、发糊剧集截图；奖励刀锋清晰的高清剧照/精装海报
  2. 曝光与动态范围：淘汰过暗糊底、大面积过曝发白、灰蒙低对比画面；奖励影院布光层次
  3. 色彩吸引力与主色相：Hasler-Süsstrunk 色彩丰富度 + 肤色降权主色相提取 + 饱和度均值
  4. 空间视觉 DNA（全 numpy 毫秒级提取）：顶部/底部/右侧边幅彩度、四周白边/黑框率、
     拱顶角拥挤度、中央竖带聚焦度、上半部焦点比、微单对焦框局部锐度/曝光、404 透图区亮彩度、
     左下/右下文字与图标避让度、密集文字杂乱度与电影黑边检测

二、16 款动态封面样式「一对一」专属协同选图算法（_SYNERGY_BY_STYLE[1..16]）：
  - 01 序幕（6 条竖幅画廊）：偏爱主体居中偏上、窄竖条切割下依然鲜活辨识的高彩锐图
  - 02 巨幕（全屏电影 + 左下大字 + 右下小窗）：偏爱宽银幕影院大片、左下/右下干净、主角中上/中右
  - 03 404（黑底巨字镂空 + 全屏反转）：强偏爱中央 404 透图区明亮高饱和丰盈且全屏高清的宽图
  - 04 预告（右侧平行四边形斜窗 + 播放键）：偏爱戏剧高饱和、主体居中偏上避开斜边切角与右下播放键
  - 05 环幕（3D 弧形近方卡 + 底部居中标题）：强偏爱上半部视觉聚焦、中上人物、亮度充足防两侧发黑
  - 06 景深（居中大卡 + 后排露出顶部条带）：偏爱宽画幅 + 顶部 24% 色彩饱满亮眼 + 避开左下标题
  - 07 详情（无字主卡 + 底排 4 张小缩略图）：偏爱 16:9 明快大轮廓高对比图，缩成小图依然一眼看清
  - 08 扇面（8 张竖版海报圆弧展开）：偏爱标准 2:3 竖版 + 上半部鲜艳亮眼主角居中偏上 + 强色相跨度
  - 09 百叶（右侧完整海报 + 左侧三色调百叶窗）：偏爱高彩鮮明主色 2:3 海报 + 搭配同条目横图底纹
  - 10 对开（左精确 2:3 满出血海报 + 右大色块）：偏爱精准 2:3 比例、强主色簇、严格零白边零黑框
  - 11 月洞（半圆拱顶壁龛装裱海报）：严格避开拱顶左右切角人物/拥挤画面，偏爱雅致居中构图海报
  - 12 展墙（浅奶白纸墙挂画漫步）：重罚白底/白边海报，强偏爱边界扎实、浓郁版画质感的 2:3 海报
  - 13 焦距（现代微单取景器 + 中央对焦框）：直接考核对焦框局部锐度/曝光 + 光学浅景深虚化 + 左下留白
  - 14 叠影（美术馆 3D 错层牌堆）：偏爱高清强对比 2:3 海报 + 右侧 30% 边幅色彩丰富不空洞
  - 15 胶卷（斜倾 35mm 透光齿孔胶片）：偏爱 1.62+ 宽银幕 + 上下边缘高彩通透（让齿孔绽放流光！）
  - 16 窥视（中央杏仁巨眼窗）：精确杏仁眼几何防切头取景 + 眼窗内局部清晰度与戏剧暗调氛围质检

三、风格感知多图闭环 MMR 排布（rank）：
  - 第 1 张严格锁定该风格综合最高分的王牌神图（决定静态封面和动图首帧）；
  - 后续槽位按风格特化选位（如 14 叠影次卡偏好右侧鲜艳边、06 景深次卡偏好亮彩顶边），
    并在选取末张时闭环校验与首张的色相分离度，确保整圈循环从头到尾绝不撞色！
"""
from dataclasses import dataclass, field
import math
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter

from app.plugins.mediacovergenerator.style.faces import detect_faces

# 选图算法版本标识：迭代打分算法时递增，确保宿主持久化缓存立即刷新不读旧分
QUALITY_ALGO_VERSION = "v2"

# 评估用的尺寸：清晰度和特征检测都和尺寸有关，统一缩到这个宽度再算
ASSESS_WIDTH = 480
# 普通风格快速人脸检测宽度；风格 16 窥视采用更高精度（含侧脸与中景小脸）避免漏检导致切头
FACE_WIDTH = 256
EYE_FACE_WIDTH = 384
# 低于这个分数的图，候选够用时不用
ACCEPT_SCORE = -0.8
# 竖版海报的基础加分
POSTER_BONUS = 0.8
# 背景图到这个分数才算好看：没有毛病，并且至少有一样长处（人物大小合适，或者色彩饱满）。
GOOD_WIDE_SCORE = 0.3
# 动画的背景图：没有明显毛病就用
GOOD_WIDE_SCORE_ANIME = -0.2
# 原图长边低于前一个值算分辨率低，低于后一个值略微扣分：(海报, 横图)
LOW_RESOLUTION = ((600, 900), (960, 1280))
# 宽高比低于这个值算竖版海报
POSTER_ASPECT = 0.9

# 风格 16「窥视」精确杏仁眼几何参数（选图评估与 GazeVeins 渲染共用同一套几何！）
EYE_CX = 0.50
EYE_CY = 0.385
EYE_RX = 0.415
EYE_RY = 0.290
EYE_POW = 1.18
# 眼窗外接裁剪框（在 16:9 画布上的比例，四周带 1.5% 出血避免抗锯齿露缝）
EYE_BOX_FRAC = (0.070, 0.080, 0.930, 0.690)
EYE_BOX_ASPECT = ((EYE_BOX_FRAC[2] - EYE_BOX_FRAC[0]) * 16.0) / ((EYE_BOX_FRAC[3] - EYE_BOX_FRAC[1]) * 9.0)

# 需要极高多图色相分离度的风格（多幅同屏或逐张取色换背景）
_HIGH_DIVERSITY_STYLES = frozenset({1, 5, 6, 8, 9, 10, 11, 12, 14, 15})
_MEDIUM_DIVERSITY_STYLES = frozenset({3, 4, 7, 16})
# 海报风格中对人物位置敏感、值得跑一次轻量 256px 人脸定位的款式
_POSTER_FACE_STYLES = frozenset({8, 11, 14})

_EYE_GRIDS = None


def _get_eye_grids():
    """预计算 64×36 杏仁眼窗精确可见度积分图（全进程仅算一次，耗时 <0.2ms）。"""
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
    safe_m = ((inward >= 0.032) & (np.abs(nx) <= 0.88)).astype(np.float32)
    rim_m = np.clip(raw_m - safe_m, 0.0, 1.0)
    sweet_m = safe_m * np.exp(-(((uu - 0.50) / 0.28) ** 2 + ((vv - 0.50) / 0.32) ** 2))

    def _integral(mat):
        ig = np.zeros((rows + 1, cols + 1), dtype=np.float64)
        ig[1:, 1:] = mat.cumsum(axis=0).cumsum(axis=1)
        return ig

    _EYE_GRIDS = (rows, cols, raw_m, safe_m, rim_m, sweet_m, _integral(raw_m), _integral(safe_m))
    return _EYE_GRIDS


@dataclass
class EyePlacement:
    """风格 16「窥视」最佳杏仁眼窗取景与适配结果。"""
    box: Tuple[float, float, float, float]  # 原图裁剪比例 (x0, y0, x1, y1)
    has_face: bool = False
    head_vis: float = 0.0        # 主角完整头部（含头发与下巴）落在安全眼窗内的比例 (0~1)
    raw_vis: float = 0.0         # 主角完整头部落在可见眼窗内的比例 (0~1)
    eye_vis: float = 0.0         # 主角双眼区域落在安全眼窗内的比例 (0~1)
    head_h_eye: float = 0.0      # 主角头部占眼窗高度的比例（理想 0.28~0.66）
    head_clipped: bool = False   # 是否存在主角或主要配角头部被眼睑拦腰切半
    face_count: int = 0
    eye_brightness: float = 0.0  # 实际眼窗内部像素均亮
    eye_contrast: float = 0.0    # 实际眼窗内部像素对比度
    white_frac: float = 0.0      # 实际眼窗内部过白占比（过滤白底宣传卡片/拼贴图）
    salience_focus: float = 1.0  # 无脸时：眼窗安全核心区与边缘环带的视觉显著度比值
    zoom: float = 1.0
    eye_sharpness: float = 0.0   # 实际眼窗裁切区域内部的拉普拉斯清晰度


def find_best_eye_window(image: Image.Image, key=None, eye_aspect: float = EYE_BOX_ASPECT,
                         faces=None) -> EyePlacement:
    """
    为任意素材寻找最契合「16 · 窥视」杏仁眼窗的最佳裁剪窗口 (x0, y0, x1, y1)，
    确保人物完整头部（含头发与额头）和双眼居中完整呈现、不被弯曲上眼睑切掉半个脑袋！
    选图打分与最终渲染共用此函数，彻底做到「所选即所见、所见不切头」。
    """
    rows, cols, raw_m, safe_m, rim_m, sweet_m, raw_ig, safe_ig = _get_eye_grids()
    w_img, h_img = image.size
    src_aspect = w_img / float(max(1, h_img))
    is_poster = src_aspect < POSTER_ASPECT

    if faces is None:
        tw = min(EYE_FACE_WIDTH, w_img)
        th = max(1, int(round(h_img * tw / float(max(1, w_img)))))
        thumb = image.convert("RGB").resize((tw, th), Image.Resampling.BILINEAR) if tw < w_img else image.convert("RGB")
        try:
            faces = detect_faces(thumb, key, strong_only=False)
        except Exception:
            faces = []

    def _box_mean(ig, u0, v0, u1, v1):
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

    base_w = min(1.0, eye_aspect / max(1e-4, src_aspect))
    base_h = min(1.0, src_aspect / max(1e-4, eye_aspect))

    heads = []
    if faces:
        max_area = max((f[2] - f[0]) * (f[3] - f[1]) for f in faces) or 1e-6
        for x0, y0, x1, y1, _kind in faces:
            fw, fh = x1 - x0, y1 - y0
            area = fw * fh
            weight = (area / max_area) ** 0.75
            if weight < 0.25 and fh < 0.09:
                continue
            hx0 = max(0.0, x0 - fw * 0.28)
            hx1 = min(1.0, x1 + fw * 0.28)
            hy0 = max(0.0, y0 - fh * 0.50)
            hy1 = min(1.0, y1 + fh * 0.22)
            ex0, ex1 = x0 + fw * 0.12, x1 - fw * 0.12
            ey0, ey1 = y0 + fh * 0.22, y0 + fh * 0.52
            heads.append((hx0, hy0, hx1, hy1, ex0, ey0, ex1, ey1, weight))
        heads.sort(key=lambda item: -item[8])
        heads = heads[:4]

    best_box = (0.0, max(0.0, (1.0 - base_h) * 0.35), base_w, min(1.0, max(0.0, (1.0 - base_h) * 0.35) + base_h))
    best_meta = (False, 0.0, 0.0, 0.0, 0.0, False, 1.0)

    if heads:
        zooms = (1.0, 1.12, 1.24) if is_poster else (1.0, 1.08, 1.18, 1.30, 1.44)
        best_obj = -1e9
        for zoom in zooms:
            win_w, win_h = base_w / zoom, base_h / zoom
            max_sx = max(0.0, 1.0 - win_w)
            max_sy = max(0.0, (0.78 if is_poster else 1.0) - win_h)
            xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 13).tolist()
            ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 13).tolist()
            for sx in xs:
                for sy in ys:
                    hx0, hy0, hx1, hy1, ex0, ey0, ex1, ey1, _w0 = heads[0]
                    u0, u1 = (hx0 - sx) / win_w, (hx1 - sx) / win_w
                    v0, v1 = (hy0 - sy) / win_h, (hy1 - sy) / win_h
                    eu0, eu1 = (ex0 - sx) / win_w, (ex1 - sx) / win_w
                    ev0, ev1 = (ey0 - sy) / win_h, (ey1 - sy) / win_h

                    safe_cov = _box_mean(safe_ig, u0, v0, u1, v1)
                    raw_cov = _box_mean(raw_ig, u0, v0, u1, v1)
                    eyes_cov = _box_mean(safe_ig, eu0, ev0, eu1, ev1)
                    head_h = v1 - v0
                    head_cx = (u0 + u1) * 0.5
                    head_cy = (v0 + v1) * 0.5

                    obj = 2.6 * safe_cov + 1.4 * eyes_cov + 0.6 * raw_cov
                    if safe_cov < 0.88:
                        obj -= 3.2 * (0.88 - safe_cov)
                    if raw_cov < 0.94:
                        obj -= 4.0 * (0.94 - raw_cov)
                    if head_h > 0.72:
                        obj -= 2.4 * (head_h - 0.72)
                    elif head_h < 0.24:
                        obj -= 1.2 * (0.24 - head_h)
                    else:
                        obj -= 0.35 * abs(head_h - 0.48)
                    obj -= 0.72 * abs(head_cx - 0.50) + 0.55 * abs(head_cy - 0.48)
                    obj -= 0.22 * (zoom - 1.0)

                    any_clipped = (safe_cov < 0.82 or raw_cov < 0.90 or eyes_cov < 0.88)
                    for ohx0, ohy0, ohx1, ohy1, _oex0, _oey0, _oex1, _oey1, ow in heads[1:]:
                        ou0, ou1 = (ohx0 - sx) / win_w, (ohx1 - sx) / win_w
                        ov0, ov1 = (ohy0 - sy) / win_h, (ohy1 - sy) / win_h
                        o_safe = _box_mean(safe_ig, ou0, ov0, ou1, ov1)
                        o_raw = _box_mean(raw_ig, ou0, ov0, ou1, ov1)
                        if o_safe >= 0.84:
                            obj += 0.65 * ow
                        elif o_raw <= 0.08:
                            pass
                        else:
                            obj -= 1.65 * ow
                            if ow >= 0.45:
                                any_clipped = True

                    if obj > best_obj:
                        best_obj = obj
                        best_box = (sx, sy, sx + win_w, sy + win_h)
                        best_meta = (True, safe_cov, raw_cov, eyes_cov, head_h, any_clipped, zoom)
    else:
        sm_s = image.convert("RGB").resize((96, 54), Image.Resampling.BILINEAR)
        hsv = np.asarray(sm_s.convert("HSV"), dtype=np.float32) / 255.0
        val, sat = hsv[..., 2], hsv[..., 1]
        gx = np.abs(np.diff(val, axis=1, prepend=val[:, :1]))
        gy = np.abs(np.diff(val, axis=0, prepend=val[:1, :]))
        sal = gx + gy + sat * 0.20
        sh, sw = sal.shape
        y_bias = np.linspace(1.22, 0.72, sh, dtype=np.float32)[:, None]
        sal = sal * y_bias
        if is_poster:
            sal[int(sh * 0.72):, :] *= 0.25

        best_obj = -1e9
        for zoom in (1.0, 1.12, 1.24):
            win_w, win_h = base_w / zoom, base_h / zoom
            max_sx = max(0.0, 1.0 - win_w)
            max_sy = max(0.0, (0.78 if is_poster else 1.0) - win_h)
            xs = [0.0] if max_sx < 1e-3 else np.linspace(0.0, max_sx, 9).tolist()
            ys = [0.0] if max_sy < 1e-3 else np.linspace(0.0, max_sy, 9).tolist()
            for sx in xs:
                for sy in ys:
                    ix0, ix1 = int(round(sx * sw)), max(int(round(sx * sw)) + 1, int(round((sx + win_w) * sw)))
                    iy0, iy1 = int(round(sy * sh)), max(int(round(sy * sh)) + 1, int(round((sy + win_h) * sh)))
                    patch = Image.fromarray(np.clip(sal[iy0:iy1, ix0:ix1] * 255.0, 0, 255).astype(np.uint8), mode="L")
                    p_grid = np.asarray(patch.resize((cols, rows), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                    in_sweet = float((p_grid * sweet_m).sum() / max(1e-4, sweet_m.sum()))
                    on_rim = float((p_grid * rim_m).sum() / max(1e-4, rim_m.sum()))
                    obj = in_sweet - 0.45 * on_rim - 0.08 * (zoom - 1.0) - 0.06 * sy
                    if obj > best_obj:
                        best_obj = obj
                        best_box = (sx, sy, sx + win_w, sy + win_h)
                        best_meta = (False, 0.0, 0.0, 0.0, 0.0, False, zoom)

    crop_px = (
        best_box[0] * w_img, best_box[1] * h_img,
        best_box[2] * w_img, best_box[3] * h_img,
    )
    eye_patch = image.convert("RGB").resize((cols, rows), Image.Resampling.BILINEAR, box=crop_px)
    ep_rgb = np.asarray(eye_patch, dtype=np.float32)
    ep_luma = ep_rgb[..., 0] * 0.2126 + ep_rgb[..., 1] * 0.7152 + ep_rgb[..., 2] * 0.0722
    raw_bool = raw_m > 0.5
    eye_pixels = ep_luma[raw_bool]
    eye_brightness = float(eye_pixels.mean()) if eye_pixels.size else 0.0
    eye_contrast = float(eye_pixels.std()) if eye_pixels.size else 0.0
    white_frac = float((eye_pixels >= 225.0).mean()) if eye_pixels.size else 0.0

    # 专门测量落入眼窗内的真实局部清晰度（256×144 灰度拉普拉斯方差），杜绝整图边角锐但主角糊！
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

    has_face, head_vis, raw_vis, eye_vis, head_h_eye, head_clipped, used_zoom = best_meta
    return EyePlacement(
        box=best_box,
        has_face=has_face,
        head_vis=head_vis,
        raw_vis=raw_vis,
        eye_vis=eye_vis,
        head_h_eye=head_h_eye,
        head_clipped=head_clipped,
        face_count=len(heads),
        eye_brightness=eye_brightness,
        eye_contrast=eye_contrast,
        white_frac=white_frac,
        salience_focus=salience_focus,
        zoom=used_zoom,
        eye_sharpness=eye_sharpness,
    )


@dataclass
class Assessment:
    score: float
    reasons: List[str] = field(default_factory=list)
    brightness: float = 0.0
    sharpness: float = 0.0
    largest_face: float = 0.0
    colorfulness: float = 0.0
    poster: bool = False
    # 扩展视觉 DNA（全部带默认值，100% 向后兼容旧调用方与单测）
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
    # v2 16 款逐款定制空间与色彩 DNA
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

    def describe(self):
        return "、".join(self.reasons) if self.reasons else "合适"


def _prepare(image):
    image = image.convert("RGB")
    width = ASSESS_WIDTH
    if image.width / float(max(1, image.height)) < POSTER_ASPECT:
        width = max(1, int(round(ASSESS_WIDTH * image.width / float(image.height))))
    if image.width != width:
        height = max(1, int(round(image.height * width / float(image.width))))
        image = image.resize((width, height), Image.Resampling.BILINEAR)
    return image


def _resolution(image, requested, native):
    """原图的长边。不知道原图尺寸时，下载的小图比请求的尺寸还小，说明原图就这么大。"""
    if native and min(native) > 0:
        return max(native)
    if requested and max(image.size) < requested * 0.96:
        return max(image.size)
    return None


def _region_colorfulness(rgb_patch: np.ndarray) -> float:
    """计算局部 RGB 区域的 Hasler-Süsstrunk 色彩丰富度。"""
    if rgb_patch.size == 0:
        return 0.0
    rg = rgb_patch[..., 0] - rgb_patch[..., 1]
    yb = (rgb_patch[..., 0] + rgb_patch[..., 1]) * 0.5 - rgb_patch[..., 2]
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _dominant_hue(image) -> Optional[float]:
    """提取图像鲜明主色相（0~360°），肤色降权；近乎黑白灰返回 None。"""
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
    """检测横图上下（或左右）对称的纯黑电影压条（Letterbox / Pillarbox），返回黑边占比。"""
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


def _hue_distance(h1: Optional[float], h2: Optional[float]) -> float:
    if h1 is None or h2 is None:
        return 55.0
    diff = abs(h1 - h2) % 360.0
    return min(diff, 360.0 - diff)


# ----------------------------------------------------------------
# 16 款动态封面样式：逐款独立专属选图协同评分函数
# ----------------------------------------------------------------


def _synergy_01_gallery(a: Assessment) -> float:
    """01 序幕：6 条满屏竖幅画廊（宽条 0.60、窄条 0.23），底部压暗幕+标题。"""
    bonus = 0.0
    # 竖条切图最看重中间竖带聚焦度：收窄成 13% 窄条时依然有主角或核心风景
    if a.center_col_focus >= 1.12:
        bonus += min(0.36, (a.center_col_focus - 1.0) * 0.72)
    elif a.center_col_focus < 0.78:
        bonus -= 0.28
    # 人物横向居中、位置偏上（避开底部标题暗幕）
    if a.face_cx is not None and a.face_cy is not None:
        if 0.28 <= a.face_cx <= 0.72 and a.face_cy <= 0.58 and 0.12 <= a.largest_face <= 0.42:
            bonus += 0.48
        elif a.face_cx < 0.16 or a.face_cx > 0.84:
            bonus -= 0.30
        elif a.face_cy > 0.72:
            bonus -= 0.24
    # 6 条并排需要鲜艳通透、不要暗沉发闷
    if a.colorfulness >= 34:
        bonus += 0.28 + min(0.14, (a.colorfulness - 34.0) / 90.0)
    if 66.0 <= a.brightness <= 184.0 and a.contrast >= 44.0:
        bonus += 0.20
    if a.sharpness >= 680:
        bonus += 0.16
    return bonus


def _synergy_02_titan(a: Assessment) -> float:
    """02 巨幕：全屏 16:9 电影大图 + 左下大号粗宋体 + 右下角玻璃小窗。"""
    bonus = 0.0
    if a.aspect >= 1.50:
        bonus += 0.30
    elif a.aspect < 1.15:
        bonus -= 0.32
    if a.sharpness >= 720 and a.contrast >= 46.0 and a.dynamic_range >= 140.0:
        bonus += 0.34
    if a.upper_focus >= 1.02:
        bonus += 0.16
    # 主角位于中上/中右黄金区（同时避开左下大标题与右下玻璃小窗）
    if a.face_cx is not None and a.face_cy is not None:
        if 0.34 <= a.face_cx <= 0.78 and 0.14 <= a.face_cy <= 0.58:
            bonus += 0.46
        elif a.face_cx < 0.30 and a.face_cy > 0.54:
            bonus -= 0.34
    if a.bottom_left_clutter < 0.90:
        bonus += 0.20
    if a.bottom_right_clutter < 1.15:
        bonus += 0.10
    if a.colorfulness >= 30:
        bonus += 0.16
    return bonus


def _synergy_03_notfound(a: Assessment) -> float:
    """03 404：黑底巨大白色镂空 404（中间 0 透图）+ 全屏展开无字大图。"""
    bonus = 0.0
    if a.aspect >= 1.40:
        bonus += 0.22
    # 中央 404 透图区是生命线：暗图融进黑底、死白图融进白字，都要严厉规避！
    if a.stroke_404_luma < 66.0:
        bonus -= 0.95
    elif a.stroke_404_luma > 214.0:
        bonus -= 0.55
    elif 94.0 <= a.stroke_404_luma <= 188.0:
        bonus += 0.48
    if a.stroke_404_sat >= 0.30 and a.colorfulness >= 36.0:
        bonus += 0.44 + min(0.16, (a.colorfulness - 36.0) / 80.0)
    elif a.colorfulness < 20.0:
        bonus -= 0.36
    if a.stroke_404_energy >= 0.96:
        bonus += 0.24
    if a.face_cx is not None and 0.26 <= a.face_cx <= 0.74 and 0.15 <= a.largest_face <= 0.44:
        bonus += 0.36
    return bonus


def _synergy_04_trailer(a: Assessment) -> float:
    """04 预告：右侧平行四边形斜窗（偏方 0.80 比例 + 0.205 斜切）+ 右下圆播放键。"""
    bonus = 0.0
    if a.aspect >= 1.35:
        bonus += 0.20
    # 斜切窗较窄且带斜角：需要主体居中偏上、不要贴着左右边被斜边切脸
    if a.center_col_focus >= 1.04:
        bonus += min(0.32, (a.center_col_focus - 0.96) * 0.65)
    if a.face_cx is not None and a.face_cy is not None:
        if 0.28 <= a.face_cx <= 0.72 and 0.14 <= a.face_cy <= 0.60:
            bonus += 0.46
        elif a.face_cx > 0.74 and a.face_cy > 0.64:
            bonus -= 0.30  # 落在斜窗右下角播放键处
        elif a.face_cx < 0.16 or a.face_cx > 0.84:
            bonus -= 0.26
    if a.colorfulness >= 36.0:
        bonus += 0.32
    if 64.0 <= a.brightness <= 180.0 and a.contrast >= 48.0:
        bonus += 0.24
    if a.sharpness >= 700:
        bonus += 0.16
    return bonus


def _synergy_05_surround(a: Assessment) -> float:
    """05 环幕：3D 弧形巨幕，单卡近方竖比（0.85），底部 35% 压居中大标题与暗幕。"""
    bonus = 0.0
    # 强偏爱上半部视觉焦点，避免底部大标题压脸
    if a.upper_focus >= 1.08:
        bonus += min(0.34, (a.upper_focus - 1.0) * 0.65)
    elif a.upper_focus < 0.82:
        bonus -= 0.24
    if a.center_col_focus >= 1.02:
        bonus += 0.20
    if a.face_cx is not None and a.face_cy is not None:
        if 0.26 <= a.face_cx <= 0.74 and 0.14 <= a.face_cy <= 0.54:
            bonus += 0.48
        elif a.face_cy > 0.62:
            bonus -= 0.36
    # 两侧弧幕会压暗 35%~50%，因此偏爱亮度适中偏亮、色彩鲜明的剧照
    if 74.0 <= a.brightness <= 188.0:
        bonus += 0.24
    elif a.brightness < 54.0:
        bonus -= 0.34
    if a.colorfulness >= 34.0:
        bonus += 0.26
    if a.sharpness >= 680:
        bonus += 0.14
    return bonus


def _synergy_06_depth(a: Assessment) -> float:
    """06 景深：居中 16:9 前大卡（左下标题）+ 后方 2 层露出顶部 14%~22% 条带。"""
    bonus = 0.0
    if a.aspect >= 1.48:
        bonus += 0.26
    # 顶部 24% 色彩鲜活亮眼：叠在后面的卡片露出的顶边才色彩缤纷有纵深层次！
    if a.top_brightness < 28.0:
        bonus -= 0.42
    elif 54.0 <= a.top_brightness <= 198.0 and a.top_colorfulness >= 24.0:
        bonus += 0.38 + min(0.16, (a.top_colorfulness - 24.0) / 70.0)
    if a.face_cx is not None and a.face_cy is not None:
        if 0.32 <= a.face_cx <= 0.78 and 0.16 <= a.face_cy <= 0.62:
            bonus += 0.42
        elif a.face_cx < 0.30 and a.face_cy > 0.58:
            bonus -= 0.32
    if a.bottom_left_clutter < 0.94:
        bonus += 0.18
    if a.sharpness >= 680 and a.contrast >= 44.0:
        bonus += 0.20
    return bonus


def _synergy_07_detail(a: Assessment) -> float:
    """07 详情：左上无字 16:9 主卡（右下播放键）+ 底排 4 张小缩略图。"""
    bonus = 0.0
    if 1.55 <= a.aspect <= 1.95:
        bonus += 0.32
    elif a.aspect >= 1.40:
        bonus += 0.16
    elif a.aspect < 1.15:
        bonus -= 0.30
    # 缩成底排 1/4 宽小缩略图时，高亮度、强对比、饱满色块与低杂乱文字最易辨认
    if 74.0 <= a.brightness <= 186.0 and a.contrast >= 48.0:
        bonus += 0.32
    elif a.brightness < 54.0:
        bonus -= 0.32
    if a.colorfulness >= 34.0:
        bonus += 0.28
    if a.sharpness >= 650:
        bonus += 0.18
    if a.face_cx is not None and a.face_cy is not None:
        if a.face_cx > 0.74 and a.face_cy > 0.66:
            bonus -= 0.28  # 避开主卡右下角圆形播放键
        elif 0.18 <= a.face_cx <= 0.74 and 0.14 <= a.face_cy <= 0.68:
            bonus += 0.32
    if a.text_density > 0.22:
        bonus -= 0.22
    return bonus


def _synergy_08_fan(a: Assessment) -> float:
    """08 扇面：8 张竖版海报（0.68 比例）沿大圆弧展开，左右扇叶倾斜露上半部。"""
    bonus = 0.0
    if 0.60 <= a.aspect <= 0.74:
        bonus += 0.42
    elif 0.54 <= a.aspect <= 0.82:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.45
    # 两侧倾斜海报最显眼的是上半部分，要求顶部色彩明快、不死黑不纯白
    if a.top_brightness < 34.0:
        bonus -= 0.34
    elif 56.0 <= a.top_brightness <= 198.0 and a.top_colorfulness >= 26.0:
        bonus += 0.34
    if a.upper_focus >= 1.00:
        bonus += 0.16
    if a.face_cx is not None and a.face_cy is not None:
        if 0.24 <= a.face_cx <= 0.76 and a.face_cy <= 0.56:
            bonus += 0.32
    if a.colorfulness >= 34.0:
        bonus += 0.28 + min(0.14, (a.colorfulness - 34.0) / 85.0)
    if a.border_blackness >= 0.45:
        bonus -= 0.26
    if a.sharpness >= 620:
        bonus += 0.18
    return bonus


def _synergy_09_lenticular(a: Assessment) -> float:
    """09 百叶：右侧完整竖版海报 + 左侧 OKLCH 三色调立体百叶窗。"""
    bonus = 0.0
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.38
    elif a.aspect > 1.0:
        bonus -= 0.48
    # 百叶窗三色调全靠海报主色相驱动，高彩度鲜明主色尤为关键
    if a.hue is not None and a.colorfulness >= 34.0:
        bonus += 0.38 + min(0.24, (a.colorfulness - 34.0) / 75.0)
    elif a.hue is None or a.colorfulness < 20.0:
        bonus -= 0.38
    # 海报立于深色百叶右侧，亮度适中偏通透更有浮雕质感
    if 64.0 <= a.brightness <= 186.0 and a.contrast >= 46.0:
        bonus += 0.26
    if a.border_blackness >= 0.42:
        bonus -= 0.26
    if a.sharpness >= 650:
        bonus += 0.16
    return bonus


def _synergy_10_diptych(a: Assessment) -> float:
    """10 对开：左侧精确 2:3 满出血海报 + 右侧大片 OKLCH 单色块。"""
    bonus = 0.0
    # 左侧精确贴边 2:3 裁切，比例越接近 0.667 越不裁片名/边缘
    if 0.62 <= a.aspect <= 0.72:
        bonus += 0.44
    elif 0.56 <= a.aspect <= 0.80:
        bonus += 0.22
    elif a.aspect > 1.0:
        bonus -= 0.52
    # 满出血海报接缝最怕自带白边或黑框
    if a.border_whiteness >= 0.26:
        bonus -= 0.46
    elif a.border_whiteness < 0.10:
        bonus += 0.16
    if a.border_blackness >= 0.38:
        bonus -= 0.34
    # 右侧大色块依赖鲜明饱和主色相
    if a.hue is not None and a.colorfulness >= 36.0 and a.saturation_mean >= 0.26:
        bonus += 0.40 + min(0.22, (a.colorfulness - 36.0) / 75.0)
    elif a.hue is None or a.colorfulness < 20.0:
        bonus -= 0.38
    if 56.0 <= a.brightness <= 182.0 and a.contrast >= 46.0:
        bonus += 0.24
    return bonus


def _synergy_11_moongate(a: Assessment) -> float:
    """11 月洞：深色美术馆墙 + 左侧顶天半圆拱龛装裱海报。"""
    bonus = 0.0
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.38
    elif a.aspect > 1.0:
        bonus -= 0.48
    # 核心：半圆拱顶会裁掉左上/右上拱角！偏好主体居中、拱角清净的海报
    if a.arch_corner_busy < 0.96 and a.center_col_focus >= 1.02:
        bonus += 0.36
    elif a.arch_corner_busy > 1.38:
        bonus -= 0.32
    if a.face_cx is not None and a.face_cy is not None:
        if 0.24 <= a.face_cx <= 0.76 and 0.20 <= a.face_cy <= 0.64:
            bonus += 0.38
        elif (a.face_cx < 0.20 or a.face_cx > 0.80) and a.face_cy < 0.34:
            bonus -= 0.52  # 人物贴近半圆拱顶切角，极易削头！
    # 美术馆壁龛偏爱深邃典雅色调，避免惨白刺眼海报破坏氛围
    if 54.0 <= a.brightness <= 172.0 and a.contrast >= 46.0:
        bonus += 0.26
    elif a.brightness > 192.0 or a.border_whiteness > 0.32:
        bonus -= 0.34
    if a.hue is not None and a.colorfulness >= 30.0:
        bonus += 0.28
    return bonus


def _synergy_12_hanging(a: Assessment) -> float:
    """12 展墙：极浅奶白纸墙（L=0.96）上悬挂装裱海报缓缓漫步。"""
    bonus = 0.0
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.38
    elif a.aspect > 1.0:
        bonus -= 0.48
    # 核心：浅奶白纸墙上最怕白底/白边海报融进墙里看不出画框！
    if a.border_whiteness >= 0.32:
        bonus -= 0.72
        if "白边易融进浅色展墙" not in a.reasons:
            a.reasons.append("白边易融进浅色展墙")
    elif a.border_whiteness >= 0.18:
        bonus -= 0.32
    elif a.border_whiteness < 0.08:
        bonus += 0.32
    if a.brightness > 186.0:
        bonus -= 0.45
    elif 52.0 <= a.brightness <= 162.0 and a.contrast >= 48.0:
        bonus += 0.32
    # 浓郁版画色彩 + 刀锋清晰度，在浅纸墙上像美术馆典藏版画一样跳脱
    if a.hue is not None and a.colorfulness >= 34.0:
        bonus += 0.34 + min(0.18, (a.colorfulness - 34.0) / 80.0)
    elif a.hue is None or a.colorfulness < 20.0:
        bonus -= 0.32
    if a.sharpness >= 680:
        bonus += 0.18
    return bonus


def _synergy_13_aperture(a: Assessment) -> float:
    """13 焦距：现代微单取景器 + 正中央四角对焦框 + 左下标题。"""
    bonus = 0.0
    if a.aspect >= 1.48:
        bonus += 0.28
    elif a.aspect < 1.15:
        bonus -= 0.32
    # 直接考核中央微单对焦框内的局部清晰度与曝光层次！
    if a.reticle_sharpness >= 750.0:
        bonus += 0.36
    elif a.reticle_sharpness < 220.0:
        bonus -= 0.48
    if a.reticle_brightness < 38.0 or a.reticle_brightness > 224.0:
        bonus -= 0.42  # 对焦框框住死黑或纯白墙，失去合焦焦点感
    elif 58.0 <= a.reticle_brightness <= 184.0 and a.reticle_contrast >= 36.0:
        bonus += 0.28
    # 光学浅景深虚化（中心锐、周边柔），自带微单大光圈大片感
    if a.bokeh_ratio >= 1.16:
        bonus += min(0.42, (a.bokeh_ratio - 1.04) * 0.52)
    if a.sharpness >= 800:
        bonus += 0.24
    # 主角稳落对焦框与中右视野（避开左下标题）
    if a.face_cx is not None and a.face_cy is not None:
        if 0.32 <= a.face_cx <= 0.74 and 0.18 <= a.face_cy <= 0.64:
            bonus += 0.46
        elif a.face_cx < 0.28 and a.face_cy > 0.56:
            bonus -= 0.30
    if a.bottom_left_clutter < 0.92:
        bonus += 0.18
    return bonus


def _synergy_14_layercard(a: Assessment) -> float:
    """14 叠影：美术馆深色展墙 + 右侧三张旋转错层精装海报（后 2 张露右侧 28% 边幅）。"""
    bonus = 0.0
    if 0.58 <= a.aspect <= 0.76:
        bonus += 0.40
    elif a.aspect > 1.0:
        bonus -= 0.48
    if a.sharpness >= 700 and a.contrast >= 50.0:
        bonus += 0.34
    if a.hue is not None and a.colorfulness >= 34.0:
        bonus += 0.34 + min(0.18, (a.colorfulness - 34.0) / 80.0)
    elif a.hue is None or a.colorfulness < 20.0:
        bonus -= 0.34
    # 右侧 30% 边幅有色彩与细节：保证层叠露边光彩夺目、不露黑边白边
    if a.right_edge_color >= 24.0 and a.right_edge_energy >= 0.78:
        bonus += 0.28
    elif a.right_edge_color < 10.0 and a.right_edge_energy < 0.55:
        bonus -= 0.26
    if a.face_cx is not None and a.face_cy is not None:
        if 0.24 <= a.face_cx <= 0.76 and a.face_cy <= 0.58:
            bonus += 0.30
    if 58.0 <= a.brightness <= 182.0:
        bonus += 0.20
    return bonus


def _synergy_15_filmstrip(a: Assessment) -> float:
    """15 胶卷：-7.5° 斜倾 35mm 胶片带（1.62 宽银幕）+ 上下镂空齿孔透出虚化彩光。"""
    bonus = 0.0
    if 1.50 <= a.aspect <= 2.35:
        bonus += 0.36
    elif a.aspect < 1.15:
        bonus -= 0.38
    # 核心：上下双排镂空齿孔的流光来自画面上下边缘虚化！上下边缘彩色通透才惊艳
    edge_color = (a.top_colorfulness + a.bottom_colorfulness) * 0.5
    edge_bright = (a.top_brightness + a.bottom_brightness) * 0.5
    if edge_bright < 26.0:
        bonus -= 0.44  # 上下边死黑，齿孔漆黑一片失去透光灵魂
    elif 50.0 <= edge_bright <= 195.0 and edge_color >= 26.0:
        bonus += 0.40 + min(0.18, (edge_color - 26.0) / 70.0)
    if a.colorfulness >= 36.0:
        bonus += 0.32 + min(0.16, (a.colorfulness - 36.0) / 75.0)
    if a.dynamic_range >= 145.0 and 66.0 <= a.brightness <= 180.0 and a.contrast >= 44.0:
        bonus += 0.24
    if a.sharpness >= 650:
        bonus += 0.16
    return bonus


def _synergy_16_gaze(a: Assessment) -> float:
    """16 窥视：漆黑血脉深渊 + 中央杏仁巨眼窗（精确防切头几何 + 眼窗局部清晰度与戏剧暗调）。"""
    bonus = 0.0
    ef = a.eye_fit
    if a.aspect >= 1.35:
        bonus += 0.22
    elif a.aspect < 0.9:
        bonus -= 0.36

    if ef is not None:
        if ef.eye_brightness < 44.0:
            bonus -= 0.95
            if "眼窗内过暗" not in a.reasons:
                a.reasons.append("眼窗内过暗")
        elif ef.eye_brightness > 162.0 or ef.white_frac > 0.18:
            bonus -= 0.95
            if "眼窗过亮发白" not in a.reasons:
                a.reasons.append("眼窗过亮发白")
        elif ef.eye_brightness > 146.0 or ef.white_frac > 0.11:
            bonus -= 0.40
        elif 54.0 <= ef.eye_brightness <= 136.0 and ef.eye_contrast >= 42.0:
            bonus += 0.58
        if ef.eye_contrast < 30.0:
            bonus -= 0.55

        # 眼窗局部清晰度质检：杜绝整图锐但落进眼眶的脸糊掉
        if ef.eye_sharpness > 0.0:
            if ef.eye_sharpness < 220.0:
                bonus -= 0.80
                if "眼窗内不够清晰" not in a.reasons:
                    a.reasons.append("眼窗内不够清晰")
            elif ef.eye_sharpness >= 750.0:
                bonus += 0.28

        if ef.has_face:
            if (not ef.head_clipped) and ef.head_vis >= 0.90 and ef.eye_vis >= 0.95:
                if 0.28 <= ef.head_h_eye <= 0.66:
                    bonus += 1.90
                elif 0.18 <= ef.head_h_eye <= 0.74:
                    bonus += 1.28
                else:
                    bonus += 0.45
            elif (not ef.head_clipped) and ef.head_vis >= 0.82 and ef.eye_vis >= 0.90:
                bonus += 0.98
            else:
                bonus -= 1.90
                if "人物头部易被眼眶遮挡" not in a.reasons:
                    a.reasons.append("人物头部易被眼眶遮挡")
            if ef.head_h_eye > 0.78:
                bonus -= 0.95
                if "脸部过大难以完整入眼" not in a.reasons:
                    a.reasons.append("脸部过大难以完整入眼")
            if ef.zoom > 1.28:
                bonus -= 0.22 * (ef.zoom - 1.28)
        else:
            if ef.salience_focus >= 1.25:
                bonus += 0.26
            elif ef.salience_focus < 0.95:
                bonus -= 0.65
                if "眼窗缺少居中主体" not in a.reasons:
                    a.reasons.append("眼窗缺少居中主体")
    if a.colorfulness >= 30.0:
        bonus += 0.16
    return bonus


_SYNERGY_BY_STYLE: Dict[int, Callable[[Assessment], float]] = {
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
    """
    计算单张素材与指定封面风格（1–16 逐款独立定制）的「1 + 1 > 2」协同适配分。
    绝不把烂图抬成好图，而是让最契合该款式几何构图、光影与视觉语言的好图精准脱颖而出！
    """
    if not style_index:
        return 0.0
    if a.letterbox >= 0.14:
        return -0.35
    scorer = _SYNERGY_BY_STYLE.get(int(style_index))
    if scorer is None:
        return 0.0
    return float(scorer(a))


def assess(image, key=None, requested=None, native=None, style_index: Optional[int] = None) -> Assessment:
    """
    给素材打分，越高越适合做封面。
    requested 是下载这张小图时请求的最大边长，native 是媒体服务器报告的原图 (宽, 高)，
    style_index 是当前封面风格编号（1–16，可选）；传入时叠加该款式的专属构图/光影协同加分。
    """
    small = _prepare(image)
    rgb = np.asarray(small, dtype=np.float32)
    h, w = rgb.shape[:2]
    luma = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
    brightness = float(luma.mean())
    p05, highlights, p95 = [float(v) for v in np.percentile(luma, (5, 90, 95))]
    dynamic_range = p95 - p05
    blown_white = float((luma >= 246.0).mean())

    hsv_small = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
    sat_map = hsv_small[..., 1]
    saturation_mean = float(sat_map.mean())

    gray = small.convert("L")
    laplace = np.asarray(
        gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    sharpness = float(laplace.var())
    abs_lap = np.abs(laplace)
    global_energy = max(1.0, float(abs_lap.mean()))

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
    center_focus = center_energy / max(1.0, outer_energy)
    bokeh_ratio = center_sharp / max(12.0, outer_sharp)

    # 16 款专属空间视觉 DNA（全向量化 numpy，< 2ms）
    bl_energy = float(abs_lap[int(h * 0.56):, :int(w * 0.46)].mean()) if h > 10 and w > 10 else center_energy
    bottom_left_clutter = bl_energy / global_energy
    br_energy = float(abs_lap[int(h * 0.64):, int(w * 0.72):].mean()) if h > 10 and w > 10 else center_energy
    bottom_right_clutter = br_energy / global_energy

    top_h = max(2, int(h * 0.24))
    bot_y = min(h - 2, int(h * 0.76))
    top_colorfulness = _region_colorfulness(rgb[:top_h, :])
    top_brightness = float(luma[:top_h, :].mean())
    bottom_colorfulness = _region_colorfulness(rgb[bot_y:, :])
    bottom_brightness = float(luma[bot_y:, :].mean())

    right_x = min(w - 2, int(w * 0.70))
    right_edge_energy = float(abs_lap[:, right_x:].mean()) / global_energy
    right_edge_color = _region_colorfulness(rgb[:, right_x:])

    # 四周 6% 边框白边/黑框检测（展墙/对开/月洞/扇面防白边黑框）
    bw_px = max(2, int(w * 0.06))
    bh_px = max(2, int(h * 0.06))
    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[:bh_px, :] = True
    border_mask[h - bh_px:, :] = True
    border_mask[:, :bw_px] = True
    border_mask[:, w - bw_px:] = True
    border_luma = luma[border_mask]
    border_whiteness = float((border_luma >= 232.0).mean()) if border_luma.size else 0.0
    border_blackness = float((border_luma <= 18.0).mean()) if border_luma.size else 0.0

    # 上半部聚焦度 & 中央竖带聚焦度
    mid_y = max(2, int(h * 0.58))
    upper_e = float(abs_lap[:mid_y, :].mean())
    lower_e = float(abs_lap[mid_y:, :].mean()) if mid_y < h else upper_e
    upper_focus = upper_e / max(1.0, lower_e)

    col_x0, col_x1 = int(w * 0.28), max(int(w * 0.28) + 1, int(w * 0.72))
    col_in_e = float(abs_lap[:, col_x0:col_x1].mean())
    col_out_e = float(
        (abs_lap[:, :col_x0].sum() + abs_lap[:, col_x1:].sum()) / max(1, h * (w - (col_x1 - col_x0)))
    ) if (w - (col_x1 - col_x0)) > 0 else col_in_e
    center_col_focus = col_in_e / max(1.0, col_out_e)

    # 11 月洞半圆拱顶左右角拥挤度
    ah, aw = max(2, int(h * 0.24)), max(2, int(w * 0.24))
    arch_corner_e = float((abs_lap[:ah, :aw].mean() + abs_lap[:ah, w - aw:].mean()) * 0.5)
    arch_mid_e = float(abs_lap[ah:min(h, int(h * 0.68)), aw:max(aw + 1, w - aw)].mean()) if h > ah + 2 else global_energy
    arch_corner_busy = arch_corner_e / max(1.0, arch_mid_e)

    # 13 焦距正中央微单四角对焦框（x∈[0.33,0.67], y∈[0.35,0.61]）
    rx0, rx1 = int(w * 0.33), max(int(w * 0.33) + 2, int(w * 0.67))
    ry0, ry1 = int(h * 0.35), max(int(h * 0.35) + 2, int(h * 0.61))
    reticle_sharpness = float(laplace[ry0:ry1, rx0:rx1].var())
    reticle_luma = luma[ry0:ry1, rx0:rx1]
    reticle_brightness = float(reticle_luma.mean())
    reticle_contrast = float(reticle_luma.std())

    # 03 404 中央巨字透图区（x∈[0.18,0.82], y∈[0.18,0.68]）
    sx0, sx1 = int(w * 0.18), max(int(w * 0.18) + 2, int(w * 0.82))
    sy0, sy1 = int(h * 0.18), max(int(h * 0.18) + 2, int(h * 0.68))
    stroke_404_luma = float(luma[sy0:sy1, sx0:sx1].mean())
    stroke_404_sat = float(sat_map[sy0:sy1, sx0:sx1].mean())
    stroke_404_energy = float(abs_lap[sy0:sy1, sx0:sx1].mean()) / global_energy

    # 轻量密集文字/字幕纹理比例（高频细碎双极高对比点密度）
    text_density = float(((abs_lap > 36.0) & (sat_map < 0.22)).mean())

    colorfulness = _region_colorfulness(rgb)
    hue = _dominant_hue(small)
    aspect = image.width / float(max(1, image.height))
    poster = aspect < POSTER_ASPECT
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
        score += min(0.42, 0.20 + (colorfulness - 38.0) / 90.0)

    if brightness < 38:
        score -= 3.0
        reasons.append("太暗")
    elif brightness < 62:
        score -= (62 - brightness) / 24.0 * 1.5
        reasons.append("偏暗")
    elif brightness > 205:
        score -= 0.65
        reasons.append("底色太白")

    if blown_white > 0.36 and not poster:
        score -= 0.60
        reasons.append("大面积过曝发白")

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

    if sharpness < 260:
        score -= 1.6
        reasons.append("不清晰，像剧集截图")
    elif sharpness < 500:
        score -= (500 - sharpness) / 240.0 * 0.8
    elif sharpness > 900:
        score += 0.22

    if text_density > 0.30 and not poster:
        score -= 0.45
        reasons.append("画面文字偏杂")

    largest = 0.0
    face_cx: Optional[float] = None
    face_cy: Optional[float] = None
    faces = []
    eye_fit: Optional[EyePlacement] = None

    if style_index == 16:
        scale_det = min(1.0, EYE_FACE_WIDTH / float(max(small.width, small.height, 1)))
        fw_det = max(1, int(round(small.width * scale_det)))
        fh_det = max(1, int(round(small.height * scale_det)))
        thumb = small.resize((fw_det, fh_det), Image.Resampling.BILINEAR) if scale_det < 0.999 else small
        try:
            faces = detect_faces(thumb, key, strong_only=False)
        except Exception:
            faces = []
        eye_fit = find_best_eye_window(small, key=key, faces=faces)
        if faces:
            primary = max(faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
            largest = float(primary[3] - primary[1])
            face_cx = float((primary[0] + primary[2]) * 0.5)
            face_cy = float((primary[1] + primary[3]) * 0.5)
            if not poster and largest > 0.56:
                score -= 1.2
                reasons.append("脸部特写过近")
            elif not poster and 0.10 <= largest <= 0.45:
                score += 0.48
    elif (not poster) or (style_index in _POSTER_FACE_STYLES):
        try:
            scale_det = min(1.0, FACE_WIDTH / float(max(small.width, small.height, 1)))
            thumb_w = max(1, int(round(small.width * scale_det)))
            thumb_h = max(1, int(round(small.height * scale_det)))
            thumb = small.resize((thumb_w, thumb_h), Image.Resampling.BILINEAR) if scale_det < 0.999 else small
            faces = detect_faces(thumb, key, strong_only=True)
        except Exception:
            faces = []
        if faces:
            primary = max(faces, key=lambda f: (f[3] - f[1]) * (f[2] - f[0]))
            largest = float(primary[3] - primary[1])
            face_cx = float((primary[0] + primary[2]) * 0.5)
            face_cy = float((primary[1] + primary[3]) * 0.5)
            if not poster:
                if largest > 0.56:
                    score -= 1.2
                    reasons.append("脸部特写过近")
                elif 0.10 <= largest <= 0.42:
                    score += 0.52

    base_score = float(score)
    result = Assessment(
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
        eye_fit=eye_fit,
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
    )
    if style_index is not None:
        result.score = base_score + style_synergy(result, style_index)
    return result


def _slot_bonus(a: Assessment, style_index: Optional[int], slot_pos: int) -> float:
    """针对特定风格的次级槽位（第 2、3… 张）施加轻微构图特化加权。"""
    if style_index == 14 and slot_pos in (1, 2):
        # 14 叠影后排两张卡露出右侧 28% 边幅：偏爱右侧色彩饱满、线条鲜明的卡片
        return min(0.24, max(0.0, (a.right_edge_color - 18.0) / 90.0))
    if style_index == 6 and slot_pos in (1, 2):
        # 06 景深后排两张卡露出顶部 15%~22% 条带：偏爱顶部色彩鲜亮有层次的画面
        if a.top_brightness >= 48.0:
            return min(0.24, max(0.0, (a.top_colorfulness - 20.0) / 85.0))
    if style_index == 8 and slot_pos >= 1:
        # 08 扇面两侧倾斜卡片主看上半部彩度
        if a.top_brightness >= 50.0:
            return min(0.18, max(0.0, (a.top_colorfulness - 22.0) / 95.0))
    return 0.0


def rank(candidates, required, keep_order=False, minimum=None, style_index: Optional[int] = None):
    """
    candidates 是 [(条目, Assessment 或 None)]，没有评估结果的当作合格。
    - 最多选 required 个合格的；合格的不到 minimum 个时，才用分数最高的不合格图补到 minimum。
    - keep_order=True：保持原有先后顺序（如按入库时间排序）。
    - keep_order=False：
        第 1 张严格锁定综合最高分（确保静态封面和动图首帧最惊艳！）；
        第 2~required 张结合「综合画质风格分 + 相邻/全集闭环色相分离度（MMR）+ 风格次槽位偏好」挑选，
        选取末张时兼顾与首张的闭环色差，让整圈循环从头到尾层次分明、绝不撞色！
    """
    minimum = required if minimum is None else min(minimum, required)
    indexed = list(enumerate(candidates))
    good = [entry for entry in indexed if entry[1][1] is None or entry[1][1].score >= ACCEPT_SCORE]
    rest = [entry for entry in indexed if entry not in good]

    def by_score(entry):
        assessment = entry[1][1]
        return -(assessment.score if assessment else 0.0)

    if keep_order:
        chosen = good[:required]
    elif len(good) <= 1 or required <= 1:
        chosen = sorted(good, key=by_score)[:required]
    else:
        pool = sorted(good, key=by_score)
        chosen = [pool.pop(0)]
        if style_index in _HIGH_DIVERSITY_STYLES:
            div_w, dup_pen, adj_w = 0.66, 0.52, 0.24
        elif style_index in _MEDIUM_DIVERSITY_STYLES:
            div_w, dup_pen, adj_w = 0.44, 0.30, 0.16
        else:
            div_w, dup_pen, adj_w = 0.36, 0.24, 0.12

        while pool and len(chosen) < required:
            slot_pos = len(chosen)
            closing_slot = (slot_pos == required - 1) and (required >= 3)
            prev_a = chosen[-1][1][1]
            first_a = chosen[0][1][1]
            best_idx = 0
            best_val = -1e9
            for idx, entry in enumerate(pool):
                a = entry[1][1]
                q = a.score if a is not None else 0.0
                if a is None:
                    val = q
                else:
                    hue_dists = []
                    luma_dists = []
                    for sel in chosen:
                        sa = sel[1][1]
                        if sa is not None:
                            hue_dists.append(_hue_distance(a.hue, sa.hue))
                            luma_dists.append(abs(a.brightness - sa.brightness))
                    min_dh = min(hue_dists) if hue_dists else 90.0
                    min_dl = min(luma_dists) if luma_dists else 40.0

                    if min_dh < 26.0 and a.hue is not None:
                        hue_bonus = -dup_pen * (1.0 - min_dh / 26.0)
                    else:
                        hue_bonus = min(1.0, min_dh / 62.0) * div_w

                    # 额外奖励与紧邻前一张（以及末张与首张闭环）色相明显拉开
                    adj_bonus = 0.0
                    if prev_a is not None:
                        dh_prev = _hue_distance(a.hue, prev_a.hue)
                        if dh_prev < 32.0 and a.hue is not None and prev_a.hue is not None:
                            adj_bonus -= adj_w * (1.0 - dh_prev / 32.0)
                        else:
                            adj_bonus += min(1.0, dh_prev / 70.0) * adj_w * 0.65
                    if closing_slot and first_a is not None:
                        dh_close = _hue_distance(a.hue, first_a.hue)
                        if dh_close < 36.0 and a.hue is not None and first_a.hue is not None:
                            adj_bonus -= adj_w * 0.9 * (1.0 - dh_close / 36.0)

                    luma_bonus = min(0.18, (min_dl / 80.0) * 0.18)
                    slot_extra = _slot_bonus(a, style_index, slot_pos)
                    val = q + hue_bonus + adj_bonus + luma_bonus + slot_extra
                if val > best_val:
                    best_val = val
                    best_idx = idx
            chosen.append(pool.pop(best_idx))

    if len(chosen) < minimum:
        chosen += sorted(rest, key=by_score)[:minimum - len(chosen)]
    if keep_order:
        chosen.sort(key=lambda entry: entry[0])
    chosen_ids = {entry[0] for entry in chosen}
    skipped = [entry[1] for entry in indexed if entry[0] not in chosen_ids]
    return [entry[1] for entry in chosen], skipped
