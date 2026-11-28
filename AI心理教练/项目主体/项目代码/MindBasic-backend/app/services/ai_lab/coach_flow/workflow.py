"""执行链路编排。

与 DSL 的图结构一一对应::

    Start
      └─> 安全风险识别 ─> 代码解析 ─> 条件分支
                                        ├─ high   ─> 高风险安全支持 ─> answer_high
                                        ├─ medium ─> 中风险关注     ─> answer_medium
                                        └─ 其他   ─> 教练进度判断 ─> 代码解析 ─> 条件分支 2
                                                                        ├─ 收束 ─> 会话总结 ─> answer_summary
                                                                        └─ 否则 ─> 普通心理教练 ─> answer_normal

两处工程化增强（都可用 ``COACH_FLOW_STRICT_DSL=true`` 关掉）：

1. **并发**：知识检索与风险分级互不依赖，``asyncio.create_task`` 并行执行，
   省掉一次串行往返；风险分支用不到检索结果时直接丢弃。
2. **降级**：进度判断失败时按平台侧阶段继续对话；总结失败时退回普通教练，
   避免因为一个"锦上添花"的节点把整轮对话打死。风险分级失败则**不降级**
   （失败关闭，交给调用方的兜底链路）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Iterable, Sequence

from app.services.ai_lab.coach_flow.config import CoachFlowConfig, get_config
from app.services.ai_lab.coach_flow.errors import (
    CoachFlowError,
    FlowInputError,
    LLMResponseError,
)
from app.services.ai_lab.coach_flow.knowledge import (
    RetrieverCallable,
    call_retriever,
    make_default_retriever,
    render_knowledge_context,
)
from app.services.ai_lab.coach_flow.llm import AsyncLLMClient
from app.services.ai_lab.coach_flow.nodes import (
    NODE_BRANCH_RISK,
    NODE_BRANCH_SUMMARY,
    NodeContext,
    build_answer_messages,
    coach_progress,
    high_risk_support,
    medium_risk_support,
    normal_coach,
    risk_verdict,
    route_by_risk,
    session_summary,
    should_summarize,
)
from app.services.ai_lab.coach_flow.prompts import PROMPTS
from app.services.ai_lab.coach_flow.schemas import (
    Branch,
    ChatTurn,
    CrisisResource,
    FlowEvent,
    FlowInputs,
    FlowResult,
    NodeTrace,
    RiskVerdict,
    STAGES,
    StageVerdict,
)

log = logging.getLogger("coach_flow.workflow")

#: 单次执行保留的历史上限（节点各自的 memory.window 会再收敛）
_MAX_HISTORY = 60

#: 分支 → 最终回复节点的 prompt key
_BRANCH_NODE_KEY: dict[str, str] = {
    "high": "high_risk",
    "medium": "medium_risk",
    "summary": "summary",
    "normal": "coach",
}


@dataclass
class _Prepared:
    """前半段（风险分级 + 分支选择）的结果。"""

    ctx: NodeContext
    risk: RiskVerdict
    branch: Branch
    progress: StageVerdict | None = None
    degraded: bool = False


class CoachFlow:
    """心理教练对话工作流（Dify Chatflow 的原生等价实现）。"""

    def __init__(
        self,
        config: CoachFlowConfig | None = None,
        *,
        llm: Any | None = None,
        retriever: RetrieverCallable | None = None,
        use_default_retriever: bool = True,
    ) -> None:
        self.config = config or get_config()
        self._llm = llm or AsyncLLMClient(self.config)
        self._owns_llm = llm is None
        if retriever is not None:
            self._retriever: RetrieverCallable | None = retriever
        elif use_default_retriever:
            self._retriever = make_default_retriever(self.config)
        else:
            self._retriever = None

    # ── 生命周期 ─────────────────────────────────────────────────────────
    async def aclose(self) -> None:
        if self._owns_llm and hasattr(self._llm, "aclose"):
            await self._llm.aclose()

    async def __aenter__(self) -> "CoachFlow":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ── 入口 ─────────────────────────────────────────────────────────────
    async def run(
        self,
        inputs: FlowInputs | dict[str, Any],
        *,
        history: Sequence[ChatTurn | dict[str, Any]] | None = None,
        crisis_resources: Iterable[CrisisResource] | None = None,
    ) -> FlowResult:
        """执行一次完整对话（非流式）。"""
        started = time.perf_counter()
        prepared = await self._prepare(inputs, history=history, crisis_resources=crisis_resources)
        ctx = prepared.ctx

        answer_fn = {
            "high": high_risk_support,
            "medium": medium_risk_support,
            "summary": session_summary,
            "normal": normal_coach,
        }[prepared.branch]
        reply = await answer_fn(ctx)

        result = self._build_result(
            prepared, reply=reply, model=self.config.model,
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        log.info(
            "[%s] 完成 branch=%s chars=%d latency=%.0fms degraded=%s",
            ctx.inputs.request_id, result.branch, len(result.reply),
            result.latency_ms, result.degraded,
        )
        return result

    async def stream(
        self,
        inputs: FlowInputs | dict[str, Any],
        *,
        history: Sequence[ChatTurn | dict[str, Any]] | None = None,
        crisis_resources: Iterable[CrisisResource] | None = None,
    ) -> AsyncIterator[FlowEvent]:
        """执行一次完整对话（流式）。

        事件序列：``meta``（分支/风险/阶段）→ 若干 ``delta``（正文增量）
        → ``done``（完整 ``FlowResult``）。与 Dify 的 SSE 行为对齐，但
        元信息是结构化字段，调用方不需要再解析文本。
        """
        started = time.perf_counter()
        prepared = await self._prepare(inputs, history=history, crisis_resources=crisis_resources)
        ctx = prepared.ctx
        node_key = _BRANCH_NODE_KEY[prepared.branch]
        prompt = PROMPTS[node_key]

        yield {
            "type": "meta",
            "request_id": ctx.inputs.request_id,
            "branch": prepared.branch,
            "risk": prepared.risk.model_dump(),
            "progress": prepared.progress.model_dump() if prepared.progress else None,
            "knowledge_used": bool(ctx.knowledge_context.strip()),
            "knowledge_chars": len(ctx.knowledge_context),
            "degraded": prepared.degraded,
        }

        messages = build_answer_messages(ctx, prepared.branch)
        prompt_chars = sum(len(m["content"]) for m in messages)
        stream_started = time.perf_counter()
        chunks: list[str] = []
        try:
            async for delta in self._llm.stream_chat(
                messages,
                node=node_key,
                temperature=prompt.temperature,
                max_tokens=self.config.max_tokens_for(node_key),
            ):
                chunks.append(delta)
                yield {"type": "delta", "text": delta}
        except CoachFlowError as exc:
            ctx.trace.append(
                NodeTrace(
                    node_id=prompt.node_id,
                    title=prompt.title,
                    ok=False,
                    latency_ms=(time.perf_counter() - stream_started) * 1000,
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
                latency_ms=(time.perf_counter() - stream_started) * 1000,
                prompt_chars=prompt_chars,
            )
        )
        reply = "".join(chunks).strip()
        if not reply:
            error = LLMResponseError("流式返回为空（可能全部被推理 token 占用）", node=node_key)
            ctx.trace[-1] = NodeTrace(
                node_id=prompt.node_id,
                title=prompt.title,
                ok=False,
                latency_ms=(time.perf_counter() - stream_started) * 1000,
                prompt_chars=prompt_chars,
                error=str(error),
            )
            raise error
        result = self._build_result(
            prepared, reply=reply, model=self.config.model,
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        yield {"type": "done", "result": result.model_dump()}

    # ── 前半段：风险分级 → 分支 ───────────────────────────────────────────
    async def _prepare(
        self,
        inputs: FlowInputs | dict[str, Any],
        *,
        history: Sequence[ChatTurn | dict[str, Any]] | None = None,
        crisis_resources: Iterable[CrisisResource] | None = None,
    ) -> _Prepared:
        flow_inputs = _coerce_inputs(inputs)
        request_id = flow_inputs.ensure_request_id()
        _validate(flow_inputs)

        turns = _normalize_history(
            history if history is not None else flow_inputs.history,
            current=flow_inputs.utterance,
        )
        ctx = NodeContext(
            config=self.config,
            llm=self._llm,
            inputs=flow_inputs,
            history=turns,
            knowledge_context=flow_inputs.knowledge_context.strip(),
            crisis_resources=list(crisis_resources or []),
        )
        log.info(
            "[%s] 开始 stage=%s platform_risk=%s hint=%s history=%d",
            request_id, flow_inputs.current_stage, flow_inputs.platform_risk_level,
            flow_inputs.summarize_hint, len(turns),
        )

        risk, knowledge = await self._risk_and_knowledge(ctx)
        ctx.knowledge_context = knowledge
        branch = route_by_risk(risk)
        log.info(
            "[%s] 条件分支 %s → %s（risk=%s）",
            request_id, NODE_BRANCH_RISK, branch, risk.risk_level,
        )

        prepared = _Prepared(ctx=ctx, risk=risk, branch=branch)
        if branch != "normal":
            return prepared

        # 普通分支才需要进度判断；失败时退回平台侧阶段，不中断对话
        try:
            progress = await coach_progress(ctx)
        except CoachFlowError as exc:
            log.warning("[%s] 教练进度判断失败，按平台侧阶段继续：%s", request_id, exc)
            prepared.degraded = True
            stage = flow_inputs.current_stage if flow_inputs.current_stage in STAGES else "opening"
            progress = StageVerdict(
                stage=stage,  # type: ignore[arg-type]
                summary_reason="进度判断失败，按平台侧阶段继续",
                fallback=True,
            )
        prepared.progress = progress

        if should_summarize(progress, flow_inputs):
            prepared.branch = "summary"
            log.info("[%s] 条件分支 %s → summary", request_id, NODE_BRANCH_SUMMARY)
        else:
            if progress.should_summarize and not flow_inputs.summarize_hint:
                log.info(
                    "[%s] 模型建议收束但平台侧提示为 false，继续普通教练（DSL 为 AND 语义）",
                    request_id,
                )
            if flow_inputs.summarize_hint and not progress.should_summarize:
                log.info(
                    "[%s] 平台侧提示收束但模型判断继续，按模型判断继续普通教练",
                    request_id,
                )
            log.info("[%s] 条件分支 %s → normal", request_id, NODE_BRANCH_SUMMARY)
        return prepared

    async def _risk_and_knowledge(
        self, ctx: NodeContext
    ) -> tuple[RiskVerdict, str]:
        """风险分级与知识检索并发执行（两者互不依赖）。"""
        need_retrieval = (
            self._retriever is not None and not ctx.inputs.has_knowledge
        )
        task: asyncio.Task[str] | None = None
        if need_retrieval:
            task = asyncio.create_task(self._resolve_knowledge(ctx))
        try:
            risk = await risk_verdict(ctx)
        except BaseException:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise

        if task is not None:
            knowledge = await task  # _resolve_knowledge 内部已兜底，不会抛
        else:
            knowledge = ctx.inputs.knowledge_context.strip()
        return risk, knowledge

    async def _resolve_knowledge(self, ctx: NodeContext) -> str:
        """检索知识库；任何失败都降级为"本轮不带资料"。"""
        retriever = self._retriever
        if retriever is None:
            return ""
        stage = ctx.inputs.current_stage if ctx.inputs.current_stage in STAGES else None
        docs = await call_retriever(
            retriever,
            ctx.inputs.utterance,
            top_k=self.config.knowledge_top_k,
            score_threshold=self.config.knowledge_score_threshold,
            stage=stage,
            # 风险过滤是硬约束，用手上已有的平台侧等级；模型判定的等级要等它回来
            risk=ctx.inputs.platform_risk or None,
        )
        text = render_knowledge_context(docs)
        if text:
            log.info(
                "[%s] 知识检索命中 %d 条（%d 字，阶段=%s 风险=%s）",
                ctx.inputs.request_id, len(docs), len(text), stage,
                ctx.inputs.platform_risk or "-",
            )
        return text

    # ── 结果组装 ─────────────────────────────────────────────────────────
    def _build_result(
        self,
        prepared: _Prepared,
        *,
        reply: str,
        model: str,
        latency_ms: float,
    ) -> FlowResult:
        ctx = prepared.ctx
        return FlowResult(
            request_id=ctx.inputs.request_id,
            branch=prepared.branch,
            reply=reply.strip(),
            risk=prepared.risk,
            progress=prepared.progress,
            knowledge_context=ctx.knowledge_context,
            model=model or self.config.model,
            degraded=prepared.degraded or prepared.risk.fallback,
            prompt_fixes=list(ctx.prompt_fixes),
            trace=list(ctx.trace),
            latency_ms=latency_ms,
            usage=dict(ctx.usage),
        )


# ────────────────────────────────────────────────────────────────────────────
# 入参处理
# ────────────────────────────────────────────────────────────────────────────
def _coerce_inputs(inputs: FlowInputs | dict[str, Any]) -> FlowInputs:
    if isinstance(inputs, FlowInputs):
        return inputs
    if isinstance(inputs, dict):
        return FlowInputs.model_validate(inputs)
    raise FlowInputError("inputs 必须是 FlowInputs 或 dict")


def _validate(inputs: FlowInputs) -> None:
    if not inputs.utterance:
        raise FlowInputError("user_utterance（或 asr_text）不能为空")
    if len(inputs.utterance) > 4000:
        # 超长输入既费 token 又通常意味着上游把整段录音拼进来了
        raise FlowInputError("user_utterance 超过 4000 字，请先分段再调用")


def _normalize_history(
    history: Iterable[ChatTurn | dict[str, Any]] | None, *, current: str
) -> list[ChatTurn]:
    """归一化历史：去空、去重（调用方常把最新一轮也塞进 history）。"""
    turns: list[ChatTurn] = []
    for item in history or []:
        turn = item if isinstance(item, ChatTurn) else ChatTurn.model_validate(item)
        if not turn.content.strip():
            continue
        turns.append(turn)

    turns = turns[-_MAX_HISTORY:]
    if turns and current.strip():
        last = turns[-1]
        if last.role == "user" and last.content.strip() == current.strip():
            # 当前轮由 user 提示词单独注入，避免同一条消息出现两次
            turns = turns[:-1]
    return turns


# ────────────────────────────────────────────────────────────────────────────
# 便捷入口（共享单例，供 HTTP / Socket 调用方直接使用）
# ────────────────────────────────────────────────────────────────────────────
_default_flow: CoachFlow | None = None


def get_default_flow() -> CoachFlow:
    """进程内共享的 ``CoachFlow``（复用连接池与熔断状态）。"""
    global _default_flow
    if _default_flow is None:
        _default_flow = CoachFlow()
    return _default_flow


async def close_default_flow() -> None:
    global _default_flow
    if _default_flow is not None:
        await _default_flow.aclose()
        _default_flow = None


async def run_coach_flow(
    inputs: FlowInputs | dict[str, Any],
    *,
    history: Sequence[ChatTurn | dict[str, Any]] | None = None,
    crisis_resources: Iterable[CrisisResource] | None = None,
) -> FlowResult:
    """核心函数入口：执行一次对话。"""
    return await get_default_flow().run(
        inputs, history=history, crisis_resources=crisis_resources
    )


async def stream_coach_flow(
    inputs: FlowInputs | dict[str, Any],
    *,
    history: Sequence[ChatTurn | dict[str, Any]] | None = None,
    crisis_resources: Iterable[CrisisResource] | None = None,
) -> AsyncIterator[FlowEvent]:
    """核心函数入口：流式执行一次对话。"""
    async for event in get_default_flow().stream(
        inputs, history=history, crisis_resources=crisis_resources
    ):
        yield event


__all__ = [
    "CoachFlow",
    "close_default_flow",
    "get_default_flow",
    "run_coach_flow",
    "stream_coach_flow",
]
