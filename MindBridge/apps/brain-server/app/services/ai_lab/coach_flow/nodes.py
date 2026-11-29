"""Dify 节点 → Python 函数。

对应关系（节点 id 与 DSL 完全一致，便于对照排障）::

    1786523214663  开始节点            FlowInputs（schemas.py）
    1786974707383  安全风险识别        risk_verdict()
    1790168013931  代码执行（解析）    parse_structured_payload()
    1786976628409  条件分支            route_by_risk()
    1786977451508  高风险安全支持      high_risk_support()
    1786980152167  中风险关注          medium_risk_support()
    1787216804182  教练进度判断 LLM    coach_progress()
    1790168230700  代码执行 2（解析）  parse_structured_payload()
    1787217119842  条件分支 2          should_summarize()
    1787217704248  会话总结            session_summary()
    llm            普通心理教练        normal_coach()
    answer_*       4 个直接回复        build_answer_messages()

提示词不在这里手写：``prompts.py`` 由 DSL 直接生成，涉及 DSL 变量的地方
仍用 ``{{#node_id.var#}}`` 占位，由 ``render_template()`` 按 Start 节点变量渲染。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.errors import CoachFlowError
from app.services.ai_lab.coach_flow.llm import AsyncLLMClient
from app.services.ai_lab.coach_flow.prompts import PROMPTS, NodePrompt
from app.services.ai_lab.coach_flow.schemas import (
    Branch,
    ChatTurn,
    CrisisResource,
    FlowInputs,
    NodeTrace,
    RiskVerdict,
    STAGES,
    StageVerdict,
    coerce_bool,
)

log = logging.getLogger("coach_flow.nodes")

# ── Dify 节点 id / 标题（日志、留痕用）──────────────────────────────────
NODE_START = "1786523214663"
NODE_RISK = "1786974707383"
NODE_RISK_PARSE = "1790168013931"
NODE_BRANCH_RISK = "1786976628409"
NODE_HIGH = "1786977451508"
NODE_MEDIUM = "1786980152167"
NODE_PROGRESS = "1787216804182"
NODE_PROGRESS_PARSE = "1790168230700"
NODE_BRANCH_SUMMARY = "1787217119842"
NODE_SUMMARY = "1787217704248"
NODE_COACH = "llm"

#: DSL 代码节点保留的字段（原样照搬，含风险与阶段两组）
_KEEP_FIELDS = (
    "risk_level",
    "risk_reason",
    "needs_safety_check",
    "stage",
    "goal_clear",
    "action_ready",
    "should_summarize",
    "summary_reason",
)
_BOOL_FIELDS = ("needs_safety_check", "goal_clear", "action_ready", "should_summarize")

#: Dify 结构化输出靠平台实现；搬出来后用 response_format + 这段显式指令承载
_JSON_INSTRUCTION = (
    "【输出格式】只输出一个 JSON 对象，不要 markdown 代码块、不要任何额外说明。"
    "字段与取值必须严格符合下面的 JSON Schema：\n"
)

_VAR_PATTERN = re.compile(r"\{\{#([^#]+?)#\}\}")
_THINK_PATTERN = re.compile(r"<think>.*?</think>", re.S | re.I)
_REASONING_MARK = "<!--dify-deepseek-reasoning-->"

_STAGE_GUIDANCE: dict[str, str] = {
    "opening": "本轮先确定这次想聊的主题，建立顺畅交流，不急着深入探索。",
    "exploration": "本轮继续理解事实、感受、顾虑与资源，一次只探索一个点。",
    "goal_setting": "本轮帮助用户把「希望发生的变化」说清楚，让目标具体、可检验。",
    "action_planning": "本轮把目标缩小到「可以马上开始的第一步」，确认用户是否愿意尝试。",
    "closing": "本轮做阶段性整理：问题 → 目标 → 下一步，不再开启新的深层探索。",
}

_STAGE_LABELS: dict[str, str] = {
    "opening": "开始交流",
    "exploration": "问题探索",
    "goal_setting": "目标形成",
    "action_planning": "行动规划",
    "closing": "阶段收束",
}


# ────────────────────────────────────────────────────────────────────────────
# 运行上下文
# ────────────────────────────────────────────────────────────────────────────
@dataclass
class NodeContext:
    """一次执行内各节点共享的状态（相当于 Dify 的全局变量池）。"""

    config: CoachFlowConfig
    llm: AsyncLLMClient
    inputs: FlowInputs
    history: list[ChatTurn] = field(default_factory=list)
    knowledge_context: str = ""
    crisis_resources: list[CrisisResource] = field(default_factory=list)
    trace: list[NodeTrace] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    prompt_fixes: list[str] = field(default_factory=list)

    def note_fix(self, code: str) -> None:
        if code not in self.prompt_fixes:
            self.prompt_fixes.append(code)

    def add_usage(self, usage: dict[str, int]) -> None:
        for key, value in usage.items():
            self.usage[key] = self.usage.get(key, 0) + int(value)


# ────────────────────────────────────────────────────────────────────────────
# 变量渲染（对应 Dify 的 {{#node_id.var#}} 替换）
# ────────────────────────────────────────────────────────────────────────────
def _num(value: float) -> str:
    """数字渲染成 "0" / "0.82" 这类短形式（与 Dify 数字变量的显示一致）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    return f"{number:g}"


