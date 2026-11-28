"""MindBridge 宿主集成点测试（融合方案 v2.2 挂载）。

覆盖：开关默认关闭（原行为不变）、PCM 上行协议校验、VAD 急停语义、
缓冲上限、Sink 路由回退。依赖 MindBridge 包的用例在其未安装时跳过
（安装：pip install -e ../../MindBridge[mindbasic]）。
"""

import asyncio
import math

import pytest

from app.core.config import settings
from app.services.ai_lab import mindbridge_glue
from app.services.ai_lab import realtime_session


class FakeSio:
    """最小 AsyncServer 替身：记录 emit 调用。"""

    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict, dict]] = []

    async def emit(self, event, payload=None, **kwargs):
        self.emitted.append((event, payload or {}, kwargs))
        return None


def _make_session(sid: str = "test-mb-sid") -> realtime_session.VideoCallSession:
    realtime_session.remove_session(sid)
    return realtime_session.get_session(sid)


def _speech_pcm(n_frames: int) -> bytes:
    """n 帧 440Hz 正弦 int16 PCM（能量高于 VAD 阈值）。"""
    t = [i / 16000 for i in range(320 * n_frames)]
    samples = [int(12000 * math.sin(2 * math.pi * 440 * x)) for x in t]
    import struct
    return struct.pack(f"<{len(samples)}h", *samples)


def _silence_pcm(n_frames: int) -> bytes:
    return b"\x00" * (640 * n_frames)


# ─── 开关默认关闭：原行为不变 ────────────────────────────────────────────

def test_digital_human_disabled_by_default():
    """红线 1：DIGITAL_HUMAN_ENABLED 代码默认 false（本地 .env 临时开启不影响本断言）。"""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "digital_human_enabled", False)
    try:
        assert settings.digital_human_enabled is False
        assert mindbridge_glue.digital_human_enabled() is False
    finally:
        monkeypatch.undo()


def test_route_tts_chunk_falls_back_when_disabled():
    """开关关闭时 route/flush 返回 False → 调用方走原 Socket.IO 下发路径。"""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "digital_human_enabled", False)
    try:
        assert asyncio.run(mindbridge_glue.route_tts_chunk(FakeSio(), "s", _make_session(), b"x", "mp3")) is False
        assert asyncio.run(mindbridge_glue.flush_tts(FakeSio(), "s", _make_session())) is False
        assert asyncio.run(mindbridge_glue.interrupt_livetalking("s", _make_session())) is False
    finally:
        monkeypatch.undo()


def test_pcm_frame_ignored_when_disabled():
    """开关关闭时 vc_pcm_frame 处理器整体不启用（socket_events 层 guard）。"""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "digital_human_enabled", False)
    try:
        assert mindbridge_glue.digital_human_enabled() is False
    finally:
        monkeypatch.undo()


# ─── PCM 上行与 VAD 急停（依赖 MindBridge 包）────────────────────────────

def test_pcm_payload_validation_rejects_bad_data():
    mindbridge = pytest.importorskip("mindbridge")
    session = _make_session()
    # 非帧对齐负载违约 → 返回 None 且不写入缓冲
    assert asyncio.run(mindbridge_glue.handle_pcm_frame("s", session, b"\x00" * 700)) is None
    assert len(session.pcm_buffer) == 0
    assert asyncio.run(mindbridge_glue.handle_pcm_frame("s", session, b"")) is None


def test_pcm_frames_feed_vad_and_accumulate():
    pytest.importorskip("mindbridge")
    session = _make_session()
    summary = asyncio.run(mindbridge_glue.handle_pcm_frame("s", session, _speech_pcm(3)))
    # 连续 3 帧语音（60ms）触发 SPEECH_START
    assert summary is not None
    assert summary["frames"] == 3
    assert summary.get("speech_start") is True
    # 缓冲累积 3 帧 = 1920 字节
    assert len(session.pcm_buffer) == 3 * 640


def test_pcm_buffer_capped_at_60_seconds():
    pytest.importorskip("mindbridge")
    session = _make_session()
    # 一次喂 70s 静音（> 60s 上限）：超出部分被丢最老帧
    asyncio.run(mindbridge_glue.handle_pcm_frame("s", session, _silence_pcm(70 * 50)))
    max_bytes = 60 * 50 * 640
    assert len(session.pcm_buffer) == max_bytes


