"""FusionAdapter 单元测试（评审 v1.1 §3.6：EmotionBuffer 快照 → MindBasic fuse 入参构造）。

异步测试统一写在同步 def 内用 asyncio.run 驱动（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
import sys
import time

import pytest

from mindbridge.adapters.mindbasic.fusion_adapter import FusionAdapter, FusionUnavailableError
from mindbridge.core.emotion_buffer import (
    EmotionObservation,
    EvidenceStatus,
    FusedEmotionSnapshot,
    Modality,
    ModalityGate,
)

LABELS = ("happy", "sad", "angry", "surprised", "fearful", "disgusted", "neutral")


def _obs(modality: Modality, primary_idx: int, *, turn: int = 1) -> EmotionObservation:
    probs = [0.03] * 7
    probs[primary_idx] = 0.82
    now = time.monotonic()
    return EmotionObservation(
        modality=modality, probabilities=probs, labels=LABELS,
        confidence=0.9, timestamp=now, window_start=now - 1.0, window_end=now, turn_id=turn,
    )


def _snapshot(gates: dict[Modality, ModalityGate],
              weights: dict[Modality, float] | None = None) -> FusedEmotionSnapshot:
    return FusedEmotionSnapshot(
        turn_id=1, ts=time.monotonic(), evidence=EvidenceStatus.PARTIAL,
        gates=gates, weights=weights or {},
    )


def test_fuse_constructs_mindbasic_inputs_with_gated_visual():
    """§3.6：text/voice/sv_emo 按观测构造；视觉被门控排除时 include_facial=False。"""
    calls: list[dict] = []

    def fake_fuse(text_result, voice_result, sv_emo_result, sid, rs, re, *,
                  weights_override=None, temperature=None, include_facial=True):
        calls.append(dict(
            text=text_result, voice=voice_result, sv=sv_emo_result, sid=sid,
            rs=rs, re=re, wo=weights_override, t=temperature, facial=include_facial,
        ))
        return {"fusion": {"final_emotion": "sad"}}

    tobs = _obs(Modality.TEXT, 1)          # 文本主情绪 sad
    vobs = _obs(Modality.VOICE, 0)         # 语音主情绪 happy
    stale_visual = _obs(Modality.VISUAL, 2, turn=0)  # 旧轮次视觉 → 门控排除
    gates = {
        Modality.TEXT: ModalityGate(tobs, fresh=True, quality=0.9),
        Modality.VOICE: ModalityGate(vobs, fresh=True, quality=0.9),
        Modality.VISUAL: ModalityGate(stale_visual, fresh=False, excluded_reason="stale_turn"),
    }
    snap = _snapshot(gates, weights={Modality.TEXT: 0.5, Modality.VOICE: 0.5})
    adapter = FusionAdapter(fusion_fn=fake_fuse)
    result = asyncio.run(adapter.fuse(
        snap, "sid-1", 10.0, 12.0, temperature=1.5,
        weights_override={"text": 0.6, "voice": 0.4},
    ))
    call = calls[0]
    assert call["facial"] is False
    assert call["sid"] == "sid-1" and call["rs"] == 10.0 and call["re"] == 12.0
    assert call["t"] == 1.5 and call["wo"] == {"text": 0.6, "voice": 0.4}
    assert call["text"] == {"probabilities": tobs.prob_map()}
    assert call["voice"] == {"probabilities": vobs.prob_map()}
    assert call["sv"] == {"emotion": "happy"}  # sv_emo_result 取语音观测主标签
    assert result["fusion"] == {"fusion": {"final_emotion": "sad"}}
    meta = result["gate_meta"]
    assert meta["included"] == ["text", "voice"]  # 按 gates 快照的枚举序（effective_observations 保序）
    assert meta["excluded"] == {"visual": "stale_turn"}
    assert meta["weights"] == snap.weights


def test_fuse_include_facial_when_visual_fresh():
    """§3.6：视觉观测通过门控时 include_facial=True，三模态全部参与融合。"""
    calls: list[dict] = []

    def fake_fuse(*args, **kwargs):
        calls.append(kwargs)
        return {"fusion": {}}

    gates = {m: ModalityGate(_obs(m, 0), fresh=True, quality=0.9) for m in Modality}
    adapter = FusionAdapter(fusion_fn=fake_fuse)
    result = asyncio.run(adapter.fuse(_snapshot(gates), "sid", 1.0, 2.0))
    assert calls[0]["include_facial"] is True
    assert result["gate_meta"]["included"] == ["visual", "voice", "text"]
    assert result["gate_meta"]["excluded"] == {}


def test_fuse_skips_when_no_effective_observations():
    """§3.6：无有效观测时返回 fusion=None 且不调用 MindBasic fuse（不强行预测中性）。"""
    called: list[int] = []

    def fake_fuse(*args, **kwargs):
        called.append(1)
        return {"fusion": {}}

    stale = {
        m: ModalityGate(_obs(m, 0, turn=0), fresh=False, excluded_reason="stale_turn")
        for m in Modality
    }
    adapter = FusionAdapter(fusion_fn=fake_fuse)
    result = asyncio.run(adapter.fuse(_snapshot(stale), "sid", 1.0, 2.0))
    assert result["fusion"] is None
    assert called == []
    assert result["gate_meta"]["excluded"] == {m.value: "stale_turn" for m in Modality}


def test_default_fusion_fn_unavailable_raises(monkeypatch):
    """§3.6：默认路径懒导入失败（app 包不可用）→ FusionUnavailableError；构造期不炸。"""
    monkeypatch.setitem(sys.modules, "app", None)
    adapter = FusionAdapter()  # 构造不触发 MindBasic 导入
    gates = {Modality.TEXT: ModalityGate(_obs(Modality.TEXT, 0), fresh=True, quality=0.9)}
    with pytest.raises(FusionUnavailableError):
        asyncio.run(adapter.fuse(_snapshot(gates), "sid", 1.0, 2.0))