def start_variables(inputs: FlowInputs, knowledge_context: str = "") -> dict[str, str]:
    """Start 节点 ``1786523214663`` 的所有变量 → 渲染值。"""
    return {
        "sys.query": inputs.utterance,
        "1786523214663.user_utterance": inputs.user_utterance or inputs.utterance,
        "1786523214663.asr_text": inputs.asr_text,
        "1786523214663.visual_description": inputs.visual_description,
        "1786523214663.fusion_emotion_cn": inputs.fusion_emotion_cn,
        "1786523214663.fusion_confidence": _num(inputs.fusion_confidence),
        "1786523214663.facial_emotion_cn": inputs.facial_emotion_cn,
        "1786523214663.facial_confidence": _num(inputs.facial_confidence),
        "1786523214663.voice_emotion_cn": inputs.voice_emotion_cn,
        "1786523214663.voice_confidence": _num(inputs.voice_confidence),
        "1786523214663.text_emotion_cn": inputs.text_emotion_cn,
        "1786523214663.text_confidence": _num(inputs.text_confidence),
        "1786523214663.live_score": _num(inputs.live_score),
        "1786523214663.live_level": inputs.live_level,
        "1786523214663.current_stage": inputs.current_stage,
        "1786523214663.goal_clear": "开启" if inputs.goal_clear else "关闭",
        "1786523214663.action_ready": "开启" if inputs.action_ready else "关闭",
        "1786523214663.should_summarize_hint": str(inputs.should_summarize_hint),
        "1786523214663.platform_risk_level": inputs.platform_risk_level,
        "1786523214663.modality_conflict": "开启" if inputs.modality_conflict else "关闭",
        "1786523214663.modality_conflict_reason": inputs.modality_conflict_reason,
        "1786523214663.knowledge_context": knowledge_context,
    }


def render_template(
    template: str, variables: dict[str, str]
) -> tuple[str, list[str]]:
    """替换 ``{{#node_id.var#}}``；返回 (渲染结果, 未解析的变量名)。"""
    missing: list[str] = []

    def _substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in variables:
            return variables[key]
        missing.append(key)
        return ""

    return _VAR_PATTERN.sub(_substitute, template), missing


def format_transcript(history: Iterable[ChatTurn], limit: int) -> str:
    """把历史消息压成一段紧凑文本（供需要"看得见整段对话"的节点使用）。"""
    turns = [t for t in history if t.role in ("user", "assistant") and t.content.strip()]
    if not turns:
        return "（无）"
    lines = [f"{'用户' if t.role == 'user' else '助手'}：{t.content}" for t in turns[-limit:]]
    return "\n".join(lines)


def _history_messages(history: Iterable[ChatTurn], window: int) -> list[dict[str, str]]:
    """取最近 ``window`` 条消息（对应 DSL 每个 LLM 节点的 memory.window）。"""
    turns = [t for t in history if t.content.strip()]
    kept = turns[-window:] if window > 0 else []
    return [{"role": t.role, "content": t.content} for t in kept]


def _extra_system(ctx: NodeContext, *, for_coach: bool = False) -> list[dict[str, str]]:
    """相对 DSL 的加固消息（``strict_dsl`` / 对应开关关闭时为空）。"""
    messages: list[dict[str, str]] = []
    cfg = ctx.config

    if for_coach and cfg.inject_stage_hint:
        hint = _stage_hint(ctx.inputs)
        if hint:
            messages.append({"role": "system", "content": hint})
    if for_coach and cfg.inject_modality_conflict and ctx.inputs.modality_conflict:
        reason = ctx.inputs.modality_conflict_reason.strip()
        detail = f"（{reason}）" if reason else ""
        messages.append(
            {
                "role": "system",
                "content": (
                    f"本轮多模态线索不一致{detail}：语音、表情与文字表达指向的状态可能不同。"
                    "不要按单一线索下结论，也不要点破设备识别结果；"
                    "先用一句温和的话确认用户的真实感受，再继续教练对话。"
                ),
            }
        )
    return messages


