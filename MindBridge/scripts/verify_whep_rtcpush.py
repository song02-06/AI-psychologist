"""WHEP / RTCPush 传输链路验证脚本（评审 v1.1 附录：渲染通道验收）。

不启动、不修改 LiveTalking，只针对「已在运行」的 LiveTalking 服务做媒体层验证：

whep 模式（默认）：用 aiortc 建 PeerConnection，向 LiveTalking 的
``POST /whep`` 提交 SDP offer，等待 ICE 连通后统计音视频帧、估算 fps，
可选把收到的音频 dump 成 WAV，最后 release_session。

rtcpush 模式：本机起一个 aiohttp 接收端（默认 127.0.0.1:8011/push），
LiveTalking 以 transport=rtcpush 启动时会主动把 SDP offer POST 过来，
本脚本回 answer 后统计到达的音视频帧。

依赖：whep 模式需要 aiortc（pip install aiortc av）；
rtcpush 模式还需要 aiohttp。缺少依赖时打印明确安装指引并退出（exit 2），
``--help`` 不加载任何可选依赖。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
import wave
from typing import Any

#: 等待 ICE 连通的上限（秒）
CONNECT_TIMEOUT_S = 30.0
#: rtcpush 模式等待 LiveTalking 推流的上限（秒）
PUSH_WAIT_TIMEOUT_S = 60.0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="验证 LiveTalking 的 WHEP / RTCPush 媒体链路",
        epilog=(
            "依赖：whep 模式需 aiortc（pip install aiortc av）；"
            "rtcpush 模式另需 aiohttp（pip install aiohttp）。"
            "缺少依赖时本脚本 exit 2。"
        ),
    )
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:8120",
        help="LiveTalking 服务地址（默认 http://127.0.0.1:8120）",
    )
    parser.add_argument(
        "--mode", choices=["whep", "rtcpush"], default="whep",
        help="验证模式：whep=客户端建连（默认），rtcpush=本机接收端等推流",
    )
    parser.add_argument(
        "--whep-path", default="/whep",
        help="WHEP 端点路径（LiveTalking app.py 注册为 /whep，默认 /whep）",
    )
    parser.add_argument(
        "--sessionid", default=None,
        help="自定义 sessionid（whep 模式经 query 参数传入；不传则由服务端分配）",
    )
    parser.add_argument(
        "--duration", type=float, default=10.0,
        help="连通后统计时长（秒，默认 10）",
    )
    parser.add_argument(
        "--record-audio", default=None,
        help="把收到的音频轨道 dump 为该路径的 WAV 文件（仅 whep 模式）",
    )
    parser.add_argument(
        "--push-url", default=None,
        help="rtcpush 模式提示给 LiveTalking 的 push_url（默认 http://<listen>/push）",
    )
    parser.add_argument(
        "--listen", default="127.0.0.1:8011",
        help="rtcpush 模式本机接收端监听地址（默认 127.0.0.1:8011）",
    )
    return parser


def _post_sdp(url: str, sdp: str) -> tuple[int, str, dict[str, str]]:
    """POST 裸 SDP offer，返回 (状态码, 响应文本, 响应头)。失败退出。"""
    req = urllib.request.Request(
        url,
        data=sdp.encode("utf-8"),
        headers={"Content-Type": "application/sdp"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), {
                k.lower(): v for k, v in resp.headers.items()
            }
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), {
            k.lower(): v for k, v in exc.headers.items()
        }
    except urllib.error.URLError as exc:
        print(f"[FAIL] 无法连接 {url}: {exc}")
        raise SystemExit(1)


def _post_json(url: str, payload: dict[str, Any]) -> None:
    """POST JSON（release_session 等清理调用），失败只告警不中断。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        print(f"[WARN] {url} 返回 HTTP {exc.code}")
    except urllib.error.URLError as exc:
        print(f"[WARN] {url} 请求失败: {exc}")


