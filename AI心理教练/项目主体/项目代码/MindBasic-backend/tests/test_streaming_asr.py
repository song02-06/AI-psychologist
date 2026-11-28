"""全双工流式 ASR 调度器测试（v2改进 Phase 2）。

覆盖：部分转写限频/窗口、语义判停（句子未完结判定）、VAD seq 切片
（预滚 + 尾静音 + 过短过滤）、speech_start/end 生命周期。
转写函数全部注入替身，不依赖真实 SenseVoice。
"""

import asyncio
import math
import struct

import pytest

from app.services.ai_lab import streaming_asr
from app.services.ai_lab.streaming_asr import DuplexAsrSession, slice_turn_pcm


def _pcm_bytes(ms: int, freq: int = 440) -> bytes:
    n_samples = ms // 20 * 320
    t = [i / 16000 for i in range(n_samples)]
    samples = [int(12000 * math.sin(2 * math.pi * freq * x)) for x in t]
    return struct.pack(f"<{len(samples)}h", *samples)


def _silence(ms: int) -> bytes:
    return b"\x00" * (ms // 20 * 640)


class FakeTranscriber:
    def __init__(self) -> None:
        self.calls: list[int] = []  # 每次调用时的窗口字节长度

    def __call__(self, wav_path: str) -> dict:
        import wave
        with wave.open(wav_path, "rb") as wf:
            n = wf.getnframes()
        self.calls.append(n)
        return {"text": "我今天有点累。", "emo": "sad"}


# ─── 切片：VAD 帧序号 → 轮次 PCM ──────────────────────────────────────────

def test_slice_turn_pcm_preroll_and_tail():
    """预滚 200ms + 尾部静音都包含在切片里。"""
    buf = _silence(200) + _pcm_bytes(1000) + _silence(400)  # 共 80 帧
    # SPEECH_START 帧序号 10（200ms 处）；SPEECH_END 帧序号 80（缓冲末尾）
    turn = slice_turn_pcm(buf, start_seq=10, end_seq=80)
    assert turn is not None
    # start_byte=(10-10)*640=0；end_byte=80*640=全缓冲 → 80 帧
    assert len(turn) == 80 * 640
    # 预滚部分（前 200ms 静音）确实被包含
    assert turn[: 10 * 640] == _silence(200)


def test_slice_turn_pcm_rejects_too_short():
    # 语音段仅 120ms（start_seq=10 → end_seq=16）：span < 250ms → 拒绝
    buf = _silence(200) + _pcm_bytes(120) + _silence(800)
    turn = slice_turn_pcm(buf, start_seq=10, end_seq=16)
    assert turn is None


def test_slice_turn_pcm_clamps_to_buffer():
    buf = _pcm_bytes(500)
    turn = slice_turn_pcm(buf, start_seq=2, end_seq=100)
    assert turn is not None
    assert len(turn) == len(buf)  # end 超出缓冲：按缓冲上限切


# ─── 部分转写调度 ──────────────────────────────────────────────────────────

def test_partial_throttled_and_windowed():
    fake = FakeTranscriber()

    async def _run():
        session = DuplexAsrSession(transcribe=fake, on_partial=None)
        session.set_turn_id(7)
        session.speech_start()
        # 不足 600ms 不调度
        session.feed(_pcm_bytes(400))
        assert session._pending is None
        # 满 600ms 触发第一次（窗口=当前缓冲）
        session.feed(_pcm_bytes(300))
        p1 = session._pending
        assert p1 is not None
        # 新增不足 800ms → 不调度（仍是在途的同一个任务）
        session.feed(_pcm_bytes(400))
        assert session._pending is p1
        await _wait_calls(fake, 1)
        # 在途任务完成 + 越过 600ms 启动间隔 → 再补 400ms → 第二次调度
        await asyncio.sleep(0.65)
        session.feed(_pcm_bytes(400))
        await _wait_calls(fake, 2)
        session.speech_end()
        assert not session.is_speech_active()
        await asyncio.sleep(0.05)

    asyncio.run(_run())


async def _wait_calls(fake: FakeTranscriber, n: int, timeout_s: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while len(fake.calls) < n:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"转写调用数 {len(fake.calls)} < {n}（超时）")
        await asyncio.sleep(0.02)


def test_partial_pending_not_replaced_until_done():
    fake = FakeTranscriber()

    async def _run():
        session = DuplexAsrSession(transcribe=fake, on_partial=None)
        session.speech_start()
        session.feed(_pcm_bytes(700))  # 触发调度 → pending 在途
        session.feed(_pcm_bytes(2000))  # 在途期间不再调度（保留最新优先语义由 seq 过滤）
        await _wait_calls(fake, 1)
        assert len(fake.calls) == 1
        session.speech_end()
        await asyncio.sleep(0.05)

    asyncio.run(_run())


def test_sentence_incomplete_semantics():
    fake = FakeTranscriber()
    partials: list[str] = []

    async def on_partial(turn_id, text, emo):
        partials.append(text)

    async def _run():
        session = DuplexAsrSession(transcribe=fake, on_partial=on_partial)
        session.speech_start()
        session.feed(_pcm_bytes(700))
        # 等 executor 结果回流并触发回调
        for _ in range(50):
            await asyncio.sleep(0.02)
            if partials:
                break
        assert partials == ["我今天有点累。"]
        # 句号结尾 → 句子完整，无需延长语义确认
        assert not session.sentence_incomplete()
        session.speech_end()

    asyncio.run(_run())


def test_sentence_incomplete_without_punctuation():
    class OpenEnded(FakeTranscriber):
        def __call__(self, wav_path: str) -> dict:
            return {"text": "我最近总是睡不着", "emo": "sad"}

    async def _run():
        session = DuplexAsrSession(transcribe=OpenEnded(), on_partial=None)
        session.speech_start()
        session.feed(_pcm_bytes(700))
        # 无标点结尾 → 判为未完结（语义判停延长确认窗）
        assert session.sentence_incomplete()
        session.speech_end()
        await asyncio.sleep(0.05)

    asyncio.run(_run())
