"""
多模态 AI 审美把关服务（Contact Sheet 拼图单次批评 + 按图永久磁盘缓存 + 无感降级兜底）。

核心设计原则：
1. 复用 MoviePilot V3 宿主已配置的多模态 LLM（通过 `LLMHelper` 自动读取运行期配置，不触碰任何密钥）；
2. 将最多 16 张 16:9 候选横图拼成 1 张高对比编号 Contact Sheet 一次送审（单批仅 ~4~6 秒、低消耗）；
3. 评测结果按 `(server, item_id, image_kind, tag)` 原子持久化到本地 `ai_aesthetic_cache.json`，
   每张图全生命周期只评一次，后续预览与定时刷新 100% 命中缓存（0 API 调用、0 毫秒开销）；
4. 具备完善的超时控制与熔断器：宿主未启用 AI、模型不支持图像输入或网络波动时自动静音降级，
   绝不阻塞、绝不报错中断封面生成流程。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.sdk.logging import logger
from app.plugins.mediacovergenerator.style.quality import EYE_BOX_FRAC, EYE_CX, EYE_CY, EYE_POW, EYE_RX, EYE_RY, TRAILER_SKEW_FRAC

CACHE_VERSION = "v1"
CACHE_FILENAME = "ai_aesthetic_cache.json"
MAX_CACHE_ENTRIES = 8000
BATCH_TILE_LIMIT = 16
TILE_SIZE = (320, 180)
TILE_GAP = 6
REQUEST_TIMEOUT_SECONDS = 38.0
UNSUPPORTED_BACKOFF_SECONDS = 3600.0
TRANSIENT_BACKOFF_SECONDS = 180.0

_ART_DIRECTOR_PROMPT = """你是 Netflix / Apple TV+ 级别的流媒体片库封面美术总监。
图中按左上角黄色编号 1~{count} 排列了 {count} 张 16:9 横版候选剧照（来自媒体库「{library}」）。
请以极其严苛的「高级电影/剧宣封面审美」标准，逐张判断它是否适合做精品片库封面背景，给出 1~10 的整数评分（务必拉开差距，宁缺毋滥）：

【高分标准 7~10 分 · 高级大片 / 精修视觉】
- 9~10 分：顶级官方剧宣主视觉、电影级摄影大片或绝美精修画面。光影考究、高级调色与氛围感拉满、构图精致、主角颜值/气质/情绪张力极强，一眼惊艳高级。
- 7~8 分：质感精良的正式剧照或电影镜头，画面干净通透、色调高级和谐、有明显影视氛围感，非常适合作为精装封面。

【中低分淘汰 1~6 分 · 坚决拦截日常照与瑕疵图】
- 6 分：普通合格剧照，清晰但构图常规、缺乏电影大片的高级氛围或视觉亮点。
- 5 分：偏平淡的常规剧集截图或光线平平的日常场景，不够亮眼。
- 3~4 分：【重点拦截】普通日常照 / 像普通人随手拍的生活照 / 剧集普通室内对话截图 / 幕后花絮照 / 演员勾肩搭背日常大合照 / 人物置身凌乱绿叶荷叶灌木丛或杂乱日常环境中、缺乏高级感与设计审美。
- 1~2 分：严重瑕疵图——纯色蓝幕或绿幕片场照、纯白棚拍大头、多图生硬拼贴、大面积杂乱文字/水印/代码屏、画面昏暗发灰模糊、人物表情呆滞或被画框边缘生硬切断。

严格只输出合法 JSON 对象，键为字符串序号 "1"~"{count}"，不要任何额外解释或 Markdown 代码块：
{{"1":{{"s":8,"k":"cinematic","n":"逆光雨夜构图高级"}},"2":{{"s":3,"k":"casual","n":"荷叶丛日常照缺乏高级感"}}}}
其中 s 为 1~10 整数，k 取值 "keyart"/"cinematic"/"ok"/"casual"/"flawed"，n 为不超过 12 字的中文简评。"""


_CROP_PROMPT_04 = """你是顶级流媒体片库封面美术总监。
图中按左上角黄色编号 1~{count} 排列了 {count} 张已经按「斜切平行四边形」裁切好的封面预览（来自媒体库「{library}」，右下角白色圆圈为真实播放键位置）。
请你**只看裁切出来的实际成品画面本身好不好看**，极其严苛地给每张打 1~10 的整数分：

