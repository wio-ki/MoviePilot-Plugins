"""
MoviePilot V3 智能体（AI Agent）工具集：让“咔嗒”及智能助手完整替代动态封面工坊的全部手动操作。

覆盖能力（6 个正交高内聚工具）：
1. `mcg_get_status`（只读）：查询启用状态、风格、媒体库独立覆写、最近结果、全部配置、历史封面列表、字体预设与 16 款风格目录；
2. `mcg_set_style`（管理员）：修改全局/单库风格与动静形态、恢复单库/全部默认、顺序分配风格、轮换风格，以及单库独立覆写（锁定/排序/点缀色/自定义素材目录）；
3. `mcg_generate_cover`（管理员）：触发全局/单库生成、极空间仅本地生成/重试上传、启动或清除 16 款本地风格预览、停止当前任务；
4. `mcg_manage_history`（管理员）：查看/按库筛选历史封面、一键重新应用指定历史封面到媒体库、删除指定历史封面；
5. `mcg_update_config`（管理员）：修改基础/风格外观/标题（含单库快捷改标题与自动填充模板）/字体排版（含 9 款一键预设与重置）/GIF 动图/目录与历史全部设置；
6. `mcg_maintain`（管理员）：清理封面图片缓存、清理已下载字体缓存、刷新媒体服务器与媒体库连接。

遵循官方 V3 Agent 工具规范：
- 虚拟分身自动按运行实例 ID 隔离工具名；
- 所有写操作显式声明 `require_admin = True`；
- 执行时动态从 `PluginManager().running_plugins` 解析当前插件实例，不持有旧引用。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Type

from pydantic import BaseModel, Field

from app.plugins.mediacovergenerator.style.catalog import STYLE_CATALOG, STYLE_COUNT


def _scoped_name(base_name: str, plugin_id: str) -> str:
    """为虚拟分身追加规范化后缀，避免多实例工具重名。"""
    if plugin_id == "MediaCoverGenerator":
        return base_name
    suffix = re.sub(r"[^a-z0-9_]", "_", plugin_id.lower()).strip("_")
    return f"{base_name}_{suffix}" if suffix else base_name


def _resolve_style_index(style_query: str | int | None) -> Optional[int]:
    """支持通过数字编号（1-16）、style ID（animated_5）或中文风格名（序幕/焦距/胶卷等）解析风格索引。"""
    if style_query is None:
        return None
    raw = str(style_query).strip()
    if not raw:
        return None
    if raw.isdigit():
        num = int(raw)
        return num if 1 <= num <= STYLE_COUNT else None
    match = re.search(r"(\d{1,2})$", raw)
    if match and raw.lower().startswith(("animated_", "static_", "style_")):
        num = int(match.group(1))
        return num if 1 <= num <= STYLE_COUNT else None
    for entry in STYLE_CATALOG:
        if entry.name == raw or raw in entry.name:
            return entry.index
    return None


class CoverStatusInput(BaseModel):
    """查询封面工坊状态、配置、历史与目录的参数。"""

    explanation: str = Field(..., description="说明为何查询动态封面工坊状态")
    include_styles: bool = Field(default=True, description="是否列出全部 16 款内置封面风格说明")
    include_config: bool = Field(default=False, description="是否列出完整插件配置（基础/外观/标题/字体/动图/存储）")
    include_history: bool = Field(default=False, description="是否列出最近已保存的历史封面文件名与归属媒体库")
    include_typography_presets: bool = Field(default=False, description="是否列出 9 款一键字体排版预设与可选字体")
    history_limit: int = Field(default=15, ge=1, le=50, description="列出历史封面的最大条数（仅 include_history=True 时生效）")


class CoverSetStyleInput(BaseModel):
    """切换封面风格、单库独立覆写或执行批量风格操作的参数。"""

    explanation: str = Field(..., description="说明为何调整封面风格、单库覆写或批量风格操作")
    style: Optional[str] = Field(
        default=None,
        description="风格编号（1-16）或中文名称（如 序幕、巨幕、百叶、焦距、叠影、胶卷、窥视）；留空表示不修改风格",
    )
    variant: Optional[str] = Field(
        default=None,
        description="封面形态：animated（动态 GIF）或 static（静态高清图），留空保持不变",
    )
    library_name: Optional[str] = Field(
        default=None,
        description="目标媒体库名称（如 电影、动漫）；留空表示修改全局默认风格",
    )
    reset_to_default: bool = Field(
        default=False,
        description="设为 True 且提供 library_name 时，清除该库独享风格恢复跟随默认",
    )
    locked: Optional[bool] = Field(
        default=None,
        description="单库覆写：是否锁定指定媒体库封面（锁定后定时/入库更新将跳过该库）",
    )
    sort_by: Optional[str] = Field(
        default=None,
        description="单库覆写选图排序：Random（随机）、DateCreated（最新入库）、PremiereDate（最新发行），传 default 或空串恢复跟随全局",
    )
    bg_color: Optional[str] = Field(
        default=None,
        description="单库覆写点缀色（如 #4E7B6A），传 auto 或空串恢复自动取色",
    )
    custom_dir: Optional[str] = Field(
        default=None,
        description="单库覆写自定义素材目录路径，传 none 或空串清除",
    )
    batch_action: Optional[str] = Field(
        default=None,
        description=(
            "批量风格操作（优先级高于单库参数）："
            "reset_all（全部媒体库恢复跟随默认风格）、"
            "assign_styles（按 1-16 顺序给全部启用媒体库分配不同动态风格）、"
            "assign_and_generate（顺序分配不同动态风格并立即后台生成）、"
            "rotate（按轮换范围顺延轮换一档）、"
            "rotate_and_generate（按轮换范围顺延轮换一档并立即后台生成封面）"
        ),
    )
    rotate_styles: Optional[List[str]] = Field(
        default=None,
        description=(
            "自定义风格轮换范围列表（支持风格编号 1-16、ID 或中文名，如 ['1', '3', '5'] 或 ['巨幕', '焦距', '胶卷']）；"
            "若同时提供 library_name 则仅设置该媒体库的独立轮换范围（传 [] 恢复跟随全局）；"
            "未提供 library_name 时设置全局默认轮换范围（传 [] 恢复全部 16 款）。"
            "可单独设置，也可搭配 batch_action='rotate' / 'rotate_and_generate' 一键生效"
        ),
    )
    library_rotate_styles: Optional[Dict[str, List[str]]] = Field(
        default=None,
        description=(
            "一键为多个媒体库分别设置独立轮换风格范围，键为媒体库名称、值为风格编号/中文名列表，"
            "例如 {'电影': ['1', '3', '5'], '日漫': ['2', '3', '8']}；某库传空列表 [] 表示清除该库独立轮换池恢复跟随全局。"
            "可搭配 batch_action='rotate' / 'rotate_and_generate' 一次调用完成配置、轮换与生成"
        ),
    )
    theme_pack: Optional[str] = Field(
        default=None,
        description=(
            "一键套用整库主题套装（优先级最高）：可选 导演全能混搭(director_mix)、暗夜影院(cinema_dark)、"
            "美术馆海报墙(gallery_poster)、赛博光影(cyber_motion)、二次元番剧(anime_vivid)、极简画廊(minimal_mono)"
        ),
    )
    generate: bool = Field(
        default=False,
        description="配合 theme_pack 或 rotate_styles 使用，设为 True 时套用/轮换后立即后台生成封面",
    )
    pin_titles: Optional[List[str]] = Field(
        default=None,
        description="单库选片锁图：要钉选为封面代表作的片名列表（需同时提供 library_name）",
    )
    exclude_titles: Optional[List[str]] = Field(
        default=None,
        description="单库排除剧照：禁止选入封面的片名列表（需同时提供 library_name）",
    )
    clear_pins: bool = Field(default=False, description="清空目标媒体库的全部钉选代表作")
    clear_excludes: bool = Field(default=False, description="清空目标媒体库的全部排除名单")


class CoverGenerateInput(BaseModel):
    """触发封面生成、极空间模式、风格预览或停止任务的参数。"""

    explanation: str = Field(..., description="说明为何执行生成、预览或停止操作")
    action: str = Field(
        default="generate",
        description=(
            "操作类型：generate（后台生成并上传封面）、local（仅生成本地封面文件，极空间专用）、"
            "retry（重试上传极空间封面）、preview（生成全部 16 款本地风格预览）、"
            "clear_preview（清除本地风格预览并恢复默认示例图）、stop（停止当前正在运行的任务）"
        ),
    )
    library_name: Optional[str] = Field(
        default=None,
        description="指定单个媒体库名称；留空时 generate 批量更新所有启用媒体库，local/retry 需指定极空间媒体库",
    )


class CoverHistoryInput(BaseModel):
    """管理历史封面的参数（列表、重新应用、删除）。"""

    explanation: str = Field(..., description="说明为何查看、恢复或删除历史封面")
    action: str = Field(
        default="list",
        description="操作类型：list（列出历史封面）、apply（将指定历史封面重新应用到媒体库）、delete（删除指定历史封面文件）",
    )
    filename: Optional[str] = Field(
        default=None,
        description="历史封面文件名（action 为 apply 或 delete 时必填，可先通过 list 获取）",
    )
    library_name: Optional[str] = Field(
        default=None,
        description="action=list 时用于按库筛选；action=apply 时可选指定目标媒体库（留空自动按文件名匹配）",
    )
    limit: int = Field(default=20, ge=1, le=100, description="action=list 时最多返回的条数")


class CoverUpdateConfigInput(BaseModel):
    """修改动态封面工坊全部配置项（基础/风格外观/标题/字体排版/GIF动图/存储历史）的参数。"""

    explanation: str = Field(..., description="说明为何修改插件配置")
    # 基础设置
    enabled: Optional[bool] = Field(default=None, description="是否启用动态封面工坊插件")
    ai_aesthetic: Optional[bool] = Field(
        default=None,
        description="是否开启 AI 视觉审美选图辅助（默认关闭，优先本地视觉算法；开启后仅在宿主接入视觉 AI 时生效，二次命中缓存不消耗 token）",
    )
    transfer_monitor: Optional[bool] = Field(default=None, description="入库后是否自动延迟更新对应媒体库封面")
    notify: Optional[bool] = Field(default=None, description="封面更新完成后是否发送通知")
    cron: Optional[str] = Field(default=None, description="5 段定时更新现有封面 Cron 表达式（仅按当前风格更新封面不切换风格，如 '0 3 * * *'），传空字符串清除")
    rotate_style: Optional[bool] = Field(default=None, description="是否开启定时轮换风格开关（开启后才会执行定时轮换与独立轮换配置）")
    rotate_cron: Optional[str] = Field(default=None, description="5 段定时轮换风格 Cron 表达式（如 '0 3 * * *'，开启定时轮换风格后按此计划切换至下一风格并生成封面），传空字符串清除")
    rotate_styles: Optional[List[str]] = Field(
        default=None,
        description=(
            "全库统一轮换风格有序列表（按传入顺序循环轮换，如 ['巨幕', '焦距', '胶卷'] 即 巨幕→焦距→胶卷→巨幕）；"
            "传空列表 [] 恢复全部 16 款按序轮换；传入非空列表且未显式关闭 rotate_style 时将自动开启定时轮换"
        ),
    )
    library_rotate_styles: Optional[Dict[str, List[str]]] = Field(
        default=None,
        description=(
            "按媒体库分别设置独立轮换风格范围，键为媒体库名、值为风格编号或中文名列表，"
            "如 {'电影': ['1', '3', '5'], '日漫': ['2', '3', '8']}；某库传 [] 清除该库独立轮换池。"
            "传入非空池且未显式关闭 rotate_style 时将自动开启定时轮换"
        ),
    )
    delay: Optional[int] = Field(default=None, ge=5, le=3600, description="入库更新延迟秒数（5-3600，默认 60；多次入库自动合并防抖）")
    selected_servers: Optional[List[str]] = Field(default=None, description="要处理的媒体服务器名称列表")
    include_libraries: Optional[List[str]] = Field(
        default=None,
        description="限定参与批量更新的媒体库名称或键值列表；传空列表表示全部媒体库",
    )
    sort_by: Optional[str] = Field(
        default=None,
        description="全局默认选图排序：Random（随机）、DateCreated（最新入库）、PremiereDate（最新发行）",
    )
    zspace_scheduled_local: Optional[bool] = Field(default=None, description="极空间定时任务是否仅生成本地封面")
    # 风格外观
    resolution: Optional[str] = Field(default=None, description="静态封面分辨率：1080p、720p 或 480p")
    use_primary: Optional[str] = Field(default=None, description="是否优先使用海报主图：auto、true 或 false")
    blur_size: Optional[int] = Field(default=None, ge=0, le=200, description="背景模糊半径（0-200）")
    color_ratio: Optional[float] = Field(default=None, ge=0.0, le=1.0, description="色彩融合比例（0.0-1.0）")
    bg_color_mode: Optional[str] = Field(default=None, description="点缀色模式：auto（风格默认）、image（从图片提取）或 custom（统一自定义颜色）")
    custom_bg_color: Optional[str] = Field(default=None, description="统一自定义点缀色十六进制值（如 #58DDA3）")
    # 标题设置
    title_config: Optional[str] = Field(default=None, description="完整 YAML 格式标题配置（高级用法，留空保留原值）")
    set_library_title: Optional[Dict[str, str]] = Field(
        default=None,
        description=(
            "快捷修改单个媒体库封面标题，免手写 YAML；支持键：library（必填，媒体库名）、"
            "zh_title（中文主标题）、en_title（英文副标题）、color（可选十六进制点缀色，如 #B5845C，填写即自动生效）"
        ),
    )
    fill_title_template: bool = Field(
        default=False,
        description="设为 True 时自动按当前已连接媒体库补全缺失的标题配置模板",
    )
    # 字体与排版
    typography_preset: Optional[str] = Field(
        default=None,
        description="一键套用字体排版预设：auto/跟随风格、stream/清爽、cinema/影院、poster/海报、heavy/重磅、smiley/得意、wide/细宽、brush/笔墨、ink/墨韵",
    )
    zh_font_preset: Optional[str] = Field(default=None, description="中文字体预设键值（如 auto、glowbold、serifblack、smiley 等）")
    en_font_preset: Optional[str] = Field(default=None, description="英文字体预设键值（如 auto、intersemi、dmserif、anton 等）")
    zh_font_custom: Optional[str] = Field(default=None, description="自定义中文字体路径或 URL")
    en_font_custom: Optional[str] = Field(default=None, description="自定义英文字体路径或 URL")
    title_scale: Optional[float] = Field(default=None, ge=0.5, le=2.0, description="整体标题缩放倍率（0.5-2.0）")
    zh_font_size: Optional[int] = Field(default=None, ge=0, le=400, description="中文字号（传 0 恢复风格默认）")
    en_font_size: Optional[int] = Field(default=None, ge=0, le=300, description="英文字号（传 0 恢复风格默认）")
    zh_font_offset: Optional[int] = Field(default=None, ge=-300, le=300, description="中文垂直偏移像素")
    title_spacing: Optional[int] = Field(default=None, ge=-100, le=300, description="中英文标题行距像素")
    en_line_spacing: Optional[int] = Field(default=None, ge=-100, le=200, description="英文多行行距像素")
    zh_letter_spacing: Optional[int] = Field(default=None, ge=-50, le=100, description="中文字间距像素")
    en_letter_spacing: Optional[int] = Field(default=None, ge=-50, le=100, description="英文字间距像素")
    reset_typography: bool = Field(default=False, description="设为 True 时重置全部字体预设与字号间距微调，恢复风格默认")
    # 动图与存储配额
    animation_duration: Optional[int] = Field(default=None, ge=1, le=60, description="动图总时长（秒，1-60）")
    animation_fps: Optional[int] = Field(default=None, ge=1, le=30, description="动图帧率（1-30）")
    animation_resolution: Optional[str] = Field(default=None, description="动图分辨率：320x180、400x225 或 480x270")
    animation_format: Optional[str] = Field(default=None, description="动图输出格式：gif（最大兼容）或 webp（真彩色小体积）")
    animation_reduce_colors: Optional[str] = Field(default=None, description="GIF 色彩压缩档位：off、medium 或 strong")
    animation_image_count: Optional[int] = Field(default=None, ge=3, le=12, description="动图轮播素材张数（3-12）")
    # 目录与历史
    save_recent_covers: Optional[bool] = Field(default=None, description="是否自动保存最近生成的历史封面")
    covers_history_limit_per_library: Optional[int] = Field(default=None, ge=1, le=100, description="每个媒体库最多保留的历史封面数（1-100）")
    covers_page_history_limit: Optional[int] = Field(default=None, ge=1, le=500, description="历史封面页最多展示条数（1-500）")
    max_cache_mb: Optional[int] = Field(default=None, ge=0, le=4096, description="本地封面缓存磁盘上限（MB，0 表示不限）")
    covers_input: Optional[str] = Field(default=None, description="自定义素材根目录路径（传空串恢复默认）")
    covers_output: Optional[str] = Field(default=None, description="历史封面输出目录路径（传空串恢复默认）")


class CoverMaintainInput(BaseModel):
    """执行缓存清理与媒体服务器刷新等维护操作的参数。"""

    explanation: str = Field(..., description="说明为何执行维护操作")
    action: str = Field(
        ...,
        description="维护动作：clean_images（清理生成的图片缓存）、clean_fonts（清理已下载字体缓存）、refresh_servers（重新连接媒体服务器并刷新媒体库列表）",
    )


def build_agent_tools(plugin_id: str) -> List[Type[Any]]:
    """构造绑定到指定插件实例 ID 的 MoviePilotTool 工具类列表。"""
    from app.plugins.mediacovergenerator.host_compat import get_moviepilot_tool_base

    MoviePilotTool = get_moviepilot_tool_base()

    def _get_plugin():
        from app.sdk.plugin import PluginManager

        return PluginManager().running_plugins.get(plugin_id)

    class MCGStatusTool(MoviePilotTool):
        """查询动态封面工坊当前状态、配置详情、历史封面与风格/字体目录。"""

        name: str = _scoped_name("mcg_get_status", plugin_id)
        description: str = (
            "Query MediaCoverGenerator (动态封面工坊) complete status: enabled state, default cover style and variant "
            "(animated/static), per-library custom styles/overrides (locked, sort_by, bg_color, custom_dir), recent "
            "generation outcomes, optional full plugin settings (include_config=True), saved history covers "
            "(include_history=True), typography presets (include_typography_presets=True), and the 16 built-in styles. Read-only."
        )
        args_schema: Type[BaseModel] = CoverStatusInput

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            return "正在查看动态封面工坊的状态与配置..."

        async def run(
            self,
            include_styles: bool = True,
            include_config: bool = False,
            include_history: bool = False,
            include_typography_presets: bool = False,
            history_limit: int = 15,
            **kwargs: Any,
        ) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            return plugin.agent_describe_status(
                include_styles=bool(include_styles),
                include_config=bool(include_config),
                include_history=bool(include_history),
                include_typography_presets=bool(include_typography_presets),
                history_limit=int(history_limit or 15),
            )

    class MCGSetStyleTool(MoviePilotTool):
        """修改封面风格、单库独立覆写（锁定/排序/点缀色/素材目录）或批量风格分配/重置/轮换。"""

        name: str = _scoped_name("mcg_set_style", plugin_id)
        description: str = (
            "Change cover style (1-16 or Chinese name such as 序幕/巨幕/百叶/焦距/叠影/胶卷/窥视), switch "
            "animated/static variant, reset one or all libraries to default style, assign distinct animated styles "
            "across libraries (optionally generate immediately), configure global or per-library custom rotation "
            "style pools (rotate_styles with optional library_name, or library_rotate_styles for multiple libraries "
            "at once such as {'电影': ['1','3','5'], '日漫': ['2','3','8']}) and rotate styles (optionally generate "
            "immediately via rotate_and_generate), or update per-library overrides (locked, sort_by, bg_color, "
            "custom_dir, pin_titles, exclude_titles) in MediaCoverGenerator (动态封面工坊). Requires admin permission."
        )
        args_schema: Type[BaseModel] = CoverSetStyleInput
        require_admin: bool = True

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            batch = kwargs.get("batch_action")
            if batch:
                labels = {
                    "reset_all": "正在让全部媒体库恢复跟随默认风格...",
                    "assign_styles": "正在为全部启用媒体库按顺序分配动态风格...",
                    "assign_and_generate": "正在顺序分配动态风格并启动后台生成...",
                    "rotate": "正在按轮换范围切换动态封面工坊风格...",
                    "rotate_and_generate": "正在按轮换范围切换风格并启动后台封面生成...",
                }
                return labels.get(str(batch).strip().lower(), f"正在执行批量风格操作（{batch}）...")
            if kwargs.get("library_rotate_styles") is not None:
                return "正在按媒体库设置自定义风格轮换范围..."
            if kwargs.get("rotate_styles") is not None:
                lib = kwargs.get("library_name")
                return f"正在为「{lib}」设置独立风格轮换范围..." if lib else "正在更新全局风格轮换范围..."
            lib = kwargs.get("library_name") or "全部媒体库"
            style = kwargs.get("style") or kwargs.get("variant") or "独立设置"
            return f"正在为「{lib}」调整封面风格或覆写设置（{style}）..."

        async def run(
            self,
            style: Optional[str] = None,
            variant: Optional[str] = None,
            library_name: Optional[str] = None,
            reset_to_default: bool = False,
            locked: Optional[bool] = None,
            sort_by: Optional[str] = None,
            bg_color: Optional[str] = None,
            custom_dir: Optional[str] = None,
            batch_action: Optional[str] = None,
            rotate_styles: Optional[List[str]] = None,
            library_rotate_styles: Optional[Dict[str, List[str]]] = None,
            theme_pack: Optional[str] = None,
            generate: bool = False,
            pin_titles: Optional[List[str]] = None,
            exclude_titles: Optional[List[str]] = None,
            clear_pins: bool = False,
            clear_excludes: bool = False,
            **kwargs: Any,
        ) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            style_index = _resolve_style_index(style) if style else None
            if style and style_index is None:
                available = "、".join(f"{e.index:02d} {e.name}" for e in STYLE_CATALOG)
                return f"未识别风格「{style}」。可选风格：{available}"
            safe_variant = variant.strip().lower() if isinstance(variant, str) and variant.strip() else None
            if safe_variant and safe_variant not in ("animated", "static"):
                return "variant 仅支持 animated（动态）或 static（静态）。"
            return plugin.agent_update_style(
                style_index=style_index,
                variant=safe_variant,
                library_name=library_name,
                reset_to_default=bool(reset_to_default),
                locked=locked,
                sort_by=sort_by,
                bg_color=bg_color,
                custom_dir=custom_dir,
                batch_action=batch_action,
                rotate_styles=rotate_styles,
                library_rotate_styles=library_rotate_styles,
                theme_pack=theme_pack,
                generate=bool(generate),
                pin_titles=pin_titles,
                exclude_titles=exclude_titles,
                clear_pins=bool(clear_pins),
                clear_excludes=bool(clear_excludes),
            )

    class MCGGenerateTool(MoviePilotTool):
        """启动封面生成、极空间本地生成/重试上传、16 款风格预览生成/清除或停止任务。"""

        name: str = _scoped_name("mcg_generate_cover", plugin_id)
        description: str = (
            "Trigger cover generation in background for all enabled libraries or a specific library (generate), "
            "zspace local-only generation (local) or upload retry (retry), generate (preview) or clear "
            "(clear_preview) 16-style local previews, or stop an ongoing cover task (stop) in "
            "MediaCoverGenerator (动态封面工坊). Requires admin permission."
        )
        args_schema: Type[BaseModel] = CoverGenerateInput
        require_admin: bool = True

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            action = str(kwargs.get("action") or "generate").lower()
            lib = kwargs.get("library_name")
            if action == "stop":
                return "正在发送停止封面生成信号..."
            if action == "preview":
                return f"正在为「{lib or '默认媒体库'}」启动 16 款本地风格预览..."
            if action == "clear_preview":
                return "正在清除本地风格预览并恢复示例图..."
            if action == "local":
                return f"正在为极空间媒体库「{lib or '指定库'}」仅生成本地封面..."
            if action == "retry":
                return f"正在为极空间媒体库「{lib or '指定库'}」重试上传封面..."
            return f"正在为「{lib or '全部媒体库'}」启动后台封面生成..."

        async def run(
            self,
            action: str = "generate",
            library_name: Optional[str] = None,
            **kwargs: Any,
        ) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            return plugin.agent_trigger_action(action=action, library_name=library_name)

    class MCGHistoryTool(MoviePilotTool):
        """查询历史封面、将历史封面一键重新应用到媒体库，或删除指定历史封面。"""

        name: str = _scoped_name("mcg_manage_history", plugin_id)
        description: str = (
            "List saved history covers (list), reapply/restore a saved history cover file back to its library "
            "(apply), or delete a saved history cover file (delete) in MediaCoverGenerator (动态封面工坊). "
            "Requires admin permission."
        )
        args_schema: Type[BaseModel] = CoverHistoryInput
        require_admin: bool = True

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            action = str(kwargs.get("action") or "list").lower()
            fname = kwargs.get("filename") or ""
            if action == "apply":
                return f"正在将历史封面「{fname}」重新应用到媒体库..."
            if action == "delete":
                return f"正在删除历史封面「{fname}」..."
            return "正在读取已保存的历史封面列表..."

        async def run(
            self,
            action: str = "list",
            filename: Optional[str] = None,
            library_name: Optional[str] = None,
            limit: int = 20,
            **kwargs: Any,
        ) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            return plugin.agent_manage_history(
                action=action,
                filename=filename,
                library_name=library_name,
                limit=int(limit or 20),
            )

    class MCGUpdateConfigTool(MoviePilotTool):
        """修改动态封面工坊全部设置页参数（基础/外观/标题/字体排版/动图/存储历史）。"""

        name: str = _scoped_name("mcg_update_config", plugin_id)
        description: str = (
            "Update any settings of MediaCoverGenerator (动态封面工坊) across all 6 config tabs: basic "
            "(enabled, ai_aesthetic, transfer_monitor, notify, cron, rotate_style, rotate_cron, rotate_styles, library_rotate_styles, delay, selected_servers, "
            "include_libraries, sort_by, zspace_scheduled_local), style appearance (resolution, use_primary, "
            "blur_size, color_ratio, bg_color_mode, custom_bg_color), titles (title_config, set_library_title, "
            "fill_title_template), typography (typography_preset, zh/en font presets/custom, title_scale, sizes, "
            "spacings, reset_typography), motion (animation_format, animation_duration, animation_fps, animation_resolution, "
            "animation_reduce_colors, animation_image_count), and storage/history. Unspecified fields remain "
            "unchanged. Requires admin permission."
        )
        args_schema: Type[BaseModel] = CoverUpdateConfigInput
        require_admin: bool = True

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            return "正在更新动态封面工坊配置并保存..."

        async def run(self, **kwargs: Any) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            updates = {k: v for k, v in kwargs.items() if k != "explanation" and v is not None}
            return plugin.agent_update_config(updates)

    class MCGMaintainTool(MoviePilotTool):
        """清理图片/字体缓存或刷新媒体服务器与媒体库列表。"""

        name: str = _scoped_name("mcg_maintain", plugin_id)
        description: str = (
            "Run maintenance operations for MediaCoverGenerator (动态封面工坊): clean_images (clear generated "
            "image cache), clean_fonts (clear downloaded font cache), or refresh_servers (reconnect media servers "
            "and reload libraries). Requires admin permission."
        )
        args_schema: Type[BaseModel] = CoverMaintainInput
        require_admin: bool = True

        def get_tool_message(self, **kwargs: Any) -> Optional[str]:
            action = str(kwargs.get("action") or "").lower()
            labels = {
                "clean_images": "正在清理封面图片缓存...",
                "clean_fonts": "正在清理已下载字体缓存...",
                "refresh_servers": "正在重新连接媒体服务器并刷新媒体库列表...",
            }
            return labels.get(action, "正在执行动态封面工坊维护操作...")

        async def run(self, action: str, **kwargs: Any) -> str:
            plugin = _get_plugin()
            if plugin is None:
                return "动态封面工坊插件当前未运行。"
            return plugin.agent_maintain(action=action)

    return [
        MCGStatusTool,
        MCGSetStyleTool,
        MCGGenerateTool,
        MCGHistoryTool,
        MCGUpdateConfigTool,
        MCGMaintainTool,
    ]
