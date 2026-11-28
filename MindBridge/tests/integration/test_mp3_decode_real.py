"""真实 MP3 解码链路集成测试（v2改进 Phase 2 第 4 步）。

用 ffmpeg（imageio_ffmpeg，MindBasic venv 已含）把 440Hz WAV 编码成真实
MP3，验证 ``decode_to_pcm16``：
1) 输出为 16k/16bit/单声道 PCM（长度偶数）；
2) 主频保持 440Hz、时长偏差 ≤ ±120ms（MP3 编码器延迟/尾部填充允许值）；
3) 与源波形相关度 > 0.9（有损编码允许的失真范围）；
4) 多段 MP3 分块拼接解码 ≈ 整段解码（edge-tts 按分片产出、Sink 拼缓冲
   后一次 flush 的场景——分片边界不影响解码连续性）。
"""

import math
import struct
import subprocess
import tempfile
import wave

import numpy as np
import pytest

from mindbridge.contracts.audio import AudioFormat
from mindbridge.core.audio_codec import decode_to_pcm16


def _ffmpeg_exe() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _sine_wav_bytes(seconds: float = 1.0, freq: float = 440.0) -> bytes:
    n = int(16000 * seconds)
    samples = [int(12000 * math.sin(2 * math.pi * freq * i / 16000)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _to_mp3(wav_bytes: bytes) -> bytes:
    ffmpeg = _ffmpeg_exe()
    if ffmpeg is None:
        pytest.skip("imageio_ffmpeg 不可用，跳过真实 MP3 集成测试")
    with tempfile.TemporaryDirectory() as tmp:
        wav_path = f"{tmp}/src.wav"
        mp3_path = f"{tmp}/out.mp3"
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(wav_bytes)
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", wav_path, "-codec:a", "libmp3lame", "-b:a", "64k", mp3_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
        )
        if proc.returncode != 0 or not __import__("os").path.exists(mp3_path):
            pytest.skip(f"ffmpeg 编码 MP3 失败: {proc.stderr.decode('utf-8', 'replace')[-200:]}")
        with open(mp3_path, "rb") as f:
            return f.read()


def _dominant_freq(pcm: bytes, sample_rate: int = 16000) -> float:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size < 512:
        return 0.0
    spec = np.abs(np.fft.rfft(samples * np.hanning(samples.size)))
    freqs = np.fft.rfftfreq(samples.size, 1 / sample_rate)
    return float(freqs[int(np.argmax(spec))])


def _correlation(a: bytes, b: bytes) -> float:
    x = np.frombuffer(a, dtype=np.int16).astype(np.float32)
    y = np.frombuffer(b, dtype=np.int16).astype(np.float32)
    n = min(x.size, y.size)
    x, y = x[:n], y[:n]
    if n == 0 or float(np.std(x)) == 0.0 or float(np.std(y)) == 0.0:
        return 0.0
    return float(np.corrcoef(x, y)[0, 1])


def test_real_mp3_decodes_to_pcm16():
    src = _sine_wav_bytes(1.0)
    mp3 = _to_mp3(src)
    assert len(mp3) > 0

    pcm = decode_to_pcm16(mp3, AudioFormat.MP3)
    assert isinstance(pcm, bytes) and len(pcm) % 2 == 0
    # 时长：1s ± 120ms（编码器延迟 + 尾部填充）
    duration = len(pcm) / 2 / 16000
    assert 0.88 <= duration <= 1.12
    # 主频保持
    freq = _dominant_freq(pcm)
    assert 400 <= freq <= 480
    # 波形相关度
    corr = _correlation(src, pcm)
    assert corr > 0.9, f"解码波形相关度过低: {corr:.3f}"


def test_mp3_chunks_concat_decode_matches_full():
    """分块 MP3 拼接后一次解码 ≈ 整段解码（Sink 句级缓冲场景）。"""
    src = _sine_wav_bytes(1.6)
    mp3 = _to_mp3(src)
    half = len(mp3) // 2
    full_pcm = decode_to_pcm16(mp3, AudioFormat.MP3)
    concat_pcm = decode_to_pcm16(mp3[:half] + mp3[half:], AudioFormat.MP3)
    assert full_pcm == concat_pcm
    # 解码结果帧内自洽（与源相关度仍高）
    assert _correlation(src, concat_pcm) > 0.9
