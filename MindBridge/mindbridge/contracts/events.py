"""事件契约：桥接层内部事件与轻量事件总线。

评审 v1.1 §3.3：SessionOrchestrator 管理五类任务，打断控制走独立高优先级通路；
§5.1：端到端打断延迟需要分段测量。事件总线让各任务解耦观测关键时点，
observability.metrics 据此统计，而不是在各任务里互相 import。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

from mindbridge.contracts.audio import now_ms


class BridgeEvent(str, Enum):
    TURN_STARTED = "turn_started"
    GENERATION_STARTED = "generation_started"
    GENERATION_CANCELLED = "generation_cancelled"
    GENERATION_FINISHED = "generation_finished"
    INTERRUPT_REQUESTED = "interrupt_requested"      # 高优先级打断控制已发出
    SERVER_QUEUE_PURGED = "server_queue_purged"       # 服务端旧音频队列已清空
    VAD_SPEECH_START = "vad_speech_start"
    VAD_SPEECH_END = "vad_speech_end"
    RENDER_BOUND = "render_bound"
    RENDER_LOST = "render_lost"                       # 渲染连接断开 → 降级
    DEGRADED_FALLBACK = "degraded_fallback"           # 已切回原语音模式
    SAFETY_EVENT = "safety_event"                     # 危机检测完成（独立于回复任务）
    TASK_ERROR = "task_error"


@dataclass(slots=True)
class BridgeMessage:
    """一次内部事件。turn_id/generation_id 用于把事件归位到具体轮次与表达任务。"""

    event: BridgeEvent
    payload: dict[str, Any] = field(default_factory=dict)
    turn_id: int | None = None
    generation_id: int | None = None
    ts_ms: int = field(default_factory=now_ms)


Listener = Callable[[BridgeMessage], Awaitable[None] | None]


class EventBus:
    """按事件类型分发的进程内总线；订阅者为普通 async 回调，发布失败只记日志不中断主流程。"""

    def __init__(self) -> None:
        self._listeners: dict[BridgeEvent, list[Listener]] = {}

    def subscribe(self, event: BridgeEvent, listener: Listener) -> None:
        self._listeners.setdefault(event, []).append(listener)

    async def publish(self, message: BridgeMessage) -> None:
        for listener in self._listeners.get(message.event, ()):
            try:
                result = listener(message)
                if result is not None:
                    await result
            except Exception:
                # 观测回调不允许拖垮业务链路；异常由订阅方自行打日志
                pass

    def listener_count(self, event: BridgeEvent) -> int:
        return len(self._listeners.get(event, ()))
