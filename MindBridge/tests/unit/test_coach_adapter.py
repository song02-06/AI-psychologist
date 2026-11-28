"""CoachAdapter 单元测试（评审 v1.1 §3.11：MindBasic CoachFlow 的薄封装）。

异步测试统一写在同步 def 内用 asyncio.run 驱动（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
import sys

import pytest

from mindbridge.adapters.mindbasic.coach_adapter import CoachAdapter, CoachUnavailableError


def test_decide_stage_passes_context_through_runner():
    """§3.11：context 原样作为 inputs，history/crisis_resources 从同名键透传（workflow.py:449 签名）。"""
    calls: list[dict] = []

    async def fake_runner(inputs, *, history=None, crisis_resources=None):
        calls.append(dict(inputs=inputs, history=history, cr=crisis_resources))
        return {"branch": "normal", "reply": "你好", "progress": {"stage": "opening"}}

    adapter = CoachAdapter(runner=fake_runner)
    context = {
        "user_utterance": "你好",
        "current_stage": "opening",
        "history": [{"role": "user", "content": "hi"}],
        "crisis_resources": [{"label": "心理援助热线", "phone": "12356"}],
    }
    result = asyncio.run(adapter.decide_stage(context))
    assert result["branch"] == "normal"
    assert calls[0]["inputs"] is context
    assert calls[0]["history"] == context["history"]
    assert calls[0]["cr"] == context["crisis_resources"]


def test_decide_stage_dumps_pydantic_result():
    """§3.11：runner 返回 pydantic FlowResult 时统一转成普通字典（阶段判定在 progress 键）。"""

    class _FakeResult:
        def model_dump(self) -> dict:
            return {"branch": "medium", "reply": "……", "progress": {"stage": "closing"}}

    async def fake_runner(inputs, *, history=None, crisis_resources=None):
        return _FakeResult()

    adapter = CoachAdapter(runner=fake_runner)
    result = asyncio.run(adapter.decide_stage({}))
    assert result == {"branch": "medium", "reply": "……", "progress": {"stage": "closing"}}


def test_default_runner_unavailable_raises(monkeypatch):
    """§3.11：非 MindBasic 环境懒导入失败 → CoachUnavailableError；构造期不炸。"""
    monkeypatch.setitem(sys.modules, "app", None)
    adapter = CoachAdapter()
    with pytest.raises(CoachUnavailableError):
        asyncio.run(adapter.decide_stage({}))
