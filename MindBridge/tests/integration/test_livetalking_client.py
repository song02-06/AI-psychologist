"""LiveTalkingClient 集成测试（httpx.MockTransport，不发起真实网络请求）。

覆盖：成功路径（multipart 字段、JSON 负载、返回值）、session not found、
超时、断连、非 JSON 响应——所有失败必须收敛为 LiveTalkingError（带 trace_id
与 endpoint），绝不向上抛裸 httpx 异常。

测试是同步 def 内 asyncio.run()（不依赖 pytest-asyncio）。
"""

import asyncio
import json

import httpx
import pytest

from mindbridge.adapters.livetalking.client import LiveTalkingClient, LiveTalkingError


def _client(routes: dict[str, object]) -> LiveTalkingClient:
    def handler(request: httpx.Request) -> httpx.Response:
        entry = routes.get(request.url.path)
        if entry is None:
            return httpx.Response(404, text="not found")
        if isinstance(entry, Exception):
            raise entry
        return entry

    return LiveTalkingClient(
        "http://live.test/", timeout=1.0, transport=httpx.MockTransport(handler)
    )


def test_push_audio_multipart_success():
    """push_audio 成功路径：code 0 返回，无异常。"""

    async def scenario():
        client = _client({"/humanaudio": httpx.Response(200, json={"code": 0, "msg": "ok"})})
        try:
            assert await client.push_audio("s1", b"\x00" * 640) is None
        finally:
            await client.close()

    asyncio.run(scenario())


def test_push_audio_multipart_fields_captured():
    """校验 multipart 请求体的真实字段（接口字段名与 LiveTalking 一致）。"""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content"] = request.content
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    async def scenario():
        client = LiveTalkingClient(
            "http://live.test", transport=httpx.MockTransport(handler)
        )
        try:
            await client.push_audio("s1", b"WAVDATA", filename="custom.wav")
        finally:
            await client.close()

    asyncio.run(scenario())
    body = captured["content"]
    assert b'name="sessionid"' in body and b"s1" in body
    assert b'filename="custom.wav"' in body
    assert b"WAVDATA" in body


def test_push_text_echo_payload():
    """push_text_echo 发送 type=echo；tts 参数按需透传。"""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    async def scenario():
        client = LiveTalkingClient(
            "http://live.test", transport=httpx.MockTransport(handler)
        )
        try:
            await client.push_text_echo("s1", "你好", tts={"emotion": "温和"})
        finally:
            await client.close()

    asyncio.run(scenario())
    assert captured["json"] == {
        "sessionid": "s1",
        "text": "你好",
        "type": "echo",
        "tts": {"emotion": "温和"},
    }


def test_is_speaking_returns_bool():
    """is_speaking 把 data:bool 原样返回。"""

    async def scenario():
        client = _client(
            {"/is_speaking": httpx.Response(200, json={"code": 0, "msg": "ok", "data": True})}
        )
        try:
            assert await client.is_speaking("s1") is True
        finally:
            await client.close()

        client2 = _client(
            {"/is_speaking": httpx.Response(200, json={"code": 0, "msg": "ok", "data": False})}
        )
        try:
            assert await client2.is_speaking("s1") is False
        finally:
            await client2.close()

    asyncio.run(scenario())


def test_control_endpoints_success():
    """interrupt / set_audiotype / record / release 成功路径（返回 code 0）。"""

    async def scenario():
        ok = httpx.Response(200, json={"code": 0, "msg": "ok"})
        client = _client(
            {
                "/interrupt_talk": ok,
                "/set_audiotype": ok,
                "/record": ok,
                "/release_session": ok,
            }
        )
        try:
            await client.interrupt("s1")
            await client.set_audiotype("s1", "smile")
            await client.record_start("s1")
            await client.record_stop("s1")
            await client.release_session("s1")
        finally:
            await client.close()

    asyncio.run(scenario())


def test_session_not_found_raises_livetalking_error():
    """服务端 code=-1（session not found）→ LiveTalkingError，带端点与 trace_id。"""

    async def scenario():
        client = _client(
            {"/human": httpx.Response(200, json={"code": -1, "msg": "session not found"})}
        )
        try:
            with pytest.raises(LiveTalkingError) as excinfo:
                await client.push_text_echo("ghost", "你好")
            assert excinfo.value.endpoint == "/human"
            assert "session not found" in str(excinfo.value)
            assert len(excinfo.value.trace_id) == 8
        finally:
            await client.close()

    asyncio.run(scenario())


def test_timeout_wrapped_as_livetalking_error():
    """读超时（ReadTimeout）包装为 LiveTalkingError，裸 httpx 异常不外泄。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=request)

    async def scenario():
        client = LiveTalkingClient(
            "http://live.test", transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(LiveTalkingError) as excinfo:
                await client.is_speaking("s1")
            assert isinstance(excinfo.value.__cause__, httpx.ReadTimeout)
            assert excinfo.value.endpoint == "/is_speaking"
        finally:
            await client.close()

    asyncio.run(scenario())


def test_disconnect_wrapped_as_livetalking_error():
    """断连（ConnectError）包装为 LiveTalkingError。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async def scenario():
        client = LiveTalkingClient(
            "http://live.test", transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(LiveTalkingError) as excinfo:
                await client.release_session("s1")
            assert isinstance(excinfo.value.__cause__, httpx.ConnectError)
            assert excinfo.value.endpoint == "/release_session"
        finally:
            await client.close()

    asyncio.run(scenario())


def test_non_json_response_raises():
    """非 JSON 响应（服务端异常页）→ LiveTalkingError。"""

    async def scenario():
        client = _client({"/interrupt_talk": httpx.Response(200, text="<html>oops</html>")})
        try:
            with pytest.raises(LiveTalkingError, match="JSON"):
                await client.interrupt("s1")
        finally:
            await client.close()

    asyncio.run(scenario())


def test_http_500_raises():
    """HTTP >= 400 直接报错（LiveTalking 业务错误走 code=-1，非 2xx 视为服务故障）。"""

    async def scenario():
        client = _client({"/release_session": httpx.Response(500, text="internal error")})
        try:
            with pytest.raises(LiveTalkingError, match="HTTP 500"):
                await client.release_session("s1")
        finally:
            await client.close()

    asyncio.run(scenario())


def test_close_idempotent():
    """连接池关闭幂等。"""

    async def scenario():
        client = _client({})
        await client.close()
        await client.close()

    asyncio.run(scenario())
