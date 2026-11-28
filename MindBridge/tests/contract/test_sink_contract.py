"""VoiceOutputSink 协议一致性契约测试（评审 v1.1 §2.2：输出适配可回滚）。

用假 AsyncServer 验证 SocketIOOutputSink 满足协议的全部方法、负载可还原与
interrupt 语义；再用鸭子类型假 Sink 验证协议不强制继承（结构一致性即可）。
"""

from __future__ import annotations

import asyncio
import base64

import pytest

from mindbridge.adapters.mindbasic.socketio_sink import SocketIOOutputSink
from mindbridge.contracts.audio import AudioChunk, AudioFormat
from mindbridge.contracts.output import VoiceOutputSink

_SINK_METHODS = (
    "bind_render_session",
    "send_audio_chunk",
    "flush",
    "interrupt",
    "set_emotion_state",
    "close",
)


class FakeServer:
    """记录 emit 调用的假 AsyncServer。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object, str | None]] = []

    async def emit(self, event: str, data=None, *, room: str | None = None) -> None:
        self.calls.append((event, data, room))


def test_socketio_sink_implements_full_protocol():
    """§2.2：SocketIOOutputSink 具备 VoiceOutputSink 全部方法且可调用，name 非空。"""
    sink = SocketIOOutputSink(FakeServer(), "room")
    assert isinstance(sink.name, str) and sink.name
    for method in _SINK_METHODS:
        assert callable(getattr(sink, method))


def test_audio_chunk_base64_roundtrip_via_contract():
    """§2.2：经协议下发的 chunk 负载 base64 可还原原始音频字节（非整帧数据也透传）。"""
    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room-9")
        data = b"\x01\x02\x03" * 213
        await sink.send_audio_chunk(AudioChunk(data=data, format=AudioFormat.PCM16_16K_MONO))
        event, payload, room = sio.calls[-1]
        assert event == "vc_tts_chunk" and room == "room-9"
        assert base64.b64decode(payload["data"]) == data

    asyncio.run(run())


def test_interrupt_contract_semantics():
    """§3.2：interrupt 走会话取消开关 + vc_interrupted，是急停的契约语义。"""
    class Session:
        llm_cancelled = False

    session = Session()

    async def run() -> None:
        sio = FakeServer()
        sink = SocketIOOutputSink(sio, "room", session_provider=lambda: session)
        await sink.interrupt(generation_id=5, reason="user_interrupt")
        assert session.llm_cancelled is True
        assert sio.calls[-1][0] == "vc_interrupted"

    asyncio.run(run())


class _FakeDuckSink:
    """不继承 VoiceOutputSink 的鸭子实现：协议只要求结构一致（§2.2 可回滚开关）。"""
    name = "fake"
    def __init__(self): self.chunks = []
    async def bind_render_session(self, binding): pass
    async def send_audio_chunk(self, chunk): self.chunks.append(chunk)
    async def flush(self): pass
    async def interrupt(self, *, generation_id=None, reason=""): pass
    async def set_emotion_state(self, directive): pass
    async def close(self): pass


def test_duck_typed_sink_need_not_inherit_protocol():
    """§2.2：VoiceOutputSink 是结构协议——不继承也能通过 hasattr 检查；
    isinstance 因未加 runtime_checkable 会抛 TypeError（协议不强制继承）。"""
    sink = _FakeDuckSink()
    assert all(callable(getattr(sink, method)) for method in _SINK_METHODS)
    with pytest.raises(TypeError):
        isinstance(sink, VoiceOutputSink)
