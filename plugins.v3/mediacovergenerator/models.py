"""
动态封面工坊 V3 OpenAPI 强类型响应与请求模型。

所有普通 JSON 端点均返回参数化的 `schemas.Response[T]`，避免泛化为 `Response[Any]`。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class ActionResultData(BaseModel):
    """通用写操作结果负载。"""

    model_config = ConfigDict(extra="allow")

    detail: Optional[str] = None
    applied: Optional[bool] = None
    library: Optional[str] = None


class StyleCatalogItem(BaseModel):
    """单款封面风格元信息。"""

    index: int
    name: str
    desc: str
    motion: str
    slots: int
    poster: bool
    is_new: bool = False


class TaskProgressData(BaseModel):
    """当前后台任务状态摘要。"""

    running: bool = False
    done: int = 0
    total: int = 0
    current: str = ""
    library: str = ""


class LibraryStatusItem(BaseModel):
    """单个媒体库最近一次生成结果。"""

    model_config = ConfigDict(extra="allow")

    ok: bool = True
    outcome: str = "uploaded"
    name: str = ""
    time: str = ""
    style: str = ""
    message: str = ""


class LibraryOverrideItem(BaseModel):
    """单库细粒度独立配置。"""

    sort_by: str = ""  # "", "Random", "DateCreated", "PremiereDate"
    bg_color: str = ""  # 独立点缀色（如 #58DDA3），空表示继承
    locked: bool = False  # 锁定封面，批量/定时/入库自动更新跳过此库
    custom_dir: str = ""  # 独立自定义素材目录（可选）


class LibraryOverrideRequest(BaseModel):
    """更新单库细粒度配置的请求体。"""

    library: str = Field(..., min_length=1, max_length=256)
    sort_by: str = Field(default="", max_length=32)
    bg_color: str = Field(default="", max_length=64)
    locked: bool = False
    custom_dir: str = Field(default="", max_length=512)


class LibraryEntryItem(BaseModel):
    """详情页展示的媒体库条目。"""

    model_config = ConfigDict(extra="allow")

    name: str
    server: str = ""
    key: str
    encoded_key: str
    zspace: bool = False
    active: bool = True
    status: Optional[LibraryStatusItem] = None
    thumb: Optional[str] = None
    raw_url: Optional[str] = None
    own_style: str = ""
    own_variant: Optional[str] = None
    own_index: Optional[int] = None
    override: LibraryOverrideItem = Field(default_factory=LibraryOverrideItem)


class HistoryCoverItem(BaseModel):
    """已保存历史封面条目。"""

    model_config = ConfigDict(extra="allow")

    name: str
    encoded_name: str
    library: str = ""
    title: str = ""
    mtime: str = ""
    mtime_ts: float = 0.0
    size: str = ""
    src: str = ""
    raw_url: str = ""
    download_api_path: str = ""
    mime_type: str = "image/jpeg"
    is_animated: bool = False
    target_library_key: Optional[str] = None


class CheckItem(BaseModel):
    """运行健康检查条目。"""

    ok: bool
    title: str
    note: str = ""


class LocalPreviewStyleUrls(BaseModel):
    """本地预览单款风格地址。"""

    still: Optional[str] = None
    gif: Optional[str] = None
    motion: Optional[str] = None


class LocalPreviewData(BaseModel):
    """本地预览元数据。"""

    library: str = ""
    time: str = ""
    stale: bool = False
    styles: Dict[str, LocalPreviewStyleUrls] = Field(default_factory=dict)


class StateData(BaseModel):
    """详情页 / 仪表盘 / 各分页状态快照（不同 view 返回对应字段子集）。"""

    model_config = ConfigDict(extra="allow")

    plugin_version: Optional[str] = None
    source_plugin_slug: Optional[str] = None
    asset_base: Optional[str] = None
    static_asset_base: Optional[str] = None
    rotate_style: Optional[bool] = None
    cron: Optional[str] = None
    anonymous: Optional[bool] = None
    local_preview: Optional[LocalPreviewData] = None
    api_prefix: Optional[str] = None
    enabled: Optional[bool] = None
    warnings: Optional[List[str]] = None
    style_index: Optional[int] = None
    style_variant: Optional[str] = None
    style_count: Optional[int] = None
    task: Optional[TaskProgressData] = None
    page_tab: Optional[str] = None
    last_run_text: Optional[str] = None
    last_result: Optional[str] = None
    history_limit: Optional[int] = None
    clean_armed: Optional[str] = None
    libraries: Optional[List[LibraryEntryItem]] = None
    library_active: Optional[int] = None
    style_target: Optional[str] = None
    libraries_pending: Optional[bool] = None
    history: Optional[List[HistoryCoverItem]] = None
    history_total: Optional[int] = None
    checks: Optional[List[CheckItem]] = None
    cache_images: Optional[str] = None
    cache_fonts: Optional[str] = None
    styles: Optional[List[StyleCatalogItem]] = None


class TaskStateData(BaseModel):
    """高频轻量任务进度快照。"""

    running: bool = False
    done: int = 0
    total: int = 0
    current: str = ""
    library: str = ""
    last_run_text: str = ""
    last_result: str = ""
    library_status: Dict[str, LibraryStatusItem] = Field(default_factory=dict)


class AgentPetStateData(BaseModel):
    """咔嗒舞台状态快照。"""

    enabled: bool = False
    noServer: bool = True
    running: bool = False
    done: int = 0
    total: int = 0
    failed: int = 0
    style: str = ""
    library: str = ""
    auto: bool = False
    ts: float = 0.0


class OptionItem(BaseModel):
    """下拉选择项。"""

    title: str
    value: str


class LibraryFormOptionItem(BaseModel):
    """表单媒体库下拉项及标题模板。"""

    title: str
    value: str
    server: str
    name: str
    template: str = ""


class FormMetaData(BaseModel):
    """配置页元数据。"""

    model_config = ConfigDict(extra="allow")

    plugin_version: Optional[str] = None
    source_plugin_slug: Optional[str] = None
    server_items: Optional[List[OptionItem]] = None
    server_hint: Optional[str] = None
    style_count: Optional[int] = None
    saved_config: Optional[Dict[str, Any]] = None
    default_model: Optional[Dict[str, Any]] = None
    asset_base: Optional[str] = None
    static_asset_base: Optional[str] = None
    title_example: Optional[str] = None
    zh_font_items: Optional[List[OptionItem]] = None
    en_font_items: Optional[List[OptionItem]] = None
    styles: Optional[List[StyleCatalogItem]] = None
    typography_presets: Optional[List[Dict[str, Any]]] = None


class FormLibrariesData(BaseModel):
    """配置页媒体库选项列表。"""

    library_items: List[LibraryFormOptionItem] = Field(default_factory=list)


class UploadResultData(BaseModel):
    """自定义素材或字体上传结果。"""

    path: str
    filename: str
    size: int
    library: Optional[str] = None
    slot: Optional[str] = None
