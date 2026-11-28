"""LiveTalking HTTP API 客户端（评审 v1.1 §3.5 下行控制面）。

对 ``LiveTalking/server/routes.py`` 的 HTTP 接口做类型化封装：文本/音频投递、
打断、姿态切换、录制控制与状态查询。职责边界：

- 网络失败、超时、非 JSON 响应、业务 ``code != 0`` 一律包装为
  :class:`LiveTalkingError`，绝不向调用方抛裸 httpx 异常；
- 客户端本身只报错不降级——降级策略（改走原语音模式等）属于宿主胶水层的
  决策，本层不替上层做选择（评审 §3.9）。

响应统一约定 ``{"code":0,"msg":"ok","data":...}``；错误 ``{"code":-1,"msg":"..."}``。
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx


class LiveTalkingError(RuntimeError):
    """LiveTalking 调用失败：网络错误、超时、非 JSON 响应或业务 code != 0。

    ``trace_id`` 为 8 位短 id，用于在 MindBasic 与 LiveTalking 两侧日志中
    关联同一次失败；``endpoint`` 标明失败发生的接口路径。
    """

    def __init__(self, message: str, *, endpoint: str, trace_id: str) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.trace_id = trace_id

    def __str__(self) -> str:
        return f"[{self.trace_id}] {self.endpoint}: {super().__str__()}"


class LiveTalkingClient:
    """LiveTalking HTTP 客户端；内部复用 httpx 连接池，``close()`` 释放。"""

    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # transport 仅为测试注入点（httpx.MockTransport），业务路径不使用
        # trust_env=False：目标固定为本机/SSH 隧道的 LiveTalking，机器上的
        # HTTP_PROXY 等环境变量不应劫持直连（实测：NO_PROXY 含 [::1] 时
        # httpx 0.28 会直接解析崩溃）；transport 注入时该项自动失效，测试不受影响
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout),
            transport=transport,
            trust_env=False,
        )

    async def close(self) -> None:
        """关闭连接池；重复调用是幂等的（httpx 内部保证）。"""
        await self._client.aclose()

    async def push_audio(
        self, session_id: str, audio_bytes: bytes, filename: str = "chunk.wav"
    ) -> Any:
        """POST /humanaudio：整段音频文件投递（WAV/MP3 容器）。"""
        return await self._request(
            "POST",
            "/humanaudio",
            data={"sessionid": session_id},
            files={"file": (filename, audio_bytes, "audio/wav")},
        )

    async def push_text_echo(
        self, session_id: str, text: str, tts: dict[str, Any] | None = None
    ) -> Any:
        """POST /human type=echo：文本直推（tts 参数透传 voice/emotion 等）。"""
        payload: dict[str, Any] = {"sessionid": session_id, "text": text, "type": "echo"}
        if tts is not None:
            payload["tts"] = tts
        return await self._request("POST", "/human", json=payload)

    async def interrupt(self, session_id: str) -> Any:
        """POST /interrupt_talk：急停当前播报（服务端 flush_talk）。"""
        return await self._request(
            "POST", "/interrupt_talk", json={"sessionid": session_id}
        )

    async def set_audiotype(self, session_id: str, audiotype: str) -> Any:
        """POST /set_audiotype：切换姿态/动作编排状态。"""
        return await self._request(
            "POST",
            "/set_audiotype",
            json={"sessionid": session_id, "audiotype": audiotype},
        )

    async def record_start(self, session_id: str) -> Any:
        """POST /record type=start_record：开始录制。"""
        return await self._request(
            "POST", "/record", json={"sessionid": session_id, "type": "start_record"}
        )

    async def record_stop(self, session_id: str) -> Any:
        """POST /record type=end_record：结束录制。"""
        return await self._request(
            "POST", "/record", json={"sessionid": session_id, "type": "end_record"}
        )

    async def is_speaking(self, session_id: str) -> bool:
        """POST /is_speaking：查询数字人是否正在说话。"""
        data = await self._request("POST", "/is_speaking", json={"sessionid": session_id})
        return bool(data)

    async def release_session(self, session_id: str) -> Any:
        """POST /release_session：释放会话名额（幂等，重复释放视为成功）。"""
        return await self._request(
            "POST", "/release_session", json={"sessionid": session_id}
        )

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> Any:
        """统一请求包装：所有失败路径收敛为 LiveTalkingError。"""
        trace_id = uuid.uuid4().hex[:8]
        try:
            resp = await self._client.request(
                method, endpoint, data=data, json=json, files=files
            )
        except httpx.HTTPError as exc:
            # ConnectError/ReadTimeout/RemoteProtocolError 等均属 HTTPError 基类
            raise LiveTalkingError(
                f"请求失败: {type(exc).__name__}: {exc}",
                endpoint=endpoint,
                trace_id=trace_id,
            ) from exc
        if resp.status_code >= 400:
            raise LiveTalkingError(
                f"HTTP {resp.status_code}: {resp.text[:200]}",
                endpoint=endpoint,
                trace_id=trace_id,
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise LiveTalkingError(
                "响应不是合法 JSON",
                endpoint=endpoint,
                trace_id=trace_id,
            ) from exc
        if body.get("code") != 0:
            raise LiveTalkingError(
                body.get("msg") or f"code={body.get('code')}",
                endpoint=endpoint,
                trace_id=trace_id,
            )
        return body.get("data")
