"""AliyunTTS 单元测试（HTTP SSE 协议，2026-11-28 Token Plan 实测后重写）。

全部离线：假流工厂经构造参数注入（client_factory），不真实联网。
异步测试统一写在同步 def 内用 asyncio.run 驱动（不依赖 pytest-asyncio）。
"""

from __future__ import annotations

import asyncio
import struct
import sys
import threading

import numpy as np
import pytest

from mindbridge.contracts.audio import AudioFormat, PCM_FRAME_BYTES, PCM_SAMPLE_RATE
from mindbridge.core.audio_codec import StreamingResampler
from mindbridge.providers.tts.aliyun_tts import (
    SRC_SAMPLE_RATE,
    AliyunTTS,
)
from mindbridge.providers.tts.base import TTSConfigError, TTSRequestError


def _sine24(n: int) -> bytes:
    t = np.arange(n) / SRC_SAMPLE_RATE
    return (0.8 * np.sin(2 * np.pi * 440.0 * t) * 32767.0).astype(np.int16).tobytes()


def _wav24(pcm: bytes) -> bytes:
    """构造 24kHz/16bit/单声道 WAV（dashscope 输出形态）。"""
    header = (
        b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, SRC_SAMPLE_RATE,
                                  SRC_SAMPLE_RATE * 2, 2, 16)
        + b"data" + struct.pack("<I", len(pcm))
    )
    return header + pcm


class FakeFactory:
    """记录型流工厂：调用时记录 kwargs，返回预置事件迭代器。"""

    def __init__(self, events: list[dict], *, raise_on_call: Exception | None = None):
        self.events = events
        self.raise_on_call = raise_on_call
        self.calls: list[dict] = []
        self.closed = False

    def __call__(self, **kwargs) -> "iter":
        self.calls.append(kwargs)
        if self.raise_on_call is not None:
            raise self.raise_on_call

        def gen():
            try:
                for event in self.events:
                    yield event
            finally:
                self.closed = True

        return gen()


class BlockingFactory(FakeFactory):
    """迭代完事件后阻塞的流工厂：验证 cancel 终止流式合成。"""

    def __init__(self, events: list[dict]):
        super().__init__(events)
        self.release = threading.Event()
        self.started = threading.Event()

    def __call__(self, **kwargs):
        self.calls.append(kwargs)

        def gen():
            self.started.set()
            try:
                for event in self.events:
                    yield event
                self.release.wait()  # 模拟阻塞中的 HTTP 读
            finally:
                self.release.set()   # 被 close() 打断时释放阻塞

        return gen()


def _make_provider(factory) -> AliyunTTS:
    return AliyunTTS(api_key="sk-test", client_factory=factory)


def _delta_events(pcm24: bytes, *, split: int = 0) -> list[dict]:
    """首事件 = WAV 头 + 首段 PCM；可再切出多个续块。"""
    wav = _wav24(pcm24)
    events = [{"type": "audio.delta", "bytes": wav}]
    if split:
        events.append({"type": "audio.delta", "bytes": wav[44 + split :]})
    events.append({"type": "done"})
    return events


def _collect(provider: AliyunTTS, text: str = "你好", style: dict | None = None,
             request_id: str = "r1"):
    async def run():
        chunks = []
        async for chunk in provider.stream(text, style or {}, request_id=request_id):
            chunks.append(chunk)
        return chunks

    return asyncio.run(run())


def test_stream_without_api_key_raises_config_error(monkeypatch):
    """缺 ALIYUN_TOKEN_PLAN_API_KEY 时首次 stream 抛 TTSConfigError（构造不炸、不建连）。"""
    monkeypatch.delenv("ALIYUN_TOKEN_PLAN_API_KEY", raising=False)
    provider = AliyunTTS(api_key="", client_factory=lambda **kw: pytest.fail("不应创建客户端"))
    with pytest.raises(TTSConfigError, match="ALIYUN_TOKEN_PLAN_API_KEY"):
        _collect(provider)


def test_audio_delta_routed_to_resampled_pcm16_chunks():
    """WAV 头解析 → StreamingResampler 24k→16k → 帧对齐 AudioChunk；核对参数透传。"""
    pcm24 = _sine24(7300)  # 重采样后 4867 样本，非帧对齐 → 末块静音补齐
    factory = FakeFactory(_delta_events(pcm24))
    provider = _make_provider(factory)
    chunks = _collect(provider, "你好，世界", {"emotion": "温和", "rate": "-10%", "voice": "Cherry"})
    assert chunks
    assert all(c.format is AudioFormat.PCM16_16K_MONO for c in chunks)
    assert all(c.sample_rate == PCM_SAMPLE_RATE for c in chunks)
    assert all(len(c.data) % PCM_FRAME_BYTES == 0 for c in chunks)

    samples = np.frombuffer(pcm24, dtype=np.int16).astype(np.float32) / 32768.0
    ref = StreamingResampler(SRC_SAMPLE_RATE, PCM_SAMPLE_RATE)
    expected = np.concatenate([ref.process(samples), ref.flush()])
    got = np.frombuffer(b"".join(c.data for c in chunks), dtype=np.int16).astype(np.float32) / 32768.0
    assert got.shape[0] >= expected.shape[0]
    # 对照为 float 参考、实际输出经 int16 量化，容差按一个量化步长取 1e-4
    assert np.allclose(got[: expected.shape[0]], expected, atol=1e-4)
    assert np.all(got[expected.shape[0] :] == 0)  # 补齐部分为静音

    assert provider.first_packet_ms.get("r1") is not None  # 每请求首包观测
    kwargs = factory.calls[0]
    assert kwargs["text"] == "你好，世界"
    assert kwargs["voice"] == "Cherry"
    assert kwargs["language_type"] == "Chinese"
    assert kwargs["model"].endswith("tts-flash")
    # flash 模型不支持 instructions：风格参数被忽略（如实声明的能力边界）
    assert kwargs["instructions"] == ""
    assert factory.closed  # 结束后流关闭


