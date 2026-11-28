"""渲染后端统一抽象（v2.5 §五.2，V3 核心插槽）。

任何渲染引擎（wav2lip / musetalk / liveportrait / ditto）只需实现本接口
即可挂进 render-worker：WebRTC 推流层、WS PCM 路由与行为指令路由只依赖
抽象，不感知具体引擎。

接口设计说明（相对 v2.5 文档的修正）：
- 文档建议 ``iter_video_audio_frames()`` 生成器式产出；实际 wav2lip 的
  渲染主循环是「音频特征 → 推理 → 合成帧 → 回调推流」的推模型，改造为
  拉模型成本高且收益为零。本实现采用**推模型回调**（video/audio consumer），
  后端在内部循环中把对齐帧推给 WebRTC 层，抽象边界同样清晰。
- ``push_pcm_frame`` 契约与 LiveTalking 现网一致：1-D float32 (320,) @16kHz
  （20ms），跨引擎统一，避免 V3 换引擎时改动主脑音频管线。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable

import numpy as np

from mindbridge.contracts.avatar import AvatarManifest
from mindbridge.contracts.behavior import BehaviorCommand

#: 视频帧消费者：RGB ndarray (H, W, 3) uint8 → 推流（WebRTC/RTMP…）
VideoConsumer = Callable[[np.ndarray], Awaitable[None]]
#: 音频帧消费者：1-D float32 16kHz → 推流（WebRTC 音轨）
AudioConsumer = Callable[[np.ndarray], Awaitable[None]]


class BackendError(RuntimeError):
    """渲染后端加载/推理失败。"""


class AvatarRenderBackend(ABC):
    """渲染引擎最小接口。实现类注册进 :data:`BACKENDS`。"""

    #: 后端名（对应 avatar.yaml 的 ``backend`` 字段）
    name: str = "base"

    def __init__(self) -> None:
        self._video_consumer: VideoConsumer | None = None
        self._audio_consumer: AudioConsumer | None = None

    # ─── 生命周期 ────────────────────────────────────────────────────

    @abstractmethod
    async def load_avatar(self, manifest: AvatarManifest) -> None:
        """加载或热切换形象资产（manifest.root 下按 state_map 取素材）。"""

    @abstractmethod
    async def start(self) -> None:
        """启动渲染循环（推理线程/进程）。"""

    @abstractmethod
    async def close(self) -> None:
        """释放资源；幂等。"""

    # ─── 音频与行为 ──────────────────────────────────────────────────

    @abstractmethod
    async def push_pcm_frame(self, frame_f32_320: np.ndarray) -> None:
        """喂入 20ms PCM 音频帧（1-D float32 (320,) @16kHz）。"""

    @abstractmethod
    async def set_behavior(self, command: BehaviorCommand) -> None:
        """语义姿态/表情指令（wav2lip 翻译为本地姿态片段；微表情后端直驱）。"""

    @abstractmethod
    async def interrupt(self) -> None:
        """清空待推理音频队列并立即回到待机态。"""

    @abstractmethod
    def is_speaking(self) -> bool:
        """当前是否在渲染非静音帧。"""

    # ─── 推流回调 ────────────────────────────────────────────────────

    def set_video_consumer(self, consumer: VideoConsumer) -> None:
        self._video_consumer = consumer

    def set_audio_consumer(self, consumer: AudioConsumer) -> None:
        self._audio_consumer = consumer

    async def emit_video(self, frame: np.ndarray) -> None:
        if self._video_consumer is not None:
            await self._video_consumer(frame)

    async def emit_audio(self, frame: np.ndarray) -> None:
        if self._audio_consumer is not None:
            await self._audio_consumer(frame)

    # ─── 可选扩展（录制/统计）───────────────────────────────────────

    async def start_record(self, output_path: str) -> None:  # noqa: B027 - 可选能力
        raise BackendError(f"后端 {self.name} 不支持录制")

    async def stop_record(self) -> None:
        raise BackendError(f"后端 {self.name} 不支持录制")


#: 已注册后端：name -> 工厂（无参构造）
BACKENDS: dict[str, type[AvatarRenderBackend]] = {}


def register_backend(cls: type[AvatarRenderBackend]) -> type[AvatarRenderBackend]:
    """注册渲染后端（V3 新引擎通过本入口挂载）。"""
    if not cls.name or cls.name == "base":
        raise ValueError(f"后端类 {cls.__name__} 必须声明 name")
    BACKENDS[cls.name] = cls
    return cls


def create_backend(name: str, **kwargs: Any) -> AvatarRenderBackend:
    """按名字构造后端；未注册抛 BackendError。"""
    cls = BACKENDS.get(name)
    if cls is None:
        raise BackendError(f"未注册的渲染后端: {name}（可用: {sorted(BACKENDS)}）")
    return cls(**kwargs)