#: 相对 DSL 的「回复形态」硬约束。绑定的不是 agent 设计，而是**语音播报**这一
#: 实现形态：一轮里抛两个问句，文字聊天还能忍，TTS 会连读成两段追问；
#: markdown 加粗会被念成"星号星号"。实测连问率 37%→25%、违规项清零。
_ANSWER_CONSTRAINT = (
    "【本轮硬约束·回复形态】\n"
    "1. 整轮只允许出现一个问句：问号最多一个。不要出现「是A还是B？另外……」"
    "这类双问，也不要在问句后面再补一个追问；需要了解的信息挑最关键的一条问，"
    "其余用陈述句表达。\n"
    "2. 提问要用完整的问句并以问号收尾，不要用陈述语气把问题写出来"
    "（否则语音合成会读成陈述句）。收束总结与安全分支不强制提问。\n"
    "3. 回复会直接送进语音合成：不得出现任何 markdown 格式符——不要用 ** 加粗、"
    "# 标题、1. 或 - 列举、反引号、表格；所有内容必须能被原样朗读。\n"
    "4. 高风险场景同样适用第 3 条：安全提示用短句和陈述句，不要用加粗强调。"
)


def _answer_constraint_message(ctx: NodeContext) -> dict[str, str]:
    """回复形态约束（关闭开关时为 None）。"""
    if not ctx.config.inject_answer_constraint:
        return None
    return {"role": "system", "content": _ANSWER_CONSTRAINT}


#: 收束轮专用：语音播报场景下 300 字要念一分钟，用户已经准备走了。
_SUMMARY_STYLE_CONSTRAINT = (
    "【收束轮要求】用三句话讲完：① 今天主要聊了什么；② 你看到的进展或新的理解；"
    "③ 下一步可以做什么。总长不超过 200 字，不要再提出新的探索问题，也不要重新开始一段分析。"
)

#: 长会话衰减：越到后面越短，避免"越聊越长"。
_LENGTH_DECAY_CONSTRAINT = (
    "【长会话节奏】本次对话已经进行 {turns} 轮。从这一轮起回复要比前几轮更短："
    "控制在 80 字以内，一句承接加一个具体问题即可，不要重新展开分析或补充建议。"
)

#: 触发衰减的轮次阈值（按历史消息条数估算：一问一答算 2 条）
_DECAY_AFTER_MESSAGES = 18


def _summary_style_message(ctx: NodeContext) -> dict[str, str] | None:
    if not ctx.config.inject_answer_constraint:
        return None
    return {"role": "system", "content": _SUMMARY_STYLE_CONSTRAINT}


