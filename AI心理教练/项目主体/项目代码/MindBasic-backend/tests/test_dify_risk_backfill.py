"""工作流自判风险等级的留痕补写测试。

背景：平台侧四级风险与工作流三级风险的一致性统计，要求
``multimodal_analysis_records.dify_risk_level`` 有值。这一列原名取自 Dify 工作流的
结束事件；引擎换成原生 ``coach_flow`` 后列名沿用（迁移历史已落地、统计口径已对外
暴露），含义改为"工作流引擎自判等级"。等级随 ``meta`` 事件直接到达，不再需要解析
SSE 的结束事件，所以这里只验证"补写"这一段。解析侧的等价测试见
``tests/test_coach_flow.py``（``meta`` 事件的 ``risk.risk_level``）。
"""

import asyncio
import time

from sqlalchemy import delete, select

from app.db.session import SessionLocal
from app.models.analysis import MultimodalAnalysisRecord
from app.services.analysis_record_service import (
    AnalysisSnapshot,
    save_snapshot,
    update_dify_risk_level,
)


# ============================================================
#  补写：写入的是"该会话最近一行"，且值被规范成小写
# ============================================================
def test_update_dify_risk_level_backfills_latest_row():
    """补写应命中该会话最近一轮留痕，并把值规范为小写。"""
    marker = f"pytest-dify-risk-{int(time.time() * 1000)}"
    snapshot = AnalysisSnapshot.from_video_call(
        user_id=None,
        session_id=marker,
        asr_text="我最近总是提不起劲",
        risk={"level": "MEDIUM", "riskScore": 45},
        status="ok",
    )
    assert asyncio.run(save_snapshot(snapshot)) is True

    assert asyncio.run(update_dify_risk_level(marker, "HIGH")) is True

    db = SessionLocal()
    try:
        row = db.scalar(
            select(MultimodalAnalysisRecord).where(
                MultimodalAnalysisRecord.session_id == marker
            )
        )
        assert row is not None
        assert row.dify_risk_level == "high", row.dify_risk_level
        assert row.risk_level == "MEDIUM", "平台侧等级不应被覆盖"

        db.execute(
            delete(MultimodalAnalysisRecord).where(
                MultimodalAnalysisRecord.session_id == marker
            )
        )
        db.commit()
    finally:
        db.close()


def test_update_dify_risk_level_is_safe_without_row():
    """没有对应留痕行时返回 False，不抛异常（留痕失败不得影响通话）。"""
    assert asyncio.run(update_dify_risk_level("pytest-no-such-session", "high")) is False
    assert asyncio.run(update_dify_risk_level("pytest-no-such-session", None)) is False
    assert asyncio.run(update_dify_risk_level("", "high")) is False