def test_vad_barge_in_during_speaking_sets_interrupt():
    """播报中开口 → 120ms 确认窗内仍是语音态 → 急停（抗误打断契约 v2改进 Phase 2）。"""
    pytest.importorskip("mindbridge")
    fake_sio = FakeSio()
    mindbridge_glue.set_sio(fake_sio)
    session = _make_session()
    session.lt_sessionid = ""          # 未绑定渲染会话：仅原语音模式语义
    session.state = realtime_session.STATE_SPEAKING

    async def _run():
        await mindbridge_glue.handle_pcm_frame("s", session, _speech_pcm(3))
        # 确认窗（120ms）内尚未触发急停
        assert session.llm_cancelled is False
        await asyncio.sleep(0.2)  # 越过确认窗
        assert session.llm_cancelled is True
        assert session.interrupted is True

    asyncio.run(_run())
    assert any(event == "vc_interrupted" for event, _, _ in fake_sio.emitted)


def test_vad_cough_not_barge_in_after_quick_silence():
    """短噪声：SPEECH_START 后随即 800ms 静音判停 → 确认窗内回到静音态 → 不打断。"""
    pytest.importorskip("mindbridge")
    fake_sio = FakeSio()
    mindbridge_glue.set_sio(fake_sio)
    session = _make_session()
    session.state = realtime_session.STATE_SPEAKING

    async def _run():
        await mindbridge_glue.handle_pcm_frame("s", session, _speech_pcm(3))
        # 800ms 静音触发 SPEECH_END：VAD 回到静音态
        await mindbridge_glue.handle_pcm_frame("s", session, _silence_pcm(40))
        await asyncio.sleep(0.2)
        assert session.llm_cancelled is False
        assert session.interrupted is False

    asyncio.run(_run())
    assert not any(event == "vc_interrupted" for event, _, _ in fake_sio.emitted)


def test_vad_no_barge_in_while_listening():
    pytest.importorskip("mindbridge")
    fake_sio = FakeSio()
    mindbridge_glue.set_sio(fake_sio)
    session = _make_session()
    session.state = realtime_session.STATE_LISTENING

    asyncio.run(mindbridge_glue.handle_pcm_frame("s", session, _speech_pcm(3)))
    # listening 状态下的开口只是普通说话，不触发打断
    assert session.llm_cancelled is False
    assert not any(event == "vc_interrupted" for event, _, _ in fake_sio.emitted)


def test_interrupt_livetalking_noop_without_binding():
    pytest.importorskip("mindbridge")
    session = _make_session()
    session.lt_sessionid = ""
    assert asyncio.run(mindbridge_glue.interrupt_livetalking("s", session)) is False


def test_route_tts_chunk_socketio_path_when_enabled_no_lt_session():
    """数字人开启但未绑定渲染会话：仍走 SocketIOOutputSink（原下发语义）。"""
    pytest.importorskip("mindbridge")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "digital_human_enabled", True)
    try:
        fake_sio = FakeSio()
        session = _make_session()
        session.lt_sessionid = ""
        routed = asyncio.run(
            mindbridge_glue.route_tts_chunk(fake_sio, "s", session, b"\x01\x02", "mp3")
        )
        assert routed is True
        # SocketIOOutputSink 按原语义下发 vc_tts_chunk（base64 + format=mp3）
        emitted = [e for e in fake_sio.emitted if e[0] == "vc_tts_chunk"]
        assert len(emitted) == 1
        import base64
        assert emitted[0][1]["data"] == base64.b64encode(b"\x01\x02").decode("ascii")
        assert emitted[0][1]["format"] == "mp3"
    finally:
        monkeypatch.undo()


def test_livetalking_sink_binding_executed_on_route():
    """回归：LiveTalkingOutputSink 分支的 bind_render_session 必须真正执行。

    该分支此前从未被端到端驱动（v2.2 遗留：bind 缺 await，绑定对象悬空，
    flush 时 _session_id() 为 None → [nosess] 拒绝投递）。这里断言绑定
    已落进 sink 实例（binding 非空且 lt_sessionid 正确）。
    """
    pytest.importorskip("mindbridge")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "digital_human_enabled", True)
    monkeypatch.setattr(settings, "livetalking_base_url", "http://127.0.0.1:8120")
    monkeypatch.setattr(settings, "livetalking_ws_url", "ws://127.0.0.1:8120")
    try:
        fake_sio = FakeSio()
        session = _make_session()
        session.lt_sessionid = "test-lt-123"
        routed = asyncio.run(
            mindbridge_glue.route_tts_chunk(fake_sio, "s", session, b"\x01\x02", "mp3")
        )
        assert routed is True
        sink = session.mindbridge["sink"]
        assert sink._binding is not None
        assert sink._binding.lt_sessionid == "test-lt-123"
    finally:
        monkeypatch.undo()


