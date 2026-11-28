"""核心层：与宿主无关的桥接逻辑（契约实现 + 编排）。

导入本包不得触发任何宿主仓库（MindBasic / LiveTalking）或重模型依赖。
"""

from mindbridge.core.behavior_controller import (
    BehaviorController,
    BehaviorControllerConfig,
    BehaviorDirective,
    BehaviorInputs,
    InteractionIntent,
)
from mindbridge.core.bounded_queue import (
    BoundedAudioQueue,
    QueuedFrame,
    QueueStats,
)
from mindbridge.core.cancellation import (
    Generation,
    GenerationState,
    GenerationTracker,
)
from mindbridge.core.emotion_buffer import (
    EmotionBuffer,
    EmotionBufferConfig,
    EmotionObservation,
    EvidenceStatus,
    FusedEmotionSnapshot,
    Modality,
    ModalityGate,
)
from mindbridge.core.orchestrator import (
    SessionOrchestrator,
    TaskHandle,
    TaskSlot,
)
from mindbridge.core.vad import (
    EnergyVad,
    SemanticPausePolicy,
    StreamingVad,
    VadEvent,
    VadEventKind,
    VadPolicy,
    WebRtcFrameVad,
    make_default_frame_vad,
    rms_db,
)

__all__ = [
    "BehaviorController",
    "BehaviorControllerConfig",
    "BehaviorDirective",
    "BehaviorInputs",
    "BoundedAudioQueue",
    "EmotionBuffer",
    "EmotionBufferConfig",
    "EmotionObservation",
    "EnergyVad",
    "EvidenceStatus",
    "FusedEmotionSnapshot",
    "Generation",
    "GenerationState",
    "GenerationTracker",
    "InteractionIntent",
    "Modality",
    "ModalityGate",
    "QueueStats",
    "QueuedFrame",
    "SemanticPausePolicy",
    "SessionOrchestrator",
    "StreamingVad",
    "TaskHandle",
    "TaskSlot",
    "VadEvent",
    "VadEventKind",
    "VadPolicy",
    "WebRtcFrameVad",
    "make_default_frame_vad",
    "rms_db",
]
