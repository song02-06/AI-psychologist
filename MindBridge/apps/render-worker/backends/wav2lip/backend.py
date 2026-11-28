"""wav2lip 渲染后端适配器（v2.5 §五.2 的默认实现）。

把现有 LiveTalking 渲染会话（registry.create("avatar", "wav2lip")）包装为
:class:`~backends.base.AvatarRenderBackend`。V2.5 阶段渲染主循环沿用已验证的
会话内推理管线（视频帧经既有 WebRTC 推流路径），本适配器提供 V3 契约面；
V3 接入 MuseTalk/LivePortrait 时新增后端类即可平行替换。

注意：与 render-worker 主流程的关系——session_manager 直接构建会话对象
（含 manifest），本适配器是对同一会话对象的能力投影；interrupt/set_behavior
最终都落到同一会话方法上，语义与 WS 路由一致。
"""

from __future__ import annotations

import numpy as np

from mindbridge.contracts.avatar import AvatarManifest
from mindbridge.contracts.behavior import BehaviorCommand

from backends.base import AvatarRenderBackend, BackendError, register_backend


@register_backend
class Wav2LipBackend(AvatarRenderBackend):
    """wav2lip 会话适配（CPU/低显存保底后端）。"""

    name = "wav2lip"

    def __init__(self, session=None) -> None:
        super().__init__()
        #: 底层 avatar 会话（registry.create 产物）；可注入便于测试
        self._session = session
        self._manifest: AvatarManifest | None = None

    async def load_avatar(self, manifest: AvatarManifest) -> None:
        """记录清单；会话对象本身由 session_manager 按清单构建。"""
        self._manifest = manifest

    async def start(self) -> None:
        if self._session is None:
            raise BackendError("wav2lip 后端未挂接会话对象（由 session_manager 构建）")

    async def close(self) -> None:
        # 会话生命周期由 session_manager/release_session 管理，这里无独立资源
        return None

    async def push_pcm_frame(self, frame_f32_320: np.ndarray) -> None:
        if self._session is None:
            raise BackendError("会话未构建")
        frame = np.asarray(frame_f32_320, dtype=np.float32)
        if frame.shape != (320,):
            raise BackendError(f"PCM 帧形状非法: {frame.shape}（期望 (320,)）")
        self._session.put_audio_frame(frame, {})

    async def set_behavior(self, command: BehaviorCommand) -> None:
        """语义指令 → 清单翻译 audiotype → set_custom_state。"""
        if self._session is None or self._manifest is None:
            return
        audiotype = self._manifest.resolve_audiotype(command.state)
        if audiotype is None:
            audiotype = self._manifest.resolve_audiotype("idle") or 0
        self._session.set_custom_state(audiotype)

    async def interrupt(self) -> None:
        if self._session is not None:
            self._session.flush_talk()

    def is_speaking(self) -> bool:
        if self._session is None:
            return False
        return bool(self._session.is_speaking())
