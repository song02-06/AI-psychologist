"""对「已在运行」的 LiveTalking 服务做端到端冒烟（本脚本不启动任何服务）。

覆盖融合方案的完整下行链路：WHEP 建会话 → /humanaudio 投递合成 WAV →
轮询 is_speaking → interrupt_talk → set_audiotype → record start/stop →
release_session。每步打印 PASS/FAIL，任一步失败 exit 1。

--no-webrtc 模式跳过媒体建连，只验证「session not found」负路径与接口可达性
（适用于未安装 aiortc 的环境）；带 --sessionid 时 WHEP 用 query 参数自定义会话。
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys
import time
import uuid
import wave

import numpy as np

#: WHEP 建连后的 ICE 连通等待上限（秒）
CONNECT_TIMEOUT_S = 30.0
#: is_speaking 轮询上限（秒）
SPEAKING_TIMEOUT_S = 15.0
#: 冒烟用正弦波时长（秒）
SMOKE_WAV_SECONDS = 1.0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="对已在运行的 LiveTalking 服务做端到端冒烟",
        epilog="依赖：httpx、numpy（MindBridge 基础依赖）；WHEP 步骤另需 aiortc。",
    )
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:8120",
        help="LiveTalking 服务地址（默认 http://127.0.0.1:8120）",
    )
    parser.add_argument(
        "--whep-path", default="/whep",
        help="WHEP 端点路径（LiveTalking app.py 注册为 /whep）",
    )
    parser.add_argument(
        "--sessionid", default=None,
        help="自定义 sessionid（经 WHEP query 参数传入）",
    )
    parser.add_argument(
        "--no-webrtc", action="store_true",
        help="跳过 WHEP 媒体步骤，只验证 session not found 负路径与接口可达性",
    )
    return parser


def _sine_wav(duration_s: float = SMOKE_WAV_SECONDS, freq_hz: float = 440.0) -> bytes:
    """脚本内合成 1s 440Hz 正弦 WAV（16k/16bit/单声道），不依赖外部文件。"""
    sample_rate = 16000
    t = np.arange(int(sample_rate * duration_s)) / sample_rate
    samples = (np.sin(2 * np.pi * freq_hz * t) * 0.6 * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


async def _wait_connected(pc, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pc.connectionState == "connected":
            return True
        if pc.connectionState == "failed":
            return False
        await asyncio.sleep(0.2)
    return False


async def _smoke_negative_path(client, base_url: str, steps: list[tuple[str, str, str]]) -> None:
    """--no-webrtc 模式：负路径 + 接口可达性。"""
    bogus = f"nonexistent-{uuid.uuid4().hex[:8]}"
    try:
        resp = await client.post("/is_speaking", json={"sessionid": bogus})
        body = resp.json() if resp.status_code == 200 else {}
        if resp.status_code == 200 and body.get("code") == -1:
            steps.append(("session not found 负路径", "pass", body.get("msg", "")))
        else:
            steps.append(
                ("session not found 负路径", "fail",
                 f"HTTP {resp.status_code} body={str(body)[:200]}")
            )
    except Exception as exc:
        steps.append(("session not found 负路径", "fail", repr(exc)))

    try:
        resp = await client.get("/")
        steps.append(("接口可达性", "pass", f"GET / → HTTP {resp.status_code}"))
    except Exception as exc:
        steps.append(("接口可达性", "fail", repr(exc)))


async def _smoke_webrtc(client, args, steps: list[tuple[str, str, str]]) -> None:
    """完整链路：WHEP 建会话 + 7 步 HTTP 冒烟。"""
    try:
        from aiortc import RTCPeerConnection, RTCSessionDescription
    except ImportError:
        print(
            "[FAIL] 未安装 aiortc，无法执行 WHEP 建连。\n"
            "安装：pip install aiortc av；或用 --no-webrtc 只做 HTTP 接口冒烟。"
        )
        steps.append(("WHEP 建会话", "fail", "缺少 aiortc 依赖"))
        return

    pc = RTCPeerConnection()
    try:
        # WHEP 客户端语义：offer 必须带 recvonly 的音频/视频 m-line。
        # 无轨道的空 offer 会让 LiveTalking 侧 aiortc 解析方向时崩溃
        # （rtc_manager._create_pc_and_answer 的 and_direction 拿不到 offerDirection）。
        pc.addTransceiver("audio", direction="recvonly")
        pc.addTransceiver("video", direction="recvonly")
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        url = f"{args.whep_path}" + (f"?sessionid={args.sessionid}" if args.sessionid else "")
        resp = await client.post(
            url, content=pc.localDescription.sdp, headers={"Content-Type": "application/sdp"}
        )
        if resp.status_code != 201:
            steps.append(
                ("WHEP 建会话", "fail", f"HTTP {resp.status_code}: {resp.text[:200]}")
            )
            return
        sessionid = resp.headers.get("X-Session-ID") or args.sessionid
        await pc.setRemoteDescription(RTCSessionDescription(sdp=resp.text, type="answer"))
        if not await _wait_connected(pc, CONNECT_TIMEOUT_S):
            steps.append(("WHEP 建会话", "fail", f"{CONNECT_TIMEOUT_S:.0f}s 未 connected"))
            return
        steps.append(("WHEP 建会话", "pass", f"sessionid={sessionid}"))
    except Exception as exc:
        steps.append(("WHEP 建会话", "fail", repr(exc)))
        return

    # ② push_audio：合成 1s 正弦 WAV 经 /humanaudio 投递
    try:
        wav_bytes = _sine_wav()
        resp = await client.post(
            "/humanaudio",
            data={"sessionid": sessionid},
            files={"file": ("smoke.wav", wav_bytes, "audio/wav")},
        )
        ok = resp.status_code == 200 and resp.json().get("code") == 0
        steps.append(("push_audio 投递合成 WAV", "pass" if ok else "fail",
                      f"HTTP {resp.status_code} {str(resp.json())[:120]}"))
        if not ok:
            return
    except Exception as exc:
        steps.append(("push_audio 投递合成 WAV", "fail", repr(exc)))
        return

    # ③ 轮询 is_speaking 直到 true
    speaking = False
    deadline = time.monotonic() + SPEAKING_TIMEOUT_S
    last_msg = ""
    while time.monotonic() < deadline:
        try:
            resp = await client.post("/is_speaking", json={"sessionid": sessionid})
            body = resp.json()
            if body.get("code") != 0:
                last_msg = body.get("msg", "")
                break
            if body.get("data") is True:
                speaking = True
                break
        except Exception as exc:
            last_msg = repr(exc)
            break
        await asyncio.sleep(0.2)
    steps.append(
        ("轮询 is_speaking 转 true", "pass" if speaking else "fail",
         f"{SPEAKING_TIMEOUT_S:.0f}s 内 speaking={speaking} {last_msg}")
    )

    # ④ interrupt_talk
    try:
        resp = await client.post("/interrupt_talk", json={"sessionid": sessionid})
        ok = resp.status_code == 200 and resp.json().get("code") == 0
        steps.append(("interrupt_talk", "pass" if ok else "fail",
                      f"HTTP {resp.status_code} {str(resp.json())[:120]}"))
    except Exception as exc:
        steps.append(("interrupt_talk", "fail", repr(exc)))

    # ⑤ set_audiotype（整数键：LiveTalking customopt 配置 listen=2/nod=3/smile=4/serious=5）
    try:
        resp = await client.post(
            "/set_audiotype", json={"sessionid": sessionid, "audiotype": 2}
        )
        ok = resp.status_code == 200 and resp.json().get("code") == 0
        steps.append(("set_audiotype", "pass" if ok else "fail",
                      f"HTTP {resp.status_code} {str(resp.json())[:120]}"))
    except Exception as exc:
        steps.append(("set_audiotype", "fail", repr(exc)))

    # ⑥ record start/stop（服务端不支持录制时跳过，不计失败）
    try:
        resp = await client.post(
            "/record", json={"sessionid": sessionid, "type": "start_record"}
        )
        await asyncio.sleep(0.5)
        resp2 = await client.post(
            "/record", json={"sessionid": sessionid, "type": "end_record"}
        )
        ok = (resp.status_code == 200 and resp2.status_code == 200
              and resp.json().get("code") == 0 and resp2.json().get("code") == 0)
        steps.append(("record start/stop", "pass" if ok else "skip",
                      f"HTTP {resp.status_code}/{resp2.status_code}"))
    except Exception as exc:
        steps.append(("record start/stop", "skip", repr(exc)))

    # ⑦ release_session
    try:
        resp = await client.post("/release_session", json={"sessionid": sessionid})
        ok = resp.status_code == 200 and resp.json().get("code") == 0
        steps.append(("release_session", "pass" if ok else "fail",
                      f"HTTP {resp.status_code} {str(resp.json())[:120]}"))
    except Exception as exc:
        steps.append(("release_session", "fail", repr(exc)))

    await pc.close()


def _report(steps: list[tuple[str, str, str]]) -> int:
    failed = 0
    for name, status, detail in steps:
        marker = {"pass": "[PASS]", "fail": "[FAIL]", "skip": "[SKIP]"}[status]
        print(f"{marker} {name}" + (f" — {detail}" if detail else ""))
        if status == "fail":
            failed += 1
    print(f"冒烟结束：{len(steps)} 步，失败 {failed} 步")
    return 1 if failed else 0


async def main() -> int:
    try:
        import httpx
    except ImportError:
        print("[FAIL] 未安装 httpx。安装指引：pip install httpx")
        return 2

    args = build_arg_parser().parse_args()
    steps: list[tuple[str, str, str]] = []
    # trust_env=False：本机/SSH 隧道直连 LiveTalking，不受机器代理环境变量影响
    # （HTTP_PROXY 等配置在部分机器上会让 httpx 误解析 NO_PROXY 条目直接崩掉）
    async with httpx.AsyncClient(
        base_url=args.base_url.rstrip("/"), timeout=10.0, trust_env=False
    ) as client:
        if args.no_webrtc:
            print("[INFO] --no-webrtc：跳过 WHEP 媒体步骤，仅做负路径与可达性验证")
            await _smoke_negative_path(client, args.base_url, steps)
        else:
            await _smoke_webrtc(client, args, steps)
    return _report(steps)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
