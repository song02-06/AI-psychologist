"""SocketIOOutputSink 单元测试（评审 v1.1 §2.2：数字人关闭时的原语音路径）。

异步测试统一写在同步 def 内用 asyncio.run 驱动（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
import base64

from mindbridge.adapters.mindbasic.socketio_sink import SocketIOOutputSink
from mindbridge.contracts.audio import AudioChunk, AudioFormat


class FakeServer:
    """记录 emit 调用的假 AsyncServer（对齐 python-socketio emit(event, data, *, room)）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object, str | None]] = []

    async def emit(self, event: str, data=None, *, room: str | None = None) -> None:
        self.calls.append((event, data, room))


class FakeSession:
    def __init__(self) -> None:
        self.llm_cancelled = False


def test_send_pcm_chunk_emits_vc_tts_chunk_with_restorable_base64():
    """§2.2：PCM chunk 以 base64 下发，事件名/负载/room 与现网 vc_tts_chunk 一致且可还原。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-1")
        data = bytes(range(256)) * 2
        await sink.send_audio_chunk(AudioChunk(data=data, format=AudioFormat.PCM16_16K_MONO))
        event, payload, room = sio.calls[-1]
        assert event == "vc_tts_chunk"
        assert room == "room-1"
        assert payload["format"] == "pcm"
        assert base64.b64decode(payload["data"]) == data

    asyncio.run(run())


def test_send_mp3_chunk_marks_format_mp3():
    """§2.2：MP3 分片沿用现网 format=mp3 语义（老前端按 format 选择播放器）。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-1")
        await sink.send_audio_chunk(AudioChunk(data=b"\xff\xfb\x00", format=AudioFormat.MP3))
        assert sio.calls[-1][1]["format"] == "mp3"

    asyncio.run(run())


def test_interrupt_sets_llm_cancelled_and_emits():
    """§2.2/§3.2：interrupt 置位会话 llm_cancelled（老链路取消开关语义）并通知前端停止。"""
    async def run() -> None:
        sio = FakeServer()
        session = FakeSession()
        sink = SocketIOOutputSink(sio, "room-1", session_provider=lambda: session)
        await sink.interrupt(generation_id=7, reason="user_interrupt")
        assert session.llm_cancelled is True
        assert sio.calls[-1][0] == "vc_interrupted"

    asyncio.run(run())


def test_interrupt_without_session_does_not_crash():
    """§2.2：session_provider 缺失或返回 None 时 interrupt 仍安全（Sink 独立可用）。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-1", session_provider=lambda: None)
        await sink.interrupt()  # 不炸
        assert sio.calls[-1][0] == "vc_interrupted"

    asyncio.run(run())


def test_emotion_state_is_log_only_no_emit():
    """§2.2：老前端无情绪切换事件，set_emotion_state 只记日志不 emit（明确的无副作用降级点）。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-1")
        await sink.set_emotion_state({"emotion": "温和"})
        assert sio.calls == []

    asyncio.run(run())


def test_flush_close_and_bind_are_safe_noops():
    """§2.2：flush/close/bind_render_session 在原语音路径无副作用且可调用（协议一致性）。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-1")
        await sink.bind_render_session(None)
        await sink.flush()
        await sink.close()
        assert sio.calls == []

    asyncio.run(run())
