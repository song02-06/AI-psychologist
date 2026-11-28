"""可插拔三模型工厂。

按 config 动态组装 ASR / LLM / TTS 服务与 CrisisGuard。
三模型均返回 Pipecat 原生 Service；切换供应商只需改 .env。
"""
from __future__ import annotations

from dataclasses import dataclass

from backend import config
from backend.providers import asr_providers, llm_providers, tts_providers
from backend.pipeline.crisis_guard import build_crisis_guard


@dataclass
class PipelineComponents:
    asr: object      # Pipecat STTService
    llm: object      # Pipecat LLMService
    tts: object      # Pipecat TTSService
    crisis_guard: object  # CrisisGuard（快通道关键词拦截）


def build_components(settings: config.Settings | None = None) -> PipelineComponents:
    """按配置组装全部可插拔组件。"""
    settings = settings or config.settings
    return PipelineComponents(
        asr=asr_providers.build_asr(settings),
        llm=llm_providers.build_llm(settings),
        tts=tts_providers.build_tts(settings),
        crisis_guard=build_crisis_guard(settings),
    )
