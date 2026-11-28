"""TTS 可插拔适配器层（封装 Pipecat 原生服务）。

Pipecat 1.16 内置 MiniMax / Azure / ElevenLabs 等 TTS 服务。
MiniMax 用 ``MiniMaxHttpTTSService``（流式 + 情感 + viseme 口型）。
Azure 需额外安装 azure SDK（阶段 1）；edge-tts 保留为免费兜底（无 viseme）。

阶段 0 默认 TTS=minimax（云端流式，带口型）。
"""
from __future__ import annotations

import logging

from backend import config

log = logging.getLogger("dsc-tts")


def build_tts(settings: config.Settings):
    """按配置构造 Pipecat 原生 TTS 服务。"""
    p = settings.tts_provider
    log.info("构建 TTS service: %s", p)

    if p == "minimax":
        from pipecat.services.minimax.tts import MiniMaxHttpTTSService
        if not settings.minimax_api_key:
            raise ValueError("TTS_PROVIDER=minimax 需要 MINIMAX_API_KEY（请写入 .env）")
        if not settings.minimax_group_id:
            raise ValueError("TTS_PROVIDER=minimax 需要 MINIMAX_GROUP_ID（请写入 .env）")
        # voice_id 为空时走默认音色
        return MiniMaxHttpTTSService(
            api_key=settings.minimax_api_key,
            group_id=settings.minimax_group_id,
            voice_id=settings.minimax_voice_id or None,
        )

    if p == "azure":
        from pipecat.services.azure.tts import AzureTTSService
        if not settings.azure_speech_key:
            raise ValueError("TTS_PROVIDER=azure 需要 AZURE_SPEECH_KEY（请写入 .env）")
        return AzureTTSService(
            api_key=settings.azure_speech_key,
            region=settings.azure_speech_region,
        )

    if p == "edge":
        # edge-tts 无 Pipecat 原生实现，用自定义适配器（无 viseme）
        from backend.providers._edge_tts import EdgeTTSProvider
        return EdgeTTSProvider()

    raise ValueError(f"未知 TTS provider: {p}")
