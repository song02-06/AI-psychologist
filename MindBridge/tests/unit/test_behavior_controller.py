"""情感感知行为控制器测试（评审 v1.1 §四，P2 增强项）。"""

import pytest

from mindbridge.core.behavior_controller import (
    BehaviorController,
    BehaviorControllerConfig,
    BehaviorInputs,
    InteractionIntent,
)


def inputs(**kwargs) -> BehaviorInputs:
    defaults = dict(
        primary_emotion="sad",
        confidence=0.9,
        coach_stage=None,
        safety_level="NONE",
        is_speaking=False,
        silence_ms=0.0,
        now=1000.0,
    )
    defaults.update(kwargs)
    return BehaviorInputs(**defaults)


def test_safety_override_beats_everything():
    """高风险表达：立即执行 SAFETY_PROTOCOL，无视情绪/冷却（评审 §四）。"""
    controller = BehaviorController()
    directive = controller.decide(inputs(
        primary_emotion="happy", confidence=0.99, safety_level="HIGH", now=1000.0,
    ))
    assert directive.intent is InteractionIntent.SAFETY_PROTOCOL
    assert directive.source == "safety"
    assert directive.avatar_audiotype == "serious"
    # MEDIUM 同样进入安全协议
    assert controller.decide(inputs(safety_level="MEDIUM", now=1001.0)).intent \
        is InteractionIntent.SAFETY_PROTOCOL


def test_low_confidence_gates_to_clarify():
    """低置信度门控：识别不稳 → 中性倾听 + 提问确认（评审 §四）。"""
    controller = BehaviorController()
    directive = controller.decide(inputs(primary_emotion="sad", confidence=0.3))
    assert directive.intent is InteractionIntent.CLARIFY
    assert directive.tts_emotion == "中性"
    assert directive.avatar_audiotype is None


def test_emotion_mapping_table():
    """评审 §四「用户状态 → 数字人表现」表逐项校验（每种情绪独立会话，避开平滑）。"""
    def decide_once(**kwargs):
        controller = BehaviorController()
        return controller.decide(inputs(**kwargs))

    sad = decide_once(primary_emotion="sad")
    assert (sad.tts_emotion, sad.avatar_audiotype, sad.intent) == \
        ("温和", "nod", InteractionIntent.FOLLOW_UP)

    anxious = decide_once(primary_emotion="anxious")
    assert (anxious.tts_emotion, anxious.avatar_audiotype, anxious.intent) == \
        ("平静", "listen", InteractionIntent.GUIDE)

    angry = decide_once(primary_emotion="angry")
    assert (angry.tts_emotion, angry.avatar_audiotype, angry.intent) == \
        ("克制", "listen", InteractionIntent.WAIT)

    happy = decide_once(primary_emotion="happy")
    assert (happy.tts_emotion, happy.avatar_audiotype, happy.intent) == \
        ("积极", "smile", InteractionIntent.FOLLOW_UP)

    fearful = decide_once(primary_emotion="fearful")
    assert (fearful.tts_emotion, fearful.avatar_audiotype, fearful.intent) == \
        ("平静", "listen", InteractionIntent.GUIDE)


def test_long_silence_waits():
    """长时间沉默：保持倾听姿态，不急于发声（评审 §四）。"""
    controller = BehaviorController()
    directive = controller.decide(inputs(
        primary_emotion="neutral", silence_ms=7000.0, is_speaking=False,
    ))
    assert directive.intent is InteractionIntent.WAIT
    assert directive.source == "silence"


def test_smoothing_requires_persistence():
    """状态平滑：情绪闪变不立即切换表达（评审 §四：防机械抖动）。"""
    controller = BehaviorController()
    controller.decide(inputs(primary_emotion="sad", now=0.0))
    # 1s 后变开心，未满 persist_ms(1.5s) → 维持悲伤表达
    still_sad = controller.decide(inputs(primary_emotion="happy", now=1000.0))
    assert still_sad.source == "emotion:sad"
    # 开心持续满 1.5s → 切换
    switched = controller.decide(inputs(primary_emotion="happy", now=2600.0))
    assert switched.source == "emotion:happy"


def test_avatar_audiotype_cooldown():
    """audiotype 切换冷却 3s：冷却期内冻结姿态、语音策略可更新；冷却后姿态补上。"""
    controller = BehaviorController()
    controller.decide(inputs(primary_emotion="sad", now=0.0))            # nod（首帧）
    controller.decide(inputs(primary_emotion="angry", now=2000.0))       # 候选
    controller.decide(inputs(primary_emotion="angry", now=3600.0))       # 生效 listen，记录切换时刻
    # 2.9s 后想切 smile：持久生效，但姿态仍在 3s 冷却内 → 冻结
    controller.decide(inputs(primary_emotion="happy", now=5000.0))       # 候选
    frozen = controller.decide(inputs(primary_emotion="happy", now=6500.0))
    assert frozen.source == "emotion:happy"
    assert frozen.avatar_audiotype == "listen"        # 姿态冻结（仍是 listen）
    assert frozen.tts_emotion == "积极"                # 语音已更新
    assert "冷却" in frozen.reason
    # 冷却结束（距上次切换 > 3s）→ 冻结的姿态补上
    again = controller.decide(inputs(primary_emotion="happy", now=7000.0))
    assert again.avatar_audiotype == "smile"


def test_safety_bypasses_cooldown():
    """安全事件优先于姿态冷却（评审 §四：安全与打断例外）。"""
    controller = BehaviorController()
    controller.decide(inputs(primary_emotion="sad", now=0.0))
    directive = controller.decide(inputs(primary_emotion="sad", safety_level="HIGH", now=100.0))
    assert directive.intent is InteractionIntent.SAFETY_PROTOCOL
    assert directive.avatar_audiotype == "serious"


def test_stage_specific_rule():
    """情绪×教练阶段联合规则优先于情绪兜底（评审 §四：联合策略）。"""
    controller = BehaviorController()
    directive = controller.decide(inputs(
        primary_emotion="sad", coach_stage="closing", now=0.0,
    ))
    assert directive.source == "stage:sad_closing"


def test_default_neutral_for_unknown_emotion():
    controller = BehaviorController()
    directive = controller.decide(inputs(primary_emotion="disgusted"))
    assert directive.source == "default"
    assert directive.intent is InteractionIntent.NORMAL
    assert directive.tts_emotion == "中性"
