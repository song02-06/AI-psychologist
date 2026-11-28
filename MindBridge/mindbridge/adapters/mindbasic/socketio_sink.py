"""Socket.IO 输出 Sink：数字人关闭时的原语音路径（评审 v1.1 §2.2）。

评审结论：输出侧必须可一键回滚——LiveTalking 数字人链路故障或未绑定时，
业务回复走 MindBasic 原有 ``vc_tts_chunk`` / ``vc_interrupted`` 事件语义，
老前端无需任何改动。本适配器与 LiveTalking Sink 实现同一 ``VoiceOutputSink``
协议，emit 语义与 MindBasic 现网行为逐字段对齐。
"""

from __future__ import annotations

import base64
import logging
from typing import Any, Callable, Mapping, Protocol

from mindbridge.contracts.audio import AudioChunk, AudioFormat
from mindbridge.contracts.session import SessionBinding

log = logging.getLogger("mindbridge.socketio_sink")

#: 返回可设置 ``llm_cancelled`` 属性的会话对象（如 MindBasic 会话服务），可为 None
SessionProvider = Callable[[], Any]


class _AsyncServerLike(Protocol):
    """python-socketio AsyncServer 的 emit 面（结构化鸭子类型，不依赖安装 socketio）。"""

    async def emit(self, event: str, data: Any = None, *, room: str | None = None) -> None: ...


class SocketIOOutputSink:
    """原语音路径 Sink。数字人未绑定/降级时由编排层切回本实现。"""

    name: str = "socketio"

    def __init__(
        self,
        sio: _AsyncServerLike,
        room: str,
        session_provider: SessionProvider | None = None,
    ) -> None:
        self._sio = sio
        self._room = room
        self._session_provider = session_provider

    async def bind_render_session(self, binding: SessionBinding) -> None:
        """原语音路径不绑定渲染会话，本方法仅保留协议一致性，无副作用。"""

    async def send_audio_chunk(self, chunk: AudioChunk) -> None:
        """下发合成音频，事件名/负载与 MindBasic 现网 ``vc_tts_chunk`` 完全一致。"""
        payload = {
            "data": base64.b64encode(chunk.data).decode("ascii"),
            "format": "mp3" if chunk.format is AudioFormat.MP3 else "pcm",
        }
        await self._sio.emit("vc_tts_chunk", payload, room=self._room)

    async def flush(self) -> None:
        """Socket.IO 每次 emit 即达前端，无服务端缓冲，flush 无副作用。"""

    async def interrupt(self, *, generation_id: int | None = None, reason: str = "") -> None:
        """急停当前播报：置位会话 ``llm_cancelled``（老链路沿用该开关语义），
        并通知前端停止播放（``vc_interrupted``，保持现网事件）。
        """
        if self._session_provider is not None:
            session = self._session_provider()
            if session is not None and hasattr(session, "llm_cancelled"):
                session.llm_cancelled = True
        await self._sio.emit("vc_interrupted", {}, room=self._room)

    async def set_emotion_state(self, directive: Mapping[str, Any]) -> None:
        """老前端无情绪切换事件，仅记录日志供观测（协议要求的降级点，明确无副作用）。"""
        log.debug("[socketio_sink] 情绪状态切换不适用于原语音路径: %s", dict(directive))

    async def close(self) -> None:
        """Socket.IO 连接由 MindBasic 服务端管理，本 Sink 不持有资源。"""
