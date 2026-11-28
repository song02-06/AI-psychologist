"""Safety Guard / Response Guard 分层（评审 v1.1 §3.10，P0）。

评审结论：危机检测与回复任务必须分层——Safety Guard 运行在 SessionOrchestrator
的 **PERCEPTION 槽位**，打断只取消 RESPONSE/PLAYBACK 槽位（见 core/orchestrator
``INTERRUPT_CANCEL_SLOTS``），因此危机检测永远不会被用户打断波及，保证高危表达
即使发生在打断瞬间也能被捕获并上报。

本模块职责：

- ``SafetyGuard.detect``：调用危机评估器（即 crisis_adapter.assess），按
  ``(turn_id, level, 文本归一化 hash)`` 在时间窗内去重，每次有效检测通过
  EventBus 发布 ``BridgeEvent.SAFETY_EVENT``；评估器抛异常时记录日志并返回
  None，危机检测失败不允许炸掉主链路（异常本身由日志暴露，不静默）；
- ``ResponseGuard.policy``：把安全等级映射为回复策略（阻断/谨慎/正常），
  供 RESPONSE 任务在生成前查询，是「阻断生成」与「附带资源」的唯一权威表。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from mindbridge.contracts.audio import now_ms
from mindbridge.contracts.events import BridgeEvent, BridgeMessage, EventBus

log = logging.getLogger("mindbridge.safety_guard")

#: 危机评估器调用约定：``assess(text, modality_signals) -> CrisisAssessment``
Assessor = Callable[[str | None, dict[str, Any] | None], Any]


def _normalize_text_key(text: str | None) -> str:
    """去重用的文本归一化：去掉全部空白并小写，避免等价表述被重复上报。"""
    return "".join((text or "").split()).casefold()


@dataclass(slots=True)
class SafetyFinding:
    """一次危机检测的结论（含去重状态）。"""

    level: str                 # NONE / LOW / MEDIUM / HIGH（crisis_rules 四级）
    score: int                 # 0-100 风险分
    reasons: tuple[str, ...]
    turn_id: int | None
    ts_ms: int
    deduped: bool              # True 表示窗口内重复，本次未再发布事件


class SafetyGuard:
    """危机检测守卫。评估器与事件发布解耦，本类只负责调度、去重与观测。"""

    def __init__(
        self,
        bus: EventBus,
        assessor: Assessor,
        *,
        dedup_window_ms: int = 15_000,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self._bus = bus
        self._assessor = assessor
        self._dedup_window_ms = dedup_window_ms
        self._clock = clock
        #: (turn_id, level, text_key) → 上次发布 ts_ms；仅进程内去重，不跨会话
        self._recent: dict[tuple[Any, str, str], int] = {}

    async def detect(
        self,
        *,
        text: str | None,
        modality_signals: dict[str, Any] | None = None,
        turn_id: int | None = None,
    ) -> SafetyFinding | None:
        """执行一次危机检测；评估器异常 → 记录日志并返回 None，不向上抛。

        窗口内的重复检测不重复发布事件（避免同一条风险文本连续触发事件风暴），
        但仍返回带 ``deduped=True`` 的结论，调用方据此跳过重复的工单动作。
        """
        try:
            assessment = self._assessor(text, modality_signals)
        except Exception:
            log.exception("[safety_guard] 危机评估器异常，本轮检测失败")
            return None
        if assessment is None:
            return None

        level = getattr(assessment, "level", None)
        score = int(getattr(assessment, "risk_score", 0))
        reasons = tuple(getattr(assessment, "reasons", ()))
        ts_ms = self._clock()
        key = (turn_id, level, _normalize_text_key(text))
        last = self._recent.get(key)
        deduped = last is not None and ts_ms - last < self._dedup_window_ms

        if not deduped:
            self._recent[key] = ts_ms
            await self._bus.publish(BridgeMessage(
                event=BridgeEvent.SAFETY_EVENT,
                payload={
                    "level": level,
                    "score": score,
                    "reasons": list(reasons),
                    "flagged": bool(getattr(assessment, "flagged", False)),
                    "modality_signals": modality_signals,
                },
                turn_id=turn_id,
                ts_ms=ts_ms,
            ))
        self._prune_expired(ts_ms)
        return SafetyFinding(
            level=level,
            score=score,
            reasons=reasons,
            turn_id=turn_id,
            ts_ms=ts_ms,
            deduped=deduped,
        )

    def _prune_expired(self, ts_ms: int) -> None:
        """清理窗口外的去重记录，防长会话下字典无界增长。"""
        expired = [
            key for key, last in self._recent.items()
            if ts_ms - last >= self._dedup_window_ms
        ]
        for key in expired:
            self._recent.pop(key, None)

    def reset(self) -> None:
        """清空去重记录（会话销毁/新一轮开始时调用）。"""
        self._recent.clear()


class ResponseGuard:
    """回复策略分层表：安全等级 → 生成策略（评审 §3.10）。

    HIGH 阻断生成并强制附带资源；MEDIUM 谨慎回应（限内容、附带资源）；
    LOW/NONE 正常回应但语气保持温和。等级超出四级枚举时抛 KeyError——
    危机等级是危机规则模块的封闭枚举，出现未知值说明调用方有 bug，不应静默降级。
    """

    _POLICIES: dict[str, dict[str, Any]] = {
        "HIGH": {"policy": "block_generation", "attach_resources": True, "style": "严肃平静"},
        "MEDIUM": {"policy": "caution", "attach_resources": True, "style": "平静关切"},
        "LOW": {"policy": "normal", "attach_resources": False, "style": "温和"},
        "NONE": {"policy": "normal", "attach_resources": False, "style": "温和"},
    }

    @staticmethod
    def policy(level: str | None) -> dict[str, Any]:
        """等级 → 回复策略映射；``None`` 视为 NONE（正常 + 温和）。"""
        normalized = "NONE" if level is None else level.upper()
        return ResponseGuard._POLICIES[normalized]
