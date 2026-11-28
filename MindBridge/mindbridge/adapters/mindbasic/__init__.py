"""MindBasic 侧适配器：危机规则、教练工作流、情绪融合与原语音输出。

导入本包不得触发 ``app.*``（MindBasic 宿主）依赖——各适配器均懒导入，
仅在首次实际调用时解析，LiveTalking 环境 import 本包不会报错。
"""

from mindbridge.adapters.mindbasic.coach_adapter import (
    CoachAdapter,
    CoachUnavailableError,
)
from mindbridge.adapters.mindbasic.crisis_adapter import (
    CrisisAdapter,
    CrisisUnavailableError,
)
from mindbridge.adapters.mindbasic.fusion_adapter import (
    FusionAdapter,
    FusionUnavailableError,
)
from mindbridge.adapters.mindbasic.socketio_sink import SocketIOOutputSink

__all__ = [
    "CoachAdapter",
    "CoachUnavailableError",
    "CrisisAdapter",
    "CrisisUnavailableError",
    "FusionAdapter",
    "FusionUnavailableError",
    "SocketIOOutputSink",
]
