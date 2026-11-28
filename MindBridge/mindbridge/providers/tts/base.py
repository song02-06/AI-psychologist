"""TTS Provider 契约（评审 v1.1 §3.5）。

评审结论：TTS 供应商与调用方解耦——编排层只依赖本协议，供应商实现（阿里云
DashScope、edge-tts 等）可替换。设计约束：

- ``stream`` 是异步生成器，音频以 :class:`AudioChunk` 逐段产出；chunk 必须
  携带编码信息（``format`` + ``sample_rate`` 如实标注，重采样后的 chunk 不得
  继续宣称原始采样率）与时间戳（``timestamp_ms`` 采集单调时钟）；
- ``cancel(request_id)`` 按请求取消流式合成，必须幂等（未知/已结束的 id 静默）；
- 配置错误（缺 key、依赖缺失）与请求错误（网络/对端错误）分开成两种异常，
  调用方据此区分「修配置」与「重试请求」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import AsyncIterator, Mapping, Protocol

from mindbridge.contracts.audio import AudioChunk


class TTSConfigError(RuntimeError):
    """TTS 供应商配置错误（缺少 API key、SDK 未安装等），重试无意义。"""


class TTSRequestError(RuntimeError):
    """一次 TTS 请求失败（连接失败、对端错误、响应超时），可重试。"""


@dataclass(slots=True)
class TTSStyle:
    """一次合成的语气参数（均可空；空字段表示使用供应商默认）。"""

    emotion: str | None = None
    rate: str | None = None
    voice: str | None = None

    def as_mapping(self) -> dict[str, str]:
        """转成 stream 的 ``style`` 参数（丢弃空字段，避免覆盖供应商默认值）。"""
        return {
            key: value
            for key, value in (("emotion", self.emotion), ("rate", self.rate), ("voice", self.voice))
            if value
        }


class TTSProvider(Protocol):
    """流式 TTS 供应商协议：一次调用 = 一个 request_id 标识的合成请求。"""

    def stream(
        self,
        text: str,
        style: Mapping[str, str],
        *,
        request_id: str,
    ) -> AsyncIterator[AudioChunk]:
        """异步流式合成 ``text``，逐段产出音频 chunk，直至结束。"""
        ...

    async def cancel(self, request_id: str) -> None:
        """取消指定请求的流式合成；幂等，未知 request_id 静默返回。"""
        ...
