"""音频契约：低延迟 PCM 上行协议与内部音频数据格式。

评审 v1.1 §3.4 结论：实时上行唯一路径为
``麦克风 → 浏览器 AEC → AudioWorklet → 重采样 16kHz 单声道 → 20ms PCM 帧 → 打包上传``。
20ms / 16kHz / 16-bit / 单声道 = 320 样本 = 640 字节。本模块是该契约的唯一权威定义，
Socket.IO 二进制上行、LiveTalking WS 上行与内部队列都必须引用这里的常量，禁止各处各写一份。
"""

from __future__ import annotations

import time
import wave
import io
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator

import numpy as np

# ─── PCM 上行协议（协议版本 1）──────────────────────────────────────────
PCM_PROTOCOL_VERSION = 1
PCM_SAMPLE_RATE = 16000          # Hz
PCM_CHANNELS = 1                 # 单声道
PCM_SAMPLE_WIDTH = 2             # bytes（16-bit）
PCM_FRAME_MS = 20                # 帧长（VAD / put_audio_frame 的最小处理单位）
PCM_FRAME_SAMPLES = PCM_SAMPLE_RATE * PCM_FRAME_MS // 1000   # 320
PCM_FRAME_BYTES = PCM_FRAME_SAMPLES * PCM_CHANNELS * PCM_SAMPLE_WIDTH  # 640

#: 推荐的上行打包周期（初始参数，实测调整）：每 40~60ms 打包上传
UPLINK_PACKET_MS_MIN = 40
UPLINK_PACKET_MS_MAX = 60

#: 服务端每会话 PCM 累积上限（用于整段 ASR 兜底，防内存无界增长）
MAX_SESSION_PCM_MS = 60_000


class AudioFormat(str, Enum):
    """音频编码格式。PCM16_16K_MONO 是实时链路唯一格式，其余用于降级/离线路径。"""

    PCM16_16K_MONO = "pcm16_16k_mono"
    WAV = "wav"
    MP3 = "mp3"
    WEBM_OPUS = "webm_opus"


class AudioContractError(ValueError):
    """音频数据违反协议契约（帧未对齐、长度异常、格式不支持等）。"""


def now_ms() -> int:
    """单调时钟毫秒（采集时间戳用；跨机对时不依赖墙钟）。"""
    return int(time.monotonic() * 1000)


def iter_frames(data: bytes) -> Iterator[bytes]:
    """按 640 字节切帧；尾部不足一帧的字节丢弃（WS 分片可能错位）。"""
    for offset in range(0, len(data) // PCM_FRAME_BYTES * PCM_FRAME_BYTES, PCM_FRAME_BYTES):
        yield data[offset : offset + PCM_FRAME_BYTES]


def validate_pcm_payload(data: bytes, *, require_aligned: bool = True) -> None:
    """校验一段 PCM 上行负载。违反契约抛 :class:`AudioContractError`。"""
    if not isinstance(data, (bytes, bytearray)):
        raise AudioContractError(f"PCM 负载必须是 bytes，收到 {type(data).__name__}")
    if not data:
        raise AudioContractError("PCM 负载为空")
    if require_aligned and len(data) % PCM_FRAME_BYTES != 0:
        raise AudioContractError(
            f"PCM 负载长度 {len(data)} 不是 {PCM_FRAME_BYTES} 字节（20ms 帧）的整数倍"
        )


@dataclass(slots=True)
class AudioChunk:
    """内部音频数据块：一路音频分片的统一容器。

    generation_id / turn_id 用于跨轮次取消后拒绝迟到分片（评审 §3.2）。
    seq 为采集侧单调帧序号，timestamp_ms 为采集时刻（单调时钟）。
    """

    data: bytes
    format: AudioFormat = AudioFormat.PCM16_16K_MONO
    sample_rate: int = PCM_SAMPLE_RATE
    generation_id: int | None = None
    turn_id: int | None = None
    seq: int = 0
    timestamp_ms: int = field(default_factory=now_ms)
    #: 编码元数据（如原始采样率、编码器、情感标签），观测层与解码层据此溯源
    metadata: dict[str, Any] = field(default_factory=dict)

    def n_frames(self) -> int:
        if self.format is not AudioFormat.PCM16_16K_MONO:
            return 0
        return len(self.data) // PCM_FRAME_BYTES

    def is_frame_aligned(self) -> bool:
        return self.format is AudioFormat.PCM16_16K_MONO and len(self.data) % PCM_FRAME_BYTES == 0

    def iter_frames(self) -> Iterator[bytes]:
        if self.format is not AudioFormat.PCM16_16K_MONO:
            raise AudioContractError(f"{self.format.value} 不是帧对齐的 PCM 格式")
        yield from iter_frames(self.data)

    def to_float32_frames(self) -> np.ndarray:
        """转 (n_frames, 320) float32，值域 [-1, 1]。喂 put_audio_frame 前必须走这里。"""
        samples = self.to_int16_samples()
        total = len(samples) // PCM_FRAME_SAMPLES
        if total == 0:
            return np.empty((0, PCM_FRAME_SAMPLES), dtype=np.float32)
        return (
            samples[: total * PCM_FRAME_SAMPLES]
            .reshape(total, PCM_FRAME_SAMPLES)
            .astype(np.float32)
            / 32768.0
        )

    def to_int16_samples(self) -> np.ndarray:
        if self.format is not AudioFormat.PCM16_16K_MONO:
            raise AudioContractError(f"{self.format.value} 不能直接按 int16 解释")
        return np.frombuffer(self.data, dtype=np.int16)

    def to_wav_container(self) -> bytes:
        """包成 16kHz/16-bit/单声道 WAV 容器（LiveTalking /humanaudio 降级路径）。"""
        if self.format is AudioFormat.PCM16_16K_MONO:
            pcm = self.data
        else:
            raise AudioContractError(f"{self.format.value} 不能直接包成 WAV")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(PCM_CHANNELS)
            wf.setsampwidth(PCM_SAMPLE_WIDTH)
            wf.setframerate(PCM_SAMPLE_RATE)
            wf.writeframes(pcm)
        return buf.getvalue()


class PcmAccumulator:
    """跨消息缓冲：上游分片边界不保证与 640 字节帧对齐时，拼帧后产出完整 AudioChunk。"""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._seq = 0

    def feed(self, data: bytes, *, generation_id: int | None = None,
             turn_id: int | None = None, timestamp_ms: int | None = None) -> Iterator[AudioChunk]:
        self._buffer.extend(data)
        complete = len(self._buffer) // PCM_FRAME_BYTES * PCM_FRAME_BYTES
        while complete >= PCM_FRAME_BYTES:
            frame = bytes(self._buffer[:PCM_FRAME_BYTES])
            del self._buffer[:PCM_FRAME_BYTES]
            complete -= PCM_FRAME_BYTES
            yield AudioChunk(
                data=frame,
                generation_id=generation_id,
                turn_id=turn_id,
                seq=self._seq,
                timestamp_ms=timestamp_ms if timestamp_ms is not None else now_ms(),
            )
            self._seq += 1

    def reset(self) -> None:
        self._buffer.clear()
