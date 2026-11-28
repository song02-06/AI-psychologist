"""跨轮次取消测试：Turn/Generation/独立取消令牌（评审 v1.1 §3.2，P0）。"""

import asyncio

from mindbridge.core.cancellation import GenerationState, GenerationTracker


def test_begin_turn_invalidates_running_generation():
    """新轮次开始必须作废仍在运行的旧 generation（reason=new_turn）。"""
    tracker = GenerationTracker()
    tracker.begin_turn()
    gen = tracker.new_generation()
    assert tracker.turn_id == 1
    tracker.begin_turn()
    assert tracker.turn_id == 2
    assert gen.state is GenerationState.CANCELLED
    assert gen.reason == "new_turn"
    assert gen.cancel_event.is_set()


def test_new_generation_supersedes_previous():
    """同轮重新生成：旧 generation 以 superseded 作废，新 generation 独立。"""
    tracker = GenerationTracker()
    tracker.begin_turn()
    old = tracker.new_generation()
    new = tracker.new_generation()
    assert old.state is GenerationState.CANCELLED
    assert old.reason == "superseded"
    assert new.state is GenerationState.RUNNING
    assert new.generation_id == old.generation_id + 1
    # 令牌独立：旧令牌已点亮，新令牌未点亮
    assert old.cancel_event.is_set() and not new.cancel_event.is_set()


def test_cancel_current_is_atomic_and_idempotent():
    """打断急停：原子置 CANCELLED + 点亮令牌；重复取消不改变 reason。"""
    tracker = GenerationTracker()
    tracker.begin_turn()
    gen = tracker.new_generation()
    cancelled = tracker.cancel_current("user_interrupt")
    assert cancelled is gen
    assert gen.state is GenerationState.CANCELLED
    assert gen.cancel_event.is_set()
    again = tracker.cancel_current("vad_interrupt")
    assert again is None          # 已作废的不再返回
    assert gen.reason == "user_interrupt"   # 幂等：reason 不变


def test_finish_current_idempotent():
    tracker = GenerationTracker()
    tracker.begin_turn()
    gen = tracker.new_generation()
    assert tracker.finish_current() is gen
    assert gen.state is GenerationState.FINISHED
    assert tracker.finish_current() is None


def test_is_stale_rejects_late_fragments():
    """迟到分片判定：唯一放行条件 = 当前轮次 + 当前 RUNNING generation。"""
    tracker = GenerationTracker()
    tracker.begin_turn()
    gen = tracker.new_generation()

    assert not tracker.is_stale(1, gen.generation_id)     # 当前轮次+当前 gen
    assert tracker.is_stale(None, gen.generation_id)      # 缺轮次
    assert tracker.is_stale(1, None)                      # 缺 generation
    assert tracker.is_stale(0, gen.generation_id)         # 旧轮次
    assert tracker.is_stale(1, gen.generation_id + 1)     # 错误 generation

    tracker.finish_current()
    assert tracker.is_stale(1, gen.generation_id)         # 已结束的 gen 也不放行

    tracker.begin_turn()
    fresh = tracker.new_generation()
    assert tracker.is_stale(1, gen.generation_id)         # 新轮次后旧 gen 全拒
    assert not tracker.is_stale(2, fresh.generation_id)
    assert tracker.stale_rejected >= 6


def test_cancel_event_is_per_generation():
    """评审 §3.2：不得复用会话级 Event——每个 generation 令牌独立。"""
    tracker = GenerationTracker()
    tracker.begin_turn()
    gen_a = tracker.new_generation()
    tracker.cancel_current("interrupt")
    tracker.new_generation()   # superseded 之后的新任务
    gen_c = tracker.new_generation()
    assert gen_a.cancel_event.is_set()
    assert not gen_c.cancel_event.is_set()
    # 不同对象：取消 A 不影响 C
    assert gen_a.cancel_event is not gen_c.cancel_event
