"""回归测试：验证 homevideos/photos/musicvideos/mixed 支持、失败原因细分与逐库失败日志（#16）。"""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from PIL import Image


def _make_jpeg_bytes(width: int, height: int, color=(120, 165, 210)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    # 制造细节纹理避免被评估为纯色低对比度
    pixels = img.load()
    for y in range(0, height, 4):
        for x in range(0, width, 4):
            delta = ((x * 7 + y * 13) % 90) - 45
            pixels[x, y] = (
                max(0, min(255, color[0] + delta)),
                max(0, min(255, color[1] + delta)),
                max(0, min(255, color[2] - delta)),
            )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _install_fake_host_modules():
    app_mod = types.ModuleType("app")
    app_mod.__path__ = []
    chain_mod = types.ModuleType("app.chain")
    chain_mod.__path__ = []
    chain_ms_mod = types.ModuleType("app.chain.mediaserver")
    chain_ms_mod.MediaServerChain = lambda: SimpleNamespace()
    schemas_mod = types.ModuleType("app.schemas")
    schemas_types_mod = types.ModuleType("app.schemas.types")

    class _Response:
        def __init__(self, success=True, message="", data=None):
            self.success = success
            self.message = message
            self.data = data

        def __class_getitem__(cls, item):
            return cls

    schemas_mod.Response = _Response
    schemas_types_mod.EventType = SimpleNamespace(
        PluginAction="plugin.action",
        TransferComplete="transfer.complete",
        WebhookMessage="webhook.message",
    )
    schemas_types_mod.NotificationType = SimpleNamespace(Plugin="plugin")

    sdk_mod = types.ModuleType("app.sdk")
    sdk_mod.__path__ = []
    sdk_config_mod = types.ModuleType("app.sdk.config")
    sdk_config_mod.settings = SimpleNamespace(PROXY=None, PROXY_HOST="", GITHUB_PROXY="")
    sdk_scheduler_mod = types.ModuleType("app.sdk.scheduler")
    sdk_scheduler_mod.add_plugin_once_job = lambda *a, **kw: True
    sdk_scheduler_mod.remove_plugin_once_job = lambda *a, **kw: None
    sdk_mod.scheduler = sdk_scheduler_mod
    sdk_mod.config = sdk_config_mod

    sdk_events_mod = types.ModuleType("app.sdk.events")
    sdk_events_mod.Event = type("_Event", (), {})
    sdk_events_mod.eventmanager = SimpleNamespace(register=lambda *a, **kw: (lambda fn: fn))

    logged = {"info": [], "warning": [], "error": [], "debug": []}
    sdk_logging_mod = types.ModuleType("app.sdk.logging")

    class _Logger:
        def info(self, msg, *args, **kwargs):
            logged["info"].append(str(msg))

        def warning(self, msg, *args, **kwargs):
            logged["warning"].append(str(msg))

        def error(self, msg, *args, **kwargs):
            logged["error"].append(str(msg))

        def debug(self, msg, *args, **kwargs):
            logged["debug"].append(str(msg))

    sdk_logging_mod.logger = _Logger()

    sdk_media_mod = types.ModuleType("app.sdk.media")
    sdk_media_mod.MediaInfo = object

    sdk_network_mod = types.ModuleType("app.sdk.network")
    sdk_network_mod.RequestUtils = object
    sdk_network_mod.UrlUtils = SimpleNamespace(adapt_github_url=lambda u: u)

    sdk_security_mod = types.ModuleType("app.sdk.security")
    sdk_security_mod.api_key_header = lambda: None
    sdk_security_mod.api_key_query = lambda: None
    sdk_security_mod.oauth2_scheme_manual_error = lambda: None
    sdk_security_mod.resource_token_cookie = lambda: None
    sdk_security_mod.verify_resource_token = lambda *a, **kw: True
    sdk_security_mod.verify_token = lambda *a, **kw: SimpleNamespace(is_superuser=True)

    sdk_plugin_mod = types.ModuleType("app.sdk.plugin")

    class _PluginBase:
        def __init__(self):
            self._data_store = {}
            self._saved_config = {}
            self._tmp_dir = None

        def get_data_path(self):
            return self._tmp_dir

        def get_data(self, key):
            return self._data_store.get(key)

        def save_data(self, key, value):
            self._data_store[key] = value

        def get_config(self, _pid=None):
            return dict(self._saved_config)

        def update_config(self, cfg):
            self._saved_config = dict(cfg)

        def post_message(self, *args, **kwargs):
            pass

    sdk_plugin_mod._PluginBase = _PluginBase

    sdk_services_mod = types.ModuleType("app.sdk.services")

    class _MediaServerHelper:
        def get_services(self, name_filters=None):
            return {}

        def get_configs(self, include_disabled=False):
            return {}

    sdk_services_mod.MediaServerHelper = _MediaServerHelper

    plugins_pkg = types.ModuleType("app.plugins")
    plugins_pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "plugins.v3")]
    plugin_root = Path(__file__).resolve().parents[1] / "plugins.v3" / "mediacovergenerator"

    modules = {
        "app": app_mod,
        "app.chain": chain_mod,
        "app.chain.mediaserver": chain_ms_mod,
        "app.schemas": schemas_mod,
        "app.schemas.types": schemas_types_mod,
        "app.sdk": sdk_mod,
        "app.sdk.config": sdk_config_mod,
        "app.sdk.scheduler": sdk_scheduler_mod,
        "app.sdk.events": sdk_events_mod,
        "app.sdk.logging": sdk_logging_mod,
        "app.sdk.media": sdk_media_mod,
        "app.sdk.network": sdk_network_mod,
        "app.sdk.security": sdk_security_mod,
        "app.sdk.plugin": sdk_plugin_mod,
        "app.sdk.services": sdk_services_mod,
        "app.plugins": plugins_pkg,
    }
    if "apscheduler" not in sys.modules and importlib.util.find_spec("apscheduler") is None:
        aps_mod = types.ModuleType("apscheduler")
        aps_triggers = types.ModuleType("apscheduler.triggers")
        aps_cron = types.ModuleType("apscheduler.triggers.cron")
        aps_cron.CronTrigger = SimpleNamespace(from_crontab=lambda expr: expr)
        modules.update({
            "apscheduler": aps_mod,
            "apscheduler.triggers": aps_triggers,
            "apscheduler.triggers.cron": aps_cron,
        })
    if "fastapi" not in sys.modules and importlib.util.find_spec("fastapi") is None:
        fa_mod = types.ModuleType("fastapi")
        fa_mod.Body = lambda default=None: default
        fa_mod.Depends = lambda fn=None: fn
        fa_mod.File = lambda default=None: default
        fa_mod.Form = lambda default=None: default
        fa_mod.Header = lambda default=None: default
        fa_mod.HTTPException = Exception
        fa_mod.Query = lambda default=None: default
        fa_mod.Request = object
        fa_mod.Response = object
        fa_mod.Security = lambda fn=None: fn
        fa_mod.UploadFile = object
        fa_resp = types.ModuleType("fastapi.responses")
        fa_resp.FileResponse = object
        fa_resp.RedirectResponse = object
        fa_resp.Response = object
        fa_resp.StreamingResponse = object
        modules.update({"fastapi": fa_mod, "fastapi.responses": fa_resp})
    saved_modules = {k: sys.modules.get(k) for k in list(modules) + [
        k for k in list(sys.modules) if k.startswith("app.plugins.mediacovergenerator")
    ]}
    for k in list(sys.modules):
        if k.startswith("app.plugins.mediacovergenerator"):
            del sys.modules[k]
    sys.modules.update(modules)

    spec = importlib.util.spec_from_file_location(
        "app.plugins.mediacovergenerator",
        plugin_root / "__init__.py",
        submodule_search_locations=[str(plugin_root)],
    )
    pkg_mod = importlib.util.module_from_spec(spec)
    sys.modules["app.plugins.mediacovergenerator"] = pkg_mod
    spec.loader.exec_module(pkg_mod)

    def cleanup():
        for k in list(sys.modules):
            if k.startswith("app.plugins.mediacovergenerator") or k in modules:
                del sys.modules[k]
        for k, v in saved_modules.items():
            if v is not None:
                sys.modules[k] = v

    return pkg_mod, logged, cleanup


