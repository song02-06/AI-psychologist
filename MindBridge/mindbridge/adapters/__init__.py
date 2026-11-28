"""输出适配层：同一 VoiceOutputSink 协议下的多渲染后端。

评审 v1.1 §2.2：适配器实现同一协议、通过功能开关快速回滚；
核心层（core/）不反向依赖任何适配器。
"""

from mindbridge.adapters import livetalking, mindbasic

__all__ = ["livetalking", "mindbasic"]