【高分标准 8~10 分 · 仿佛量身定制】
- 人物（单人或完整双人）稳居斜窗核心、神态颜值出众、眼神和头顶留白呼吸感舒适、光影色调高级电影感强，播放键完全不压脸。

【低分淘汰 1~5 分 · 裁切不美观必须淘汰】
- 【一票否决硬规则】只要画面左右斜边切到了任何人物的半张脸、半个脑袋、一只眼睛，或边缘冒出半个路人身体/脑袋，或右下角播放键压住人脸（哪怕主角很好看），评分上限强制 <= 4 分，绝不允许打 5 分及以上！
- 1~4 分：触发上述切脸/路人残影/压播放键硬规则；或主体太小/严重偏一边/大面积空洞死角；或偏普通日常随手拍、无高级美感。
- 5~6 分：虽完全无切脸，但裁切后构图平平、呆板或缺乏惊艳封面感。

严格只输出合法 JSON 对象，键为 "1"~"{count}"，不要任何 Markdown 或多余文字：
{{"1":{{"s":9,"k":"great","n":"双人居中斜窗构图高级"}},"2":{{"s":3,"k":"cut","n":"右斜边切掉半张脸"}}} }
其中 s 为 1~10 整数，k 取值 "great"/"ok"/"cut"/"awkward"，n 不超过 12 字。""".replace("} }", "}}")

_CROP_PROMPT_16 = """你是顶级流媒体片库封面美术总监。
图中按左上角黄色编号 1~{count} 排列了 {count} 张已经按「暗黑猩红杏仁眼窗」裁切好的封面预览（来自媒体库「{library}」）。
请你**只看眼窗内部裁切出来的实际成品画面本身好不好看**，给每张打 1~10 的整数分（拉开差距，选出最适合做眼窗封面的佳作）：

【高分标准 8~10 分 · 极具凝视张力】
- 眼窗内主角（完整单人特写，或左右对称的完整双人）比例饱满居中、额头与五官清晰完整、光影戏剧感强且贴合暗黑电影氛围，一眼惊艳高级。
- 【重要】杏仁眼窗上下弧度较扁，近景特写中「发梢/头发最顶端轻触上眼睑、但完整额头与眉眼五官清晰饱满居中」属于极具张力的电影特写，应打 8~9 分，切勿因发丝轻触上缘而误判！

【低分淘汰 1~5 分 · 裁切不美观必须淘汰】
- 【一票否决硬规则】只要出现：额头/眉毛/眼睛/半张脸被切掉；左右尖锐眼角切出多余的半个路人脑袋或半张脸；眼窗内只剩无头躯干/衣服看不到脸；或画面过白刺眼违和暗黑眼框，评分上限强制 <= 4 分！
- 1~4 分：触发上述严重切脸/路人残影/无头躯干/过白刺眼硬规则，或人物太小歪向一侧、杂乱群像、普通日常随手拍。
- 5~6 分：虽无明显切脸，但构图偏散、人物偏小或缺乏电影凝视感。

