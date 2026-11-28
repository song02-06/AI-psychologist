"""渲染进程原生音频上行 WS 路由（v2.5 §三.2：内聚为 render-worker 原生路由）。

接收主脑推送的合成音频（20ms PCM 帧，跨消息拼帧）与控制帧：

- ``{"cmd": "interrupt"}`` → flush_talk 清队列；
- ``{"cmd": "set_behavior", "state": "nod", "emotion": "sad", "intensity": 0.7}``
  → 语义行为指令：经会话携带的 AvatarManifest.state_map 翻译为本地
  audiotype（v2.5 §五.3 语义协议）；
- ``{"cmd": "set_audiotype", "audiotype": 2}`` → 旧协议兼容（V2 主脑直连）；
- ``{"cmd": "ping"}`` → 心跳。

会话解析默认走本进程 ``server.session_manager``（handler 内懒导入，保证本模块
可被渲染进程外的测试直接 import）；测试可通过 ``setup_audio_ws(app,
session_provider=...)`` 注入假 provider。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from aiohttp import WSMsgType, web

from mindbridge.contracts.audio import PcmAccumulator
from mindbridge.contracts.behavior import BehaviorCommand

_CODE_ERROR = -1

SessionProvider = Callable[[str], Any]
"""会话解析器：(sessionid) -> avatar 会话对象，不存在返回 None。"""


def _default_session_provider(sessionid: str) -> Any:
    from server.session_manager import session_manager

    return session_manager.get_session(sessionid)


async def _handle_control(ws: web.WebSocketResponse, session: Any, raw: str) -> None:
    try:
        cmd = json.loads(raw)
    except (ValueError, TypeError):
        await ws.send_json({"code": _CODE_ERROR, "msg": "invalid control frame"})
        return
    if not isinstance(cmd, dict):
        await ws.send_json({"code": _CODE_ERROR, "msg": "invalid control frame"})
        return
    action = cmd.get("cmd")
    if action == "interrupt":
        session.flush_talk()
        await ws.send_json({"code": 0, "msg": "ok"})
    elif action == "set_behavior":
        # 语义协议：manifest 翻译为本地 audiotype（未知姿态降级 idle=无动作）
        try:
            behavior = BehaviorCommand.from_wire(cmd)
        except ValueError:
            await ws.send_json({"code": _CODE_ERROR, "msg": "invalid set_behavior"})
            return
        manifest = getattr(session, "manifest", None)
        audiotype = manifest.resolve_audiotype(behavior.state) if manifest is not None else None
        if audiotype is None:
            # 未知姿态/无素材：回待机态（不做静默 no-op，语义更可观测）
            audiotype = manifest.resolve_audiotype("idle") if manifest is not None else 0
        session.set_custom_state(audiotype)
        await ws.send_json({
            "code": 0, "msg": "ok",
            "data": {"state": behavior.state, "audiotype": audiotype},
        })
    elif action == "set_audiotype":
        # 旧协议兼容（V2 主脑直连场景）
        audiotype = cmd.get("audiotype")
        if audiotype is None:
            await ws.send_json({"code": _CODE_ERROR, "msg": "missing audiotype"})
            return
        session.set_custom_state(audiotype)
        await ws.send_json({"code": 0, "msg": "ok"})
    elif action == "ping":
        await ws.send_json({"pong": True})
    else:
        await ws.send_json({"code": _CODE_ERROR, "msg": f"unknown cmd: {action}"})


async def audio_ws_handler(request: web.Request) -> web.WebSocketResponse:
    """GET /ws/audio/{sessionid}：接收 20ms PCM 帧并喂给 avatar 会话。"""
    sessionid = request.match_info["sessionid"]
    provider = request.app.get(WS_SESSION_PROVIDER_KEY) or _default_session_provider
    session = provider(sessionid)

    ws = web.WebSocketResponse(heartbeat=30.0)
    await ws.prepare(request)

    if session is None:
        await ws.send_json({"code": _CODE_ERROR, "msg": "session not found"})
        await ws.close()
        return ws

    # 上游分片边界不保证与 640B 帧对齐：跨消息拼帧后按 20ms 投递
    accumulator = PcmAccumulator()
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                for chunk in accumulator.feed(msg.data):
                    for frame in chunk.to_float32_frames():
                        session.put_audio_frame(frame, {})
            elif msg.type == WSMsgType.TEXT:
                await _handle_control(ws, session, msg.data)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        if not ws.closed:
            await ws.close()
    return ws


#: 会话 provider 的 app 键（AppKey 避免 aiohttp 字符串键告警）
WS_SESSION_PROVIDER_KEY = web.AppKey("ws_session_provider", SessionProvider)


def setup_audio_ws(app: web.Application, session_provider: SessionProvider | None = None) -> None:
    """注册 GET /ws/audio/{sessionid}。"""
    if session_provider is not None:
        app[WS_SESSION_PROVIDER_KEY] = session_provider
    app.router.add_get("/ws/audio/{sessionid}", audio_ws_handler)
