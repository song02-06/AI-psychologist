"""LiveTalkingOutputSink 单元测试（评审 v1.1 §3.5 下行通路 / §3.2 打断清空 / §3.9 降级）。

策略：WS 传输用 monkeypatch 注入假 ``websockets.connect``；codec 注入假解码器；
client 用记录型假实现。断言真实字节/帧数/状态迁移，不依赖 A2 的 codec 实现。
"""

import asyncio
import time

import pytest

from mindbridge.adapters.livetalking import avatar_sink
from mindbridge.contracts.audio import AudioChunk, AudioContractError, AudioFormat
from mindbridge.contracts.session import RenderSessionStatus, SessionBinding


# ─── 测试替身 ──────────────────────────────────────────────────────────────


class FakeWS:
    """假 WebSocket 连接：记录发送的帧字节。"""

    def __init__(self, uri: str) -> None:
        self.uri = uri
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        pass


class FakeClient:
    """记录型假 LiveTalkingClient。"""

    def __init__(self, interrupt_delay: float = 0.0) -> None:
        self.pushed: list[tuple[str, str, bytes]] = []
        self.interrupt_calls: list[str] = []
        self.audiotype_calls: list[tuple[str, str]] = []
        self.close_calls = 0
        self._interrupt_delay = interrupt_delay

    async def push_audio(self, session_id: str, audio_bytes: bytes, filename: str = "chunk.wav") -> None:
        self.pushed.append((session_id, filename, audio_bytes))

    async def interrupt(self, session_id: str) -> None:
        if self._interrupt_delay:
            await asyncio.sleep(self._interrupt_delay)
        self.interrupt_calls.append(session_id)

    async def set_audiotype(self, session_id: str, audiotype: str) -> None:
        self.audiotype_calls.append((session_id, audiotype))

    async def close(self) -> None:
        self.close_calls += 1


# ─── 工具 ──────────────────────────────────────────────────────────────────


def _pcm_chunk(seed: int, generation_id: int | None = None) -> AudioChunk:
    """生成一帧（640B）内容可区分的 PCM 块。"""
    frame = (seed % 65536).to_bytes(2, "little") * 320
    return AudioChunk(data=frame, generation_id=generation_id, seq=seed)


def _active_binding(sid: str = "s1") -> SessionBinding:
    binding = SessionBinding(user_id="u1", conversation_id=1, client_sid="cs1")
    binding.bind_render_session(sid, owner_user_id="u1")
    binding.confirm_active()
    return binding


def _unbound_binding() -> SessionBinding:
    return SessionBinding(user_id="u1", conversation_id=1, client_sid="cs1")


