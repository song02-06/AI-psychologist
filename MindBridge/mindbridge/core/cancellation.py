"""跨轮次取消：Turn ID + Generation ID + 独立取消令牌（评审 v1.1 §3.2，P0）。

评审结论：单个会话级 ``asyncio.Event`` 无法区分不同轮次的 LLM/TTS/渲染任务，
回复 A 迟到的 TTS 分片会写进回复 B 的渲染队列。本模块提供：

- ``turn_id``      ：用户输入轮次（打断开启新一轮时递增）；
- ``generation_id``：一次可独立取消的表达任务（同轮重新生成时递增）；
- 每个 generation 独立 ``cancel_event``，取消是原子状态迁移；
- ``is_stale(turn_id, generation_id)``：所有迟到数据（音频分片/控制消息）的拒绝判定。

线程模型：所有方法必须在拥有该 tracker 的事件循环内调用（asyncio 单线程内
原子），不跨线程共享；需要跨线程取消时由调用方用 ``loop.call_soon_threadsafe``。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum

from mindbridge.contracts.audio import now_ms


class GenerationState(str, Enum):
    RUNNING = "running"
    CANCELLED = "cancelled"
    FINISHED = "finished"


@dataclass(slots=True)
class Generation:
    """一次可独立取消的表达任务。"""

    turn_id: int
    generation_id: int
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    state: GenerationState = GenerationState.RUNNING
    created_ts_ms: int = field(default_factory=now_ms)
    state_ts_ms: int | None = None
    reason: str = ""

    def is_active(self) -> bool:
        return self.state is GenerationState.RUNNING

    def cancel(self, reason: str) -> None:
        """原子置为 CANCELLED 并点亮令牌；幂等，重复取消不报错。"""
        if self.state is not GenerationState.RUNNING:
            return
        self.state = GenerationState.CANCELLED
        self.state_ts_ms = now_ms()
        self.reason = reason
        self.cancel_event.set()

    def finish(self) -> None:
        if self.state is not GenerationState.RUNNING:
            return
        self.state = GenerationState.FINISHED
        self.state_ts_ms = now_ms()


class GenerationTracker:
    """会话级轮次/表达任务注册表。

    生命周期约定：

    - ``begin_turn()``          ：用户开始新一轮输入（含打断触发的新轮次），旧轮次全部失效；
    - ``new_generation()``      ：开始一次表达任务（LLM/TTS/渲染共享该标识）；同轮重新生成会
                                 先作废旧 generation（reason="superseded"）；
    - ``cancel_current()``      ：打断急停（评审 §3.2 第 1 步：原子标记失效）；
    - ``is_stale()``            ：迟到分片拒绝判定，唯一放行条件 = 匹配当前 RUNNING generation。
    """

    def __init__(self) -> None:
        self._turn_id = 0
        self._generation_seq = 0
        self._current: Generation | None = None
        self.stale_rejected: int = 0

    @property
    def turn_id(self) -> int:
        return self._turn_id

    @property
    def current(self) -> Generation | None:
        return self._current

    def begin_turn(self) -> int:
        """开启新轮次：递增 turn_id 并作废旧 generation（若仍在运行）。"""
        self._turn_id += 1
        if self._current is not None and self._current.is_active():
            self._current.cancel("new_turn")
        return self._turn_id

    def new_generation(self) -> Generation:
        """创建新表达任务。同轮重新生成时，旧 generation 以 superseded 作废。"""
        if self._current is not None and self._current.is_active():
            self._current.cancel("superseded")
        self._generation_seq += 1
        gen = Generation(turn_id=self._turn_id, generation_id=self._generation_seq)
        self._current = gen
        return gen

    def cancel_current(self, reason: str = "interrupt") -> Generation | None:
        """打断急停：原子作废当前表达任务，返回被作废的对象（可能为 None）。"""
        if self._current is not None and self._current.is_active():
            self._current.cancel(reason)
            return self._current
        return None

    def finish_current(self) -> Generation | None:
        if self._current is not None and self._current.is_active():
            self._current.finish()
            return self._current
        return None

    def is_stale(self, turn_id: int | None, generation_id: int | None) -> bool:
        """迟到分片判定：只要不是「当前轮次 + 当前 RUNNING generation」即拒绝。"""
        if turn_id is None or generation_id is None:
            self.stale_rejected += 1
            return True
        if turn_id != self._turn_id or self._current is None:
            self.stale_rejected += 1
            return True
        if generation_id != self._current.generation_id:
            self.stale_rejected += 1
            return True
        if not self._current.is_active():
            self.stale_rejected += 1
            return True
        return False
