"""
MoviePilot V3 工作流动作注册：支持在原生工作流画布中编排封面生成与轮换。

契约要求（参见 app/workflow/actions/invoke_plugin.py 与 app/api/endpoints/workflow.py）：
- 第一个参数固定为 `ActionContext`，附加参数经 `action_params` 传入，返回 `(bool, ActionContext)`；
- 同时兼顾 MoviePilot v3.2.x `/api/v1/workflow/plugin/actions` 的 `PluginWorkflowActionGroup`
  (`list[dict[str, JsonData]]`) 强类型响应校验：使用继承自 `str` 的可调用对象包装 `func`，
  使其在 JSON 序列化时表现为合法字符串标识，在 `InvokePluginAction.execute` 调用时直接可执行。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from app.schemas.workflow import ActionContext
from app.sdk.logging import logger


class _CallableActionRef(str):
    """同时满足 JsonData 字符串序列化校验与 `action['func'](context, **kwargs)` 调用的可调用引用。"""

    def __new__(cls, label: str, handler: Callable[..., Tuple[bool, ActionContext]]):
        obj = super().__new__(cls, label)
        obj._handler = handler
        return obj

    def __call__(self, context: ActionContext, **kwargs: Any) -> Tuple[bool, ActionContext]:
        return self._handler(context, **kwargs)


def build_workflow_actions(plugin: Any) -> List[Dict[str, Any]]:
    """返回供 MoviePilot 工作流“调用插件”节点消费的动作列表。"""
    if not plugin.get_state():
        return []

    def generate_covers(
        context: ActionContext,
        library: Optional[str] = None,
        style: Optional[str] = None,
        notify: Optional[bool] = None,
        **_extra: Any,
    ) -> Tuple[bool, ActionContext]:
        """在工作流中执行媒体库封面更新（支持指定单库名/key 与临时风格）。"""
        ok, message = plugin.workflow_generate_covers(
            library=library,
            style=style,
            notify=notify,
        )
        context.content = message
        logger.info(f"【MediaCoverGenerator】工作流动作 generate_covers 完成: ok={ok}, msg={message}")
        return ok, context

    def rotate_and_generate(
        context: ActionContext,
        notify: Optional[bool] = None,
        **_extra: Any,
    ) -> Tuple[bool, ActionContext]:
        """在工作流中先将风格轮换至下一款，再执行批量封面更新。"""
        ok, message = plugin.workflow_rotate_and_generate(notify=notify)
        context.content = message
        logger.info(f"【MediaCoverGenerator】工作流动作 rotate_and_generate 完成: ok={ok}, msg={message}")
        return ok, context

    return [
        {
            "id": "generate_covers",
            "name": "更新媒体库封面",
            "func": _CallableActionRef("generate_covers", generate_covers),
            "kwargs": {},
        },
        {
            "id": "rotate_and_generate",
            "name": "轮换风格并更新封面",
            "func": _CallableActionRef("rotate_and_generate", rotate_and_generate),
            "kwargs": {},
        },
    ]
