"""
人脸检测：用 numpy 执行 OpenCV 格式的 LBP 级联模型，不需要额外安装 OpenCV。

模型放在 style/cascades 目录：真人正脸、真人侧脸来自 OpenCV，动画脸来自 lbpcascade_animeface。
检测结果只用于决定怎样取景，宁可漏检（退回按内容取景）也不要误检，所以合并框时要求足够多的相邻命中。
"""
import math
import threading
import xml.etree.ElementTree as ElementTree
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image

CASCADE_DIR = Path(__file__).parent / "cascades"
# 检测用的图长边。够看清画面里偏小的脸，又不至于太慢
DETECT_SIZE = 512
# 模型文件、水平翻转再检测一遍（模型只认一个朝向）、合并所需的最少相邻命中、缩放步长
# frontal（45×45）速度比 anime（24×24）快 4~5 倍且真人检出更准，排在首位以便尽早命中
CASCADES = {
    "frontal": ("lbpcascade_frontalface_improved.xml", False, 3, 1.15),
    "anime": ("lbpcascade_animeface.xml", False, 3, 1.15),
    "profile": ("lbpcascade_profileface.xml", True, 4, 1.15),
}
# 什么都没找到时放宽到这个命中数
WEAK_NEIGHBORS = 2
# 同一张图生成多款风格时不重复检测
RESULT_CACHE_SIZE = 1024

_cache = {}
_cache_lock = threading.Lock()
_results = OrderedDict()


class Cascade:
    """解析后的级联模型。每个弱分类器用一个 LBP 特征查 256 位的表。"""

    def __init__(self, path):
        root = ElementTree.parse(path).getroot().find("cascade")
        self.width = int(root.findtext("width"))
        self.height = int(root.findtext("height"))
        features = [[int(value) for value in item.findtext("rect").split()] for item in root.find("features")]
        self.features = np.array(features, dtype=np.int32)
        self.stages = []
        for stage in root.find("stages"):
            threshold = float(stage.findtext("stageThreshold")) - 1e-5
            feature_ids, subsets, leaves = [], [], []
            for weak in stage.find("weakClassifiers"):
                nodes = weak.findtext("internalNodes").split()
                feature_ids.append(int(nodes[2]))
                subsets.append([int(value) & 0xFFFFFFFF for value in nodes[3:11]])
                leaves.append([float(value) for value in weak.findtext("leafValues").split()])
            self.stages.append((threshold, feature_ids, np.array(subsets, dtype=np.uint32), np.array(leaves, dtype=np.float32)))


def _load(name):
    with _cache_lock:
        if name not in _cache:
            path = CASCADE_DIR / CASCADES[name][0]
            _cache[name] = Cascade(path) if path.is_file() else None
        return _cache[name]


def _lbp_codes(integral, xs, ys, feature):
    """窗口内一个特征的 LBP 编码：3×3 宫格，周围八格和中间一格比大小。"""
    fx, fy, fw, fh = feature
    # 宫格的 16 个交点只查一次积分图，九个格子的和都由它们算出
    left = xs + fx
    top = ys + fy
    x1, x2, x3 = left + fw, left + fw * 2, left + fw * 3
    y1, y2, y3 = top + fh, top + fh * 2, top + fh * 3
    p00, p01, p02, p03 = integral[top, left], integral[top, x1], integral[top, x2], integral[top, x3]
    p10, p11, p12, p13 = integral[y1, left], integral[y1, x1], integral[y1, x2], integral[y1, x3]
    p20, p21, p22, p23 = integral[y2, left], integral[y2, x1], integral[y2, x2], integral[y2, x3]
    p30, p31, p32, p33 = integral[y3, left], integral[y3, x1], integral[y3, x2], integral[y3, x3]
    center = p22 - p12 - p21 + p11
    return (((p11 - p01 - p10 + p00) >= center) * 128
            + ((p12 - p02 - p11 + p01) >= center) * 64
            + ((p13 - p03 - p12 + p02) >= center) * 32
            + ((p23 - p13 - p22 + p12) >= center) * 16
            + ((p33 - p23 - p32 + p22) >= center) * 8
            + ((p32 - p22 - p31 + p21) >= center) * 4
            + ((p31 - p21 - p30 + p20) >= center) * 2
            + ((p21 - p11 - p20 + p10) >= center) * 1)


