"""渲染后端注册表（v2.5 §五.2，V3 核心插槽）。

V3 新增引擎（musetalk/liveportrait/ditto）时：
1. 在 backends/<name>/backend.py 实现 AvatarRenderBackend；
2. 导入本包完成 @register_backend 注册；
3. 资产包 avatar.yaml 的 ``backend`` 字段指向新引擎即可。
"""

from backends.base import BACKENDS, AvatarRenderBackend, BackendError, create_backend, register_backend
from backends.wav2lip.backend import Wav2LipBackend

__all__ = [
    "BACKENDS",
    "AvatarRenderBackend",
    "BackendError",
    "create_backend",
    "register_backend",
    "Wav2LipBackend",
]
