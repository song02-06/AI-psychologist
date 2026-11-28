"""流式 VAD：在新 PCM 上行链路上运行（评审 v1.1 §3.4，P0）。

评审结论：旧 ``vc_audio_chunk`` 路径无前端供血，VAD 必须建在新建的
16kHz/16-bit/20ms PCM 上行链路上。本模块：

- 帧级判活（FrameVad 协议）与状态机分离：判活后端可换（能量 / WebRTC VAD），
  状态机（起止点、hangover、最长语句、语义判停）与后端无关；
- 时间全部以「帧数 × 20ms」推进，不依赖墙钟 —— 测试与重放完全确定；
- 语义判停与语音活动检测分开（评审 §3.4：保留抢话与短暂停顿的区分）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Protocol

import numpy as np

from mindbridge.contracts.audio import (
    AudioChunk,
    PCM_FRAME_MS,
    now_ms,
)


class VadEventKind(str, Enum):
    SPEECH_START = "speech_start"
    SPEECH_END = "speech_end"


@dataclass(slots=True)
class VadEvent:
    kind: VadEventKind
    seq: int                    # 事件发生的帧序号（采集侧单调）
    ts_ms: int                  # 事件时刻（单调时钟毫秒）
    rms_db: float
    duration_ms: int = 0        # SPEECH_END 时为整段语音时长


class FrameVad(Protocol):
    """帧级判活：输入一帧 320 样本，输出是否语音。"""

    def is_speech(self, frame: np.ndarray) -> bool: ...


# ─── 判活后端 ────────────────────────────────────────────────────────────

def rms_db(frame: np.ndarray) -> float:
    """一帧的 RMS 能量（dBFS）；空帧/静音帧返回 -100。"""
    if frame.size == 0:
        return -100.0
    rms = float(np.sqrt(np.mean(np.square(frame.astype(np.float64)))))
    if rms < 1e-9:
        return -100.0
    return 20.0 * math.log10(rms / 32768.0)


def zero_crossing_rate(frame: np.ndarray) -> float:
    """过零率（0~1），浊音显著低于噪声。"""
    if frame.size < 2:
        return 0.0
    signs = np.signbit(frame).astype(np.int8)
    return float(np.mean(np.abs(np.diff(signs))))


class EnergyVad(FrameVad):
    """自适应噪声底能量判活：纯 numpy、无外部依赖，默认后端。

    噪声底用静音帧能量的指数滑动平均跟踪；判活条件 = 当前帧能量高于
    max(噪声底 + margin, 绝对阈值)。安静环境下（无噪声数据）由绝对阈值兜底。
    """

    def __init__(
        self,
        *,
        noise_floor_db: float = -60.0,
        margin_db: float = 10.0,
        absolute_threshold_db: float = -45.0,
        noise_ema: float = 0.05,
        max_noise_db: float = -40.0,   # 噪声底更新上限：防止说话中把底拉高
    ) -> None:
        self._floor = noise_floor_db
        self._margin = margin_db
        self._abs = absolute_threshold_db
        self._ema = noise_ema
        self._max_floor = max_noise_db

    def is_speech(self, frame: np.ndarray) -> bool:
        db = rms_db(frame)
        threshold = max(min(self._floor + self._margin, self._max_floor + self._margin),
                        self._abs)
        if db >= threshold:
            return True
        # 只有低于绝对阈值时才更新噪声底（判为静的帧才能标定噪声）
        if db < self._abs:
            self._floor += self._ema * (db - self._floor)
        return False

    @property
    def noise_floor_db(self) -> float:
        return self._floor


class WebRtcFrameVad(FrameVad):
    """webrtcvad 包装（可选后端）：aggressiveness 0~3，越大越保守。

    webrtcvad 不是 MindBridge 的硬依赖：仅当两侧环境安装了 ``webrtcvad``
    （如 webrtcvad-wheel）时才可用，否则抛 ImportError，由调用方回退 EnergyVad。
    """

    def __init__(self, aggressiveness: int = 2) -> None:
        import webrtcvad  # noqa: PLC0415  可选依赖，按需导入

        self._vad = webrtcvad.Vad(aggressiveness)

    def is_speech(self, frame: np.ndarray) -> bool:
        # webrtcvad 需要 16kHz/16-bit 原始字节，长度任意
        return self._vad.is_speech(frame.astype(np.int16).tobytes(), 16000)


def make_default_frame_vad(*, prefer_webrtc: bool = True) -> FrameVad:
    """按可用性选择后端：优先 webrtcvad，失败回退纯能量后端。"""
    if prefer_webrtc:
        try:
            return WebRtcFrameVad()
        except ImportError:
            pass
    return EnergyVad()


# ─── 状态机 ──────────────────────────────────────────────────────────────

@dataclass(slots=True)
class VadPolicy:
    """参数全部以毫秒定义，状态机内部换算成帧数（20ms/帧）。"""

    start_ms: int = 60            # 连续语音帧超过该时长才确认开口（抗短噪声）
    end_silence_ms: int = 800     # 开口后静音超过该时长判定说完（语义判停再叠加）
    max_utterance_ms: int = 15_000  # 单段语音上限，强制切段（防状态卡死）


class _StreamingVadState(str, Enum):
    SILENCE = "silence"
    SPEECH = "speech"


class StreamingVad:
    """逐帧推进的语音活动状态机。

    事件产出写入 ``events`` 列表（新事件追加在尾部），调用方自行消费；
    也可注册 ``on_event`` 回调（同步）。帧序号从 0 单调递增，重放时 reset。
    """

    def __init__(
        self,
        frame_vad: FrameVad | None = None,
        policy: VadPolicy | None = None,
        on_event: Callable[[VadEvent], None] | None = None,
    ) -> None:
        self._vad = frame_vad or EnergyVad()
        self._policy = policy or VadPolicy()
        self._on_event = on_event
        self.events: list[VadEvent] = []
        self._state = _StreamingVadState.SILENCE
        self._seq = 0
        self._speech_run = 0        # 连续语音帧数（当前段）
        self._silence_run = 0       # 开口后的连续静音帧数
        self._speech_start_seq = 0
        self._speech_start_ts = 0
        self._speech_frames_total = 0

    @property
    def state(self) -> _StreamingVadState:
        return self._state

    def reset(self) -> None:
        self._state = _StreamingVadState.SILENCE
        self._seq = 0
        self._speech_run = 0
        self._silence_run = 0
        self._speech_frames_total = 0
        self.events.clear()

    def _emit(self, event: VadEvent) -> None:
        self.events.append(event)
        if self._on_event is not None:
            self._on_event(event)

    def feed_chunk(self, chunk: AudioChunk) -> list[VadEvent]:
        """吃入一个（帧对齐的）PCM chunk，返回本次新产生的事件。"""
        before = len(self.events)
        for frame in chunk.iter_frames():
            self.feed_frame(np.frombuffer(frame, dtype=np.int16).astype(np.float32))
        return self.events[before:]

    def feed_frame(self, frame: np.ndarray) -> None:
        speech = self._vad.is_speech(frame)
        db = rms_db(frame)
        self._seq += 1

        if self._state is _StreamingVadState.SILENCE:
            if speech:
                self._speech_run += 1
                self._silence_run = 0
                if self._speech_run == self._policy.start_ms // PCM_FRAME_MS:
                    self._state = _StreamingVadState.SPEECH
                    self._speech_start_seq = self._seq - self._speech_run + 1
                    self._speech_start_ts = now_ms()
                    self._speech_frames_total = self._speech_run
                    self._emit(VadEvent(
                        kind=VadEventKind.SPEECH_START,
                        seq=self._speech_start_seq,
                        ts_ms=self._speech_start_ts,
                        rms_db=db,
                    ))
            else:
                self._speech_run = 0
            return

        # SPEECH 状态
        self._speech_frames_total += 1
        if speech:
            self._silence_run = 0
            return
        self._silence_run += 1
        end_ms = self._silence_run * PCM_FRAME_MS
        forced = (self._speech_frames_total * PCM_FRAME_MS) >= self._policy.max_utterance_ms
        if end_ms >= self._policy.end_silence_ms or forced:
            self._finish_speech(forced=forced, end_db=db)

    def _finish_speech(self, *, forced: bool, end_db: float) -> None:
        end_seq = self._seq
        duration_ms = self._speech_frames_total * PCM_FRAME_MS
        self._emit(VadEvent(
            kind=VadEventKind.SPEECH_END,
            seq=end_seq,
            ts_ms=now_ms(),
            rms_db=end_db,
            duration_ms=duration_ms,
        ))
        self._state = _StreamingVadState.SILENCE
        self._speech_run = 0
        self._silence_run = 0
        self._speech_frames_total = 0


@dataclass(slots=True)
class SemanticPausePolicy:
    """语义判停（与 VAD 分开设计）：VAD 判停后需再确认的静音时长。

    用于区分「抢话」（用户在数字人播报中开口，应立即打断）与
    「短暂停顿」（用户自己说话中的换气），初值 300ms，实测调整。
    """

    confirm_ms: int = 300
    min_speech_ms: int = 300        # 有效语音最短时长，过滤咳嗽/单音节噪声
