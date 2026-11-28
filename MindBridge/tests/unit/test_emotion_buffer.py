"""EmotionBuffer 测试：时间对齐/置信度/缺失模态（评审 v1.1 §3.6，P1）。"""

import math

import pytest

from mindbridge.core.emotion_buffer import (
    EmotionBuffer,
    EmotionBufferConfig,
    EmotionObservation,
    EvidenceStatus,
    Modality,
)


UNIFIED_LABELS = ("happy", "sad", "angry", "surprised", "fearful", "disgusted", "neutral")


def make_obs(modality: Modality, *, age_ms: float = 0.0, turn_id: int = 1,
             confidence: float = 0.8, valid: bool = True, now: float = 1000.0,
             probs: list[float] | None = None) -> EmotionObservation:
    probs = probs or [0.1, 0.7, 0.05, 0.05, 0.02, 0.03, 0.05]
    ts = now - age_ms / 1000.0
    return EmotionObservation(
        modality=modality,
        probabilities=probs,
        labels=UNIFIED_LABELS,
        confidence=confidence,
        timestamp=ts,
        window_start=ts - 1.0,
        window_end=ts,
        turn_id=turn_id,
        valid=valid,
    )


def make_buffer(**cfg_overrides) -> tuple[EmotionBuffer, float]:
    now = 1000.0
    buffer = EmotionBuffer(clock=lambda: now)
    buffer.begin_turn(1)
    return buffer, now


def test_empty_buffer_no_evidence():
    """无任何观测 → NO_EVIDENCE，不强行预测中性（评审 §3.6）。"""
    buffer, now = make_buffer()
    snapshot = buffer.snapshot(now)
    assert snapshot.evidence is EvidenceStatus.NO_EVIDENCE
    assert snapshot.fused_probs is None
    assert snapshot.primary_emotion is None
    assert snapshot.effective_observations() == {}


def test_freshness_gating_excludes_expired():
    """超过各模态 max_age 的观测被排除（excluded_reason=expired）。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.VISUAL, age_ms=6000))    # VISUAL max_age=5000 → 过期
    buffer.record(make_obs(Modality.TEXT, age_ms=2000))
    snapshot = buffer.snapshot(now)
    assert snapshot.gates[Modality.VISUAL].fresh is False
    assert snapshot.gates[Modality.VISUAL].excluded_reason == "expired"
    assert snapshot.gates[Modality.TEXT].fresh is True
    assert snapshot.evidence is EvidenceStatus.PARTIAL


def test_wrong_turn_and_invalid_excluded():
    """旧轮次观测与无效观测不得参与当前快照（评审 §3.6：避免旧情绪误导）。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, turn_id=0))
    buffer.record(make_obs(Modality.VOICE, valid=False))
    snapshot = buffer.snapshot(now)
    assert snapshot.gates[Modality.TEXT].excluded_reason == "stale_turn"
    assert snapshot.gates[Modality.VOICE].excluded_reason == "invalid"
    assert snapshot.evidence is EvidenceStatus.STALE_ONLY
    assert snapshot.fused_probs is None


def test_time_decay_weight_formula():
    """评审 §3.6 公式：w_hat = q·w·exp(-Δt/τ)，归一化后新观测权重更大。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, age_ms=0.0, confidence=0.9))
    buffer.record(make_obs(Modality.VOICE, age_ms=4000.0, confidence=0.9))
    snapshot = buffer.snapshot(now)

    # 手算公式（默认 TEXT: w=0.40, τ=6000ms；VOICE: w=0.35, τ=5000ms）
    w_text = 0.9 * 0.40 * math.exp(0.0)
    w_voice = 0.9 * 0.35 * math.exp(-4000.0 / 5000.0)
    total = w_text + w_voice
    assert snapshot.weight_sum == pytest.approx(total)
    assert snapshot.weights[Modality.TEXT] == pytest.approx(w_text / total)
    assert snapshot.weights[Modality.VOICE] == pytest.approx(w_voice / total)
    assert snapshot.weights[Modality.TEXT] > snapshot.weights[Modality.VOICE]


def test_fused_probs_and_primary_emotion():
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, probs=[0.1, 0.8, 0.02, 0.02, 0.02, 0.02, 0.02]))
    snapshot = buffer.snapshot(now)
    assert snapshot.fused_probs is not None
    assert snapshot.primary_emotion == "sad"
    assert abs(sum(snapshot.fused_probs.values()) - 1.0) < 1e-6


def test_full_evidence_with_three_modalities():
    buffer, now = make_buffer()
    for modality in Modality:
        buffer.record(make_obs(modality))
    snapshot = buffer.snapshot(now)
    assert snapshot.evidence is EvidenceStatus.FULL
    assert len(snapshot.effective_observations()) == 3


def test_low_confidence_gated():
    """置信度低于 min_confidence 的观测被门控（quality 保留供观测层）。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, confidence=0.05))
    snapshot = buffer.snapshot(now)
    assert snapshot.gates[Modality.TEXT].excluded_reason == "low_confidence"
    assert snapshot.evidence is EvidenceStatus.STALE_ONLY


def test_begin_turn_filters_previous_observations():
    """begin_turn 后，旧轮次观测立即在快照中失效。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, turn_id=1))
    buffer.begin_turn(2)
    snapshot = buffer.snapshot(now)
    assert snapshot.gates[Modality.TEXT].excluded_reason == "stale_turn"
    assert snapshot.turn_id == 2


def test_probability_label_mismatch_raises():
    with pytest.raises(ValueError):
        EmotionObservation(
            modality=Modality.TEXT,
            probabilities=[0.5, 0.5],
            labels=("a", "b", "c"),
            confidence=0.8,
            timestamp=0.0,
            window_start=0.0,
            window_end=1.0,
            turn_id=1,
        )


def test_retention_window_evicts_old_observations():
    """滚动窗口淘汰：超过 retention_ms 的观测从缓存移除（沿用 facial_buffer 思路）。"""
    buffer, now = make_buffer()
    buffer.record(make_obs(Modality.TEXT, age_ms=200_000))   # 超 120s retention
    buffer.record(make_obs(Modality.TEXT, age_ms=1000))
    # 旧观测已被淘汰，快照只看到新观测
    snapshot = buffer.snapshot(now)
    assert snapshot.gates[Modality.TEXT].observation is not None
    assert snapshot.gates[Modality.TEXT].fresh is True
    # 淘汰后缓存里只剩一条
    assert len(buffer._windows[Modality.TEXT]) == 1
