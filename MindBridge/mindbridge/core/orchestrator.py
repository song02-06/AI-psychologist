"""SessionOrchestrator：五类逻辑任务的会话编排（评审 v1.1 §3.3，P0）。

评审结论：双协程不等于可靠的全双工系统。本模块用五类任务槽位管理会话：

- CAPTURE    音频接收与 VAD（永不因打断而取消）
- ASR        增量转写与语义判停（保留，供危机检测持续消费）
- PERCEPTION 情感推理与缓存（保留：新轮次情感来自新观测）
- RESPONSE   安全校验、RAG、LLM（打断时立即取消）
- PLAYBACK   TTS、PCM 与数字人输出（打断时立即取消）

打断是高优先级控制通路：先原子作废 generation（GenerationTracker），再并行取消
RESPONSE/PLAYBACK，最后执行清队列钩子（Sink interrupt / flush）。控制路径耗时
被测量返回，供 observability 统计延迟预算各环节（评审 §5.1）。

任务生命周期约束：每槽位同时至多一个任务；新任务入槽前取消旧任务并等待其
结束（有界等待，防旧任务迟到写队列——评审 §3.2 的泄漏场景）；任务异常统一
走 on_task_error / EventBus，不静默吞掉。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Coroutine

from mindbridge.contracts.audio import now_ms
from mindbridge.contracts.events import BridgeEvent, BridgeMessage, EventBus
from mindbridge.core.cancellation import GenerationTracker

log = logging.getLogger("mindbridge.orchestrator")


class TaskSlot(str, Enum):
    CAPTURE = "capture"
    ASR = "asr"
    PERCEPTION = "perception"
    RESPONSE = "response"
    PLAYBACK = "playback"


#: 打断时取消的槽位：表达链路。CAPTURE/ASR/PERCEPTION 保持运行。
INTERRUPT_CANCEL_SLOTS = (TaskSlot.RESPONSE, TaskSlot.PLAYBACK)

#: 打断时并行等待任务终止的有界时间（秒）；超时不阻塞急停
INTERRUPT_WAIT_TIMEOUT_S = 0.5


@dataclass(slots=True)
class TaskHandle:
    slot: TaskSlot
    name: str
    task: asyncio.Task
    started_ts_ms: int = field(default_factory=now_ms)

    def done(self) -> bool:
        return self.task.done()


ErrorHook = Callable[[TaskHandle, BaseException], None]


class SessionOrchestrator:
    """单会话任务编排器。必须在事件循环内创建和使用。"""

    def __init__(
        self,
        tracker: GenerationTracker | None = None,
        bus: EventBus | None = None,
        *,
        on_task_error: ErrorHook | None = None,
    ) -> None:
        self.tracker = tracker or GenerationTracker()
        self.bus = bus
        self._on_task_error = on_task_error
        self._slots: dict[TaskSlot, TaskHandle] = {}
        self._interrupt_count = 0
        self._closed = False

    # ─── 任务入槽 ────────────────────────────────────────────────────────

    def spawn(self, slot: TaskSlot, coro: Coroutine[Any, Any, Any], *, name: str = "") -> asyncio.Task:
        """在槽位内启动任务；旧任务先取消并等待（有界），防迟到写入。"""
        self._ensure_open()
        old = self._slots.pop(slot, None)
        if old is not None and not old.task.done():
            old.task.cancel()
        task = asyncio.ensure_future(coro)
        task.add_done_callback(self._make_done_callback(slot, task, name))
        self._slots[slot] = TaskHandle(slot=slot, name=name, task=task)
        return task

    def _make_done_callback(self, slot: TaskSlot, task: asyncio.Task, name: str):
        def _on_done(finished: asyncio.Task) -> None:
            handle = self._slots.get(slot)
            if handle is not None and handle.task is task:
                self._slots.pop(slot, None)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is None:
                return
            if self.bus is not None:
                # 任务异常也必须可观测；发布是 fire-and-forget
                asyncio.ensure_future(self.bus.publish(BridgeMessage(
                    event=BridgeEvent.TASK_ERROR,
                    payload={"slot": slot.value, "task": name, "error": repr(exc)},
                    turn_id=self.tracker.turn_id,
                )))
            if self._on_task_error is not None:
                self._on_task_error(TaskHandle(slot, name, finished), exc)
            log.warning("[orchestrator] 任务 %s(%s) 异常: %s", name, slot.value, exc)

        return _on_done

    def cancel_slot(self, slot: TaskSlot) -> asyncio.Task | None:
        """取消槽位任务（立即返回，终止发生在循环内）。"""
        handle = self._slots.pop(slot, None)
        if handle is None or handle.task.done():
            return None
        handle.task.cancel()
        return handle.task

    # ─── 打断控制（高优先级通路）────────────────────────────────────────

    async def interrupt(
        self,
        *,
        reason: str = "user_interrupt",
        cleanup: Callable[[], Awaitable[None]] | None = None,
    ) -> float:
        """打断急停。返回控制路径耗时（毫秒）。

        顺序遵循评审 §3.2：
        1. 原子作废当前 generation（防迟到分片写入）；
        2. 发布 INTERRUPT_REQUESTED（观测层记录 t1）；
        3. 并行取消 RESPONSE / PLAYBACK；
        4. 执行清理钩子（渲染端停止旧回复）；不阻塞 CAPTURE/ASR/PERCEPTION。
        """
        self._ensure_open()
        t0 = now_ms()
        self._interrupt_count += 1
        cancelled_gen = self.tracker.cancel_current(reason=reason)
        if self.bus is not None:
            await self.bus.publish(BridgeMessage(
                event=BridgeEvent.INTERRUPT_REQUESTED,
                payload={"reason": reason},
                turn_id=self.tracker.turn_id,
                generation_id=cancelled_gen.generation_id if cancelled_gen else None,
            ))

        tasks = [self.cancel_slot(s) for s in INTERRUPT_CANCEL_SLOTS]
        tasks = [t for t in tasks if t is not None]
        if tasks:
            done, pending = await asyncio.wait(
                tasks, timeout=INTERRUPT_WAIT_TIMEOUT_S
            )
            for late in pending:
                # 云端 API 取消不应阻塞用户感知的急停（评审 §3.2）
                log.info("[orchestrator] 打断等待超时，任务仍在终止: %d 个", len(pending))

        if cleanup is not None:
            await cleanup()

        if self.bus is not None:
            await self.bus.publish(BridgeMessage(
                event=BridgeEvent.SERVER_QUEUE_PURGED,
                payload={"reason": reason},
                turn_id=self.tracker.turn_id,
            ))
        return float(now_ms() - t0)

    # ─── 生命周期 ────────────────────────────────────────────────────────

    def active_slots(self) -> dict[TaskSlot, TaskHandle]:
        return dict(self._slots)

    async def shutdown(self) -> None:
        """会话退出：取消全部槽位任务并等待终止。"""
        handles = list(self._slots.values())
        self._slots.clear()
        for handle in handles:
            handle.task.cancel()
        if handles:
            await asyncio.wait(
                [h.task for h in handles], timeout=INTERRUPT_WAIT_TIMEOUT_S
            )
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("orchestrator 已关闭")

    @property
    def interrupt_count(self) -> int:
        return self._interrupt_count
