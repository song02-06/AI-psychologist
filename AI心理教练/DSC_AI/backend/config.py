"""DSC_AI 统一配置中心。

从 ``.env`` 读取三模型供应商开关与调优参数。
所有 provider 选择都走这里，业务代码只依赖 ``settings``，不感知具体供应商。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _bool(key: str, default: bool = False) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


@dataclass
class Settings:
    # ---- 三模型供应商 ----
    # 阶段 0 首次联调：ASR 本地 FunASR（免费）、LLM 云端 DeepSeek（避免和 FunASR 抢 CPU）、
    # TTS 免费 edge（先跑通闭环，全双工/打断调顺后再切 minimax 拿情感音色+viseme 口型）。
    asr_provider: str = "funasr"
    llm_provider: str = "deepseek"
    tts_provider: str = "edge"

    # ---- 延迟调优 ----
    vad_stop_secs: float = 0.25
    tts_sentence_min_chars: int = 6
    llm_max_tokens: int = 120

    # ---- 本地 LLM ----
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"

    # ---- FunASR ----
    # 注意：Pipecat 的 FunASR 走 ModelScope AutoModel，需用完整 model id。
    # 默认 iic/SenseVoiceSmall（Pipecat 内置默认，已验证可用）。
    funasr_model: str = "iic/SenseVoiceSmall"
    funasr_language: str = "zh"
    funasr_device: str = "cpu"

    # ---- Azure ----
    azure_speech_key: str = ""
    azure_speech_region: str = "eastasia"

    # ---- 百炼 ----
    bailian_api_key: str = ""
    bailian_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    bailian_model: str = "qwen-turbo"

    # ---- DeepSeek ----
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"

    # ---- Gemini ----
    gemini_api_key: str = ""

    # ---- MiniMax ----
    minimax_api_key: str = ""
    minimax_group_id: str = ""
    # 音色 ID，例如 female-shaonv / male-qn-qingse 等，留空用默认
    minimax_voice_id: str = ""

    # ---- 老后端旁路 ----
    mindbasic_api_base: str = "http://127.0.0.1:8000"
    enable_emotion_sidecar: bool = False

    # ---- 危机干预 ----
    crisis_hotwords: tuple[str, ...] = (
        "自杀", "不想活", "自残", "割腕", "跳楼",
        "结束生命", "活不下去", "安眠药", "遗书",
    )


def load_settings() -> Settings:
    """从环境变量构建配置对象。"""
    s = Settings()

    s.asr_provider = os.environ.get("ASR_PROVIDER", "funasr").strip().lower()
    s.llm_provider = os.environ.get("LLM_PROVIDER", "deepseek").strip().lower()
    s.tts_provider = os.environ.get("TTS_PROVIDER", "edge").strip().lower()

    s.vad_stop_secs = float(os.environ.get("VAD_STOP_SECS", "0.25"))
    s.tts_sentence_min_chars = int(os.environ.get("TTS_SENTENCE_MIN_CHARS", "6"))
    s.llm_max_tokens = int(os.environ.get("LLM_MAX_TOKENS", "120"))

    s.ollama_base_url = os.environ.get("OLLAMA_BASE_URL", s.ollama_base_url)
    s.ollama_model = os.environ.get("OLLAMA_MODEL", s.ollama_model)

    s.funasr_model = os.environ.get("FUNASR_MODEL", s.funasr_model)
    s.funasr_language = os.environ.get("FUNASR_LANGUAGE", "zh").strip().lower()
    s.funasr_device = os.environ.get("FUNASR_DEVICE", "cpu").strip().lower()

    s.azure_speech_key = os.environ.get("AZURE_SPEECH_KEY", "")
    s.azure_speech_region = os.environ.get("AZURE_SPEECH_REGION", "eastasia")

    s.bailian_api_key = os.environ.get("BAILIAN_API_KEY", "")
    s.bailian_base_url = os.environ.get("BAILIAN_BASE_URL", s.bailian_base_url)
    s.bailian_model = os.environ.get("BAILIAN_MODEL", s.bailian_model)

    s.deepseek_api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    s.deepseek_base_url = os.environ.get("DEEPSEEK_BASE_URL", s.deepseek_base_url)
    s.deepseek_model = os.environ.get("DEEPSEEK_MODEL", s.deepseek_model)

    s.gemini_api_key = os.environ.get("GEMINI_API_KEY", "")

    s.minimax_api_key = os.environ.get("MINIMAX_API_KEY", "")
    s.minimax_group_id = os.environ.get("MINIMAX_GROUP_ID", "")
    s.minimax_voice_id = os.environ.get("MINIMAX_VOICE_ID", "")

    s.mindbasic_api_base = os.environ.get("MINDBASIC_API_BASE", s.mindbasic_api_base)
    s.enable_emotion_sidecar = _bool("ENABLE_EMOTION_SIDECAR", False)

    hot = os.environ.get("CRISIS_HOTWORDS", "")
    if hot:
        s.crisis_hotwords = tuple(
            w.strip() for w in hot.split(",") if w.strip()
        )

    return s


# 模块级单例（启动时加载一次）
settings = load_settings()
