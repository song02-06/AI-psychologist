"""LLM 可插拔适配器层（封装 Pipecat 原生服务）。

Pipecat 1.16 内置了 DeepSeek / Ollama / OpenAI 等 LLM 服务，
本层只做「按配置选择并实例化」，返回 Pipecat 原生 ``LLMService`` 子类。
切换供应商 = 改 .env，无需改这里。

阶段 0 默认 LLM=deepseek（云端，避免与本地 FunASR 抢 CPU）。
"""
from __future__ import annotations

import logging

from backend import config

log = logging.getLogger("dsc-llm")

# 心理陪伴系统提示词：口语化、第一句短、无 markdown、不做诊断
SYSTEM_PROMPT = (
    "你是一位温暖、真诚的 AI 心理陪伴伙伴，正在和用户进行实时语音对话。\n"
    "要求：\n"
    "1. 语气像朋友聊天一样自然，口语化，适合语音播放；\n"
    "2. 先共情、后回应，第一句话尽量简短（例如「嗯，听起来你今天挺累的」）；\n"
    "3. 每次回应控制在 2~3 句话，不要长篇大论；\n"
    "4. 不要使用 markdown、列表、代码块；\n"
    "5. 不做心理/精神疾病诊断，不提供医疗建议；\n"
    "6. 若对方表达出自伤、自杀等危险念头，请温和关切并建议拨打心理援助热线 12356。"
)


def build_llm(settings: config.Settings):
    """按配置构造 Pipecat 原生 LLM 服务。"""
    p = settings.llm_provider
    log.info("构建 LLM service: %s", p)

    if p == "deepseek":
        from pipecat.services.deepseek.llm import DeepSeekLLMService
        if not settings.deepseek_api_key:
            raise ValueError("LLM_PROVIDER=deepseek 需要 DEEPSEEK_API_KEY（请写入 .env）")
        # 用 settings= 传 model（新版推荐写法，避免 deprecation）
        # thinking 显式禁用：DeepSeek V4 默认先跑推理会延迟首字，与低延迟目标冲突
        llm_settings = DeepSeekLLMService.Settings(model=settings.deepseek_model)
        return DeepSeekLLMService(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            settings=llm_settings,
        )

    if p == "ollama":
        from pipecat.services.ollama.llm import OllamaLLMService
        return OllamaLLMService(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
        )

    if p == "bailian":
        # 阿里百炼走 OpenAI 兼容接口
        from pipecat.services.openai.llm import OpenAILLMService
        if not settings.bailian_api_key:
            raise ValueError("LLM_PROVIDER=bailian 需要 BAILIAN_API_KEY")
        return OpenAILLMService(
            api_key=settings.bailian_api_key,
            base_url=settings.bailian_base_url,
            model=settings.bailian_model,
        )

    if p == "gemini":
        from pipecat.services.google.llm import GoogleLLMService
        if not settings.gemini_api_key:
            raise ValueError("LLM_PROVIDER=gemini 需要 GEMINI_API_KEY")
        return GoogleLLMService(api_key=settings.gemini_api_key)

    raise ValueError(f"未知 LLM provider: {p}")