class _FakeHTTPResp:
    def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.headers = headers or {"Content-Type": "image/jpeg"}

    def json(self):
        return self._json_data


def test_resolve_library_item_types_and_image_sets():
    _pkg, _logged, cleanup = _install_fake_host_modules()
    try:
        from app.plugins.mediacovergenerator.services.media_source import (
            image_sets,
            resolve_library_item_types,
        )

        assert resolve_library_item_types("homevideos") == "Video,Photo"
        assert resolve_library_item_types("homevideos", sort_by="DateCreated") == "Video,Photo"
        assert resolve_library_item_types("homevideos", for_search=True) == "Video,Photo"
        assert resolve_library_item_types("photos") == "Photo,Video"
        assert resolve_library_item_types("musicvideos") == "MusicVideo,Video"
        assert resolve_library_item_types("music") == "MusicAlbum,Audio"
        assert resolve_library_item_types("movies") == "Movie,Series"
        assert resolve_library_item_types("tvshows", sort_by="DateCreated") == "Movie,Episode"
        assert resolve_library_item_types("", for_search=True) == "Movie,Series,Video,Photo"

        # 横版家庭视频应归入 wide，而非 tall
        wide_video = {
            "Id": "v1",
            "Type": "Video",
            "PrimaryImageAspectRatio": 1.777,
            "ImageTags": {"Primary": "tag-v1"},
        }
        tall, wide = image_sets(wide_video)
        assert tall == []
        assert wide == [("v1", "Primary", "tag-v1")]

        # 竖版手机照片应归入 tall
        portrait_photo = {
            "Id": "p1",
            "Type": "Photo",
            "Width": 1500,
            "Height": 2000,
            "ImageTags": {"Primary": "tag-p1"},
        }
        tall, wide = image_sets(portrait_photo)
        assert tall == [("p1", "Primary", "tag-p1")]
        assert wide == []

        # 横版照片应归入 wide
        landscape_photo = {
            "Id": "p2",
            "Type": "Photo",
            "Width": 2000,
            "Height": 1333,
            "ImageTags": {"Primary": "tag-p2"},
        }
        tall, wide = image_sets(landscape_photo)
        assert tall == []
        assert wide == [("p2", "Primary", "tag-p2")]
    finally:
        cleanup()