def _scan(cascade, gray, step):
    """在一个尺度上滑动窗口，逐级淘汰，返回通过全部级联的窗口左上角（int32 1D 扁平索引加速，结果逐像素等价）。"""
    height, width = gray.shape
    if height < cascade.height + 1 or width < cascade.width + 1:
        return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32)
    w1 = width + 1
    integral = np.zeros((height + 1, w1), dtype=np.int32)
    np.cumsum(gray, axis=0, dtype=np.int32, out=integral[1:, 1:])
    np.cumsum(integral[1:, 1:], axis=1, dtype=np.int32, out=integral[1:, 1:])
    flat = integral.ravel()
    grid_y, grid_x = np.mgrid[0:height - cascade.height + 1:step, 0:width - cascade.width + 1:step]
    xs = grid_x.ravel().astype(np.int32)
    ys = grid_y.ravel().astype(np.int32)
    base_idx = ys * w1 + xs
    feats = cascade.features
    for threshold, feature_ids, subsets, leaves in cascade.stages:
        n = base_idx.size
        if not n:
            break
        scores = np.zeros(n, dtype=np.float32)
        for weak, feature_id in enumerate(feature_ids):
            fx, fy, fw, fh = (
                int(feats[feature_id, 0]),
                int(feats[feature_id, 1]),
                int(feats[feature_id, 2]),
                int(feats[feature_id, 3]),
            )
            r0 = base_idx + (fy * w1 + fx)
            r1 = r0 + fh * w1
            r2 = r1 + fh * w1
            r3 = r2 + fh * w1
            fw2 = fw + fw
            fw3 = fw2 + fw

            p00, p01, p02, p03 = flat[r0], flat[r0 + fw], flat[r0 + fw2], flat[r0 + fw3]
            p10, p11, p12, p13 = flat[r1], flat[r1 + fw], flat[r1 + fw2], flat[r1 + fw3]
            p20, p21, p22, p23 = flat[r2], flat[r2 + fw], flat[r2 + fw2], flat[r2 + fw3]
            p30, p31, p32, p33 = flat[r3], flat[r3 + fw], flat[r3 + fw2], flat[r3 + fw3]

            center = p22 - p12 - p21 + p11
            codes = (
                ((p11 - p01 - p10 + p00) >= center).astype(np.uint32) << 7
            ) | (
                ((p12 - p02 - p11 + p01) >= center).astype(np.uint32) << 6
            ) | (
                ((p13 - p03 - p12 + p02) >= center).astype(np.uint32) << 5
            ) | (
                ((p23 - p13 - p22 + p12) >= center).astype(np.uint32) << 4
            ) | (
                ((p33 - p23 - p32 + p22) >= center).astype(np.uint32) << 3
            ) | (
                ((p32 - p22 - p31 + p21) >= center).astype(np.uint32) << 2
            ) | (
                ((p31 - p21 - p30 + p20) >= center).astype(np.uint32) << 1
            ) | (
                ((p21 - p11 - p20 + p10) >= center).astype(np.uint32)
            )
            hit = (subsets[weak][codes >> 5] >> (codes & 31)) & 1
            scores += np.where(hit, leaves[weak, 0], leaves[weak, 1])
        keep = scores >= threshold
        base_idx = base_idx[keep]
        xs = xs[keep]
        ys = ys[keep]
    return xs, ys


