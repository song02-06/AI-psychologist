"""SessionOrchestrator 测试：五类任务编排与打断控制（评审 v1.1 §3.3，P0）。"""

import asyncio

import pytest

from mindbridge.contracts.events import BridgeEvent
from mindbridge.core.cancellation import GenerationState, GenerationTracker
from mindbridge.core.orchestrator import SessionOrchestrator, TaskSlot


async def wait_forever() -> None:
    await asyncio.Event().wait()


async def quick() -> None:
    await asyncio.sleep(0)


def test_spawn_one_task_per_slot():
    """每槽位至多一个任务；新任务入槽取消旧任务（防迟到写入）。"""
    async def main():
        orch = SessionOrchestrator()
        old = orch.spawn(TaskSlot.RESPONSE, wait_forever(), name="r1")

        async def slow():
            await asyncio.sleep(0.05)

        new = orch.spawn(TaskSlot.RESPONSE, slow(), name="r2")
        await asyncio.sleep(0)
        assert old.cancelled()
        assert orch.active_slots()[TaskSlot.RESPONSE].task is new
        await new
        await asyncio.sleep(0)
        assert TaskSlot.RESPONSE not in orch.active_slots()   # 完成后自动清槽
    asyncio.run(main())


def test_interrupt_cancels_response_and_playback_only():
    """打断：取消 RESPONSE/PLAYBACK，CAPTURE/ASR/PERCEPTION 继续运行（§3.2）。"""
    async def main():
        tracker = GenerationTracker()
        orch = SessionOrchestrator(tracker)
        tracker.begin_turn()
        gen = tracker.new_generation()
        capture = orch.spawn(TaskSlot.CAPTURE, wait_forever(), name="cap")
        asr = orch.spawn(TaskSlot.ASR, wait_forever(), name="asr")
        perception = orch.spawn(TaskSlot.PERCEPTION, wait_forever(), name="per")
        response = orch.spawn(TaskSlot.RESPONSE, wait_forever(), name="resp")
        playback = orch.spawn(TaskSlot.PLAYBACK, wait_forever(), name="play")

        elapsed_ms = await orch.interrupt(reason="vad_interrupt")
        assert elapsed_ms >= 0
        assert gen.state is GenerationState.CANCELLED
        assert gen.reason == "vad_interrupt"
        assert response.cancelled() and playback.cancelled()
        assert not capture.cancelled() and not asr.cancelled() and not perception.cancelled()
        assert orch.interrupt_count == 1
    asyncio.run(main())


def test_interrupt_publishes_events_and_runs_cleanup():
    """控制路径事件顺序：INTERRUPT_REQUESTED → 清理钩子 → SERVER_QUEUE_PURGED。"""
    async def main():
        tracker = GenerationTracker()
        events: list[str] = []

        class RecordingBus:
            async def publish(self, message):
                events.append(message.event.value)

        orch = SessionOrchestrator(tracker, RecordingBus())
        tracker.begin_turn()
        tracker.new_generation()
        orch.spawn(TaskSlot.RESPONSE, wait_forever(), name="resp")
        orch.spawn(TaskSlot.PLAYBACK, wait_forever(), name="play")

        cleanup_called = []

        async def cleanup():
            cleanup_called.append(True)

        await orch.interrupt(reason="user_interrupt", cleanup=cleanup)
        assert events == ["interrupt_requested", "server_queue_purged"]
        assert cleanup_called == [True]
    asyncio.run(main())


def test_task_exception_is_observed_not_swallowed():
    """任务异常走 TASK_ERROR 事件与错误钩子（评审 §3.3：异常传播机制）。"""
    async def main():
        recorded = []

        class RecordingBus:
            async def publish(self, message):
                recorded.append(message)

        errors = []
        orch = SessionOrchestrator(GenerationTracker(), RecordingBus(),
                                   on_task_error=lambda h, e: errors.append(e))

        async def boom():
            raise RuntimeError("模型推理失败")

        task = orch.spawn(TaskSlot.PERCEPTION, boom(), name="per")
        await asyncio.sleep(0.01)
        assert task.done()
        assert len(errors) == 1 and "模型推理失败" in str(errors[0])
        assert any(m.event is BridgeEvent.TASK_ERROR for m in recorded)
        assert TaskSlot.PERCEPTION not in orch.active_slots()
    asyncio.run(main())


def test_shutdown_cancels_all_slots():
    async def main():
        orch = SessionOrchestrator()
        tasks = [
            orch.spawn(slot, wait_forever(), name=slot.value)
            for slot in TaskSlot
        ]
        await orch.shutdown()
        await asyncio.sleep(0)
        assert all(t.cancelled() for t in tasks)
        assert orch.active_slots() == {}
    asyncio.run(main())


def test_spawn_after_shutdown_raises():
    async def main():
        orch = SessionOrchestrator()
        await orch.shutdown()
        coro = quick()
        with pytest.raises(RuntimeError):
            orch.spawn(TaskSlot.RESPONSE, coro, name="r")
        coro.close()   # spawn 未接管协程，显式关闭避免未等待告警
    asyncio.run(main())


def test_interrupt_with_no_active_generation_is_safe():
    """无在途 generation 时打断不报错（用户重复打断场景）。"""
    async def main():
        orch = SessionOrchestrator()
        elapsed = await orch.interrupt(reason="spam")
        assert elapsed >= 0
    asyncio.run(main())
