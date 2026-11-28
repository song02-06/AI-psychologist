"""core.audio_codec 单元测试（评审 v1.1 §3.5：独立音频解码与流式重采样层）。

全部为同步测试（本模块是纯 CPU 逻辑，无事件循环）。
"""

from __future__ import annotations

import io
import math
import sys
import wave

import numpy as np
import pytest

from mindbridge.contracts.audio import AudioContractError, AudioFormat
from mindbridge.core.audio_codec import (
    StreamingResampler,
    decode_to_pcm16,
    resample_pcm16,
)


def _sine(rate: int, freq: float = 440.0, duration: float = 1.0, amp: float = 0.8) -> np.ndarray:
    t = np.arange(int(rate * duration)) / rate
    return (amp * np.sin(2 * np.pi * freq * t) * 32767.0).astype(np.int16)


def _wav_bytes(pcm: bytes, rate: int, *, channels: int = 1, width: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _estimate_freq(y: np.ndarray, rate: int) -> float:
    """过零率估频（对正弦信号的稳健估计）。"""
    signs = np.signbit(y)
    crossings = int(np.count_nonzero(signs[1:] != signs[:-1]))
    return crossings / 2.0 / (len(y) / rate)


def test_resample_440hz_sine_freq_length_rms():
    """§3.5：440Hz 正弦整块重采样后，频率/长度/RMS 误差在容忍范围内（插值质量基线）。"""
    out = resample_pcm16(_sine(24_000).tobytes(), 24_000, 16_000)
    y = np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0
    assert len(y) == 16_000  # 1 秒 @16k
    assert abs(_estimate_freq(y, 16_000) - 440.0) < 5.0
    rms = float(np.sqrt(np.mean(np.square(y))))
    assert abs(rms - 0.8 / math.sqrt(2.0)) < 0.02


def test_wav_container_roundtrip_identity():
    """§3.5：16k/16bit/单声道 WAV 解码后与原 PCM 逐字节一致（无重采样路径）。"""
    pcm = _sine(16_000, duration=0.5).tobytes()
    decoded = decode_to_pcm16(_wav_bytes(pcm, 16_000), AudioFormat.WAV)
    assert decoded == pcm


def test_wav_44100_resampled_to_16k():
    """§3.5：非 16k 采样率的 WAV 自动重采样，长度与频率符合预期。"""
    pcm = _sine(44_100).tobytes()
    decoded = decode_to_pcm16(_wav_bytes(pcm, 44_100), AudioFormat.WAV)
    y = np.frombuffer(decoded, dtype=np.int16).astype(np.float32) / 32768.0
    assert len(y) == math.floor((44_100 - 1) / (44_100 / 16_000)) + 1
    assert abs(_estimate_freq(y, 16_000) - 440.0) < 5.0


def test_streaming_resampler_chunked_equals_oneshot():
    """§3.5：分片 process 与整段 process 输出一致——相位跨分片保存，拼接处无断点。"""
    n = 4800
    t = np.arange(n) / 24_000
    x = (0.8 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)

    whole_rs = StreamingResampler(24_000, 16_000)
    whole = np.concatenate([whole_rs.process(x), whole_rs.flush()])

    chunked_rs = StreamingResampler(24_000, 16_000)
    parts = []
    for i in range(0, n, 321):  # 故意用非整数倍分片，逼出跨块相位
        parts.append(chunked_rs.process(x[i:i + 321]))
    parts.append(chunked_rs.flush())
    chunked = np.concatenate(parts)
    assert chunked.shape == whole.shape
    assert np.allclose(chunked, whole, atol=1e-6)


def test_streaming_resampler_flush_and_reset():
    """§3.5：flush 产出末样本处的待定输出（零阶保持）；reset 后相位归零可复用。"""
    rs = StreamingResampler(24_000, 16_000)
    assert rs.flush().size == 0  # 无输入时 flush 为空
    rs.process(np.ones(1, dtype=np.float32))
    tail = rs.flush()  # 单样本流：位置 0 的待定输出用末值保持
    assert tail.shape == (1,) and tail[0] == 1.0
    rs.reset()
    assert rs.process(np.ones(1, dtype=np.float32)).size == 0  # 相位已归零，行为同初始


def test_webm_opus_rejected_in_realtime_path():
    """§3.5：WEBM_OPUS 整段音频属离线批处理路径，实时链路解码直接拒绝。"""
    with pytest.raises(AudioContractError, match="离线"):
        decode_to_pcm16(b"\x1aE\xdf\xa3", AudioFormat.WEBM_OPUS)


def test_garbage_wav_raises_contract_error():
    """§3.5：坏 WAV 容器报 AudioContractError，不产出垃圾 PCM。"""
    with pytest.raises(AudioContractError):
        decode_to_pcm16(b"not a wav file", AudioFormat.WAV)


def test_stereo_wav_rejected():
    """§3.5：多声道 WAV 超出契约（实时链路只接受单声道），显式拒绝。"""
    mono = _sine(16_000, duration=0.1)
    stereo_pcm = np.repeat(mono, 2).tobytes()
    with pytest.raises(AudioContractError, match="单声道"):
        decode_to_pcm16(_wav_bytes(stereo_pcm, 16_000, channels=2), AudioFormat.WAV)


def test_8bit_wav_rejected():
    """§3.5：非 16-bit WAV 显式拒绝（契约只接受 16-bit PCM）。"""
    with pytest.raises(AudioContractError, match="16-bit"):
        decode_to_pcm16(_wav_bytes(bytes(1600), 16_000, width=1), AudioFormat.WAV)


def test_mp3_missing_soundfile_raises_with_hint(monkeypatch):
    """§3.5：soundfile 未安装时抛 AudioContractError 并附 pip 安装指引（懒导入降级点）。"""
    monkeypatch.setitem(sys.modules, "soundfile", None)
    with pytest.raises(AudioContractError, match="pip install soundfile"):
        decode_to_pcm16(b"\xff\xfb\x90\x64", AudioFormat.MP3)


def test_mp3_decode_downmix_and_resample(monkeypatch):
    """§3.5：MP3 经 soundfile 解码后下混单声道并重采样到 16k。"""

    class _FakeSoundfile:
        @staticmethod
        def read(buf, *, dtype=None, always_2d=False):
            n = 44_100
            stereo = np.stack(
                [np.linspace(-1.0, 1.0, n), np.linspace(1.0, -1.0, n)], axis=1
            ).astype(np.float32)
            return stereo, 44_100

    monkeypatch.setitem(sys.modules, "soundfile", _FakeSoundfile)
    out = decode_to_pcm16(b"\xff\xfb\x90", AudioFormat.MP3)
    expected_samples = math.floor((44_100 - 1) / (44_100 / 16_000)) + 1
    assert len(out) == expected_samples * 2


def test_resample_pcm16_validation_and_passthrough():
    """§3.5：非法参数显式报错；同采样率整块重采样原样透传。"""
    with pytest.raises(ValueError):
        resample_pcm16(b"\x00\x00", 0, 16_000)
    with pytest.raises(AudioContractError):
        resample_pcm16(b"\x00", 8_000, 16_000)  # 奇数长度不是 PCM16
    assert resample_pcm16(b"\x00\x01", 16_000, 16_000) == b"\x00\x01"
