"""情感感知行为控制器（评审 v1.1 §四，P2 增强项）。

评审结论：仅实现「悲伤就安慰、开心就微笑」会表现机械。控制器把情绪识别与
共情表达策略分离：输入（用户情绪 + 置信度 / 教练阶段 / 安全等级 / 交互状态
与持续时间）→ 输出（语音表达 / 视觉表达 / 交互策略）。

设计约束（评审 §四）：

- 安全优先级最高：高风险表达立即执行 SAFETY_PROTOCOL，无视冷却与平滑；
- 低置信度门控：识别不稳时不乱表达，转为中性倾听 + 提问确认；
- 状态平滑：候选指令需持续 ``persist_ms`` 才替换当前（防情绪抖动导致闪变）；
- 动作冷却：audiotype 切换最小冷却 3s（评审 §四初始参数）；安全与打断例外；
- 默认中性：任何未命中规则的输入都落到中性倾听。

注意（评审 §四）：LiveTalking 的 custom audiotype 是预录静音底板机制，不等同于
实时任意表情生成——本控制器定位为「情感驱动的姿态与语音联动」，audiotype 取值
需与 LiveTalking 端 customopt 配置对齐（默认值 listen/nod/smile/serious）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class InteractionIntent(str, Enum):
    NORMAL = "normal"            # 常规回应
    FOLLOW_UP = "follow_up"      # 追问/共情跟进
    WAIT = "wait"                # 适度等待（沉默/愤怒场景不抢话）
    GUIDE = "guide"              # 引导梳理（焦虑）
    CLARIFY = "clarify"          # 低置信度/冲突 → 提问确认
    SAFETY_PROTOCOL = "safety_protocol"  # 高风险表达 → 安全策略


@dataclass(slots=True)
class BehaviorInputs:
    """一次决策的输入快照。所有情绪标签对齐统一 7 类标签空间。"""

    primary_emotion: str | None
    confidence: float
    coach_stage: str | None = None
    safety_level: str | None = None        # NONE/LOW/MEDIUM/HIGH（crisis_rules 四级）
    is_speaking: bool = False
    silence_ms: float = 0.0                # 用户持续沉默时长
    now: float = field(default_factory=time.monotonic)


@dataclass(slots=True)
class BehaviorDirective:
    tts_emotion: str                       # TTS 语气标签（温和/平静/积极/中性/严肃）
    tts_rate: str                          # 语速指令（edge-tts / 阿里云标签映射）
    avatar_audiotype: str | None           # LiveTalking custom audiotype；None=不切换
    intent: InteractionIntent
    source: str                            # 命中的规则 id（可观测）
    reason: str = ""

    def as_tts_style(self) -> dict[str, str]:
        return {"emotion": self.tts_emotion, "rate": self.tts_rate}


@dataclass(slots=True)
class BehaviorControllerConfig:
    confidence_gate: float = 0.55          # 低于该置信度 → 中性 + 提问确认
    persist_ms: float = 1500.0             # 候选指令需持续的时长（平滑）
    avatar_cooldown_ms: float = 3000.0     # audiotype 切换冷却（评审 §四初始参数）
    silence_wait_ms: float = 6000.0        # 沉默超过该时长 → WAIT（保持倾听姿态）
    #: (情绪, 教练阶段可选) → 指令；阶段未列出的情绪走兜底行
    emotion_rules: dict[str, BehaviorDirective] = field(default_factory=dict)


def _default_rules() -> dict[str, BehaviorDirective]:
    """评审 §四「用户状态 → 数字人表现」表的实现。"""
    return {
        "sad": BehaviorDirective(
            tts_emotion="温和", tts_rate="-10%", avatar_audiotype="nod",
            intent=InteractionIntent.FOLLOW_UP, source="emotion:sad",
            reason="情绪接纳，关切倾听",
        ),
        "anxious": BehaviorDirective(
            tts_emotion="平静", tts_rate="-5%", avatar_audiotype="listen",
            intent=InteractionIntent.GUIDE, source="emotion:anxious",
            reason="稳定注视，引导梳理",
        ),
        "angry": BehaviorDirective(
            tts_emotion="克制", tts_rate="+0%", avatar_audiotype="listen",
            intent=InteractionIntent.WAIT, source="emotion:angry",
            reason="认真倾听，避免对抗",
        ),
        "happy": BehaviorDirective(
            tts_emotion="积极", tts_rate="+10%", avatar_audiotype="smile",
            intent=InteractionIntent.FOLLOW_UP, source="emotion:happy",
            reason="自然微笑，正向强化",
        ),
        "fearful": BehaviorDirective(
            tts_emotion="平静", tts_rate="-10%", avatar_audiotype="listen",
            intent=InteractionIntent.GUIDE, source="emotion:fearful",
            reason="稳定安抚，梳理担忧",
        ),
        "sad_closing": BehaviorDirective(
            tts_emotion="温和", tts_rate="-5%", avatar_audiotype="nod",
            intent=InteractionIntent.FOLLOW_UP, source="stage:sad_closing",
            reason="收尾阶段共情确认",
        ),
    }


class BehaviorController:
    """确定性决策器：同输入同输出；时间通过 ``clock`` 注入便于测试。"""

    def __init__(
        self,
        config: BehaviorControllerConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config or BehaviorControllerConfig()
        if not self._config.emotion_rules:
            self._config.emotion_rules = _default_rules()
        self._clock = clock
        self._candidate: BehaviorDirective | None = None
        self._candidate_since: float = 0.0
        self._current: BehaviorDirective | None = None
        self._last_audiotype_switch: float = -1e9
        self._pending_audiotype: tuple[str, float] | None = None   # (姿态, 冻结时间)

    def decide(self, inputs: BehaviorInputs) -> BehaviorDirective:
        """返回当前应生效的指令（含平滑与冷却后的结果）。"""
        self._flush_pending_audiotype(inputs.now)
        raw = self._raw_decision(inputs)

        # 安全与打断优先级最高：立即生效，绕过平滑与冷却
        if raw.intent is InteractionIntent.SAFETY_PROTOCOL:
            self._apply(raw, inputs.now, bypass_cooldown=True)
            return self._current if self._current is not None else raw

        # 首帧直接生效（无历史状态可平滑）
        if self._current is None:
            self._apply(raw, inputs.now, bypass_cooldown=True)
            return self._current if self._current is not None else raw

        # 与当前同源：维持现状
        if raw.source == self._current.source:
            return self._current

        # 平滑：新候选需持续 persist_ms 才替换当前
        if self._candidate is None or self._candidate.source != raw.source:
            self._candidate = raw
            self._candidate_since = inputs.now
        elif inputs.now - self._candidate_since >= self._config.persist_ms:
            self._apply(raw, inputs.now, bypass_cooldown=False)
        return self._current

    def _flush_pending_audiotype(self, now: float) -> None:
        """冷却期内被冻结的姿态切换，冷却结束后补上（防姿态永久冻结）。"""
        if self._pending_audiotype is None or self._current is None:
            return
        audiotype, _since = self._pending_audiotype
        if now - self._last_audiotype_switch >= self._config.avatar_cooldown_ms:
            self._current.avatar_audiotype = audiotype
            self._last_audiotype_switch = now
            self._pending_audiotype = None

    def _apply(self, directive: BehaviorDirective, now: float, *, bypass_cooldown: bool) -> None:
        if (
            directive.avatar_audiotype is not None
            and self._current is not None
            and directive.avatar_audiotype != self._current.avatar_audiotype
            and not bypass_cooldown
            and now - self._last_audiotype_switch < self._config.avatar_cooldown_ms
        ):
            # 冷却期内保留新语音策略，但冻结姿态切换；姿态待冷却结束后补上
            self._current = BehaviorDirective(
                tts_emotion=directive.tts_emotion,
                tts_rate=directive.tts_rate,
                avatar_audiotype=self._current.avatar_audiotype,
                intent=directive.intent,
                source=directive.source,
                reason=directive.reason + "（姿态切换冷却中）",
            )
            self._pending_audiotype = (directive.avatar_audiotype, now)
            self._candidate = None
            return
        if (
            directive.avatar_audiotype is not None
            and self._current is not None
            and directive.avatar_audiotype != self._current.avatar_audiotype
        ):
            self._last_audiotype_switch = now
        self._pending_audiotype = None
        self._current = directive
        self._candidate = None   # 已生效：同一来源再次命中时重新起算持久时长

    def _raw_decision(self, inputs: BehaviorInputs) -> BehaviorDirective:
        # 1) 安全优先级（评审 §四：高风险表达执行安全策略，不机械共情）
        if inputs.safety_level in ("MEDIUM", "HIGH"):
            return BehaviorDirective(
                tts_emotion="严肃", tts_rate="-10%", avatar_audiotype="serious",
                intent=InteractionIntent.SAFETY_PROTOCOL, source="safety",
                reason="执行安全策略：清晰平静陈述、提供资源、不再共情引导",
            )

        # 2) 低置信度门控（评审 §四：识别冲突或低置信度 → 中性倾听 + 提问确认）
        if inputs.confidence < self._config.confidence_gate or inputs.primary_emotion is None:
            return BehaviorDirective(
                tts_emotion="中性", tts_rate="+0%", avatar_audiotype=None,
                intent=InteractionIntent.CLARIFY, source="low_confidence",
                reason="情感识别不稳定，通过提问确认",
            )

        # 3) 长时间沉默：保持倾听姿态，不急于发声
        if not inputs.is_speaking and inputs.silence_ms >= self._config.silence_wait_ms:
            return BehaviorDirective(
                tts_emotion="中性", tts_rate="+0%", avatar_audiotype="listen",
                intent=InteractionIntent.WAIT, source="silence",
                reason="用户长时间沉默，适度等待",
            )

        # 4) 情绪映射：先查「情绪×阶段」细粒度规则，再查情绪兜底
        emotion = inputs.primary_emotion
        rules = self._config.emotion_rules
        if inputs.coach_stage:
            key = f"{emotion}_{inputs.coach_stage}"
            if key in rules:
                return rules[key]
        if emotion in rules:
            return rules[emotion]

        # 5) 默认中性（评审 §四：未命中 → 中性倾听）
        return BehaviorDirective(
            tts_emotion="中性", tts_rate="+0%", avatar_audiotype="listen",
            intent=InteractionIntent.NORMAL, source="default",
            reason="默认中性倾听",
        )

    def reset(self) -> None:
        self._candidate = None
        self._current = None
        self._last_audiotype_switch = -1e9
        self._pending_audiotype = None
