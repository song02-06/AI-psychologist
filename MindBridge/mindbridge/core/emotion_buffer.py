"""EmotionBuffer：带时间对齐、置信度与缺失模态机制的三模态情绪缓存（评审 v1.1 §3.6，P1）。

评审结论：直接取最新融合快照会把不同时间段的情绪当作同一时刻的观测
（视觉 0.3s 前、语音 4.5s 前、文本 8s 前），JS 散度大未必是跨模态冲突。
本模块沿用 MindBasic ``facial_buffer`` 的「per-sid 滚动窗口 + 时间窗提取」思路，
每个观测携带时间窗口/置信度/有效性/所属轮次；融合采用时间衰减权重：

    w_hat_m = q_m · w_m · exp(-Δt_m / τ_m)
    w_m*    = w_hat_m / Σ_j w_hat_j

无有效模态或权重分母为零时返回「无可靠情感证据」状态，而非强行预测中性
或复用旧轮次结论。最终融合计算仍复用 MindBasic ``fusion_service``（本模块
只负责缓存、时效门控与快照供给）。
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class Modality(str, Enum):
    VISUAL = "visual"
    VOICE = "voice"
    TEXT = "text"


class EvidenceStatus(str, Enum):
    FULL = "full"            # 三种模态均有新鲜有效观测
    PARTIAL = "partial"      # 至少一种、不足三种
    NO_EVIDENCE = "no_evidence"  # 无任何新鲜有效观测 → 不强行预测
    STALE_ONLY = "stale_only"    # 只有旧轮次/过期观测


@dataclass(slots=True)
class EmotionObservation:
    """一次模态观测（评审 §3.6 定义，字段与之一致）。"""

    modality: Modality
    probabilities: list[float]          # 与 labels 对齐的概率向量
    labels: tuple[str, ...]
    confidence: float
    timestamp: float                    # 观测时刻（time.monotonic）
    window_start: float                 # 观测覆盖的时间窗起点
    window_end: float                   # 观测覆盖的时间窗终点
    turn_id: int
    valid: bool = True

    def __post_init__(self) -> None:
        if len(self.probabilities) != len(self.labels):
            raise ValueError(
                f"probabilities({len(self.probabilities)}) 与 labels({len(self.labels)}) 长度不一致"
            )
        self.confidence = max(0.0, min(1.0, self.confidence))

    def prob_map(self) -> dict[str, float]:
        return dict(zip(self.labels, self.probabilities))

    def primary_label(self) -> str | None:
        if not self.labels:
            return None
        return self.labels[max(range(len(self.probabilities)), key=self.probabilities.__getitem__)]


@dataclass(slots=True)
class ModalityGate:
    """单个模态在快照时刻的时效门控结果。"""

    observation: EmotionObservation | None
    fresh: bool
    excluded_reason: str | None = None   # stale / invalid / wrong_turn / empty
    quality: float = 0.0                 # 门控后的质量系数 q_m（衰减前）
    weight_hat: float = 0.0              # 时间衰减后的权重（归一化前）


@dataclass(slots=True)
class FusedEmotionSnapshot:
    """零等待快照：主链路直接读，把多模态推理耗时从关键路径剥离。"""

    turn_id: int
    ts: float
    evidence: EvidenceStatus
    gates: dict[Modality, ModalityGate] = field(default_factory=dict)
    fused_probs: dict[str, float] | None = None   # NO_EVIDENCE 时为 None
    primary_emotion: str | None = None
    weights: dict[Modality, float] = field(default_factory=dict)  # 归一化后的 w_m*
    weight_sum: float = 0.0

    def effective_observations(self) -> dict[Modality, EmotionObservation]:
        """供 fusion_adapter 使用的有效观测（已按时效/有效性门控）。"""
        return {
            m: g.observation
            for m, g in self.gates.items()
            if g.fresh and g.observation is not None
        }


@dataclass(slots=True)
class EmotionBufferConfig:
    base_weights: dict[Modality, float] = field(default_factory=lambda: {
        Modality.TEXT: 0.40, Modality.VOICE: 0.35, Modality.VISUAL: 0.25,
    })
    taus_ms: dict[Modality, float] = field(default_factory=lambda: {
        Modality.TEXT: 6000.0, Modality.VOICE: 5000.0, Modality.VISUAL: 4000.0,
    })
    max_age_ms: dict[Modality, float] = field(default_factory=lambda: {
        Modality.TEXT: 15000.0, Modality.VOICE: 8000.0, Modality.VISUAL: 5000.0,
    })
    retention_ms: float = 120_000.0     # 单模态历史保留时长（滚动窗口上限）
    min_confidence: float = 0.10        # 低于该置信度的观测视为无效


class EmotionBuffer:
    """会话级三模态情绪缓存。所有时间戳使用 time.monotonic（进程内可比）。

    ``clock`` 可注入以便测试；``begin_turn`` 后旧轮次观测在快照中标记 stale。
    """

    def __init__(
        self,
        config: EmotionBufferConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config or EmotionBufferConfig()
        self._clock = clock
        self._windows: dict[Modality, deque[EmotionObservation]] = {
            m: deque() for m in Modality
        }
        self._turn_id = 0

    def begin_turn(self, turn_id: int) -> None:
        """新一轮开始：旧观测保留（可回溯），但快照按 turn_id 过滤。"""
        self._turn_id = turn_id

    def record(self, observation: EmotionObservation) -> None:
        """写入一次观测，并做滚动窗口淘汰（per-sid 线程安全模型由宿主保证单协程）。"""
        window = self._windows[observation.modality]
        window.append(observation)
        cutoff = self._clock() - self._config.retention_ms / 1000.0
        while window and window[0].timestamp < cutoff:
            window.popleft()

    def snapshot(self, now: float | None = None) -> FusedEmotionSnapshot:
        now = self._clock() if now is None else now
        gates: dict[Modality, ModalityGate] = {}
        for modality in Modality:
            observation = self._latest_valid(modality, now)
            gate = self._gate(observation, modality, now)
            gates[modality] = gate

        fresh_gates = {m: g for m, g in gates.items() if g.fresh and g.observation is not None}
        snapshot = FusedEmotionSnapshot(
            turn_id=self._turn_id,
            ts=now,
            evidence=self._evidence_status(gates),
            gates=gates,
        )
        if not fresh_gates:
            return snapshot

        # 时间衰减权重（评审 §3.6 公式）；分母为零 → NO_EVIDENCE，不强行归一
        weight_sum = 0.0
        for modality, gate in fresh_gates.items():
            assert gate.observation is not None
            dt_ms = max(0.0, (now - gate.observation.timestamp) * 1000.0)
            w_hat = (
                gate.quality
                * self._config.base_weights.get(modality, 0.0)
                * math.exp(-dt_ms / self._config.taus_ms.get(modality, 5000.0))
            )
            gate.weight_hat = w_hat
            weight_sum += w_hat
        snapshot.weight_sum = weight_sum
        if weight_sum <= 0:
            snapshot.evidence = EvidenceStatus.NO_EVIDENCE
            return snapshot

        weights = {
            m: g.weight_hat / weight_sum for m, g in fresh_gates.items()
        }
        snapshot.weights = weights

        # 按门控权重初步融合（供行为控制器使用；最终融合仍走 fusion_service）
        fused: dict[str, float] = {}
        for modality, gate in fresh_gates.items():
            assert gate.observation is not None
            for label, prob in zip(gate.observation.labels, gate.observation.probabilities):
                fused[label] = fused.get(label, 0.0) + weights[modality] * prob
        total = sum(fused.values())
        if total > 0:
            fused = {k: v / total for k, v in fused.items()}
        snapshot.fused_probs = fused
        snapshot.primary_emotion = max(fused, key=fused.get)
        return snapshot

    def _latest_valid(self, modality: Modality, now: float) -> EmotionObservation | None:
        """取最新观测；空窗口返回 None。"""
        window = self._windows[modality]
        return window[-1] if window else None

    def _gate(self, observation: EmotionObservation | None, modality: Modality,
              now: float) -> ModalityGate:
        if observation is None:
            return ModalityGate(None, fresh=False, excluded_reason="empty")
        if not observation.valid:
            return ModalityGate(observation, fresh=False, excluded_reason="invalid")
        if observation.confidence < self._config.min_confidence:
            return ModalityGate(observation, fresh=False, excluded_reason="low_confidence",
                                quality=observation.confidence)
        if observation.turn_id != self._turn_id:
            return ModalityGate(observation, fresh=False, excluded_reason="stale_turn",
                                quality=observation.confidence)
        age_ms = (now - observation.timestamp) * 1000.0
        if age_ms > self._config.max_age_ms.get(modality, 10000.0):
            return ModalityGate(observation, fresh=False, excluded_reason="expired",
                                quality=observation.confidence)
        return ModalityGate(observation, fresh=True, quality=observation.confidence)

    @staticmethod
    def _evidence_status(gates: dict[Modality, ModalityGate]) -> EvidenceStatus:
        fresh = [m for m, g in gates.items() if g.fresh and g.observation is not None]
        non_empty = [m for m, g in gates.items() if g.observation is not None]
        if len(fresh) == len(Modality):
            return EvidenceStatus.FULL
        if fresh:
            return EvidenceStatus.PARTIAL
        if non_empty:
            return EvidenceStatus.STALE_ONLY
        return EvidenceStatus.NO_EVIDENCE

    def clear(self) -> None:
        for window in self._windows.values():
            window.clear()
