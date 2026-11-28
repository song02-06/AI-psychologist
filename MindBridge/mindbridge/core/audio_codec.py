"""独立音频解码与重采样层（评审 v1.1 §3.5，P0）。

评审结论：不能假设所有 TTS 供应商都输出 16kHz PCM——阿里云 DashScope 固定输出
24kHz（LiveTalking/tts/qwentts.py 已验证），离线降级路径还会出现 WAV/MP3 容器。
本模块把「格式解码」与「采样率归一」收敛到一处：

- ``decode_to_pcm16``：WAV（标准库 wave）/ MP3（soundfile，懒导入）→ 16k/16bit/单声道 PCM；
- ``StreamingResampler``：流式线性插值重采样，跨分片保存小数相位与末尾样本，
  保证分片边界波形连续（§3.5：流式重采样必须保存跨分片状态，不能逐块独立重采）；
- ``resample_pcm16``：整块无状态快捷方式（离线解码路径用）。

WEBM_OPUS 在实时链路明确禁止：整段 webm 属 HTTP 上传的离线批处理路径，
实时链路不允许携带该格式（评审 §3.4 上行契约）。
"""

from __future__ import annotations

import io
import math
import wave

import numpy as np

from mindbridge.contracts.audio import (
    AudioContractError,
    AudioFormat,
    PCM_CHANNELS,
    PCM_SAMPLE_RATE,
    PCM_SAMPLE_WIDTH,
)

#: MP3 解码的懒导入依赖（MindBasic venv 已含 soundfile 0.14.0，LiveTalking 侧不需要）
_SOUNDFILE_HINT = "MP3 解码需要 soundfile：pip install soundfile（MindBasic venv 已含 0.14.0）"


def decode_to_pcm16(data: bytes, fmt: AudioFormat) -> bytes:
    """把任意受支持格式解码为 16kHz/16-bit/单声道 PCM16 字节流。

    PCM16_16K_MONO 原样透传；WAV 校验 16bit/单声道后按需重采样；MP3 用
    soundfile 解码（多声道取平均下混）；WEBM_OPUS 在实时链路不允许，直接拒绝。
    """
    if fmt is AudioFormat.PCM16_16K_MONO:
        return bytes(data)
    if fmt is AudioFormat.WAV:
        return _decode_wav(data)
    if fmt is AudioFormat.MP3:
        return _decode_mp3(data)
    if fmt is AudioFormat.WEBM_OPUS:
        raise AudioContractError(
            "WEBM_OPUS 整段音频属离线批处理路径（HTTP 上传），实时链路不允许该格式"
        )
    raise AudioContractError(f"未知音频格式: {fmt}")


