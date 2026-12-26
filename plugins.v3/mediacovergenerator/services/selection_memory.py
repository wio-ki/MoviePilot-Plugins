"""
跨模式选图防重复轮换记忆（Anti-Repetition Selection Memory）。

解决「前后两次生成封面（无论预览、手动生成、定时更新现有封面、定时轮换现有风格、入库自动更新，
静态或动态）尽量不要选到相同图片导致审美疲劳」的核心需求：
1. 按媒体库（server-library_id 或 custom:库名）原子持久化最近 3 轮的选图内容指纹（recent_picks.json）；
2. 同时记录「同类型桶（poster / wide / crop04 / crop16）」与「该库全局最近一轮（all_runs）」，
   即使定时轮换从竖图风格切到横图或 04 裁图风格，也能避免前后两版封面主打同一部剧；
3. 惩罚权重严格只在 quality.rank() 的合格优质池（good）内部起效：
   - 只要库里还有未在上一轮用过的优质图，新图稳定胜出，保证前后两次封面耳目一新；
   - 小库优质素材极少时，自动按“最久未使用优先”在优质图内轮换，绝不为了避重而退选低质/差图！
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.sdk.logging import logger
from app.plugins.mediacovergenerator.style.catalog import style_info

MEMORY_VERSION = "v1"
MEMORY_FILENAME = "recent_picks.json"
MAX_RUNS_PER_BUCKET = 3
MAX_LIBRARIES = 240

# 轮换衰减梯度（严格作用于 good 优质池内，单位与 quality.py v25 评分尺度 [0.4..5.0] 对齐）：
# - 上一轮（run -1）：主图首槽降权 7.20、其余槽 4.80，确保有新鲜好图时绝不撞图，且极小库首图也会轮换
# - 上上轮（run -2）：主图降权 4.20、其余槽 3.40，大中型库可连续 3 轮不重样
# - 三轮前（run -3）：温和降权 1.40 / 1.00，保持均匀长周期轮换，且绝不退选 bad 差图
_LEAD_DECAY = (7.20, 4.20, 1.40)
_SLOT_DECAY = (4.80, 3.40, 1.00)
_CROSS_BUCKET_FACTOR = 0.90  # 跨风格轮换（如竖图切横图/04裁图）同样强避开紧邻上一轮同一作品


def style_bucket(style_index: Optional[int]) -> str:
    """将 16 款风格归一化到 4 个审美选图桶。"""
    if style_index is None:
        return "wide"
    s_idx = int(style_index)
    if s_idx == 4:
        return "crop04"
    if s_idx == 16:
        return "crop16"
    try:
        return "poster" if style_info(s_idx).poster else "wide"
    except Exception:
        return "wide"


class RecentPicksStore:
    """线程安全、原子落盘的单库选图轮换记忆库。"""

    def __init__(self, data_path: Optional[Path] = None) -> None:
        self.path: Optional[Path] = (Path(data_path) / MEMORY_FILENAME) if data_path else None
        self._lock = threading.RLock()
        self._loaded = False
        self._libs: Dict[str, Dict[str, Any]] = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            if not self.path or not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("version") == MEMORY_VERSION and isinstance(raw.get("libraries"), dict):
                    self._libs = {
                        str(k): v
                        for k, v in raw["libraries"].items()
                        if isinstance(v, dict)
                    }
            except Exception as err:
                logger.debug(f"读取选图轮换记忆失败，将自动初始化：{err}")
                self._libs = {}

    def _persist(self) -> None:
        if not self.path:
            return
        with self._lock:
            if len(self._libs) > MAX_LIBRARIES:
                ordered = sorted(self._libs.items(), key=lambda kv: float(kv[1].get("ts") or 0.0))
                self._libs = dict(ordered[-MAX_LIBRARIES:])
            payload = {"version": MEMORY_VERSION, "libraries": self._libs}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.parent / f".{MEMORY_FILENAME}.{secrets.token_hex(6)}.tmp"
                tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                tmp.replace(self.path)
            except Exception as err:
                logger.debug(f"保存选图轮换记忆失败：{err}")

    def get_penalties(
        self,
        lib_key: str,
        style_index: Optional[int],
    ) -> Tuple[Dict[str, float], Dict[str, float]]:
        """
        返回 (recent_lead_pen, recent_any_pen)：
        键为作品/素材内容指纹，值为防重复软降权分（>0）。
        """
        if not lib_key:
            return {}, {}
        self._ensure_loaded()
        bucket = style_bucket(style_index)
        lead_pen: Dict[str, float] = {}
        any_pen: Dict[str, float] = {}

        with self._lock:
            rec = self._libs.get(str(lib_key))
            if not isinstance(rec, dict):
                return {}, {}
            buckets = rec.get("buckets") or {}
            b_runs = buckets.get(bucket) or []
            all_runs = rec.get("all_runs") or []

        def _apply(runs: List[Any], scale: float) -> None:
            for age, run in enumerate(runs[:MAX_RUNS_PER_BUCKET]):
                if not isinstance(run, list):
                    continue
                lp_lead = _LEAD_DECAY[age] * scale
                lp_other = _SLOT_DECAY[age] * scale * 1.05
                ap_val = _SLOT_DECAY[age] * scale
                for pos, key in enumerate(run):
                    ks = str(key or "").strip()
                    if not ks:
                        continue
                    cur_l = lp_lead if pos == 0 else lp_other
                    if cur_l > lead_pen.get(ks, 0.0):
                        lead_pen[ks] = round(cur_l, 3)
                    if ap_val > any_pen.get(ks, 0.0):
                        any_pen[ks] = round(ap_val, 3)

        _apply(b_runs, 1.0)
        _apply(all_runs, _CROSS_BUCKET_FACTOR)
        return lead_pen, any_pen

    def record_picks(
        self,
        lib_key: str,
        style_index: Optional[int],
        keys: Iterable[Optional[str]],
        *,
        update_all_runs: bool = True,
    ) -> None:
        """记录本轮最终使用的作品指纹（第 0 项视为主视觉首图），并原子落盘。"""
        if not lib_key:
            return
        clean: List[str] = []
        seen: set[str] = set()
        for k in keys or ():
            ks = str(k or "").strip()
            if ks and ks not in seen:
                seen.add(ks)
                clean.append(ks)
        if not clean:
            return
        clean = clean[:24]
        bucket = style_bucket(style_index)
        self._ensure_loaded()

        with self._lock:
            rec = self._libs.get(str(lib_key))
            if not isinstance(rec, dict):
                rec = {"all_runs": [], "buckets": {}, "ts": 0.0}
                self._libs[str(lib_key)] = rec
            buckets = rec.setdefault("buckets", {})
            b_runs = [r for r in (buckets.get(bucket) or []) if isinstance(r, list)]
            b_runs.insert(0, clean)
            buckets[bucket] = b_runs[:MAX_RUNS_PER_BUCKET]
            if update_all_runs:
                a_runs = [r for r in (rec.get("all_runs") or []) if isinstance(r, list)]
                a_runs.insert(0, clean)
                rec["all_runs"] = a_runs[:MAX_RUNS_PER_BUCKET]
            rec["ts"] = round(time.time(), 1)
        self._persist()

    def clear_library(self, lib_key: str) -> None:
        if not lib_key:
            return
        self._ensure_loaded()
        with self._lock:
            if str(lib_key) in self._libs:
                self._libs.pop(str(lib_key), None)
        self._persist()
