"""
动态封面工坊 V3 安全边界与鉴权依赖。

- 静态预览图、历史图与 SSE 事件流使用宿主 `resource_token` Cookie 或 `Authorization: Bearer`
  校验身份，不再在图片 URL 查询参数中暴露任何认证令牌。
- 管理员写操作端点通过 `verify_plugin_admin_access` 校验超级管理员权限（基于稳定 `app.sdk.security`）。
- 对自定义本地字体路径、上传素材和上传字体实施目录白名单、大小上限与真实文件格式校验。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Annotated, Optional, Tuple

from fastapi import HTTPException, Request, Response, Security
from PIL import Image, ImageFont

from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.security import (
    api_key_header,
    api_key_query,
    oauth2_scheme_manual_error,
    resource_token_cookie,
    verify_resource_token,
    verify_token,
)

MAX_UPLOAD_IMAGE_BYTES = 15 * 1024 * 1024
MAX_UPLOAD_FONT_BYTES = 25 * 1024 * 1024
ALLOWED_FONT_EXTENSIONS = frozenset({".ttf", ".otf", ".woff", ".woff2", ".ttc"})
ALLOWED_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})


def verify_plugin_resource_access(
    request: Request,
    response: Response,
    resource_token: Annotated[Optional[str], Security(resource_token_cookie)] = None,
):
    """
    校验图片与 SSE 资源的访问身份。

    Web 端 `<img>` / `EventSource` 自动携带宿主 `MoviePilot` 资源 Cookie；
    MoviePilot-App 原生壳被动资源拦截同时携带资源 Cookie 与 `Authorization: Bearer`。
    若资源 Cookie 过期但仍带有有效 Bearer 令牌，自动回退 Bearer 并刷新资源 Cookie。
    """
    auth_header = (request.headers.get("authorization") or "").strip()
    jwt_token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

    if resource_token:
        try:
            return verify_resource_token(resource_token)
        except HTTPException:
            if not jwt_token:
                raise

    if jwt_token:
        return verify_token(
            request=request,
            response=response,
            jwt_token=jwt_token,
            api_key=None,
            api_token=None,
        )

    raise HTTPException(status_code=401, detail="Not authenticated")


def verify_plugin_admin_access(
    request: Request,
    response: Response,
    jwt_token: Annotated[Optional[str], Security(oauth2_scheme_manual_error)] = None,
    key_header: Annotated[Optional[str], Security(api_key_header)] = None,
    key_query: Annotated[Optional[str], Security(api_key_query)] = None,
):
    """
    校验管理类写操作端点的超级管理员身份（仅依赖稳定 `app.sdk.security`）。

    普通登录用户仅允许访问只读 GET 接口，无法调用生成、切换风格、修改覆写、清理缓存或导入方案等写操作。
    """
    payload = verify_token(
        request=request,
        response=response,
        jwt_token=jwt_token,
        api_key=key_header or key_query,
        api_token=None,
    )
    if not bool(getattr(payload, "super_user", False)):
        raise HTTPException(status_code=403, detail="动态封面工坊管理操作需要管理员权限")
    return payload


def allowed_local_font_roots(data_path: Path, plugin_dir: Path) -> Tuple[Path, ...]:
    """返回允许插件读取本地字体文件的安全根目录白名单。"""
    candidates = [
        data_path,
        plugin_dir,
        Path(settings.CONFIG_PATH),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
    ]
    roots = []
    seen = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return tuple(roots)


def resolve_safe_local_font(raw_path: str, data_path: Path, plugin_dir: Path) -> Optional[Path]:
    """校验用户指定的本地字体路径位于安全目录白名单内且为合法字体文件。"""
    if not raw_path or not isinstance(raw_path, str):
        return None
    try:
        candidate = Path(raw_path.strip()).expanduser().resolve()
    except OSError:
        return None
    if candidate.suffix.lower() not in ALLOWED_FONT_EXTENSIONS or not candidate.is_file():
        return None
    roots = allowed_local_font_roots(data_path, plugin_dir)
    if not any(candidate.is_relative_to(root) for root in roots):
        logger.warning(f"拒绝访问白名单目录之外的本地字体路径: {candidate}")
        return None
    return candidate


def validate_uploaded_image(raw: bytes, filename: str) -> Tuple[str, bytes]:
    """校验上传的自定义素材图片大小、扩展名与真实图像内容。"""
    if not raw:
        raise ValueError("上传图片内容为空")
    if len(raw) > MAX_UPLOAD_IMAGE_BYTES:
        raise ValueError("图片体积超过 15 MB 上限")
    ext = Path(filename or "upload.jpg").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        ext = ".jpg"
    try:
        with Image.open(BytesIO(raw)) as img:
            img.verify()
    except Exception as error:
        raise ValueError(f"无法识别为有效图片文件：{error}") from error
    return ext, raw


def validate_uploaded_font(raw: bytes, filename: str) -> Tuple[str, bytes]:
    """校验上传的自定义字体大小、扩展名与真实 FreeType 头部。"""
    if not raw:
        raise ValueError("上传字体内容为空")
    if len(raw) > MAX_UPLOAD_FONT_BYTES:
        raise ValueError("字体文件超过 25 MB 上限")
    ext = Path(filename or "custom.ttf").suffix.lower()
    if ext not in ALLOWED_FONT_EXTENSIONS:
        raise ValueError("仅支持 .ttf、.otf、.woff、.woff2、.ttc 字体文件")
    try:
        ImageFont.truetype(BytesIO(raw), 16)
    except Exception as error:
        raise ValueError(f"无法解析为有效字体文件：{error}") from error
    return ext, raw