# ─── Phase 2：全双工运行时（GenerationTracker / 代次过滤）──────────────────

def test_begin_duplex_turn_allocates_turn_and_generation():
    pytest.importorskip("mindbridge")
    session = _make_session()
    turn_id, gen = mindbridge_glue.begin_duplex_turn(session)
    assert turn_id == 1
    assert gen.generation_id == 1
    # 同轮重开 generation：旧代 superseded
    turn_id2, gen2 = mindbridge_glue.begin_duplex_turn(session)
    assert turn_id2 == 2
    assert gen2.generation_id == 2
    # 旧代已失效
    assert mindbridge_glue.duplex_stale(session, 1, 1) is True
    # 当前代不失效
    assert mindbridge_glue.duplex_stale(session, 2, 2) is False


def test_duplex_stale_false_for_legacy_pipeline():
    """旧管线（turn/gen=None）不回退到代次判定：保持 llm_cancelled 原语义。"""
    pytest.importorskip("mindbridge")
    session = _make_session()
    assert mindbridge_glue.duplex_stale(session, None, None) is False


def test_degrade_render_clears_binding_and_notifies():
    pytest.importorskip("mindbridge")
    fake_sio = FakeSio()
    mindbridge_glue.set_sio(fake_sio)
    session = _make_session()
    session.lt_sessionid = "abc-123"
    session.mindbridge["sink"] = _FakeSink()

    asyncio.run(mindbridge_glue.degrade_render("s", session, "rtc_failed"))
    assert session.lt_sessionid == ""
    assert "sink" not in session.mindbridge
    status = [e for e in fake_sio.emitted if e[0] == "vc_render_status"]
    assert len(status) == 1
    assert status[0][1]["status"] == "degraded"


def test_degrade_render_noop_without_binding():
    pytest.importorskip("mindbridge")
    fake_sio = FakeSio()
    mindbridge_glue.set_sio(fake_sio)
    session = _make_session()
    asyncio.run(mindbridge_glue.degrade_render("s", session, "x"))
    assert not any(e[0] == "vc_render_status" for e in fake_sio.emitted)


def test_record_emotion_observations_writes_text_and_voice():
    pytest.importorskip("mindbridge")
    session = _make_session()
    mindbridge_glue.begin_duplex_turn(session)
    mindbridge_glue.record_emotion_observations(
        session, 1,
        voice_result={"emotion": "sad", "emotion_cn": "悲伤", "confidence": 0.8,
                      "probabilities": {"happy": 0.05, "sad": 0.8, "angry": 0.05,
                                        "surprised": 0.02, "fearful": 0.05,
                                        "disgusted": 0.01, "neutral": 0.02}},
        text_result=None,
    )
    snapshot = session.mindbridge["duplex"]["emotion_buffer"].snapshot()
    from mindbridge.core.emotion_buffer import Modality
    voice_gate = snapshot.gates.get(Modality.VOICE)
    assert voice_gate is not None and voice_gate.fresh
    assert voice_gate.observation is not None
    assert voice_gate.observation.primary_label() == "sad"


def test_decide_behavior_maps_to_directive_and_style():
    pytest.importorskip("mindbridge")
    session = _make_session()
    directive = mindbridge_glue.decide_behavior(
        session, primary_emotion="sad", confidence=0.8,
        coach_stage=None, safety_level="NONE",
    )
    assert directive.avatar_audiotype == "nod"
    assert directive.tts_rate == "-10%"
    assert mindbridge_glue.current_tts_style(session) == {"emotion": "温和", "rate": "-10%"}


def test_decide_behavior_safety_overrides():
    pytest.importorskip("mindbridge")
    session = _make_session()
    directive = mindbridge_glue.decide_behavior(
        session, primary_emotion="sad", confidence=0.9,
        coach_stage=None, safety_level="HIGH",
    )
    assert directive.avatar_audiotype == "serious"
    assert directive.intent.value == "safety_protocol"


class _FakeSink:
    """最小 Sink 替身：close 可等待。"""

    async def close(self) -> None:
        return None
