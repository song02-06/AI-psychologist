"""语义行为指令协议（v2.5 §五.3）。

V2 时代主脑下发给渲染端的是整数 ``audiotype``（2~5），与具体形象素材
强耦合，且 custom audiotype>1 会劫持音频管线。V2.5 起协议层改为语义指令：

    BehaviorCommand(state="nod", emotion="sad", intensity=0.7)

- wav2lip 后端：经 ``AvatarManifest.state_map`` 翻译为本地 audiotype 片段；
- V3 的 LivePortrait/Ditto 后端：直接驱动连续面部微表情（微笑/皱眉/点头）。

``BehaviorDirective.avatar_audiotype``（BehaviorController 的符号输出）
保持 "listen"/"nod"/"smile"/"serious" 命名，经 ``BehaviorCommand.of_directive``
转换成语义指令上送渲染端。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class BehaviorCommand:
    """一次语义行为指令（主脑 → 渲染端）。"""

    state: str                      # 语义姿态：idle/listen/nod/smile/serious/comfort…
    emotion: str | None = None      # 统一 7 类情绪标签（V3 微表情驱动用）
    intensity: float = 0.7          # 0~1；wav2lip 后端忽略，微表情后端使用
    reason: str = ""                # 决策来源（可观测性）
    params: dict[str, Any] = field(default_factory=dict)  # 后端扩展参数

    def __post_init__(self) -> None:
        self.intensity = min(1.0, max(0.0, float(self.intensity)))

    def to_wire(self) -> dict[str, Any]:
        """WS/HTTP 上送格式。"""
        return {
            "cmd": "set_behavior",
            "state": self.state,
            "emotion": self.emotion,
            "intensity": self.intensity,
            "reason": self.reason,
            "params": self.params,
        }

    @classmethod
    def from_wire(cls, payload: dict[str, Any]) -> "BehaviorCommand":
        if not isinstance(payload, dict) or payload.get("cmd") != "set_behavior":
            raise ValueError(f"非法行为指令: {payload!r}")
        state = payload.get("state")
        if not isinstance(state, str) or not state.strip():
            # 缺 state 属协议违规：显式拒绝，客户端错误必须可见（不静默转 idle）
            raise ValueError(f"行为指令缺少 state: {payload!r}")
        return cls(
            state=state.strip(),
            emotion=payload.get("emotion"),
            intensity=float(payload.get("intensity") or 0.7),
            reason=str(payload.get("reason") or ""),
            params=dict(payload.get("params") or {}),
        )

    @classmethod
    def of_directive(cls, directive: Any) -> "BehaviorCommand":
        """从 BehaviorController 的 BehaviorDirective 构造（符号姿态名兼容）。"""
        state = getattr(directive, "avatar_audiotype", None) or "idle"
        return cls(
            state=str(state),
            emotion=getattr(directive, "tts_emotion", None),
            intensity=0.7,
            reason=getattr(directive, "source", "") or "",
        )
