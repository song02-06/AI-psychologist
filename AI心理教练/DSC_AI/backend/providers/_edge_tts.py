"""edge-tts 兜底适配器（免费，无 viseme 口型）。

仅在 TTS_PROVIDER=edge 时使用；阶段 0 默认走 MiniMax（带口型）。
edge-tts 输出 MP3，需转 PCM 喂给 Pipecat 的 TTSAudioRawFrame。
"""
from __future__ import annotations

import asyncio
import logging
import subprocess

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.services.tts_service import TTSService

log = logging.getLogger("dsc-edge-tts")

_SAMPLE_RATE = 24000
_NUM_CHANNELS = 1


class EdgeTTSProvider(TTSService):
    """把 edge-tts 包成 Pipecat TTSService。"""

    VOICE = "zh-CN-XiaoxiaoNeural"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._voice = kwargs.get("voice", self.VOICE)

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str):
        import edge_tts

        communicate = edge_tts.Communicate(text=text, voice=self._voice)
        # 收集 MP3 分片
        mp3_parts: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                mp3_parts.append(chunk["data"])
        if not mp3_parts:
            return
        mp3 = b"".join(mp3_parts)
        # MP3 → PCM（用 ffmpeg），跑线程池避免阻塞事件循环
        pcm = await asyncio.get_running_loop().run_in_executor(
            None, self._mp3_to_pcm, mp3
        )
        if pcm:
            yield TTSAudioRawFrame(
                audio=pcm,
                sample_rate=_SAMPLE_RATE,
                num_channels=_NUM_CHANNELS,
                context_id=context_id,
            )

    @staticmethod
    def _mp3_to_pcm(mp3: bytes) -> bytes | None:
        try:
            proc = subprocess.run(
                [
                    "ffmpeg", "-i", "pipe:0", "-f", "s16le",
                    "-acodec", "pcm_s16le", "-ar", str(_SAMPLE_RATE),
                    "-ac", str(_NUM_CHANNELS), "pipe:1",
                ],
                input=mp3,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            return proc.stdout or None
        except FileNotFoundError:
            log.error("未找到 ffmpeg，edge-tts 兜底无法转码")
            return None
