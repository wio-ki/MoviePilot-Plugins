"""
网络请求与文件校验工具类。

遵循 MoviePilot V3 规范：不修改进程级 urllib3 全局警告配置，不降级 TLS 证书校验，
不调用外部 wget 子进程，统一基于宿主 RequestUtils / 安全 HTTP 会话完成流式下载。
"""

import hashlib
import time
from pathlib import Path
from typing import Dict, Optional

from PIL import ImageFont

from app.sdk.logging import logger
from app.sdk.network import RequestUtils

MAX_FONT_DOWNLOAD_BYTES = 40 * 1024 * 1024


class NetworkHelper:
    """带分块流式写入、超时、大小上限和重试机制的网络下载助手。"""

    def __init__(self, timeout: int = 30, max_retries: int = 3, connect_timeout: int = 15):
        self.timeout = max(5, int(timeout))
        self.connect_timeout = max(5, int(connect_timeout))
        self.max_retries = max(1, int(max_retries))

    def download_file_sync(
        self,
        url: str,
        save_path: Path,
        expected_size: Optional[int] = None,
        proxies: Optional[Dict[str, str]] = None,
        max_bytes: int = MAX_FONT_DOWNLOAD_BYTES,
    ) -> bool:
        """
        同步流式下载文件，严格校验证书、响应状态、体积上限与 Content-Length 完整性。

        :param url: 下载地址（仅允许 http/https）
        :param save_path: 本地目标路径
        :param expected_size: 期望字节数（可选）
        :param proxies: 代理映射（例如 settings.PROXY）
        :param max_bytes: 允许写入的最大字节数，防止异常响应耗尽磁盘
        :return: 是否下载成功
        """
        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
            logger.warning(f"拒绝非 HTTP(S) 下载地址: {url}")
            return False

        headers = {"User-Agent": "MoviePilot-MediaCoverGenerator/3.0"}
        req_timeout = max(self.timeout, self.connect_timeout)
        client = RequestUtils(headers=headers, proxies=proxies, timeout=req_timeout)

        for attempt in range(self.max_retries):
            try:
                logger.info(f"开始下载文件 (尝试 {attempt + 1}/{self.max_retries}): {url}")
                started = time.monotonic()
                response = client.get_res(url, stream=True)
                if response is None:
                    logger.warning(f"下载无响应 (尝试 {attempt + 1}/{self.max_retries}): {url}")
                else:
                    with response:
                        if response.status_code != 200:
                            logger.warning(f"下载失败，HTTP状态码: {response.status_code}")
                        elif self.__stream_to_file(response, save_path, expected_size, max_bytes):
                            size = save_path.stat().st_size
                            logger.info(
                                f"文件下载成功: {save_path}（{size} 字节，用时 {time.monotonic() - started:.1f} 秒）"
                            )
                            return True
            except Exception as error:
                logger.warning(f"下载出错 (尝试 {attempt + 1}/{self.max_retries}): {error}")

            self.__remove(save_path)
            if attempt < self.max_retries - 1:
                time.sleep(2 ** attempt)

        logger.error(f"文件下载失败，已重试 {self.max_retries} 次: {url}")
        return False

    @staticmethod
    def __stream_to_file(
        response,
        save_path: Path,
        expected_size: Optional[int],
        max_bytes: int,
    ) -> bool:
        """把响应分块写入本地文件，并校验大小上限与完整性。"""
        save_path.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with open(save_path, "wb") as output:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                written += len(chunk)
                if max_bytes and written > max_bytes:
                    logger.warning(f"下载文件超过上限 ({max_bytes} 字节)，已中止")
                    return False
                output.write(chunk)

        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit():
            expected_wire = int(declared)
            raw_stream = getattr(response, "raw", None)
            if raw_stream is not None and hasattr(raw_stream, "tell"):
                try:
                    received = raw_stream.tell()
                    if received and received != expected_wire:
                        logger.warning(f"文件不完整: 应为 {expected_wire} 字节，只收到 {received} 字节")
                        return False
                except Exception:
                    pass

        size = save_path.stat().st_size
        if expected_size and size != expected_size:
            logger.warning(f"文件大小不匹配: 期望 {expected_size}, 实际 {size}")
            return False
        if size == 0:
            logger.warning("下载到的文件是空的")
            return False
        return True

    @staticmethod
    def __remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def validate_font_file(font_path: Path) -> bool:
    """验证字体文件是否存在、非空且可由 Pillow FreeType 正常解析。"""
    try:
        if not font_path.is_file() or font_path.stat().st_size == 0:
            return False
        ImageFont.truetype(str(font_path), 12)
        return True
    except Exception as error:
        logger.warning(f"字体文件验证失败: {font_path}, 错误: {error}")
        return False


def get_file_hash(file_path: Path) -> Optional[str]:
    """计算文件的 MD5 哈希值。"""
    try:
        if not file_path.is_file():
            return None
        hash_md5 = hashlib.md5()
        with open(file_path, "rb") as file_obj:
            for chunk in iter(lambda: file_obj.read(65536), b""):
                hash_md5.update(chunk)
        return hash_md5.hexdigest()
    except Exception as error:
        logger.warning(f"计算文件哈希失败: {file_path}, 错误: {error}")
        return None
