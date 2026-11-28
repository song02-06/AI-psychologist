"""CrisisAdapter 单元测试（评审 v1.1 §3.10：MindBasic crisis_rules 的薄封装与透传）。

本适配器为同步接口，测试不需要事件循环。
"""

from __future__ import annotations

import sys

import pytest

from mindbridge.adapters.mindbasic.crisis_adapter import CrisisAdapter, CrisisUnavailableError


class FakeAssessment:
    """与 CrisisAssessment 同构的最小替身。"""

    level = "HIGH"
    risk_score = 80
    flagged = True


def test_injected_assessor_passthrough():
    """§3.10：注入评估器时按约定 assess(text, modality_signals) 原样透传（转换责任归注入方）。"""
    calls: list[tuple] = []

    def fake_assessor(text, signals=None):
        calls.append((text, signals))
        return FakeAssessment()

    adapter = CrisisAdapter(assessor=fake_assessor)
    signals = {"voice_emotion": "sad", "voice_confidence": 0.8}
    result = adapter.assess("我想死", signals)
    assert result.level == "HIGH" and result.flagged is True
    assert calls == [("我想死", signals)]  # 原对象透传，不做转换


def test_assess_without_signals_passes_none():
    """§3.10：无模态信号时透传 None（规则侧自行走纯文本判定）。"""
    adapter = CrisisAdapter(assessor=lambda text, signals=None: (text, signals))
    assert adapter.assess("正常内容", None) == ("正常内容", None)


def test_default_assessor_unavailable_raises(monkeypatch):
    """§3.10：非 MindBasic 环境懒导入失败 → CrisisUnavailableError；构造期不炸。"""
    monkeypatch.setitem(sys.modules, "app", None)
    adapter = CrisisAdapter()
    with pytest.raises(CrisisUnavailableError):
        adapter.assess("测试", None)
