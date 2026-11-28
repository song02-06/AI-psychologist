"""ASR 可插拔适配器层（封装 Pipecat 原生服务）。

Pipecat 1.16 内置 FunASR / Azure / Deepgram / Whisper 等 STT 服务。
本层按配置实例化，返回 Pipecat 原生 ``STTService`` 子类。

阶段 0 默认 ASR=funasr（本地免费，需 ``pipecat-ai[funasr]`` 依赖）。
CPU 吃紧时按 .env 切 azure / deepgram（云端）。
"""
from __future__ import annotations

import logging

from backend import config

log = logging.getLogger("dsc-asr")


def build_asr(settings: config.Settings):
    """按配置构造 Pipecat 原生 STT 服务。"""
    p = settings.asr_provider
    log.info("构建 ASR service: %s", p)

    if p == "funasr":
        from pipecat.services.funasr.stt import FunASRSTTService, FunASRSTTSettings
        stt_settings = FunASRSTTSettings(
            model=settings.funasr_model,
            language=settings.funasr_language,
            use_itn=True,
        )
        return FunASRSTTService(device=settings.funasr_device, settings=stt_settings)

    if p == "azure":
        from pipecat.services.azure.stt import AzureSTTService
        if not settings.azure_speech_key:
            raise ValueError("ASR_PROVIDER=azure 需要 AZURE_SPEECH_KEY（请写入 .env）")
        return AzureSTTService(
            api_key=settings.azure_speech_key,
            region=settings.azure_speech_region,
        )

    if p == "deepgram":
        from pipecat.services.deepgram.stt import DeepgramSTTService
        # Deepgram 需要 DEEPGRAM_API_KEY 环境变量
        import os
        if not os.environ.get("DEEPGRAM_API_KEY"):
            raise ValueError("ASR_PROVIDER=deepgram 需要 DEEPGRAM_API_KEY 环境变量")
        return DeepgramSTTService()

    raise ValueError(f"未知 ASR provider: {p}")