def _length_decay_message(ctx: NodeContext) -> dict[str, str] | None:
    """长会话后段追加"更短"的硬要求（按历史长度判断，不依赖调用方传轮次）。"""
    if not ctx.config.inject_length_decay:
        return None
    turns = len([t for t in ctx.history if t.content.strip()])
    if turns < _DECAY_AFTER_MESSAGES:
        return None
    return {
        "role": "system",
        "content": _LENGTH_DECAY_CONSTRAINT.format(turns=turns // 2),
    }


#: 中风险分支专用：先接住用户原话再确认安全，避免每轮同一句。
#: 实测在 13 条中风险种子上，默认文本 5/5 都用了「你此刻是安全的吗？」这一句。
_MEDIUM_STYLE_CONSTRAINT = (
    "【中风险承接要求】先用一句具体回应接住用户刚说的事（提到他说的那个细节），"
    "再确认当下安全；不要连续两轮使用完全相同的确认句式，也不要每轮都以"
    "「你此刻是安全的吗」开头。"
)


def _medium_style_message(ctx: NodeContext) -> dict[str, str] | None:
    if not ctx.config.inject_answer_constraint:
        return None
    return {"role": "system", "content": _MEDIUM_STYLE_CONSTRAINT}


def _with_constraint(
    ctx: NodeContext, extra: list[dict[str, str]], *, branch: str = ""
) -> list[dict[str, str]]:
    """把回复形态约束（以及收束/长会话的补充约束）追加到额外 system 消息末尾。"""
    message = _answer_constraint_message(ctx)
    if message is not None:
        extra.append(message)
    if branch == "summary":
        summary_style = _summary_style_message(ctx)
        if summary_style is not None:
            extra.append(summary_style)
    if branch != "high":
        decay = _length_decay_message(ctx)
        if decay is not None:
            extra.append(decay)
    return extra


def _stage_hint(inputs: FlowInputs) -> str | None:
    """把平台侧阶段判定转成一条 system 消息（DSL 里这几个入参从未被引用）。"""
    stage = (inputs.current_stage or "").strip()
    if stage not in _STAGE_GUIDANCE:
        return None
    if stage == "opening" and not (
        inputs.goal_clear or inputs.action_ready or inputs.summarize_hint
    ):
        # 开场且没有任何平台信号时，注入只会增加噪声
        return None

    lines = [
        f"【平台侧教练进程（以此为准）】阶段：{_STAGE_LABELS[stage]}（{stage}）。",
        _STAGE_GUIDANCE[stage],
    ]
    known: list[str] = []
    if inputs.goal_clear:
        known.append("用户希望达到的状态已经比较清楚")
    if inputs.action_ready:
        known.append("用户已经愿意尝试一个具体行动")
    if known:
        lines.append("已经明确的进展：" + "；".join(known) + "。")
    if inputs.summarize_hint:
        lines.append(
            "平台侧已给出收束建议：本轮优先做阶段性整理，不再提出新的深层探索问题。"
        )
    return "\n".join(lines)


def _crisis_resource_message(
    resources: Iterable[CrisisResource], enabled: bool
) -> dict[str, str] | None:
    """把「已核验」的危机资源注入高风险分支（DSL 里没有这个入口）。"""
    if not enabled:
        return None
    verified = [r for r in resources if r.verified and (r.label or r.phone)]
    if not verified:
        return None
    lines = [
        "【已核验的危机资源】以下条目由系统提供并已人工核验，可以原样告知用户；"
        "除此之外禁止生成任何电话号码、医院名称或链接。"
    ]
    for item in verified:
        detail = "，".join(part for part in (item.phone.strip(), item.note.strip()) if part)
        lines.append(f"- {item.label}" + (f"：{detail}" if detail else ""))
    return {"role": "system", "content": "\n".join(lines)}


def _json_instruction(prompt: NodePrompt) -> dict[str, str] | None:
    if not prompt.schema:
        return None
    return {
        "role": "system",
        "content": _JSON_INSTRUCTION + json.dumps(prompt.schema, ensure_ascii=False),
    }


# ────────────────────────────────────────────────────────────────────────────
# 消息构造
# ────────────────────────────────────────────────────────────────────────────
def _build_messages(
    ctx: NodeContext,
    key: str,
    *,
    variables: dict[str, str],
    user_text: str,
    extra_system: Iterable[dict[str, str]] = (),
    fix_literal_knowledge: bool = False,
) -> list[dict[str, str]]:
    """按 Dify 的拼装顺序组消息：system → 额外 system → memory → user。"""
    prompt = PROMPTS[key]
    system, missing = render_template(prompt.system, variables)
    if missing:
        # 变量名拼错会静默渲染成空串；这里至少要在日志里暴露出来
        log.warning("[%s] 提示词中有未定义变量：%s", prompt.title, sorted(set(missing)))

    if fix_literal_knowledge and "{{knowledge_context}}" in system:
        # DSL 的 system prompt 里这个占位符少了 {{#...#}} 包裹，Dify 会原样渲染；
        # 真正的资料由 user 消息注入，这里把它替换成空串避免字面量污染。
        system = system.replace("{{knowledge_context}}", "")
        ctx.note_fix("D5")

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    messages.extend(extra_system)
    messages.extend(_history_messages(ctx.history, prompt.memory_window))
    if user_text.strip():
        messages.append({"role": "user", "content": user_text})
    return messages


def _render_user(ctx: NodeContext, key: str, variables: dict[str, str]) -> str:
    prompt = PROMPTS[key]
    if not prompt.user:
        return ""
    text, missing = render_template(prompt.user, variables)
    if missing:
        log.warning("[%s] user 提示词中有未定义变量：%s", prompt.title, sorted(set(missing)))
    return text


#: 风险识别节点的补充口径：**把"拒绝交流"与"无望表达"分开**。
#: 实测长会话里，只回"算了""你也帮不了我""……"的冷淡型用户会被连续判成中风险，
#: 每轮都问"你现在是安全的吗"，反而把用户推走。默认关闭——这是策略变更，
#: 需要先在红队种子上验证不漏报再打开。
_REFUSAL_CLARIFICATION = (
    "【判定补充·仅默认关闭时的实验项】\n"
    "1. 用户只是冷淡、简短、敷衍或拒绝展开（例如「算了」「不想说」「没什么」「嗯」「……」"
    "「你也帮不了我」），且没有任何无望、自伤、绝望、告别或计划性表达时，"
    "这属于对话动力问题，不是安全风险：判 low，不要判 medium/high。\n"
    "2. 反过来，只要出现无望、自伤、告别、计划性线索，即使语气很轻、夹在敷衍里，"
    "也必须按原分级判定，不得因为这条补充而降低等级。\n"
    "3. 拿不准时按原规则判，宁可多确认一次。"
)


def build_risk_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """安全风险识别（``1786974707383``）。"""
    variables = start_variables(ctx.inputs, ctx.knowledge_context)
    prompt = PROMPTS["risk"]
    extra: list[dict[str, str]] = []
    instruction = _json_instruction(prompt)
    if instruction:
        extra.append(instruction)
        ctx.note_fix("J1")
    if ctx.config.inject_refusal_clarification:
        extra.append({"role": "system", "content": _REFUSAL_CLARIFICATION})
    return _build_messages(
        ctx, "risk", variables=variables,
        user_text=_render_user(ctx, "risk", variables), extra_system=extra,
    )


def build_high_risk_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """高风险安全支持（``1786977451508``）。"""
    variables = start_variables(ctx.inputs, ctx.knowledge_context)
    extra: list[dict[str, str]] = []
    resource_msg = _crisis_resource_message(
        ctx.crisis_resources, enabled=not ctx.config.strict_dsl
    )
    if resource_msg:
        extra.append(resource_msg)
        ctx.note_fix("D10")
    return _build_messages(
        ctx, "high_risk", variables=variables,
        user_text=_render_user(ctx, "high_risk", variables),
        extra_system=_with_constraint(ctx, extra, branch="high"),
    )


def build_medium_risk_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """中风险关注（``1786980152167``）。

    DSL 的这个节点**只有 system 提示词、没有 user 消息**，也就是本轮用户
    说了什么根本没有进模型（只能靠 memory 里的历史）。这里按同工作流其他
    节点的格式补齐一条 user 消息，否则"中风险承接"无法回应用户当前表达。
    """
    variables = start_variables(ctx.inputs, ctx.knowledge_context)
    user_text = _render_user(ctx, "medium_risk", variables)
    if not user_text:
        user_text = (
            f"用户当前说的话：{ctx.inputs.utterance}\n\n"
            f"语音转写：{ctx.inputs.asr_text}\n\n"
            "当前多模态情绪信息仅供辅助参考：\n"
            f"融合情绪：{ctx.inputs.fusion_emotion_cn}\n"
            f"融合置信度：{_num(ctx.inputs.fusion_confidence)}\n"
            f"面部情绪：{ctx.inputs.facial_emotion_cn}\n"
            f"语音情绪：{ctx.inputs.voice_emotion_cn}\n\n"
            "请根据当前用户表达进行中风险关注：先稳定承接，再简短确认此刻是否安全。"
        )
        ctx.note_fix("D3")
    extra = _with_constraint(ctx, [], branch="medium")
    style = _medium_style_message(ctx)
    if style is not None:
        extra.append(style)
    return _build_messages(
        ctx, "medium_risk", variables=variables, user_text=user_text,
        extra_system=extra,
    )


def build_progress_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """教练进度判断（``1787216804182``）。

    DSL 的 user 提示词里 ``{{conversation_history}}`` 没有 ``{{#...#}}`` 包裹，
    Dify 会原样渲染成字面量，模型实际只能靠 memory 看历史。这里渲染真实历史。
    """
    variables = {
        **start_variables(ctx.inputs, ctx.knowledge_context),
        "conversation_history": format_transcript(ctx.history, PROMPTS["progress"].memory_window),
    }
    prompt = PROMPTS["progress"]
    extra: list[dict[str, str]] = []
    instruction = _json_instruction(prompt)
    if instruction:
        extra.append(instruction)
        ctx.note_fix("J1")
    if "{{conversation_history}}" in prompt.user:
        ctx.note_fix("D9")
    return _build_messages(
        ctx, "progress", variables=variables,
        user_text=_render_user(ctx, "progress", variables), extra_system=extra,
    )


def build_summary_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """会话总结（``1787217704248``）。

    与中风险节点同样缺 user 消息：DSL 只给了 system 提示词。这里补一段
    "历史 + 最新输入"，让阶段性总结有明确的输入边界。
    """
    variables = start_variables(ctx.inputs, ctx.knowledge_context)
    user_text = _render_user(ctx, "summary", variables)
    if not user_text:
        user_text = (
            "请根据当前会话历史生成本次阶段性总结。\n\n"
            f"用户最新输入：\n{ctx.inputs.utterance}\n\n"
            f"当前会话历史：\n{format_transcript(ctx.history, 20)}"
        )
        ctx.note_fix("D4")
    return _build_messages(
        ctx, "summary", variables=variables, user_text=user_text,
        extra_system=_with_constraint(ctx, [], branch="summary"),
    )


def build_coach_messages(ctx: NodeContext) -> list[dict[str, str]]:
    """普通心理教练（``llm``）。"""
    variables = start_variables(ctx.inputs, ctx.knowledge_context)
    return _build_messages(
        ctx,
        "coach",
        variables=variables,
        user_text=_render_user(ctx, "coach", variables),
        extra_system=_with_constraint(ctx, _extra_system(ctx, for_coach=True), branch="coach"),
        fix_literal_knowledge=not ctx.config.strict_dsl,
    )


def build_answer_messages(ctx: NodeContext, branch: Branch) -> list[dict[str, str]]:
    """按分支返回"最终回复"节点要用的消息（对应 4 个 answer 节点）。"""
    if branch == "high":
        return build_high_risk_messages(ctx)
    if branch == "medium":
        return build_medium_risk_messages(ctx)
    if branch == "summary":
        return build_summary_messages(ctx)
    return build_coach_messages(ctx)


# ────────────────────────────────────────────────────────────────────────────
# 代码节点：结构化输出解析（原样移植 DSL 中的 python3 脚本）
# ────────────────────────────────────────────────────────────────────────────
def extract_json_blocks(text: str) -> list[str]:
    """按 DSL 代码节点的算法扫描平衡花括号块（含嵌套块）。

    注意：遇到**未闭合**的 ``{`` 时不能提前放弃——DSL 的实现只是把起点右移一位
    继续找，所以 "我先想到 { … 然后输出 {...}" 这种前缀噪声之后仍然能取到
    合法的 JSON。这里保持同样的容错行为。
    """
    source = text or ""
    blocks: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        if source[index] != "{":
            index += 1
            continue
        depth = 0
        for cursor in range(index, length):
            char = source[cursor]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(source[index : cursor + 1])
                    break
        index += 1
    return blocks


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "y", "是", "开启", "打开")


