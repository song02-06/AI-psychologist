"""知识库检索抽象层。

Dify 工作流本身**不做检索**：``knowledge_context`` 是开始节点的一个字符串入参，
由平台侧（``kb_cards``，本地 jieba + BM25）检索后传进来。重构后保持同样的分工：

* 调用方传了 ``knowledge_context`` → 原样使用（与 Dify 完全一致）；
* 没传且开启了检索 → 走本模块的 ``retrieve_from_vector_db``，默认实现复用
  仓库里的卡片索引，检索失败只降级为"本轮不带资料"，绝不影响对话；
* 想接本地向量库 / 外部 RAG 服务 → 传入自定义 ``retriever`` 即可，
  签名见 ``Retriever`` 类型别名。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from app.services.ai_lab.coach_flow.config import CoachFlowConfig, get_config

log = logging.getLogger("coach_flow.knowledge")


class RetrievedDoc(BaseModel):
    """一条检索结果（与 ``kb_cards`` 的 chunk 字段对齐）。"""

    model_config = ConfigDict(extra="ignore")

    title: str = ""
    section: str = ""
    text: str = ""
    score: float = 0.0
    stage: list[str] = Field(default_factory=list)
    source: str = "kb_cards"


@runtime_checkable
class Retriever(Protocol):
    """检索器协议：只要可被 await 且返回 ``list[RetrievedDoc]`` 即可。"""

    def __call__(
        self,
        query: str,
        top_k: int = 2,
        score_threshold: float = 5.0,
        **kwargs: Any,
    ) -> Awaitable[list[RetrievedDoc]]: ...


#: ``CoachFlow`` 接受的检索器签名（可额外接受 ``stage`` / ``risk`` 关键字参数）
RetrieverCallable = Callable[..., Awaitable[list[RetrievedDoc]]]


def _to_docs(raw: Any) -> list[RetrievedDoc]:
    """把 ``kb_cards`` 的 dict 结果转成 ``RetrievedDoc``（容错，不抛异常）。"""
    docs: list[RetrievedDoc] = []
    for item in raw or []:
        if isinstance(item, RetrievedDoc):
            docs.append(item)
            continue
        if not isinstance(item, dict):
            continue
        docs.append(
            RetrievedDoc(
                title=str(item.get("title") or ""),
                section=str(item.get("section") or ""),
                text=str(item.get("text") or ""),
                score=float(item.get("score") or 0.0),
                stage=[str(s) for s in (item.get("stage") or [])],
                source=str(item.get("source") or "kb_cards"),
            )
        )
    return docs


async def retrieve_from_vector_db(
    query: str,
    top_k: int = 2,
    score_threshold: float = 5.0,
    *,
    stage: str | None = None,
    risk: str | None = None,
) -> list[RetrievedDoc]:
    """默认检索实现：复用仓库内的卡片索引（jieba + BM25）。

    这就是留给"接本地向量库 / 外部 RAG"的替换点：换成 Milvus / Qdrant /
    Dify 知识库 API 时，只需要保持这个签名与返回结构不变。

    ``stage`` / ``risk`` 为软/硬过滤：风险是硬约束（中高风险只放行安全卡），
    阶段是软约束（不匹配降权），与 ``kb_cards`` 的行为一致。
    """
    text = (query or "").strip()
    if not text:
        return []
    try:
        from app.services.ai_lab import kb_cards  # 延迟导入：独立运行时可不装依赖
    except Exception as exc:  # pragma: no cover - 环境缺依赖时的防御分支
        log.warning("卡片知识库不可用，本轮不注入资料：%s", exc)
        return []

    try:
        raw = await asyncio.to_thread(
            kb_cards.retrieve,
            text,
            top_k,
            stage=stage,
            risk=(risk or "").upper() or None,
            min_score=score_threshold,
        )
    except Exception as exc:  # noqa: BLE001 - 检索失败绝不能中断一轮对话
        log.warning("知识检索失败，本轮不注入资料：%s", exc)
        return []
    return _to_docs(raw)


def render_knowledge_context(docs: list[RetrievedDoc]) -> str:
    """把检索结果拼成提示词里的「参考资料」块（格式与 ``kb_cards.context_block`` 一致）。"""
    if not docs:
        return ""
    parts: list[str] = []
    for index, doc in enumerate(docs, 1):
        title = f"《{doc.title}》" if doc.title else ""
        section = f"· {doc.section}" if doc.section else ""
        stages = "/".join(doc.stage) if doc.stage else "不限"
        header = f"[资料{index}]{title}{section}（适用阶段：{stages}）"
        parts.append(f"{header}\n{doc.text}".strip())
    return "\n\n".join(parts)


async def call_retriever(
    retriever: RetrieverCallable,
    query: str,
    *,
    top_k: int,
    score_threshold: float,
    stage: str | None = None,
    risk: str | None = None,
) -> list[RetrievedDoc]:
    """调用自定义检索器，兼容只接受三个位置参数的实现。"""
    kwargs: dict[str, Any] = {"top_k": top_k, "score_threshold": score_threshold}
    try:
        params = inspect.signature(retriever).parameters
        accepts_var_kw = any(p.kind is p.VAR_KEYWORD for p in params.values())
        if accepts_var_kw or "stage" in params:
            kwargs["stage"] = stage
        if accepts_var_kw or "risk" in params:
            kwargs["risk"] = risk
    except (TypeError, ValueError):  # 内置函数 / C 扩展：按三参数调用
        kwargs = {"top_k": top_k, "score_threshold": score_threshold}

    try:
        result = retriever(query, **kwargs)
        if inspect.isawaitable(result):
            return _to_docs(await result)
        return _to_docs(result)  # 允许同步检索器
    except Exception as exc:  # noqa: BLE001
        log.warning("自定义检索器失败，本轮不注入资料：%s", exc)
        return []


def make_default_retriever(config: CoachFlowConfig | None = None) -> RetrieverCallable | None:
    """按配置返回默认检索器（``knowledge_retriever=none`` 时返回 ``None``）。"""
    cfg = config or get_config()
    if not cfg.knowledge_enabled or cfg.knowledge_retriever == "none":
        return None

    async def _retriever(
        query: str,
        top_k: int = 2,
        score_threshold: float = 5.0,
        stage: str | None = None,
        risk: str | None = None,
    ) -> list[RetrievedDoc]:
        return await retrieve_from_vector_db(
            query,
            top_k=top_k,
            score_threshold=score_threshold,
            stage=stage,
            risk=risk,
        )

    return _retriever


__all__ = [
    "RetrievedDoc",
    "Retriever",
    "RetrieverCallable",
    "call_retriever",
    "make_default_retriever",
    "render_knowledge_context",
    "retrieve_from_vector_db",
]
