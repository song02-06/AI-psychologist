"""全双工数字人回环 e2e（v2改进 Phase 1+2+3 验收，无头驱动）。

链路：socket.io(8000) vc_start + LiveTalking /human 建会话 → 用产品自身
edge-tts 合成"用户话语" → decode_to_pcm16 → 60ms 分批 vc_pcm_frame 上行
→ 断言 VAD 判停 → 全双工轮次 → ASR → 融合/行为遥测 → LLM → TTS →
LiveTalking is_speaking=True → 播报中再次说话触发 Barge-in（确认窗）
→ 断言 vc_interrupted + 新轮接管 → 最后 vc_render_degrade 降级 →
断言 vc_render_status + 后续 TTS 回退 vc_tts_chunk（数字人不再开口）。

依赖：python-socketio[client]、httpx、soundfile（MindBasic venv 均具备）。
用法：.venv\\Scripts\\python.exe scripts\\e2e_duplex_loopback.py [--base 8000] [--lt 8010]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
import uuid
from pathlib import Path

# scripts/ 下运行时把项目根加入 sys.path（import app.* 需要）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import socketio

BASE_URL = "http://127.0.0.1:8100"
LT_URL = "http://127.0.0.1:8120"

#: 每步断言超时（秒）
STEP_TIMEOUT = 90

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""), flush=True)


class EventBox:
    """收集 socket 事件，按条件等待。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self._cond = asyncio.Condition()

    def put(self, event: str, data: dict) -> None:
        self.events.append((event, data))
        asyncio.ensure_future(self._wake())

    async def _wake(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def wait_for(self, event: str, timeout: float = STEP_TIMEOUT, predicate=None) -> dict | None:
        deadline = time.monotonic() + timeout
        async with self._cond:
            while True:
                for name, data in self.events:
                    if name == event and (predicate is None or predicate(data)):
                        return data
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(self._cond.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    return None

    def all_of(self, event: str) -> list[dict]:
        return [d for n, d in self.events if n == event]


async def build_speech_pcm(text: str) -> bytes:
    """用产品自身 TTS 合成话语并解码为 16k/16bit/单声道 PCM。"""
    from mindbridge.contracts.audio import AudioFormat
    from mindbridge.core.audio_codec import decode_to_pcm16

    from app.services.ai_lab import tts_service
    # edge-tts 是外部网络依赖：加超时保护，避免无头脚本挂死
    mp3 = await asyncio.wait_for(tts_service.synthesize_to_bytes(text), timeout=30)
    return decode_to_pcm16(mp3, AudioFormat.MP3)


async def obtain_token(base_url: str) -> str:
    """登录拿 JWT（socket connect 拒绝匿名连接）；账号不存在时先注册。"""
    phone = "13900007777"
    password = "Demo12345"
    async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=20) as c:
        r = await c.post("/api/v1/auth/login", json={"phone": phone, "password": password})
        token = (r.json().get("data") or {}).get("accessToken") if r.status_code == 200 else None
        if token:
            return token
        r = await c.post("/api/v1/auth/register", json={
            "phone": phone, "password": password, "nickname": "e2e回环",
            "gender": "girl", "privacy_agreed": True, "service_agreed": True,
        })
        if r.status_code in (200, 201):
            token = (r.json().get("data") or {}).get("accessToken")
            if token:
                return token
        r = await c.post("/api/v1/auth/login", json={"phone": phone, "password": password})
        token = (r.json().get("data") or {}).get("accessToken") if r.status_code == 200 else None
        if not token:
            raise RuntimeError(f"登录失败: {r.status_code} {r.text[:200]}")
        return token


async def create_lt_session(client: httpx.AsyncClient, sessionid: str):
    """WHEP 建会话（aiortc）：返回保持会话存活的 PeerConnection。

    与 e2e_smoke 相同的坑位防御：offer 必须带 recvonly 音/视频 m-line，
    空 offer 会让 LiveTalking 侧 aiortc 崩溃。
    """
    from aiortc import RTCPeerConnection, RTCSessionDescription

    pc = RTCPeerConnection()
    pc.addTransceiver("audio", direction="recvonly")
    pc.addTransceiver("video", direction="recvonly")
    offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    resp = await client.post(
        f"/whep?sessionid={sessionid}",
        content=pc.localDescription.sdp,
        headers={"Content-Type": "application/sdp"},
    )
    if resp.status_code != 201:
        await pc.close()
        raise RuntimeError(f"WHEP 建会话失败: HTTP {resp.status_code} {resp.text[:200]}")
    await pc.setRemoteDescription(RTCSessionDescription(sdp=resp.text, type="answer"))
    # ICE 连通与否不影响后续 WS/humanaudio 投递；等 3s 让服务端 PC 建好
    await asyncio.sleep(3)
    return pc


async def lt_is_speaking(client: httpx.AsyncClient, sessionid: str) -> bool:
    resp = await client.post("/is_speaking", json={"sessionid": sessionid})
    try:
        return bool(resp.json().get("data"))
    except Exception:
        return False


async def feed_utterance(sio: socketio.AsyncClient, box: EventBox, pcm: bytes, pause_ms: int = 1100):
    """把一段 PCM 按 60ms 分批上行，随后喂 pause_ms 静音触发判停。

    协议契约：负载必须是 640B（20ms）整数倍——与前端 AudioWorklet 输出对齐，
    解码尾部不足一帧的部分直接丢弃。
    """
    frame = 640
    batch = frame * 3
    pcm = pcm[: len(pcm) // frame * frame]
    for i in range(0, len(pcm), batch):
        await sio.emit("vc_pcm_frame", pcm[i:i + batch])
        await asyncio.sleep(0.06)
    silence = b"\x00" * (pause_ms // 20 * frame)
    for i in range(0, len(silence), batch):
        await sio.emit("vc_pcm_frame", silence[i:i + batch])
        await asyncio.sleep(0.06)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE_URL)
    parser.add_argument("--lt", default=LT_URL)
    args = parser.parse_args()

    lt_sessionid = f"loopback-{uuid.uuid4().hex[:12]}"
    box = EventBox()

    sio = socketio.AsyncClient()
    for ev in (
        "vc_asr_stream", "vc_asr_result", "vc_duplex_state", "vc_state_change",
        "vc_emotion_snapshot", "vc_behavior_safety", "vc_turn_metrics",
        "vc_interrupted", "vc_render_status", "vc_tts_chunk", "vc_llm_done",
        "vc_error", "vc_tts_start",
    ):
        sio.on(ev, handler=(lambda ev: lambda data: box.put(ev, data or {}))(ev))

    async with httpx.AsyncClient(base_url=args.lt, timeout=15, trust_env=False) as lt_client:
        # 0) LiveTalking 会话（WHEP 建连；PC 保持存活直至测试结束）
        lt_pc = None
        try:
            lt_pc = await create_lt_session(lt_client, lt_sessionid)
            check("LiveTalking WHEP 建会话", True, f"sessionid={lt_sessionid}")
        except Exception as exc:
            check("LiveTalking WHEP 建会话", False, repr(exc))
            return 1

        # 1) 登录 + socket 连接 + vc_start 绑定渲染会话
        token = await obtain_token(args.base)
        check("API 登录获取 JWT", bool(token))
        await sio.connect(args.base, auth={"token": token}, transports=["websocket"], wait_timeout=15)
        check("Socket.IO 连接", sio.connected)
        if not sio.connected:
            return 1
        await sio.emit("vc_start", {
            "consent": {"mic": True, "camera": True, "multimodal": True, "basis": "loopback-e2e"},
            "lt_sessionid": lt_sessionid,
        })
        ready = await box.wait_for("vc_state_change", timeout=30, predicate=lambda d: d.get("state") == "listening")
        check("vc_start → listening", ready is not None)

        # 2) 预热轮：冷启动模型（text_emotion/emotion2vec 等）加载耗时 2~3 分钟，
        #    正式断言前先跑一轮短对话把关键路径全部焐热，保证后续轮次时序稳定。
        warm = await build_speech_pcm("你好。")
        await feed_utterance(sio, box, warm)
        warm_done = await box.wait_for("vc_llm_done", timeout=300)
        check("预热轮完成（模型焐热）", warm_done is not None,
              (warm_done or {}).get("full_response", "")[:30] if warm_done else "")
        n_starts_before = len(box.all_of("vc_tts_start"))

        # 3) 第一轮：说话 → 判停 → 全双工轮次（流式字幕 / ASR / 遥测）
        speech = await build_speech_pcm("我最近复习压力特别大，晚上总是睡不着。")
        check("合成用户话语 PCM", len(speech) > 0, f"{len(speech)}B")
        await feed_utterance(sio, box, speech)

        partial = await box.wait_for("vc_asr_stream", timeout=60, predicate=lambda d: not d.get("is_final"))
        check("流式部分转写 vc_asr_stream(partial)", partial is not None,
              (partial or {}).get("text", "")[:40] if partial else "")
        thinking = await box.wait_for("vc_duplex_state", timeout=60, predicate=lambda d: d.get("state") == "thinking")
        check("VAD 判停 → 全双工轮次 thinking", thinking is not None)
        asr_final = await box.wait_for("vc_asr_result", timeout=90,
                                       predicate=lambda d: "复习压力" in (d.get("text") or ""))
        check("整句 ASR 定稿", asr_final is not None, (asr_final or {}).get("text", "")[:40] if asr_final else "")

        snapshot = await box.wait_for("vc_emotion_snapshot", timeout=120)
        check("vc_emotion_snapshot", snapshot is not None,
              f"fused={snapshot.get('fused', {}).get('label')}" if snapshot else "")
        behavior = await box.wait_for("vc_behavior_safety", timeout=60)
        check("vc_behavior_safety", behavior is not None,
              f"audiotype={behavior.get('audiotype')}" if behavior else "")

        # 4) 播报中抢话（Barge-in）：本句 TTS 合成一开始就插话——管线仍在
        #    synthesizing（state=speaking），确认窗后触发打断；新轮无缝接管。
        speech2 = await build_speech_pcm("那该怎么办呢。")  # 提前合成，插话零延迟
        t1_deadline = time.monotonic() + 120
        while time.monotonic() < t1_deadline:
            if len(box.all_of("vc_tts_start")) > n_starts_before:
                break
            await asyncio.sleep(0.1)
        check("第一轮 TTS 合成开始", len(box.all_of("vc_tts_start")) > n_starts_before)

        await feed_utterance(sio, box, speech2)
        interrupted = await box.wait_for("vc_interrupted", timeout=60)
        check("Barge-in vc_interrupted", interrupted is not None)
        dup_interrupted = await box.wait_for("vc_duplex_state", timeout=15,
                                             predicate=lambda d: d.get("state") == "interrupted")
        check("vc_duplex_state interrupted", dup_interrupted is not None)
        asr2 = await box.wait_for("vc_asr_result", timeout=90,
                                  predicate=lambda d: (d.get("text", "").strip() == "那该怎么办呢。"
                                                       or d.get("text", "").strip().startswith("那该怎么办")))
        check("打断后新轮接管（第二轮 ASR）", asr2 is not None)

        # 5) 数字人真实开口：打断后的新轮完整回复 → Sink → LiveTalking 开口
        speaking = False
        for _ in range(450):  # 90s：覆盖新轮 ASR/LLM/TTS 全程
            if await lt_is_speaking(lt_client, lt_sessionid):
                speaking = True
                break
            await asyncio.sleep(0.2)
        check("LiveTalking is_speaking=True（数字人开口）", speaking)

        llm2 = await box.wait_for("vc_llm_done", timeout=120)
        check("打断后第二轮回复完成 vc_llm_done", llm2 is not None,
              (llm2 or {}).get("full_response", "")[:40] if llm2 else "")

        # 6) 轮次遥测（第二轮完成时下发；含打断耗时）
        metrics = await box.wait_for("vc_turn_metrics", timeout=30)
        check("vc_turn_metrics", metrics is not None,
              f"first_audio_ms={metrics.get('first_audio_ms')} interrupt_ms={metrics.get('interrupt_ms')}" if metrics else "")

        # 7) 渲染降级：vc_render_degrade → vc_render_status → 后续 TTS 回退本地下发
        await sio.emit("vc_render_degrade", {"reason": "e2e_simulate"})
        degraded = await box.wait_for("vc_render_status", timeout=30, predicate=lambda d: d.get("status") == "degraded")
        check("vc_render_status degraded", degraded is not None)

        speech3 = await build_speech_pcm("谢谢你的建议。")
        before_chunks = len(box.all_of("vc_tts_chunk"))
        await feed_utterance(sio, box, speech3)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if len(box.all_of("vc_tts_chunk")) > before_chunks:
                break
            await asyncio.sleep(0.2)
        chunk_arrived = len(box.all_of("vc_tts_chunk")) > before_chunks
        check("降级后 TTS 回退 vc_tts_chunk 本地下发", chunk_arrived)

        # 8) 全程无 vc_error
        errors = box.all_of("vc_error")
        check("全程无 vc_error", len(errors) == 0, str(errors[0]) if errors else "")

        await sio.disconnect()
        try:
            await lt_client.post("/release_session", json={"sessionid": lt_sessionid})
        except Exception:
            pass  # 清理失败不影响测试结论（服务端超时回收兜底）
        if lt_pc is not None:
            try:
                await lt_pc.close()
            except Exception:
                pass

    passed = sum(1 for _, ok, _ in _results if ok)
    print(f"\n回环 e2e 结束：{passed}/{len(_results)} 步通过")
    return 0 if passed == len(_results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
