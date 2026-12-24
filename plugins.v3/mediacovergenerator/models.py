"""
动态封面工坊 V3 OpenAPI 强类型请求与响应模型。

所有普通 JSON 端点均使用参数化的 `schemas.Response[T]` 与强类型 Pydantic 请求体模型，
避免泛化为 `Response[Any]` 或裸 query 写参数。
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ------------------------------------------------------------------
# 强类型写操作请求体模型
# ------------------------------------------------------------------


class ConfirmActionRequest(BaseModel):
    """带显式确认语义的操作请求（清理缓存、重置风格等）。"""

    confirmed: bool = True


class FileActionRequest(BaseModel):
    """历史封面删除或重新应用请求。"""

    file: str = Field(..., min_length=1, max_length=256)
    library: str = Field(default="", max_length=256)


class GenerateRequest(BaseModel):
    """触发后台封面生成、极空间本地生成或重试上传请求。"""

    library: str = Field(default="", max_length=256)
    mode: Literal["update", "local", "retry"] = "update"


class AssignStylesRequest(BaseModel):
    """批量顺次分配动态风格请求。"""

    generate: bool = False
    confirmed: bool = True


class RotateStylesRequest(BaseModel):
    """按轮换范围顺延一档（可选同时更新轮换范围或立即触发生成）。"""

    generate: bool = False
    rotate_styles: Optional[List[int]] = None


class SetCoverStyleRequest(BaseModel):
    """设置默认风格 ID（static_1..16 / animated_1..16）请求。"""

    style: str = Field(..., min_length=1, max_length=32)


class SelectStyleRequest(BaseModel):
    """按编号切换全局或单库封面风格请求。"""

    index: int = Field(default=1, ge=1, le=16)
    library: str = Field(default="", max_length=256)


class SetStyleVariantRequest(BaseModel):
    """切换动静形态（animated / static）请求。"""

    variant: Literal["animated", "static"] = "animated"
    library: str = Field(default="", max_length=256)


class LibraryKeyRequest(BaseModel):
    """仅需指定目标媒体库 key 的写操作请求。"""

    library: str = Field(default="", max_length=256)


class PinnedMediaItem(BaseModel):
    """单库钉选或排除的媒体条目摘要。"""

    id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(default="", max_length=256)
    year: str = Field(default="", max_length=16)
    type: str = Field(default="", max_length=32)


class LibraryOverrideRequest(BaseModel):
    """更新单库细粒度独立配置的请求体。"""

    library: str = Field(..., min_length=1, max_length=256)
    sort_by: str = Field(default="", max_length=32)
    bg_color: str = Field(default="", max_length=64)
    locked: bool = False
    custom_dir: str = Field(default="", max_length=512)
    pinned_items: Optional[List[PinnedMediaItem]] = None
    excluded_items: Optional[List[PinnedMediaItem]] = None
    rotate_styles: Optional[List[int]] = None


class ApplyThemePackRequest(BaseModel):
    """一键应用整库主题套装请求体。"""

    pack_id: str = Field(..., min_length=1, max_length=64)
    apply_titles: bool = True
    generate: bool = False
    confirmed: bool = True


class QuickSetupRequest(BaseModel):
    """新用户 30 秒极简引导一键配置请求体。"""

    action: Literal["setup", "setup_and_generate", "dismiss"] = "setup_and_generate"
    servers: List[str] = Field(default_factory=list)
    pack_id: str = Field(default="director_mix", max_length=64)
    variant: Literal["animated", "static"] = "animated"
    fill_titles: bool = True


class LivePreviewRequest(BaseModel):
    """单帧实时 WYSIWYG 排版预览请求，复用已有缓存素材在毫秒级返回 JPEG 预览图。"""

    style_index: int = Field(default=1, ge=1, le=16)
    library: str = Field(default="", max_length=256)
    zh_title: Optional[str] = Field(default=None, max_length=64)
    en_title: Optional[str] = Field(default=None, max_length=96)
    zh_font_preset: Optional[str] = Field(default=None, max_length=64)
    en_font_preset: Optional[str] = Field(default=None, max_length=64)
    zh_font_custom: Optional[str] = Field(default=None, max_length=512)
    en_font_custom: Optional[str] = Field(default=None, max_length=512)
    title_scale: Optional[float] = Field(default=None, ge=0.5, le=2.0)
    zh_font_size: Optional[float] = Field(default=None, ge=0, le=400)
    en_font_size: Optional[float] = Field(default=None, ge=0, le=300)
    zh_font_offset: Optional[float] = Field(default=None, ge=-300, le=300)
    title_spacing: Optional[float] = Field(default=None, ge=-100, le=300)
    en_line_spacing: Optional[float] = Field(default=None, ge=-100, le=200)
    zh_letter_spacing: Optional[float] = Field(default=None, ge=-50, le=100)
    en_letter_spacing: Optional[float] = Field(default=None, ge=-50, le=100)
    blur_size: Optional[int] = Field(default=None, ge=0, le=200)
    color_ratio: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    bg_color_mode: Optional[str] = Field(default=None, max_length=32)
    custom_bg_color: Optional[str] = Field(default=None, max_length=64)


class PresetImportRequest(BaseModel):
    """导入动态封面工坊风格方案包请求。"""

    preset: Dict[str, Any] = Field(...)
    merge: bool = False


# ------------------------------------------------------------------
# 强类型响应数据模型
# ------------------------------------------------------------------


class ActionResultData(BaseModel):
    """通用写操作结果负载。"""

    model_config = ConfigDict(extra="allow")

    detail: Optional[str] = None
    applied: Optional[bool] = None
    library: Optional[str] = None
    rotated_style: Optional[str] = None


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

    sort_by: str = ""
    bg_color: str = ""
    locked: bool = False
    custom_dir: str = ""
    pinned_items: List[PinnedMediaItem] = Field(default_factory=list)
    excluded_items: List[PinnedMediaItem] = Field(default_factory=list)
    rotate_styles: List[int] = Field(default_factory=list)


class ThemePackItem(BaseModel):
    """内置整库主题套装元数据。"""

    id: str
    name: str
    tagline: str = ""
    desc: str = ""
    recommended: bool = False
    swatches: List[str] = Field(default_factory=list)
    variant: str = "animated"
    preview_styles: List[int] = Field(default_factory=list)


class OnboardingServerItem(BaseModel):
    """引导页检测到的可用媒体服务器。"""

    name: str
    type: str = ""
    selected: bool = False


class OnboardingData(BaseModel):
    """新用户 30 秒首屏出图引导状态。"""

    show: bool = False
    dismissed: bool = False
    has_servers: bool = False
    has_covers: bool = False
    available_servers: List[OnboardingServerItem] = Field(default_factory=list)
    default_pack_id: str = "director_mix"


class LibraryMediaItem(BaseModel):
    """媒体库内可选影视条目（供选片锁图 / 排除剧照弹窗展示）。"""

    id: str
    name: str
    year: str = ""
    type: str = ""
    has_backdrop: bool = False
    has_poster: bool = False
    thumb_url: str = ""
    pinned: bool = False
    excluded: bool = False


class LibraryItemsData(BaseModel):
    """媒体库条目检索响应。"""

    library: str = ""
    library_name: str = ""
    items: List[LibraryMediaItem] = Field(default_factory=list)


class LibraryEntryItem(BaseModel):
    """详情页展示的媒体库条目。"""

    model_config = ConfigDict(extra="allow")

    name: str
    server: str = ""
    type: str = ""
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
    custom_material_dir: str = ""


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
    """本地预览元数据（使用无敏感词的 batch 标识）。"""

    library: str = ""
    time: str = ""
    stale: bool = False
    styles: Dict[str, LocalPreviewStyleUrls] = Field(default_factory=dict)


class CacheBreakdownData(BaseModel):
    """存储目录分项大小与配额使用概览。"""

    total_bytes: int = 0
    total_text: str = "0 B"
    quota_mb: int = 256
    usage_percent: float = 0.0
    output: str = "0 B"
    preview: str = "0 B"
    input: str = "0 B"
    fonts: str = "0 B"
    examples_cache: str = "0 B"


class StateData(BaseModel):
    """详情页 / 仪表盘 / 各分页状态快照（不同 view 返回对应字段子集）。"""

    model_config = ConfigDict(extra="allow")

    plugin_version: Optional[str] = None
    source_plugin_slug: Optional[str] = None
    asset_base: Optional[str] = None
    static_asset_base: Optional[str] = None
    rotate_style: Optional[bool] = None
    rotate_cron: Optional[str] = None
    rotate_styles: Optional[List[int]] = None
    cron: Optional[str] = None
    anonymous: Optional[bool] = None
    local_preview: Optional[LocalPreviewData] = None
    api_prefix: Optional[str] = None
    enabled: Optional[bool] = None
    warnings: Optional[List[str]] = None
    style_index: Optional[int] = None
    style_variant: Optional[str] = None
    style_count: Optional[int] = None
    animation_format: Optional[str] = None
    task: Optional[TaskProgressData] = None
    last_run_text: Optional[str] = None
    last_result: Optional[str] = None
    history_limit: Optional[int] = None
    libraries: Optional[List[LibraryEntryItem]] = None
    library_active: Optional[int] = None
    libraries_pending: Optional[bool] = None
    history: Optional[List[HistoryCoverItem]] = None
    history_total: Optional[int] = None
    checks: Optional[List[CheckItem]] = None
    cache_images: Optional[str] = None
    cache_fonts: Optional[str] = None
    cache_breakdown: Optional[CacheBreakdownData] = None
    styles: Optional[List[StyleCatalogItem]] = None
    theme_packs: Optional[List[ThemePackItem]] = None
    onboarding: Optional[OnboardingData] = None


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
    failedLibraries: List[str] = Field(default_factory=list)
    style: str = ""
    styleIndex: int = 1
    styleVariant: str = "animated"
    library: str = ""
    lastRunText: str = ""
    lastMessage: str = ""
    auto: bool = False
    ts: float = 0.0


class OptionItem(BaseModel):
    """下拉选择项。"""

    title: str
    value: str


class IntOptionItem(BaseModel):
    """整数值下拉选择项。"""

    title: str
    value: int


class LibraryFormOptionItem(BaseModel):
    """表单媒体库下拉项及标题模板。"""

    title: str
    value: str
    server: str
    name: str
    template: str = ""
    has_builtin_template: bool = True


class FormMetaData(BaseModel):
    """配置页元数据。"""

    model_config = ConfigDict(extra="allow")

    plugin_version: Optional[str] = None
    source_plugin_slug: Optional[str] = None
    server_items: Optional[List[OptionItem]] = None
    server_hint: Optional[str] = None
    ai_vision_available: Optional[bool] = None
    style_count: Optional[int] = None
    style_options: Optional[List[IntOptionItem]] = None
    saved_config: Optional[Dict[str, Any]] = None
    default_model: Optional[Dict[str, Any]] = None
    asset_base: Optional[str] = None
    static_asset_base: Optional[str] = None
    title_example: Optional[str] = None
    zh_font_items: Optional[List[OptionItem]] = None
    en_font_items: Optional[List[OptionItem]] = None
    styles: Optional[List[StyleCatalogItem]] = None
    typography_presets: Optional[List[Dict[str, Any]]] = None
    font_dir: Optional[str] = None
    custom_dir_root: Optional[str] = None
    output_dir_root: Optional[str] = None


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


class LivePreviewResultData(BaseModel):
    """单帧实时 WYSIWYG 排版预览返回结果。"""

    data_url: str
    style_index: int
    library: str
    elapsed_ms: int
    source: str = "cache"


class PresetExportData(BaseModel):
    """风格方案导出载荷。"""

    schema_version: int = 1
    plugin_version: str
    exported_at: str
    config: Dict[str, Any]
    library_styles: Dict[str, str] = Field(default_factory=dict)
    library_overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class BrowseFsRootItem(BaseModel):
    """服务器目录浏览快捷入口。"""

    label: str
    path: str
    icon: str = "mdi-folder-outline"


class BrowseFsEntry(BaseModel):
    """服务器目录浏览单条子目录或文件。"""

    name: str
    path: str
    type: Literal["dir", "file"]
    size: int = 0
    size_text: str = ""
    ext: str = ""
    selectable: bool = False
    is_font: bool = False
    is_image: bool = False
    mtime: str = ""


class BrowseFsData(BaseModel):
    """服务器目录/文件浏览响应载荷。"""

    kind: Literal["directory", "file"] = "directory"
    scope: str = "storage"
    current_path: str
    parent_path: Optional[str] = None
    can_go_up: bool = False
    roots: List[BrowseFsRootItem] = Field(default_factory=list)
    entries: List[BrowseFsEntry] = Field(default_factory=list)
    dir_count: int = 0
    file_count: int = 0
    matched_file_count: int = 0
    truncated: bool = False