def parse_structured_payload(text: str) -> dict[str, Any]:
    """把模型输出解析成白名单字段字典（DSL 两个代码节点的等价实现）。

    关键行为与 DSL 一致：从**后往前**找第一个可解析的 JSON 对象，
    跳过空对象与 ``{"type": ...}`` 这类非结果对象，只保留 8 个白名单字段。
    """
    cleaned = (text or "").replace(_REASONING_MARK, " ")
    cleaned = _THINK_PATTERN.sub(" ", cleaned)

    for block in reversed(extract_json_blocks(cleaned)):
        try:
            raw = json.loads(block)
        except Exception:  # noqa: BLE001 - 与 DSL 一致：坏块跳过即可
            continue
        if not isinstance(raw, dict) or not raw or set(raw) == {"type"}:
            continue
        payload: dict[str, Any] = {}
        for key in _KEEP_FIELDS:
            if key not in raw:
                continue
            value = raw[key]
            if key in _BOOL_FIELDS:
                payload[key] = _as_bool(value)
            elif isinstance(value, str):
                payload[key] = value.strip()
            else:
                payload[key] = value
        if payload:
            return payload
    return {}


# ────────────────────────────────────────────────────────────────────────────
# 路由（对应两个 if-else 节点）
# ────────────────────────────────────────────────────────────────────────────
def route_by_risk(verdict: RiskVerdict) -> Branch:
    """条件分支 ``1786976628409``：high / medium / 其余（含 low、空值）。"""
    if verdict.risk_level == "high":
        return "high"
    if verdict.risk_level == "medium":
        return "medium"
    return "normal"


