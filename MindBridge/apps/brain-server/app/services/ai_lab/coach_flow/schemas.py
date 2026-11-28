"""入口入参 / 结构化输出 / 运行结果的数据结构。

字段与 Dify「开始节点」（节点 id ``1786523214663``）的 19 个变量逐一对应，
命名保持一致，便于把前端/平台侧的 payload 原样喂进来，也便于和 DSL 对照。
DSL 里声明成 ``text-input`` 的布尔量（``goal_clear`` / ``action_ready`` /
``should_summarize_hint`` / ``modality_conflict``）在这里既接受布尔值，
也接受中文「开启/关闭」与 ``"true"/"false"``，避免再出现
"JSON true 被 text-input 拒绝、大写 True 匹配不上 'true'" 那类问题。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: 风险等级（与 DSL「安全风险识别」节点的 enum 一致）
RiskLevel = Literal["low", "medium", "high"]

#: 教练阶段（与 DSL「教练进度判断」节点的 enum 一致）
Stage = Literal["opening", "exploration", "goal_setting", "action_planning", "closing"]

#: 本轮命中的回复分支（对应 DSL 的 4 个 answer 节点）
Branch = Literal["high", "medium", "summary", "normal"]

STAGES: tuple[str, ...] = (
    "opening",
    "exploration",
    "goal_setting",
    "action_planning",
    "closing",
)

RISK_LEVELS: tuple[str, ...] = ("low", "medium", "high")

_TRUE_WORDS = {"true", "1", "yes", "y", "on", "是", "开启", "打开", "真", "有"}
_FALSE_WORDS = {"false", "0", "no", "n", "off", "否", "关闭", "关", "假", "无", ""}

_PLATFORM_RISK_MAP = {
    "low": "low",
    "l0": "low",
    "低": "low",
    "低风险": "low",
    "medium": "medium",
    "mid": "medium",
    "中": "medium",
    "中风险": "medium",
    "high": "high",
    "高": "high",
    "高风险": "high",
    "none": "",
    "": "",
}


def coerce_bool(value: Any, *, default: bool = False) -> bool:
    """把布尔 / 数字 / 中英文文本统一转成 ``bool``（无法识别时取 ``default``）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return default


def normalize_platform_risk(value: Any) -> str:
    """把平台侧风险等级（``LOW``/``MEDIUM``/``HIGH``/``NONE``/中文）压成小写。"""
    if value is None:
        return ""
    return _PLATFORM_RISK_MAP.get(str(value).strip().lower(), "")


class ChatTurn(BaseModel):
    """一条历史对话消息（Dify 的 memory）。"""

    model_config = ConfigDict(extra="ignore")

    role: Literal["user", "assistant", "system"]
    content: str = ""

    @field_validator("content", mode="before")
    @classmethod
    def _stringify(cls, value: Any) -> str:
        return "" if value is None else str(value)

    @field_validator("content")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class CrisisResource(BaseModel):
    """经过人工核验的危机资源（高风险分支唯一允许出现的具体联系方式）。

    DSL 的高风险提示词明确禁止模型自行编造热线号码，但工作流本身没有提供
    任何"已验证资源"的入口。原生实现把它变成一个显式入参：只有
    ``verified=True`` 的条目才会被注入提示词。
    """

    model_config = ConfigDict(extra="ignore")

    label: str = Field(..., description="如「全国心理援助热线」")
    phone: str = Field(default="", description="经过核验的号码，可为空")
    note: str = Field(default="", description="使用说明，如「24 小时」")
    verified: bool = True


