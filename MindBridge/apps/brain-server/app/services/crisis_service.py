"""危机服务（vendored-lite，v2.5 去 DB 版）。

仅保留实时管线需要的三个能力：统一规则表评估（crisis_rules 零改动）、
来源常量、危机留痕（写 Ledger 而非 MySQL 工单）。原 MindBasic 的
工单/值班通知/用户提示体系属业务包袱，已舍弃。
"""

from __future__ import annotations

import logging
import os

from app.services.crisis_rules import (
    LEVEL_HIGH,
    LEVEL_LOW,
    LEVEL_MEDIUM,
    LEVEL_NONE,
    CrisisAssessment,
    ModalitySignals,
    assess_crisis,
)

_log = logging.getLogger("crisis-service")

SOURCE_VIDEO_CALL = "VIDEO_CALL"

#: LEVEL_* 为兼容再导出：实时管线经 ``_crisis.LEVEL_*`` 属性访问（v2.5 口径）
__all__ = [
    "assess",
    "flag_crisis_safely",
    "SOURCE_VIDEO_CALL",
    "CRISIS_KEYWORDS",
    "LEVEL_HIGH",
    "LEVEL_LOW",
    "LEVEL_MEDIUM",
    "LEVEL_NONE",
    "CrisisAssessment",
    "ModalitySignals",
]

CRISIS_KEYWORDS = [
    k.strip()
    for k in os.environ.get(
        "CRISIS_KEYWORDS",
        "自杀,想死,不想活,活不下去,结束生命,伤害自己,自残,不想存在,遗书,想离开这个世界,解脱",
    ).split(",")
    if k.strip()
]


def assess(text: str | None, signals: dict | None = None) -> CrisisAssessment:
    """按统一规则表评估风险等级（与 MindBasic 现网口径一致）。"""
    return assess_crisis(
        text,
        signals=ModalitySignals.from_mapping(signals),
        extra_high_keywords=CRISIS_KEYWORDS,
    )


async def flag_crisis_safely(user_id, source: str, text: str, *, assessment: CrisisAssessment) -> None:
    """危机留痕：写 Ledger（内存/可选 SQLite），不再建 MySQL 工单。"""
    from app.realtime import ledger

    await ledger.flag_crisis(
        user_id=user_id,
        source=source,
        text=text,
        level=assessment.level,
        score=int(assessment.risk_score),
        reasons=list(assessment.reasons),
    )
