"""流式 VAD 测试：新 PCM 上行链路上的 VAD（评审 v1.1 §3.4，P0）。"""

import math

import numpy as np
import pytest

from mindbridge.contracts.audio import AudioChunk, PCM_FRAME_MS
from mindbridge.core.vad import (
    EnergyVad,
    StreamingVad,
    VadEventKind,
    VadPolicy,
    rms_db,
    zero_crossing_rate,
)


def sine_frame(freq_hz: float = 440.0, amp: float = 0.3, rate: int = 16000) -> np.ndarray:
    """生成一帧 320 样本正弦（float32，int16 满刻度 ±32767——与真实链路一致）。"""
    t = np.arange(320) / rate
    return (amp * np.sin(2 * math.pi * freq_hz * t)).astype(np.float32) * 32767.0


def int16_chunk_from_float(frames: list[np.ndarray]) -> AudioChunk:
    raw = np.concatenate([f.astype(np.float32) for f in frames])
    return AudioChunk(data=raw.astype(np.int16).tobytes())


def silence_chunk(n_frames: int) -> AudioChunk:
    return AudioChunk(data=b"\x00" * (640 * n_frames))


def test_rms_db_basics():
    assert rms_db(np.zeros(320, dtype=np.float32)) == -100.0
    db = rms_db(sine_frame(amp=0.5))
    # 0.5 正弦 RMS = 0.5/√2 ≈ 0.3536 → 20*log10(0.3536) ≈ -9.03 dBFS
    assert abs(db - (-9.03)) < 0.2


def test_energy_vad_speech_vs_silence():
    vad = EnergyVad()
    assert vad.is_speech(np.zeros(320, dtype=np.float32)) is False
    assert vad.is_speech(sine_frame(amp=0.3)) is True


def test_energy_vad_adaptive_noise_floor():
    """长时间静音后噪声底被跟踪；轻微信号不越过自适应阈值。"""
    vad = EnergyVad()
    for _ in range(200):
        assert not vad.is_speech(np.zeros(320, dtype=np.float32))
    # 噪声底被拉低，绝对阈值兜底：-55dB 的弱信号低于 -45dB 绝对阈值 → 非语音
    weak = sine_frame(amp=0.002)  # ≈ -57 dBFS
    assert not vad.is_speech(weak)


def test_streaming_vad_speech_start_and_end():
    """连续 3 帧语音确认开口（60ms），静音 800ms 判定说完，事件序列确定。"""
    vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60, end_silence_ms=800))
    speech = sine_frame()
    # 2 帧语音：不足 start_ms，无事件
    events = vad.feed_chunk(int16_chunk_from_float([speech, speech]))
    assert events == []
    # 第 3 帧：SPEECH_START
    events = vad.feed_chunk(int16_chunk_from_float([speech]))
    assert [e.kind for e in events] == [VadEventKind.SPEECH_START]
    assert events[0].seq == 1
    # 静音 39 帧 = 780ms：未到 800ms，无事件
    events = vad.feed_chunk(silence_chunk(39))
    assert events == []
    # 再 1 帧静音：800ms 到，SPEECH_END
    events = vad.feed_chunk(silence_chunk(1))
    assert [e.kind for e in events] == [VadEventKind.SPEECH_END]
    assert events[0].duration_ms == 3 * PCM_FRAME_MS + 40 * PCM_FRAME_MS
    assert events[0].kind is VadEventKind.SPEECH_END


def test_streaming_vad_short_noise_not_speech():
    """短促噪声（< 60ms）不触发开口：抢话与噪声区分。"""
    vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60))
    events = vad.feed_chunk(int16_chunk_from_float([sine_frame(amp=0.5)]))
    assert events == []
    events = vad.feed_chunk(silence_chunk(50))
    assert events == []


def test_streaming_vad_max_utterance_forced_end():
    """超过 max_utterance_ms 强制切段，防状态卡死（静音帧触发强制判定）。"""
    vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60, max_utterance_ms=200))
    speech = sine_frame()
    vad.feed_chunk(int16_chunk_from_float([speech] * 3))          # 开口
    # 13 帧语音(260ms)超过 200ms 上限 → 下一静音帧触发强制结束
    events = vad.feed_chunk(int16_chunk_from_float(
        [speech] * 10 + [np.zeros(320, dtype=np.float32)]
    ))
    kinds = [e.kind for e in events]
    assert VadEventKind.SPEECH_END in kinds


def test_streaming_vad_barge_in_semantics():
    """数字人播报中用户开口：开口事件立即产生（供打断控制使用）。"""
    vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60))
    speech = sine_frame()
    events = vad.feed_chunk(int16_chunk_from_float([speech, speech, speech]))
    assert [e.kind for e in events] == [VadEventKind.SPEECH_START]


def test_streaming_vad_reset_clears_state():
    vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60, end_silence_ms=800))
    vad.feed_chunk(int16_chunk_from_float([sine_frame()] * 3))
    assert vad.events
    vad.reset()
    assert vad.events == []
    assert vad.state.value == "silence"


def test_streaming_vad_deterministic_replay():
    """同输入重放产出完全相同的事件序列（测试与指标可复现）。"""
    def run():
        vad = StreamingVad(EnergyVad(), VadPolicy(start_ms=60, end_silence_ms=800))
        speech = sine_frame()
        vad.feed_chunk(int16_chunk_from_float([speech] * 5))
        vad.feed_chunk(silence_chunk(45))
        return [(e.kind.value, e.seq, e.duration_ms) for e in vad.events]
    assert run() == run()


def test_webrtc_backend_optional():
    """webrtcvad 未安装时 WebRtcFrameVad 抛 ImportError（可回退 EnergyVad）。"""
    from mindbridge.core.vad import WebRtcFrameVad
    try:
        import webrtcvad  # noqa: F401
    except ImportError:
        with pytest.raises(ImportError):
            WebRtcFrameVad()
    else:
        vad = WebRtcFrameVad()
        assert vad.is_speech(sine_frame()) is True


def test_zero_crossing_rate_range():
    zcr = zero_crossing_rate(sine_frame())
    assert 0.0 <= zcr <= 1.0
