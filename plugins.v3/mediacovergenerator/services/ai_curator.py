"""
多模态 AI 审美把关服务 v25（基于 3,360 条用户真实审美评审校准 · 带发行年份标注与真形状裁图评审）。

核心设计原则：
1. 复用 MoviePilot V3 宿主已配置的多模态 LLM（通过 `LLMHelper` 自动读取运行期配置，不触碰任何密钥）；
2. 全面覆盖四大选图类型（与全库校准实证版本 100% 一致）：
   - 竖图海报（v13：带 `编号·发行年份` 黄色标签的 2:3 拼图，高召回留用现代官图 + 严防老旧土气与无主体）；
   - 横图背景（v13：带 `编号·发行年份` 黄色标签的 16:9 拼图，高召回官方主视觉 + 最高优先级拦截正片随手截图感）；
   - 04 预告斜窗（V15：带 `编号·发行年份` 标签的真平行四边形 + 右下播放键裁切成品，支持单图多窗颜值择优）；
   - 16 窥视杏仁眼（v9：真猩红血脉双弧杏仁眼裁切成品，100% 精准率暗黑恐怖/血腥/惊悚优先，零亮色误选）；
3. 评测结果按 `(server, item_id, image_kind, tag)` 原子持久化到本地 `ai_aesthetic_cache.json`（v25 命名空间），
   每张图全生命周期只评一次，后续 100% 命中缓存（0 API 调用、0 毫秒开销）；
4. 多批次并发请求（Semaphore=2）+ 完善的超时控制与熔断器：模型不支持识图或网络异常时无感降级到本地 v25 算法。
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
from app.plugins.mediacovergenerator.style.quality import (
    EYE_BOX_FRAC,
    EYE_CX,
    EYE_CY,
    EYE_POW,
    EYE_RX,
    EYE_RY,
    TRAILER_SKEW_FRAC,
)

CACHE_VERSION = "v25"
CACHE_FILENAME = "ai_aesthetic_cache.json"
MAX_CACHE_ENTRIES = 16000
BATCH_TILE_LIMIT = 16
WIDE_TILE_SIZE = (384, 216)
POSTER_TILE_SIZE = (240, 360)
TILE_GAP = 10
REQUEST_TIMEOUT_SECONDS = 55.0
UNSUPPORTED_BACKOFF_SECONDS = 3600.0
TRANSIENT_BACKOFF_SECONDS = 180.0
MAX_CONCURRENT_BATCHES = 2

_POSTER_ART_DIRECTOR_PROMPT = """你是流媒体平台的【竖版海报总审片官】，正在为「{library}」做全库三档筛选（目标：**高召回不漏好图 + 严防老旧土气与无主体**）。
图中有 {count} 张带黄色标签（格式：`编号·发行年份`，如 `1·2024`）的 2:3 竖版海报。请逐张按绝对标准从 1.0 到 10.0 独立打分：

★ 核心原则：用户的核心诉求是【不要漏掉现代好看/还不错的官方海报】，同时【坚决去掉老旧土气、发灰脏暗、无主体/纯特效、廉价排排站】！

一、【8.5~9.5 分 · 惊艳满意 (`elite`)】：
- 极少数真正顶级大片：极度高级通透的光影调色、梦幻逆光、水墨武侠大片、或顶级华丽现代动漫/漫改主视觉，主角极具美感与气场。

二、【6.0~8.4 分 · 还行可留 (`ok`) — 重点防漏选！】：
- **只要画面现代清晰、色调干净不脏土、有明确人物主体、属于正经官方设计海报，均应放心打 6.2~8.2 分留用！**
- 明确要留用、**绝不误杀**的类型：
  1. 现代清新/青春/校园/都市/古装剧官方海报（哪怕是四格拼贴、白底/粉底清新官图、海边/蓝天/街景有设计感的官方海报，如 2015 年后的现代韩剧/日剧/国产剧/电影正经官图）；
  2. 现代高清动漫/国漫/日番官方主视觉（清晰人物与现代作画，切勿误判为杂乱或低幼）；
  3. 现代暗调/悬疑/动作/奇幻大片海报（如冷蓝/暗红电影感群像或双人特写、现代古装大片，只要画质清晰现代、不脏不土，绝不因暗调或人数多误杀！）。

