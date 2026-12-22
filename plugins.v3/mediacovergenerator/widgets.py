"""
MoviePilot V3 / MoviePilot-App 三端（iOS / Android / HarmonyOS）原生桌面小组件投影。

- 严格遵守官方声明式 `PluginWidgetSnapshot` 规范：
  最大嵌套深度 ≤ 5、总节点数 ≤ 40、总载荷 ≤ 32 KiB、图片仅允许 `/api/v1/plugin/file/...`。
- 提供 small / medium / large 三尺寸差异化布局，并内置可点击 `openPlugin` 与 `pluginAction` 按钮。
- 统一仪表盘与小组件 key 为 `overview`（兼容历史 `kada`/`default` 查询），避免桌面目录出现双份重复项。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from app.plugins.mediacovergenerator.style.catalog import style_info

PRIMARY_WIDGET_KEY = "overview"


def build_widget_meta(plugin: Any) -> List[Dict[str, Any]]:
    """声明插件提供的桌面小组件目录项（与 get_dashboard_meta 键名对齐，避免重复条目）。"""
    if not plugin.get_state():
        return []
    return [
        {
            "key": PRIMARY_WIDGET_KEY,
            "name": "动态封面工坊",
            "description": "实时查看当前封面风格、媒体库数量、生成进度并一键触发更新",
            "kind": "custom",
        }
    ]


def build_widget_snapshot(plugin: Any, key: str = PRIMARY_WIDGET_KEY) -> Optional[Dict[str, Any]]:
    """构造支持 small / medium / large 三尺寸自适应布局的只读小组件快照。"""
    if key and key not in (PRIMARY_WIDGET_KEY, "default", "kada"):
        return None

    snap = plugin.get_widget_context()
    index: int = snap["style_index"]
    variant: str = snap["style_variant"]
    info = style_info(index)
    running: bool = snap["running"]
    done: int = snap["done"]
    total: int = snap["total"]
    current_lib: str = snap["current_library"]
    last_time: str = snap["last_time"]
    last_message: str = snap["last_message"]
    total_libs: int = snap["total_libs"]
    own_count: int = snap["own_count"]
    locked_count: int = snap["locked_count"]
    enabled: bool = snap["enabled"]
    recent_libs: List[Dict[str, Any]] = snap["recent_libs"]

    variant_label = "动态" if variant == "animated" else "静态"
    artwork_path = (
        f"/api/v1/plugin/file/{snap['source_slug']}/examples/style_{index}.webp"
        f"?v={snap['plugin_version']}"
    )
    status_text = (
        f"生成中 {done}/{total}" if running and total > 0
        else ("正在生成…" if running else (f"上次 {last_time}" if last_time else ("已就绪" if enabled else "未启用")))
    )
    status_tone = "accent" if running else ("success" if enabled else "warning")
    progress_ratio = round(min(1.0, max(0.05, done / max(1, total))) if total > 0 else 0.15, 3)

    # ---- Small (2x2) 紧凑布局 ----
    small_children: List[Dict[str, Any]] = [
        {
            "type": "image",
            "url": artwork_path,
            "width": 120,
            "height": 68,
            "radius": 10,
        },
        {
            "type": "text",
            "text": f"{index:02d} {info.name} · {variant_label}",
            "size": "sm",
            "weight": "bold",
            "maxLines": 1,
        },
        {
            "type": "badge",
            "text": status_text,
            "tone": status_tone,
        },
    ]
    if running:
        small_children.append({
            "type": "progress",
            "label": current_lib or "生成中",
            "text": f"{done}/{total}" if total > 0 else "…",
            "value": progress_ratio,
            "tone": "accent",
        })

    # ---- Medium (4x2) 标准布局 ----
    medium_children: List[Dict[str, Any]] = [
        {
            "type": "row",
            "gap": 8,
            "align": "center",
            "children": [
                {
                    "type": "image",
                    "url": artwork_path,
                    "width": 96,
                    "height": 54,
                    "radius": 8,
                },
                {
                    "type": "column",
                    "gap": 3,
                    "flex": 1,
                    "children": [
                        {
                            "type": "text",
                            "text": f"{index:02d} {info.name} · {variant_label}",
                            "size": "md",
                            "weight": "bold",
                            "maxLines": 1,
                        },
                        {
                            "type": "text",
                            "text": (
                                f"{total_libs} 个媒体库"
                                + (f" · {own_count} 独享" if own_count else "")
                                + (f" · {locked_count} 锁定" if locked_count else "")
                            ),
                            "size": "sm",
                            "tone": "secondary",
                            "maxLines": 1,
                        },
                        {
                            "type": "badge",
                            "text": status_text,
                            "tone": status_tone,
                        },
                    ],
                },
            ],
        },
    ]
    if running:
        medium_children.append({
            "type": "progress",
            "label": f"正在处理：{current_lib}" if current_lib else "正在生成封面…",
            "text": f"{done}/{total}" if total > 0 else "进行中",
            "value": progress_ratio,
            "tone": "accent",
        })
    elif last_message:
        medium_children.append({
            "type": "text",
            "text": last_message,
            "size": "xs",
            "tone": "secondary",
            "maxLines": 1,
        })

    action_row = {
        "type": "row",
        "gap": 6,
        "justify": "spaceBetween",
        "align": "center",
        "children": [
            {
                "type": "button",
                "label": "打开工坊",
                "tone": "secondary",
                "action": {"type": "openPlugin", "surface": "data"},
            },
            {
                "type": "button",
                "label": "换风格",
                "tone": "secondary",
                "action": {"type": "pluginAction", "actionId": "rotate"},
            },
            {
                "type": "button",
                "label": "停止" if running else "生成",
                "tone": "danger" if running else "accent",
                "action": {
                    "type": "pluginAction",
                    "actionId": "stop" if running else "generate",
                },
            },
        ],
    }
    medium_children.append(action_row)

    def _kpi_block(label: str, value: str, tone: str) -> Dict[str, Any]:
        """使用 MP V3.3+ 白名单节点（column + text）绘制单格 KPI，避免非白名单节点被宿主清洗丢弃。"""
        return {
            "type": "column",
            "gap": 2,
            "flex": 1,
            "children": [
                {"type": "text", "text": value, "size": "md", "weight": "bold", "tone": tone, "tabularNums": True, "maxLines": 1},
                {"type": "text", "text": label, "size": "xs", "tone": "secondary", "maxLines": 1},
            ],
        }

    # ---- Large (4x4) 详情布局 ----
    large_children: List[Dict[str, Any]] = [
        medium_children[0],
        {
            "type": "row",
            "gap": 8,
            "justify": "spaceBetween",
            "align": "center",
            "children": [
                _kpi_block("媒体库", str(total_libs), "default"),
                _kpi_block("独享风格", str(own_count), "accent"),
                _kpi_block("锁定保护", str(locked_count), "secondary"),
            ],
        },
    ]
    if running:
        large_children.append(medium_children[1])
    elif last_message:
        large_children.append({
            "type": "text",
            "text": last_message,
            "size": "xs",
            "tone": "secondary",
            "maxLines": 2,
        })
    if recent_libs:
        large_children.append({"type": "divider"})
        for item in recent_libs[:3]:
            large_children.append({
                "type": "row",
                "justify": "spaceBetween",
                "align": "center",
                "gap": 6,
                "children": [
                    {
                        "type": "text",
                        "text": str(item.get("name") or "")[:24],
                        "size": "sm",
                        "weight": "medium",
                        "maxLines": 1,
                    },
                    {
                        "type": "badge",
                        "text": str(item.get("badge") or "待命")[:20],
                        "tone": str(item.get("tone") or "secondary"),
                    },
                ],
            })
    large_children.append(action_row)

    items_list = [
        {
            "id": f"lib-{idx}",
            "title": str(item.get("name") or ""),
            "subtitle": str(item.get("style") or ""),
            "trailing": str(item.get("badge") or ""),
        }
        for idx, item in enumerate(recent_libs[:5])
    ] or [{"id": "summary", "title": last_message or status_text, "trailing": last_time or ""}]

    return {
        "kind": "custom",
        "title": "动态封面工坊",
        "subtitle": f"{index:02d} {info.name} · {variant_label}",
        "accentHex": "#2FA97C",
        "artworkPath": artwork_path,
        "updatedAt": int(time.time()),
        "metrics": [
            {
                "id": "style",
                "label": "当前风格",
                "value": f"{index:02d} {info.name}",
                "subValue": variant_label,
                "tone": "accent",
            },
            {
                "id": "libs",
                "label": "媒体库",
                "value": str(total_libs),
                "subValue": f"{own_count} 独享" if own_count else "统一风格",
                "tone": "default",
            },
            {
                "id": "state",
                "label": "运行状态",
                "value": "生成中" if running else ("已启用" if enabled else "未启用"),
                "subValue": last_time or "尚未运行",
                "tone": "success" if enabled else "warning",
            },
        ],
        "items": items_list,
        "layout": {"type": "column", "gap": 6, "children": medium_children},
        "layouts": {
            "small": {"type": "column", "gap": 4, "children": small_children},
            "medium": {"type": "column", "gap": 6, "children": medium_children},
            "large": {"type": "column", "gap": 6, "children": large_children},
        },
    }


def build_native_dashboard_elements(plugin: Any) -> List[Dict[str, Any]]:
    """
    为 MoviePilot-App 原生仪表盘与非联邦容器提供 Vuetify JSON 降级展示元素（严格遵循官方 plugin-ui-schema）。

    Web 端 `render_mode="vue"` 仍优先加载联邦 `./Dashboard` 组件不受影响；
    App 原生仪表盘不启动 WebView 时直接消费本 `elements`，告别空白卡片。
    """
    snap = plugin.get_widget_context()
    index: int = snap["style_index"]
    variant: str = snap["style_variant"]
    info = style_info(index)
    running: bool = snap["running"]
    done: int = snap["done"]
    total: int = snap["total"]
    current_lib: str = snap["current_library"]
    last_time: str = snap["last_time"]
    last_message: str = snap["last_message"]
    total_libs: int = snap["total_libs"]
    own_count: int = snap["own_count"]
    locked_count: int = snap["locked_count"]
    enabled: bool = snap["enabled"]
    recent_libs: List[Dict[str, Any]] = snap["recent_libs"]

    variant_label = "动态" if variant == "animated" else "静态"
    status_color = "primary" if running else ("success" if enabled else "warning")
    status_label = (
        f"生成中 {done}/{total}" if running and total > 0
        else ("正在生成…" if running else ("运行就绪" if enabled else "未启用"))
    )

    rows: List[Dict[str, Any]] = [
        {
            "component": "div",
            "props": {"class": "d-flex align-center justify-space-between flex-wrap ga-2 mb-3"},
            "content": [
                {
                    "component": "VChip",
                    "props": {"color": "primary", "variant": "tonal", "size": "small", "label": True},
                    "text": f"{index:02d} {info.name} · {variant_label}",
                },
                {
                    "component": "VChip",
                    "props": {"color": status_color, "variant": "tonal", "size": "small"},
                    "text": status_label,
                },
            ],
        },
    ]

    if running:
        pct = int(round(min(100, max(5, done * 100 / max(1, total))))) if total > 0 else 25
        rows.append({
            "component": "div",
            "props": {"class": "mb-3"},
            "content": [
                {
                    "component": "div",
                    "props": {"class": "text-caption text-medium-emphasis mb-1"},
                    "text": f"正在处理：{current_lib}" if current_lib else "正在后台生成封面…",
                },
                {
                    "component": "VProgressLinear",
                    "props": {
                        "modelValue": pct,
                        "color": "primary",
                        "height": 6,
                        "rounded": True,
                        "indeterminate": total <= 0,
                    },
                },
            ],
        })

    def _kpi_col(title: str, value: str, color_cls: str = "") -> Dict[str, Any]:
        return {
            "component": "VCol",
            "props": {"cols": 4},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "rounded": "lg"},
                    "content": [
                        {
                            "component": "VCardText",
                            "props": {"class": "pa-2 text-center"},
                            "content": [
                                {
                                    "component": "div",
                                    "props": {"class": f"text-h6 font-weight-bold {color_cls}".strip()},
                                    "text": value,
                                },
                                {
                                    "component": "div",
                                    "props": {"class": "text-caption text-medium-emphasis"},
                                    "text": title,
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    rows.append({
        "component": "VRow",
        "props": {"dense": True, "class": "mb-2"},
        "content": [
            _kpi_col("媒体库", str(total_libs)),
            _kpi_col("独享风格", str(own_count), "text-primary"),
            _kpi_col("锁定保护", str(locked_count), "text-warning" if locked_count else ""),
        ],
    })

    if recent_libs:
        list_items = []
        tone_to_color = {"success": "success", "warning": "warning", "danger": "error", "accent": "primary"}
        for item in recent_libs[:4]:
            badge = str(item.get("badge") or "待命")
            sub = str(item.get("style") or "")
            list_items.append({
                "component": "VListItem",
                "props": {
                    "title": str(item.get("name") or ""),
                    "subtitle": sub or None,
                    "density": "compact",
                },
                "content": [
                    {
                        "component": "VChip",
                        "props": {
                            "size": "x-small",
                            "variant": "tonal",
                            "color": tone_to_color.get(str(item.get("tone") or ""), "secondary"),
                        },
                        "text": badge,
                    }
                ],
            })
        rows.append({
            "component": "VList",
            "props": {"density": "compact", "lines": "one", "class": "pa-0 bg-transparent"},
            "content": list_items,
        })

    if last_message or last_time:
        footer_text = f"{last_time} · {last_message}" if (last_time and last_message) else (last_message or f"上次运行：{last_time}")
        rows.append({
            "component": "div",
            "props": {"class": "text-caption text-medium-emphasis mt-2 text-truncate"},
            "text": footer_text,
        })

    return rows
