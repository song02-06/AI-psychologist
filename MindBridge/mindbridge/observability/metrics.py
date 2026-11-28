"""打断延迟指标（评审 v1.1 §5.1 分段测量 + §5.3 样本统计）。

端到端打断延迟定义为「用户有效语音真实开始 → 用户端不再听到旧回复」，
内部再分段记录：VAD 检测、控制指令发出、服务端清队列、客户端停止播放。
样本采集规则（§5.3）：保留全部样本含失败样本，不得把未成功打断的样本
从统计中剔除；分位数用 nearest-rank。
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(slots=True)
class TurnMetrics:
    """一次打断样本的各环节时点（毫秒，单调时钟）。None 表示该环节未记录。"""

    turn_id: int | None = None
    generation_id: int | None = None
    #: 用户有效语音真实开始时刻（回推校正后的 VAD 起点）
    user_speech_start_ts_ms: int | None = None
    #: VAD 检出语音的时刻
    vad_detect_ts_ms: int | None = None
    #: 打断控制指令发出时刻
    interrupt_control_sent_ts_ms: int | None = None
    #: 服务端旧音频队列清空时刻
    server_queue_purged_ts_ms: int | None = None
    #: 客户端停止播放旧回复的时刻
    client_stop_ts_ms: int | None = None
    #: 新回复首音到达客户端时刻
    first_audio_ts_ms: int | None = None
    #: 本轮表达结果（completed / cancelled / failed 等）
    generation_outcome: str = "unknown"
    #: 降级原因（None = 未降级）
    degradation: str | None = None
    #: 打断是否成功（用户侧已不再听到旧回复）
    succeeded: bool = False

    def interruption_total_ms(self) -> int | None:
        """端到端打断总延迟；缺少任一端点时返回 None（不臆造数值）。"""
        if self.user_speech_start_ts_ms is None or self.client_stop_ts_ms is None:
            return None
        return self.client_stop_ts_ms - self.user_speech_start_ts_ms


class MetricsCollector:
    """打断样本采集与分位数统计。

    §5.3 硬性要求：``samples()`` 保留全部样本（含失败），失败率单独统计；
    分位数采用 nearest-rank（``sorted[i]`` 取 ``ceil(p*n)-1``）。
    未记录该指标时点的样本只缺席该指标的分位数分布，不从样本库中删除。
    """

    def __init__(self) -> None:
        self._samples: list[TurnMetrics] = []

    def record(self, sample: TurnMetrics) -> None:
        """记录一条打断样本（成功与失败都记录）。"""
        self._samples.append(sample)

    def samples(self) -> list[TurnMetrics]:
        """返回全部样本的副本（防外部篡改内部状态）。"""
        return list(self._samples)

    def count(self) -> int:
        return len(self._samples)

    def failure_rate(self) -> float:
        """失败样本占比（0~1）；无样本时返回 0.0。"""
        if not self._samples:
            return 0.0
        failed = sum(1 for s in self._samples if not s.succeeded)
        return failed / len(self._samples)

    def p50(self, metric: str) -> int | float | None:
        return self._percentile(metric, 0.5)

    def p95(self, metric: str) -> int | float | None:
        return self._percentile(metric, 0.95)

    def _percentile(self, metric: str, p: float) -> int | float | None:
        values = sorted(
            value
            for sample in self._samples
            if (value := self._metric_value(sample, metric)) is not None
        )
        if not values:
            return None
        index = math.ceil(p * len(values)) - 1
        return values[index]

    @staticmethod
    def _metric_value(sample: TurnMetrics, metric: str) -> int | float | None:
        """取指标值：数据字段直接取，方法字段（interruption_total_ms 等）调用后取。"""
        value = getattr(sample, metric, None)
        if callable(value):
            value = value()
        return value