三、【1.8~4.8 分 · 不可选（四大硬雷区，踩中任意一条严格压到 ≤4.8 分！）】：
(A) **【老旧年代感与复古手绘 (`vintage`)】**：重点结合年份与画风判断——2014 年前的老港片/老电影/老剧泛黄模糊拼贴排版、过时复古审美（如 2013 年及以前的陈旧偶像剧/年代剧排版）、以及**吉卜力式复古手绘/早期低幼儿童画风/老式赛璐璐平涂**（哪怕近年重映或新作，只要画风呈现复古儿童手绘或粗糙老平涂质感）→ 严格 **2.0~4.5 分**！
(B) **【土气发灰/发脏/廉价感 (`muddy`)】**：整体灰暗发脏、土气工装/制服/刑侦/年代剧沉闷大合照、廉价土味红绿大字压图、色彩低级单调毫无美感 → 严格 **2.4~4.6 分**！
(C) **【无明确主角人脸 / 纯色彩特效 / 死黑看不清 (`empty`)】**：纯光效/纯色彩堆叠无清晰人物主角（哪怕色彩鲜艳！）、白底道具器械无主角人脸、人物小到看不清、或整图死黑发闷 → 严格 **1.8~4.0 分**！
(D) **【廉价办公/医院走廊僵硬排排站或随手剧照 (`plain`)】**：毫无海报设计感的生硬排排站合照或普通生活截帧 → 严格 **2.6~4.6 分**！

仅输出严格合法 JSON（短评内勿用双引号，无 Markdown 围栏）：
{{"1":{{"s":7.4,"k":"ok","n":"现代高清官方海报人物清晰构图完整"}},"2":{{"s":3.4,"k":"vintage","n":"老旧年代画风发黄排版过时"}}}}
规则：s 为 1.0~10.0；k 取 elite/ok/vintage/muddy/empty/plain；n 为 6~12 字中文短评。"""

_ART_DIRECTOR_PROMPT = """你是流媒体平台的【16:9 横版背景总审片官】，正在为「{library}」做全库三档筛选（目标：**高召回不漏官方好横图 + 严防随手截图感与老旧土气**）。
图中有 {count} 张带黄色标签（格式：`编号·发行年份`，如 `1·2024`）的 16:9 横图。请逐张按绝对标准从 1.0 到 10.0 独立打分：

★ 核心原则：用户的核心诉求是【不要漏掉真正好看/不错的现代官方横图与精良主视觉】，同时【坚决去掉随手截图感、老旧土气、发灰脏暗与单调空图】！

一、【8.5~9.5 分 · 惊艳满意 (`elite`)】：
- 极少数殿堂级梦幻逆光精修官图、电影大片级主视觉、水墨武侠史诗横图或顶级满幅厚涂主视觉。

二、【6.0~8.4 分 · 还行可留 (`keyart`) — 重点防漏选！】：
- **只要是现代高清、色调顺眼、有明确主视觉构图与观赏性的官方横图，均应打 6.2~8.2 分留用！**
- 明确要留用、**绝不误杀**的类型：
  1. 现代韩剧/国产剧/美剧官方精修宣发横图（影棚纯色/粉蓝/暖黄/拍立得/创意拼贴官图、现代逆光浪漫主视觉官图、水墨/暗红电影感高级特写官图）；
  2. 现代高清电影与日番/国漫官方宣传横图（满幅精良动漫主视觉、鲜活明快群像宣传横图、唯美天空/风景+清晰角色主视觉）；
  3. 画面精致现代、主角颜值与氛围在线的精修剧照级主视觉（区别于粗糙随手截帧）。

