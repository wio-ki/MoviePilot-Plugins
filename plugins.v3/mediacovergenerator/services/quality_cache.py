"""
持久化选图特征与原图尺寸磁盘缓存（SQLite WAL + 内存热 LRU）。

解决大媒体库「初次慢 / 隔一段时间或重启后再次预览又变慢」的问题：
- Emby / Jellyfin 每张图片均带有内容哈希 `tag`，只要 `(server, item_id, image_kind, tag, kind, algo_ver)`
  未变，图片的像素特征（`base` 基础画质、`crop384` 精准人脸与裁图几何、`size` 原图原生宽高）即永久有效；
- 内存热 LRU（2,048 条，<0.01ms 命中）+ SQLite WAL 持久化（10,000 条 / 30 天，~0.2ms 命中，仅占 ~6~10 MB）；
- 兼容 `ScopedTTLCache` 接口（get / set / delete / clear / close），且常规重载/保存配置不清空磁盘持久化缓存。
"""

from __future__ import annotations

import pickle
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional, Tuple

from app.sdk.logging import logger

CACHE_DB_NAME = "quality_cache.sqlite"
DEFAULT_DISK_MAX_ENTRIES = 10000
DEFAULT_MEM_MAX_ENTRIES = 2048
DEFAULT_TTL_SECONDS = 30 * 86400  # 30 天（图片 tag 变更或算法版本升级会自动失效）
_PRUNE_INTERVAL_WRITES = 128


class PersistentQualityCache:
    """线程安全的两级持久化选图缓存（内存 LRU + SQLite WAL 磁盘库）。"""

    def __init__(
        self,
        data_path: Path,
        *,
        mem_maxsize: int = DEFAULT_MEM_MAX_ENTRIES,
        disk_maxsize: int = DEFAULT_DISK_MAX_ENTRIES,
        ttl: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._db_path = Path(data_path) / CACHE_DB_NAME
        self._mem_maxsize = max(64, int(mem_maxsize))
        self._disk_maxsize = max(512, int(disk_maxsize))
        self._ttl = max(60, int(ttl))
        self._lock = threading.RLock()
        self._mem: OrderedDict[str, Tuple[float, Any]] = OrderedDict()
        self._conn: Optional[sqlite3.Connection] = None
        self._writes_since_prune = 0
        self._init_db()

    def _init_db(self) -> None:
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._db_path), timeout=5.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    k TEXT PRIMARY KEY,
                    v BLOB NOT NULL,
                    exp REAL NOT NULL,
                    ts REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kv_cache_ts ON kv_cache(ts)")
            conn.commit()
            self._conn = conn
        except Exception as err:
            logger.warning(f"初始化持久化选图缓存失败，自动降级纯内存模式：{err}")
            self._conn = None

    def get(self, key: str, default: Any = None) -> Any:
        if not key:
            return default
        now = time.time()
        with self._lock:
            hit = self._mem.get(key)
            if hit is not None:
                exp, val = hit
                if now < exp:
                    self._mem.move_to_end(key)
                    return val
                self._mem.pop(key, None)

            if self._conn is None:
                return default
            try:
                row = self._conn.execute(
                    "SELECT v, exp FROM kv_cache WHERE k = ?", (key,)
                ).fetchone()
                if row is None:
                    return default
                blob, exp = row
                if now >= float(exp):
                    self._conn.execute("DELETE FROM kv_cache WHERE k = ?", (key,))
                    return default
                val = pickle.loads(zlib.decompress(blob))
                self._put_mem(key, val, float(exp))
                return val
            except Exception:
                return default

    def _put_mem(self, key: str, value: Any, exp: float) -> None:
        self._mem[key] = (exp, value)
        self._mem.move_to_end(key)
        while len(self._mem) > self._mem_maxsize:
            self._mem.popitem(last=False)

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        if not key or value is None:
            return
        eff_ttl = max(60, int(ttl if ttl is not None else self._ttl))
        now = time.time()
        exp = now + eff_ttl
        with self._lock:
            self._put_mem(key, value, exp)
            if self._conn is None:
                return
            try:
                blob = zlib.compress(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL), level=1)
                self._conn.execute(
                    "INSERT OR REPLACE INTO kv_cache (k, v, exp, ts) VALUES (?, ?, ?, ?)",
                    (key, sqlite3.Binary(blob), exp, now),
                )
                self._writes_since_prune += 1
                if self._writes_since_prune >= _PRUNE_INTERVAL_WRITES:
                    self._prune_locked(now)
                    self._writes_since_prune = 0
                self._conn.commit()
            except Exception as err:
                logger.debug(f"写入持久化选图缓存失败（忽略）：{err}")

    def _prune_locked(self, now: float) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute("DELETE FROM kv_cache WHERE exp <= ?", (now,))
            cnt_row = self._conn.execute("SELECT COUNT(*) FROM kv_cache").fetchone()
            total = int(cnt_row[0]) if cnt_row else 0
            if total > self._disk_maxsize:
                excess = total - int(self._disk_maxsize * 0.85)
                self._conn.execute(
                    "DELETE FROM kv_cache WHERE k IN (SELECT k FROM kv_cache ORDER BY ts ASC LIMIT ?)",
                    (max(1, excess),),
                )
        except Exception:
            pass

    def delete(self, key: str) -> None:
        if not key:
            return
        with self._lock:
            self._mem.pop(key, None)
            if self._conn is not None:
                try:
                    self._conn.execute("DELETE FROM kv_cache WHERE k = ?", (key,))
                    self._conn.commit()
                except Exception:
                    pass

    def clear(self, *, purge_disk: bool = False) -> None:
        """默认仅清空内存热区，保留磁盘持久化特征供重启/下次预览秒级复用。"""
        with self._lock:
            self._mem.clear()
            if purge_disk and self._conn is not None:
                try:
                    self._conn.execute("DELETE FROM kv_cache")
                    self._conn.commit()
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            self._mem.clear()
            if self._conn is not None:
                try:
                    self._conn.commit()
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
