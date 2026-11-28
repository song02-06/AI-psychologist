"""输出契约：业务层不关心最终呈现形式（Socket.IO 语音 / LiveTalking 数字人）。

评审 v1.1 §2.2 保留的设计：两个适配器实现同一协议，通过功能开关快速回滚。
所有 Sink 必须实现本协议；interrupt 必须携带 generation 标识语义
（旧轮次音频不得泄漏到新轮次）。
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from mindbridge.contracts.audio import AudioChunk
from mindbridge.contracts.session import SessionBinding


class VoiceOutputSink(Protocol):
    """输出适配协议：audio 走 send_audio_chunk，控制走 interrupt / set_emotion_state。"""

    name: str

    async def bind_render_session(self, binding: SessionBinding) -> None:
        """绑定（或解绑）渲染会话；未绑定时按原语音模式工作。"""
        ...

    async def send_audio_chunk(self, chunk: AudioChunk) -> None:
        """下发一段合成音频。chunk 携带 turn/generation 标识，失效分片由 Sink 丢弃。"""
        ...

    async def flush(self) -> None:
        """把缓冲中的完整音频单位推给下游（句级 TTS 结束时调用）。"""
        ...

    async def interrupt(self, *, generation_id: int | None = None, reason: str = "") -> None:
        """急停当前播报：清本地队列 + 通知渲染端停止。不得阻塞用户感知（§3.2）。"""
        ...

    async def set_emotion_state(self, directive: Mapping[str, Any]) -> None:
        """切换数字人姿态/情绪表达（audiotype 等）。SocketIO Sink 实现为无副作用。"""
        ...

    async def close(self) -> None:
        """释放连接、取消后台任务（用户退出/会话销毁时调用）。"""
        ...
