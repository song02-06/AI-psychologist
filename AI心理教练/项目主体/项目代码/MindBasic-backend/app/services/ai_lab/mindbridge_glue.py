"""MindBridge 宿主集成点（融合方案 v2.2；MindBasic 侧唯一挂载模块）。

评审 v1.1 §3.8：一切桥接逻辑放 MindBridge 包；但 Phase 2 所需的上行入口、
状态调度与后台任务生命周期「物理上无法外移」，应明确允许必要的宿主集成点。
本模块就是该集成点，只做三件事：

1. 配置 → Sink 选择：``DIGITAL_HUMAN_ENABLED`` 关闭时行为与原系统完全一致
   （SocketIOOutputSink 封装原 ``vc_tts_chunk`` 下发），开启且绑定
   ``lt_sessionid`` 时切换 LiveTalkingOutputSink（评审 §2.2 OutputSink 抽象）；
2. 实时 PCM 上行 → VAD：``vc_pcm_frame`` 二进制事件（协议见
   ``mindbridge.contracts.audio``）入缓冲并逐帧喂 StreamingVAD，数字人播报中
   检测到用户开口 → 走既有打断语义 + LiveTalking 急停（评审 §3.4 新链路）；
3. 打断委托：``vc_interrupt`` 在保留原语义（llm_cancelled + vc_interrupted）的
   基础上，额外通知 LiveTalking 清渲染队列（评审 §3.2 先控渲染端）。

MindBridge 未安装时本模块全部函数安全降级为「原行为」，因此
``DIGITAL_HUMAN_ENABLED=false``（默认）下 47 个测试与线上行为不受影响。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.core.config import settings
from app.services.ai_lab import realtime_session

log = logging.getLogger("ai-lab.mindbridge")

#: 播报中"开口"的确认时长（ms）：SPEECH_START 后仍持续该时长才算抢话。
#: 轻咳/键盘声/轻微漏音会被 VAD 60ms 起点 + 本确认窗双重过滤（v2改进 Phase 2
#: 抗误打断策略：连续 120~180ms 有效人声才触发打断）。
BARGE_IN_CONFIRM_MS = 120


def digital_human_enabled() -> bool:
    """数字人开关：配置开启且 MindBridge 可导入才算启用（防半装配状态）。"""
    if not settings.digital_human_enabled:
        return False
    try:
        import mindbridge  # noqa: F401
    except ImportError:
        log.error(
            "[MindBridge] DIGITAL_HUMAN_ENABLED=true 但 mindbridge 未安装，"
            "已回退原语音模式。安装：pip install -e <MindBridge 路径>[mindbasic]"
        )
        return False
    return True


def _mindbridge():
    """懒导入包（成功与否由调用方判断；MindBasic 环境不硬依赖 MindBridge）。"""
    import mindbridge
    return mindbridge


def get_vad(session: realtime_session.VideoCallSession):
    """会话级 StreamingVAD（懒创建，缓存在 session.mindbridge）。"""
    vad = session.mindbridge.get("vad")
    if vad is None:
        from mindbridge.core.vad import StreamingVad, make_default_frame_vad
        vad = StreamingVad(make_default_frame_vad())
        session.mindbridge["vad"] = vad
    return vad


async def _get_sink(sio, sid: str, session: realtime_session.VideoCallSession):
    """按配置与绑定状态选择输出 Sink（懒创建并缓存）。"""
    sink = session.mindbridge.get("sink")
    if sink is not None:
        return sink

    from mindbridge.contracts.session import RenderSessionStatus, SessionBinding
    from mindbridge.adapters.mindbasic.socketio_sink import SocketIOOutputSink

    if digital_human_enabled() and session.lt_sessionid:
        from mindbridge.adapters.livetalking.avatar_sink import LiveTalkingOutputSink
        from mindbridge.adapters.livetalking.client import LiveTalkingClient
        from mindbridge.core.audio_codec import decode_to_pcm16

        binding = SessionBinding(
            user_id=_user_ids.get(sid, ""),
            conversation_id=getattr(session, "conversation_id", None),
            client_sid=sid, lt_sessionid=session.lt_sessionid,
        )
        binding.status = RenderSessionStatus.CONNECTING
        client = LiveTalkingClient(
            base_url=settings.livetalking_base_url,
            timeout=settings.livetalking_timeout_sec,
        )
        sink = LiveTalkingOutputSink(
            base_url=settings.livetalking_base_url,
            ws_url=settings.livetalking_ws_url,
            client=client,
            # MP3/WAV 句级缓冲在 flush 时经 codec 解码成 16k PCM 再投递（v2改进
            # Phase 2 补齐的真实 MP3 解码链路；不配置会在 flush 时报 nocodec）。
            codec_decode=decode_to_pcm16,
        )
        await sink.bind_render_session(binding)
        log.info("[MindBridge] %s | 输出切换为数字人渲染（lt=%s）", sid, session.lt_sessionid)
    else:
        sink = SocketIOOutputSink(sio, room=sid, session_provider=lambda: session)
    session.mindbridge["sink"] = sink
    return sink


async def route_tts_chunk(
    sio, sid: str, session, audio_bytes: bytes, fmt: str,
    *, turn_id: int | None = None, generation_id: int | None = None,
) -> bool:
    """把一段合成音频交给输出 Sink。返回 True=已路由；False=调用方按原路径下发。

    数字人开启时音频走 LiveTalking（不再 Socket.IO 下发，避免双重播放回音，
    设计稿 §3.1）；关闭时 SocketIOOutputSink 内部执行原 ``vc_tts_chunk`` 语义。
    turn/generation 用于打断时按代过滤（评审 §3.2 旧轮次音频不得泄漏）。
    """
    if not digital_human_enabled():
        return False
    try:
        from mindbridge.contracts.audio import AudioChunk, AudioFormat
    except ImportError:
        return False
    fmt_enum = AudioFormat.MP3 if fmt == "mp3" else AudioFormat.PCM16_16K_MONO
    chunk = AudioChunk(
        data=audio_bytes, format=fmt_enum,
        turn_id=turn_id, generation_id=generation_id,
    )
    sink = await _get_sink(sio, sid, session)
    await sink.send_audio_chunk(chunk)
    return True


async def flush_tts(sio, sid: str, session) -> bool:
    """句级 TTS 结束：把 Sink 缓冲的完整音频单位推给下游。"""
    if not digital_human_enabled():
        return False
    sink = await _get_sink(sio, sid, session)
    await sink.flush()
    return True


async def interrupt_livetalking(sid: str, session, generation_id: int | None = None) -> bool:
    """数字人路径的急停：清 MindBridge 队列 + LiveTalking /interrupt_talk。

    不改变既有 vc_interrupt 语义（llm_cancelled / vc_interrupted 由调用方负责），
    只补渲染端停止；调用必须快速返回（内部超时），不阻塞用户感知。
    generation_id 给定时按代过滤（新轮次音频不受波及）。
    """
    if not (digital_human_enabled() and session.lt_sessionid):
        return False
    sink = session.mindbridge.get("sink")
    if sink is None:
        return False
    try:
        await sink.interrupt(generation_id=generation_id, reason="vc_interrupt")
        return True
    except Exception:
        log.exception("[MindBridge] %s | 数字人急停失败（不影响主流程）", sid)
        return False


async def handle_pcm_frame(sid: str, session, data: bytes) -> dict[str, Any] | None:
    """vc_pcm_frame 处理：入缓冲（60s 上限）→ 逐帧 VAD → 播报中开口确认后打断。

    返回本次帧处理摘要（帧数/VAD 事件），供调用方打日志与埋点；
    ``speech_start`` / ``speech_end`` / ``speech_duration_ms`` 供全双工轮次调度。
    """
    from mindbridge.contracts.audio import (
        MAX_SESSION_PCM_MS,
        PCM_FRAME_BYTES,
        AudioChunk,
        AudioContractError,
        validate_pcm_payload,
    )
    from mindbridge.core.vad import VadEventKind

    try:
        validate_pcm_payload(data)
    except AudioContractError as exc:
        log.warning("[MindBridge] %s | PCM 负载违约，丢弃: %s", sid, exc)
        return None

    # 缓冲上限 60s：超出丢最老帧（PCM 同时供全双工 ASR 轮次窗口与整段兜底）
    max_bytes = MAX_SESSION_PCM_MS // 20 * PCM_FRAME_BYTES
    session.pcm_buffer.extend(data)
    overflow = len(session.pcm_buffer) - max_bytes
    if overflow > 0:
        del session.pcm_buffer[:overflow]

    vad = get_vad(session)
    events = vad.feed_chunk(AudioChunk(data=data))
    summary = {"frames": len(data) // PCM_FRAME_BYTES, "events": []}
    for event in events:
        summary["events"].append({"kind": event.kind.value, "seq": event.seq})
        if event.kind is VadEventKind.SPEECH_START:
            summary["speech_start"] = True
            # 用户抢话：仅在数字人播报/思考中走打断语义（带确认窗防误触发）；
            # listening 状态下的开口只是普通说话，不触发打断。
            if session.state in (realtime_session.STATE_SPEAKING, realtime_session.STATE_THINKING):
                session.mindbridge["barge_start_ts_ms"] = int(event.ts_ms)
                await _schedule_barge_in(sid, session)
        elif event.kind is VadEventKind.SPEECH_END:
            summary["speech_end"] = True
            summary["speech_duration_ms"] = int(event.duration_ms)
    return summary


def _cancel_barge_task(session) -> None:
    """取消上一个还没到确认点的抢话任务（新一轮 SPEECH_START 重新计时）。"""
    task = session.mindbridge.get("barge_task")
    if task is not None and not task.done():
        task.cancel()
    session.mindbridge["barge_task"] = None


async def _schedule_barge_in(sid: str, session) -> None:
    """SPEECH_START 后延迟确认：确认窗内仍处于语音态才执行急停。"""
    _cancel_barge_task(session)
    task = asyncio.ensure_future(_barge_in_after_confirm(sid, session))
    session.mindbridge["barge_task"] = task


async def _barge_in_after_confirm(sid: str, session) -> None:
    """抗误打断：确认窗内用户持续发声（未回到静音）→ 确认为真抢话。"""
    await asyncio.sleep(BARGE_IN_CONFIRM_MS / 1000.0)
    vad = session.mindbridge.get("vad")
    if vad is None or getattr(vad.state, "value", "") != "speech":
        return  # 确认窗内已停口：咳嗽/短噪声，不打断
    if session.state not in (realtime_session.STATE_SPEAKING, realtime_session.STATE_THINKING):
        return  # 上一轮已自然结束：只是新一轮普通说话
    await _barge_in(sid, session)


async def _barge_in(sid: str, session) -> None:
    """确认后的急停，顺序 = 评审 §3.2：作废旧代 → 清渲染端 → 取消 RESPONSE/PLAYBACK。

    duplex 模式下旧 generation 被作废、在途管线任务被取消（LLM 连接随任务取消
    关闭）；旧 vc_interrupt 语义（llm_cancelled + vc_interrupted）保持不变。
    """
    duplex = session.mindbridge.get("duplex")
    tracker = duplex.get("tracker") if duplex else None
    stale_gen_id: int | None = None
    if tracker is not None:
        stale_gen = tracker.cancel_current("barge_in")
        stale_gen_id = stale_gen.generation_id if stale_gen is not None else None
        metrics = session.mindbridge.setdefault("barge_metrics", {"count": 0, "last_ms": None})
        metrics["count"] += 1
        from mindbridge.contracts.audio import now_ms as _now_ms
        start_ts = session.mindbridge.get("barge_start_ts_ms")
        if start_ts is not None:
            metrics["last_ms"] = int(_now_ms() - start_ts)

    session.llm_cancelled = True
    session.interrupted = True
    log.info("[MindBridge] %s | VAD 确认抢话（gen=%s），触发急停", sid, stale_gen_id)
    await interrupt_livetalking(sid, session, generation_id=stale_gen_id)

    if duplex is not None:
        active = duplex.get("active_task")
        if active is not None and not active.done():
            active.cancel()
        duplex["active_task"] = None

    # 语义与 vc_interrupt 完全一致：通知前端停止播放并准备新一轮录音
    try:
        sio = _sio_ref()
        if sio is not None:
            await sio.emit("vc_interrupted", {}, room=sid)
            if duplex is not None:
                await sio.emit("vc_duplex_state", {
                    "state": "interrupted",
                    "turn_id": tracker.turn_id if tracker is not None else None,
                    "generation_id": stale_gen_id,
                }, room=sid)
    except Exception:
        log.exception("[MindBridge] %s | 急停事件下发失败", sid)


_sio_instance: Any = None

#: 连接级用户身份（connect 时登记、disconnect 时清理），供会话绑定鉴权
#: （评审 §3.9：渲染 sessionid 必须绑定到真实用户，不能信任任意前端传入值）
_user_ids: dict[str, str] = {}


def set_sio(sio) -> None:
    """socket_events 注册时注入 AsyncServer 引用（glue 需要 emit）。"""
    global _sio_instance
    _sio_instance = sio


def set_user_id(sid: str, user_id: str) -> None:
    """connect 时登记用户身份。"""
    if user_id:
        _user_ids[sid] = user_id


def clear_user_id(sid: str) -> None:
    """disconnect 时清理用户身份。"""
    _user_ids.pop(sid, None)


def _sio_ref():
    return _sio_instance


def close_sink(session) -> None:
    """会话结束时释放 Sink（WS 连接、客户端连接池）。幂等。"""
    sink = session.mindbridge.pop("sink", None)
    if sink is not None:
        try:
            asyncio.ensure_future(sink.close())
        except Exception:
            log.exception("[MindBridge] Sink 关闭失败（不影响会话回收）")


# ========================================================================
#  Phase 2/3：全双工运行时（Orchestrator / GenerationTracker / EmotionBuffer /
#  SafetyGuard / BehaviorController / Metrics 的会话级挂载）
# ========================================================================

def get_duplex(session) -> dict[str, Any]:
    """会话级全双工运行时对象（懒创建，缓存在 session.mindbridge["duplex"]）。"""
    duplex = session.mindbridge.get("duplex")
    if duplex is not None:
        return duplex

    from mindbridge.contracts.events import EventBus
    from mindbridge.core.cancellation import GenerationTracker
    from mindbridge.core.emotion_buffer import EmotionBuffer
    from mindbridge.core.behavior_controller import BehaviorController
    from mindbridge.core.orchestrator import SessionOrchestrator
    from mindbridge.core.safety_guard import SafetyGuard
    from mindbridge.adapters.mindbasic.crisis_adapter import CrisisAdapter
    from mindbridge.observability.metrics import MetricsCollector

    bus = EventBus()
    tracker = GenerationTracker()
    duplex = {
        "bus": bus,
        "tracker": tracker,
        "orchestrator": SessionOrchestrator(tracker=tracker, bus=bus),
        "emotion_buffer": EmotionBuffer(),
        "safety_guard": SafetyGuard(bus, CrisisAdapter().assess),
        "behavior": BehaviorController(),
        "metrics": MetricsCollector(),
        "active_task": None,        # 在途管线任务（打断时取消）
        "last_directive": None,     # 最近一次行为决策（听态时应用姿态）
        "last_partial_text": "",    # 流式 ASR 的最近部分转写（语义判停用）
    }
    session.mindbridge["duplex"] = duplex
    return duplex


def duplex_stale(session, turn_id: int | None, generation_id: int | None) -> bool:
    """迟到分片拒绝：不是「当前轮次 + 当前 RUNNING generation」即过期。

    旧管线（无 turn/gen）返回 False 保持原语义（llm_cancelled 单独判断）。
    """
    if turn_id is None or generation_id is None:
        return False
    tracker = get_duplex(session).get("tracker")
    if tracker is None:
        return True  # 全双工上下文缺失：宁可丢弃也不泄漏旧轮音频
    return tracker.is_stale(turn_id, generation_id)


def begin_duplex_turn(session) -> tuple[int, Any]:
    """开启新轮次并创建一个新 generation，返回 (turn_id, generation)。"""
    tracker = get_duplex(session)["tracker"]
    turn_id = tracker.begin_turn()
    generation = tracker.new_generation()
    get_duplex(session)["emotion_buffer"].begin_turn(turn_id)
    return turn_id, generation


async def degrade_render(sid: str, session, reason: str) -> None:
    """WebRTC 渲染降级：释放 LiveTalking Sink，切回 Socket.IO 本地语音播报。

    触发来源：前端 /offer 失败、连接 failed/closed 后主动上报，或「模拟降级」
    演示按钮。降级后同一会话的后续 TTS 自动回退 vc_tts_chunk（见 _get_sink）。
    """
    if not session.lt_sessionid:
        return
    log.info("[MindBridge] %s | 渲染降级（%s），切回 Socket.IO 语音播报", sid, reason)
    sink = session.mindbridge.pop("sink", None)
    if sink is not None:
        try:
            await asyncio.wait_for(sink.close(), timeout=2.0)
        except Exception:
            log.exception("[MindBridge] %s | 降级关闭 Sink 失败（继续回退）", sid)
    session.lt_sessionid = ""
    try:
        sio = _sio_ref()
        if sio is not None:
            await sio.emit("vc_render_status", {
                "status": "degraded",
                "reason": reason,
            }, room=sid)
    except Exception:
        log.exception("[MindBridge] %s | vc_render_status 下发失败", sid)


def record_emotion_observations(
    session,
    turn_id: int,
    voice_result: dict[str, Any] | None,
    text_result: dict[str, Any] | None,
) -> None:
    """把本轮语音/文本情感结果写入 EmotionBuffer（面部由 vc_video_frame 写入）。

    观测时间窗按「本轮」标定（window_start/end 用当前单调时钟的窄窗近似）；
    低置信度观测也写入——门控在 snapshot 阶段统一处理（§3.6）。
    """
    from mindbridge.core.emotion_buffer import EmotionObservation, Modality

    buffer = get_duplex(session)["emotion_buffer"]
    now = time.monotonic()
    labels = ("happy", "sad", "angry", "surprised", "fearful", "disgusted", "neutral")
    for modality, result in ((Modality.VOICE, voice_result), (Modality.TEXT, text_result)):
        if not result or not result.get("probabilities"):
            continue
        probs = result["probabilities"]
        try:
            vector = [float(probs.get(label, 0.0)) for label in labels]
        except (TypeError, ValueError):
            continue
        buffer.record(EmotionObservation(
            modality=modality,
            probabilities=vector,
            labels=labels,
            confidence=float(result.get("confidence") or 0.0),
            timestamp=now,
            window_start=now - 0.5,
            window_end=now,
            turn_id=turn_id,
        ))


def record_visual_observation(session, turn_id: int, probabilities: dict[str, float], confidence: float) -> None:
    """把一次 DeepFace 面部观测写入 EmotionBuffer；未检测到人脸时不调用。"""
    from mindbridge.core.emotion_buffer import EmotionObservation, Modality

    buffer = get_duplex(session)["emotion_buffer"]
    now = time.monotonic()
    labels = ("happy", "sad", "angry", "surprised", "fearful", "disgusted", "neutral")
    vector = [float(probabilities.get(label, 0.0)) for label in labels]
    buffer.record(EmotionObservation(
        modality=Modality.VISUAL,
        probabilities=vector,
        labels=labels,
        confidence=confidence,
        timestamp=now,
        window_start=now - 1.0,
        window_end=now,
        turn_id=turn_id,
    ))


def decide_behavior(
    session,
    *,
    primary_emotion: str | None,
    confidence: float,
    coach_stage: str | None,
    safety_level: str | None,
) -> Any:
    """行为决策：融合结果 → BehaviorController → BehaviorDirective。

    决策结果缓存在 session（本轮的 TTS 风格立即用；姿态在回到 listening 时
    应用，避免 custom audiotype 音频劫持吞掉 TTS 语音——见 apply_posture）。
    """
    from mindbridge.core.behavior_controller import BehaviorInputs

    controller = get_duplex(session)["behavior"]
    directive = controller.decide(BehaviorInputs(
        primary_emotion=primary_emotion,
        confidence=float(confidence or 0.0),
        coach_stage=coach_stage,
        safety_level=safety_level,
        is_speaking=False,
    ))
    get_duplex(session)["last_directive"] = directive
    return directive


def current_tts_style(session) -> dict[str, str]:
    """本轮行为决策给出的 TTS 风格（语速/语气）；无决策时用中性默认。"""
    directive = get_duplex(session).get("last_directive")
    if directive is None:
        return {"emotion": "中性", "rate": "+0%"}
    return directive.as_tts_style()


#: BehaviorController 符号姿态名 → LiveTalking customopt 整数 audiotype。
#: base_avatar 用 ``custom_audiotype > 1`` 比较（base_asr.get_audio_frame），
#: 键必须是整数；整数键与 data/custom/customvideo_config.json 对齐
#: （listen=2 / nod=3 / smile=4 / serious=5）。
AVATAR_AUDIOTYPE_MAP = {"listen": 2, "nod": 3, "smile": 4, "serious": 5}


async def apply_posture(sid: str, session) -> None:
    """在 listening 态应用行为姿态（尽力而为旁路，失败不阻塞主链路）。

    只在非说话态应用：LiveTalking custom audiotype>1 会用动作音频循环替代
    TTS 队列（base_asr.get_audio_frame），说话中切姿态会吞掉回复语音。
    """
    if session.state != realtime_session.STATE_LISTENING:
        return
    directive = get_duplex(session).get("last_directive")
    if directive is None or not directive.avatar_audiotype:
        return
    audiotype_int = AVATAR_AUDIOTYPE_MAP.get(directive.avatar_audiotype)
    if audiotype_int is None:
        return
    sink = session.mindbridge.get("sink")
    if sink is None or not session.lt_sessionid:
        return
    from mindbridge.contracts.behavior import BehaviorCommand
    behavior = BehaviorCommand.of_directive(directive)
    try:
        # 语义协议优先（v2.5 render-worker 按形象清单翻译）；数值指令兜底兼容
        await sink.set_emotion_state({"avatar_audiotype": audiotype_int, "behavior": behavior})
        log.info("[MindBridge] %s | 姿态联动 audiotype=%s(%s)（%s）",
                 sid, directive.avatar_audiotype, audiotype_int, directive.source)
    except Exception:
        log.warning("[MindBridge] %s | 姿态切换失败（忽略）", sid, exc_info=True)