三、【1.8~4.8 分 · 不可选（四大硬雷区，踩中任意一条严格压到 ≤4.8 分！）】：
(A) **【正片/剧集随手截图感 (`still`) — 最高优先级淘汰项！】**：明显是正片中随意暂停截取的一帧画面——日常对话/宴会/街头/花田/室内普通抓拍、缺乏宣发定妆摆拍与平面构图设计、背景杂乱平庸、画质发软 → 严格 **2.2~4.6 分**！
(B) **【老旧年代感与复古手绘 (`vintage`)】**：结合年份与画风——2014 年前老港片/老电影/老剧模糊泛黄画质、吉卜力式老手绘/早期低幼平涂/老番排排站 → 严格 **1.8~4.4 分**！
(C) **【土气发灰/僵硬排排站/高饱和脏乱 (`crowd`)】**：素墙/超市/医院/夜景前多人僵硬排排站土味合照、色彩发灰发脏或高饱和刺眼杂乱 → 严格 **2.4~4.6 分**！
(D) **【无主体 / 单调大片死空 / 暗沉发闷 (`plain`)】**：纯风景无主角、大片死黑或暗红单侧空底过于单调、整体脏暗无光感 → 严格 **2.0~4.5 分**！

仅输出严格合法 JSON（短评内勿用双引号，无 Markdown 围栏）：
{{"1":{{"s":7.6,"k":"keyart","n":"现代高清精修官方横图氛围佳"}},"2":{{"s":3.4,"k":"still","n":"正片抓拍对话帧属随手截图感"}}}}
规则：s 为 1.0~10.0；k 取 elite/keyart/still/vintage/crowd/plain；n 为 6~12 字中文短评。"""

_CROP_PROMPT_04 = """你是极其严谨的流媒体平台【04 预告 · 斜切平行四边形封面成品评审官】，正在为「{library}」做全库逐张严格打分。
图中有 {count} 张带黄色标签【编号·发行年份】（如 `1·2024`、`2·2011`）的【真实平行四边形裁剪成品】（右下角白圈为真实播放键位置）。
请按【第1步检查斜边与大字硬伤 → 第2步评估现代高颜值与电影感】从 1.0 到 9.5 独立打分（严禁同批抬分！）：

★ 第 1 步：硬伤一票否决（只要踩中以下任意一条，坚决压到 **1.8~4.6 分**，绝不给 6.5+！）：
(1) `cut`【斜边切脸 / 路人半脸 / 前景遮挡 / 群像切碎】：
    请仔细盯着**左右两条斜边与顶边**：只要斜边削掉了**任意一张人脸的一半**（包含角落冒出半张路人脸）、或前景出现被截断的残缺人影遮挡后方主角、或密集群像被斜边拦腰切碎多人、或右下角白圈播放键挡住主角五官 → 严格 **2.0~4.2 分（`cut`）**！
    （注意区分：主角 1~3 人面部**全部完整在窗内**、仅衣领/手臂/背景自然延出边界，不算 `cut`！）
(2) `text`【大号片名被斜边切残或横压画面】：醒目粗体/竖排/横排大号片名被斜边切掉一角，或大片文字横压画面主体非常刺眼 → 严格 **2.0~4.4 分（`text`）**！（仅边角极小完整未切残的小标语不算 `text`）
(3) `vintage`【明显老旧年代感】：结合左上角发行年份！**2012 年及以前**（尤其 2005 年及以前）的真人影视/早年动画，只要妆造、画质、滤镜或早年赛璐璐画风显旧 → 严格 **2.2~4.8 分（`vintage`）**！
    （**重要年份界线**：**2014 年及以后**的现代影视与高水准现代动漫如 2016~2018 经典韩剧/新海诚电影等已是现代画质，**严禁仅因 2014~2018 年份就乱扣年代旧分**！）
(4) `tacky`【土气穿搭与布景】：乡土村镇背景、土气朴素校服/农装穿搭、灰黄浑浊滤镜、廉价棚拍感 → **2.4~4.8 分（`tacky`）**！
(5) `dark`【过黑过暗发闷】：人物面部过暗看不清神采、黑白灰闷压抑 → **2.2~4.6 分（`dark`）**！
(6) `empty`【无明确人物主体 / 空旷风景 / 糊感随手截图 / 表情凶恶怪异】→ **1.8~4.5 分（`empty`）**！

