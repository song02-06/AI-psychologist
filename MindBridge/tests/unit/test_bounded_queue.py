"""有界队列/渲染背压测试（评审 v1.1 §3.7，P1：背压必做）。"""

import numpy as np
import pytest

from mindbridge.contracts.audio import AudioChunk
from mindbridge.core.bounded_queue import BoundedAudioQueue


def pcm_chunk(n_frames: int, *, generation_id: int | None = 1,
              turn_id: int | None = 1, seq: int = 0, amp: float = 0.3) -> AudioChunk:
    """n 帧 440Hz 正弦（有声）PCM chunk。amp=0 生成静音。"""
    t = np.arange(320 * n_frames) / 16000
    wave = (amp * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
    return AudioChunk(
        data=wave.tobytes(), generation_id=generation_id,
        turn_id=turn_id, seq=seq,
    )


def test_queue_prefers_dropping_silence():
    """软上限：先丢静音帧（评审 §3.7 丢弃策略）。"""
    q = BoundedAudioQueue(prebuffer_ms=200, hard_cap_ms=2000)   # 软上限 10 帧
    # 6 帧静音 + 6 帧有声 → 12 帧 > 10 帧软上限 → 丢 2 帧静音
    q.put(pcm_chunk(6, amp=0.0))
    dropped = q.put(pcm_chunk(6, amp=0.3))
    assert dropped == 2
    assert q.stats.dropped_silence == 2
    assert q.stats.dropped_overflow == 0
    assert len(q) == 10
    # 队列中剩余帧：4 静音 + 6 有声
    remaining = []
    while (frame := q.pop_frame()) is not None:
        remaining.append(frame.is_silence)
    assert remaining.count(True) == 4
    assert remaining.count(False) == 6


def test_queue_drops_stale_generation_before_current_speech():
    """软上限：旧 generation 的有声帧先于当前 generation 被丢（评审 §3.7）。"""
    q = BoundedAudioQueue(prebuffer_ms=200, hard_cap_ms=2000)
    q.put(pcm_chunk(8, generation_id=1))       # 旧 generation 有声
    dropped = q.put(pcm_chunk(4, generation_id=2))  # 当前 generation
    assert dropped == 2
    assert q.stats.dropped_stale_generation == 2
    remaining = []
    while (frame := q.pop_frame()) is not None:
        remaining.append(frame.generation_id)
    assert remaining.count(1) == 6
    assert remaining.count(2) == 4


def test_hard_cap_drops_oldest_with_counting():
    """超载时丢最老帧且全部计数（观测层可见背压发生）。

    30 帧有声超硬上限 20 帧 → 压到 20；队列里全是当前 generation 有声帧，
    无静音/旧代帧可丢 → 继续压到软上限 10 帧，丢帧全部计 overflow。
    """
    q = BoundedAudioQueue(prebuffer_ms=200, hard_cap_ms=400)
    dropped = q.put(pcm_chunk(30, amp=0.3))
    assert dropped == 20
    assert q.stats.dropped_overflow == 20
    assert len(q) == 10


def test_drain_generation_removes_only_target():
    """打断急停：只清除被取消 generation 的帧（评审 §3.7：主动丢弃）。"""
    q = BoundedAudioQueue(prebuffer_ms=400, hard_cap_ms=2000)
    q.put(pcm_chunk(5, generation_id=1))
    q.put(pcm_chunk(5, generation_id=2))
    removed = q.drain_generation(1)
    assert removed == 5
    assert q.stats.drained_on_cancel == 5
    remaining = []
    while (frame := q.pop_frame()) is not None:
        remaining.append(frame.generation_id)
    assert remaining == [2] * 5


def test_clear_drains_all():
    q = BoundedAudioQueue()
    q.put(pcm_chunk(3))
    assert q.clear() == 3
    assert len(q) == 0


def test_rejects_misaligned_tail():
    """尾帧不足 640 字节按坏数据拒绝并计数。"""
    q = BoundedAudioQueue()
    dropped = q.put(AudioChunk(data=b"\x00" * (640 + 300)))
    assert dropped == 1
    assert q.stats.rejected_bad_frame == 1
    assert len(q) == 1


def test_pop_delivered_counter():
    q = BoundedAudioQueue()
    q.put(pcm_chunk(2))
    assert q.pop_frame() is not None
    assert q.stats.delivered == 1


def test_frame_seq_advances_within_chunk():
    """多帧 chunk 内 seq 逐帧递增（观测层按 seq 对齐）。"""
    q = BoundedAudioQueue()
    q.put(pcm_chunk(3, seq=10))
    seqs = []
    while (frame := q.pop_frame()) is not None:
        seqs.append(frame.seq)
    assert seqs == [10, 11, 12]


def test_invalid_config_rejected():
    with pytest.raises(ValueError):
        BoundedAudioQueue(prebuffer_ms=2000, hard_cap_ms=400)
