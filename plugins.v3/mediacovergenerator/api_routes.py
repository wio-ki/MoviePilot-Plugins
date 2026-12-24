"""
动态封面工坊 V3 OpenAPI 路由装配表与强类型 HTTP 端点处理器。

安全与契约边界：
- 所有写操作 POST 端点使用强类型 Pydantic 请求体（兼顾 query 过渡兼容）并挂载 `verify_plugin_admin_access` 管理员权限校验；
- 所有只读状态与配置元数据 GET 端点保持登录态 `auth="bear"`，普通用户可安全只读浏览；
- 被动图片资源与 SSE 实时事件流挂载 `verify_plugin_resource_access`（Cookie / Bearer），URL 中不含任何认证 token。
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import Depends
from fastapi.responses import FileResponse, Response, StreamingResponse

from app import schemas
from app.plugins.mediacovergenerator.models import (
    ActionResultData,
    AgentPetStateData,
    BrowseFsData,
    FormLibrariesData,
    FormMetaData,
    LibraryItemsData,
    LivePreviewResultData,
    PresetExportData,
    StateData,
    TaskStateData,
    UploadResultData,
)
from app.plugins.mediacovergenerator.security import (
    verify_plugin_admin_access,
    verify_plugin_resource_access,
)


def build_api_routes(plugin: Any) -> List[Dict[str, Any]]:
    """声明动态封面工坊的全部 V3 OpenAPI 端点。"""
    admin_dep = [Depends(verify_plugin_admin_access)]

    admin_post_actions = [
        ("/clean_images", plugin.api_clean_images, "立即清理封面图片缓存"),
        ("/clean_fonts", plugin.api_clean_fonts, "立即清理字体缓存"),
        ("/delete_saved_cover", plugin.api_delete_saved_cover, "删除一张已保存封面"),
        ("/apply_saved_cover", plugin.api_apply_saved_cover, "将指定历史封面重新应用到媒体库"),
        ("/generate_now", plugin.api_generate_now, "在后台生成媒体库封面"),
        ("/stop_task", plugin.api_stop_task, "停止正在运行的生成任务"),
        ("/set_cover_style", plugin.api_set_cover_style, "保存默认封面风格"),
        ("/select_style", plugin.api_select_style, "按序号选择全局或单库封面风格"),
        ("/set_style_variant", plugin.api_set_style_variant, "切换静态或动态形态"),
        ("/clear_library_style", plugin.api_clear_library_style, "让媒体库恢复跟随默认风格"),
        ("/reset_library_styles", plugin.api_reset_library_styles, "让全部媒体库恢复跟随默认风格"),
        ("/assign_styles", plugin.api_assign_styles, "按顺序分配媒体库动态风格"),
        ("/rotate_styles", plugin.api_rotate_styles, "将风格顺延轮换一档"),
        ("/library_override", plugin.api_set_library_override, "更新单个媒体库的独立配置（排序/点缀色/锁定/素材目录）"),
        ("/generate_preview", plugin.api_generate_preview, "用媒体库的真实图片生成风格预览"),
        ("/clear_preview", plugin.api_clear_preview, "删除本地预览，恢复示例图"),
        ("/import_preset", plugin.api_import_preset, "导入风格与排版方案包"),
        ("/apply_theme_pack", plugin.api_apply_theme_pack, "一键应用内置整库主题套装"),
        ("/quick_setup", plugin.api_quick_setup, "新用户 30 秒极简引导一键配置并出图"),
    ]

    routes: List[Dict[str, Any]] = [
        {
            "path": path,
            "endpoint": endpoint,
            "methods": ["POST"],
            "auth": "bear",
            "dependencies": admin_dep,
            "response_model": schemas.Response[ActionResultData],
            "summary": summary,
        }
        for path, endpoint, summary in admin_post_actions
    ]

    routes.extend([
        {
            "path": "/live_preview",
            "endpoint": plugin.api_live_preview,
            "methods": ["POST"],
            "auth": "bear",
            "response_model": schemas.Response[LivePreviewResultData],
            "summary": "单帧实时 WYSIWYG 排版与外观预览",
        },
        {
            "path": "/export_preset",
            "endpoint": plugin.api_export_preset,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[PresetExportData],
            "summary": "导出当前风格与排版方案包",
        },
        {
            "path": "/state",
            "endpoint": plugin.api_state,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[StateData],
            "response_model_exclude_unset": True,
            "summary": "获取封面工坊详情页状态",
        },
        {
            "path": "/task_state",
            "endpoint": plugin.api_task_state,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[TaskStateData],
            "summary": "轮询封面生成实时进度",
        },
        {
            "path": "/agent_pet_state",
            "endpoint": plugin.api_agent_pet_state,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[AgentPetStateData],
            "summary": "获取助手咔嗒的封面任务状态",
        },
        {
            "path": "/form_meta",
            "endpoint": plugin.api_form_meta,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[FormMetaData],
            "response_model_exclude_unset": True,
            "summary": "获取封面工坊配置页元数据",
        },
        {
            "path": "/form_libraries",
            "endpoint": plugin.api_form_libraries,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[FormLibrariesData],
            "summary": "获取媒体库选项及标题模板",
        },
        {
            "path": "/upload_material",
            "endpoint": plugin.api_upload_material,
            "methods": ["POST"],
            "auth": "bear",
            "dependencies": admin_dep,
            "response_model": schemas.Response[UploadResultData],
            "summary": "上传媒体库自定义素材图片",
        },
        {
            "path": "/upload_font",
            "endpoint": plugin.api_upload_font,
            "methods": ["POST"],
            "auth": "bear",
            "dependencies": admin_dep,
            "response_model": schemas.Response[UploadResultData],
            "summary": "上传自定义字体文件",
        },
        {
            "path": "/browse_fs",
            "endpoint": plugin.api_browse_fs,
            "methods": ["GET"],
            "auth": "bear",
            "dependencies": admin_dep,
            "response_model": schemas.Response[BrowseFsData],
            "summary": "跨端浏览服务器字体与素材目录",
        },
        {
            "path": "/cover_file",
            "endpoint": plugin.api_saved_cover_image,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": None,
            "response_class": FileResponse,
            "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "下载已保存封面原图",
        },
        {
            "path": "/saved_cover_image",
            "endpoint": plugin.api_saved_cover_image,
            "methods": ["GET"],
            "auth": "apikey",
            "response_model": None,
            "response_class": FileResponse,
            "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "按 API Key 获取已保存封面图片",
        },
        {
            "path": "/events",
            "endpoint": plugin.api_events,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": StreamingResponse,
            "responses": {200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
            "summary": "实时推送任务进度与工坊状态变更（SSE）",
        },
        {
            "path": "/example",
            "endpoint": plugin.api_example,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": FileResponse,
            "responses": {200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "获取风格示例图",
        },
        {
            "path": "/thumb",
            "endpoint": plugin.api_thumb,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": Response,
            "responses": {200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "获取历史封面缩略图",
        },
        {
            "path": "/cover_raw",
            "endpoint": plugin.api_cover_raw,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": FileResponse,
            "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "获取历史封面原图预览",
        },
        {
            "path": "/local_preview",
            "endpoint": plugin.api_local_preview,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": FileResponse,
            "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "获取本地生成的风格预览",
        },
        {
            "path": "/library_items",
            "endpoint": plugin.api_library_items,
            "methods": ["GET"],
            "auth": "bear",
            "response_model": schemas.Response[LibraryItemsData],
            "summary": "检索媒体库影视条目供选片锁图与排除",
        },
        {
            "path": "/item_thumb",
            "endpoint": plugin.api_item_thumb,
            "methods": ["GET"],
            "allow_anonymous": True,
            "dependencies": [Depends(verify_plugin_resource_access)],
            "response_model": None,
            "response_class": Response,
            "responses": {200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}},
            "summary": "获取媒体库单条影视缩略图",
        },
    ])
    return routes