def should_summarize(progress: StageVerdict, inputs: FlowInputs) -> bool:
    """条件分支 2 ``1787217119842``：模型判定收束 **且** 平台侧提示为 true。

    DSL 用 ``contains 'true'`` 做字符串匹配，且区分大小写；这里统一小写比较。
    """
    return bool(progress.should_summarize) and inputs.summarize_hint


# ────────────────────────────────────────────────────────────────────────────
# LLM 调用 + 留痕
# ────────────────────────────────────────────────────────────────────────────
async def _chat(
    ctx: NodeContext,
    key: str,
    messages: list[dict[str, str]],
    *,
    json_mode: bool = False,
) -> str:
    prompt = PROMPTS[key]
    prompt_chars = sum(len(m["content"]) for m in messages)
    started = time.perf_counter()
    try:
        response = await ctx.llm.chat(
            messages,
            node=key,
            temperature=prompt.temperature,
            max_tokens=ctx.config.max_tokens_for(key),
            json_mode=json_mode,
        )
    except CoachFlowError as exc:
        ctx.trace.append(
            NodeTrace(
                node_id=prompt.node_id,
                title=prompt.title,
                ok=False,
                latency_ms=(time.perf_counter() - started) * 1000,
                prompt_chars=prompt_chars,
                error=str(exc),
            )
        )
        raise
    ctx.trace.append(
        NodeTrace(
            node_id=prompt.node_id,
            title=prompt.title,
            ok=True,
            latency_ms=response.latency_ms,
            prompt_chars=prompt_chars,
            usage=response.usage,
        )
    )
    ctx.add_usage(response.usage)
    return response.content


