"""TTS 供应商实现包。

导入本包不得触发供应商 SDK 依赖：aliyun_tts 对 dashscope 是懒导入，
只有在首次实际合成时才解析（评审 §3.5：两侧环境各自安装所需依赖）。
"""

from mindbridge.providers.tts.aliyun_tts import AliyunTTS
from mindbridge.providers.tts.base import (
    TTSConfigError,
    TTSProvider,
    TTSRequestError,
    TTSStyle,
)

__all__ = [
    "AliyunTTS",
    "TTSConfigError",
    "TTSProvider",
    "TTSRequestError",
    "TTSStyle",
]