async def _wait_connected(pc: Any, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pc.connectionState == "connected":
            return True
        if pc.connectionState == "failed":
            return False
        await asyncio.sleep(0.2)
    return False


async def _receive_track(
    track: Any, counters: dict[str, int], audio_frames: list[Any]
) -> None:
    """持续接收一条轨道；视频只计数，音频按需收集（dump WAV 用）。"""
    while True:
        frame = await track.recv()
        if track.kind == "video":
            counters["video"] += 1
        else:
            counters["audio"] += 1
            if audio_frames is not None:
                audio_frames.append(frame)


def _dump_wav(path: str, frames: list[Any]) -> None:
    """把收到的 aiortc AudioFrame 列表写成 16-bit 单声道 WAV。"""
    import numpy as np

    if not frames:
        print("[WARN] 未收到音频帧，不写 WAV 文件")
        return
    sample_rate = frames[0].sample_rate
    channels: list[np.ndarray] = []
    for frame in frames:
        nd = frame.to_ndarray()  # (channels, samples) int16
        if nd.ndim > 1:
            nd = nd[0]  # 只取第一路声道
        channels.append(nd.astype(np.int16, copy=False))
    pcm = np.concatenate(channels)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    print(f"[INFO] 音频已写入 {path}（{len(pcm)} 样本 @ {sample_rate}Hz）")


async def verify_whep(args: argparse.Namespace) -> int:
    try:
        from aiortc import RTCPeerConnection, RTCSessionDescription
    except ImportError:
        print(
            "[FAIL] 未安装 aiortc，无法执行 WHEP 验证。\n"
            "安装指引（MindBridge 侧环境）：pip install aiortc av"
        )
        return 2

    pc = RTCPeerConnection()
    counters = {"video": 0, "audio": 0}
    audio_frames: list[Any] = []
    recv_tasks: list[asyncio.Task] = []

    @pc.on("track")
    def on_track(track: Any) -> None:
        print(f"[INFO] 收到轨道: kind={track.kind}")
        recv_tasks.append(
            asyncio.ensure_future(_receive_track(track, counters, audio_frames))
        )

    offer = await pc.createOffer()
    await pc.setLocalDescription(offer)

    url = f"{args.base_url.rstrip('/')}{args.whep_path}"
    if args.sessionid:
        url += f"?sessionid={args.sessionid}"
    status, answer_sdp, headers = _post_sdp(url, pc.localDescription.sdp)
    if status != 201:
        print(f"[FAIL] WHEP 应答失败：HTTP {status}，body: {answer_sdp[:300]}")
        return 1
    sessionid = headers.get("x-session-id") or args.sessionid
    print(f"[PASS] WHEP answer 已接收，sessionid={sessionid}")

    await pc.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))
    if not await _wait_connected(pc, CONNECT_TIMEOUT_S):
        print(f"[FAIL] {CONNECT_TIMEOUT_S:.0f}s 内未进入 connected（当前 {pc.connectionState}）")
        return 1
    print("[PASS] PeerConnection 已 connected")

    t0 = time.monotonic()
    while time.monotonic() - t0 < args.duration:
        await asyncio.sleep(0.5)
        print(
            f"[INFO] 已运行 {time.monotonic() - t0:.1f}s, "
            f"视频帧={counters['video']}, 音频帧={counters['audio']}"
        )
    fps = counters["video"] / args.duration if args.duration > 0 else 0.0
    print(f"[RESULT] 视频帧率估算={fps:.2f} fps, 音频帧总数={counters['audio']}")

    if args.record_audio:
        _dump_wav(args.record_audio, audio_frames)

    for task in recv_tasks:
        task.cancel()
    await pc.close()
    if sessionid:
        _post_json(f"{args.base_url.rstrip('/')}/release_session", {"sessionid": sessionid})
    if counters["video"] == 0:
        print("[FAIL] 统计时长内未收到视频帧")
        return 1
    print("[PASS] 音视频轨道数据到达正常")
    return 0


async def verify_rtcpush(args: argparse.Namespace) -> int:
    try:
        from aiohttp import web
        from aiortc import RTCPeerConnection, RTCSessionDescription
    except ImportError as exc:
        print(
            f"[FAIL] 未安装 {exc.name}，无法执行 rtcpush 验证。\n"
            "安装指引：pip install aiohttp aiortc av"
        )
        return 2

    host, _, port_str = args.listen.rpartition(":")
    port = int(port_str) if port_str.isdigit() else 8011
    counters = {"video": 0, "audio": 0}
    pcs: set[Any] = set()
    app = web.Application()

    async def push_handler(request: web.Request) -> web.Response:
        sdp = await request.text()
        pc = RTCPeerConnection()
        pcs.add(pc)

        @pc.on("track")
        def on_track(track: Any) -> None:
            print(f"[INFO] 收到轨道: kind={track.kind}")
            asyncio.ensure_future(_receive_track(track, counters, None))

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        print(f"[INFO] {request.path} 收到 offer（{len(sdp)} 字节），已回 answer")
        return web.Response(text=pc.localDescription.sdp, content_type="application/sdp")

    # LiveTalking 对 k>0 的会话会把 push_url 拼成 /push1、/push2…，一并注册
    app.router.add_post("/push", push_handler)
    app.router.add_post("/push{num:[0-9]+}", push_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    push_url = args.push_url or f"http://{host}:{port}/push"
    print(f"[INFO] 本机接收端已启动：http://{host}:{port}/push")
    print(
        f"[GUIDE] 把 LiveTalking 配置改为 transport=rtcpush、push_url={push_url} "
        "后启动 LiveTalking（sessionid 由 LiveTalking 按 max_session 自动编号 0..n-1）"
    )

    deadline = time.monotonic() + PUSH_WAIT_TIMEOUT_S
    while time.monotonic() < deadline and counters["video"] == 0:
        await asyncio.sleep(0.5)
    if counters["video"] == 0:
        print(f"[FAIL] {PUSH_WAIT_TIMEOUT_S:.0f}s 内未收到推流（请确认 LiveTalking 已按上述配置启动）")
        await runner.cleanup()
        return 1
    print("[PASS] 已收到 LiveTalking 推送的轨道")

    t0 = time.monotonic()
    while time.monotonic() - t0 < args.duration:
        await asyncio.sleep(0.5)
        print(
            f"[INFO] 已统计 {time.monotonic() - t0:.1f}s, "
            f"视频帧={counters['video']}, 音频帧={counters['audio']}"
        )
    fps = counters["video"] / args.duration if args.duration > 0 else 0.0
    print(f"[RESULT] 视频帧率估算={fps:.2f} fps, 音频帧总数={counters['audio']}")

    for pc in list(pcs):
        await pc.close()
    await runner.cleanup()
    print("[PASS] rtcpush 验证完成")
    return 0


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.mode == "whep":
        return asyncio.run(verify_whep(args))
    return asyncio.run(verify_rtcpush(args))


if __name__ == "__main__":
    sys.exit(main())
