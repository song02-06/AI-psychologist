"""心理教练对话工作流：运行配置。

设计原则
--------

1. **可独立运行**：不导入 ``app.core.config``（那个模块在 import 时就会校验
   ``DATABASE_URL`` / ``JWT_SECRET_KEY``，独立跑本工作流不该被数据库配置绑架）；
   这里只读环境变量与后端根目录的 ``.env``。
2. **不重复配置**：LLM 的 Key / Base URL / 模型名沿用后端已有的
   ``DEEPSEEK_API_KEY`` / ``DEEPSEEK_BASE_URL`` / ``DEEPSEEK_MODEL``，
   避免同一个值要在两处维护。
3. **可回退到完全等价**：``COACH_FLOW_STRICT_DSL=true`` 会关掉所有
   "相对 DSL 的加固"，让行为退回到与原 Chatflow 一致（差异清单见 README）。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: 后端根目录（.../MindBasic-backend）：config.py 在 app/services/ai_lab/coach_flow/ 下
BACKEND_ROOT: Path = Path(__file__).resolve().parents[4]

#: 默认读取后端根目录的 .env（与主应用同一个文件）
DEFAULT_ENV_FILE: Path = Path(
    os.environ.get("COACH_FLOW_ENV_FILE") or (BACKEND_ROOT / ".env")
)


class CoachFlowConfig(BaseSettings):
    """工作流运行参数（全部可用环境变量覆盖）。"""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        env_prefix="COACH_FLOW_",
        extra="ignore",
        case_sensitive=False,
        # 让构造函数里的 api_key=... / base_url=... 也能生效
        # （validation_alias 只声明了环境变量名，默认不接受字段名传参）
        populate_by_name=True,
    )

    # ── 上游模型（OpenAI 兼容 /chat/completions）──────────────────────────
    api_key: str = Field(
        default="",
        validation_alias=AliasChoices("DEEPSEEK_API_KEY", "COACH_FLOW_API_KEY"),
        description="模型 API Key；沿用后端 DEEPSEEK_API_KEY",
    )
    base_url: str = Field(
        default="https://api.deepseek.com",
        validation_alias=AliasChoices("DEEPSEEK_BASE_URL", "COACH_FLOW_BASE_URL"),
        description="接口根地址（不含 /chat/completions）",
    )
    model: str = Field(
        default="deepseek-v4-flash",
        validation_alias=AliasChoices("DEEPSEEK_MODEL", "COACH_FLOW_MODEL"),
        description="与 DSL 中 6 个 LLM 节点绑定的模型保持一致",
    )

    # ── 请求参数 ──────────────────────────────────────────────────────────
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    #: 关闭推理链（deepseek-v4-flash 默认先 reasoning 再正文，会拖慢首字并挤占 max_tokens）。
    #: 置空则不下发该参数。取值 "none" 表示关闭。
    reasoning_effort: str = "none"
    #: 结构化节点是否下发 response_format={"type": "json_object"}
    json_mode: bool = True
    timeout_seconds: float = Field(default=90.0, gt=0)
    connect_timeout_seconds: float = Field(default=10.0, gt=0)
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_backoff_seconds: float = Field(default=0.5, ge=0)
    retry_max_backoff_seconds: float = Field(default=8.0, ge=0)

    # 各节点的生成长度上限。DSL 未显式声明 max_tokens（用供应商默认），
    # 这里按节点职责给保守上限，避免长文挤占实时语音链路。
    max_tokens_risk: int = Field(default=400, ge=64)
    max_tokens_progress: int = Field(default=400, ge=64)
    max_tokens_high: int = Field(default=700, ge=64)
    max_tokens_medium: int = Field(default=600, ge=64)
    max_tokens_summary: int = Field(default=800, ge=64)
    max_tokens_coach: int = Field(default=600, ge=64)

    # ── 熔断（阈值 / 冷却语义与 llm.py 的 CircuitBreaker 一致）─────────────
    circuit_threshold: int = Field(default=3, ge=0)
    circuit_cooldown_seconds: float = Field(default=120.0, ge=0)

    # ── 知识库检索（DSL 由外部注入 knowledge_context，原生实现自带兜底检索）──
    knowledge_enabled: bool = True
    knowledge_top_k: int = Field(default=2, ge=1, le=20)
    knowledge_score_threshold: float = Field(default=5.0, ge=0)
    #: kb_cards = 用仓库内的卡片索引（jieba+BM25）；none = 只在外部传入时使用
    knowledge_retriever: Literal["kb_cards", "none"] = "kb_cards"

    # ── 相对 DSL 的加固开关（strict_dsl=true 时全部关闭）─────────────────
    strict_dsl: bool = Field(
        default=False,
        description="true=严格等价于原 Chatflow；false=启用安全与可用性加固",
    )
    #: 平台侧危机规则与模型判定不一致时，允许升级到风险分支的范围：
    #: off  = 完全按模型判定（等价原 DSL，platform_risk_level 是死变量）
    #: high = 仅当平台判 HIGH 时升级（默认：强信号、误报代价低）
    #: all  = MEDIUM/HIGH 都升级（更保守，但平台规则若为关键词匹配会明显多触发）
    platform_risk_escalation: Literal["off", "high", "all"] = "high"
    #: 把平台侧阶段/目标/行动判定作为一条 system 消息注入（DSL 里这几个入参是死变量）
    inject_stage_hint: bool = True
    #: 多模态线索冲突时注入"先澄清"的 system 消息（同上，DSL 未使用该入参）
    inject_modality_conflict: bool = True
    #: 给四个 answer 节点追加「回复形态」硬约束：一句话只问一件事、
    #: 不出现会被 TTS 念出来的 markdown。实测连问率 37%→25%
    #: （见 MindBridge/assets/eval/RESULTS.md）。
    #: 为什么放在代码层而不是 DSL：DSL 是 Dify 导出物，从 Dify 重新同步会覆盖；
    #: 这条约束是与"语音播报"这一实现形态绑定的，属于平台侧加固，不属于 agent 设计。
    inject_answer_constraint: bool = True
    #: 长会话长度衰减：历史超过 _DECAY_AFTER_MESSAGES 条后，追加"本轮更短"的硬要求。
    #: 实测 12 轮会话里，前 6 轮 85 字 → 后 6 轮 98 字，语音播报会越听越累。
    inject_length_decay: bool = True
    #: 把"拒绝交流"与"无望表达"分开（见 nodes._REFUSAL_CLARIFICATION）。
    #: 默认关闭：这是安全分级策略的变更，必须在红队种子上确认不漏报后再打开。
    inject_refusal_clarification: bool = False
    #: 解析不出风险等级时的兜底等级："low" 等价于 Dify 的静默走普通分支
    risk_parse_failure_level: Literal["low", "medium"] = "medium"

    @field_validator("base_url")
    @classmethod
    def _strip_base_url(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @field_validator("reasoning_effort")
    @classmethod
    def _normalize_reasoning(cls, value: str) -> str:
        text = (value or "").strip()
        return "" if text.lower() in {"off", "false", "disable", "disabled"} else text

    @model_validator(mode="after")
    def _apply_strict_dsl(self) -> "CoachFlowConfig":
        """严格模式下把"加固"全部退掉，保证与原工作流等价。"""
        if self.strict_dsl:
            self.platform_risk_escalation = "off"
            self.inject_stage_hint = False
            self.inject_modality_conflict = False
            self.inject_answer_constraint = False
            self.inject_length_decay = False
            self.inject_refusal_clarification = False
            self.risk_parse_failure_level = "low"
        return self

    # ── 派生信息 ─────────────────────────────────────────────────────────
    @property
    def api_key_configured(self) -> bool:
        return bool(self.api_key.strip())

    def max_tokens_for(self, node: str) -> int:
        """按节点取生成长度上限（未知节点用教练节点上限）。"""
        return int(
            {
                "risk": self.max_tokens_risk,
                "progress": self.max_tokens_progress,
                "high_risk": self.max_tokens_high,
                "medium_risk": self.max_tokens_medium,
                "summary": self.max_tokens_summary,
                "coach": self.max_tokens_coach,
            }.get(node, self.max_tokens_coach)
        )

    def describe(self) -> dict[str, object]:
        """可安全打印的配置摘要（不含密钥）。"""
        return {
            "base_url": self.base_url,
            "model": self.model,
            "api_key_configured": self.api_key_configured,
            "strict_dsl": self.strict_dsl,
            "platform_risk_escalation": self.platform_risk_escalation,
            "inject_stage_hint": self.inject_stage_hint,
            "inject_modality_conflict": self.inject_modality_conflict,
            "risk_parse_failure_level": self.risk_parse_failure_level,
            "knowledge_enabled": self.knowledge_enabled,
            "knowledge_retriever": self.knowledge_retriever,
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
        }


@lru_cache(maxsize=1)
def get_config() -> CoachFlowConfig:
    """进程内单例配置。"""
    return CoachFlowConfig()


def reset_config_cache() -> None:
    """清空配置缓存（测试 / 热更新环境变量后调用）。"""
    get_config.cache_clear()


__all__ = [
    "BACKEND_ROOT",
    "DEFAULT_ENV_FILE",
    "CoachFlowConfig",
    "get_config",
    "reset_config_cache",
]