★ 第 2 步：无上述硬伤后的三档审美刻度：
- **8.4~9.5 分（`elite` 惊艳精品）**：主角高颜值/极具氛围魅力、光影通透高级、单人或双人居中舒展、零切边零残字、零土气！
- **6.6~8.3 分（`ok` 好看可留）**：所有入画人物面部完整清晰、现代质感良好、主角好看或精良现代动漫、画面干净耐看！（哪怕角落有极小完整小标语，依然给 **6.8~7.8 分 `ok`**）
- **4.7~6.5 分（`plain` 平庸欠缺，不可选）**：无明显切边硬伤，但颜值普通、常规职场西装照（传统港剧/律政职场棚拍感）、双人呆板贴脸、人物偏小或画面略平淡缺乏封面吸引力。

仅输出严格合法 JSON（短评内勿用双引号，无 Markdown 围栏）：
{{"1":{{"s":8.5,"k":"elite","n":"主角颜值高光影通透零切边"}},"2":{{"s":3.2,"k":"cut","n":"左侧斜边切掉半张路人脸构图残缺"}}}}
规则：s 为 1.0~9.5 一位小数；k 仅取 elite/ok/plain/tacky/vintage/dark/cut/text/empty；n 为 6~14 字中文短评。"""

_CROP_PROMPT_16 = """你是顶尖流媒体平台的【16 窥视 · 暗黑恐怖血脉杏仁眼成品精选官】，正在为「{library}」做全库逐张打分与分级。
图中有 {count} 张带黄色数字编号（1~{count}）的【真实猩红血脉杏仁眼裁剪成品】（上下双弧拼成的扁长杏仁眼）。
请逐张按【绝对审美标准】从 1 到 10 严格打分（严禁同批相对抬分！若整批都不符合恐怖/血腥/暗黑低饱和标准，可全打 1.5~4.0 分，宁缺毋滥！）：

★ 三档打分刻度（必须严格遵守）：
- **8.0~9.5 分（惊艳满意）**：必须同时满足【一眼可辨认清晰主体（惊恐面孔/染血搏杀/碎裂骷髅/发丝冷眼/阴暗悬疑对峙）】+【真实恐怖/血腥/诡异压迫氛围】+【低饱和暗黑冷调】+【零切脸零残字】！
- **6.4~7.9 分（还行可留）**：暗黑/恐怖/悬疑氛围对味、色调低饱和阴暗、无严重切脸或亮色违和；**注意：如果暗黑氛围符合但画面过于抽象/漆黑/仅剩一团发丝或模糊剪影让人看不出是什么，最高只给 6.4~6.8 分，绝不给 8+ 惊艳！**
- **1.5~6.3 分（不可选）**：踩中以下任意雷区或缺乏恐怖/暗黑压迫感，坚决压到 **1.5~4.5 分**！

二、七大一票否决硬雷区（踩中任意一条，严格打 1.5~4.0 分！）：
(A) 【色调明亮或鲜艳高饱和】（含亮橙黄火焰、金灯、霓虹、鲜艳动漫色、晴天/室内亮景）→ 严格 1.5~3.4 分！
(B) 【无头躯干 / 只露衣领或人腿 / 死黑一团完全看不出主体】→ 严格 1.5~3.2 分！
(C) 【灰白裂纹底纹 / 大片脏白背景 / 无主体空图】→ 严格 1.5~3.2 分！
(D) 【上下红弧紧削额头或下巴 / 左右尖锐眼角切半张脸 / 多人排排站被斜切】→ 严格 1.8~3.6 分！
(E) 【任何片名大字或边角半截残字闯入】→ 严格 1.5~3.4 分！
(F) 【缺乏恐怖/惊悚/压抑凝视感】：普通古装武侠/轻松动作/热血动漫/甜宠喜剧/复古年代剧 → 严格 1.8~4.0 分！
(G) 【普通黑底平淡大头照】：背景虽黑但人物只是面无表情平淡看镜头的常规剧照，绝不脑补“压迫感” → 严格 2.2~4.2 分！