async def _wait_for(predicate, timeout_s: float = 3.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")


def _make_sink(client: FakeClient, codec_decode=None) -> avatar_sink.LiveTalkingOutputSink:
    return avatar_sink.LiveTalkingOutputSink(
        "http://live.test", "ws://live.test", client=client, codec_decode=codec_decode
    )


# ─── 主路径：入队 → WS 按帧消费 ────────────────────────────────────────────


def test_pcm_enqueue_ws_consume(monkeypatch):
    """评审 §3.5：PCM16 入有界队列，后台协程按帧推到 WS，帧字节原样交付。"""
    fakes: dict = {}

    async def fake_connect(uri: str, **kwargs):
        fake_ws = FakeWS(uri)
        fakes["ws"] = fake_ws
        return fake_ws

    async def scenario():
        monkeypatch.setattr(avatar_sink.websockets, "connect", fake_connect)
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        frames = [_pcm_chunk(i, generation_id=10) for i in (1, 2, 3)]
        for chunk in frames:
            await sink.send_audio_chunk(chunk)
        await _wait_for(lambda: "ws" in fakes and len(fakes["ws"].sent) == 3)
        assert fakes["ws"].uri == "ws://live.test/ws/audio/s1"
        assert fakes["ws"].sent == [c.data for c in frames]
        assert len(sink._queue) == 0
        assert sink._queue.stats.delivered == 3
        await sink.close()

    asyncio.run(scenario())


def test_ws_send_failure_reconnects_once(monkeypatch):
    """评审 §3.9：第一次发送失败后重连一次，第二次连接成功则继续 WS 投递。"""
    attempts: list = []
    fakes: dict = {}

    async def fake_connect(uri: str, **kwargs):
        attempts.append(uri)
        if len(attempts) == 1:
            raise OSError("connection refused")
        fake_ws = FakeWS(uri)
        fakes["ws"] = fake_ws
        return fake_ws

    async def scenario():
        monkeypatch.setattr(avatar_sink.websockets, "connect", fake_connect)
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(_pcm_chunk(1, generation_id=10))
        await _wait_for(lambda: "ws" in fakes and len(fakes["ws"].sent) == 1)
        assert len(attempts) == 2  # 首次 + 重连一次
        assert not sink._degraded
        assert sink._binding.status is RenderSessionStatus.ACTIVE
        await sink.close()

    asyncio.run(scenario())


# ─── 打断清空 ──────────────────────────────────────────────────────────────


def test_interrupt_drains_generation_and_notifies_server():
    """评审 §3.2：打断清掉被取消 generation 的帧、保留新轮次，并通知渲染端。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        # 白盒入队（不经 send_audio_chunk，避免后台协程抢跑造成竞态）
        sink._queue.put(_pcm_chunk(1, generation_id=1))
        sink._queue.put(_pcm_chunk(2, generation_id=1))
        sink._queue.put(_pcm_chunk(3, generation_id=1))
        sink._queue.put(_pcm_chunk(4, generation_id=2))
        sink._queue.put(_pcm_chunk(5, generation_id=2))
        await sink.interrupt(generation_id=1, reason="user_interrupt")
        assert client.interrupt_calls == ["s1"]
        assert len(sink._queue) == 2
        assert all(f.generation_id == 2 for f in sink._queue._frames)
        assert sink._queue.stats.drained_on_cancel == 3
        await sink.close()

    asyncio.run(scenario())


def test_interrupt_none_clears_everything():
    """打断不携带 generation 时（全清）队列一帧不剩。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        sink._queue.put(_pcm_chunk(1, generation_id=1))
        sink._queue.put(_pcm_chunk(2, generation_id=2))
        await sink.interrupt(generation_id=None)
        assert len(sink._queue) == 0
        assert client.interrupt_calls == ["s1"]
        await sink.close()

    asyncio.run(scenario())


def test_interrupt_filters_http_buffer_by_generation():
    """评审 §3.2：HTTP 降级缓冲也按 generation 过滤，旧轮次音频不得泄漏。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_unbound_binding())  # 无会话 → 不发起网络调用
        from mindbridge.core.bounded_queue import QueuedFrame

        def frame(seed: int, gid: int) -> QueuedFrame:
            return QueuedFrame(
                data=_pcm_chunk(seed).data, generation_id=gid, turn_id=1,
                seq=seed, ts_ms=0, rms_db=-100.0, is_silence=True,
            )

        sink._http_buffer = [frame(1, 1), frame(2, 2), frame(3, 1)]
        await sink.interrupt(generation_id=1)
        assert [f.generation_id for f in sink._http_buffer] == [2]
        assert client.interrupt_calls == []  # 无 lt_sessionid 时不打扰渲染端
        await sink.close()

    asyncio.run(scenario())


def test_interrupt_network_timeout_does_not_block():
    """评审 §3.2：渲染端网络返回超时即放弃，打断总耗时有上界。"""

    async def scenario():
        client = FakeClient(interrupt_delay=10.0)
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        t0 = time.monotonic()
        await sink.interrupt(generation_id=None, reason="user_interrupt")
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0
        await sink.close()

    asyncio.run(scenario())


def test_interrupt_clears_codec_buffer():
    """打断清除同 generation 的 MP3 缓冲：flush 不再产生迟到的 HTTP 投递。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client, codec_decode=lambda data, fmt: b"\x00" * 640)
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(
            AudioChunk(data=b"mp3", format=AudioFormat.MP3, generation_id=1)
        )
        await sink.interrupt(generation_id=1)
        await sink.flush()
        assert client.pushed == []  # 缓冲已清，没有迟到投递
        assert client.interrupt_calls == ["s1"]
        await sink.close()

    asyncio.run(scenario())


# ─── MP3/WAV 编码缓冲 ──────────────────────────────────────────────────────


def test_mp3_flush_decodes_and_pushes_once():
    """评审 §3.5：MP3 块缓冲，flush 时一次解码、一次 /humanaudio 投递。"""
    decode_calls: list = []

    def fake_decode(data: bytes, fmt: AudioFormat) -> bytes:
        decode_calls.append((data, fmt))
        return b"\x00" * 640 * 2  # 2 帧 PCM16

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client, codec_decode=fake_decode)
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(AudioChunk(data=b"mp3a", format=AudioFormat.MP3, generation_id=7))
        await sink.send_audio_chunk(AudioChunk(data=b"mp3b", format=AudioFormat.MP3, generation_id=7))
        await sink.flush()
        assert decode_calls == [(b"mp3amp3b", AudioFormat.MP3)]
        expected_wav = AudioChunk(data=b"\x00" * 640 * 2).to_wav_container()
        assert client.pushed == [("s1", "chunk.wav", expected_wav)]
        await sink.flush()  # 缓冲已空，不再重复投递
        assert len(client.pushed) == 1
        await sink.close()

    asyncio.run(scenario())


def test_mp3_flush_without_codec_raises():
    """未配置 codec_decode 时 flush 必须显式报错，而不是静默丢音频。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client, codec_decode=None)
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(AudioChunk(data=b"mp3", format=AudioFormat.MP3))
        with pytest.raises(RuntimeError, match="codec_decode"):
            await sink.flush()
        await sink.close()

    asyncio.run(scenario())


def test_mixed_codec_formats_rejected():
    """同一次 flush 内混入 MP3 与 WAV 块违反契约，直接拒绝。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client, codec_decode=lambda data, fmt: b"")
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(AudioChunk(data=b"m", format=AudioFormat.MP3))
        with pytest.raises(AudioContractError, match="格式必须一致"):
            await sink.send_audio_chunk(AudioChunk(data=b"w", format=AudioFormat.WAV))
        await sink.close()

    asyncio.run(scenario())


