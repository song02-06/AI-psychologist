"""教练工作流适配器：MindBasic CoachFlow 的薄封装（评审 v1.1 §3.11 教练脑）。

依据（已读源码确认）：

- ``app/services/ai_lab/coach_flow/workflow.py`` 提供模块级便捷入口
  ``run_coach_flow(inputs: FlowInputs | dict, *, history=None, crisis_resources=None)
  -> FlowResult``（workflow.py:449），内部使用进程内共享单例 ``get_default_flow()``
  （workflow.py:434，复用连接池与熔断状态，MindBasic 自己的设计注释）；
- ``FlowResult``（schemas.py:284）含 ``branch`` / ``reply`` / ``risk`` /
  ``progress`` 等字段，其中 ``progress`` 即阶段判定 ``StageVerdict``
  （stage / goal_clear / action_ready / should_summarize，schemas.py:259）。

本适配器不做任何业务判断，只把桥接层约定（``decide_stage(context) -> dict``）
映射到 MindBasic 入口：``context`` 原样作为 inputs 传入，``history`` /
``crisis_resources`` 从 context 的同名键取出作为关键字参数，返回结果字典
（阶段判定在 ``result["progress"]``）。默认 runner 懒导入，import 失败抛
``CoachUnavailableError``——LiveTalking 环境 import 本包不会误触 MindBasic 依赖。
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

log = logging.getLogger("mindbridge.coach_adapter")

#: runner 调用约定（与 run_coach_flow 签名一致）：
#: runner(inputs: dict, *, history=None, crisis_resources=None) -> FlowResult | dict
Runner = Callable[..., Awaitable[Any]]


class CoachUnavailableError(RuntimeError):
    """MindBasic coach_flow 不可导入（非 MindBasic 宿主环境）。"""


class CoachAdapter:
    """教练工作流薄封装；阶段/分支/回复的判定全部留在 MindBasic CoachFlow。"""

    def __init__(self, runner: Runner | None = None) -> None:
        self._runner = runner

    def _ensure_loaded(self) -> Runner:
        if self._runner is None:
            try:
                from app.services.ai_lab.coach_flow.workflow import run_coach_flow  # noqa: PLC0415
            except ImportError as exc:
                raise CoachUnavailableError(
                    "无法导入 app.services.ai_lab.coach_flow.workflow.run_coach_flow："
                    "MindBasic 教练工作流不在当前 Python 路径中"
                ) from exc
            self._runner = run_coach_flow
        return self._runner

    async def decide_stage(self, context: dict[str, Any]) -> dict[str, Any]:
        """执行一次教练对话并返回结果字典（阶段判定在 ``result["progress"]``）。

        依据 workflow.py:449 的签名：inputs 传 context 本身，history 与
        crisis_resources 从 context 同名键透传（与 run_coach_flow 关键字参数对应）。
        """
        runner = self._ensure_loaded()
        history = context.get("history")
        crisis_resources = context.get("crisis_resources")
        result = await runner(context, history=history, crisis_resources=crisis_resources)
        if hasattr(result, "model_dump"):  # pydantic FlowResult → 普通字典
            return result.model_dump()
        return dict(result)
