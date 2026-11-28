"""异步情绪旁路（阶段 1 启用）。

调用老后端 MindBasic-backend 的三路情绪融合 + 知识库 + 危机语义判断，
结果以异步方式更新会话情绪缓存，不阻塞 1 秒主链路。

阶段 0 该模块不启用（ENABLE_EMOTION_SIDECAR=false），仅保留接口占位。
"""
from __future__ import annotations

import logging

from backend import config

log = logging.getLogger("dsc-sidecar")


class EmotionSidecar:
    """老后端情绪融合旁路客户端（占位实现）。"""

    def __init__(self, base_url: str, enabled: bool):
        self.base_url = base_url.rstrip("/")
        self.enabled = enabled

    async def push(self, audio_bytes: bytes | None, text: str | None, frame_b64: str | None) -> dict | None:
        """异步投递一轮的音频/文本/帧，返回情绪标签（如 sad/anxious/happy）。

        阶段 1 实现：POST 到老后端内部接口，拿到融合结果后更新缓存。
        阶段 0 直接返回 None。
        """
        if not self.enabled:
            return None
        # TODO(阶段1): 调用 MindBasic-backend 暴露的 /internal/emotion 接口
        return None


def build_sidecar(settings: config.Settings) -> EmotionSidecar:
    return EmotionSidecar(settings.mindbasic_api_base, settings.enable_emotion_sidecar)
