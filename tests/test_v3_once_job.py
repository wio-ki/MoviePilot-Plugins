"""回归测试：验证 V3 一次性任务回调绑定在插件本体上，服务重建对账时不被误删（#15）。"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace


def _install_fake_host_modules(scheduled_jobs: dict, removed_jobs: list):
    """构造最小化 MoviePilot V3 宿主 stub，模拟 oncejob.py 与 reconcile.py 行为。"""
    app_mod = types.ModuleType("app")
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

    def add_plugin_once_job(pid, job_id, func, name, delay_seconds=0, func_kwargs=None):
        scheduled_jobs[(pid, job_id)] = {
            "pid": pid,
            "job_id": job_id,
            "func": func,
            "name": name,
            "delay_seconds": delay_seconds,
            "func_kwargs": func_kwargs or {},
            "_plugin_instance": getattr(func, "__self__", None),
        }
        return True

    def remove_plugin_once_job(pid, job_id):
        removed_jobs.append((pid, job_id))
        scheduled_jobs.pop((pid, job_id), None)

    sdk_scheduler_mod.add_plugin_once_job = add_plugin_once_job
    sdk_scheduler_mod.remove_plugin_once_job = remove_plugin_once_job
    sdk_mod.scheduler = sdk_scheduler_mod
    sdk_mod.config = sdk_config_mod

    sdk_events_mod = types.ModuleType("app.sdk.events")

    class _Event:
        pass

    class _EventManager:
        @staticmethod
        def register(*_args, **_kwargs):
            def decorator(fn):
                return fn
            return decorator

    sdk_events_mod.Event = _Event
    sdk_events_mod.eventmanager = _EventManager()

    sdk_logging_mod = types.ModuleType("app.sdk.logging")
    logged = {"info": [], "warning": [], "error": [], "debug": []}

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

        def update_config(self, cfg):
            self._saved_config = dict(cfg)

        def get_config(self, _pid=None):
            return dict(self._saved_config)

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

    app_mod.schemas = schemas_mod
    app_mod.sdk = sdk_mod
    app_mod.plugins = plugins_pkg

    modules = {
        "app": app_mod,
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

    # Stub optional third-party imports not needed for once-job lifecycle tests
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

    saved = {}
    for name, mod in modules.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    return saved, logged


def _simulate_host_reconcile(scheduled_jobs: dict, running_plugins: dict, pid: str):
    """复刻 MoviePilot V3 oncejob.py:_detach_live_plugin_once_jobs 与 reconcile.py:update_plugin_job。"""
    current = running_plugins.get(pid)
    kept = {}
    for key, job in list(scheduled_jobs.items()):
        if job["pid"] != pid:
            continue
        instance = job.get("_plugin_instance")
        if instance is None or instance is current:
            kept[key] = scheduled_jobs.pop(key)
    # 模拟 remove_plugin_job(pid) 清空未保留的任务
    for key in [k for k, v in scheduled_jobs.items() if v["pid"] == pid]:
        scheduled_jobs.pop(key)
    scheduled_jobs.update(kept)


def test_once_update_and_monitor_jobs_survive_host_reconcile(tmp_path):
    scheduled_jobs = {}
    removed_jobs = []
    saved_modules, logged = _install_fake_host_modules(scheduled_jobs, removed_jobs)
    try:
        # 清理可能缓存的插件模块，确保使用当前 stub
        for key in list(sys.modules):
            if key.startswith("app.plugins.mediacovergenerator"):
                sys.modules.pop(key, None)

        import app.plugins.mediacovergenerator as mcg_mod

        mcg_mod.get_mediaserver_chain = lambda: SimpleNamespace()
        plugin = mcg_mod.MediaCoverGenerator()
        plugin._tmp_dir = tmp_path
        plugin.plugin_id = "MediaCoverGenerator"

        called = []
        plugin._orchestrator.update_all_libraries = lambda **kwargs: (called.append(("update", kwargs)), "ok")[1]
        plugin._orchestrator.flush_monitor = lambda: called.append(("monitor", {}))

        # 1. 保存配置并勾选「保存后立即更新一次」
        plugin.init_plugin({
            "enabled": True,
            "update_now": True,
            "selected_servers": ["Emby"],
        })

        # update_now 应已复位为 False，且任务立即进入 pending running 状态
        assert plugin._update_now is False
        assert plugin._saved_config["update_now"] is False
        assert plugin._task.get("running") is True
        assert ("MediaCoverGenerator", mcg_mod.ONCE_JOB_UPDATE) in scheduled_jobs

        # 关键校验：get_service() 不得包含 trigger=None 的服务（APScheduler 会立即执行并误触发 stop_task）
        assert all(svc.get("trigger") is not None for svc in plugin.get_service())

        # 关键校验：宿主记录的 _plugin_instance 必须是插件本体，而非 CoverOrchestrator
        update_job = scheduled_jobs[("MediaCoverGenerator", mcg_mod.ONCE_JOB_UPDATE)]
        assert update_job["_plugin_instance"] is plugin

        # 2. 模拟宿主 reconcile.py:update_plugin_job(pid) 立即执行
        _simulate_host_reconcile(scheduled_jobs, {"MediaCoverGenerator": plugin}, "MediaCoverGenerator")
        assert ("MediaCoverGenerator", mcg_mod.ONCE_JOB_UPDATE) in scheduled_jobs

        # 3. 模拟到点触发执行，验证实际调用 update_all_libraries 并正确收尾 _task
        result = update_job["func"]()
        assert result == "ok"
        assert called == [("update", {})]
        assert plugin._task.get("running") is False

        # 4. 校验入库合并防抖一次性任务同样绑定在插件本体上
        plugin._orchestrator.schedule_monitor("transfer:demo", lambda: None)
        monitor_job = scheduled_jobs[("MediaCoverGenerator", mcg_mod.ONCE_JOB_MONITOR)]
        assert monitor_job["_plugin_instance"] is plugin
        _simulate_host_reconcile(scheduled_jobs, {"MediaCoverGenerator": plugin}, "MediaCoverGenerator")
        assert ("MediaCoverGenerator", mcg_mod.ONCE_JOB_MONITOR) in scheduled_jobs
        monitor_job["func"]()
        assert called[-1] == ("monitor", {})

        # 5. 校验待执行期间 stop_task 可取消并复位 running
        plugin.init_plugin({
            "enabled": True,
            "update_now": True,
            "selected_servers": ["Emby"],
        })
        assert plugin._task.get("running") is True
        ok, msg = plugin.stop_task()
        assert ok is True
        assert "取消" in msg
        assert plugin._task.get("running") is False
        assert ("MediaCoverGenerator", mcg_mod.ONCE_JOB_UPDATE) not in scheduled_jobs

        # 6. 校验未启用或未选服务器时输出明确告警日志而非静默跳过
        logged["warning"].clear()
        plugin.init_plugin({
            "enabled": False,
            "update_now": True,
            "selected_servers": ["Emby"],
        })
        assert plugin._task.get("running") is False
        assert any("插件未启用" in line for line in logged["warning"])

        logged["warning"].clear()
        plugin.init_plugin({
            "enabled": True,
            "update_now": True,
            "selected_servers": [],
        })
        assert plugin._task.get("running") is False
        assert any("未选择媒体服务器" in line for line in logged["warning"])
    finally:
        for key in list(sys.modules):
            if key.startswith("app.plugins.mediacovergenerator"):
                sys.modules.pop(key, None)
        for name, old in saved_modules.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
