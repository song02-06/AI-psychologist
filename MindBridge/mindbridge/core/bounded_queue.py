"""渲染背压：有界音频队列（评审 v1.1 §3.7，P1——从可选升级为必做）。

评审结论：实时系统必须预防队列无限增长——音频按 20ms 帧入队（等效 50fps）、
渲染消费不及 50fps 时积压会持续扩大。丢弃策略分级：

1. 超软上限（prebuffer）：优先丢**静音帧**，再丢**非当前 generation 的帧**；
2. 超硬上限（hard cap）：丢最老帧（不可避免时，计数上报）；
3. 打断：``drain_generation`` 立即清除被取消 generation 的全部帧
   （评审 §3.7：取消旧 generation 的音频应主动丢弃）。

「不能任意丢弃正常回复的有声 PCM」通过策略 1 的优先级保证；静音帧可合理
丢弃（LiveTalking 侧可重复静音底板帧），丢帧全部计数供观测层统计。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from mindbridge.contracts.audio import AudioChunk, AudioContractError, PCM_FRAME_MS, now_ms
from mindbridge.core.vad import rms_db


@dataclass(slots=True)
class QueuedFrame:
    """队列中单帧（640 字节 / 20ms）及其元数据。"""

    data: bytes
    generation_id: int | None
    turn_id: int | None
    seq: int
    ts_ms: int
    rms_db: float
    is_silence: bool


@dataclass(slots=True)
class QueueStats:
    """背压统计：所有丢弃都有原因记录（观测层据此判断是否需要降级）。"""

    delivered: int = 0
    dropped_silence: int = 0
    dropped_overflow: int = 0            # 硬上限触发，丢最老帧
    dropped_stale_generation: int = 0    # 非当前 generation 被挤掉
    drained_on_cancel: int = 0           # 打断时主动清除
    rejected_bad_frame: int = 0          # 帧未对齐/超长等坏数据

    def total_dropped(self) -> int:
        return (
            self.dropped_silence
            + self.dropped_overflow
            + self.dropped_stale_generation
            + self.drained_on_cancel
            + self.rejected_bad_frame
        )


class BoundedAudioQueue:
    """固定帧长（20ms/640B）的有界音频队列。

    ``prebuffer_ms`` 为软上限（评审建议初始 200~500ms，取 400ms），
    ``hard_cap_ms`` 为硬上限。帧长换算：1 帧 = 20ms，帧数 = ms / 20。
    """

    def __init__(
        self,
        *,
        prebuffer_ms: int = 400,
        hard_cap_ms: int = 2000,
        silence_threshold_db: float = -40.0,
    ) -> None:
        if hard_cap_ms < prebuffer_ms:
            raise ValueError("hard_cap_ms 必须 ≥ prebuffer_ms")
        self.prebuffer_frames = prebuffer_ms // PCM_FRAME_MS
        self.hard_cap_frames = hard_cap_ms // PCM_FRAME_MS
        self.silence_threshold_db = silence_threshold_db
        self._frames: deque[QueuedFrame] = deque()
        self.stats = QueueStats()

    def put(self, chunk: AudioChunk) -> int:
        """入队一个 chunk，返回被拒绝/丢弃的总帧数。

        跨 chunk 长度不限（内部切帧）；尾帧不足 640 字节按坏数据拒绝。
        """
        dropped = 0
        for frame_index, frame_bytes in enumerate(chunk.iter_frames()):
            dropped += self._put_frame(frame_bytes, chunk, frame_index)
        # 尾帧不完整（协议要求帧对齐；PcmAccumulator 已负责拼帧，这里是兜底）
        tail = len(chunk.data) % 640
        if tail:
            self.stats.rejected_bad_frame += 1
            dropped += 1
        return dropped

    def _put_frame(self, frame_bytes: bytes, chunk: AudioChunk, frame_index: int) -> int:
        dropped = 0
        samples = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32)
        db = rms_db(samples)
        frame = QueuedFrame(
            data=frame_bytes,
            generation_id=chunk.generation_id,
            turn_id=chunk.turn_id,
            seq=chunk.seq + frame_index,
            ts_ms=chunk.timestamp_ms if chunk.timestamp_ms else now_ms(),
            rms_db=db,
            is_silence=db < self.silence_threshold_db,
        )
        self._frames.append(frame)

        # 硬上限：丢最老帧（计数，观测层可见）
        while len(self._frames) > self.hard_cap_frames:
            self._frames.popleft()
            self.stats.dropped_overflow += 1
            dropped += 1

        # 软上限：先静音，再非当前 generation，最后才丢正常有声帧
        current_gen = chunk.generation_id
        while len(self._frames) > self.prebuffer_frames:
            victim = self._find_victim(current_gen)
            if victim is None:
                break
            self._frames.remove(victim)
            dropped += 1
        return dropped

    def _find_victim(self, current_generation: int | None) -> QueuedFrame | None:
        for frame in self._frames:
            if frame.is_silence:
                self.stats.dropped_silence += 1
                return frame
        for frame in self._frames:
            if frame.generation_id is not None and frame.generation_id != current_generation:
                self.stats.dropped_stale_generation += 1
                return frame
        # 全是当前 generation 的有声帧：宁丢最老也不压死渲染，但必须计数
        if self._frames:
            self.stats.dropped_overflow += 1
            return self._frames[0]
        return None

    def pop_frame(self) -> QueuedFrame | None:
        if not self._frames:
            return None
        frame = self._frames.popleft()
        self.stats.delivered += 1
        return frame

    def drain_generation(self, generation_id: int | None) -> int:
        """打断急停：立即清除该 generation 的全部帧（None 表示清全部）。"""
        before = len(self._frames)
        if generation_id is None:
            self._frames.clear()
        else:
            self._frames = deque(
                f for f in self._frames if f.generation_id != generation_id
            )
        removed = before - len(self._frames)
        self.stats.drained_on_cancel += removed
        return removed

    def clear(self) -> int:
        removed = len(self._frames)
        self._frames.clear()
        self.stats.drained_on_cancel += removed
        return removed

    def total_ms(self) -> int:
        return len(self._frames) * PCM_FRAME_MS

    def __len__(self) -> int:
        return len(self._frames)


def check_frame_alignment(chunk: AudioChunk) -> None:
    """入队前协议校验：非 PCM 或帧未对齐直接拒绝（不吞坏数据）。"""
    if not chunk.is_frame_aligned():
        raise AudioContractError(
            f"音频块不是帧对齐的 16k/16bit/单声道 PCM（len={len(chunk.data)}）"
        )