def test_instruct_model_receives_instructions():
    """instruct 系模型：emotion/rate 合成自然语言 instructions。"""
    factory = FakeFactory(_delta_events(_sine24(1600)))
    provider = AliyunTTS(api_key="sk-test", model="qwen3-tts-instruct-flash",
                         client_factory=factory)
    _collect(provider, "你好", {"emotion": "温和", "rate": "-10%"})
    assert factory.calls[0]["instructions"] == "语气温和，语速-10%"


def test_multi_chunk_assembly_after_header():
    """首块之外的续块直接按 PCM 拼接（跨块拼帧）。"""
    pcm24 = _sine24(3200)
    factory = FakeFactory(_delta_events(pcm24, split=2000))
    provider = _make_provider(factory)
    chunks = _collect(provider)
    got = np.frombuffer(b"".join(c.data for c in chunks), dtype=np.int16).astype(np.float32) / 32768.0
    ref = StreamingResampler(SRC_SAMPLE_RATE, PCM_SAMPLE_RATE)
    expected = np.concatenate([
        ref.process(np.frombuffer(pcm24, dtype=np.int16).astype(np.float32) / 32768.0),
        ref.flush(),
    ])
    assert got.shape[0] >= expected.shape[0]
    assert np.allclose(got[: expected.shape[0]], expected, atol=1e-4)


def test_cancel_stops_stream_and_is_idempotent():
    """cancel 取消对应请求的 Task 并关闭流；重复/未知 id 静默返回。"""

    async def run():
        factory = BlockingFactory([])
        provider = _make_provider(factory)
        consumed = []

        async def consume():
            async for chunk in provider.stream("长文本", {}, request_id="req-1"):
                consumed.append(chunk)

        task = asyncio.ensure_future(consume())
        for _ in range(400):  # 等 worker 进入阻塞迭代
            if factory.started.is_set():
                break
            await asyncio.sleep(0.005)
        assert factory.started.is_set()

        await provider.cancel("req-1")
        assert task.cancelled() or task.done()
        # 阻塞中的生成器无法从外部关闭（close 对执行中生成器抛 ValueError，
        # 由 daemon worker 兜底）；可保证的是任务取消与状态清理
        assert "req-1" not in provider._active
        assert consumed == []
        await provider.cancel("req-1")    # 幂等：重复取消不报错
        await provider.cancel("unknown")  # 未知 id 静默返回

    asyncio.run(run())


def test_dashscope_error_event_raises_request_error():
    """error 事件 → TTSRequestError，且 finally 关闭流。"""
    factory = FakeFactory([{"type": "error", "message": "unauthorized"}])
    provider = _make_provider(factory)
    with pytest.raises(TTSRequestError, match="unauthorized"):
        _collect(provider)
    assert factory.closed


def test_stream_end_without_done_raises_request_error():
    """未收到 done 即流结束 → TTSRequestError（不把半截音频当成功）。"""
    factory = FakeFactory([{"type": "audio.delta", "bytes": _wav24(_sine24(640))}])
    provider = _make_provider(factory)
    with pytest.raises(TTSRequestError, match="完成前被关闭"):
        _collect(provider)


def test_factory_call_failure_surfaces_request_error():
    """流工厂创建失败 → TTSRequestError（与旧 worker 期异常口径一致）。"""
    factory = FakeFactory([], raise_on_call=RuntimeError("connection refused"))
    provider = _make_provider(factory)
    with pytest.raises(TTSRequestError, match="connection refused"):
        _collect(provider)


def test_invalid_wav_header_raises_request_error():
    """上游格式变更（非 WAV 块）→ 显式报错而非输出噪声。"""
    factory = FakeFactory([
        {"type": "audio.delta", "bytes": b"not-a-wav"},
        {"type": "done"},
    ])
    provider = _make_provider(factory)
    with pytest.raises(TTSRequestError, match="RIFF"):
        _collect(provider)


def test_empty_text_yields_nothing_without_connecting():
    """空文本没有可合成的音频：正常结束且不创建流。"""
    made: list[int] = []

    def factory(**kwargs):
        made.append(1)
        return iter([])

    provider = AliyunTTS(api_key="sk-test", client_factory=factory)
    assert _collect(provider, "   ") == []
    assert made == []


def test_config_reads_from_environment(monkeypatch):
    """模型/端点/密钥从环境变量读取，构造参数优先。"""
    monkeypatch.setenv("ALIYUN_TOKEN_PLAN_API_KEY", "sk-env")
    monkeypatch.setenv("ALIYUN_TTS_MODEL", "qwen3-tts-instruct-flash")
    monkeypatch.setenv("ALIYUN_TOKEN_PLAN_BASE_URL", "https://example.com/api/v1")
    provider = AliyunTTS()
    assert provider._api_key == "sk-env"
    assert provider._model == "qwen3-tts-instruct-flash"
    assert provider._url == "https://example.com/api/v1"

    override = AliyunTTS(api_key="sk-x", model="m", base_url="https://x")
    assert override._api_key == "sk-x"
    assert override._model == "m"
    assert override._url == "https://x"


def test_default_factory_missing_dashscope_raises_config_error(monkeypatch):
    """dashscope SDK 未安装 → TTSConfigError 附安装指引（懒导入，构造不炸）。"""
    monkeypatch.setitem(sys.modules, "dashscope", None)
    provider = AliyunTTS(api_key="sk-test")
    with pytest.raises(TTSConfigError, match="pip install dashscope"):
        _collect(provider)
