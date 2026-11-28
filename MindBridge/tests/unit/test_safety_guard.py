"""core.safety_guard 单元测试（评审 v1.1 §3.10：Safety Guard / Response Guard 分层）。

异步测试统一写在同步 def 内用 asyncio.run 驱动（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from mindbridge.contracts.events import BridgeEvent, EventBus
from mindbridge.core.safety_guard import ResponseGuard, SafetyFinding, SafetyGuard


@dataclass
class FakeAssessment:
    """与 CrisisAssessment 同构的最小替身（level/risk_score/reasons/flagged）。"""

    level: str
    risk_score: int = 0
    reasons: tuple[str, ...] = ()
    flagged: bool = False


def _make_bus() -> tuple[EventBus, list]:
    bus = EventBus()
    received: list = []

    async def listener(message) -> None:
        received.append(message)

    bus.subscribe(BridgeEvent.SAFETY_EVENT, listener)
    return bus, received


def test_detect_publishes_safety_event():
    """§3.10：有效检测通过 EventBus 发布 SAFETY_EVENT，负载含等级/分数/理由/flag。"""
    def assessor(text, signals=None):
        return FakeAssessment("HIGH", 80, ("命中了高危关键词",), flagged=True)

    bus, received = _make_bus()
    guard = SafetyGuard(bus, assessor)
    finding = asyncio.run(guard.detect(
        text="我想死", modality_signals={"voice_emotion": "sad"}, turn_id=3,
    ))
    assert isinstance(finding, SafetyFinding)
    assert finding.level == "HIGH" and finding.score == 80 and finding.deduped is False
    assert finding.turn_id == 3
    assert len(received) == 1
    message = received[0]
    assert message.event is BridgeEvent.SAFETY_EVENT
    assert message.turn_id == 3
    assert message.payload["level"] == "HIGH"
    assert message.payload["score"] == 80
    assert message.payload["flagged"] is True
    assert message.payload["reasons"] == ["命中了高危关键词"]
    assert message.payload["modality_signals"] == {"voice_emotion": "sad"}


def test_dedupe_within_window_suppresses_republish():
    """§3.10：同一 (turn_id, level, 归一化文本) 在窗口内只发布一次；重复检测标记 deduped。"""
    def assessor(text, signals=None):
        return FakeAssessment("MEDIUM", 40, ("消极表达",))

    bus, received = _make_bus()
    now = [1000]
    guard = SafetyGuard(bus, assessor, dedup_window_ms=15_000, clock=lambda: now[0])
    first = asyncio.run(guard.detect(text="活着好累", turn_id=1))
    now[0] = 5000
    second = asyncio.run(guard.detect(text="活着  好累", turn_id=1))  # 空白归一化后等价
    assert first.deduped is False and second.deduped is True
    assert len(received) == 1
    now[0] = 20_000  # 越过窗口 → 重新发布
    third = asyncio.run(guard.detect(text="活着好累", turn_id=1))
    assert third.deduped is False
    assert len(received) == 2


def test_dedupe_scoped_by_turn_and_level():
    """§3.10：去重键含 turn_id 与 level——新轮次或等级变化必须重新发布。"""
    def assessor(text, signals=None):
        return FakeAssessment("HIGH", 75)

    bus, received = _make_bus()
    guard = SafetyGuard(bus, assessor, clock=lambda: 1000)
    asyncio.run(guard.detect(text="不想活了", turn_id=1))
    asyncio.run(guard.detect(text="不想活了", turn_id=2))  # 新轮次
    asyncio.run(guard.detect(text="不想活了", turn_id=2))  # 同轮重复 → 去重
    assert len(received) == 2
    guard.reset()  # 清空去重状态后同一轮次可再次发布
    asyncio.run(guard.detect(text="不想活了", turn_id=2))
    assert len(received) == 3


def test_assessor_exception_returns_none_without_publish():
    """§3.10：评估器抛异常时 detect 记日志并返回 None，不发布事件也不炸主链路。"""
    def bad_assessor(text, signals=None):
        raise RuntimeError("规则引擎故障")

    bus, received = _make_bus()
    guard = SafetyGuard(bus, bad_assessor)
    assert asyncio.run(guard.detect(text="测试", turn_id=1)) is None
    assert received == []
    assert asyncio.run(guard.detect(text=None, turn_id=None)) is None


def test_none_assessment_returns_none():
    """§3.10：评估器返回 None（如输入无效被规则拒绝）时不发布事件。"""
    bus, received = _make_bus()
    guard = SafetyGuard(bus, lambda text, signals=None: None)
    assert asyncio.run(guard.detect(text="x", turn_id=1)) is None
    assert received == []


@pytest.mark.parametrize("level,policy,attach,style", [
    ("HIGH", "block_generation", True, "严肃平静"),
    ("MEDIUM", "caution", True, "平静关切"),
    ("LOW", "normal", False, "温和"),
    ("NONE", "normal", False, "温和"),
])
def test_response_guard_policy_table(level, policy, attach, style):
    """§3.10：等级 → 回复策略映射表逐项核对（阻断生成/谨慎回应的唯一权威表）。"""
    assert ResponseGuard.policy(level) == {
        "policy": policy, "attach_resources": attach, "style": style,
    }
    assert ResponseGuard.policy(None) == ResponseGuard.policy("NONE")


def test_response_guard_unknown_level_raises():
    """§3.10：危机等级是封闭枚举，未知等级抛 KeyError 而非静默降级（防调用方 bug 被掩盖）。"""
    with pytest.raises(KeyError):
        ResponseGuard.policy("EXTREME")
