"""MindBridge：MindBasic（主脑/感知）与 LiveTalking（渲染）之间的桥接层。

依据《MindBasic_LiveTalking_融合方案技术评审_v1.1》第 3.8 节的职责划分：

- 共享核心层（core/）只依赖接口契约（contracts/），不导入宿主业务仓库；
- MindBasic 的安全与业务规则继续由 MindBasic 维护；
- LiveTalking 端只安装渲染适配所需依赖；
- 两侧通过 ``PROTOCOL_VERSION`` 与 Git commit 管理兼容性。

v1.1 评审确定的硬性结论：

1. 上行音频必须新建低延迟 PCM 链路（16kHz/16-bit/单声道/20ms 帧），
   旧 ``vc_audio_chunk`` 分片路径在前端无供血方（整段 audio.webm 走 HTTP 上传）；
2. 打断必须使用 Turn ID + Generation ID + 独立取消令牌，不得复用会话级 Event；
3. 危机检测（Safety Guard）与普通回复任务（Response Guard）分层，不可被普通打断取消。
"""

from mindbridge.contracts.audio import (
    PCM_PROTOCOL_VERSION as __pcm_protocol_version,
)

PROTOCOL_VERSION = 1
PCM_PROTOCOL_VERSION = __pcm_protocol_version
__version__ = "0.1.0"

__all__ = ["PROTOCOL_VERSION", "PCM_PROTOCOL_VERSION", "__version__"]