def test_unaligned_pcm_rejected():
    """非 640B 对齐的 PCM 块违反上行契约，入队前拒绝。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        with pytest.raises(AudioContractError, match="帧对齐"):
            await sink.send_audio_chunk(AudioChunk(data=b"\x00" * 700))
        await sink.close()

    asyncio.run(scenario())


# ─── 降级路径 ──────────────────────────────────────────────────────────────


def test_ws_failure_degrades_to_http(monkeypatch):
    """评审 §3.9：WS 建连两次失败 → 状态 DEGRADED，队列帧转 HTTP /humanaudio。"""

    async def fake_connect(uri: str, **kwargs):
        raise OSError("connection refused")

    async def scenario():
        monkeypatch.setattr(avatar_sink.websockets, "connect", fake_connect)
        client = FakeClient()
        sink = _make_sink(client)
        binding = _active_binding()
        await sink.bind_render_session(binding)
        chunk = _pcm_chunk(1, generation_id=10)
        await sink.send_audio_chunk(chunk)
        await _wait_for(lambda: len(client.pushed) == 1)
        assert sink._degraded
        assert binding.status is RenderSessionStatus.DEGRADED
        assert client.pushed[0][0] == "s1"
        assert client.pushed[0][2] == AudioChunk(data=chunk.data).to_wav_container()
        await sink.close()

    asyncio.run(scenario())


def test_unbound_pcm_waits_in_queue():
    """未绑定（无 lt_sessionid）无会话可投：帧留在有界队列等待绑定，不发无效请求。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_unbound_binding())
        c1 = _pcm_chunk(1, generation_id=1)
        c2 = _pcm_chunk(2, generation_id=1)
        await sink.send_audio_chunk(c1)
        await sink.send_audio_chunk(c2)
        await asyncio.sleep(0.1)  # 给 feed 循环执行机会
        assert len(sink._queue) == 2  # 帧未被消费（无目标会话）
        assert client.pushed == []    # 未向 /humanaudio 发无效 sessionid
        await sink.close()

    asyncio.run(scenario())


def test_rebind_new_session_resets_degraded(monkeypatch):
    """换绑新 lt_sessionid 复位降级状态：新会话重新尝试 WS。"""
    fakes: dict = {}

    async def fake_connect(uri: str, **kwargs):
        fakes.setdefault("uris", []).append(uri)
        if len(fakes["uris"]) < 3:
            raise OSError("refused")
        ws = FakeWS(uri)
        fakes["ws"] = ws
        return ws

    async def scenario():
        monkeypatch.setattr(avatar_sink.websockets, "connect", fake_connect)
        client = FakeClient()
        sink = _make_sink(client)
        binding1 = _active_binding("s1")
        await sink.bind_render_session(binding1)
        await sink.send_audio_chunk(_pcm_chunk(1, generation_id=1))
        await _wait_for(lambda: sink._degraded)
        assert binding1.status is RenderSessionStatus.DEGRADED

        binding2 = _active_binding("s2")
        await sink.bind_render_session(binding2)
        assert not sink._degraded
        await sink.send_audio_chunk(_pcm_chunk(2, generation_id=2))
        await _wait_for(lambda: "ws" in fakes and len(fakes["ws"].sent) == 1)
        assert fakes["ws"].uri == "ws://live.test/ws/audio/s2"
        await sink.close()

    asyncio.run(scenario())


# ─── 姿态切换 ──────────────────────────────────────────────────────────────


def test_set_emotion_state():
    """行为指令的 avatar_audiotype 透传为 set_audiotype；None/未绑定时无副作用。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        await sink.set_emotion_state({"avatar_audiotype": "smile"})
        assert client.audiotype_calls == [("s1", "smile")]
        await sink.set_emotion_state({"avatar_audiotype": None})
        assert client.audiotype_calls == [("s1", "smile")]  # 不切换
        await sink.close()

    asyncio.run(scenario())


def test_set_emotion_state_unbound_noop():
    """未绑定会话时姿态切换不发起网络调用。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_unbound_binding())
        await sink.set_emotion_state({"avatar_audiotype": "smile"})
        assert client.audiotype_calls == []
        await sink.close()

    asyncio.run(scenario())


# ─── 生命周期 ──────────────────────────────────────────────────────────────


def test_close_idempotent():
    """close 幂等：第二次调用不重复关闭连接池，后台任务已取消。"""

    async def scenario():
        client = FakeClient()
        sink = _make_sink(client)
        await sink.bind_render_session(_active_binding())
        await sink.send_audio_chunk(_pcm_chunk(1, generation_id=1))
        assert sink._feed_task is not None and not sink._feed_task.done()
        await sink.close()
        await sink.close()
        assert client.close_calls == 1
        assert sink._feed_task.done()
        # 关闭后继续下发不复活任务
        await sink.send_audio_chunk(_pcm_chunk(2, generation_id=2))
        assert client.close_calls == 1

    asyncio.run(scenario())