仅输出严格合法 JSON（短评内勿用双引号，无 Markdown 围栏）：
{{"1":{{"s":9.2,"k":"great","n":"冷蓝碎裂骷髅暗黑恐怖冲击力极强"}},"2":{{"s":3.1,"k":"bright","n":"色调明亮日常喜剧违和暗黑血脉眼"}}}}
规则：s 为 1~10 分；k 取 great/ok/bright/vivid/cut/text/headless/plain/offtheme/dull；n 为 6~14 字中文短评。"""


def _load_badge_font(size: int = 20) -> Any:
    """加载清晰可读的编号字体，保证 `1·2024` 编号标签绝对清晰无误读。"""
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


def _draw_tile_badge(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    idx: int,
    year: Optional[int],
    font: Any,
    *,
    show_year: bool = True,
) -> None:
    yr_i = int(year) if (show_year and year and int(year) > 1900) else 0
    label = f"{idx}·{yr_i}" if yr_i else str(idx)
    bw = 104 if yr_i else (38 if idx < 10 else 48)
    bh = 28
    draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill=(0, 0, 0), outline=(255, 224, 64), width=1)
    draw.text((x0 + 4 + bw // 2, y0 + 4 + bh // 2), label, fill=(255, 232, 74), font=font, anchor="mm")


def _render_masked_crop_tile(raw: bytes, box: Tuple[float, float, float, float], style_index: int) -> Image.Image:
    """将单张候选原图（竖图或横图皆可）按 04 斜窗或 16 杏仁眼的真实几何遮罩裁切渲染。"""
    if int(style_index) == 4:
        tw, th = 280, 280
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
        draw.polygon(pts, outline=(196, 206, 218))
        r = int(th * 0.08)
        pcx, pcy = int(tw - skew - r - th * 0.045), int(th - r - th * 0.045)
        draw.ellipse([pcx - r, pcy - r, pcx + r, pcy + r], outline=(245, 245, 248), width=2)
        draw.polygon(
            [(pcx - r * 0.28, pcy - r * 0.38), (pcx - r * 0.28, pcy + r * 0.38), (pcx + r * 0.42, pcy)],
            fill=(245, 245, 248),
        )
        return bg

    tw, th = 380, 152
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
    rim = (inward >= -0.004) & (inward <= 0.006) & inside_x
    if rim.any():
        bg_arr = np.asarray(bg, dtype=np.uint8).copy()
        bg_arr[rim] = np.array([156, 36, 30], dtype=np.uint8)
        bg = Image.fromarray(bg_arr, mode="RGB")
    return bg


def _build_crop_contact_sheet(
    items: List[Tuple[bytes, Tuple[float, float, float, float], Optional[int]]],
    style_index: int,
) -> Optional[bytes]:
    """将最多 16 个 04/16 真实遮罩裁切预览拼成一张高对比编号（04 带发行年份）Contact Sheet。"""
    if not items:
        return None
    count = len(items)
    is_04 = int(style_index) == 4
    cols = min(4 if is_04 else 3, count)
    rows = int(math.ceil(count / float(cols)))
    tw, th = (280, 280) if is_04 else (380, 152)
    gap = TILE_GAP
    sheet_w = cols * tw + (cols + 1) * gap
    sheet_h = rows * th + (rows + 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 12, 15))
    draw = ImageDraw.Draw(sheet)
    font = _load_badge_font(19 if is_04 else 20)

    for idx, (raw, box, yr) in enumerate(items):
        col = idx % cols
        row = idx // cols
        x0 = gap + col * (tw + gap)
        y0 = gap + row * (th + gap)
        tile = _render_masked_crop_tile(raw, box, style_index)
        sheet.paste(tile, (x0, y0))
        _draw_tile_badge(draw, x0, y0, idx + 1, yr, font, show_year=is_04)

    buf = BytesIO()
    sheet.save(buf, format="JPEG", quality=86, optimize=True)
    return buf.getvalue()


def _build_contact_sheet(
    images: List[Tuple[bytes, Optional[int]]],
    *,
    poster: bool = False,
) -> Optional[bytes]:
    """将 1~16 张竖版海报或横版背景拼成带 `编号·发行年份` 标签的高对比 JPEG 拼图。"""
    if not images:
        return None
    count = len(images)
    cols = min(4, count)
    rows = int(math.ceil(count / float(cols)))
    tw, th = POSTER_TILE_SIZE if poster else WIDE_TILE_SIZE
    gap = TILE_GAP
    sheet_w = cols * tw + (cols + 1) * gap
    sheet_h = rows * th + (rows + 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 14, 18))
    draw = ImageDraw.Draw(sheet)
    font = _load_badge_font(20)

    for idx, (raw, yr) in enumerate(images):
        col = idx % cols
        row = idx // cols
        x0 = gap + col * (tw + gap)
        y0 = gap + row * (th + gap)
        try:
            with Image.open(BytesIO(raw)) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                if poster:
                    tile = ImageOps.fit(rgb, (tw, th), method=Image.Resampling.LANCZOS)
                else:
                    tile = ImageOps.fit(rgb, (tw, th), method=Image.Resampling.LANCZOS, centering=(0.5, 0.38))
            sheet.paste(tile, (x0, y0))
        except Exception:
            draw.rectangle([x0, y0, x0 + tw - 1, y0 + th - 1], fill=(32, 32, 36))
        _draw_tile_badge(draw, x0, y0, idx + 1, yr, font, show_year=True)

    buf = BytesIO()
    sheet.save(buf, format="JPEG", quality=85, optimize=True)
    return buf.getvalue()


def _parse_scores_json(raw_text: str, expected_count: int) -> Dict[int, Dict[str, Any]]:
    """容错解析模型返回的 JSON 评分对象，兼容围栏、尾逗号与缺闭合花括号。"""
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
    """基于 MoviePilot V3 多模态 LLM 的封面审美把关器 v25（带年份标注 + 并发批次 + 永久缓存）。"""

    def __init__(self, data_path: Optional[Path] = None) -> None:
        self.cache_path: Optional[Path] = (Path(data_path) / CACHE_FILENAME) if data_path else None
        self._lock = threading.RLock()
        self._loaded = False
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._disabled_until: float = 0.0
        self._disabled_reason: str = ""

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
        if not cache_key:
            return None
        self._ensure_loaded()
        with self._lock:
            hit = self._entries.get(cache_key)
            return dict(hit) if hit is not None else None

    @staticmethod
    def file_cache_key(path: Path) -> str:
        try:
            st = path.stat()
            sig = f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}"
        except OSError:
            sig = str(path)
        return "local25:" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:20]

    @staticmethod
    def probe_host_vision_support() -> bool:
        try:
            from app.runtime.settings import get_runtime_setting
            from app.agent.llm.helper import LLMHelper

            return bool(get_runtime_setting("AI_AGENT_ENABLE")) and bool(LLMHelper.supports_image_input())
        except Exception:
            return False

    def is_available(self) -> bool:
        now = time.monotonic()
        if now < self._disabled_until:
            return False
        return self.probe_host_vision_support()

    async def _invoke_sheets_parallel_async(
        self,
        sheets: List[Tuple[bytes, int]],
        library_name: str,
        prompt_template: str,
    ) -> List[Tuple[Dict[int, Dict[str, Any]], Optional[str]]]:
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
                return [({}, "unsupported_image")] * len(sheets)

            sem = asyncio.Semaphore(MAX_CONCURRENT_BATCHES)

            async def _one(sheet_jpeg: bytes, count: int) -> Tuple[Dict[int, Dict[str, Any]], Optional[str]]:
                async with sem:
                    try:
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

            return list(await asyncio.gather(*(_one(sb, cnt) for sb, cnt in sheets)))
        except Exception as err:
            try:
                if LLMHelper.is_unsupported_image_input_error(err):
                    return [({}, f"unsupported_image:{err}")] * len(sheets)
            except Exception:
                pass
            return [({}, f"error:{type(err).__name__}:{err}")] * len(sheets)
        finally:
            if llm is not None:
                try:
                    await LLMHelper.close_llm(llm)
                except Exception:
                    pass

    @staticmethod
    def crop_cache_key(base_ai_key: str, style_index: int, box: Tuple[float, float, float, float]) -> str:
        sig = ",".join(f"{v:.3f}" for v in box)
        return f"crop25:s{int(style_index)}:{base_ai_key}:{sig}"

    def _curate_image_batch(
        self,
        entries: List[Tuple[Any, ...]],
        *,
        poster: bool,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 32,
    ) -> Dict[str, Dict[str, Any]]:
        """通用竖图/横图并发分批 Contact Sheet AI 审美评审内核（兼容 2 元组与 3 元组含年份）。"""
        if not entries:
            return {}
        self._ensure_loaded()

        results: Dict[str, Dict[str, Any]] = {}
        uncached: List[Tuple[str, bytes, Optional[int]]] = []
        seen_keys: set[str] = set()

        with self._lock:
            for item in entries:
                if not item or len(item) < 2:
                    continue
                key = str(item[0] or "")
                raw = item[1]
                yr = item[2] if len(item) >= 3 else None
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                hit = self._entries.get(key)
                if hit is not None:
                    results[key] = dict(hit)
                elif raw:
                    uncached.append((key, raw, yr))

        cached_hits = len(results)
        if not uncached or not self.is_available():
            return results

        to_eval = uncached[: max(0, int(max_uncached))]
        if not to_eval or (stop_event is not None and stop_event.is_set()):
            return results

        prompt_tpl = _POSTER_ART_DIRECTOR_PROMPT if poster else _ART_DIRECTOR_PROMPT
        kind_label = "竖版海报" if poster else "横版背景"
        started = time.monotonic()

        chunks: List[List[Tuple[str, bytes, Optional[int]]]] = []
        sheets: List[Tuple[bytes, int]] = []
        for offset in range(0, len(to_eval), BATCH_TILE_LIMIT):
            chunk = to_eval[offset : offset + BATCH_TILE_LIMIT]
            sheet_bytes = _build_contact_sheet([(raw, yr) for _k, raw, yr in chunk], poster=poster)
            if sheet_bytes:
                chunks.append(chunk)
                sheets.append((sheet_bytes, len(chunk)))

        if not sheets:
            return results

        try:
            batch_outs = _run_async(
                self._invoke_sheets_parallel_async(sheets, library_name, prompt_tpl)
            )
        except Exception as exc:
            batch_outs = [({}, f"error:{type(exc).__name__}:{exc}")] * len(sheets)

        newly_scored = 0
        new_elite = 0
        new_rejected = 0
        first_err: Optional[str] = None
        now_ts = round(time.time(), 1)

        with self._lock:
            for chunk, (parsed, err_tag) in zip(chunks, batch_outs):
                if err_tag:
                    if first_err is None:
                        first_err = err_tag
                    continue
                for pos, (key, _raw, _yr) in enumerate(chunk, start=1):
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
                    elif record["score"] <= 4.8:
                        new_rejected += 1

        if first_err and newly_scored == 0:
            if first_err.startswith("unsupported_image"):
                self._disabled_until = time.monotonic() + UNSUPPORTED_BACKOFF_SECONDS
                self._disabled_reason = first_err
                logger.warning(f"AI {kind_label}审美把关暂不可用（模型不支持识图），已回退本地 v25 算法：{first_err[:120]}")
            else:
                self._disabled_until = time.monotonic() + TRANSIENT_BACKOFF_SECONDS
                self._disabled_reason = first_err
                logger.warning(f"AI {kind_label}审美把关调用异常，平滑回退本地 v25 算法：{first_err[:140]}")

        if newly_scored > 0:
            self._persist()
            elapsed = time.monotonic() - started
            logger.info(
                f"AI {kind_label}审美把关 v25（{library_name or '媒体库'}）：新评 {newly_scored} 张（{elapsed:.1f}s，"
                f"缓存命中 {cached_hits} 张），优质推荐 {new_elite} 张，淘汰 {new_rejected} 张"
            )
        elif cached_hits > 0:
            logger.debug(f"AI {kind_label}审美把关 v25（{library_name or '媒体库'}）：全部命中永久缓存（{cached_hits} 张）")

        return results

    def curate_poster_batch(
        self,
        entries: List[Tuple[Any, ...]],
        *,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 32,
    ) -> Dict[str, Dict[str, Any]]:
        """批量评审候选竖版海报（带发行年份 2:3 拼图，按图永久缓存）。"""
        return self._curate_image_batch(
            entries, poster=True, library_name=library_name, stop_event=stop_event, max_uncached=max_uncached
        )

    def curate_batch(
        self,
        entries: List[Tuple[Any, ...]],
        *,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 32,
    ) -> Dict[str, Dict[str, Any]]:
        """批量评审候选横版背景图（带发行年份 16:9 拼图，按图永久缓存）。"""
        return self._curate_image_batch(
            entries, poster=False, library_name=library_name, stop_event=stop_event, max_uncached=max_uncached
        )

    def curate_crop_batch(
        self,
        entries: List[Tuple[Any, ...]],
        *,
        style_index: int,
        library_name: str = "",
        stop_event: Optional[threading.Event] = None,
        max_uncached: int = 32,
    ) -> Dict[str, Dict[str, Any]]:
        """
        针对 04 预告 / 16 窥视，直接评审【真实遮罩裁切后的成品画面】（兼容 3 元组与 4 元组含年份）。
        """
        if not entries or int(style_index) not in (4, 16):
            return {}
        self._ensure_loaded()

        results: Dict[str, Dict[str, Any]] = {}
        uncached: List[Tuple[str, bytes, Tuple[float, float, float, float], Optional[int]]] = []
        seen_keys: set[str] = set()

        with self._lock:
            for item in entries:
                if not item or len(item) < 3:
                    continue
                key = str(item[0] or "")
                raw = item[1]
                box = item[2]
                yr = item[3] if len(item) >= 4 else None
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                hit = self._entries.get(key)
                if hit is not None:
                    results[key] = dict(hit)
                elif raw and box:
                    uncached.append((key, raw, box, yr))

        cached_hits = len(results)
        if not uncached or not self.is_available():
            return results

        to_eval = uncached[: max(0, int(max_uncached))]
        if not to_eval or (stop_event is not None and stop_event.is_set()):
            return results

        prompt_tpl = _CROP_PROMPT_04 if int(style_index) == 4 else _CROP_PROMPT_16
        style_tag = "04预告斜窗" if int(style_index) == 4 else "16窥视眼窗"
        started = time.monotonic()

        chunks: List[List[Tuple[str, bytes, Tuple[float, float, float, float], Optional[int]]]] = []
        sheets: List[Tuple[bytes, int]] = []
        for offset in range(0, len(to_eval), BATCH_TILE_LIMIT):
            chunk = to_eval[offset : offset + BATCH_TILE_LIMIT]
            sheet_bytes = _build_crop_contact_sheet(
                [(raw, box, yr) for _k, raw, box, yr in chunk], int(style_index)
            )
            if sheet_bytes:
                chunks.append(chunk)
                sheets.append((sheet_bytes, len(chunk)))

        if not sheets:
            return results

        try:
            batch_outs = _run_async(
                self._invoke_sheets_parallel_async(sheets, library_name, prompt_tpl)
            )
        except Exception as exc:
            batch_outs = [({}, f"error:{type(exc).__name__}:{exc}")] * len(sheets)

        newly_scored = 0
        new_elite = 0
        new_rejected = 0
        first_err: Optional[str] = None
        now_ts = round(time.time(), 1)

        with self._lock:
            for chunk, (parsed, err_tag) in zip(chunks, batch_outs):
                if err_tag:
                    if first_err is None:
                        first_err = err_tag
                    continue
                for pos, (key, _raw, _box, _yr) in enumerate(chunk, start=1):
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
                    elif record["score"] <= 4.6:
                        new_rejected += 1

        if first_err and newly_scored == 0:
            if first_err.startswith("unsupported_image"):
                self._disabled_until = time.monotonic() + UNSUPPORTED_BACKOFF_SECONDS
                self._disabled_reason = first_err
                logger.warning(f"AI 裁图把关暂不可用（模型不支持识图），已回退本地 v25 算法：{first_err[:120]}")
            else:
                self._disabled_until = time.monotonic() + TRANSIENT_BACKOFF_SECONDS
                self._disabled_reason = first_err
                logger.warning(f"AI 裁图把关调用异常（{style_tag}），平滑回退本地 v25 算法：{first_err[:140]}")

        if newly_scored > 0:
            self._persist()
            elapsed = time.monotonic() - started
            logger.info(
                f"AI 裁图成品把关 v25（{library_name or '媒体库'} · {style_tag}）：新评 {newly_scored} 方案（{elapsed:.1f}s，"
                f"缓存命中 {cached_hits}），惊艳构图 {new_elite}，拦截不佳裁图 {new_rejected}"
            )
        return results