def _decode_wav(data: bytes) -> bytes:
    buf = io.BytesIO(data)
    try:
        with wave.open(buf, "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError) as exc:
        raise AudioContractError(f"WAV 解析失败: {exc}") from exc
    if width != PCM_SAMPLE_WIDTH:
        raise AudioContractError(
            f"WAV 位宽 {width * 8}bit 不受支持，仅接受 16-bit PCM"
        )
    if channels != PCM_CHANNELS:
        raise AudioContractError(f"WAV 声道数 {channels} 不受支持，仅接受单声道")
    if rate == PCM_SAMPLE_RATE:
        return pcm
    return resample_pcm16(pcm, rate, PCM_SAMPLE_RATE)


def _decode_mp3(data: bytes) -> bytes:
    try:
        import soundfile as sf  # noqa: PLC0415 可选依赖，仅离线解码路径需要
    except ImportError as exc:
        raise AudioContractError(_SOUNDFILE_HINT) from exc
    buf = io.BytesIO(data)
    try:
        samples, rate = sf.read(buf, dtype="float32", always_2d=True)
    except Exception as exc:  # 损坏的 MP3 由容器错误显式暴露，不吞
        raise AudioContractError(f"MP3 解码失败: {exc}") from exc
    mono = samples.mean(axis=1).astype(np.float32) if samples.ndim == 2 else samples
    if rate != PCM_SAMPLE_RATE:
        resampler = StreamingResampler(rate, PCM_SAMPLE_RATE)
        mono = np.concatenate([resampler.process(mono), resampler.flush()])
    return float32_to_pcm16(mono)


def float32_to_pcm16(samples: np.ndarray) -> bytes:
    """float32（值域 [-1,1]）→ 16-bit 小端字节流（跨模块共用的量化出口）。"""
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


class StreamingResampler:
    """线性插值流式重采样器：跨分片保存相位与末尾样本，保证拼接处波形连续。

    输出位置按绝对输入索引推进（``pos += in_rate / out_rate``），因此
    ``process(x1) + process(x2)`` 与 ``process(concat(x1, x2))`` 的输出完全一致
    ——这是流式链路逐分片下发的前提（评审 §3.5）。
    """

    def __init__(self, in_rate: int, out_rate: int = PCM_SAMPLE_RATE) -> None:
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError(f"采样率必须为正: in={in_rate} out={out_rate}")
        self._in_rate = in_rate
        self._out_rate = out_rate
        self._step = in_rate / out_rate  # 每个输出样本对应的输入步进（float）
        self._pos = 0.0                 # 下一个输出样本的绝对输入位置
        self._consumed = 0              # 已消费的输入样本总数
        self._last = 0.0                # 上一分片末尾样本（跨块插值用）

    def process(self, samples: np.ndarray) -> np.ndarray:
        """吃入一段 1-D float32 输入，返回重采样后的 1-D float32 输出。

        输出只覆盖「能在当前分片内完成插值」的位置；跨分片位置留在内部状态，
        等下一分片到来后继续（或由 ``flush`` 以零阶保持收尾）。
        """
        x = np.asarray(samples, dtype=np.float32)
        if x.ndim != 1:
            raise ValueError("StreamingResampler 只接受 1-D float32 输入")
        if x.size == 0:
            return np.empty(0, dtype=np.float32)
        base = self._consumed
        out: list[float] = []
        while True:
            pos = self._pos
            i0 = math.floor(pos)
            if i0 + 1 >= base + x.size:
                # 插值需要 x[i0] 与 x[i0+1]；后者已越过当前分片 → 停等下一分片
                break
            frac = pos - i0
            s0 = self._sample_at(i0, x, base)
            s1 = self._sample_at(i0 + 1, x, base)
            out.append(s0 + (s1 - s0) * frac)
            self._pos += self._step
        self._last = float(x[-1])
        self._consumed = base + x.size
        return np.array(out, dtype=np.float32) if out else np.empty(0, dtype=np.float32)

    def _sample_at(self, idx: int, x: np.ndarray, base: int) -> float:
        """绝对输入索引取值；``idx == base - 1`` 时取上一分片末尾样本。"""
        if idx == base - 1:
            return self._last
        return float(x[idx - base])

    def flush(self) -> np.ndarray:
        """流结束时产出挂在最后样本处的待定输出（零阶保持），并清空相位。

        调用后本实例不应继续 ``process``；需要复用请先 ``reset``。
        """
        out: list[float] = []
        while self._consumed > 0 and self._pos <= self._consumed - 1 + 1e-9:
            out.append(self._last)
            self._pos += self._step
        return np.array(out, dtype=np.float32) if out else np.empty(0, dtype=np.float32)

    def reset(self) -> None:
        """复位内部相位状态，供下一段音频复用。"""
        self._pos = 0.0
        self._consumed = 0
        self._last = 0.0


def resample_pcm16(data: bytes, in_rate: int, out_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """整块 PCM16 重采样（无跨块状态）：用于离线解码等一次到位的场景。"""
    if in_rate == out_rate:
        return bytes(data)
    if in_rate <= 0 or out_rate <= 0:
        raise ValueError(f"采样率必须为正: in={in_rate} out={out_rate}")
    if len(data) % 2 != 0:
        raise AudioContractError("PCM16 数据长度必须是 2 的倍数")
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    resampler = StreamingResampler(in_rate, out_rate)
    result = np.concatenate([resampler.process(samples), resampler.flush()])
    return float32_to_pcm16(result)