def test_homevideos_fetch_and_empty_diagnostics():
    pkg, logged, cleanup = _install_fake_host_modules()
    try:
        from app.plugins.mediacovergenerator.services.media_source import search_library_items

        landscape_jpg = _make_jpeg_bytes(480, 270, (110, 170, 220))
        portrait_jpg = _make_jpeg_bytes(320, 480, (210, 145, 110))
        requested_urls = []

        class _FakeEmbyInstance:
            def is_inactive(self):
                return False

            def get_data(self, url=""):
                requested_urls.append(url)
                parsed = urlparse(url.replace("[HOST]", "http://emby/"))
                qs = parse_qs(parsed.query)
                path = parsed.path

                if "/Images/Primary" in path:
                    if "/Items/p1/" in path:
                        return _FakeHTTPResp(200, content=portrait_jpg)
                    return _FakeHTTPResp(200, content=landscape_jpg)
                if path.endswith("/Images"):
                    if "/Items/p1/" in path:
                        return _FakeHTTPResp(200, json_data=[{"ImageType": "Primary", "ImageIndex": 0, "Width": 1500, "Height": 2000}])
                    return _FakeHTTPResp(200, json_data=[{"ImageType": "Primary", "ImageIndex": 0, "Width": 1920, "Height": 1080}])
                if path.endswith("/Items/"):
                    parent = (qs.get("ParentId") or [""])[0]
                    inc = (qs.get("IncludeItemTypes") or [""])[0]
                    is_folder = (qs.get("IsFolder") or [""])[0]
                    if parent == "lib_home":
                        if "Video" in inc or "Photo" in inc:
                            return _FakeHTTPResp(
                                200,
                                json_data={
                                    "Items": [
                                        {
                                            "Id": "v1",
                                            "Name": "家庭旅行.mp4",
                                            "Type": "Video",
                                            "PrimaryImageAspectRatio": 1.777,
                                            "ImageTags": {"Primary": "tv1"},
                                        },
                                        {
                                            "Id": "p1",
                                            "Name": "海边合影.jpg",
                                            "Type": "Photo",
                                            "Width": 1500,
                                            "Height": 2000,
                                            "ImageTags": {"Primary": "tp1"},
                                        },
                                    ]
                                },
                            )
                        return _FakeHTTPResp(200, json_data={"Items": []})
                    if parent == "lib_no_images":
                        if "Video" in inc:
                            return _FakeHTTPResp(
                                200,
                                json_data={"Items": [{"Id": "v_noimg", "Name": "无图视频.mp4", "Type": "Video", "ImageTags": {}}]},
                            )
                        return _FakeHTTPResp(200, json_data={"Items": []})
                    if parent == "lib_empty":
                        return _FakeHTTPResp(200, json_data={"Items": []})
                    if parent == "lib_unknown_type":
                        if is_folder == "false" and not inc:
                            return _FakeHTTPResp(
                                200,
                                json_data={"Items": [{"Id": "t1", "Name": "预告", "Type": "Trailer", "ImageTags": {"Primary": "tt"}}]},
                            )
                        return _FakeHTTPResp(200, json_data={"Items": []})
                    if parent == "lib_mixed_video":
                        if "Video" in inc:
                            return _FakeHTTPResp(
                                200,
                                json_data={
                                    "Items": [
                                        {
                                            "Id": "mv1",
                                            "Name": "随手拍.mp4",
                                            "Type": "Video",
                                            "PrimaryImageAspectRatio": 1.777,
                                            "ImageTags": {"Primary": "tmv1"},
                                        }
                                    ]
                                },
                            )
                        return _FakeHTTPResp(200, json_data={"Items": []})
                    if parent == "lib_err":
                        return _FakeHTTPResp(500, json_data={})
                return _FakeHTTPResp(200, json_data={"Items": []})

        fake_service = SimpleNamespace(name="EmbyTest", type="emby", instance=_FakeEmbyInstance())

        plugin = pkg.MediaCoverGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            plugin._tmp_dir = Path(tmp)
            plugin.init_plugin({"enabled": True, "selected_servers": ["EmbyTest"], "cover_style": "static_2"})
            plugin._servers = {"EmbyTest": fake_service}

            # 1) search_library_items 支持 homevideos
            searched = search_library_items(
                fake_service, {"Id": "lib_home", "Name": "家庭视频", "CollectionType": "homevideos"}
            )
            assert [item["id"] for item in searched] == ["v1", "p1"]

            # 2) _generate_from_server 为 homevideos 查询 Video,Photo 并成功进入生成
            captured = {}

            def fake_finish(selector, service, library, title, items, bg_color, force_bg):
                captured["items"] = items
                return "FAKE_BASE64_COVER"

            plugin._orchestrator._finish_grid_image = fake_finish
            res = plugin._orchestrator._generate_from_server(
                fake_service,
                {"Id": "lib_home", "Name": "家庭视频", "CollectionType": "homevideos"},
                ("家庭视频", "HOME VIDEOS"),
            )
            assert res == "FAKE_BASE64_COVER"
            assert {item["Id"] for item in captured["items"]} == {"v1", "p1"}
            assert any("IncludeItemTypes=Video,Photo" in u for u in requested_urls)

            # 3) 混合内容库（CollectionType=""）在无 Movie/Series 时自动回退拉取 Video/Photo
            captured.clear()
            res_mixed = plugin._orchestrator._generate_from_server(
                fake_service,
                {"Id": "lib_mixed_video", "Name": "混合资料", "CollectionType": ""},
                ("混合资料", "MIXED"),
            )
            assert res_mixed == "FAKE_BASE64_COVER"
            assert [item["Id"] for item in captured["items"]] == ["mv1"]

            # 4) 明确不支持的库类型（books）给出类型不支持提示
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_books", "Name": "电子书", "CollectionType": "books"},
                    ("电子书", "BOOKS"),
                )
                is False
            )
            assert "暂不支持媒体库类型" in plugin._failure_reason
            assert "books" in plugin._failure_reason

            # 5) 未知类型库通过 probe 区分“类型不支持”与“库为空”
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_unknown_type", "Name": "预告片库", "CollectionType": "trailers"},
                    ("预告片库", "TRAILERS"),
                )
                is False
            )
            assert "暂不支持" in plugin._failure_reason
            assert "Trailer" in plugin._failure_reason

            # 6) 真正空库给出“媒体库为空”提示
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_empty", "Name": "空家庭视频", "CollectionType": "homevideos"},
                    ("空家庭视频", "HOME VIDEOS"),
                )
                is False
            )
            assert "媒体库为空" in plugin._failure_reason

            # 7) 空合集库给出专属提示
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_empty", "Name": "合集", "CollectionType": "boxsets"},
                    ("合集", "COLLECTIONS"),
                )
                is False
            )
            assert "合集库里暂无可用的合集条目" in plugin._failure_reason

            # 8) 有条目但全部缺少图片
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_no_images", "Name": "无图视频", "CollectionType": "homevideos"},
                    ("无图视频", "HOME VIDEOS"),
                )
                is False
            )
            assert "没有可用的海报、背景图或缩略图" in plugin._failure_reason

            # 9) 全部候选被排除名单过滤
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_home", "Name": "家庭视频", "CollectionType": "homevideos"},
                    ("家庭视频", "HOME VIDEOS"),
                    excluded_ids={"v1", "p1"},
                )
                is False
            )
            assert "排除名单过滤" in plugin._failure_reason

            # 10) 服务器返回 HTTP 500 时报告服务端查询错误而非误报无图
            plugin._failure_reason = ""
            assert (
                plugin._orchestrator._generate_from_server(
                    fake_service,
                    {"Id": "lib_err", "Name": "异常库", "CollectionType": "movies"},
                    ("异常库", "MOVIES"),
                )
                is False
            )
            assert "HTTP 500" in plugin._failure_reason
    finally:
        cleanup()


