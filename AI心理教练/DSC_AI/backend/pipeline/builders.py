"""Pipecat 全双工管线组装（基于官方 voice-agent 串联模式）。

串联：Transport input → STT → user_aggregator → LLM → TTS → Transport output
         → assistant_aggregator

全双工/打断由 Pipecat 框架内置：
  - Silero VAD 通过 ``LLMUserAggregatorParams(vad_analyzer=...)`` 注入，
    用户一开口即触发打断（barge-in），自动清空当前 LLM/TTS 输出队列；
  - STT 只在 VAD 判定用户说话时转写，AI 播放时不会被自己的声音误识别。
"""
from __future__ import annotations

import logging

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.pipeline.pipeline import Pipeline

from backend import config
from backend.pipeline.factory import build_components
from backend.providers.llm_providers import SYSTEM_PROMPT

log = logging.getLogger("dsc-builder")


def build_vad_analyzer(settings: config.Settings) -> SileroVADAnalyzer:
    """构造 Silero VAD，停顿判定用 .env 的 VAD_STOP_SECS（默认 0.25s，响应更快）。"""
    return SileroVADAnalyzer(
        params=VADParams(
            stop_secs=settings.vad_stop_secs,
            start_secs=0.2,
            confidence=0.7,
            min_volume=0.6,
        )
    )


def build_pipeline(transport, settings: config.Settings | None = None):
    """组装完整全双工管线，返回 (pipeline, context, components)。

    context 供外部注入开场白 / 用户上下文。
    """
    settings = settings or config.settings
    components = build_components(settings)

    # 注入心理陪伴系统提示词（DeepSeek/OpenAI 兼容走 system_instruction）
    # 若 provider 不支持该字段，运行时降级为在 context 里放 developer 消息。
    try:
        llm = components.llm
        llm.settings.system_instruction = SYSTEM_PROMPT  # type: ignore[attr-defined]
    except Exception as e:  # noqa: BLE001 - 字段不存在则跳过，走 context 注入
        log.warning("LLM 不支持 system_instruction，改用 context 注入: %s", e)

    context = LLMContext()

    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=build_vad_analyzer(settings),
        ),
    )

    pipeline = Pipeline(
        [
            transport.input(),      # 用户音频输入
            components.asr,         # 流式 ASR
            user_aggregator,        # 用户上下文聚合（含 VAD）
            components.llm,         # 流式 LLM
            components.tts,         # 流式 TTS（MiniMax 带口型）
            transport.output(),     # 音频输出
            assistant_aggregator,   # 助手上下文聚合
        ]
    )

    log.info(
        "管线组装完成 | asr=%s llm=%s tts=%s vad_stop=%.2fs",
        settings.asr_provider, settings.llm_provider,
        settings.tts_provider, settings.vad_stop_secs,
    )
    return pipeline, context, components
