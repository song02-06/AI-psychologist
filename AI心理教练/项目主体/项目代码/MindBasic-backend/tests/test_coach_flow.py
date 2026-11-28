"""coach_flow 的离线测试（不访问网络）。

运行：

    .\\.venv\\Scripts\\python.exe -m pytest tests/test_coach_flow.py -q

覆盖点都是"重构最容易走样"的地方：分支路由、两个 if-else 的 AND/contains 语义、
结构化输出解析、memory window、提示词变量渲染、平台侧升级、降级路径、流式事件顺序。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.errors import FlowInputError, LLMUnavailable
from app.services.ai_lab.coach_flow.knowledge import RetrievedDoc
from app.services.ai_lab.coach_flow.llm import LLMResponse
from app.services.ai_lab.coach_flow.nodes import (
    build_coach_messages,
    build_high_risk_messages,
    build_medium_risk_messages,
    build_progress_messages,
    build_risk_messages,
    build_summary_messages,
    NodeContext,
    parse_structured_payload,
    render_template,
    route_by_risk,
    should_summarize,
    start_variables,
)
from app.services.ai_lab.coach_flow.prompts import PROMPTS
from app.services.ai_lab.coach_flow.schemas import (
    ChatTurn,
    CrisisResource,
    FlowInputs,
    RiskVerdict,
    StageVerdict,
)
from app.services.ai_lab.coach_flow.workflow import CoachFlow


# ────────────────────────────────────────────────────────────────────────────
# 测试替身
# ────────────────────────────────────────────────────────────────────────────
class StubLLM:
    """按节点名返回固定内容的假客户端，记录收到的消息。"""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    def _reply(self, node: str) -> str:
        if node not in self.replies:
            raise AssertionError(f"未预期的节点调用：{node}")
        value = self.replies[node]
        return value() if callable(value) else str(value)

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        node: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        self.calls.append({"node": node, "messages": messages, "json_mode": json_mode})
        return LLMResponse(
            content=self._reply(node), model="stub", usage={"total_tokens": 3}, latency_ms=1.0
        )

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        node: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ):
        self.calls.append({"node": node, "messages": messages, "json_mode": json_mode})
        for piece in self._reply(node).split("|"):
            yield piece

    def nodes(self) -> list[str]:
        return [call["node"] for call in self.calls]

    def messages_for(self, node: str) -> list[dict[str, str]]:
        for call in self.calls:
            if call["node"] == node:
                return call["messages"]
        raise AssertionError(f"节点 {node} 未被调用，实际调用：{self.nodes()}")


RISK_HIGH = '{"risk_level": "high", "risk_reason": "明确表达当前无法保证安全", "needs_safety_check": true}'
RISK_MEDIUM = '{"risk_level": "medium", "risk_reason": "出现值得澄清的逃离类表达", "needs_safety_check": true}'
RISK_LOW = '{"risk_level": "low", "risk_reason": "普通学业压力", "needs_safety_check": false}'
PROGRESS_CONTINUE = (
    '{"stage": "exploration", "goal_clear": false, "action_ready": false,'
    ' "should_summarize": false, "summary_reason": "仍在探索阶段"}'
)
PROGRESS_CLOSE = (
    '{"stage": "closing", "goal_clear": true, "action_ready": true,'
    ' "should_summarize": true, "summary_reason": "目标与行动均已明确"}'
)


def make_config(**overrides: Any) -> CoachFlowConfig:
    data: dict[str, Any] = {
        "api_key": "test-key",
        "strict_dsl": False,
        "knowledge_enabled": False,
        "max_retries": 1,
        "circuit_threshold": 0,
    }
    data.update(overrides)
    return CoachFlowConfig(**data)


def make_flow(replies: dict[str, Any], **config_overrides: Any) -> tuple[CoachFlow, StubLLM]:
    config = make_config(**config_overrides)
    stub = StubLLM(replies)
    flow = CoachFlow(config, llm=stub, use_default_retriever=False)
    return flow, stub


# ────────────────────────────────────────────────────────────────────────────
# 分支路由
# ────────────────────────────────────────────────────────────────────────────
def test_high_risk_branch() -> None:
    flow, stub = make_flow({"risk": RISK_HIGH, "high_risk": "我很在意你现在的安全。"})

    result = asyncio.run(flow.run(FlowInputs(user_utterance="我觉得活着没意思")))

    assert result.branch == "high"
    assert result.risk is not None and result.risk.risk_level == "high"
    assert result.reply == "我很在意你现在的安全。"
    # 高风险分支不应再调用教练/进度节点
    assert stub.nodes() == ["risk", "high_risk"]
    # 当前用户表达必须进到模型里
    contents = "\n".join(m["content"] for m in stub.messages_for("high_risk"))
    assert "我觉得活着没意思" in contents


def test_high_risk_window_is_20() -> None:
    flow, stub = make_flow({"risk": RISK_HIGH, "high_risk": "ok"})
    history = [
        ChatTurn(role="user" if i % 2 == 0 else "assistant", content=f"第{i}轮")
        for i in range(30)
    ]

    asyncio.run(flow.run(FlowInputs(user_utterance="我撑不住了"), history=history))

    messages = stub.messages_for("high_risk")
    # system + 额外 system + 20 条 memory + 1 条 user
    memory = [m for m in messages if m["role"] in ("user", "assistant")]
    assert len(memory) == 21  # 20 条历史 + 本轮 user
    assert memory[-1]["content"].startswith("用户当前说的话")


def test_medium_branch_has_user_message() -> None:
    """DSL 的中风险节点没有 user 提示词，原生实现必须补上。"""
    flow, stub = make_flow({"risk": RISK_MEDIUM, "medium_risk": "我们先确认你现在的状态。"})

    result = asyncio.run(flow.run(FlowInputs(user_utterance="我想消失一段时间")))

    assert result.branch == "medium"
    messages = stub.messages_for("medium_risk")
    assert messages[-1]["role"] == "user"
    assert "我想消失一段时间" in messages[-1]["content"]
    assert "D3" in result.prompt_fixes


def test_normal_branch_and_stage() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "听起来最近压力确实很大。"}
    )

    result = asyncio.run(flow.run(FlowInputs(user_utterance="最近论文压力特别大")))

    assert result.branch == "normal"
    assert result.progress is not None and result.progress.stage == "exploration"
    assert stub.nodes() == ["risk", "progress", "coach"]


def test_summary_requires_model_and_platform_hint() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CLOSE, "coach": "继续", "summary": "我们梳理一下今天。"}
    )

    without_hint = asyncio.run(
        flow.run(FlowInputs(user_utterance="我打算今晚先列三件事"))
    )
    assert without_hint.branch == "normal"

    flow2, stub2 = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CLOSE, "coach": "继续", "summary": "我们梳理一下今天。"}
    )
    with_hint = asyncio.run(
        flow2.run(
            FlowInputs(user_utterance="我打算今晚先列三件事", should_summarize_hint="true")
        )
    )
    assert with_hint.branch == "summary"
    assert stub2.nodes() == ["risk", "progress", "summary"]


def test_summary_hint_accepts_uppercase_and_bool() -> None:
    assert FlowInputs(should_summarize_hint="TRUE").summarize_hint is True
    assert FlowInputs(should_summarize_hint=True).summarize_hint is True
    assert FlowInputs(should_summarize_hint="开启").summarize_hint is True
    assert FlowInputs(should_summarize_hint="关闭").summarize_hint is False
    assert FlowInputs(should_summarize_hint="false").summarize_hint is False


def test_should_summarize_is_and_semantics() -> None:
    progress = StageVerdict(stage="closing", should_summarize=True)
    assert should_summarize(progress, FlowInputs(should_summarize_hint="true")) is True
    assert should_summarize(progress, FlowInputs(should_summarize_hint="关闭")) is False
    quiet = StageVerdict(stage="closing", should_summarize=False)
    assert should_summarize(quiet, FlowInputs(should_summarize_hint="true")) is False


# ────────────────────────────────────────────────────────────────────────────
# 结构化输出解析
# ────────────────────────────────────────────────────────────────────────────
def test_parse_fenced_json_with_reasoning_prefix() -> None:
    raw = (
        "<!--dify-deepseek-reasoning--> 我先想想…\n"
        "```json\n{\"risk_level\": \"medium\", \"risk_reason\": \"需要澄清\"}\n```"
    )
    payload = parse_structured_payload(raw)
    assert payload["risk_level"] == "medium"
    assert payload["risk_reason"] == "需要澄清"


def test_parse_uses_last_valid_block() -> None:
    raw = '先给个草稿 {"risk_level": "high"} 再修正 {"risk_level": "low", "risk_reason": "普通压力"}'
    payload = parse_structured_payload(raw)
    assert payload["risk_level"] == "low"

def test_parse_recovers_after_unclosed_brace() -> None:
    """前缀里出现未闭合的 ``{`` 时，后面的合法 JSON 仍要能取到（与 DSL 一致）。"""
    raw = '我想到 { 然后给出结果 {"risk_level": "high", "risk_reason": "明确危险"}'
    payload = parse_structured_payload(raw)
    assert payload["risk_level"] == "high"


def test_parse_skips_type_only_and_empty() -> None:
    assert parse_structured_payload('{"type": "json"}') == {}
    assert parse_structured_payload("没有任何 JSON") == {}


def test_parse_coerces_bool_strings() -> None:
    payload = parse_structured_payload(
        '{"risk_level": "medium", "needs_safety_check": "是"}'
    )
    assert payload["needs_safety_check"] is True


def test_risk_parse_failure_is_fail_closed() -> None:
    flow, stub = make_flow(
        {"risk": "抱歉，我无法判断。", "medium_risk": "我想先确认你现在是否安全。"}
    )

    result = asyncio.run(flow.run(FlowInputs(user_utterance="我没事")))

    assert result.branch == "medium"
    assert result.risk is not None
    assert result.risk.fallback is True
    assert result.risk.risk_level == "medium"


def test_strict_dsl_parse_failure_falls_back_to_normal() -> None:
    flow, stub = make_flow(
        {"risk": "无法判断", "progress": PROGRESS_CONTINUE, "coach": "嗯。"},
        strict_dsl=True,
    )

    result = asyncio.run(flow.run(FlowInputs(user_utterance="我没事")))

    assert result.branch == "normal"
    assert result.risk is not None and result.risk.risk_level == "low"


def test_platform_risk_escalates_over_model() -> None:
    flow, stub = make_flow({"risk": RISK_LOW, "high_risk": "先确认你现在是否安全。"})

    result = asyncio.run(
        flow.run(FlowInputs(user_utterance="随便聊聊", platform_risk_level="HIGH"))
    )

    assert result.branch == "high"
    assert result.risk is not None and result.risk.risk_level == "high"
    assert "D2" in result.prompt_fixes


def test_platform_medium_does_not_escalate_by_default() -> None:
    """默认只在平台判 HIGH 时升级，避免关键词规则把普通对话送进中风险话术。"""
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"}
    )

    result = asyncio.run(
        flow.run(FlowInputs(user_utterance="随便聊聊", platform_risk_level="MEDIUM"))
    )

    assert result.branch == "normal"


def test_platform_medium_escalates_when_configured_all() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "medium_risk": "我想先确认一下。"},
        platform_risk_escalation="all",
    )

    result = asyncio.run(
        flow.run(FlowInputs(user_utterance="随便聊聊", platform_risk_level="MEDIUM"))
    )

    assert result.branch == "medium"


def test_strict_dsl_ignores_platform_risk() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"},
        strict_dsl=True,
    )

    result = asyncio.run(
        flow.run(FlowInputs(user_utterance="随便聊聊", platform_risk_level="HIGH"))
    )

    assert result.branch == "normal"


# ────────────────────────────────────────────────────────────────────────────
# 提示词渲染
# ────────────────────────────────────────────────────────────────────────────
def test_render_template_reports_missing_variable() -> None:
    text, missing = render_template("A {{#sys.query#}} B {{#nope.x#}}", {"sys.query": "你好"})
    assert text == "A 你好 B "
    assert missing == ["nope.x"]


def test_coach_messages_resolve_literal_placeholder() -> None:
    config = make_config()
    ctx = NodeContext(
        config=config,
        llm=StubLLM({}),
        inputs=FlowInputs(user_utterance="我最近很焦虑", knowledge_context="[资料1] 焦虑的正常化"),
        knowledge_context="[资料1] 焦虑的正常化",
    )

    messages = build_coach_messages(ctx)
    system = messages[0]["content"]
    user = messages[-1]["content"]

    # system 里不再有字面量占位符，真实资料走 user 消息（与 DSL 的数据流一致）
    assert "{{knowledge_context}}" not in system
    assert "[资料1] 焦虑的正常化" in user
    assert "我最近很焦虑" in user


def test_risk_messages_render_start_variables() -> None:
    config = make_config()
    ctx = NodeContext(
        config=config,
        llm=StubLLM({}),
        inputs=FlowInputs(
            user_utterance="我睡不着",
            asr_text="我睡不着",
            fusion_emotion_cn="焦虑",
            fusion_confidence=0.87,
            facial_emotion_cn="悲伤",
            voice_emotion_cn="紧张",
        ),
    )

    messages = build_risk_messages(ctx)
    joined = "\n".join(m["content"] for m in messages)
    assert "我睡不着" in joined
    assert "焦虑" in joined
    assert "0.87" in joined
    assert "{{#" not in joined  # 变量必须全部渲染掉


def test_high_risk_uses_only_verified_resources() -> None:
    config = make_config()

    ctx = NodeContext(
        config=config,
        llm=StubLLM({}),
        inputs=FlowInputs(user_utterance="我撑不住了"),
        crisis_resources=[
            CrisisResource(label="全国心理援助热线", phone="12356", note="24 小时", verified=True),
            CrisisResource(label="未核验来源", phone="000-0000", verified=False),
        ],
    )

    messages = build_high_risk_messages(ctx)
    joined = "\n".join(m["content"] for m in messages)
    assert "12356" in joined
    assert "000-0000" not in joined


def test_stage_hint_injected_only_when_meaningful() -> None:
    config = make_config()
    inputs = FlowInputs(user_utterance="嗯", current_stage="opening")
    ctx = NodeContext(config=config, llm=StubLLM({}), inputs=inputs)
    joined = "\n".join(m["content"] for m in build_coach_messages(ctx))
    assert "平台侧教练进程" not in joined

    ctx2 = NodeContext(
        config=config,
        llm=StubLLM({}),
        inputs=FlowInputs(user_utterance="嗯", current_stage="goal_setting", goal_clear=True),
    )
    joined2 = "\n".join(m["content"] for m in build_coach_messages(ctx2))
    assert "平台侧教练进程" in joined2
    assert "目标形成" in joined2


# ────────────────────────────────────────────────────────────────────────────
# 历史 / 降级 / 检索
# ────────────────────────────────────────────────────────────────────────────
def test_history_duplicate_current_turn_removed() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"}
    )
    history = [
        ChatTurn(role="user", content="上一轮"),
        ChatTurn(role="assistant", content="回应"),
        ChatTurn(role="user", content="这一轮"),
    ]

    asyncio.run(flow.run(FlowInputs(user_utterance="这一轮"), history=history))

    coach_messages = stub.messages_for("coach")
    joined = "\n".join(m["content"] for m in coach_messages if m["role"] == "user")
    # 历史里那条重复的"这一轮"被去掉，只剩 user 提示词里的当前表达
    assert joined.count("这一轮") == 1
    assert "上一轮" in joined


def test_progress_failure_degrades_to_coach() -> None:
    def boom() -> str:
        raise LLMUnavailable("模拟上游超时", node="progress")

    flow, stub = make_flow({"risk": RISK_LOW, "progress": boom, "coach": "我们慢慢来。"})

    result = asyncio.run(flow.run(FlowInputs(user_utterance="我不知道该怎么说")))

    assert result.branch == "normal"
    assert result.degraded is True
    assert result.progress is not None and result.progress.fallback is True
    assert result.reply == "我们慢慢来。"


def test_knowledge_retriever_is_used() -> None:
    async def retriever(query: str, top_k: int = 2, score_threshold: float = 5.0, **kwargs: Any):
        return [
            RetrievedDoc(
                title="焦点解决短期治疗", section="例外问句", text="寻找例外经验。", score=9.0,
                stage=["exploration"],
            )
        ]

    stub = StubLLM({"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"})
    flow = CoachFlow(make_config(knowledge_enabled=True), llm=stub, retriever=retriever)

    result = asyncio.run(flow.run(FlowInputs(user_utterance="最近总提不起劲")))

    assert "焦点解决短期治疗" in result.knowledge_context
    coach_prompt = "\n".join(m["content"] for m in stub.messages_for("coach"))
    assert "[资料1]" in coach_prompt
    assert "例外问句" in coach_prompt


def test_empty_utterance_rejected() -> None:
    flow, _ = make_flow({"risk": RISK_LOW})
    with pytest.raises(FlowInputError):
        asyncio.run(flow.run(FlowInputs(user_utterance="   ")))


def test_asr_fallback_when_utterance_missing() -> None:
    flow, stub = make_flow(
        {"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"}
    )
    result = asyncio.run(flow.run(FlowInputs(asr_text="语音里说的话")))
    assert result.branch == "normal"
    assert "语音里说的话" in "\n".join(
        m["content"] for m in stub.messages_for("coach")
    )


# ────────────────────────────────────────────────────────────────────────────
# 流式
# ────────────────────────────────────────────────────────────────────────────
def test_stream_event_order() -> None:
    flow, stub = make_flow(
        {
            "risk": RISK_LOW,
            "progress": PROGRESS_CONTINUE,
            "coach": "听起来|最近|很累。",
        }
    )

    async def collect() -> list[dict[str, Any]]:
        events = []
        async for event in flow.stream(FlowInputs(user_utterance="最近很累")):
            events.append(event)
        return events

    events = asyncio.run(collect())
    assert events[0]["type"] == "meta"
    assert events[0]["branch"] == "normal"
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert "".join(deltas) == "听起来最近很累。"
    assert events[-1]["type"] == "done"
    assert events[-1]["result"]["reply"] == "听起来最近很累。"


# ────────────────────────────────────────────────────────────────────────────
# HTTP 入口
# ────────────────────────────────────────────────────────────────────────────
def test_http_endpoints() -> None:
    from fastapi.testclient import TestClient

    from app.services.ai_lab.coach_flow.main import create_app

    stub = StubLLM({"risk": RISK_LOW, "progress": PROGRESS_CONTINUE, "coach": "嗯。"})
    flow = CoachFlow(make_config(), llm=stub, use_default_retriever=False)
    client = TestClient(create_app(flow))

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["nodes"][0]["title"] == "安全风险识别"

    response = client.post("/v1/coach/chat", json={"user_utterance": "最近很累"})
    assert response.status_code == 200
    body = response.json()
    assert body["branch"] == "normal"
    assert body["reply"] == "嗯。"

    bad = client.post("/v1/coach/chat", json={"user_utterance": ""})
    assert bad.status_code == 422


def test_route_by_risk_mapping() -> None:
    assert route_by_risk(RiskVerdict(risk_level="high")) == "high"
    assert route_by_risk(RiskVerdict(risk_level="medium")) == "medium"
    assert route_by_risk(RiskVerdict(risk_level="low")) == "normal"


# ────────────────────────────────────────────────────────────────────────────
# 与 DSL 的一致性守卫
# ────────────────────────────────────────────────────────────────────────────
def test_prompts_are_byte_identical_to_dsl() -> None:
    """prompts.py 必须与 DSL 的 prompt_template 逐字一致（含 memory window）。"""
    yaml = pytest.importorskip("yaml")
    dsl = (
        Path(__file__).resolve().parents[3]
        / "心理教练知识库与对话"
        / "心理教练对话-流式版.yml"
    )
    if not dsl.is_file():
        pytest.skip(f"DSL 不在当前工作副本中：{dsl}")

    graph = yaml.safe_load(dsl.read_text(encoding="utf-8"))["workflow"]["graph"]
    nodes = {str(node["id"]): node for node in graph["nodes"]}
    for key, prompt in PROMPTS.items():
        data = nodes[prompt.node_id]["data"]
        messages = {
            message["role"]: str(message.get("text") or "")
            for message in data["prompt_template"]
        }
        assert prompt.system == messages.get("system", ""), f"{key} system 与 DSL 不一致"
        assert prompt.user == messages.get("user", ""), f"{key} user 与 DSL 不一致"
        assert (
            prompt.memory_window == data["memory"]["window"]["size"]
        ), f"{key} memory window 不一致"
        assert prompt.temperature == 0.7


def test_start_variables_cover_every_input_field() -> None:
    """Start 节点的 21 个变量一个都不能漏，否则提示词里会渲染成空串。"""
    variables = start_variables(FlowInputs(), "")
    fields = set(FlowInputs.model_fields) - {"history", "request_id"}
    expected = {f"1786523214663.{name}" for name in fields} | {"sys.query"}
    assert set(variables) == expected


def test_every_prompt_renders_without_placeholders() -> None:
    """六个节点的提示词渲染后不得残留任何 {{#…#}} 或字面量占位符。"""
    config = make_config()
    ctx = NodeContext(
        config=config,
        llm=StubLLM({}),
        inputs=FlowInputs(
            user_utterance="我最近很焦虑",
            asr_text="我最近很焦虑",
            fusion_emotion_cn="焦虑",
            fusion_confidence=0.62,
            facial_emotion_cn="中性",
            voice_emotion_cn="平稳",
            text_emotion_cn="焦虑",
            live_score=70,
            live_level="中性",
            current_stage="goal_setting",
            goal_clear=True,
            knowledge_context="[资料1] 焦虑的正常化",
        ),
        history=[ChatTurn(role="user", content="前面说过的话"), ChatTurn(role="assistant", content="回应")],
        knowledge_context="[资料1] 焦虑的正常化",
    )

    builders = (
        build_risk_messages,
        build_high_risk_messages,
        build_medium_risk_messages,
        build_progress_messages,
        build_summary_messages,
        build_coach_messages,
    )
    for builder in builders:
        joined = "\n".join(message["content"] for message in builder(ctx))
        assert "{{#" not in joined, f"{builder.__name__} 残留 DSL 变量"
        assert "{{knowledge_context}}" not in joined, f"{builder.__name__} 残留字面量占位符"
        assert "我最近很焦虑" in joined, f"{builder.__name__} 没有带上本轮用户表达"
