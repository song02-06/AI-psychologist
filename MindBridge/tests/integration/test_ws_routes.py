"""render-worker 原生 WS 路由集成测试（V2.6 Stage B：替代旧 ws_routes 副本）。

用 aiohttp test_utils 起裸 app + 假 session_provider（记录收到的帧与
flush/set_custom_state 调用），验证：跨消息拼帧、非对齐分片、interrupt、
set_audiotype、**set_behavior 语义翻译（manifest）**、ping、会话不存在、
非法控制帧、provider 注入。

导入安全：被测模块（render-worker/server/ws_routes.py）只依赖 mindbridge
契约与 aiohttp，不 import 渲染内核，可在 MindBasic venv 直接测。

测试是同步 def 内 asyncio.run()（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

# 被测模块在 render-worker（sys.path 注入；其模块级不 import 渲染内核）
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "render-worker"))

from server.ws_routes import setup_audio_ws  # noqa: E402
from mindbridge.contracts.audio import PCM_FRAME_BYTES, PCM_FRAME_SAMPLES  # noqa: E402


class FakeManifest:
    """假形象清单：语义状态 → audiotype。"""

    def __init__(self, state_map: dict[str, int]) -> None:
        self._map = state_map

    def resolve_audiotype(self, state: str) -> int | None:
        return self._map.get(state)


class FakeAvatar:
    """记录型假 avatar 会话：与 LiveTalking BaseAvatar 同名方法。"""

    def __init__(self, manifest: FakeManifest | None = None) -> None:
        self.frames: list[tuple[np.ndarray, dict]] = []
        self.flushes = 0
        self.audiotypes: list[int | str] = []
        self.speaking = False
        self.manifest = manifest

    def put_audio_frame(self, audio_chunk: np.ndarray, datainfo: dict = {}) -> None:
        self.frames.append((np.asarray(audio_chunk).copy(), dict(datainfo)))

    def flush_talk(self) -> None:
        self.flushes += 1

    def set_custom_state(self, audiotype, reinit: bool = True) -> None:
        self.audiotypes.append(audiotype)

    def is_speaking(self) -> bool:
        return self.speaking


def _run(coro_factory):
    """每个测试一个独立事件循环（不依赖 pytest-asyncio）。"""
    return asyncio.run(coro_factory())


def _int16_bytes(values: np.ndarray) -> bytes:
    return values.astype(np.int16).tobytes()


async def _make_client(sessions: dict[str, object]):
    provider = sessions.get

    async def factory():
        app = web.Application()
        setup_audio_ws(app, session_provider=provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        return client

    return await factory()


def test_binary_frames_reassembled_across_messages():
    """跨消息拼帧：非对齐分片（1000B + 280B）拼出 2 帧，帧内容按 int16 还原。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            part_a = np.arange(500, dtype=np.int16)          # 1000 字节
            part_b = np.arange(500, 640, dtype=np.int16)     # 280 字节（凑满 1280B = 2 帧）
            whole = np.concatenate([part_a, part_b])         # 640 样本
            await ws.send_bytes(_int16_bytes(part_a))
            await ws.send_bytes(_int16_bytes(part_b))
            await asyncio.sleep(0.05)                        # 等 handler 处理完
            assert len(avatar.frames) == 2
            for i, (frame, datainfo) in enumerate(avatar.frames):
                assert frame.shape == (PCM_FRAME_SAMPLES,)
                assert frame.dtype == np.float32
                assert datainfo == {}
                expected = whole[i * 320 : (i + 1) * 320].astype(np.float32) / 32768.0
                assert np.allclose(frame, expected)
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_aligned_binary_message():
    """单条对齐消息（640B）直接产生一帧。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            raw = np.arange(320, dtype=np.int16)
            await ws.send_bytes(_int16_bytes(raw))
            await asyncio.sleep(0.05)
            assert len(avatar.frames) == 1
            expected = raw.astype(np.float32) / 32768.0
            assert np.allclose(avatar.frames[0][0], expected)
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_interrupt_control_frame():
    """JSON 控制帧 interrupt → flush_talk()，并回 code 0。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "interrupt"})
            resp = await ws.receive_json(timeout=2)
            assert resp == {"code": 0, "msg": "ok"}
            assert avatar.flushes == 1
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_set_audiotype_control_frame():
    """JSON 控制帧 set_audiotype（旧协议兼容）→ set_custom_state(x)。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "set_audiotype", "audiotype": "smile"})
            resp = await ws.receive_json(timeout=2)
            assert resp == {"code": 0, "msg": "ok"}
            assert avatar.audiotypes == ["smile"]
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_set_behavior_translates_via_manifest():
    """语义指令 set_behavior → manifest 翻译 audiotype，并回传翻译结果。"""

    async def scenario():
        avatar = FakeAvatar(FakeManifest({"idle": 0, "nod": 3, "listen": 2}))
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({
                "cmd": "set_behavior", "state": "nod", "emotion": "sad", "intensity": 0.8,
            })
            resp = await ws.receive_json(timeout=2)
            assert resp == {"code": 0, "msg": "ok", "data": {"state": "nod", "audiotype": 3}}
            assert avatar.audiotypes == [3]
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_set_behavior_unknown_state_falls_back_to_idle():
    """未知姿态 → 降级 idle（可观测，不做静默 no-op）。"""

    async def scenario():
        avatar = FakeAvatar(FakeManifest({"idle": 0, "nod": 3}))
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "set_behavior", "state": "unknown_state"})
            resp = await ws.receive_json(timeout=2)
            assert resp["code"] == 0
            assert resp["data"]["audiotype"] == 0
            assert avatar.audiotypes == [0]
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_set_behavior_without_manifest_uses_idle_zero():
    """会话未携带 manifest → audiotype 0（待机态）。"""

    async def scenario():
        avatar = FakeAvatar()  # manifest=None
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "set_behavior", "state": "nod"})
            resp = await ws.receive_json(timeout=2)
            assert resp["code"] == 0 and resp["data"]["audiotype"] == 0
            assert avatar.audiotypes == [0]
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_set_behavior_invalid_payload_rejected():
    """非法 set_behavior 负载 → code -1。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "set_behavior"})  # 缺 state
            resp = await ws.receive_json(timeout=2)
            assert resp["code"] == -1
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_ping_pong():
    """ping 控制帧回 {"pong": true}。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "ping"})
            resp = await ws.receive_json(timeout=2)
            assert resp == {"pong": True}
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_unknown_session_gets_error_and_close():
    """会话不存在 → 回 code=-1 错误 JSON 后关闭连接。"""

    async def scenario():
        client = await _make_client({})
        try:
            ws = await client.ws_connect("/ws/audio/ghost")
            resp = await ws.receive_json(timeout=2)
            assert resp == {"code": -1, "msg": "session not found"}
            close_msg = await ws.receive(timeout=2)
            assert close_msg.type is WSMsgType.CLOSE
        finally:
            await client.close()

    _run(scenario)


def test_invalid_control_frame_keeps_connection():
    """非法 JSON/未知命令回错误但不断连（后续 ping 仍可用）。"""

    async def scenario():
        avatar = FakeAvatar()
        client = await _make_client({"s1": avatar})
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_str("not-json")
            resp = await ws.receive_json(timeout=2)
            assert resp == {"code": -1, "msg": "invalid control frame"}
            await ws.send_json({"cmd": "nope"})
            resp = await ws.receive_json(timeout=2)
            assert resp["code"] == -1 and "unknown cmd" in resp["msg"]
            await ws.send_json({"cmd": "ping"})
            resp = await ws.receive_json(timeout=2)
            assert resp == {"pong": True}
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_provider_called_with_sessionid():
    """provider 收到 URL 中的 sessionid。"""

    async def scenario():
        avatar = FakeAvatar()
        seen: list = []

        def provider(sessionid: str):
            seen.append(sessionid)
            return avatar if sessionid == "s1" else None

        app = web.Application()
        setup_audio_ws(app, session_provider=provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            ws = await client.ws_connect("/ws/audio/s1")
            await ws.send_json({"cmd": "ping"})
            await ws.receive_json(timeout=2)
            assert seen == ["s1"]
        finally:
            await ws.close()
            await client.close()

    _run(scenario)


def test_frame_size_constant():
    """协议常量：单帧 = 640 字节 = 320 样本（评审 §3.4 契约）。"""
    assert PCM_FRAME_BYTES == 640
    assert PCM_FRAME_SAMPLES == 320
