"""阿里云 DashScope 流式 TTS Provider（HTTP SSE 协议，qwen3-tts-flash）。

2026-11-28 Token Plan Key 实测结论（驱动本次重写）：
- 旧 WS realtime 协议（``qwen-audio-3.0-tts-plus`` + ``api-ws/v1/realtime``，
  镜像 LiveTalking qwentts）对 Token Plan 已失效：服务端返回
  ``code=1007 Request voice is invalid``（白名单外的模型，错误信息有误导性）；
- 可用路径：``MultiModalConversation.call(stream=True)`` 的 HTTP SSE 流式，
  模型 ``qwen3-tts-flash``，实测首块 1.26s、14 块 180KB 音频正常产出。

协议形态（实测）：每个 SSE 项 ``output.audio.data`` 为 base64 的 **WAV 片段**
（RIFF 头仅出现在第一块；fmt=24kHz/16bit/单声道），拼装后重采样到
16kHz/20ms 帧对齐，与 WS 旧版下游契约完全一致。

能力边界（如实声明）：
- ``emotion``/``rate`` 风格透传仅 ``qwen3-tts-instruct-flash`` 系支持
  （``instructions`` 参数）；Token Plan 实测 instruct 模型未放行，因此
  默认 flash 模型下风格参数被忽略（记 debug 日志），情绪联动仍由
  edge-tts 路径承担；
- 首包延迟 ~1.3s（HTTP 建连 + 首块），高于旧 WS 实时目标，GPU 压测时
  以实测 P95 为准。

对外接口与 TTSProvider 协议不变：``stream()`` / ``cancel()`` /
``first_packet_ms``，brain-server 接入无需改动。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Iterator, Mapping

import numpy as np

from mindbridge.contracts.audio import (
    AudioChunk,
    AudioFormat,
    PCM_FRAME_BYTES,
    PCM_SAMPLE_RATE,
    now_ms,
)
from mindbridge.core.audio_codec import StreamingResampler, float32_to_pcm16
from mindbridge.providers.tts.base import TTSConfigError, TTSRequestError

log = logging.getLogger("mindbridge.providers.tts.aliyun")

#: 默认模型（Token Plan 实测可用）；可用环境变量 ALIYUN_TTS_MODEL 覆盖
DEFAULT_MODEL = "qwen3-tts-flash"
#: 默认音色（官方系统音色表：Cherry = 阳光正向女声，适合心理教练）
DEFAULT_VOICE = "Cherry"
#: dashscope 输出固定 24kHz/16bit/单声道（WAV fmt 块实测）
SRC_SAMPLE_RATE = 24_000
#: 等待 dashscope 响应的上限
_RESPONSE_TIMEOUT_S = 60.0


def _build_instructions(style: Mapping[str, str]) -> str:
    """风格参数 → instruct 系模型的自然语言指令（flash 模型不支持，返回空）。"""
    parts: list[str] = []
    emotion = style.get("emotion")
    rate = style.get("rate")
    if emotion:
        parts.append(f"语气{emotion}")
    if rate:
        parts.append(f"语速{rate.strip('+')}")
    return "，".join(parts)


def _parse_wav_header(buf: bytes) -> tuple[int, int]:
    """解析 WAV 头，返回 (data_offset, sample_rate)。

    校验 RIFF/WAVE 标记并遍历块找 fmt 与 data；非法输入抛 TTSRequestError
    （把上游格式变更当作显式错误，而不是吐出白噪声）。
    """
    if len(buf) < 44 or buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise TTSRequestError("dashscope 音频块不是合法 WAV（RIFF 头缺失）")
    sample_rate = 0
    i = 12
    while i + 8 <= len(buf):
        chunk_id = buf[i : i + 4]
        size = int.from_bytes(buf[i + 4 : i + 8], "little")
        body = i + 8
        if chunk_id == b"fmt " and size >= 8:
            sample_rate = int.from_bytes(buf[body + 4 : body + 8], "little")
        elif chunk_id == b"data":
            return body, sample_rate
        i = body + size + (size & 1)  # 块按偶数字节对齐
    raise TTSRequestError("dashscope WAV 头缺失 data 块")


@dataclass(slots=True)
class _StreamHandle:
    """worker 线程与异步侧共享的流句柄（cancel 时异步侧尽力关闭）。"""

    generator: Iterator[dict[str, Any]]
    finished: threading.Event


#: 流工厂：``factory(*, model, api_key, base_url, text, voice, language_type,
#: instructions) -> Iterator[事件dict]``；事件形如
#: ``{"type": "audio.delta", "bytes": ...}`` / ``{"type": "done"}`` /
#: ``{"type": "error", "message": ...}``
StreamFactory = Callable[..., Iterator[dict[str, Any]]]


def _make_default_stream(
    *,
    model: str,
    api_key: str,
    base_url: str,
    text: str,
    voice: str,
    language_type: str,
    instructions: str,
) -> Iterator[dict[str, Any]]:
    """默认工厂：dashscope SDK HTTP SSE 流式。

    外层为普通函数：import 与参数校验在调用点（异步侧）急切执行，
    SDK 缺失/配置错误直接以 TTSConfigError 冒泡；返回的内层生成器
    才在 worker 线程里迭代（SSE 逐块产出事件）。
    """
    try:
        import dashscope
        from dashscope import MultiModalConversation
    except ImportError as exc:
        raise TTSConfigError(
            "dashscope SDK 未安装：pip install dashscope>=1.25.11"
        ) from exc
    dashscope.api_key = api_key
    if base_url:
        dashscope.base_http_api_url = base_url
    kwargs: dict[str, Any] = {
        "model": model,
        "text": text,
        "voice": voice,
        "language_type": language_type,
        "stream": True,
    }
    if instructions:
        kwargs["instructions"] = instructions

    def gen() -> Iterator[dict[str, Any]]:
        for item in MultiModalConversation.call(**kwargs):
            if not isinstance(item, dict):
                yield {"type": "error", "message": f"dashscope 响应项非法: {item!r}"}
                return
            output = item.get("output")
            if output and output.get("audio"):
                data = output["audio"].get("data") or ""
                try:
                    raw = base64.b64decode(data)
                except (ValueError, TypeError):
                    continue
                yield {"type": "audio.delta", "bytes": raw}
                continue
            code = str(item.get("code") or "").strip()
            if code and code not in ("200", "0", "None"):
                yield {"type": "error", "message": f"{code} {item.get('message') or ''}".strip()}
                return
            # output 为空且无错误码的中间项（心跳/元信息）跳过
        yield {"type": "done"}

    return gen()


class AliyunTTS:
    """DashScope HTTP SSE 流式 TTS 的异步封装（16kHz PCM16 帧对齐输出）。

    懒校验：API key 在首次 ``stream`` 时检查（评审约定：构造不炸，
    允许进程在不配 Key 的环境中安全 import）。
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        voice: str = DEFAULT_VOICE,
        client_factory: StreamFactory | None = None,
    ) -> None:
        self._api_key = (api_key or os.environ.get("ALIYUN_TOKEN_PLAN_API_KEY", "")).strip()
        self._url = (
            (base_url or os.environ.get("ALIYUN_TOKEN_PLAN_BASE_URL", "")).strip()
        )
        self._model = (model or os.environ.get("ALIYUN_TTS_MODEL", "")).strip() or DEFAULT_MODEL
        self._voice = voice
        self._client_factory = client_factory or _make_default_stream
        #: request_id → 正在驱动 stream 生成器的 asyncio.Task（cancel 的目标）
        self._active: dict[str, asyncio.Task] = {}
        #: request_id → 首包延迟毫秒（相对 stream 开始，供 observability 读取）
        self.first_packet_ms: dict[str, int] = {}

    async def stream(
        self,
        text: str,
        style: Mapping[str, str],
        *,
        request_id: str,
    ) -> AsyncIterator[AudioChunk]:
        """异步流式合成 ``text``，逐段产出 16kHz PCM16 帧对齐的 AudioChunk。

        取消语义：``cancel(request_id)`` 取消驱动本生成器的 Task，生成器
        finally 里关闭 HTTP 流并释放 worker（有界等待，见 cancel 文档）。
        """
        if not self._api_key:
            raise TTSConfigError(
                "缺少 ALIYUN_TOKEN_PLAN_API_KEY（token-plan 密钥）。"
                "请在环境变量中配置：export ALIYUN_TOKEN_PLAN_API_KEY=..."
            )
        if not text or not text.strip():
            return  # 空文本没有可合成的音频；正常结束而非报错

        driver = asyncio.current_task()
        if driver is not None:
            self._active[request_id] = driver

        voice = style.get("voice") or self._voice
        instructions = _build_instructions(style)
        if instructions and "instruct" not in self._model:
            log.debug("[aliyun_tts] 模型 %s 不支持 instructions，忽略风格参数 %s",
                      self._model, instructions)
            instructions = ""

        # 工厂在异步侧调用：ImportError/配置错误按 TTSConfigError 直接冒泡，
        # 其余创建期异常统一转 TTSRequestError（与旧 worker 期异常口径一致）
        try:
            generator = self._client_factory(
                model=self._model,
                api_key=self._api_key,
                base_url=self._url,
                text=text,
                voice=voice,
                language_type="Chinese",
                instructions=instructions,
            )
        except TTSConfigError:
            raise
        except Exception as exc:
            raise TTSRequestError(f"dashscope 客户端创建失败: {exc}") from exc
        finished = threading.Event()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        handle = _StreamHandle(generator=generator, finished=finished)
        loop = asyncio.get_running_loop()

        def _push(event: dict[str, Any]) -> None:
            # asyncio.Queue 非线程安全：跨线程投递必须走 call_soon_threadsafe
            loop.call_soon_threadsafe(queue.put_nowait, event)

        def worker() -> None:
            done_seen = False
            try:
                for event in generator:
                    if finished.is_set():
                        break
                    if event.get("type") == "done":
                        done_seen = True
                    _push(event)
                    if done_seen:
                        break
            except Exception as exc:  # SDK 迭代期异常统一经事件队列回传
                _push({"type": "error", "message": repr(exc)})
            finally:
                if not done_seen:
                    _push({
                        "type": "close",
                        "code": -1,
                        "msg": "dashscope 流在完成前结束",
                    })
                finished.set()

        worker_thread = threading.Thread(
            target=worker, name=f"aliyun-tts-{request_id}", daemon=True
        )
        worker_thread.start()

        started = now_ms()
        resampler: StreamingResampler | None = None
        remainder = bytearray()
        wav_buf = bytearray()
        seq = 0
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=_RESPONSE_TIMEOUT_S)
                except asyncio.TimeoutError as exc:
                    raise TTSRequestError(
                        f"等待 dashscope 响应超时（>{_RESPONSE_TIMEOUT_S:.0f}s）"
                    ) from exc
                event_type = event.get("type", "")
                if event_type == "audio.delta":
                    if resampler is None:
                        # 首个块含 WAV 头：解析 fmt（采样率）与 data 偏移
                        wav_buf.extend(event.get("bytes", b""))
                        data_off, sample_rate = _parse_wav_header(bytes(wav_buf))
                        payload = bytes(wav_buf[data_off:])
                        resampler = StreamingResampler(sample_rate, PCM_SAMPLE_RATE)
                    else:
                        payload = event.get("bytes", b"")
                    if not payload:
                        continue
                    if request_id not in self.first_packet_ms:
                        self.first_packet_ms[request_id] = now_ms() - started
                    samples = np.frombuffer(payload, dtype=np.int16).astype(np.float32) / 32768.0
                    out = resampler.process(samples)
                    if out.size == 0:
                        continue
                    remainder.extend(float32_to_pcm16(out))
                    while len(remainder) >= PCM_FRAME_BYTES:
                        chunk = bytes(remainder[:PCM_FRAME_BYTES])
                        del remainder[:PCM_FRAME_BYTES]
                        yield AudioChunk(
                            data=chunk,
                            format=AudioFormat.PCM16_16K_MONO,
                            sample_rate=PCM_SAMPLE_RATE,
                            seq=seq,
                            timestamp_ms=now_ms(),
                        )
                        seq += 1
                elif event_type == "done":
                    if resampler is not None:
                        tail = resampler.flush()
                        if tail.size:
                            remainder.extend(float32_to_pcm16(tail))
                    # 尾部不足一帧时静音补齐：下游按 20ms 帧消费，丢失尾部会截断播报
                    if remainder:
                        remainder.extend(b"\x00" * (PCM_FRAME_BYTES - len(remainder)))
                        yield AudioChunk(
                            data=bytes(remainder),
                            format=AudioFormat.PCM16_16K_MONO,
                            sample_rate=PCM_SAMPLE_RATE,
                            seq=seq,
                            timestamp_ms=now_ms(),
                        )
                    return
                elif event_type == "error":
                    raise TTSRequestError(f"dashscope 错误: {event.get('message')}")
                elif event_type == "close":
                    raise TTSRequestError(
                        "dashscope 流在完成前被关闭: "
                        f"code={event.get('code')} msg={event.get('msg')}"
                    )
                else:
                    log.debug("[aliyun_tts] 忽略未知事件: %s", event_type)
        finally:
            self._active.pop(request_id, None)
            finished.set()  # 释放 worker 的迭代等待（若有）
            try:
                handle.generator.close()  # 尽力中止阻塞中的 HTTP 读
            except Exception:
                # 生成器正在另一线程执行时 close() 抛 ValueError：此时阻塞中的
                # 网络读无法从外部打断，由 daemon 线程在进程退出时回收
                pass
            # 有界等待 worker 自然退出：正常路径毫秒级返回；异常路径最多 2s
            await asyncio.to_thread(finished.wait, 2.0)

    async def cancel(self, request_id: str) -> None:
        """取消指定请求的流式合成；幂等，未知/已结束的 id 静默返回。

        取消即驱动 Task 的 asyncio 取消：stream 的 finally 会关闭 HTTP 流并
        释放 worker，因此这里不需要再直接操作 dashscope 客户端。
        """
        task = self._active.pop(request_id, None)
        if task is None:
            return
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass  # 预期路径：Task 已被取消；超时说明它在清理中被卡，有界等待放弃