def _overlap(first, second):
    """两个框的相交面积占较小框的比例。"""
    x0, y0 = max(first[0], second[0]), max(first[1], second[1])
    x1, y1 = min(first[0] + first[2], second[0] + second[2]), min(first[1] + first[3], second[1] + second[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0) / float(min(first[2] * first[3], second[2] * second[3]))


def _group(boxes):
    """把位置和大小都接近的命中框归成一组，和 OpenCV 的 groupRectangles 思路相同。返回 [(框, 命中数)]。"""
    groups = []
    for box in boxes:
        for group in groups:
            mean = group["sum"] / group["count"]
            delta = 0.2 * (min(box[2], mean[2]) + min(box[3], mean[3])) * 0.5
            if (abs(box[0] - mean[0]) <= delta and abs(box[1] - mean[1]) <= delta
                    and abs(box[0] + box[2] - mean[0] - mean[2]) <= delta
                    and abs(box[1] + box[3] - mean[1] - mean[3]) <= delta):
                group["sum"] += box
                group["count"] += 1
                break
        else:
            groups.append({"sum": np.array(box, dtype=np.float64), "count": 1})
    return [(group["sum"] / group["count"], group["count"]) for group in groups]


def _detect_one(cascade, source, scale_step, min_face, max_face):
    """多尺度检测，返回 [(x, y, w, h, 命中数)]，坐标对应 source。"""
    width, height = source.size
    boxes = []
    scale = max(1.0, min_face / float(cascade.width))
    while True:
        window = cascade.width * scale, cascade.height * scale
        if window[0] > min(width, max_face) or window[1] > min(height, max_face):
            break
        scaled_w, scaled_h = int(round(width / scale)), int(round(height / scale))
        if scale == 1.0:
            scaled = source
        else:
            scaled = source.resize((scaled_w, scaled_h), Image.Resampling.BILINEAR)
        gray = np.asarray(scaled, dtype=np.int32)
        xs, ys = _scan(cascade, gray, 1 if scale >= 2.5 else 2)
        for x_pos, y_pos in zip(xs.tolist(), ys.tolist()):
            boxes.append((x_pos * width / float(scaled_w), y_pos * height / float(scaled_h), window[0], window[1]))
        scale *= scale_step
    return [(*box, count) for box, count in _group(boxes)]


def detect_faces(image, key=None, strong_only=False, all_profiles=False, *, skip_anime=False, skip_rotated=False):
    """
    返回画面里的脸：[(x0, y0, x1, y1, kind)]，坐标是 0~1 的比例。kind 为 anime、frontal 或 profile。
    模型文件不存在时返回空列表，调用方退回按内容取景。key 标识图片内容，相同的 key 不重复检测。
    strong_only 为真时不接受命中少的结果，也不找侧脸；all_profiles 为真时即使已检出正脸也继续扫描左右侧脸，
    确保双人剧照中一名正脸 + 一名侧脸的人物都能被完整识别，杜绝裁切削掉侧脸人物。
    skip_anime 为真时跳过动画脸级联（真人影视提速 4~5 倍且消除误检）；skip_rotated 跳过 ±16° 倾角补检。
    """
    if key is not None:
        key = (key, strong_only, all_profiles, bool(skip_anime), bool(skip_rotated))
        with _cache_lock:
            if key in _results:
                _results.move_to_end(key)
                return _results[key]
    result = _detect(image, strong_only, all_profiles, skip_anime=bool(skip_anime), skip_rotated=bool(skip_rotated))
    if key is not None:
        with _cache_lock:
            _results[key] = result
            while len(_results) > RESULT_CACHE_SIZE:
                _results.popitem(last=False)
    return result


def _face_box_plausible(rgb_arr, box, name, count, is_color_photo):
    """
    快速视觉可信度校验（<0.05ms）：
    重点拦截底部躯干区（cy > 0.58）被 anime/profile 误认作大脸的衬衫领口/白大褂腹部/黑西装，
    同时在中上部自然兼容深肤色、白胡须、暗光雨景与二次元角色，黑白/单色影片自动跳过肤色限制。
    """
    h, w = rgb_arr.shape[:2]
    bw, bh = float(box[2]), float(box[3])
    cy_norm = (float(box[1]) + bh * 0.5) / float(max(1, h))
    # 取人脸框中心核心区（排除发际线与背景边缘干扰）
    ix0 = max(0, int(round(box[0] + bw * 0.18)))
    iy0 = max(0, int(round(box[1] + bh * 0.14)))
    ix1 = min(w, int(round(box[0] + bw * 0.82)))
    iy1 = min(h, int(round(box[1] + bh * 0.88)))
    if ix1 - ix0 < 5 or iy1 - iy0 < 5:
        return True
    patch = rgb_arr[iy0:iy1, ix0:ix1]
    R, G, B = patch[..., 0], patch[..., 1], patch[..., 2]
    Y = 0.299 * R + 0.587 * G + 0.114 * B
    if float(Y.std()) < 13.0 and count < 8:
        # 极平坦纯色衣料/墙面，缺乏眼眉鼻嘴明暗对比
        return False
    if not is_color_photo:
        return True
    Cb = 128.0 - 0.168736 * R - 0.331264 * G + 0.5 * B
    Cr = 128.0 + 0.5 * R - 0.418688 * G - 0.081312 * B
    # 兼容暖光、深肤色、冷雨景、苍白人像与二次元肤色
    skin = (
        (Y >= 24.0) & (Y <= 250.0)
        & (Cb >= 72.0) & (Cb <= 140.0)
        & (Cr >= 127.0) & (Cr <= 180.0)
        & (R >= G - 4.0) & (R >= B - 14.0)
    )
    skin_frac = float(skin.mean())
    white_flat = float(((Y >= 204.0) & (np.abs(R - G) < 15.0) & (np.abs(R - B) < 15.0)).mean())
    if white_flat > 0.50 and skin_frac < 0.16:
        # 白大褂 / 白色毛衣 / 纯白背景误检
        return False
    if cy_norm > 0.62 and w >= h:
        # 16:9 横版剧照底部 38% 区域的 anime/profile 命中绝大多数为抱枕/手臂/衣领/腹部误检，
        # 一旦当作主角定框必会把上方真人人头削掉；仅允许高置信度正脸（或极高命中数）通过
        if name in ("anime", "profile") and count < 9:
            return False
        if skin_frac < 0.26 and count < 10:
            return False
    if cy_norm > 0.58:
        # 下半身躯干区极易把领口/衣服/手部误作大脸，执行更严格肤色门槛
        if name == "anime":
            return skin_frac >= 0.28
        if name == "profile":
            return skin_frac >= 0.22 or count >= 8
        return skin_frac >= 0.18 or count >= 10
    # 中上部区域保留深肤色与白胡须人物召回，仅拦截明显无肤色的物体纹理
    if name == "anime":
        return skin_frac >= 0.08
    if name == "profile":
        return skin_frac >= 0.08 or count >= 6
    return skin_frac >= 0.06 or count >= 8


def _drop_torso_false_faces(kept, gray_w, gray_h):
    """
    剔除位于已确认上方人脸正下方躯干列内的底部误检（常见于粉色衬衫/白大褂腹部/领口被 anime 或 profile 误认作巨脸）。
    """
    if len(kept) <= 1:
        return kept
    uppers = []
    for box, count, name in kept:
        cx = (box[0] + box[2] * 0.5) / float(gray_w)
        cy = (box[1] + box[3] * 0.5) / float(gray_h)
        y1 = (box[1] + box[3]) / float(gray_h)
        fw = box[2] / float(gray_w)
        if cy < 0.55 and (name != "anime" or count >= 4):
            uppers.append((cx, cy, y1, fw))
    if not uppers:
        return kept
    cleaned = []
    for box, count, name in kept:
        cx = (box[0] + box[2] * 0.5) / float(gray_w)
        cy = (box[1] + box[3] * 0.5) / float(gray_h)
        y0 = box[1] / float(gray_h)
        fw = box[2] / float(gray_w)
        is_torso_fp = False
        if cy > 0.62 and (name == "anime" or (name == "profile" and count < 7)):
            for ucx, _ucy, uy1, ufw in uppers:
                if y0 >= uy1 - 0.02 and abs(cx - ucx) <= max(ufw * 1.25, fw * 0.90):
                    is_torso_fp = True
                    break
        if not is_torso_fp:
            cleaned.append((box, count, name))
    return cleaned or kept


def _detect_rotated_fallback(gray, rgb_arr, is_color_photo):
    """0° 常规扫描未检出人脸时，在 360px 轻量尺寸补做 ±16° 倾角扫描并反算回原图坐标（<200ms，专抓歪头/仰躺剧照）。"""
    gw, gh = gray.size
    rot_scale = min(1.0, 360.0 / float(max(gw, gh, 1)))
    rw, rh = max(32, int(round(gw * rot_scale))), max(32, int(round(gh * rot_scale)))
    small_gray = gray.resize((rw, rh), Image.Resampling.BICUBIC) if rot_scale < 0.999 else gray
    min_f = max(18, min(rw, rh) * 0.065)
    cx, cy = rw * 0.5, rh * 0.5
    inv_s = 1.0 / max(1e-4, rot_scale)
    out = []
    frontal = _load("frontal")
    profile = _load("profile")
    for angle in (-16.0, 16.0):
        rot = small_gray.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        rad = math.radians(angle)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        for cname, cascade, mirror, neighbors in (
            ("frontal", frontal, False, 3),
            ("profile", profile, True, 3),
        ):
            if cascade is None:
                continue
            for flipped in (False, True) if mirror else (False,):
                src = rot.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if flipped else rot
                for x_pos, y_pos, box_w, box_h, count in _detect_one(cascade, src, 1.18, min_f, rw):
                    if count < neighbors:
                        continue
                    if flipped:
                        x_pos = rw - x_pos - box_w
                    rx = (x_pos + box_w * 0.5) - cx
                    ry = (y_pos + box_h * 0.5) - cy
                    ox = (cx + rx * cos_a + ry * sin_a) * inv_s
                    oy = (cy - rx * sin_a + ry * cos_a) * inv_s
                    bw_g, bh_g = box_w * inv_s, box_h * inv_s
                    nx0 = max(0.0, ox - bw_g * 0.5)
                    ny0 = max(0.0, oy - bh_g * 0.5)
                    nw = min(gw - nx0, bw_g)
                    nh = min(gh - ny0, bh_g)
                    cand_box = (nx0, ny0, nw, nh)
                    if nw >= 16.0 and nh >= 16.0 and _face_box_plausible(rgb_arr, cand_box, cname, count, is_color_photo):
                        out.append((cand_box, count, cname))
        if out:
            break
    return out


def _detect(image, strong_only=False, all_profiles=False, *, skip_anime=False, skip_rotated=False):
    width, height = image.size
    # 严格裁图模式统一使用 544px BICUBIC 锐利缩图（兼顾小脸召回与速度，并保证选图与渲染检测结果完全一致）
    target_det = 544 if all_profiles else DETECT_SIZE
    ratio = min(1.0, target_det / float(max(width, height)))
    tw, th = max(1, int(round(width * ratio))), max(1, int(round(height * ratio)))
    resized_rgb = image.convert("RGB").resize((tw, th), Image.Resampling.BICUBIC)
    rgb_arr = np.asarray(resized_rgb, dtype=np.float32)
    chroma_mean = float((np.max(rgb_arr, axis=2) - np.min(rgb_arr, axis=2)).mean())
    is_color_photo = chroma_mean >= 14.0
    gray = resized_rgb.convert("L")
    gray_width, gray_height = gray.size
    min_face = max(18, min(gray_width, gray_height) * 0.056) if all_profiles else max(24, min(gray_width, gray_height) * 0.07)
    max_face = int(round(gray_height * (0.64 if gray_width >= gray_height else 0.56)))
    found = []
    weak = []
    for name, (_file, mirror, neighbors, step) in CASCADES.items():
        if skip_anime and name == "anime":
            continue
        cascade = _load(name)
        # 侧脸模型要左右各跑一遍；常规选图已找到正脸时可跳过，严格裁图（all_profiles=True）必须检全左右侧脸防漏次脸
        if cascade is None or (mirror and (strong_only or (found and not all_profiles))):
            continue
        # 常规初筛（strong_only=True）下若 frontal 已命中可靠正脸，不必再跑慢 5 倍的 anime 级联
        if strong_only and name == "anime" and found:
            continue
        eff_step = 1.14 if all_profiles else step
        eff_neighbors = 3 if (all_profiles and name == "profile") else neighbors
        # frontal 模型基础窗为 45×45，在严格裁图模式用 640px 扫描可把最小正脸召回下探至 12.5% 画面高度（且仅增约 150ms）
        if all_profiles and name == "frontal" and max(width, height) > 544:
            fr_ratio = min(1.0, 640.0 / float(max(width, height)))
            fw_hi, fh_hi = max(1, int(round(width * fr_ratio))), max(1, int(round(height * fr_ratio)))
            fr_gray = image.convert("RGB").resize((fw_hi, fh_hi), Image.Resampling.BICUBIC).convert("L")
            fr_max = int(round(fh_hi * (0.64 if fw_hi >= fh_hi else 0.56)))
            sx_to_g = gray_width / float(fw_hi)
            sy_to_g = gray_height / float(fh_hi)
            for x_pos, y_pos, box_w, box_h, count in _detect_one(cascade, fr_gray, eff_step, 45.0, fr_max):
                cand_box = (x_pos * sx_to_g, y_pos * sy_to_g, box_w * sx_to_g, box_h * sy_to_g)
                if not _face_box_plausible(rgb_arr, cand_box, name, count, is_color_photo):
                    continue
                entry = (cand_box, count, name)
                if count >= eff_neighbors:
                    found.append(entry)
                elif count >= WEAK_NEIGHBORS:
                    weak.append(entry)
            continue
        for flipped in (False, True) if mirror else (False,):
            source = gray.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if flipped else gray
            for x_pos, y_pos, box_w, box_h, count in _detect_one(cascade, source, eff_step, min_face, max_face):
                if flipped:
                    x_pos = gray_width - x_pos - box_w
                cand_box = (x_pos, y_pos, box_w, box_h)
                if not _face_box_plausible(rgb_arr, cand_box, name, count, is_color_photo):
                    continue
                entry = (cand_box, count, name)
                if count >= eff_neighbors:
                    found.append(entry)
                elif count >= WEAK_NEIGHBORS and name != "anime":
                    weak.append(entry)
    # 严格裁图模式若 0° 正/侧脸均未命中，补做轻量 360px ±16° 倾角扫描抓出歪头/仰躺人物
    if all_profiles and (not skip_rotated) and not found:
        rot_hits = _detect_rotated_fallback(gray, rgb_arr, is_color_photo)
        if rot_hits:
            found.extend(rot_hits)
    # 一张脸都没找到时才接受命中少的结果：动画脸模型在纹理上容易误报，不放宽
    found = found or ([] if strong_only else weak)
    # 不同模型找到同一张脸时，优先留真人正脸/命中更多的那个
    found.sort(key=lambda item: (1 if item[2] == "frontal" else 0, item[1]), reverse=True)
    kept = []
    for box, count, name in found:
        if any(_overlap(box, item[0]) > 0.4 for item in kept):
            continue
        kept.append((box, count, name))
    kept = _drop_torso_false_faces(kept, gray_width, gray_height)
    return [((box[0] / gray_width), (box[1] / gray_height), (box[0] + box[2]) / gray_width, (box[1] + box[3]) / gray_height, name)
            for box, _count, name in kept]
