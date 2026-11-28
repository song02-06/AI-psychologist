"""危机评估适配器：桥接层 → MindBasic crisis_rules 的薄封装（评审 v1.1 §3.10）。

依据（已读源码确认）：

- ``app/services/crisis_rules.py`` 的 ``assess_crisis(text, *, signals=None,
  extra_high_keywords=()) -> CrisisAssessment``（crisis_rules.py:481）；
- ``CrisisAssessment``（crisis_rules.py:382，frozen dataclass）：字段
  ``level``（NONE/LOW/MEDIUM/HIGH）、``risk_score``（0-100）、
  ``matched_keywords``、``reasons``、``signals``；属性 ``flagged`` /
  ``level_label_cn``；方法 ``to_dict()``；
- ``ModalitySignals``（crisis_rules.py:349）：字段 ``voice_emotion`` /
  ``voice_confidence`` / ``facial_emotion`` / ``facial_confidence`` /
  ``facial_frames``；类方法 ``from_mapping(dict)``（crisis_rules.py:368）。

默认评估器懒导入并做一次 ``ModalitySignals.from_mapping`` 转换后再调用
``assess_crisis``；注入自定义评估器时按约定 ``assess(text, modality_signals)``
原样透传（转换责任归注入方）。import 失败抛 ``CrisisUnavailableError``——
LiveTalking 环境 import 本包不会误触 MindBasic 依赖。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

log = logging.getLogger("mindbridge.crisis_adapter")

#: 注入评估器的调用约定：assess(text, modality_signals) -> CrisisAssessment
Assessor = Callable[[str | None, dict[str, Any] | None], Any]


class CrisisUnavailableError(RuntimeError):
    """MindBasic crisis_rules 不可导入（非 MindBasic 宿主环境）。"""


class CrisisAdapter:
    """危机规则薄封装；判定逻辑与阈值常量全部留在 MindBasic crisis_rules。"""

    def __init__(self, assessor: Assessor | None = None) -> None:
        self._assessor = assessor
        self._default: Assessor | None = None

    def _load_default(self) -> Assessor:
        try:
            from app.services.crisis_rules import (  # noqa: PLC0415
                ModalitySignals,
                assess_crisis,
            )
        except ImportError as exc:
            raise CrisisUnavailableError(
                "无法导入 app.services.crisis_rules.assess_crisis："
                "MindBasic 危机规则不在当前 Python 路径中"
            ) from exc

        def _assess(text: str | None, signals: dict[str, Any] | None) -> Any:
            # dict → ModalitySignals.from_mapping（crisis_rules.py:368，
            # 容忍缺字段与类型异常），再交给官方入口
            modality = ModalitySignals.from_mapping(signals) if signals is not None else None
            return assess_crisis(text, signals=modality)

        self._default = _assess
        return _assess

    def assess(
        self,
        text: str | None,
        modality_signals: dict[str, Any] | None = None,
    ) -> Any:
        """执行危机评估并原样返回 :class:`CrisisAssessment`（调用方消费 .level 等属性）。"""
        if self._assessor is not None:
            # 注入路径：原样透传，不做转换（测试替身/替代实现自行解释信号字典）
            return self._assessor(text, modality_signals)
        if self._default is None:
            self._default = self._load_default()
        return self._default(text, modality_signals)