class FlowInputs(BaseModel):
    """工作流入口（Dify Start 节点 ``1786523214663`` 的等价入参）。"""

    model_config = ConfigDict(extra="ignore")

    # ── 用户本轮表达 ──────────────────────────────────────────────────────
    user_utterance: str = Field(default="", description="Dify: user_utterance（= sys.query）")
    asr_text: str = Field(default="", description="Dify: asr_text（语音转写）")

    # ── 多模态情绪（仅作线索）─────────────────────────────────────────────
    fusion_emotion_cn: str = ""
    fusion_confidence: float = 0.0
    facial_emotion_cn: str = ""
    facial_confidence: float = 0.0
    voice_emotion_cn: str = ""
    voice_confidence: float = 0.0
    text_emotion_cn: str = ""
    text_confidence: float = 0.0
    live_score: float = 0.0
    live_level: str = ""
    visual_description: str = ""

    # ── 平台侧判定回传 ────────────────────────────────────────────────────
    current_stage: str = Field(default="opening", description="平台侧阶段判定")
    goal_clear: bool = False
    action_ready: bool = False
    should_summarize_hint: str = Field(
        default="关闭",
        description="平台侧收束建议；DSL 条件为 contains 'true'",
    )
    platform_risk_level: str = Field(default="NONE", description="平台侧危机规则等级")
    modality_conflict: bool = False
    modality_conflict_reason: str = ""

    # ── 知识库上下文（外部检索结果；为空时由内置检索补齐）────────────────
    knowledge_context: str = ""

    # ── 会话历史（不含本轮最新一句；由调用方按会话存储提供）───────────────
    history: list[ChatTurn] = Field(default_factory=list)

    # ── 观测 ──────────────────────────────────────────────────────────────
    request_id: str = Field(default="", description="留空则自动生成，仅用于日志串联")

    @field_validator("goal_clear", "action_ready", "modality_conflict", mode="before")
    @classmethod
    def _to_bool(cls, value: Any) -> bool:
        return coerce_bool(value)

    @field_validator(
        "fusion_confidence",
        "facial_confidence",
        "voice_confidence",
        "text_confidence",
        "live_score",
        mode="before",
    )
    @classmethod
    def _to_float(cls, value: Any) -> float:
        if value is None or value == "":
            return 0.0
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, number)

    @field_validator(
        "user_utterance",
        "asr_text",
        "fusion_emotion_cn",
        "facial_emotion_cn",
        "voice_emotion_cn",
        "text_emotion_cn",
        "live_level",
        "visual_description",
        "current_stage",
        "should_summarize_hint",
        "platform_risk_level",
        "modality_conflict_reason",
        "knowledge_context",
        mode="before",
    )
    @classmethod
    def _to_text(cls, value: Any) -> str:
        return "" if value is None else str(value)

    @field_validator("history", mode="before")
    @classmethod
    def _history(cls, value: Any) -> Any:
        if value is None:
            return []
        return value

    # ── 派生量 ────────────────────────────────────────────────────────────
    @property
    def utterance(self) -> str:
        """本轮用户表达；``user_utterance`` 为空时退回 ASR 文本。"""
        return (self.user_utterance or self.asr_text or "").strip()

    @property
    def summarize_hint(self) -> bool:
        """DSL 条件里的 ``should_summarize_hint contains 'true'``。

        原工作流区分大小写，平台侧必须特意下发小写 ``"true"``；
        这里统一小写比较，布尔、``"TRUE"``、``"开启"`` 都能正确识别。
        """
        text = str(self.should_summarize_hint or "").strip().lower()
        if text in _TRUE_WORDS:
            return True
        return "true" in text

    @property
    def platform_risk(self) -> str:
        """平台侧风险等级（小写；无法识别时为空串）。"""
        return normalize_platform_risk(self.platform_risk_level)

    @property
    def has_knowledge(self) -> bool:
        return bool(self.knowledge_context.strip())

    def ensure_request_id(self) -> str:
        if not self.request_id:
            self.request_id = uuid.uuid4().hex[:12]
        return self.request_id


class RiskVerdict(BaseModel):
    """「安全风险识别」节点的结构化输出。"""

    model_config = ConfigDict(extra="ignore")

    risk_level: RiskLevel = "low"
    risk_reason: str = ""
    needs_safety_check: bool = False
    #: 是否由兜底规则（解析失败 / 平台侧升级）产生
    fallback: bool = False

    @model_validator(mode="after")
    def _sync_flag(self) -> "RiskVerdict":
        # DSL 要求 low→false、medium/high→true；模型偶发违反时以 risk_level 为准
        self.needs_safety_check = self.risk_level != "low"
        return self


class StageVerdict(BaseModel):
    """「教练进度判断 LLM」节点的结构化输出。"""

    model_config = ConfigDict(extra="ignore")

    stage: Stage = "opening"
    goal_clear: bool = False
    action_ready: bool = False
    should_summarize: bool = False
    summary_reason: str = ""
    fallback: bool = False


class NodeTrace(BaseModel):
    """单个节点的执行留痕（用于日志与排障，不含提示词正文）。"""

    node_id: str
    title: str
    ok: bool = True
    latency_ms: float = 0.0
    prompt_chars: int = 0
    error: str = ""
    usage: dict[str, int] = Field(default_factory=dict)


class FlowResult(BaseModel):
    """一次完整执行的产出。"""

    request_id: str = ""
    branch: Branch
    reply: str
    risk: RiskVerdict | None = None
    progress: StageVerdict | None = None
    knowledge_context: str = ""
    model: str = ""
    degraded: bool = False
    #: 相对 DSL 的"修复/加固"清单（见 README 差异表）
    prompt_fixes: list[str] = Field(default_factory=list)
    trace: list[NodeTrace] = Field(default_factory=list)
    latency_ms: float = 0.0
    usage: dict[str, int] = Field(default_factory=dict)


#: 流式事件：``{"type": "meta"|"delta"|"done", ...}``
FlowEvent = dict[str, Any]


__all__ = [
    "Branch",
    "ChatTurn",
    "CrisisResource",
    "FlowEvent",
    "FlowInputs",
    "FlowResult",
    "NodeTrace",
    "RISK_LEVELS",
    "RiskLevel",
    "RiskVerdict",
    "STAGES",
    "Stage",
    "StageVerdict",
    "coerce_bool",
    "normalize_platform_risk",
]
