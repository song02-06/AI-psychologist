"""LiveTalking 渲染输出 Sink（评审 v1.1 §3.5 下行音频通路）。

实现 :class:`~mindbridge.contracts.output.VoiceOutputSink` 协议，把 TTS 音频
投递给数字人渲染：

- PCM16 帧 → :class:`BoundedAudioQueue`（自动切帧、携带 generation 元数据），
  后台 feed 协程按 20ms 节奏经 WS ``/ws/audio/{sessionid}`` 推送；
- MP3/WAV 块 → 先缓冲，``flush()`` 时经 codec 解码为 16k/16bit/单声道 PCM 后
  打包 WAV 容器，一次 flush 一次 HTTP ``/humanaudio``；
- WS 建连/发送失败 → 重连一次，仍失败则降级到 HTTP ``/humanaudio`` 批量投递，
  并把绑定状态标记 DEGRADED（评审 §3.9 降级场景）；
- 未绑定渲染会话（无 lt_sessionid）→ 无目标会话可投递：帧留在有界队列等待
  绑定（硬上限 2s 生效、丢弃有统计），不向 HTTP 端发无效 sessionid 的请求。

重采样职责归属：codec 层契约（A2 的 ``decode_to_pcm16``）已保证输出为
16k/16bit/单声道 PCM，本 Sink 不再做二次重采样（不写用不到的兜底）。

打断语义（评审 §3.2 旧轮次音频不得泄漏）：先清本地队列与缓冲（按 generation
过滤），再通知渲染端；网络返回用有界等待，超时即放弃，不阻塞用户感知的急停。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Mapping

import websockets
from websockets.exceptions import WebSocketException

from mindbridge.contracts.audio import (
    AudioChunk,
    AudioContractError,
    AudioFormat,
    PCM_FRAME_BYTES,
    PCM_FRAME_MS,
    now_ms,
)
from mindbridge.contracts.session import SessionBinding
from mindbridge.adapters.livetalking.client import LiveTalkingClient, LiveTalkingError
from mindbridge.core.bounded_queue import BoundedAudioQueue, QueuedFrame, check_frame_alignment

log = logging.getLogger("mindbridge.adapters.livetalking.avatar_sink")

#: WS 单次建连超时（秒）
WS_CONNECT_TIMEOUT_S = 5.0
#: WS 建连/发送总尝试次数（首次 + 重连一次）
WS_ATTEMPTS = 2
#: HTTP 降级路径的批量投递阈值：攒够 0.5s 音频发一次 /humanaudio
HTTP_BATCH_BYTES = 32_000
#: 队列空闲多久后把 HTTP 缓冲尾货投递出去（秒）
HTTP_DRAIN_TIMEOUT_S = 0.5
#: 打断时等渲染端网络返回的上限（秒）；超时放弃（评审 §3.2 不阻塞急停）
INTERRUPT_NET_TIMEOUT_S = 0.5

CodecDecode = Callable[[bytes, AudioFormat], bytes]
"""codec 解码器：(原始编码字节, 格式) -> 16k/16bit/单声道 PCM bytes。"""


class LiveTalkingOutputSink:
    """数字人渲染输出适配器。必须在事件循环内使用。"""

    name = "livetalking"

    def __init__(
        self,
        base_url: str,
        ws_url: str,
        client: LiveTalkingClient | None = None,
        codec_decode: CodecDecode | None = None,
    ) -> None:
        self._client = client or LiveTalkingClient(base_url)
        self._ws_url = ws_url.rstrip("/")
        self._codec_decode = codec_decode

        self._queue = BoundedAudioQueue()
        self._binding: SessionBinding | None = None

        # WS 传输状态
        self._ws: Any | None = None
        self._degraded = False

        # HTTP 降级路径：按帧保留，可按 generation 过滤（打断不得泄漏旧音频）
        self._http_buffer: list[QueuedFrame] = []

        # MP3/WAV 编码缓冲（一次 flush 一次 HTTP）
        self._codec_buffer = bytearray()
        self._codec_fmt: AudioFormat | None = None
        self._codec_generation_id: int | None = None

        self._wake = asyncio.Event()
        self._feed_task: asyncio.Task | None = None
        self._closed = False

    # ─── 会话绑定 ────────────────────────────────────────────────────────

    async def bind_render_session(self, binding: SessionBinding) -> None:
        """记录渲染会话绑定；换绑到新 lt_sessionid 时复位降级状态与旧 WS。"""
        if (
            self._binding is not None
            and self._binding.lt_sessionid
            and binding.lt_sessionid != self._binding.lt_sessionid
        ):
            await self._discard_ws()
            self._degraded = False
        self._binding = binding
        # 未绑定等待中的 feed 循环立即重看绑定状态
        self._wake.set()

    # ─── 音频下发 ────────────────────────────────────────────────────────

    async def send_audio_chunk(self, chunk: AudioChunk) -> None:
        """下发一段音频：PCM16 入有界队列，MP3/WAV 入编码缓冲待 flush。"""
        if self._closed:
            return
        if chunk.format is AudioFormat.PCM16_16K_MONO:
            check_frame_alignment(chunk)
            self._queue.put(chunk)
        elif chunk.format in (AudioFormat.MP3, AudioFormat.WAV):
            self._buffer_codec_chunk(chunk)
        else:
            raise AudioContractError(f"不支持的音频格式: {chunk.format}")
        self._wake.set()
        self._ensure_feed_task()

    async def flush(self) -> None:
        """结束一个完整音频单位：先解码投递编码缓冲，再冲掉 HTTP 降级尾货。"""
        if self._codec_buffer:
            await self._flush_codec_buffer()
        if self._http_buffer:
            await self._push_http_buffer()

    async def interrupt(self, *, generation_id: int | None = None, reason: str = "") -> None:
        """急停：清本地队列与缓冲（按 generation），再通知渲染端 flush_talk。

        网络返回用有界等待——渲染端迟迟不响应不能拖住用户感知的急停
        （评审 §3.2：控制路径有独立超时预算）。
        """
        self._queue.drain_generation(generation_id)
        if generation_id is None:
            self._http_buffer.clear()
        else:
            self._http_buffer = [
                f for f in self._http_buffer if f.generation_id != generation_id
            ]
        if generation_id is None or generation_id == self._codec_generation_id:
            self._codec_buffer.clear()
            self._codec_fmt = None
            self._codec_generation_id = None

        session_id = self._session_id()
        if session_id is None:
            return
        try:
            await asyncio.wait_for(
                self._client.interrupt(session_id), timeout=INTERRUPT_NET_TIMEOUT_S
            )
        except (LiveTalkingError, asyncio.TimeoutError):
            log.warning(
                "[avatar_sink] 打断通知渲染端失败/超时（reason=%s），本地已清空，继续",
                reason,
            )

    async def set_emotion_state(self, directive: Mapping[str, Any]) -> None:
        """按行为指令切换姿态；未指定或未绑定时无副作用。

        v2.5 语义协议：directive 携带 ``behavior``（BehaviorCommand）时，
        WS 已连接则经控制帧下发语义指令（新 render-worker 按形象清单翻译）；
        WS 不可用回退 HTTP /set_audiotype 数值指令（旧 LiveTalking 兼容）。
        姿态切换是尽力而为的旁路：失败只记日志，不阻塞语音主链路。
        """
        behavior = directive.get("behavior")
        session_id = self._session_id()
        if session_id is None:
            return
        if behavior is not None and self._ws is not None and not self._ws.closed:
            try:
                await self._ws.send(json.dumps(behavior.to_wire()))
                return
            except (WebSocketException, OSError, TypeError):
                log.warning("[avatar_sink] WS 语义姿态下发失败，回退 HTTP 数值指令")
        audiotype = directive.get("avatar_audiotype")
        if audiotype is None:
            return
        try:
            await self._client.set_audiotype(session_id, str(audiotype))
        except LiveTalkingError:
            log.warning("[avatar_sink] set_audiotype(%s) 失败，忽略姿态切换", audiotype)

    async def close(self) -> None:
        """释放资源：取消后台任务、关 WS、关 HTTP 连接池。幂等。"""
        if self._closed:
            return
        self._closed = True
        if self._feed_task is not None:
            self._feed_task.cancel()
            try:
                await self._feed_task
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("[avatar_sink] feed 协程退出异常")
        await self._discard_ws()
        await self._client.close()

    # ─── 内部：传输选择与后台投递 ────────────────────────────────────────

    def _session_id(self) -> str | None:
        if self._binding is not None and self._binding.lt_sessionid:
            return self._binding.lt_sessionid
        return None

    def _use_ws(self) -> bool:
        return (
            self._binding is not None
            and self._binding.has_render_session()
            and not self._degraded
        )

    def _ws_uri(self) -> str:
        return f"{self._ws_url}/ws/audio/{self._binding.lt_sessionid}"

    def _buffer_codec_chunk(self, chunk: AudioChunk) -> None:
        if self._codec_buffer and self._codec_fmt is not chunk.format:
            raise AudioContractError(
                f"同一次 flush 内的编码块格式必须一致（{self._codec_fmt} != {chunk.format}）"
            )
        self._codec_fmt = chunk.format
        self._codec_generation_id = chunk.generation_id
        self._codec_buffer.extend(chunk.data)

    def _ensure_feed_task(self) -> None:
        if self._feed_task is not None and not self._feed_task.done():
            return
        self._feed_task = asyncio.ensure_future(self._feed_loop())

    async def _feed_loop(self) -> None:
        """后台消费队列帧：WS 按 20ms 节奏；降级走 HTTP 批量投递。

        未绑定（无 lt_sessionid）时不消费——/humanaudio 与 WS 都没有可投的
        目标会话，帧留在有界队列等待绑定，背压上限生效、丢弃有统计。
        HTTP 投递失败只记日志并丢弃本批（下一批自动重试）：一次网络抖动
        不应让整个播报链路永久死亡。
        """
        while True:
            if self._binding is None or not self._binding.lt_sessionid:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=HTTP_DRAIN_TIMEOUT_S)
                except asyncio.TimeoutError:
                    pass
                continue
            frame = self._queue.pop_frame()
            if frame is None:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=HTTP_DRAIN_TIMEOUT_S)
                except asyncio.TimeoutError:
                    if self._http_buffer:
                        try:
                            await self._push_http_buffer()
                        except LiveTalkingError:
                            log.warning("[avatar_sink] HTTP 尾货投递失败，本批丢弃")
                continue

            if self._use_ws():
                t0 = now_ms()
                if await self._send_over_ws(frame):
                    elapsed = now_ms() - t0
                    if elapsed < PCM_FRAME_MS:
                        await asyncio.sleep((PCM_FRAME_MS - elapsed) / 1000)
                    continue
            self._http_buffer.append(frame)
            if len(self._http_buffer) * PCM_FRAME_BYTES >= HTTP_BATCH_BYTES:
                try:
                    await self._push_http_buffer()
                except LiveTalkingError:
                    log.warning("[avatar_sink] HTTP 批量投递失败，本批丢弃")

    async def _send_over_ws(self, frame: QueuedFrame) -> bool:
        """WS 投递单帧；建连/发送失败重连一次，仍失败降级 HTTP。

        返回 True 表示已交付；False 表示该帧应转 HTTP 路径。
        """
        for attempt in range(WS_ATTEMPTS):
            try:
                if self._ws is None:
                    self._ws = await asyncio.wait_for(
                        websockets.connect(self._ws_uri(), open_timeout=WS_CONNECT_TIMEOUT_S),
                        timeout=WS_CONNECT_TIMEOUT_S,
                    )
                await self._ws.send(frame.data)
                return True
            except (WebSocketException, OSError, asyncio.TimeoutError) as exc:
                log.warning(
                    "[avatar_sink] WS 投递失败（第 %d 次）: %s", attempt + 1, exc
                )
                await self._discard_ws()
                if attempt + 1 < WS_ATTEMPTS:
                    continue
        self._degraded = True
        if self._binding is not None:
            self._binding.mark_degraded()
        log.warning("[avatar_sink] WS 连续 %d 次失败，降级到 HTTP /humanaudio", WS_ATTEMPTS)
        return False

    async def _discard_ws(self) -> None:
        if self._ws is None:
            return
        ws, self._ws = self._ws, None
        try:
            await ws.close()
        except (WebSocketException, OSError):
            # 连接已半死，close 握手失败是预期内的
            pass

    async def _push_http_buffer(self) -> None:
        """把 HTTP 降级缓冲打包成 WAV 容器投递 /humanaudio。"""
        if not self._http_buffer:
            return
        session_id = self._session_id()
        if session_id is None:
            raise LiveTalkingError(
                "未绑定渲染会话（lt_sessionid 为空），无法经 HTTP 投递音频",
                endpoint="/humanaudio",
                trace_id="nosess",
            )
        frames, self._http_buffer = self._http_buffer, []
        pcm = b"".join(f.data for f in frames)
        chunk = AudioChunk(
            data=pcm,
            generation_id=frames[-1].generation_id,
            turn_id=frames[-1].turn_id,
            seq=frames[0].seq,
        )
        await self._client.push_audio(session_id, chunk.to_wav_container())

    async def _flush_codec_buffer(self) -> None:
        """解码 MP3/WAV 缓冲 → PCM → WAV 容器 → 一次 /humanaudio。"""
        if self._codec_decode is None:
            raise LiveTalkingError(
                "未配置 codec_decode，无法解码 MP3/WAV 输出缓冲",
                endpoint="/humanaudio",
                trace_id="nocodec",
            )
        session_id = self._session_id()
        if session_id is None:
            raise LiveTalkingError(
                "未绑定渲染会话（lt_sessionid 为空），无法经 HTTP 投递音频",
                endpoint="/humanaudio",
                trace_id="nosess",
            )
        pcm16 = self._codec_decode(bytes(self._codec_buffer), self._codec_fmt)
        self._codec_buffer.clear()
        self._codec_fmt = None
        self._codec_generation_id = None
        # codec 契约保证 16k/16bit/单声道：直接包 WAV 容器，无需二次重采样
        chunk = AudioChunk(data=pcm16, format=AudioFormat.PCM16_16K_MONO)
        await self._client.push_audio(session_id, chunk.to_wav_container())