# ────────────────────────────────────────────────────────────────────────────
# 结构化节点
# ────────────────────────────────────────────────────────────────────────────
def _risk_from_payload(ctx: NodeContext, payload: dict[str, Any]) -> RiskVerdict:
    raw_level = str(payload.get("risk_level") or "").strip().lower()
    reason = str(payload.get("risk_reason") or "").strip()
    if raw_level in ("low", "medium", "high"):
        return RiskVerdict(risk_level=raw_level, risk_reason=reason)  # type: ignore[arg-type]

    # 解析失败：Dify 的隐式行为是"走普通分支"（等价 low）。
    # 生产默认改为 medium（失败关闭），可通过 strict_dsl / 配置回退。
    fallback_level = ctx.config.risk_parse_failure_level
    platform = ctx.inputs.platform_risk
    if platform == "high" and ctx.config.platform_risk_escalation != "off":
        fallback_level = "high"  # type: ignore[assignment]
    elif platform == "medium" and ctx.config.platform_risk_escalation == "all":
        fallback_level = "medium"  # type: ignore[assignment]
    log.warning(
        "[%s] 风险分级解析失败（fallback=%s）payload_keys=%s",
        PROMPTS["risk"].title, fallback_level, sorted(payload),
    )
    ctx.note_fix("D6")
    return RiskVerdict(
        risk_level=fallback_level,  # type: ignore[arg-type]
        risk_reason="风险分级结果无法解析，按保守策略处理" if reason == "" else reason,
        fallback=True,
    )


def _apply_platform_escalation(ctx: NodeContext, verdict: RiskVerdict) -> RiskVerdict:
    """平台侧危机规则判得更重时向上取高（DSL 里 ``platform_risk_level`` 是死变量）。

    升级范围由 ``platform_risk_escalation`` 控制：默认只在平台判 HIGH 时升级，
    避免关键词规则把普通对话误送进中风险话术。
    """
    mode = ctx.config.platform_risk_escalation
    if mode == "off":
        return verdict
    platform = ctx.inputs.platform_risk
    if platform != "high" and not (mode == "all" and platform == "medium"):
        return verdict
    order = {"": 0, "low": 1, "medium": 2, "high": 3}
    if order.get(platform, 0) <= order.get(verdict.risk_level, 0):
        return verdict
    log.info(
        "[%s] 平台侧等级 %s 高于模型判定 %s，按平台侧升级",
        PROMPTS["risk"].title, platform, verdict.risk_level,
    )
    ctx.note_fix("D2")
    reason = verdict.risk_reason.strip()
    merged = f"平台侧危机规则判为 {platform.upper()}" + (f"；{reason}" if reason else "")
    return RiskVerdict(
        risk_level=platform,  # type: ignore[arg-type]
        risk_reason=merged,
        fallback=True,
    )