严格只输出合法 JSON 对象，键为 "1"~"{count}"，不要任何 Markdown 或多余文字：
{{"1":{{"s":9,"k":"great","n":"女主居中眼窗张力拉满"}},"2":{{"s":2,"k":"cut","n":"右眼角切出半个路人"}}} }
其中 s 为 1~10 整数，k 取值 "great"/"ok"/"cut"/"awkward"，n 不超过 12 字。""".replace("} }", "}}")


def _render_masked_crop_tile(raw: bytes, box: Tuple[float, float, float, float], style_index: int) -> Image.Image:
    """将单张候选原图按 04 斜窗或 16 杏仁眼的真实几何遮罩裁切渲染，让视觉 AI 审核真正的裁切成品效果。"""
    if int(style_index) == 4:
        tw, th = 260, 260
        bg = Image.new("RGB", (tw, th), (16, 18, 22))
        try:
            with Image.open(BytesIO(raw)) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                sw, sh = rgb.size
                crop_im = rgb.resize(
                    (tw, th),
                    Image.Resampling.LANCZOS,
                    box=(box[0] * sw, box[1] * sh, box[2] * sw, box[3] * sh),
                )
        except Exception:
            return bg
        skew = TRAILER_SKEW_FRAC * tw
        pts = [(skew, 0), (tw - 1, 0), (tw - 1 - skew, th - 1), (0, th - 1)]
        mask = Image.new("L", (tw, th), 0)
        ImageDraw.Draw(mask).polygon(pts, fill=255)
        bg.paste(crop_im, (0, 0), mask)
        draw = ImageDraw.Draw(bg)
        draw.polygon(pts, outline=(190, 200, 212))
        # 标出右下角真实播放键位置（供 AI 判断是否压到人脸）
        r = int(th * 0.08)
        pcx, pcy = int(tw - skew - r - th * 0.045), int(th - r - th * 0.045)
        draw.ellipse([pcx - r, pcy - r, pcx + r, pcy + r], outline=(245, 245, 248), width=2)
        draw.polygon([(pcx - r * 0.28, pcy - r * 0.38), (pcx - r * 0.28, pcy + r * 0.38), (pcx + r * 0.42, pcy)], fill=(245, 245, 248))
        return bg

    # style_index == 16：严格按真实杏仁眼窗宽高比 EYE_BOX_ASPECT (2.5055) 渲染（360×144，严禁压扁变形！）
    tw, th = 360, 144
    bg = Image.new("RGB", (tw, th), (10, 5, 6))
    try:
        with Image.open(BytesIO(raw)) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            sw, sh = rgb.size
            crop_im = rgb.resize(
                (tw, th),
                Image.Resampling.LANCZOS,
                box=(box[0] * sw, box[1] * sh, box[2] * sw, box[3] * sh),
            )
    except Exception:
        return bg
    u = (np.arange(tw, dtype=np.float32) + 0.5) / tw
    v = (np.arange(th, dtype=np.float32) + 0.5) / th
    uu, vv = np.meshgrid(u, v)
    x0_b, y0_b, x1_b, y1_b = EYE_BOX_FRAC
    cx_p = x0_b + uu * (x1_b - x0_b)
    cy_p = y0_b + vv * (y1_b - y0_b)
    nx = (cx_p - EYE_CX) / EYE_RX
    dy = cy_p - EYE_CY
    inside_x = np.abs(nx) < 1.0
    bound = EYE_RY * np.power(np.maximum(0.0, 1.0 - nx * nx), EYE_POW)
    inward = np.where(inside_x, bound - np.abs(dy), -1.0)
    mask_arr = np.clip((inward / 0.008) * 255.0, 0, 255).astype(np.uint8)
    mask = Image.fromarray(mask_arr, mode="L")
    bg.paste(crop_im, (0, 0), mask)
    # 细暗红眼睑描边，清晰界定眼窗裁切边界
    rim = ((inward >= -0.004) & (inward <= 0.006) & inside_x)
    if rim.any():
        bg_arr = np.asarray(bg, dtype=np.uint8).copy()
        bg_arr[rim] = np.array([150, 34, 28], dtype=np.uint8)
        bg = Image.fromarray(bg_arr, mode="RGB")
    return bg


def _build_crop_contact_sheet(
    items: List[Tuple[bytes, Tuple[float, float, float, float]]],
    style_index: int,
) -> Optional[bytes]:
    """将最多 16 个 04/16 真实遮罩裁切预览拼成一张高对比编号 Contact Sheet。"""
    if not items:
        return None
    count = len(items)
    cols = min(4, count)
    rows = int(math.ceil(count / float(cols)))
    tw, th = (260, 260) if int(style_index) == 4 else (360, 144)
    gap = TILE_GAP
    sheet_w = cols * tw + (cols + 1) * gap
    sheet_h = rows * th + (rows + 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 12, 15))
    draw = ImageDraw.Draw(sheet)
    font = _load_badge_font(19)

    for idx, (raw, box) in enumerate(items):
        col = idx % cols
        row = idx // cols
        x0 = gap + col * (tw + gap)
        y0 = gap + row * (th + gap)
        tile = _render_masked_crop_tile(raw, box, style_index)
        sheet.paste(tile, (x0, y0))
        label = str(idx + 1)
        bw = 38 if idx + 1 < 10 else 48
        bh = 28
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill=(0, 0, 0), outline=(255, 224, 64), width=1)
        draw.text((x0 + 4 + bw // 2, y0 + 4 + bh // 2), label, fill=(255, 232, 74), font=font, anchor="mm")

    buf = BytesIO()
    sheet.save(buf, format="JPEG", quality=84, optimize=True)
    return buf.getvalue()


def _load_badge_font(size: int = 18) -> Any:
    """加载清晰可读的编号字体，保证 1~16 编号在拼图上绝对清晰无误读。"""
    for font_path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(font_path).is_file():
            try:
                return ImageFont.truetype(font_path, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _build_contact_sheet(images: List[bytes]) -> Optional[bytes]:
    """将 1~16 张候选图拼成一张 4 列高对比编号 JPEG 拼图。"""
    if not images:
        return None
    count = len(images)
    cols = min(4, count)
    rows = int(math.ceil(count / float(cols)))
    tw, th = TILE_SIZE
    gap = TILE_GAP
    sheet_w = cols * tw + (cols + 1) * gap
    sheet_h = rows * th + (rows + 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), (16, 16, 19))
    draw = ImageDraw.Draw(sheet)
    font = _load_badge_font(19)

    for idx, raw in enumerate(images):
        col = idx % cols
        row = idx // cols
        x0 = gap + col * (tw + gap)
        y0 = gap + row * (th + gap)
        try:
            with Image.open(BytesIO(raw)) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                tile = ImageOps.fit(rgb, (tw, th), method=Image.Resampling.LANCZOS, centering=(0.5, 0.38))
            sheet.paste(tile, (x0, y0))
        except Exception:
            draw.rectangle([x0, y0, x0 + tw - 1, y0 + th - 1], fill=(32, 32, 36))
        label = str(idx + 1)
        bw = 38 if idx + 1 < 10 else 48
        bh = 28
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill=(0, 0, 0), outline=(255, 224, 64), width=1)
        draw.text((x0 + 4 + bw // 2, y0 + 4 + bh // 2), label, fill=(255, 232, 74), font=font, anchor="mm")

    buf = BytesIO()
    sheet.save(buf, format="JPEG", quality=82, optimize=True)
    return buf.getvalue()


def _parse_scores_json(raw_text: str, expected_count: int) -> Dict[int, Dict[str, Any]]:
    """
    容错解析模型返回的 JSON 评分对象：
    1. 兼容 Markdown 代码围栏与前后废话；
    2. 兼容部分高速模型偶发漏掉最外层末尾 `}` 或尾部多余逗号；
    3. 兜底逐条正则抽取 `"N": {...}`，确保即使单条截断也不会整批丢弃。
    """
    text = str(raw_text or "").strip()
    if not text:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*)\s*```", text, re.S | re.I)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start = text.find("{")
        if start != -1:
            end = text.rfind("}")
            text = text[start : end + 1] if end > start else text[start:]

    parsed: Any = None
    attempts = [text]
    cleaned = re.sub(r",\s*([}\]])", r"\1", text)
    if cleaned != text:
        attempts.append(cleaned)
    # 补齐模型偶发遗漏的外层闭合花括号（如 deepseek-flash 单行紧凑 JSON 偶发少 1 个 `}`）
    missing_braces = cleaned.count("{") - cleaned.count("}")
    if 0 < missing_braces <= 4:
        attempts.append(cleaned + ("}" * missing_braces))
        attempts.append(re.sub(r",\s*$", "", cleaned) + ("}" * missing_braces))

    for candidate in attempts:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                parsed = obj
                break
        except Exception:
            continue

    results: Dict[int, Dict[str, Any]] = {}
    if isinstance(parsed, dict):
        for k, val in parsed.items():
            m = re.search(r"\d+", str(k))
            if not m:
                continue
            idx = int(m.group(0))
            if idx < 1 or idx > expected_count:
                continue
            score: Optional[float] = None
            kind = "ok"
            note = ""
            if isinstance(val, (int, float)):
                score = float(val)
            elif isinstance(val, dict):
                raw_s = val.get("s")
                if raw_s is None:
                    raw_s = val.get("score")
                if raw_s is not None:
                    try:
                        score = float(raw_s)
                    except (TypeError, ValueError):
                        score = None
                raw_k = val.get("k") or val.get("kind") or ""
                if raw_k:
                    kind = str(raw_k).strip().lower()[:16]
                raw_n = val.get("n") or val.get("note") or ""
                if raw_n:
                    note = str(raw_n).strip()[:28]
            if score is None:
                continue
            score = max(1.0, min(10.0, score))
            results[idx] = {"score": round(score, 2), "kind": kind, "note": note}

    if results:
        return results

    # 终极逐条正则兜底：逐个提取 "1":{"s":8,"k":"cinematic","n":"..."}
    for m in re.finditer(r'"(\d+)"\s*:\s*\{([^{}]*)\}', text):
        idx = int(m.group(1))
        if idx < 1 or idx > expected_count:
            continue
        body = m.group(2)
        sm = re.search(r'"(?:s|score)"\s*:\s*(\d+(?:\.\d+)?)', body)
        if not sm:
            continue
        score = max(1.0, min(10.0, float(sm.group(1))))
        km = re.search(r'"(?:k|kind)"\s*:\s*"([^"]*)"', body)
        nm = re.search(r'"(?:n|note)"\s*:\s*"([^"]*)"', body)
        results[idx] = {
            "score": round(score, 2),
            "kind": (km.group(1).strip().lower()[:16] if km else "ok"),
            "note": (nm.group(1).strip()[:28] if nm else ""),
        }
    return results


def _run_async(coro: Any) -> Any:
    """在任意同步工作线程或事件循环中安全执行异步协程。"""
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcg-ai-loop") as ex:
        return ex.submit(asyncio.run, coro).result()


class AIAestheticCurator:
    """基于 MoviePilot V3 多模态 LLM 的封面审美把关器（带永久磁盘缓存与自动熔断降级）。"""

    def __init__(self, data_path: Optional[Path] = None) -> None:
        self.cache_path: Optional[Path] = (Path(data_path) / CACHE_FILENAME) if data_path else None
        self._lock = threading.RLock()
        self._loaded = False
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._disabled_until: float = 0.0
        self._disabled_reason: str = ""

    # ------------------------------------------------------------------
    # 永久磁盘缓存
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            if not self.cache_path or not self.cache_path.is_file():
                return
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("version") == CACHE_VERSION and isinstance(raw.get("items"), dict):
                    self._entries = {
                        str(k): v
                        for k, v in raw["items"].items()
                        if isinstance(v, dict) and isinstance(v.get("score"), (int, float))
                    }
            except Exception as err:
                logger.debug(f"读取 AI 审美缓存失败，将自动重建：{err}")
                self._entries = {}

    def _persist(self) -> None:
        if not self.cache_path:
            return
        with self._lock:
            if len(self._entries) > MAX_CACHE_ENTRIES:
                # 仅淘汰最早写入的条目
                ordered = sorted(self._entries.items(), key=lambda kv: float(kv[1].get("ts") or 0.0))
                self._entries = dict(ordered[-MAX_CACHE_ENTRIES:])
            payload = {"version": CACHE_VERSION, "items": self._entries}
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_path.parent / f".{CACHE_FILENAME}.{secrets.token_hex(6)}.tmp"
                tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                tmp.replace(self.cache_path)
            except Exception as err:
                logger.debug(f"持久化 AI 审美缓存失败：{err}")

    def get_cached(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """O(1) 读取单张素材已缓存的 AI 审美结果。"""
        if not cache_key:
            return None
        self._ensure_loaded()
        with self._lock:
            hit = self._entries.get(cache_key)
            return dict(hit) if hit is not None else None

    @staticmethod
    def file_cache_key(path: Path) -> str:
        """为本地自定义素材文件生成稳定缓存键（路径+大小+修改时间）。"""
        try:
            st = path.stat()
            sig = f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}"
        except OSError:
            sig = str(path)
        return "local:" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:20]

    # ------------------------------------------------------------------
    # 宿主多模态能力探测与安全调用
    # ------------------------------------------------------------------

    @staticmethod
    def probe_host_vision_support() -> bool:
        """零网络开销探测宿主 MoviePilot V3 当前是否已启用支持图像输入的多模态 LLM（供设置页提示使用）。"""
        try:
            from app.runtime.settings import get_runtime_setting
            from app.agent.llm.helper import LLMHelper

            return bool(get_runtime_setting("AI_AGENT_ENABLE")) and bool(LLMHelper.supports_image_input())
        except Exception:
            return False

    def is_available(self) -> bool:
        """检查宿主 MoviePilot V3 是否启用了支持图像输入的多模态 LLM 且未处于熔断退避期。"""
        now = time.monotonic()
        if now < self._disabled_until:
            return False
        return self.probe_host_vision_support()

    async def _invoke_contact_sheet_async(
        self,
        sheet_jpeg: bytes,
        count: int,
        library_name: str,
        prompt_template: str = _ART_DIRECTOR_PROMPT,
    ) -> Tuple[Dict[int, Dict[str, Any]], Optional[str]]:
        """异步发送单张 Contact Sheet 到宿主多模态 LLM 并确保可靠释放客户端连接。"""
        from langchain_core.messages import HumanMessage
        from app.agent.llm.helper import LLMHelper

        llm = None
        try:
            try:
                llm = await LLMHelper.get_llm(thinking_level="off", temperature=0.1)
            except RuntimeError as rt_err:
                if "尚未" in str(rt_err) or "runtime" in str(rt_err).lower():
                    from app.agent.llm.provider import LLMProviderManager
                    llm = await LLMHelper.get_llm(
                        thinking_level="off",
                        temperature=0.1,
                        provider_runtime=LLMProviderManager(),
                    )
                else:
                    raise

            if not LLMHelper.supports_model_image_input(llm):
                return {}, "unsupported_image"

            b64 = base64.b64encode(sheet_jpeg).decode("ascii")
            prompt = prompt_template.format(count=count, library=library_name or "媒体库")
            msg = HumanMessage(
                content=[
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ]
            )
            resp = await asyncio.wait_for(llm.ainvoke([msg]), timeout=REQUEST_TIMEOUT_SECONDS)
            raw_text = LLMHelper.extract_text_content(getattr(resp, "content", resp), fallback_to_string=True)
            parsed = _parse_scores_json(raw_text, count)
            if not parsed:
                return {}, "empty_parse"
            return parsed, None
        except asyncio.TimeoutError:
            return {}, "timeout"
        except Exception as err:
            try:
                if LLMHelper.is_unsupported_image_input_error(err):
                    return {}, f"unsupported_image:{err}"
            except Exception:
                pass
            return {}, f"error:{type(err).__name__}:{err}"
        finally:
            if llm is not None:
                try:
                    await LLMHelper.close_llm(llm)
                except Exception:
                    pass

    @staticmethod
    def crop_cache_key(base_ai_key: str, style_index: int, box: Tuple[float, float, float, float]) -> str:
        sig = ",".join(f"{v:.3f}" for v in box)
        return f"crop3:s{int(style_index)}:{base_ai_key}:{sig}"

    def curate_crop_batch(
        self,
        entries: List[Tuple[str, bytes, Tuple[float, float, float, float]]],
        *,
        style_index: int,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 16,
    ) -> Dict[str, Dict[str, Any]]:
        """
        针对 04 预告 / 16 窥视，直接评审【真实遮罩裁切后的成品画面】（按图+裁切框永久缓存）：
        同一张横图可同时送审多套不同裁剪方案，让 AI 直接挑出裁切后最惊艳的构图，淘汰裁坏的图。
        """
        if not entries or int(style_index) not in (4, 16):
            return {}
        self._ensure_loaded()

        results: Dict[str, Dict[str, Any]] = {}
        uncached: List[Tuple[str, bytes, Tuple[float, float, float, float]]] = []
        seen_keys: set[str] = set()

        with self._lock:
            for key, raw, box in entries:
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                hit = self._entries.get(key)
                if hit is not None:
                    results[key] = dict(hit)
                elif raw and box:
                    uncached.append((key, raw, box))

        cached_hits = len(results)
        if not uncached or not self.is_available():
            return results

        to_eval = uncached[: max(0, int(max_uncached))]
        if not to_eval:
            return results

        prompt_tpl = _CROP_PROMPT_04 if int(style_index) == 4 else _CROP_PROMPT_16
        style_tag = "04预告斜窗" if int(style_index) == 4 else "16窥视眼窗"
        started = time.monotonic()
        newly_scored = 0
        new_elite = 0
        new_rejected = 0

        for offset in range(0, len(to_eval), BATCH_TILE_LIMIT):
            if stop_event is not None and stop_event.is_set():
                break
            if not self.is_available():
                break
            chunk = to_eval[offset : offset + BATCH_TILE_LIMIT]
            sheet_bytes = _build_crop_contact_sheet([(raw, box) for _k, raw, box in chunk], int(style_index))
            if not sheet_bytes:
                continue

            try:
                parsed, err_tag = _run_async(
                    self._invoke_contact_sheet_async(
                        sheet_bytes, len(chunk), library_name, prompt_template=prompt_tpl
                    )
                )
            except Exception as exc:
                parsed, err_tag = {}, f"error:{type(exc).__name__}:{exc}"

            if err_tag:
                if err_tag.startswith("unsupported_image"):
                    self._disabled_until = time.monotonic() + UNSUPPORTED_BACKOFF_SECONDS
                    self._disabled_reason = err_tag
                    logger.warning(f"AI 裁图把关暂不可用（模型不支持识图），已回退本地算法：{err_tag[:120]}")
                else:
                    self._disabled_until = time.monotonic() + TRANSIENT_BACKOFF_SECONDS
                    self._disabled_reason = err_tag
                    logger.warning(f"AI 裁图把关调用异常（{style_tag}），平滑回退本地算法：{err_tag[:140]}")
                break

            now_ts = round(time.time(), 1)
            with self._lock:
                for pos, (key, _raw, _box) in enumerate(chunk, start=1):
                    item_res = parsed.get(pos)
                    if not item_res:
                        continue
                    record = {
                        "score": float(item_res["score"]),
                        "kind": str(item_res.get("kind") or "ok"),
                        "note": str(item_res.get("note") or ""),
                        "ts": now_ts,
                    }
                    self._entries[key] = record
                    results[key] = dict(record)
                    newly_scored += 1
                    if record["score"] >= 7.5:
                        new_elite += 1
                    elif record["score"] <= 4.5:
                        new_rejected += 1

        if newly_scored > 0:
            self._persist()
            elapsed = time.monotonic() - started
            logger.info(
                f"AI 裁图成品把关（{library_name or '媒体库'} · {style_tag}）：新评 {newly_scored} 方案（{elapsed:.1f}s，"
                f"缓存命中 {cached_hits}），惊艳构图 {new_elite}，拦截不佳裁图 {new_rejected}"
            )
        return results

    def curate_batch(
        self,
        entries: List[Tuple[str, bytes]],
        *,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 32,
    ) -> Dict[str, Dict[str, Any]]:
        """
        批量评审候选横图：
        - 已命中磁盘缓存的条目直接毫秒级返回；
        - 未缓存条目最多取前 `max_uncached` 张，按每张拼图 16 格分批送审并原子落盘；
        - 任何异常均安全降级返回已得结果，绝不向上抛错。
        """
        if not entries:
            return {}
        self._ensure_loaded()

        results: Dict[str, Dict[str, Any]] = {}
        uncached: List[Tuple[str, bytes]] = []
        seen_keys: set[str] = set()

        with self._lock:
            for key, raw in entries:
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                hit = self._entries.get(key)
                if hit is not None:
                    results[key] = dict(hit)
                elif raw:
                    uncached.append((key, raw))

        cached_hits = len(results)
        if not uncached or not self.is_available():
            return results

        to_eval = uncached[: max(0, int(max_uncached))]
        if not to_eval:
            return results

        started = time.monotonic()
        newly_scored = 0
        new_elite = 0
        new_rejected = 0

        for offset in range(0, len(to_eval), BATCH_TILE_LIMIT):
            if stop_event is not None and stop_event.is_set():
                break
            if not self.is_available():
                break
            chunk = to_eval[offset : offset + BATCH_TILE_LIMIT]
            sheet_bytes = _build_contact_sheet([raw for _k, raw in chunk])
            if not sheet_bytes:
                continue

            try:
                parsed, err_tag = _run_async(
                    self._invoke_contact_sheet_async(sheet_bytes, len(chunk), library_name)
                )
            except Exception as exc:
                parsed, err_tag = {}, f"error:{type(exc).__name__}:{exc}"

            if err_tag:
                if err_tag.startswith("unsupported_image"):
                    self._disabled_until = time.monotonic() + UNSUPPORTED_BACKOFF_SECONDS
                    self._disabled_reason = err_tag
                    logger.warning(f"AI 审美把关暂不可用（当前模型不支持图像输入），已自动回退本地算法：{err_tag[:120]}")
                else:
                    self._disabled_until = time.monotonic() + TRANSIENT_BACKOFF_SECONDS
                    self._disabled_reason = err_tag
                    logger.warning(f"AI 审美把关调用异常，本次平滑回退本地算法：{err_tag[:140]}")
                break

            now_ts = round(time.time(), 1)
            with self._lock:
                for pos, (key, _raw) in enumerate(chunk, start=1):
                    item_res = parsed.get(pos)
                    if not item_res:
                        continue
                    record = {
                        "score": float(item_res["score"]),
                        "kind": str(item_res.get("kind") or "ok"),
                        "note": str(item_res.get("note") or ""),
                        "ts": now_ts,
                    }
                    self._entries[key] = record
                    results[key] = dict(record)
                    newly_scored += 1
                    if record["score"] >= 7.5:
                        new_elite += 1
                    elif record["score"] <= 4.5:
                        new_rejected += 1

        if newly_scored > 0:
            self._persist()
            elapsed = time.monotonic() - started
            logger.info(
                f"AI 审美把关（{library_name or '媒体库'}）：新评 {newly_scored} 张（{elapsed:.1f}s，"
                f"缓存命中 {cached_hits} 张），高分大片 {new_elite} 张，拦截日常/瑕疵图 {new_rejected} 张"
            )
        elif cached_hits > 0:
            logger.debug(f"AI 审美把关（{library_name or '媒体库'}）：全部命中永久缓存（{cached_hits} 张，0 耗时）")

        return results
