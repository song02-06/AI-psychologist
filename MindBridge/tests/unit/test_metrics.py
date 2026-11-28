"""观测层指标测试（评审 v1.1 §5.1 / §5.3）。

覆盖：nearest-rank P50/P95 计算、失败样本保留（§5.3 禁止剔除未成功打断样本）、
空样本返回 None、缺失时点样本只缺席分位数分布。
"""

from mindbridge.observability.metrics import MetricsCollector, TurnMetrics


def _sample(total_ms: int | None, succeeded: bool = True) -> TurnMetrics:
    return TurnMetrics(
        turn_id=1,
        generation_id=1,
        user_speech_start_ts_ms=1000,
        client_stop_ts_ms=1000 + total_ms if total_ms is not None else None,
        succeeded=succeeded,
    )


def test_interruption_total_ms():
    """端到端打断延迟 = client_stop - user_speech_start；缺端点返回 None。"""
    m = TurnMetrics(user_speech_start_ts_ms=1000, client_stop_ts_ms=1250, succeeded=True)
    assert m.interruption_total_ms() == 250
    missing = TurnMetrics(user_speech_start_ts_ms=None, client_stop_ts_ms=1250)
    assert missing.interruption_total_ms() is None


def test_p50_p95_nearest_rank():
    """分位数按 nearest-rank：sorted[i] 取 ceil(p*n)-1。"""
    collector = MetricsCollector()
    for total in (100, 200, 300, 400):
        collector.record(_sample(total))
    # sorted=[100,200,300,400]：p50 → ceil(2)-1=1 → 200；p95 → ceil(3.8)-1=3 → 400
    assert collector.p50("interruption_total_ms") == 200
    assert collector.p95("interruption_total_ms") == 400


def test_failed_samples_retained():
    """§5.3：未成功打断的样本必须保留在样本库中，只影响失败率统计。"""
    collector = MetricsCollector()
    collector.record(_sample(150, succeeded=True))
    collector.record(_sample(999, succeeded=False))
    collector.record(_sample(180, succeeded=False))
    assert collector.count() == 3
    assert len(collector.samples()) == 3  # 失败样本没有被剔除
    assert collector.failure_rate() == 2 / 3
    # 分位数分布包含失败样本（§5.3：统计口径不得删除它们）
    assert collector.p95("interruption_total_ms") == 999


def test_empty_collector():
    """无样本时 count=0、failure_rate=0.0、分位数返回 None。"""
    collector = MetricsCollector()
    assert collector.count() == 0
    assert collector.failure_rate() == 0.0
    assert collector.p50("interruption_total_ms") is None
    assert collector.p95("interruption_total_ms") is None


def test_missing_timestamp_excluded_from_distribution():
    """未记录该时点的样本缺席该指标分位数，但仍在样本库中（不算剔除）。"""
    collector = MetricsCollector()
    collector.record(_sample(100))
    collector.record(_sample(None))          # client_stop 缺失 → total=None
    collector.record(_sample(300))
    assert collector.count() == 3
    assert collector.p50("interruption_total_ms") == 100
    assert collector.p95("interruption_total_ms") == 300


def test_unknown_metric_returns_none():
    """未知指标字段（全部样本取值 None）返回 None 而不是抛异常。"""
    collector = MetricsCollector()
    collector.record(_sample(100))
    assert collector.p50("no_such_field") is None


def test_samples_returns_copy():
    """samples() 返回副本，外部修改不影响采集器内部状态。"""
    collector = MetricsCollector()
    collector.record(_sample(100))
    collector.samples().clear()
    assert collector.count() == 1