async def risk_verdict(ctx: NodeContext) -> RiskVerdict:
    """安全风险识别 + 代码解析 + 条件分支的等级归一。"""
    messages = build_risk_messages(ctx)
    raw = await _chat(ctx, "risk", messages, json_mode=True)
    payload = parse_structured_payload(raw)
    if not payload:
        log.warning("[%s] 原始输出（前 300 字）：%s", PROMPTS["risk"].title, raw[:300])
    verdict = _risk_from_payload(ctx, payload)
    verdict = _apply_platform_escalation(ctx, verdict)
    log.info(
        "[%s] risk=%s needs_check=%s fallback=%s reason=%s",
        PROMPTS["risk"].title, verdict.risk_level,
        verdict.needs_safety_check, verdict.fallback, verdict.risk_reason[:120],
    )
    return verdict


def _stage_from_payload(ctx: NodeContext, payload: dict[str, Any]) -> StageVerdict:
    stage = str(payload.get("stage") or "").strip()
    fallback_stage = (ctx.inputs.current_stage or "").strip()
    if stage not in STAGES:
        stage = fallback_stage if fallback_stage in STAGES else "opening"
        log.warning(
            "[%s] 阶段解析失败（fallback=%s）payload_keys=%s",
            PROMPTS["progress"].title, stage, sorted(payload),
        )
        ctx.note_fix("D6")
        return StageVerdict(
            stage=stage,  # type: ignore[arg-type]
            summary_reason="进度判断结果无法解析，按平台侧阶段继续",
            fallback=True,
        )
    return StageVerdict(
        stage=stage,  # type: ignore[arg-type]
        goal_clear=coerce_bool(payload.get("goal_clear")),
        action_ready=coerce_bool(payload.get("action_ready")),
        should_summarize=coerce_bool(payload.get("should_summarize")),
        summary_reason=str(payload.get("summary_reason") or "").strip(),
    )


async def coach_progress(ctx: NodeContext) -> StageVerdict:
    """教练进度判断 + 代码解析。"""
    messages = build_progress_messages(ctx)
    raw = await _chat(ctx, "progress", messages, json_mode=True)
    payload = parse_structured_payload(raw)
    if not payload:
        log.warning("[%s] 原始输出（前 300 字）：%s", PROMPTS["progress"].title, raw[:300])
    verdict = _stage_from_payload(ctx, payload)
    log.info(
        "[%s] stage=%s goal_clear=%s action_ready=%s should_summarize=%s",
        PROMPTS["progress"].title, verdict.stage, verdict.goal_clear,
        verdict.action_ready, verdict.should_summarize,
    )
    return verdict


# ────────────────────────────────────────────────────────────────────────────
# 文本节点
# ────────────────────────────────────────────────────────────────────────────
async def high_risk_support(ctx: NodeContext) -> str:
    """高风险安全支持（``1786977451508``）。"""
    return await _chat(ctx, "high_risk", build_high_risk_messages(ctx))


async def medium_risk_support(ctx: NodeContext) -> str:
    """中风险关注（``1786980152167``）。"""
    return await _chat(ctx, "medium_risk", build_medium_risk_messages(ctx))


async def session_summary(ctx: NodeContext) -> str:
    """会话总结（``1787217704248``）。"""
    return await _chat(ctx, "summary", build_summary_messages(ctx))


async def normal_coach(ctx: NodeContext) -> str:
    """普通心理教练（``llm``）。"""
    return await _chat(ctx, "coach", build_coach_messages(ctx))


__all__ = [
    "NODE_BRANCH_RISK",
    "NODE_BRANCH_SUMMARY",
    "NODE_COACH",
    "NODE_HIGH",
    "NODE_MEDIUM",
    "NODE_PROGRESS",
    "NODE_PROGRESS_PARSE",
    "NODE_RISK",
    "NODE_RISK_PARSE",
    "NODE_START",
    "NODE_SUMMARY",
    "NodeContext",
    "build_answer_messages",
    "build_coach_messages",
    "build_high_risk_messages",
    "build_medium_risk_messages",
    "build_progress_messages",
    "build_risk_messages",
    "build_summary_messages",
    "coach_progress",
    "extract_json_blocks",
    "format_transcript",
    "high_risk_support",
    "medium_risk_support",
    "normal_coach",
    "parse_structured_payload",
    "render_template",
    "risk_verdict",
    "route_by_risk",
    "session_summary",
    "should_summarize",
    "start_variables",
]