def test_batch_update_logs_per_library_failures():
    pkg, logged, cleanup = _install_fake_host_modules()
    try:
        from app.plugins.mediacovergenerator import orchestrator as orch_mod

        class _FakeEmbyInstance:
            def is_inactive(self):
                return False

            def get_data(self, url=""):
                if "VirtualFolders" in url:
                    return _FakeHTTPResp(
                        200,
                        json_data={
                            "Items": [
                                {"Id": "1", "Name": "电影", "CollectionType": "movies"},
                                {"Id": "2", "Name": "电子书", "CollectionType": "books"},
                                {"Id": "3", "Name": "合集", "CollectionType": "boxsets"},
                            ]
                        },
                    )
                return _FakeHTTPResp(200, json_data={"Items": []})

        fake_service = SimpleNamespace(name="EmbyTest", type="emby", instance=_FakeEmbyInstance())
        plugin = pkg.MediaCoverGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            plugin._tmp_dir = Path(tmp)
            plugin.init_plugin({"enabled": True, "selected_servers": ["EmbyTest"], "cover_style": "animated_2"})
            plugin._servers = {"EmbyTest": fake_service}

            orig_update_library = plugin._orchestrator.update_library

            def fake_update_library(service, library, mode="update"):
                if library["Id"] == "1":
                    return "uploaded", "", None
                if library["Id"] == "2":
                    return "failed", "暂不支持媒体库类型「书籍（books）」，可使用自定义素材目录", None
                return "failed", "合集库里暂无可用的合集条目", None

            plugin._orchestrator.update_library = fake_update_library
            try:
                summary = plugin._orchestrator.update_all_libraries(send_notification=False)
            finally:
                plugin._orchestrator.update_library = orig_update_library

            assert summary == "封面更新结束：成功 1 个，失败 2 个"
            warnings = "\n".join(logged["warning"])
            assert "媒体库 EmbyTest：电子书（类型：书籍（books），风格：02 巨幕 · 动态）封面更新失败：暂不支持媒体库类型" in warnings
            assert "媒体库 EmbyTest：合集（类型：合集（boxsets），风格：02 巨幕 · 动态）封面更新失败：合集库里暂无可用的合集条目" in warnings
            assert "失败媒体库明细（共 2 个）：电子书（暂不支持媒体库类型" in warnings
            assert "合集（合集库里暂无可用的合集条目）" in warnings
    finally:
        cleanup()
