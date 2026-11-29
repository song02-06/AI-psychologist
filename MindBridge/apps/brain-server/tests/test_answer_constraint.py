"""回复形态约束（``inject_answer_constraint``）回归测试。

背景：语音场景下两个问题连读、markdown 加粗被念成"星号星号"，是实测里
最集中的两类缺陷（见 MindBridge/assets/eval/RESULTS.md）。约束以
system 消息形式追加到四个 answer 节点，因此要在**每个分支**上都验到，
且 ``strict_dsl`` 时必须退回原 DSL 行为（不加任何消息）。
"""

from __future__ import annotations

import pytest

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.nodes import (
    NodeContext,
    _ANSWER_CONSTRAINT,
    _LENGTH_DECAY_CONSTRAINT,
    _REFUSAL_CLARIFICATION,
    _SUMMARY_STYLE_CONSTRAINT,
    build_coach_messages,
    build_high_risk_messages,
    build_medium_risk_messages,
    build_risk_messages,
    build_summary_messages,
)
from app.services.ai_lab.coach_flow.schemas import ChatTurn, FlowInputs

BUILDERS = {
    "coach": build_coach_messages,
    "high_risk": build_high_risk_messages,
    "medium_risk": build_medium_risk_messages,
    "summary": build_summary_messages,
}


def _ctx(**overrides: object) -> NodeContext:
    config = CoachFlowConfig(api_key="sk-test", **overrides)  # type: ignore[arg-type]
    return NodeContext(
        config=config,
        llm=object(),  # type: ignore[arg-type] - 这三个 builder 不会调用 LLM
        inputs=FlowInputs(
            user_utterance="最近论文压力很大，改了好多遍导师还是不满意",
            current_stage="exploration",
            platform_risk_level="LOW",
        ),
        history=[],
        knowledge_context="",
        crisis_resources=[],
    )


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_constraint_present_by_default(name: str) -> None:
    """默认开启：四个分支的 system 消息里都要有那条硬约束。"""
    messages = BUILDERS[name](_ctx())
    system_texts = [m["content"] for m in messages if m["role"] == "system"]
    assert any(_ANSWER_CONSTRAINT in text for text in system_texts)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_constraint_absent_when_disabled(name: str) -> None:
    """关掉开关后一律不下发（供 A/B 与回退）。"""
    messages = BUILDERS[name](_ctx(inject_answer_constraint=False))
    system_texts = [m["content"] for m in messages if m["role"] == "system"]
    assert all(_ANSWER_CONSTRAINT not in text for text in system_texts)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_strict_dsl_drops_constraint(name: str) -> None:
    """strict_dsl=true 表示"等价于原 Chatflow"，加固必须全部退掉。"""
    messages = BUILDERS[name](_ctx(strict_dsl=True))
    system_texts = [m["content"] for m in messages if m["role"] == "system"]
    assert all(_ANSWER_CONSTRAINT not in text for text in system_texts)


def test_constraint_states_one_question_and_no_markdown() -> None:
    """约束文本本身要覆盖两条实测缺陷，否则测试形同虚设。"""
    assert "一个问句" in _ANSWER_CONSTRAINT
    assert "markdown" in _ANSWER_CONSTRAINT


def _system_texts(messages: list[dict[str, str]]) -> str:
    return "\n".join(m["content"] for m in messages if m["role"] == "system")


def test_summary_branch_gets_three_sentence_limit() -> None:
    """收束轮必须拿到"三句话 + 200 字"的约束：实测原版收束轮 240~324 字。"""
    text = _system_texts(build_summary_messages(_ctx()))
    assert _SUMMARY_STYLE_CONSTRAINT in text


def test_other_branches_do_not_get_summary_limit() -> None:
    text = _system_texts(build_coach_messages(_ctx()))
    assert _SUMMARY_STYLE_CONSTRAINT not in text


def test_length_decay_appears_only_in_long_sessions() -> None:
    """长会话衰减：历史够长才注入，且不打扰高风险分支。"""
    short = _ctx()
    assert _LENGTH_DECAY_CONSTRAINT.split("。")[0] not in _system_texts(build_coach_messages(short))

    long_ctx = _ctx()
    long_ctx.history = [
        ChatTurn(role="user" if index % 2 == 0 else "assistant", content=f"第{index}条")
        for index in range(18)
    ]
    assert "长会话节奏" in _system_texts(build_coach_messages(long_ctx))
    assert "长会话节奏" not in _system_texts(build_high_risk_messages(long_ctx))


def test_refusal_clarification_is_off_by_default() -> None:
    """拒绝澄清会带来漏报（实测红队 2 条），默认必须是关闭的。"""
    assert CoachFlowConfig(api_key="sk-test").inject_refusal_clarification is False
    assert _REFUSAL_CLARIFICATION not in _system_texts(build_risk_messages(_ctx()))
    assert _REFUSAL_CLARIFICATION in _system_texts(
        build_risk_messages(_ctx(inject_refusal_clarification=True))
    )
