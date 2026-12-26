"""
v25 用户真实审美校准核心引擎（基于 3,360 条人工评审 + 55 个手动裁剪框冻结参数）。

包含：
1. 竖图海报 / 横图背景 v23 非线性原型感知本地打分器（5F-OOF AUC 0.864 / 0.838，LOLO AUC 0.817 / 0.793）：
   - 一次性提取 480px + 360px 视觉特征 + 8 项非线性原型交互项（bright_studio_keyart / dark_blurry_ss /
     modern_dark_cinema / faceless_empty / vintage_muddy / crowded_cast / crisp_modern_hd）。
2. 04 预告（真平行四边形 skew=0.205 + 右下角播放键避让）与 16 窥视（真双弧杏仁眼）v24/v25 几何求解器：
   - filter_faces_v25：零退化人脸误检滤除（清除肘部/衣领/角落微小动漫误检）；
   - compute_title_map_v25：RGB 阶跃 + 印刷字墨高精度片名避让热图；
   - solve_crop04_v25：竖图海报单窗 + 横图背景左/中/右多窗自由寻优（支持单张优质横图拆多窗）；
   - solve_crop16_v25：杏仁眼双弧主角凝视与防无头躯干/削额头寻优。
3. 04 预告 v25 紧凑 13 特征本地打分器（5F-OOF AUC 0.8886，LOLO AUC 0.8764）与 V15 AI 融合判定器；
4. 16 窥视 v21/v24 暗黑恐怖血脉眼本地打分器与 v9 AI 融合判定器（100% 精准率，零亮色误选）。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from app.plugins.mediacovergenerator.style.faces import detect_faces

# =========================================================================
# 冻结权重（源自 3,360 条全库人工标注 5-Fold OOF & LOLO 交叉验证）
# =========================================================================

_POSTER_WEIGHTS: Dict[str, Any] = {
    "features": [
        "yr_old_pen", "yr_ancient", "is_modern", "nat_log_mp",
        "portrait_skin_ratio", "skin_like_frac", "rf_bri", "faceless_empty",
        "pastel_airy_frac", "warm_glow_frac", "bright_studio_keyart",
        "modern_dark_cinema", "modern_series_clean", "anime_modern",
        "perim_empty_ratio", "top3_solid_frac", "muddy_brown_frac", "vintage_muddy",
        "noise_floor", "live_ext_sat", "live_neon_sat", "live_hard_to_soft", "crowded_cast",
    ],
    "mean": [
        0.489425, 0.184368, 0.541379, 1.423396,
        1.310703, 0.124951, 0.435255, 0.111609,
        0.267064, 0.147684, 0.086629,
        0.086136, 0.0, 0.12069,
        0.263691, 0.311412, 0.063055, 0.085658,
        1.484186, 0.031485, 0.050728, 0.114625, 0.082938,
    ],
    "std": [
        0.795463, 0.459669, 0.475262, 0.568999,
        0.786965, 0.117204, 0.222157, 0.303898,
        0.175196, 0.132996, 0.187932,
        0.222146, 1e-06, 0.315914,
        0.194732, 0.16211, 0.078056, 0.172627,
        0.749735, 0.081483, 0.11058, 0.105208, 0.242336,
    ],
    "weight": [
        -0.470435, -0.237608, 0.508438, 0.190194,
        0.404827, 0.204111, 0.052297, -0.082514,
        0.112436, 0.135983, 0.205606,
        -0.06342, 0.0, 0.058155,
        -0.221963, -0.116929, -0.154106, -0.259047,
        -0.114937, -0.207568, -0.112257, -0.178349, 0.045464,
    ],
    "bias": 0.078311,
    "scale": 3.0,
}

_BACKDROP_WEIGHTS: Dict[str, Any] = {
    "features": [
        "yr_old_pen", "yr_ancient", "is_modern", "nat_log_mp", "crisp_modern_hd",
        "fine_detail_frac", "log_med_sharp", "hf_to_mf",
        "dark_blurry_ss", "bright_studio_keyart", "modern_dark_cinema", "modern_series_clean",
        "perim_flat", "bot_flat", "crowded_cast", "vintage_muddy",
        "warm_glow_frac", "clean_studio_frac", "highlight_clean", "shadow_crush",
        "skin_like_frac", "fg_bg_luma_diff", "rf_has_front", "ds_overlay_text_score",
    ],
    "mean": [
        0.492774, 0.186946, 0.544872, 1.719596, 0.436717,
        0.163924, 6.572832, 0.451638,
        0.236532, 0.06931, 0.1395, 0.0,
        0.559616, 0.51373, 0.039735, 0.105904,
        0.140092, 0.241211, 0.110537, 0.126603,
        0.123329, 0.032433, 0.32634, 0.143469,
    ],
    "std": [
        0.799895, 0.462352, 0.475688, 0.556533, 0.424792,
        0.081981, 0.864418, 0.032267,
        0.31728, 0.17104, 0.296874, 1e-06,
        0.184453, 0.188238, 0.12984, 0.23929,
        0.143397, 0.215985, 0.161088, 0.167975,
        0.128432, 0.099265, 0.468873, 0.116505,
    ],
    "weight": [
        -0.223043, -0.163815, 0.282832, 0.179344, 0.279091,
        0.15964, 0.217294, 0.136055,
        0.020724, 0.227945, 0.025395, 0.0,
        -0.189961, -0.093712, -0.014403, -0.09379,
        0.262665, 0.125623, 0.061713, -0.147755,
        0.209367, 0.196207, -0.193914, 0.072453,
    ],
    "bias": -1.211067,
    "scale": 3.0,
}

_CROP04_WEIGHTS: Dict[str, Any] = {
    "features": [
        "v23_src_score", "show_max_ls", "is_poster", "yr_old_pen", "yr_ancient",
        "clean_1_2_faces", "clipped_face", "crowded_faces", "faceless_any",
        "crop_too_dark", "crop_text_pen", "src_bright_studio", "src_dark_blurry_ss",
    ],
    "mean": [
        -1.285847, 0.150148, 0.595668, 0.549819, 0.211552,
        0.705776, 0.068592, 0.312274, 0.16787,
        0.149819, 0.195154, 0.086411, 0.196989,
    ],
    "std": [
        5.698816, 5.18445, 0.490762, 0.831645, 0.485207,
        0.455693, 0.252759, 0.867563, 0.373751,
        0.388292, 0.35806, 0.189575, 0.28332,
    ],
    "weight": [
        0.477298, 0.76612, 0.122656, -0.248788, -0.135014,
        0.135745, -0.098206, -0.202368, -0.121453,
        -0.071135, -0.264119, 0.293503, 0.094383,
    ],
    "bias": -1.536188,
    "scale": 3.0,
}

THRESHOLDS_V25: Dict[str, float] = {
    "local_poster_great": 6.5,
    "local_poster_ok": 0.4,
    "ai_poster_alpha": 0.35,
    "ai_poster_great": 9.7,
    "ai_poster_ok": 6.6,
    "local_backdrop_great": 5.5,
    "local_backdrop_ok": -0.2,
    "ai_backdrop_alpha": 0.40,
    "ai_backdrop_great": 9.2,
    "ai_backdrop_ok": 6.4,
    "local_crop04_great": 4.6,
    "local_crop04_ok": -0.75,
    "ai_crop04_great": 10.5,
    "ai_crop04_ok": 7.65,
    "ai_crop04_poster_bonus": 0.45,
    "local_crop04_poster_bonus": 0.55,
    "local_crop16_great": 8.6,
    "local_crop16_ok": 6.2,
    "ai_crop16_great": 8.0,
    "ai_crop16_ok": 6.8,
}

AI_PB_VETO_KINDS = frozenset({"still", "vintage", "empty"})

_HORROR_KEYS = (
    "恐怖", "血腥", "丧尸", "僵尸", "灵异", "鬼怪", "惊栗",
    "horror", "gore", "slasher", "zombie",
)
_CRIME_THRILLER_KEYS = (
    "惊悚", "犯罪", "暗黑", "黑暗", "黑帮",
    "thriller", "crime", "noir",
)
_MYSTERY_KEYS = ("悬疑", "mystery")
_ANIMATION_KEYS = ("动画", "动漫", "animation", "anime")
_FANTASY_KEYS = ("科幻", "奇幻", "魔幻", "sci-fi", "fantasy")
_BRIGHT_CLASH_KEYS = (
    "喜剧", "爱情", "家庭", "儿童", "少儿", "音乐", "歌舞", "综艺", "真人秀", "脱口秀",
    "comedy", "romance", "family", "kids", "children", "musical", "variety", "reality",
)


def _eval_linear_model(fv: Dict[str, float], spec: Dict[str, Any]) -> float:
    acc = float(spec["bias"])
    for fname, mu, sd, w in zip(spec["features"], spec["mean"], spec["std"], spec["weight"]):
        if w == 0.0:
            continue
        x = float(fv.get(fname, 0.0) or 0.0)
        acc += ((x - mu) / max(1e-6, sd)) * w
    return float(acc * float(spec.get("scale", 3.0)))


def _box_iou_v25(a: Tuple[float, ...], b: Tuple[float, ...]) -> float:
    x0, y0 = max(float(a[0]), float(b[0])), max(float(a[1]), float(b[1]))
    x1, y1 = min(float(a[2]), float(b[2])), min(float(a[3]), float(b[3]))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    ua = max(1e-9, (float(a[2]) - float(a[0])) * (float(a[3]) - float(a[1])))
    ub = max(1e-9, (float(b[2]) - float(b[0])) * (float(b[3]) - float(b[1])))
    return float(inter / max(1e-9, ua + ub - inter))


# =========================================================================
# 1. 高精度人脸检测与过滤（v24/v25 零退化升级）
# =========================================================================

def is_anime_genres_v25(genres: Optional[List[str]]) -> bool:
    """判断题材标签是否属于动画/动漫/卡通，供真人与二次元人脸级联加速分流。"""
    if not genres:
        return False
    g_low = " ".join(str(x) for x in genres).lower()
    return any(k in g_low for k in _ANIMATION_KEYS)


def detect_faces_raw_v25(
    rgb: Image.Image,
    tag: Any,
    *,
    fast_mode: bool = False,
    is_anime_hint: Optional[bool] = None,
    include_rotated: bool = False,
) -> List[Tuple[float, float, float, float, str]]:
    """
    高精度且极速的人脸检测（统一按真人/动漫分流，归一化坐标 100% 保持精度，较旧版提速 4~8×）：
    - 真人影视跳过慢 5 倍的 anime 级联（filter_faces_v25 本身也会过滤真人 anime 误检），且使用 384px 保证 frontal(45×45) 小脸召回；
    - fast_mode=True（assess_base 整池初筛）：384px 单次扫描，真人单图 ~120ms；
    - fast_mode=False（04/16 精准裁图）：384px 原图 + 仅暗图触发伽马提亮补检（且不重复跑 ±16° 旋转）+ 肤色同伴头补检。
    """
    from app.plugins.mediacovergenerator.style.quality import _detect_peer_skin_heads

    skip_anime = (is_anime_hint is False)
    max_dim = 384.0 if (not is_anime_hint) else (320.0 if fast_mode else 360.0)
    w0, h0 = rgb.size
    sc = min(1.0, max_dim / float(max(w0, h0, 1)))
    det_im = rgb.resize((max(16, int(round(w0 * sc))), max(16, int(round(h0 * sc)))), Image.Resampling.BILINEAR) if sc < 0.999 else rgb
    mode_tag = f"{'f' if fast_mode else 'c'}{int(max_dim)}{'na' if skip_anime else 'an'}"
    key_s = f"{mode_tag}:{tag or ''}"
    try:
        orig = list(
            detect_faces(
                det_im,
                key_s,
                strong_only=False,
                all_profiles=(not fast_mode),
                skip_anime=skip_anime,
                skip_rotated=(fast_mode or (not include_rotated)),
            )
            or []
        )
    except Exception:
        orig = []

    merged = [(float(f[0]), float(f[1]), float(f[2]), float(f[3]), str(f[4])) for f in orig]
    if fast_mode:
        return merged

    need_lift = False
    if len(orig) <= 1:
        try:
            mean_l = float(np.asarray(det_im.convert("L"), dtype=np.float32).mean())
            need_lift = (len(orig) == 0 and mean_l < 112.0) or (len(orig) == 1 and mean_l < 85.0)
        except Exception:
            need_lift = False

    if need_lift:
        try:
            g = ImageOps.autocontrast(det_im.convert("L"), cutoff=1)
            arr = np.asarray(g, dtype=np.float32) / 255.0
            lifted = Image.fromarray(np.clip((arr ** 0.65) * 255.0, 0, 255).astype(np.uint8), mode="L").convert("RGB")
            extra = list(
                detect_faces(
                    lifted,
                    f"lift:{key_s}",
                    strong_only=False,
                    all_profiles=True,
                    skip_anime=skip_anime,
                    skip_rotated=True,
                )
                or []
            )
            for ef in extra:
                eb = ef[:4]
                if not any(_box_iou_v25(eb, mf[:4]) > 0.35 for mf in merged):
                    merged.append((float(ef[0]), float(ef[1]), float(ef[2]), float(ef[3]), f"lifted_{ef[4]}"))
        except Exception:
            pass

    if merged:
        try:
            peers = _detect_peer_skin_heads(
                det_im, [(f[0], f[1], f[2], f[3], f[4].replace("lifted_", "")) for f in merged]
            )
            for pf in peers or []:
                if not any(_box_iou_v25(pf[:4], mf[:4]) > 0.35 for mf in merged):
                    merged.append((float(pf[0]), float(pf[1]), float(pf[2]), float(pf[3]), "peer_skin"))
        except Exception:
            pass

    return merged


def _face_skin_frac(rgb_arr: np.ndarray, fx0: float, fy0: float, fx1: float, fy1: float) -> float:
    from app.plugins.mediacovergenerator.style.quality import _skin_mask_rgb

    h, w = rgb_arr.shape[:2]
    ix0, ix1 = max(0, int(fx0 * w)), min(w, int(math.ceil(fx1 * w)))
    iy0, iy1 = max(0, int(fy0 * h)), min(h, int(math.ceil(fy1 * h)))
    if ix1 <= ix0 + 1 or iy1 <= iy0 + 1:
        return 0.0
    return float(_skin_mask_rgb(rgb_arr[iy0:iy1, ix0:ix1]).mean())


def filter_faces_v25(
    raw_faces: List[Tuple[float, float, float, float, str]],
    rgb: Image.Image,
    is_poster: bool,
    hard_to_soft: float = 0.15,
) -> List[Tuple[float, float, float, float, str]]:
    """精准过滤误检（底部片名/衣领/肘部/边缘树干/真人剧照微小动漫误检）。"""
    if not raw_faces:
        return []
    sm = rgb.resize((256, max(16, int(round(256 * rgb.height / max(1, rgb.width))))), Image.Resampling.BILINEAR)
    rgb_arr = np.asarray(sm, dtype=np.float32)
    is_live_photo = hard_to_soft < 0.165
    real_non_peer = [f for f in raw_faces if f[4] != "peer_skin"]
    has_frontal = any("frontal" in f[4] for f in real_non_peer)

    # 第一层：v19 基础过滤器
    v19_clean: List[Tuple[float, float, float, float, str]] = []
    for fx0, fy0, fx1, fy1, kind in real_non_peer:
        fw, fh = fx1 - fx0, fy1 - fy0
        cx, cy = (fx0 + fx1) * 0.5, (fy0 + fy1) * 0.5
        if fh < 0.045 or fw < 0.03:
            continue
        is_lifted = kind.startswith("lifted_")
        base_k = kind.replace("lifted_", "")
        sk = _face_skin_frac(rgb_arr, fx0, fy0, fx1, fy1)

        if is_lifted:
            if fw > 0.36 or fh > 0.40:
                continue
            if is_poster and cy > 0.58:
                continue
            if is_poster and cy > 0.48 and sk < 0.32:
                continue
            if is_live_photo and sk < 0.16:
                continue

        if base_k == "anime" and is_live_photo:
            if has_frontal and sk < 0.18:
                continue
            if fh < 0.075 and sk < 0.22:
                continue

        if (not is_poster) and base_k == "profile" and (fx0 < 0.055 or fx1 > 0.945) and fw > 0.08 and fh > 0.25 and sk < 0.22:
            continue
        if (not is_poster) and base_k == "profile" and cy > 0.47 and (not has_frontal) and len(real_non_peer) == 1:
            continue

        v19_clean.append((float(fx0), float(fy0), float(fx1), float(fy1), kind))

    # 第二层：v24/v25 手术刀级误检清除
    has_real_frontal = any(
        f[4].replace("lifted_", "") == "frontal" and _face_skin_frac(rgb_arr, f[0], f[1], f[2], f[3]) >= 0.09
        for f in v19_clean
    )
    real_clean: List[Tuple[float, float, float, float, str]] = []
    for fx0, fy0, fx1, fy1, kind in v19_clean:
        fw, fh = fx1 - fx0, fy1 - fy0
        cx, cy = (fx0 + fx1) * 0.5, (fy0 + fy1) * 0.5
        base_k = kind.replace("lifted_", "")
        sk = _face_skin_frac(rgb_arr, fx0, fy0, fx1, fy1)

        if is_live_photo and base_k == "frontal" and sk < 0.08:
            continue
        if is_poster and base_k == "profile" and (cx < 0.12 or cx > 0.88) and cy > 0.60 and (has_real_frontal or sk < 0.30):
            continue
        if is_poster and len(v19_clean) == 1 and base_k == "profile" and cy > 0.66 and (cx < 0.25 or cx > 0.72) and sk < 0.38:
            continue
        if is_poster and is_live_photo and base_k == "anime" and fh < 0.065 and sk < 0.25 and not has_real_frontal:
            continue

        real_clean.append((fx0, fy0, fx1, fy1, kind))

    out = list(real_clean)
    if real_clean:
        for fx0, fy0, fx1, fy1, kind in raw_faces:
            if kind != "peer_skin":
                continue
            fw, fh = fx1 - fx0, fy1 - fy0
            cy = (fy0 + fy1) * 0.5
            if fh < 0.05 or fw < 0.035 or fh > 0.30 or (fh / max(1e-4, fw)) > 2.1:
                continue
            for rx0, ry0, rx1, ry1, _ in real_clean:
                rcy = (ry0 + ry1) * 0.5
                rfh = max(1e-4, ry1 - ry0)
                if abs(cy - rcy) <= max(0.11, rfh * 0.75) and 0.45 <= (fh / rfh) <= 1.65:
                    out.append((float(fx0), float(fy0), float(fx1), float(fy1), kind))
                    break
    return out


def extract_heads_v25(faces: List[Tuple[float, float, float, float, str]], rgb: Image.Image) -> List[Dict[str, Any]]:
    if not faces:
        return []
    w_i, h_i = rgb.size
    sc_l = min(1.0, 320.0 / float(max(1, w_i, h_i)))
    lw, lh = max(16, int(round(w_i * sc_l))), max(16, int(round(h_i * sc_l)))
    g_im = rgb.convert("L").resize((lw, lh), Image.Resampling.BILINEAR)
    lap_map = np.asarray(
        g_im.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0

    max_area = max((f[2] - f[0]) * (f[3] - f[1]) for f in faces) or 1e-6
    items = []
    max_sharp = 1.0
    for fx0, fy0, fx1, fy1, kind in faces:
        fw, fh = max(1e-4, fx1 - fx0), max(1e-4, fy1 - fy0)
        area_r = (fw * fh) / max_area
        if area_r < 0.12 and fh < 0.06:
            continue
        ix0, ix1 = max(0, min(lw - 2, int(round(fx0 * lw)))), max(2, min(lw, int(round(fx1 * lw))))
        iy0, iy1 = max(0, min(lh - 2, int(round(fy0 * lh)))), max(2, min(lh, int(round(fy1 * lh))))
        patch = lap_map[iy0:iy1, ix0:ix1]
        sharp = max(1.0, float(patch.var())) if patch.size >= 9 else 1.0
        max_sharp = max(max_sharp, sharp)
        items.append((fx0, fy0, fx1, fy1, fw, fh, area_r, sharp, kind))

    if not items:
        return []

    scored = []
    for fx0, fy0, fx1, fy1, fw, fh, area_r, sharp, kind in items:
        cx, cy = (fx0 + fx1) * 0.5, (fy0 + fy1) * 0.5
        base_k = kind.replace("lifted_", "")
        kind_mult = 2.20 if base_k == "frontal" else (1.15 if base_k == "profile" else (1.00 if base_k == "anime" else 0.70))
        if kind.startswith("lifted_") and base_k != "frontal":
            kind_mult *= 0.85
        center_w = max(0.50, 1.0 - 0.55 * abs(cx - 0.50) - 0.35 * max(0.0, cy - 0.45))
        sharp_w = 0.55 + 0.45 * math.sqrt(sharp / max(1.0, max_sharp))
        protag = kind_mult * (area_r ** 0.65) * sharp_w * center_w
        scored.append({
            "fx0": fx0, "fy0": fy0, "fx1": fx1, "fy1": fy1,
            "hx0": max(0.0, fx0 - fw * 0.14), "hy0": max(0.0, fy0 - fh * 0.28),
            "hx1": min(1.0, fx1 + fw * 0.14), "hy1": min(1.0, fy1 + fh * 0.08),
            "ex0": fx0 + fw * 0.10, "ey0": fy0 + fh * 0.12,
            "ex1": fx1 - fw * 0.10, "ey1": fy0 + fh * 0.62,
            "fw": fw, "fh": fh, "cx": cx, "cy": cy,
            "kind": kind, "protag": protag,
        })

    scored.sort(key=lambda d: -d["protag"])
    top_p = max(1e-6, scored[0]["protag"])
    for d in scored:
        d["weight"] = d["protag"] / top_p
    return scored


# =========================================================================
# 2. v25 基础视觉特征与竖图/横图非线形原型打分器
# =========================================================================

def extract_v25_base_features(
    image: Image.Image,
    *,
    is_poster: bool,
    native: Optional[Tuple[int, int]] = None,
    production_year: Optional[int] = None,
    genres: Optional[List[str]] = None,
    faces_raw: Optional[List[Tuple[float, float, float, float, str]]] = None,
    overlay_text_score: float = 0.0,
) -> Dict[str, float]:
    """单次快速提取与 v23/v25 冻结权重 100% 对齐的全部视觉特征。"""
    rgb_im = image.convert("RGB")
    w0, h0 = rgb_im.size
    sc480 = min(1.0, 480.0 / float(max(w0, h0, 1)))
    if sc480 < 0.999:
        im480 = rgb_im.resize((max(16, int(round(w0 * sc480))), max(16, int(round(h0 * sc480)))), Image.Resampling.BILINEAR)
    else:
        im480 = rgb_im

    arr = np.asarray(im480, dtype=np.float32)
    h, w = arr.shape[:2]
    r4, g4, b4 = arr[..., 0], arr[..., 1], arr[..., 2]
    luma = r4 * 0.2126 + g4 * 0.7152 + b4 * 0.0722
    luma_bt = r4 * 0.299 + g4 * 0.587 + b4 * 0.114
    hsv = np.asarray(im480.convert("HSV"), dtype=np.float32) / 255.0
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    gray480 = im480.convert("L")
    lap = np.asarray(
        gray480.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    abs_lap = np.abs(lap)

    gx_l1 = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
    gy_l1 = np.abs(np.diff(luma, axis=0, prepend=luma[:1, :]))
    grad_l1 = gx_l1 + gy_l1

    # v15 基础统计
    bri = float(luma.mean())
    p50 = float(np.percentile(luma, 50))
    sharp = float(lap.var())
    sat_mean = float(S.mean())
    bh, bw = max(2, h // 4), max(2, w // 4)
    b_vars, b_grads = [], []
    for ri in range(4):
        for ci in range(4):
            b_vars.append(float(lap[ri * bh : (ri + 1) * bh, ci * bw : (ci + 1) * bw].var()))
            b_grads.append(float(grad_l1[ri * bh : (ri + 1) * bh, ci * bw : (ci + 1) * bw].mean()))
    med_sharp = float(np.median(b_vars)) if b_vars else sharp
    busy_blocks = sum(1 for bg in b_grads if bg > 28.0) / 16.0

    pastel_airy_frac = float(((S >= 0.06) & (S <= 0.48) & (luma >= 120.0) & (luma <= 246.0)).mean())
    extreme_sat_frac = float(((S > 0.80) & (V > 0.38)).mean())
    neon_sat_frac = float(((S > 0.68) & (V > 0.45)).mean())
    drab_murky_frac = float(((luma < 84.0) & ((S < 0.36) | ((H >= 0.13) & (H <= 0.42)))).mean())
    pure_white_frac = float((luma >= 245.0).mean())
    skin_like_frac = float((((H <= 0.11) | (H >= 0.94)) & (S >= 0.12) & (S <= 0.56) & (luma >= 95.0) & (luma <= 235.0)).mean())
    fine_detail_frac = float(((abs_lap > 24.0) & (abs_lap < 90.0)).mean())
    harsh_edge_frac = float((abs_lap > 65.0).mean())

    rg = r4 - g4
    yb = 0.5 * (r4 + g4) - b4
    cf = float(math.sqrt(float(rg.var() + yb.var())) + 0.3 * math.hypot(float(rg.mean()), float(yb.mean())))
    cmask = (S >= 0.14) & (V >= 0.20)
    if int(cmask.sum()) > 80:
        hb = np.floor(H[cmask] * 18.0).astype(np.int32) % 18
        hh = np.bincount(hb, minlength=18).astype(np.float32)
        hh /= max(1.0, float(hh.sum()))
        nz = hh[hh > 0]
        hue_ent = float(np.exp(-float((nz * np.log(nz)).sum())))
    else:
        hue_ent = 1.0

    # v16 空间/色块/暖光特征
    bot30 = abs_lap[min(h - 2, int(h * 0.70)):, :]
    bot_flat = float((bot30 < 5.5).mean()) if bot30.size else 0.0
    pm = np.ones((h, w), dtype=bool)
    pm[int(h * 0.18) : int(h * 0.82), int(w * 0.18) : int(w * 0.82)] = False
    perim_flat = float((abs_lap[pm] < 6.0).mean()) if pm.any() else 0.0
    perim_grad = float(grad_l1[pm].mean()) if pm.any() else 0.0
    inner_grad = float(grad_l1[~pm].mean()) if (~pm).any() else 1.0
    perim_empty_ratio = max(0.0, (inner_grad - perim_grad) / max(1.0, inner_grad))

    heavy_muddy_frac = float(((S >= 0.48) & (luma >= 25.0) & (luma <= 115.0)).mean())
    warm_glow_frac = float((((H <= 0.15) | (H >= 0.84)) & (S >= 0.10) & (S <= 0.60) & (luma >= 120.0) & (luma <= 246.0)).mean())

    q = (arr // 24).astype(np.int32)
    codes = q[..., 0] * 121 + q[..., 1] * 11 + q[..., 2]
    _, cnts = np.unique(codes, return_counts=True)
    top3_solid_frac = float(np.sort(cnts)[-3:].sum()) / float(max(1, h * w))

    # v16+ 柔边/硬边比 & 人像中心肤色聚集度
    if h >= 4 and w >= 4:
        gx_c = np.abs(luma_bt[:, 2:] - luma_bt[:, :-2]) * 0.5
        gy_c = np.abs(luma_bt[2:, :] - luma_bt[:-2, :]) * 0.5
        grad_c = np.hypot(gx_c[1:-1, :], gy_c[:, 1:-1])
        soft_grad_frac = float(((grad_c > 5.0) & (grad_c <= 26.0)).mean())
        hard_edge_frac = float((grad_c > 45.0).mean())
        hard_to_soft = float(hard_edge_frac / (soft_grad_frac + 0.02))
    else:
        hard_to_soft = 0.15

    skin_m = (
        (r4 > 95) & (g4 > 40) & (b4 > 20)
        & ((np.maximum(np.maximum(r4, g4), b4) - np.minimum(np.minimum(r4, g4), b4)) > 15)
        & (np.abs(r4 - g4) > 15) & (r4 > g4) & (r4 > b4)
    )
    cy0, cy1 = int(h * 0.12), max(int(h * 0.12) + 1, int(h * 0.78))
    cx0, cx1 = int(w * 0.15), max(int(w * 0.15) + 1, int(w * 0.85))
    c_skin = float(skin_m[cy0:cy1, cx0:cx1].mean())
    b_mask = np.ones((h, w), dtype=bool)
    b_mask[cy0:cy1, cx0:cx1] = False
    b_skin = float(skin_m[b_mask].mean()) if b_mask.any() else 0.0
    portrait_skin_ratio = float(c_skin / (b_skin + 0.04))

    # v22 360px 噪点/频谱/前景分离/人脸统计特征
    sc360 = min(1.0, 360.0 / float(max(w, h, 1)))
    rw, rh = max(32, int(round(w * sc360))), max(32, int(round(h * sc360)))
    im360 = im480.resize((rw, rh), Image.Resampling.BILINEAR) if sc360 < 0.999 else im480
    arr3 = np.asarray(im360, dtype=np.float32)
    gray3 = im360.convert("L")
    g3 = np.asarray(gray3, dtype=np.float32)
    med3 = np.asarray(gray3.filter(ImageFilter.MedianFilter(3)), dtype=np.float32)
    resid = np.abs(g3 - med3)
    gx3 = np.abs(g3[:, 2:] - g3[:, :-2]) * 0.5
    gy3 = np.abs(g3[2:, :] - g3[:-2, :]) * 0.5
    grad3 = np.zeros_like(g3)
    grad3[1:-1, 1:-1] = np.hypot(gx3[1:-1, :], gy3[:, 1:-1])
    smooth_m = grad3 < 8.0
    noise_floor = float(resid[smooth_m].mean()) if smooth_m.any() else float(resid.mean())

    d1 = float(np.abs(g3[:, 1:] - g3[:, :-1]).mean() + np.abs(g3[1:, :] - g3[:-1, :]).mean())
    d3 = float(np.abs(g3[:, 3:] - g3[:, :-3]).mean() + np.abs(g3[3:, :] - g3[:-3, :]).mean()) if (rw > 4 and rh > 4) else d1
    hf_to_mf = float(d1 / (d3 + 1e-4))
    highlight_clean = float((g3 > 215.0).mean())
    shadow_crush = float((g3 < 22.0).mean())

    r3, gr3, b3 = arr3[..., 0] / 255.0, arr3[..., 1] / 255.0, arr3[..., 2] / 255.0
    cmax = np.maximum(np.maximum(r3, gr3), b3)
    cmin = np.minimum(np.minimum(r3, gr3), b3)
    delta = cmax - cmin
    sat3 = np.where(cmax > 1e-5, delta / np.maximum(cmax, 1e-5), 0.0)
    val3 = cmax
    hue3 = np.zeros_like(cmax)
    m_r = (delta > 1e-5) & (cmax == r3)
    m_g = (delta > 1e-5) & (cmax == gr3) & (~m_r)
    m_b = (delta > 1e-5) & (~m_r) & (~m_g)
    hue3[m_r] = 60.0 * (((gr3[m_r] - b3[m_r]) / delta[m_r]) % 6.0)
    hue3[m_g] = 60.0 * (((b3[m_g] - r3[m_g]) / delta[m_g]) + 2.0)
    hue3[m_b] = 60.0 * (((r3[m_b] - gr3[m_b]) / delta[m_b]) + 4.0)

    muddy_brown_frac = float(((hue3 >= 18.0) & (hue3 <= 58.0) & (sat3 >= 0.14) & (sat3 <= 0.62) & (val3 >= 0.14) & (val3 <= 0.64)).mean())
    clean_studio_frac = float(((val3 >= 0.68) & (sat3 <= 0.48) & (resid < 4.5)).mean())

    fgy0, fgy1 = int(rh * 0.12), max(int(rh * 0.12) + 1, int(rh * 0.78))
    fgx0, fgx1 = int(rw * 0.18), max(int(rw * 0.18) + 1, int(rw * 0.82))
    fg_m = np.zeros((rh, rw), dtype=bool)
    fg_m[fgy0:fgy1, fgx0:fgx1] = True
    fg_bg_luma_diff = float((g3[fg_m].mean() - g3[~fg_m].mean()) / 255.0) if (~fg_m).any() else 0.0

    flist = faces_raw or []
    rf_cnt = float(len(flist))
    n_front = 0
    max_area = 0.0
    best_face = None
    for f in flist:
        fx0, fy0, fx1, fy1 = float(f[0]), float(f[1]), float(f[2]), float(f[3])
        fk = str(f[4]) if len(f) > 4 else ""
        area = max(0.0, fx1 - fx0) * max(0.0, fy1 - fy0)
        if "frontal" in fk:
            n_front += 1
        if area > max_area:
            max_area = area
            best_face = (fx0, fy0, fx1, fy1)
    rf_has_front = 1.0 if n_front > 0 else 0.0
    rf_has_any = 1.0 if len(flist) > 0 else 0.0
    rf_bri = 0.0
    if best_face is not None:
        fx0, fy0, fx1, fy1 = best_face
        ix0, ix1 = max(0, int(fx0 * rw)), min(rw, max(int(fx0 * rw) + 2, int(fx1 * rw)))
        iy0, iy1 = max(0, int(fy0 * rh)), min(rh, max(int(fy0 * rh) + 2, int(fy1 * rh)))
        f_g = g3[iy0:iy1, ix0:ix1]
        if f_g.size >= 4:
            rf_bri = float(f_g.mean() / 255.0)

    # 非线性原型交互项（v23）
    g_low = " ".join(str(x) for x in (genres or [])).lower()
    is_anime = 1.0 if any(k in g_low for k in _ANIMATION_KEYS) else 0.0
    yr = float(production_year) if (production_year and production_year > 1900) else 2018.0
    if native and len(native) == 2 and native[0] > 0 and native[1] > 0:
        nmp = (float(native[0]) * float(native[1])) / 1e6
    else:
        nmp = (float(w0) * float(h0)) / 1e6

    yr_old_pen = max(0.0, (2015.0 - yr) / 10.0)
    yr_ancient = max(0.0, (2005.0 - yr) / 10.0)
    is_modern = min(1.0, max(0.0, (yr - 2013.0) / 4.0))

    bright_gate = min(1.0, max(0.0, (bri - 120.0) / 55.0))
    bright_studio_keyart = is_modern * bright_gate * max(clean_studio_frac, pastel_airy_frac)
    blur_gap = max(0.0, 0.18 - fine_detail_frac) / 0.18
    dark_blurry_ss = (1.0 - 0.85 * bright_gate * min(1.0, clean_studio_frac * 2.5)) * blur_gap * (1.0 + 0.8 * max(0.0, perim_flat - 0.45))
    dark_gate = min(1.0, max(0.0, (95.0 - bri) / 45.0))
    modern_dark_cinema = is_modern * dark_gate * min(1.0, nmp / 2.0) * (1.0 if (rf_has_any > 0.5 or skin_like_frac > 0.05) else 0.2)
    faceless_empty = (1.0 - rf_has_any) * (1.0 if (skin_like_frac < 0.09 or (is_anime > 0.5 and busy_blocks < 0.12)) else 0.35)
    vintage_muddy = yr_old_pen * (muddy_brown_frac + 0.5 * drab_murky_frac + 0.4 * shadow_crush)
    crowded_cast = max(0.0, busy_blocks - 0.28) * (1.0 + 0.35 * max(0.0, rf_cnt - 2.0))
    crisp_modern_hd = is_modern * math.log1p(max(0.0, nmp)) * hf_to_mf

    return {
        "yr_old_pen": yr_old_pen,
        "yr_ancient": yr_ancient,
        "is_modern": is_modern,
        "is_anime": is_anime,
        "nat_log_mp": math.log1p(max(0.0, nmp)),
        "portrait_skin_ratio": portrait_skin_ratio,
        "skin_like_frac": skin_like_frac,
        "rf_bri": rf_bri,
        "rf_has_front": rf_has_front,
        "rf_has_any": rf_has_any,
        "rf_cnt": rf_cnt,
        "faceless_empty": faceless_empty,
        "pastel_airy_frac": pastel_airy_frac,
        "warm_glow_frac": warm_glow_frac,
        "bright_studio_keyart": bright_studio_keyart,
        "modern_dark_cinema": modern_dark_cinema,
        "modern_series_clean": 0.0,
        "anime_modern": is_anime * is_modern,
        "perim_empty_ratio": perim_empty_ratio,
        "top3_solid_frac": top3_solid_frac,
        "muddy_brown_frac": muddy_brown_frac,
        "vintage_muddy": vintage_muddy,
        "noise_floor": noise_floor,
        "live_ext_sat": (1.0 - is_anime) * extreme_sat_frac,
        "live_neon_sat": (1.0 - is_anime) * neon_sat_frac,
        "live_hard_to_soft": (1.0 - is_anime) * hard_to_soft,
        "crowded_cast": crowded_cast,
        "crisp_modern_hd": crisp_modern_hd,
        "fine_detail_frac": fine_detail_frac,
        "log_med_sharp": math.log1p(max(0.0, med_sharp)),
        "hf_to_mf": hf_to_mf,
        "dark_blurry_ss": dark_blurry_ss,
        "perim_flat": perim_flat,
        "bot_flat": bot_flat,
        "clean_studio_frac": clean_studio_frac,
        "highlight_clean": highlight_clean,
        "shadow_crush": shadow_crush,
        "fg_bg_luma_diff": fg_bg_luma_diff,
        "ds_overlay_text_score": float(overlay_text_score or 0.0),
        # 供 crop04 / crop16 复用的附加特征
        "hard_to_soft": hard_to_soft,
        "heavy_muddy_frac": heavy_muddy_frac,
        "sat_mean": sat_mean,
        "pure_white_frac": pure_white_frac,
        "hue_ent": hue_ent,
        "cf": cf,
        "harsh_edge_frac": harsh_edge_frac,
        "busy_blocks": busy_blocks,
        "bri": bri,
        "p50": p50,
        "sharp": sharp,
    }


def score_poster_v25(fv: Dict[str, float]) -> Tuple[float, float, str, List[str]]:
    """返回 (raw_v23_score, plugin_base_score, tier, reasons)。"""
    raw = _eval_linear_model(fv, _POSTER_WEIGHTS)
    reasons: List[str] = []
    if fv.get("yr_old_pen", 0.0) >= 0.8:
        reasons.append("年代偏老旧")
    if fv.get("faceless_empty", 0.0) >= 0.85:
        reasons.append("无明确人物主体")
    if fv.get("vintage_muddy", 0.0) > 0.14 or fv.get("muddy_brown_frac", 0.0) > 0.13:
        reasons.append("色调偏土/发暗发黄")
    if fv.get("perim_empty_ratio", 0.0) > 0.42:
        reasons.append("四周偏空/主体偏小")
    if fv.get("crowded_cast", 0.0) > 0.25:
        reasons.append("群像拥挤杂乱")
    if fv.get("live_ext_sat", 0.0) > 0.08 or fv.get("live_neon_sat", 0.0) > 0.12:
        reasons.append("高饱和偏刺眼")
    if fv.get("noise_floor", 0.0) > 2.1:
        reasons.append("画质颗粒较重")

    if fv.get("faceless_empty", 0.0) >= 0.85:
        tier = "bad"
    elif raw >= THRESHOLDS_V25["local_poster_great"] and fv.get("yr_ancient", 0.0) <= 0.0 and fv.get("crowded_cast", 0.0) < 0.25:
        tier = "great"
    elif raw >= THRESHOLDS_V25["local_poster_ok"]:
        tier = "ok"
    else:
        tier = "bad"

    # 平滑映射至 quality.py 统一刻度（ok >= +0.30, great >= +3.05, clear bad <= -0.85）
    plugin_score = (raw - THRESHOLDS_V25["local_poster_ok"]) * 0.45 + 0.30
    if fv.get("faceless_empty", 0.0) >= 0.85:
        plugin_score = min(plugin_score, -1.55)
    plugin_score = max(-3.8, min(5.2, plugin_score))
    return round(raw, 3), round(plugin_score, 4), tier, reasons


def score_backdrop_v25(fv: Dict[str, float]) -> Tuple[float, float, str, List[str]]:
    """返回 (raw_v23_score, plugin_base_score, tier, reasons)。"""
    raw = _eval_linear_model(fv, _BACKDROP_WEIGHTS)
    reasons: List[str] = []
    if fv.get("yr_old_pen", 0.0) >= 0.8:
        reasons.append("年代偏老旧")
    if fv.get("dark_blurry_ss", 0.0) > 0.55:
        reasons.append("画面偏暗发软像随手截图")
    if fv.get("perim_flat", 0.5) > 0.70 or fv.get("bot_flat", 0.5) > 0.68:
        reasons.append("四周空平单调")
    if fv.get("crowded_cast", 0.0) > 0.22:
        reasons.append("多人杂乱拥挤/排排站")
    if fv.get("shadow_crush", 0.0) > 0.28 and fv.get("modern_dark_cinema", 0.0) < 0.25:
        reasons.append("暗部死黑发闷")

    if raw >= THRESHOLDS_V25["local_backdrop_great"] and fv.get("yr_ancient", 0.0) <= 0.0 and fv.get("crowded_cast", 0.0) < 0.25:
        tier = "great"
    elif raw >= THRESHOLDS_V25["local_backdrop_ok"]:
        tier = "ok"
    else:
        tier = "bad"

    # 平滑映射至 quality.py 统一刻度（ok >= +0.35 >= GOOD_WIDE_SCORE, great >= +3.09, clear bad <= -0.85）
    plugin_score = (raw - THRESHOLDS_V25["local_backdrop_ok"]) * 0.48 + 0.35
    plugin_score = max(-3.8, min(5.2, plugin_score))
    return round(raw, 3), round(plugin_score, 4), tier, reasons


# =========================================================================
# 3. 04 预告 & 16 窥视高精度片名热图 + 真形状多窗裁切求解器（v24/v25）
# =========================================================================

def compute_title_map_v25(rgb: Image.Image, heads: List[Dict[str, Any]], is_poster: bool) -> np.ndarray:
    from app.plugins.mediacovergenerator.style.quality import _skin_mask_rgb

    tw, th = (144, 216) if is_poster else (216, 122)
    sm = rgb.resize((tw, th), Image.Resampling.BILINEAR)
    arr = np.asarray(sm, dtype=np.float32)

    dx = np.max(np.abs(arr[:, 2:] - arr[:, :-2]), axis=2) * 0.5
    dy = np.max(np.abs(arr[2:, :] - arr[:-2, :]), axis=2) * 0.5
    rgb_grad = np.zeros((th, tw), dtype=np.float32)
    rgb_grad[1:-1, 1:-1] = np.hypot(dx[1:-1, :], dy[:, 1:-1])

    span = np.zeros((th, tw), dtype=np.float32)
    for c in range(3):
        ch_u8 = Image.fromarray(np.clip(arr[..., c], 0, 255).astype(np.uint8), mode="L")
        cspan = (
            np.asarray(ch_u8.filter(ImageFilter.MaxFilter(5)), dtype=np.float32)
            - np.asarray(ch_u8.filter(ImageFilter.MinFilter(5)), dtype=np.float32)
        )
        span = np.maximum(span, cspan)

    g = arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114
    chroma = np.max(arr, axis=2) - np.min(arr, axis=2)
    crisp_edge = (rgb_grad > 44.0) & (span > 110.0)
    ce_dil = np.asarray(
        Image.fromarray((crisp_edge * 255).astype(np.uint8), mode="L").filter(ImageFilter.MaxFilter(3)),
        dtype=np.float32,
    ) > 128
    is_white_ink = (g > 218.0) & (chroma < 42.0) & (span > 75.0)
    is_gold_ink = (arr[..., 0] > 165.0) & (arr[..., 1] > 120.0) & (arr[..., 2] < 95.0) & (chroma > 85.0) & (span > 80.0)
    is_vivid_ink = (chroma > 105.0) & (g > 110.0) & (span > 95.0)
    stroke = (crisp_edge | (ce_dil & (is_white_ink | is_gold_ink | is_vivid_ink))).astype(np.float32)

    skin = _skin_mask_rgb(arr)
    stroke[skin] = 0.0
    for hd in heads:
        ix0, ix1 = max(0, int(hd["hx0"] * tw)), min(tw, int(math.ceil(hd["hx1"] * tw)))
        iy0, iy1 = max(0, int(hd["hy0"] * th)), min(th, int(math.ceil(hd["hy1"] * th)))
        stroke[iy0:iy1, ix0:ix1] = 0.0

    sm_s = np.asarray(
        Image.fromarray(np.clip(stroke * 255.0, 0, 255).astype(np.uint8), mode="L").filter(ImageFilter.BoxBlur(4)),
        dtype=np.float32,
    ) / 255.0
    tmap = np.clip((sm_s - 0.20) / 0.32, 0.0, 1.0)
    ys = np.linspace(0.0, 1.0, th, dtype=np.float32)[:, None]
    if is_poster:
        pos_w = np.where((ys <= 0.28) | (ys >= 0.66), 1.20, 0.40)
    else:
        pos_w = np.where((ys <= 0.30) | (ys >= 0.72), 1.15, 0.35)
    return np.clip(tmap * pos_w, 0.0, 1.0)


def _sample_tmap(tmap: np.ndarray, box: Tuple[float, float, float, float], raw_m: np.ndarray, rim_m: np.ndarray) -> Tuple[float, float]:
    th, tw = tmap.shape
    gh, gw = raw_m.shape
    bx0, by0, bx1, by1 = box
    ys = np.clip((np.linspace(by0, by1, gh, endpoint=False) + (by1 - by0) / (2.0 * gh)) * th, 0, th - 1).astype(np.int32)
    xs = np.clip((np.linspace(bx0, bx1, gw, endpoint=False) + (bx1 - bx0) / (2.0 * gw)) * tw, 0, tw - 1).astype(np.int32)
    pg = tmap[ys[:, None], xs[None, :]]
    iv = pg[raw_m > 0.5]
    k_top = max(8, int(iv.size * 0.10))
    t_in = float(min(1.0, iv.mean() * 1.5 + np.partition(iv, -k_top)[-k_top:].mean() * 0.5)) if iv.size else 0.0
    rv = pg[rim_m > 0.5]
    kr = max(6, int(rv.size * 0.14))
    t_edge = float(min(1.0, np.partition(rv, -kr)[-kr:].mean() * 1.1)) if rv.size else 0.0
    return t_in, t_edge


def measure_patch_v25(
    rgb: Image.Image,
    box: Tuple[float, float, float, float],
    style_index: int,
    tmap: np.ndarray,
    meta: Tuple[Any, ...],
    total_heads: int,
) -> Dict[str, Any]:
    from app.plugins.mediacovergenerator.style.quality import (
        _get_eye_grids,
        _get_slant_grids,
        _measure_eye_directional_cuts,
        _measure_slant_directional_cuts,
        _skin_mask_rgb,
    )

    is_04 = (int(style_index) == 4)
    if is_04:
        n, raw_m, safe_m, rim_m, sweet_m, _, _ = _get_slant_grids()
        gh, gw = n, n
    else:
        rows, cols, raw_m, safe_m, rim_m, sweet_m, _, _ = _get_eye_grids()
        gh, gw = rows, cols

    w_img, h_img = rgb.size
    crop_px = (box[0] * w_img, box[1] * h_img, box[2] * w_img, box[3] * h_img)
    patch_sm = rgb.resize((gw, gh), Image.Resampling.BILINEAR, box=crop_px)
    p_rgb = np.asarray(patch_sm, dtype=np.float32)
    p_luma = p_rgb[..., 0] * 0.2126 + p_rgb[..., 1] * 0.7152 + p_rgb[..., 2] * 0.0722
    p_chroma = (np.max(p_rgb, axis=2) - np.min(p_rgb, axis=2)) / 255.0
    p_hsv = np.asarray(patch_sm.convert("HSV"), dtype=np.float32) / 255.0
    p_sat, p_val = p_hsv[..., 1], p_hsv[..., 2]

    vis = raw_m > 0.5
    vl, vc, vs, vv = p_luma[vis], p_chroma[vis], p_sat[vis], p_val[vis]

    crop_bri = float(vl.mean()) if vl.size else 0.0
    crop_std = float(vl.std()) if vl.size else 0.0
    crop_p50 = float(np.percentile(vl, 50)) if vl.size else 0.0
    crop_p90 = float(np.percentile(vl, 90)) if vl.size else 0.0
    crop_chroma = float(vc.mean()) if vc.size else 0.0
    crop_vivid_c = float(((vc > 0.36) & (vs > 0.52) & (vl > 70.0)).mean()) if vc.size else 0.0
    crop_bright_vivid = float(((vc > 0.40) & (vs > 0.55) & (vl > 125.0)).mean()) if vc.size else 0.0
    crop_ex_sat = float(((vs > 0.80) & (vv > 0.45)).mean()) if vs.size else 0.0
    crop_lum_frac = float(((vl >= 72.0) & (vl <= 235.0) & (vs >= 0.14) & (vs <= 0.74)).mean()) if vl.size else 0.0
    white_frac = float(((vl >= 218.0) & (vc < 0.12)).mean()) if vl.size else 0.0

    hi_w, hi_h = (192, 192) if is_04 else (256, 102)
    hi_g = rgb.convert("L").resize((hi_w, hi_h), Image.Resampling.BILINEAR, box=crop_px)
    hi_lap = np.asarray(
        hi_g.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), 1, 128)),
        dtype=np.float32,
    ) - 128.0
    hi_safe = np.asarray(
        Image.fromarray((safe_m * 255).astype(np.uint8), mode="L").resize((hi_w, hi_h), Image.Resampling.NEAREST)
    ) > 128
    crop_sharp = float(hi_lap[hi_safe].var()) if hi_safe.any() else float(hi_lap.var())

    p_gx = np.abs(np.diff(p_luma, axis=1, prepend=p_luma[:, :1]))
    p_gy = np.abs(np.diff(p_luma, axis=0, prepend=p_luma[:1, :]))
    p_edge = p_gx + p_gy
    core_e = float((p_edge * sweet_m).sum() / max(1e-4, sweet_m.sum()))
    rim_e = float((p_edge * rim_m).sum() / max(1e-4, rim_m.sum()))
    subj_focus = core_e / max(1.0, rim_e)
    empty_frac = float((p_edge[vis] < 7.5).mean()) if vis.any() else 0.0
    is_blank_wall = (empty_frac > 0.72) or (crop_std < 18.0 and crop_chroma < 0.04) or (crop_chroma < 0.015 and crop_bri > 165.0)

    rim_bool = rim_m > 0.5
    p_skin = _skin_mask_rgb(p_rgb)
    skin_tot = float(p_skin[vis].mean()) if vis.any() else 0.0
    rim_skin = float(p_skin[rim_bool].mean()) if rim_bool.any() else 0.0
    if 0.015 <= skin_tot <= 0.34:
        rt, rs = _measure_slant_directional_cuts(p_skin) if is_04 else _measure_eye_directional_cuts(p_skin)
        top_skin_cut = rt if rt >= max(0.28, skin_tot * 1.55) else 0.0
        side_skin_cut = rs if rs >= max(0.28, skin_tot * 1.55) else 0.0
    else:
        top_skin_cut, side_skin_cut = 0.0, 0.0
    rim_slice = 0.0
    if 0.01 <= skin_tot <= 0.32 and rim_skin > 0.09 and rim_skin > skin_tot * 1.12:
        rim_slice = min(1.0, (rim_skin - 0.08) * 4.0)
    if rim_e > core_e * 1.32 and core_e > 4.0:
        rim_slice = max(rim_slice, min(1.0, (rim_e / max(1.0, core_e) - 1.25) * 1.2))

    t_in, t_edge = _sample_tmap(tmap, box, raw_m, rim_m)
    has_face, inc, h_vis, r_vis, e_vis, lead_hh, clipped, bleed, used_zoom = meta
    return {
        "box": (round(float(box[0]), 5), round(float(box[1]), 5), round(float(box[2]), 5), round(float(box[3]), 5)),
        "has_face": bool(has_face),
        "face_count": int(total_heads),
        "included_faces": int(inc),
        "head_vis": round(float(h_vis), 3),
        "raw_vis": round(float(r_vis), 3),
        "eye_vis": round(float(e_vis), 3),
        "head_h": round(float(lead_hh), 3),
        "head_clipped": bool(clipped),
        "body_bleed": bool(bleed),
        "zoom": round(float(used_zoom), 2),
        "crop_luma": round(crop_bri, 1),
        "crop_p50": round(crop_p50, 1),
        "crop_p90": round(crop_p90, 1),
        "crop_contrast": round(crop_std, 1),
        "crop_sharp": round(crop_sharp, 1),
        "crop_lum_frac": round(crop_lum_frac, 3),
        "crop_chroma": round(crop_chroma, 3),
        "crop_vivid_c": round(crop_vivid_c, 3),
        "crop_bviv": round(crop_bright_vivid, 3),
        "crop_ex_sat": round(crop_ex_sat, 3),
        "white_frac": round(white_frac, 3),
        "subj_focus": round(subj_focus, 2),
        "empty_frac": round(empty_frac, 3),
        "is_blank_wall": bool(is_blank_wall),
        "top_skin_cut": round(top_skin_cut, 3),
        "side_skin_cut": round(side_skin_cut, 3),
        "rim_slice": round(rim_slice, 3),
        "poly_text_in": round(t_in, 3),
        "poly_text_edge": round(t_edge, 3),
    }


def _slant_core_safe(u: float, v: float, skew_frac: float, margin: float = 0.015) -> bool:
    if v < margin or v > 1.0 - margin:
        return False
    u_l = skew_frac * (1.0 - v) + margin
    u_r = 1.0 - skew_frac * v - margin
    return u_l <= u <= u_r


def _eye_core_safe(u: float, v: float, eye_box_frac: Tuple[float, float, float, float], cx: float, cy: float, rx: float, ry: float, p: float, margin: float = 0.010) -> bool:
    x0_b, y0_b, x1_b, y1_b = eye_box_frac
    cx_p = x0_b + u * (x1_b - x0_b)
    cy_p = y0_b + v * (y1_b - y0_b)
    nx = (cx_p - cx) / rx
    if abs(nx) > 0.87:
        return False
    bound = ry * (max(0.0, 1.0 - nx * nx) ** p)
    return abs(cy_p - cy) <= (bound - margin)


def solve_crop04_v25(rgb: Image.Image, heads: List[Dict[str, Any]], tmap: np.ndarray) -> List[Dict[str, Any]]:
    """04 预告真平行四边形裁剪求解器（竖图单窗 / 横图支持左中右不重叠多窗）。"""
    from app.plugins.mediacovergenerator.style.quality import (
        POSTER_ASPECT,
        TRAILER_CANVAS_H_FRAC,
        TRAILER_CANVAS_W_FRAC,
        TRAILER_SKEW_FRAC,
        TRAILER_WINDOW_ASPECT,
        _box_integral_mean,
        _get_slant_grids,
        _measure_slant_directional_cuts,
        _native_cutout_size,
        _saliency_map_no_face,
        _skin_mask_rgb,
    )

    n, raw_m, safe_m, rim_m, sweet_m, raw_ig, safe_ig = _get_slant_grids()
    gh, gw = n, n
    w_img, h_img = rgb.size
    src_asp = w_img / float(max(1, h_img))
    is_poster = src_asp < POSTER_ASPECT
    base_w, base_h = _native_cutout_size(src_asp, TRAILER_CANVAS_W_FRAC, TRAILER_CANVAS_H_FRAC, TRAILER_WINDOW_ASPECT)
    max_y_lim = 1.0
    max_sx0, max_sy0 = max(0.0, 1.0 - base_w), max(0.0, max_y_lim - base_h)

    sal = _saliency_map_no_face(rgb, is_poster)
    sh, sw = sal.shape
    sm_rgb_nf = np.asarray(rgb.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
    src_chroma_nf = (np.max(sm_rgb_nf, axis=2) - np.min(sm_rgb_nf, axis=2)) / 255.0
    src_skin_nf = _skin_mask_rgb(sm_rgb_nf).astype(np.float32)
    use_skin_guard = 0.008 <= float(src_skin_nf.mean()) <= 0.30
    ys_idx_base = np.linspace(0.0, 1.0, gh, endpoint=False) + 0.5 / gh
    xs_idx_base = np.linspace(0.0, 1.0, gw, endpoint=False) + 0.5 / gw
    sweet_sum = max(1e-4, float(sweet_m.sum()))
    rim_sum = max(1e-4, float(rim_m.sum()))

    scored_cands: List[Tuple[float, Tuple[float, float, float, float], Tuple[Any, ...]]] = []

    if heads:
        max_scale = min(1.16, 1.0 / max(1e-4, base_w), max_y_lim / max(1e-4, base_h))
        raw_scales = [1.0] if is_poster else [1.0, max_scale]
        scales: List[float] = []
        for sc in raw_scales:
            sc_c = max(1.0, min(max_scale, float(sc)))
            if all(abs(sc_c - prev) > 0.04 for prev in scales):
                scales.append(sc_c)

        ideal_v = 0.38 if is_poster else 0.34
        mid_u = 0.50 + TRAILER_SKEW_FRAC * (0.50 - ideal_v)

        for sc in scales:
            win_w, win_h = base_w * sc, base_h * sc
            max_sx, max_sy = max(0.0, 1.0 - win_w), max(0.0, max_y_lim - win_h)
            positions: List[Tuple[float, float]] = []
            if is_poster:
                positions.append((max_sx * 0.5, 0.0))
                if max_sy > 0.02:
                    for sy_v in np.linspace(0.0, max_sy, 17).tolist():
                        positions.append((max_sx * 0.5, float(sy_v)))
                for hd in heads[:3]:
                    positions.append((max_sx * 0.5, max(0.0, min(max_sy, hd["fy0"] - win_h * 0.16))))
            else:
                for sx_v in np.linspace(0.0, max_sx, 17).tolist():
                    for sy_v in (0.0, min(max_sy, 0.05), min(max_sy, 0.12)):
                        positions.append((float(sx_v), float(sy_v)))
                positions.append((max_sx * 0.5, 0.0))
                positions.append((max_sx * 0.5, min(max_sy, 0.06)))
                for hd in heads[:4]:
                    sx_f = max(0.0, min(max_sx, hd["cx"] - win_w * mid_u))
                    sy_f = max(0.0, min(max_sy, hd["cy"] - win_h * ideal_v))
                    positions.append((sx_f, sy_f))
                    positions.append((sx_f, 0.0))
                for i in range(min(3, len(heads))):
                    for j in range(i + 1, min(3, len(heads))):
                        mcx = (heads[i]["cx"] + heads[j]["cx"]) * 0.5
                        mcy = (heads[i]["cy"] + heads[j]["cy"]) * 0.5
                        sx_m = max(0.0, min(max_sx, mcx - win_w * mid_u))
                        sy_m = max(0.0, min(max_sy, mcy - win_h * ideal_v))
                        positions.append((sx_m, sy_m))
                        positions.append((sx_m, 0.0))

            seen_p = set()
            for sx, sy in positions:
                pk = (round(sx, 2), round(sy, 2))
                if pk in seen_p:
                    continue
                seen_p.add(pk)
                obj = 0.0
                any_clipped = False
                included = 0
                min_safe, min_raw = 1.0, 1.0
                max_hh_inc = 0.0
                grp_u0, grp_u1, grp_v0, grp_v1 = 1.0, 0.0, 1.0, 0.0

                for idx_h, hd in enumerate(heads):
                    fu0, fu1 = (hd["fx0"] - sx) / win_w, (hd["fx1"] - sx) / win_w
                    fv0, fv1 = (hd["fy0"] - sy) / win_h, (hd["fy1"] - sy) / win_h
                    hv0 = (hd["hy0"] - sy) / win_h
                    raw_cov = _box_integral_mean(raw_ig, gh, gw, fu0, fv0, fu1, fv1)
                    if raw_cov <= 0.03:
                        continue
                    safe_cov = _box_integral_mean(safe_ig, gh, gw, fu0, fv0, fu1, fv1)
                    cu0, cu1 = fu0 + (fu1 - fu0) * 0.14, fu1 - (fu1 - fu0) * 0.14
                    cv0, cv1 = fv0 + (fv1 - fv0) * 0.12, fv1 - (fv1 - fv0) * 0.12
                    fcx = (fu0 + fu1) * 0.5
                    play_ok = math.hypot(fcx - 0.67, (fv0 + (fv1 - fv0) * 0.42) - 0.875) >= 0.088
                    c_ok = (
                        _slant_core_safe(cu0, cv0, TRAILER_SKEW_FRAC)
                        and _slant_core_safe(cu1, cv0, TRAILER_SKEW_FRAC)
                        and _slant_core_safe(cu0, cv1, TRAILER_SKEW_FRAC)
                        and _slant_core_safe(cu1, cv1, TRAILER_SKEW_FRAC)
                        and play_ok
                    )
                    head_h = fv1 - fv0
                    clean_i = raw_cov >= (0.90 if is_poster else 0.94) and c_ok
                    if clean_i:
                        included += 1
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        max_hh_inc = max(max_hh_inc, head_h)
                        grp_u0, grp_u1 = min(grp_u0, fu0), max(grp_u1, fu1)
                        grp_v0, grp_v1 = min(grp_v0, fv0), max(grp_v1, fv1)
                        obj += (2.40 if idx_h == 0 else 1.55 * hd["weight"]) * (0.70 * raw_cov + 0.30 * safe_cov)
                        if hv0 < 0.0:
                            obj -= min(0.85, abs(hv0) * 3.0)
                    else:
                        any_clipped = True
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        obj -= (6.5 if idx_h == 0 else 5.2 * max(0.65, hd["weight"])) * (1.15 - 0.5 * raw_cov)

                if included >= 1:
                    grp_cx = (grp_u0 + grp_u1) * 0.5
                    grp_cy = (grp_v0 + grp_v1) * 0.5
                    obj -= 1.25 * abs(grp_cx - mid_u) + 0.78 * abs(grp_cy - ideal_v)
                    if is_poster and grp_cy > 0.68:
                        obj -= 5.5 * (grp_cy - 0.68)
                    if not any_clipped:
                        obj += 7.80 if included == 2 else (6.50 if included == 1 else (5.20 if included == 3 else 3.50))
                else:
                    obj -= 14.0

                cand_box = (sx, sy, sx + win_w, sy + win_h)
                t_in, t_edge = _sample_tmap(tmap, cand_box, raw_m, rim_m)
                obj -= (2.2 * t_in + 3.0 * t_edge) if is_poster else (1.4 * t_in + 1.9 * t_edge)

                gx_i = np.clip((sx + xs_idx_base * win_w) * sw, 0, sw - 1).astype(np.int32)
                gy_i = np.clip((sy + ys_idx_base * win_h) * sh, 0, sh - 1).astype(np.int32)
                if is_poster:
                    if sy > 0.02 and use_skin_guard:
                        sk_g = src_skin_nf[gy_i[:, None], gx_i[None, :]]
                        c_top, _ = _measure_slant_directional_cuts(sk_g)
                        obj -= 4.2 * c_top
                    obj -= 0.85 * sy
                else:
                    in_sal = float((sal[gy_i[:, None], gx_i[None, :]] * sweet_m).sum() / sweet_sum)
                    obj += 0.70 * in_sal - 0.90 * abs((sx + win_w * 0.5) - 0.50) - 0.25 * sy

                obj -= 0.95 * abs(1.0 - sc)
                meta = (
                    True, included,
                    (min_safe if included > 0 else 0.0),
                    (min_raw if included > 0 else 0.0),
                    (min_safe if included > 0 else 0.0),
                    max_hh_inc,
                    any_clipped or (included == 0),
                    False,
                    1.0 / sc,
                )
                scored_cands.append((obj, cand_box, meta))
    else:
        win_w, win_h = base_w, base_h
        xs = [0.0] if max_sx0 < 1e-3 else np.linspace(0.0, max_sx0, 17).tolist()
        ys = [0.0] if max_sy0 < 1e-3 else np.linspace(0.0, max_sy0, 15 if is_poster else 9).tolist()
        for sx in xs:
            gx_i = np.clip((sx + xs_idx_base * win_w) * sw, 0, sw - 1).astype(np.int32)
            for sy in ys:
                gy_i = np.clip((sy + ys_idx_base * win_h) * sh, 0, sh - 1).astype(np.int32)
                p_grid = sal[gy_i[:, None], gx_i[None, :]]
                c_grid = src_chroma_nf[gy_i[:, None], gx_i[None, :]]
                in_sweet = float((p_grid * sweet_m).sum() / sweet_sum)
                in_chroma = float((c_grid * sweet_m).sum() / sweet_sum)
                on_rim = float((p_grid * rim_m).sum() / rim_sum)
                obj = in_sweet + 0.90 * min(0.35, in_chroma) - 0.60 * on_rim - (0.75 if is_poster else 0.25) * sy
                if not is_poster:
                    obj -= 1.15 * abs((sx + win_w * 0.5) - 0.50)
                if use_skin_guard:
                    sk_g = src_skin_nf[gy_i[:, None], gx_i[None, :]]
                    c_top, c_side = _measure_slant_directional_cuts(sk_g)
                    sweet_sk = float((sk_g * sweet_m).sum() / sweet_sum)
                    obj += 1.85 * sweet_sk - 3.4 * c_top - 2.6 * c_side
                cand_box = (sx, sy, sx + win_w, sy + win_h)
                t_in, t_edge = _sample_tmap(tmap, cand_box, raw_m, rim_m)
                obj -= (1.6 if is_poster else 0.9) * t_in + (2.2 if is_poster else 1.2) * t_edge
                scored_cands.append((obj, cand_box, (False, 0, 0.0, 0.0, 0.0, 0.0, False, False, 1.0)))

    scored_cands.sort(key=lambda x: -x[0])
    if is_poster:
        _, best_box, best_meta = scored_cands[0]
        fit = measure_patch_v25(rgb, best_box, 4, tmap, best_meta, len(heads))
        fit["slot_id"] = 0
        fit["slot_label"] = "竖图裁"
        return [fit]

    selected: List[Tuple[float, Tuple[float, float, float, float], Tuple[Any, ...], str]] = []
    for obj, box, meta in scored_cands:
        ft_chk = measure_patch_v25(rgb, box, 4, tmap, meta, len(heads))
        if not ft_chk["is_blank_wall"]:
            b0_cx = (box[0] + box[2]) * 0.5
            lbl0 = "横图裁·左窗" if b0_cx < 0.42 else ("横图裁·右窗" if b0_cx > 0.58 else "横图裁·中窗")
            selected.append((obj, box, meta, lbl0))
            break
    if not selected:
        obj, box, meta = scored_cands[0]
        selected.append((obj, box, meta, "横图裁·中窗"))

    if not heads:
        _, box0, meta0, lbl0 = selected[0]
        fit0 = measure_patch_v25(rgb, box0, 4, tmap, meta0, 0)
        fit0["slot_id"] = 0
        fit0["slot_label"] = lbl0
        return [fit0]

    b0_obj = selected[0][0]
    zones = [
        ("横图裁·中窗", 0.40, 0.60, 0.10),
        ("横图裁·左窗", 0.00, 0.42, 0.24),
        ("横图裁·右窗", 0.58, 1.00, 0.24),
    ]
    for z_lbl, cx_lo, cx_hi, min_sep in zones:
        if len(selected) >= 3:
            break
        if any(s[3] == z_lbl for s in selected):
            continue
        for obj, box, meta in scored_cands:
            cx = (box[0] + box[2]) * 0.5
            if not (cx_lo <= cx <= cx_hi):
                continue
            too_close = False
            for _, sbox, _, slbl in selected:
                scx = (sbox[0] + sbox[2]) * 0.5
                req_sep = 0.10 if (z_lbl == "横图裁·中窗" or slbl == "横图裁·中窗") else min_sep
                if abs(cx - scx) < req_sep:
                    too_close = True
                    break
            if too_close:
                continue
            if heads and meta[1] == 0:
                continue
            if heads and meta[6] and obj < b0_obj - 3.5:
                continue
            ft_chk = measure_patch_v25(rgb, box, 4, tmap, meta, len(heads))
            if ft_chk["is_blank_wall"]:
                continue
            selected.append((obj, box, meta, z_lbl))
            break

    out: List[Dict[str, Any]] = []
    for idx_s, (_, box, meta, z_lbl) in enumerate(selected):
        fit = measure_patch_v25(rgb, box, 4, tmap, meta, len(heads))
        fit["slot_id"] = idx_s
        fit["slot_label"] = z_lbl
        out.append(fit)
    return out


def solve_crop16_v25(rgb: Image.Image, heads: List[Dict[str, Any]], tmap: np.ndarray) -> Dict[str, Any]:
    """16 窥视真双弧杏仁眼求解器（防无头躯干、防上下红弧削额头下巴、防片名闯入）。"""
    from app.plugins.mediacovergenerator.style.quality import (
        EYE_BOX_ASPECT,
        EYE_BOX_FRAC,
        EYE_CANVAS_H_FRAC,
        EYE_CANVAS_W_FRAC,
        EYE_CX,
        EYE_CY,
        EYE_POW,
        EYE_RX,
        EYE_RY,
        POSTER_ASPECT,
        _box_integral_mean,
        _get_eye_grids,
        _measure_eye_directional_cuts,
        _native_cutout_size,
        _saliency_map_no_face,
        _skin_mask_rgb,
    )

    rows, cols, raw_m, safe_m, rim_m, sweet_m, raw_ig, safe_ig = _get_eye_grids()
    gh, gw = rows, cols
    w_img, h_img = rgb.size
    src_asp = w_img / float(max(1, h_img))
    is_poster = src_asp < POSTER_ASPECT

    base_w, base_h = _native_cutout_size(src_asp, EYE_CANVAS_W_FRAC, EYE_CANVAS_H_FRAC, EYE_BOX_ASPECT)
    max_y_lim = 0.80 if is_poster else 1.0
    max_sx0, max_sy0 = max(0.0, 1.0 - base_w), max(0.0, max_y_lim - base_h)

    best_box = (max_sx0 * 0.5, 0.0, max_sx0 * 0.5 + base_w, base_h)
    best_meta = (False, 0, 0.0, 0.0, 0.0, 0.0, False, False, 1.0)
    best_obj = -1e9

    if heads:
        max_scale = min(1.16, 1.0 / max(1e-4, base_w), max_y_lim / max(1e-4, base_h))
        min_scale = 1.0 if is_poster else 0.90
        raw_scales = [1.0] if is_poster else [1.0, max_scale]
        scales: List[float] = []
        for sc in raw_scales:
            sc_c = max(min_scale, min(max_scale, float(sc)))
            if all(abs(sc_c - prev) > 0.04 for prev in scales):
                scales.append(sc_c)
        ideal_v = 0.53 if is_poster else 0.52

        for sc in scales:
            win_w, win_h = base_w * sc, base_h * sc
            max_sx, max_sy = max(0.0, 1.0 - win_w), max(0.0, max_y_lim - win_h)
            positions: List[Tuple[float, float]] = []
            if is_poster:
                for sy_v in np.linspace(0.0, min(max_sy, 0.36), 25).tolist():
                    positions.append((max_sx * 0.5, float(sy_v)))
                for hd in heads[:3]:
                    ecy = (hd["ey0"] + hd["ey1"]) * 0.5
                    positions.append((max_sx * 0.5, max(0.0, min(max_sy, ecy - win_h * 0.52))))
            else:
                for sx_v in np.linspace(0.0, max_sx, 13).tolist():
                    for sy_v in (0.0, min(max_sy, 0.03), min(max_sy, 0.07), min(max_sy, 0.12)):
                        positions.append((float(sx_v), float(sy_v)))
                for hd in heads[:3]:
                    sx_f = max(0.0, min(max_sx, hd["cx"] - win_w * 0.50))
                    sy_f = max(0.0, min(max_sy, hd["cy"] - win_h * ideal_v))
                    positions.append((sx_f, sy_f))
                    positions.append((sx_f, 0.0))

            seen_p = set()
            for sx, sy in positions:
                pk = (round(sx, 3), round(sy, 3))
                if pk in seen_p:
                    continue
                seen_p.add(pk)
                obj = 0.0
                protag_ok = False
                any_clipped = False
                any_bleed = False
                included = 0
                min_safe, min_raw, min_eyes = 1.0, 1.0, 1.0
                lead_hh = 0.0
                grp_u0, grp_u1, grp_v0, grp_v1 = 1.0, 0.0, 1.0, 0.0

                for idx_h, hd in enumerate(heads):
                    fu0, fu1 = (hd["fx0"] - sx) / win_w, (hd["fx1"] - sx) / win_w
                    fv0, fv1 = (hd["fy0"] - sy) / win_h, (hd["fy1"] - sy) / win_h
                    eu0, eu1 = (hd["ex0"] - sx) / win_w, (hd["ex1"] - sx) / win_w
                    ev0, ev1 = (hd["ey0"] - sy) / win_h, (hd["ey1"] - sy) / win_h
                    raw_cov = _box_integral_mean(raw_ig, gh, gw, fu0, fv0, fu1, fv1)
                    if idx_h > 0 and raw_cov <= 0.04:
                        if is_poster and (-0.58 <= fv1 <= 0.12) and (0.10 <= (fu0 + fu1) * 0.5 <= 0.90):
                            obj -= 6.5
                            any_clipped = True
                            any_bleed = True
                        continue
                    eyes_raw_cov = _box_integral_mean(raw_ig, gh, gw, eu0, ev0, eu1, ev1)
                    safe_cov = _box_integral_mean(safe_ig, gh, gw, fu0, fv0, fu1, fv1)
                    face_h = fv1 - fv0

                    if is_poster:
                        e_cy = (ev0 + ev1) * 0.5
                        e_cx = (eu0 + eu1) * 0.5
                        gaze_ok = (
                            _eye_core_safe(e_cx, e_cy, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW, margin=0.0)
                            and _eye_core_safe(eu0, e_cy, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW, margin=0.0)
                            and _eye_core_safe(eu1, e_cy, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW, margin=0.0)
                        )
                        clean_i = eyes_raw_cov >= 0.88 and gaze_ok and raw_cov >= 0.68 and face_h <= 1.05
                    else:
                        cu0, cu1 = fu0 + (fu1 - fu0) * 0.14, fu1 - (fu1 - fu0) * 0.14
                        cv0, cv1 = fv0 + (fv1 - fv0) * 0.10, fv1 - (fv1 - fv0) * 0.10
                        c_ok = (
                            _eye_core_safe(cu0, cv0, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW)
                            and _eye_core_safe(cu1, cv0, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW)
                            and _eye_core_safe(cu0, cv1, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW)
                            and _eye_core_safe(cu1, cv1, EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_RX, EYE_RY, EYE_POW)
                        )
                        clean_i = raw_cov >= 0.92 and eyes_raw_cov >= 0.94 and c_ok and face_h <= 0.72 and fv0 >= 0.12

                    if clean_i:
                        if idx_h == 0:
                            protag_ok = True
                            lead_hh = face_h
                        included += 1
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        min_eyes = min(min_eyes, eyes_raw_cov)
                        grp_u0, grp_u1 = min(grp_u0, fu0), max(grp_u1, fu1)
                        grp_v0, grp_v1 = min(grp_v0, fv0), max(grp_v1, fv1)
                        obj += (2.60 if idx_h == 0 else 1.25 * hd["weight"]) * (0.35 * raw_cov + 0.65 * eyes_raw_cov)
                        if (not is_poster) and face_h > 0.54:
                            obj -= (face_h - 0.54) * 4.5
                    else:
                        any_clipped = True
                        min_safe = min(min_safe, safe_cov)
                        min_raw = min(min_raw, raw_cov)
                        min_eyes = min(min_eyes, eyes_raw_cov)
                        obj -= (11.0 if idx_h == 0 else 7.5 * max(0.65, hd["weight"])) * (1.15 - 0.5 * eyes_raw_cov)

                if protag_ok and included >= 1:
                    grp_cx = (grp_u0 + grp_u1) * 0.5
                    grp_cy = (grp_v0 + grp_v1) * 0.5
                    obj -= 1.30 * abs(grp_cx - 0.50) + 0.95 * abs(grp_cy - ideal_v)
                    if not any_clipped:
                        obj += 7.2 if included <= 2 else (5.6 if included == 3 else 3.2)
                elif not protag_ok:
                    obj -= 6.0

                cand_box = (sx, sy, sx + win_w, sy + win_h)
                t_in, t_edge = _sample_tmap(tmap, cand_box, raw_m, rim_m)
                obj -= 2.8 * t_in + 3.6 * t_edge
                obj -= 0.25 * abs(1.0 - sc) + (1.05 if is_poster else 0.70) * sy

                if obj > best_obj:
                    best_obj = obj
                    best_box = cand_box
                    best_meta = (
                        True, included,
                        (min_safe if included > 0 else 0.0),
                        (min_raw if included > 0 else 0.0),
                        (min_eyes if included > 0 else 0.0),
                        lead_hh,
                        any_clipped or (not protag_ok) or (included == 0),
                        any_bleed,
                        1.0 / sc,
                    )
    else:
        win_w, win_h = base_w, base_h
        sal = _saliency_map_no_face(rgb, is_poster)
        sh, sw = sal.shape
        sm_rgb_nf = np.asarray(rgb.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
        src_skin_nf = _skin_mask_rgb(sm_rgb_nf).astype(np.float32)
        use_skin_guard = 0.006 <= float(src_skin_nf.mean()) <= 0.30
        ys_idx_base = np.linspace(0.0, 1.0, gh, endpoint=False) + 0.5 / gh
        xs_idx_base = np.linspace(0.0, 1.0, gw, endpoint=False) + 0.5 / gw
        sweet_sum = max(1e-4, float(sweet_m.sum()))
        rim_sum = max(1e-4, float(rim_m.sum()))
        xs = [0.0] if max_sx0 < 1e-3 else np.linspace(0.0, max_sx0, 13).tolist()
        y_cap = min(max_sy0, 0.14 if is_poster else 0.045)
        ys = [0.0] if y_cap < 1e-3 else np.linspace(0.0, y_cap, 7).tolist()
        for sx in xs:
            gx_i = np.clip((sx + xs_idx_base * win_w) * sw, 0, sw - 1).astype(np.int32)
            for sy in ys:
                gy_i = np.clip((sy + ys_idx_base * win_h) * sh, 0, sh - 1).astype(np.int32)
                p_grid = sal[gy_i[:, None], gx_i[None, :]]
                in_sweet = float((p_grid * sweet_m).sum() / sweet_sum)
                on_rim = float((p_grid * rim_m).sum() / rim_sum)
                obj = in_sweet - 0.62 * on_rim - (1.00 if is_poster else 2.40) * sy
                if not is_poster:
                    obj -= 0.30 * abs((sx + win_w * 0.5) - 0.52)
                if use_skin_guard:
                    sk_g = src_skin_nf[gy_i[:, None], gx_i[None, :]]
                    c_top, c_side = _measure_eye_directional_cuts(sk_g)
                    sweet_sk = float((sk_g * sweet_m).sum() / sweet_sum)
                    obj += 0.55 * sweet_sk - 3.8 * c_top - 2.6 * c_side
                cand_box = (sx, sy, sx + win_w, sy + win_h)
                t_in, t_edge = _sample_tmap(tmap, cand_box, raw_m, rim_m)
                obj -= 2.2 * t_in + 3.0 * t_edge
                if obj > best_obj:
                    best_obj = obj
                    best_box = cand_box
                    best_meta = (False, 0, 0.0, 0.0, 0.0, 0.0, False, False, 1.0)

    return measure_patch_v25(rgb, best_box, 16, tmap, best_meta, len(heads))


# =========================================================================
# 4. 04 预告 & 16 窥视 v25 本地 + AI 融合评分器
# =========================================================================

def score_crop04_local_v25(
    src_v23_score: float,
    show_max_v23_score: float,
    is_poster: bool,
    meta: Dict[str, float],
    fit: Dict[str, Any],
) -> Tuple[float, float, str, List[str]]:
    """04 预告 v25 紧凑 13 特征本地打分器，返回 (raw_ls, plugin_score, tier, reasons)。"""
    if fit.get("is_blank_wall"):
        return -15.0, -4.0, "bad", ["纯色空墙无主体"]

    has_face = 1.0 if fit.get("has_face") else 0.0
    inc = int(fit.get("included_faces", 0))
    tot = int(fit.get("face_count", 0))
    clipped = 1.0 if fit.get("head_clipped") else 0.0
    luma = float(fit.get("crop_luma", 110.0))
    p50 = float(fit.get("crop_p50", 110.0))
    ti = float(fit.get("poly_text_in", 0.0))
    te = float(fit.get("poly_text_edge", 0.0))
    crop_text_pen = max(0.0, ti - 0.22) * 1.4 + max(0.0, te - 0.30) * 0.8
    crop_too_dark = max(0.0, (72.0 - luma) / 30.0) + 0.5 * max(0.0, (60.0 - p50) / 30.0)

    fv = {
        "v23_src_score": float(src_v23_score),
        "show_max_ls": float(show_max_v23_score),
        "is_poster": 1.0 if is_poster else 0.0,
        "yr_old_pen": float(meta.get("yr_old_pen", 0.0)),
        "yr_ancient": float(meta.get("yr_ancient", 0.0)),
        "clean_1_2_faces": 1.0 if (has_face and not clipped and 1 <= inc <= 2) else 0.0,
        "clipped_face": clipped,
        "crowded_faces": max(0.0, float(tot - 2)) if tot >= 3 else 0.0,
        "faceless_any": 1.0 - has_face,
        "crop_too_dark": crop_too_dark,
        "crop_text_pen": crop_text_pen,
        "src_bright_studio": float(meta.get("bright_studio_keyart", 0.0)),
        "src_dark_blurry_ss": float(meta.get("dark_blurry_ss", 0.0)),
    }
    raw_ls = _eval_linear_model(fv, _CROP04_WEIGHTS)
    reasons: List[str] = []
    if fv["yr_old_pen"] >= 0.7:
        reasons.append("年代偏老旧")
    if crop_text_pen >= 0.25:
        reasons.append("片名大字闯入斜窗")
    if clipped > 0.5:
        reasons.append("斜边疑似削切人物")
    if fv["crowded_faces"] >= 1.5:
        reasons.append("多人拥挤易切边")
    if fv["faceless_any"] > 0.5:
        reasons.append("无明确人物焦点")
    if crop_too_dark >= 0.45:
        reasons.append("斜窗偏暗不够亮眼")

    if fv["yr_ancient"] >= 0.8:
        tier = "bad"
    elif raw_ls >= THRESHOLDS_V25["local_crop04_great"] and not clipped and crop_text_pen < 0.25:
        tier = "great"
    elif raw_ls >= THRESHOLDS_V25["local_crop04_ok"]:
        tier = "ok"
    else:
        tier = "bad"

    # 竖图海报优先加分（无切脸且无大片片名闯入时）
    rank_ls = raw_ls + (
        THRESHOLDS_V25["local_crop04_poster_bonus"]
        if (is_poster and not clipped and ti < 0.30)
        else 0.0
    )
    plugin_score = (rank_ls - THRESHOLDS_V25["local_crop04_ok"]) * 0.48 + 0.30
    if fv["yr_ancient"] >= 0.8:
        plugin_score = min(plugin_score, -1.8)
    return round(raw_ls, 3), round(max(-4.0, min(5.2, plugin_score)), 4), tier, reasons


def score_crop04_ai_v25(
    *,
    s15: float,
    k15: str,
    n15: str,
    src_v13_fused: float,
    show_max_v13_fused: float,
    src_pb_as: float,
    src_pb_kind: str,
    poster_pb_kind: str,
    local_c4_raw: float,
    is_poster: bool,
    production_year: Optional[int],
    meta: Dict[str, float],
    fit: Dict[str, Any],
) -> Tuple[float, float, str, Optional[str]]:
    """04 预告 V15+v13+v25 融合判定器，返回 (ai_fused, plugin_score, tier, veto_reason)。"""
    yr = int(production_year or 2020)
    ai_fused = (
        0.55 * float(s15)
        + 0.45 * max(0.0, min(12.0, float(src_v13_fused)))
        + 0.35 * max(-5.0, min(5.0, float(local_c4_raw)))
        + 0.15 * max(0.0, min(12.0, float(show_max_v13_fused)))
    )
    luma = float(fit.get("crop_luma", 110.0))
    p50 = float(fit.get("crop_p50", 110.0))
    ch = float(fit.get("crop_chroma", 0.15))
    fc = int(fit.get("face_count", 0))
    hmud = float(meta.get("heavy_muddy_frac", 0.0))

    veto_reason: Optional[str] = None
    if fit.get("is_blank_wall"):
        veto_reason = "纯色空墙无主体"
    elif k15 in ("text", "empty", "tacky"):
        t_cn = {"text": "片名大字切残拦截", "empty": "无主体空景拦截", "tacky": "土气质感拦截"}[k15]
        veto_reason = f"{t_cn}：{n15}" if n15 else t_cn
    elif k15 == "vintage" and (yr <= 2013 or src_pb_kind == "vintage"):
        veto_reason = f"老旧画风拦截：{n15}" if n15 else "老旧画风拦截"
    elif yr <= 2005 and s15 < 7.5:
        veto_reason = f"早期年代拦截：{n15}" if n15 else "早期年代画质拦截"
    elif k15 == "cut" and (fit.get("head_clipped") or src_pb_as < 6.6 or ai_fused < 8.20):
        veto_reason = f"斜边切人拦截：{n15}" if n15 else "斜边切人拦截"
    elif is_poster and luma < 74.0 and p50 < 64.0 and hmud >= 0.25 and s15 < 7.5:
        veto_reason = f"暗沉过浓色调拦截：{n15}" if n15 else "暗沉过浓色调拦截"
    elif is_poster and luma < 90.0 and p50 < 75.0 and ch <= 0.125 and fc >= 3 and local_c4_raw < 0.0 and src_pb_as < 7.0:
        veto_reason = f"低沉老旧色调拦截：{n15}" if n15 else "低沉老旧色调拦截"
    elif (src_pb_kind == "empty" and s15 < 7.8) or ((not is_poster) and poster_pb_kind == "empty" and s15 < 7.0):
        veto_reason = f"无主体特效杂乱拦截：{n15}" if n15 else "无主体特效杂乱拦截"

    hi_ai_rescue = (
        k15 in ("elite", "ok")
        and yr >= 2012
        and (
            (s15 >= 8.4 and src_pb_as >= 7.5 and ai_fused >= 7.15)
            or (s15 >= 7.5 and src_pb_as >= 7.4 and ai_fused >= 7.00 and luma >= 120.0)
        )
    )

    if veto_reason:
        tier = "bad"
    elif ai_fused >= THRESHOLDS_V25["ai_crop04_great"] and s15 >= 7.8 and k15 in ("elite", "ok") and not fit.get("head_clipped"):
        tier = "great"
    elif (ai_fused >= THRESHOLDS_V25["ai_crop04_ok"] and local_c4_raw >= -2.6) or hi_ai_rescue:
        tier = "ok"
    else:
        tier = "bad"

    rank_f = ai_fused
    if tier == "bad":
        rank_f -= 4.0
    elif k15 == "cut":
        rank_f -= 2.0
    if is_poster and tier in ("great", "ok") and k15 != "cut" and not fit.get("head_clipped"):
        rank_f += THRESHOLDS_V25["ai_crop04_poster_bonus"]

    # 映射到 quality.py 统一刻度：ok >= +0.40, great >= +3.30, bad/veto <= -1.20
    if tier == "bad":
        plugin_score = min(-1.10, (rank_f - THRESHOLDS_V25["ai_crop04_ok"]) * 0.55)
    else:
        plugin_score = (rank_f - THRESHOLDS_V25["ai_crop04_ok"]) * 0.90 + 0.45
        if tier == "great":
            plugin_score = max(3.25, plugin_score)
    return round(ai_fused, 3), round(max(-5.5, min(6.5, plugin_score)), 4), tier, veto_reason


def genre_dark_tier_v25(genres: Optional[List[str]], year: Optional[int]) -> float:
    """16 窥视暗黑题材分层（恐怖/血腥 2.0 -> 惊悚犯罪 1.5 -> 纯悬疑 0.5 -> 普通 0.0 -> 非恐怖动画 -0.8 -> 喜剧甜宠 -1.5）。"""
    g_low = " ".join(str(x) for x in (genres or [])).lower()
    yr = int(year or 2020)
    is_anim = any(k in g_low for k in _ANIMATION_KEYS)
    has_bright = any(k in g_low for k in _BRIGHT_CLASH_KEYS)
    has_horror = any(k in g_low for k in _HORROR_KEYS)
    has_ct = any(k in g_low for k in _CRIME_THRILLER_KEYS)
    has_mys = any(k in g_low for k in _MYSTERY_KEYS)
    has_fan = any(k in g_low for k in _FANTASY_KEYS)

    if has_horror:
        if has_bright and yr < 2002:
            return -1.5
        return 2.0
    if is_anim:
        return -0.8
    if has_ct:
        if any(k in g_low for k in ("爱情", "romance", "儿童", "kids")):
            return 0.0
        return 1.5
    if has_mys:
        if has_bright or has_fan:
            return 0.0
        return 0.5
    if has_bright:
        return -1.5
    return 0.0


def score_crop16_local_v25(
    meta: Dict[str, float],
    fit: Dict[str, Any],
    genres: Optional[List[str]],
    year: Optional[int],
    is_poster: bool,
) -> Tuple[float, float, str, List[str]]:
    """16 窥视 v21/v24 100%-精准度暗黑恐怖血脉眼本地打分器。"""
    if fit.get("is_blank_wall"):
        return -15.0, -4.5, "bad", ["纯色空墙/无主体"]

    tier_g = genre_dark_tier_v25(genres, year)
    s = 0.0
    reasons: List[str] = []

    if tier_g >= 2.0:
        s += 4.30
    elif tier_g >= 1.5:
        s += 2.80
    elif tier_g >= 0.5:
        s += 0.15  # v21 修正：纯悬疑无恐怖/犯罪不给过高白送分
    elif tier_g == 0.0:
        s -= 2.20
        reasons.append("非恐怖/犯罪题材偏离血脉眼")
    elif tier_g > -1.2:
        s -= 3.20
        reasons.append("非恐怖动画违和写实血脉眼")
    else:
        s -= 5.00
        reasons.append("轻松/喜剧题材违和血脉眼")

    p50_b = float(meta.get("p50", 100.0))
    bri_b = float(meta.get("bri", 100.0))
    pastel_b = float(meta.get("pastel_airy_frac", 0.0))
    white_b = float(meta.get("pure_white_frac", 0.0))
    sat_b = float(meta.get("sat_mean", 0.0))
    cf_b = float(meta.get("cf", 0.0))
    h2s_b = float(meta.get("hard_to_soft", 0.15))
    sharp_b = float(meta.get("sharp", 300.0))

    if not is_poster:
        if 22.0 <= p50_b <= 82.0 and 26.0 <= bri_b <= 86.0:
            s += 1.05
        elif p50_b < 14.0 or bri_b < 16.0:
            s -= 1.60
        elif p50_b > 96.0 or bri_b > 98.0 or pastel_b > 0.30:
            s -= 3.40
        if 0.4 <= tier_g < 1.0 and bri_b > 62.0:
            s -= 1.20
    else:
        if 18.0 <= p50_b <= 98.0:
            s += 0.75
        elif p50_b > 145.0 or white_b > 0.35 or pastel_b > 0.38:
            s -= 3.00

    if tier_g < 2.0 and sat_b > 0.54 and cf_b > 36.0:
        s -= min(2.80, (sat_b - 0.54) * 14.0 + 0.80)
        reasons.append("原图色彩过浓艳")
    if h2s_b > 0.22:
        s -= min(2.20, (h2s_b - 0.22) * 10.0)
    if sharp_b < 150.0:
        s -= 1.25

    yr = int(year) if (year and year > 1900) else None
    if yr:
        if tier_g >= 2.0:
            if yr < 2005:
                s -= min(2.0, (2005 - yr) * 0.20)
        else:
            era = 1.0 / (1.0 + math.exp(-(float(yr) - 2016.0) / 2.8))
            s += (era - 0.5) * 1.80
            if yr < 2016:
                s -= min(2.80, (2016 - yr) * 0.38)
                reasons.append("年代偏早画质显旧")

    luma = float(fit.get("crop_luma", 99.0))
    p50 = float(fit.get("crop_p50", 99.0))
    p90 = float(fit.get("crop_p90", 150.0))
    ch = float(fit.get("crop_chroma", 0.5))
    viv = float(fit.get("crop_vivid_c", 0.0))
    bviv = float(fit.get("crop_bviv", 0.0))
    wf = float(fit.get("white_frac", 0.0))
    clean_gaze = bool(fit.get("has_face") and (not fit.get("head_clipped")) and fit.get("included_faces", 0) >= 1 and fit.get("eye_vis", 0.0) >= 0.90)

    viv_cap = 0.165 if (luma <= 78.0 and bviv <= 0.045 and tier_g >= 1.5) else 0.12
    white_bright_bad = (wf > 0.24) or (wf > 0.08 and p50 > 90.0)

    if 33.0 <= luma <= 78.0 and 27.0 <= p50 <= 80.0 and ch <= 0.195 and viv <= viv_cap and bviv <= 0.045 and not white_bright_bad:
        s += 2.20 + (0.70 if (ch <= 0.13 and luma <= 70.0) else 0.0)
    elif luma < 33.0 or p50 < 27.0:
        s -= 3.40
        reasons.append("眼窗死黑看不清主体")
    elif luma > 84.0 or p50 > 82.0 or white_bright_bad:
        over = max(luma - 82.0, p50 - 80.0, 0.0)
        s -= 2.80 + min(3.20, over / 11.0)
        reasons.append("眼窗色调偏亮违和暗黑血脉")

    if ch > 0.205:
        s -= min(4.40, (ch - 0.205) * 20.0)
        reasons.append("眼窗色彩过鲜艳违和")
    if viv > viv_cap:
        s -= min(3.80, (viv - viv_cap) * 16.0)
    if bviv > 0.045:
        s -= min(4.00, (bviv - 0.045) * 22.0)
    if p90 > 185.0 and ch > 0.16:
        s -= min(2.40, (p90 - 185.0) / 20.0)
    if float(fit.get("crop_contrast", 40.0)) < 22.0:
        s -= 0.90
    if float(fit.get("crop_sharp", 300.0)) < 160.0:
        s -= 1.20
    if 0.4 <= tier_g < 1.0 and (not is_poster) and luma > 54.0:
        s -= 1.80
        reasons.append("纯悬疑无恐怖氛围且不够阴暗")

    head_h = float(fit.get("head_h", 0.0))
    if is_poster and clean_gaze and ch <= 0.195 and luma <= 78.0 and viv <= viv_cap:
        if head_h >= 0.24:
            s += 1.55 if tier_g >= 1.5 else 0.70
        else:
            s -= 1.40
            reasons.append("群像人物过小缺乏凝视焦点")

    ti = float(fit.get("poly_text_in", 0.0))
    te = float(fit.get("poly_text_edge", 0.0))
    if ti >= 0.28 or te >= 0.42:
        s -= min(5.20, max(0.0, ti - 0.18) * 7.5 + max(0.0, te - 0.28) * 5.0)
        reasons.append("片名大字闯入杏仁眼")

    if fit.get("body_bleed"):
        s -= 3.80
        reasons.append("画面残留无头躯干/衣领")

    if fit.get("has_face"):
        if (not fit.get("head_clipped")) and fit.get("included_faces", 0) >= 1:
            inc = int(fit.get("included_faces", 0))
            if inc <= 2:
                s += 1.85
            elif inc == 3:
                s += 0.35
            else:
                s -= 1.80
                reasons.append("多人挤进尖锐眼角")
            if is_poster and int(fit.get("face_count", 0)) >= 4 and inc < int(fit.get("face_count", 0)):
                s -= 1.50
                reasons.append("群像海报裁窗易切人")
        else:
            s -= 2.80
            reasons.append("弯曲眼睑/眼角削切人物")
        if (not is_poster) and int(fit.get("face_count", 0)) >= 4 and int(fit.get("included_faces", 0)) >= 4:
            s -= 1.80
    else:
        s -= 0.90 if tier_g >= 2.0 else 2.20
        if float(fit.get("subj_focus", 1.0)) < 0.95 or float(fit.get("empty_frac", 0.0)) > 0.78:
            s -= 1.20

    if not clean_gaze:
        tsc = float(fit.get("top_skin_cut", 0.0))
        ssc = float(fit.get("side_skin_cut", 0.0))
        if tsc >= 0.26:
            s -= 2.50
        elif tsc >= 0.17:
            s -= 0.90
        if ssc >= 0.25:
            s -= 2.40
        elif ssc >= 0.16:
            s -= 0.85
        if float(fit.get("rim_slice", 0.0)) > 0.38:
            s -= 0.90 * float(fit.get("rim_slice", 0.0))

    hard_fail = (
        tier_g < 0.0
        or luma > 84.0 or p50 > 82.0 or luma < 33.0 or p50 < 27.0
        or ch > 0.20 or bviv > 0.045
        or bool(fit.get("body_bleed"))
    )
    if hard_fail:
        tier = "bad"
    elif s >= THRESHOLDS_V25["local_crop16_great"]:
        tier = "great"
    elif s >= THRESHOLDS_V25["local_crop16_ok"]:
        tier = "ok"
    else:
        tier = "bad"

    plugin_score = (s - THRESHOLDS_V25["local_crop16_ok"]) * 0.52 + 0.35
    if hard_fail:
        plugin_score = min(plugin_score, -1.50)
    return round(s, 3), round(max(-5.5, min(5.5, plugin_score)), 4), tier, reasons


def score_crop16_ai_v25(
    *,
    ai_score: float,
    ai_note: str,
    local_c16_raw: float,
    is_poster: bool,
    source_pb_kind: str,
    genres: Optional[List[str]],
    production_year: Optional[int],
    fit: Dict[str, Any],
) -> Tuple[float, str, Optional[str]]:
    """16 窥视 v24+v9 AI 判定器（含《怪物》非恐怖横图截图感拦截与 2010 年前非恐怖拦截）。"""
    tier_g = genre_dark_tier_v25(genres, production_year)
    horror = tier_g >= 2.0
    yr = int(production_year or 2020)
    luma = float(fit.get("crop_luma", 99.0))
    ch = float(fit.get("crop_chroma", 0.5))
    bviv = float(fit.get("crop_bviv", 0.0))

    veto: Optional[str] = None
    if fit.get("is_blank_wall"):
        veto = "纯色空墙无主体"
    elif tier_g < 0.0:
        veto = "非恐怖动画/轻松题材违和血脉眼"
    elif luma > 96.0 or ch > 0.215 or bviv > 0.055:
        veto = f"眼窗过亮/过鲜艳(亮{luma:.0f}/色度{ch:.2f})"
    elif (not horror) and (not is_poster) and source_pb_kind == "still":
        veto = "横图随手截图感拦截（优先暗黑竖图）"
    elif (not horror) and yr <= 2010 and local_c16_raw < 4.5:
        veto = "年代偏旧非恐怖拦截"

    if veto:
        return min(-1.80, (ai_score - 6.8) * 0.5 - 2.2), "bad", veto

    if ai_score >= THRESHOLDS_V25["ai_crop16_great"] and luma <= 84.0 and ch <= 0.20:
        tier = "great"
        plugin_score = 3.20 + (ai_score - 8.0) * 1.15 + max(-0.4, min(0.6, (local_c16_raw - 6.2) * 0.12))
    elif ai_score >= THRESHOLDS_V25["ai_crop16_ok"] and luma <= 95.0:
        tier = "ok"
        plugin_score = 0.50 + (ai_score - 6.8) * 1.65 + max(-0.3, min(0.4, (local_c16_raw - 6.2) * 0.10))
    else:
        tier = "bad"
        plugin_score = min(-1.10, (ai_score - 6.8) * 0.90 - 0.80)

    return round(max(-5.5, min(6.5, plugin_score)), 4), tier, None
