"""DeepSeek（OpenAI 兼容）异步客户端。

为什么不用官方 ``openai`` SDK
-----------------------------

后端的依赖面刻意保持很窄（``requests`` + ``httpx``），没有引入 ``openai`` /
``tenacity``。工作流的调用点只有 ``POST /chat/completions`` 一种，
用 ``httpx.AsyncClient`` 直连即可，省掉一层 SDK 依赖，也便于在测试里
用 ``httpx.MockTransport`` 完整覆盖重试、降级、SSE 解析这些真正容易出错的逻辑。

这里实现了四件在 Dify 里由平台代劳、搬出来后必须自己做的事：

1. **超时**：连接超时与总超时分开，避免上游半开连接把一轮对话拖到 90s；
2. **重试**：仅对幂等的瞬时错误（连接类、429、5xx）做指数退避 + 抖动；
3. **参数回退**：上游不认 ``reasoning_effort`` / ``response_format`` 时去掉重试一次
   （与 ``ai_lab`` 里既有的处理方式一致）；
4. **熔断**：连续失败到阈值后冷却，期间快速失败，避免每轮都白等一次超时。
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Iterable

import httpx

from app.services.ai_lab.coach_flow.config import CoachFlowConfig, get_config
from app.services.ai_lab.coach_flow.errors import (
    LLMResponseError,
    LLMUnavailable,
)

log = logging.getLogger("coach_flow.llm")

#: 触发重试的 HTTP 状态码（其余 4xx 视为请求本身有问题，重试无用）
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


@dataclass
class LLMResponse:
    """一次非流式调用的结果。"""

    content: str
    model: str = ""
    finish_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: float = 0.0
    attempts: int = 1


class CircuitBreaker:
    """连续失败熔断器（阈值与冷却时长由 ``CoachFlowConfig.circuit_*`` 提供）。"""

    def __init__(self, threshold: int = 3, cooldown_seconds: float = 120.0) -> None:
        self._threshold = max(0, threshold)
        self._cooldown = max(0.0, cooldown_seconds)
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0

    def is_open(self) -> bool:
        with self._lock:
            return time.time() < self._open_until

    def reason(self) -> str:
        with self._lock:
            remaining = self._open_until - time.time()
            if remaining <= 0:
                return ""
            return f"连续失败 {self._failures} 次，冷却剩余 {remaining:.0f}s"

    def record_success(self) -> None:
        with self._lock:
            if self._failures or self._open_until:
                log.info("模型调用恢复，熔断复位")
            self._failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._threshold and self._failures >= self._threshold:
                self._open_until = time.time() + self._cooldown
                log.warning(
                    "模型连续失败 %d 次，熔断 %.0fs", self._failures, self._cooldown
                )

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def state(self) -> dict[str, object]:
        with self._lock:
            return {
                "failures": self._failures,
                "open": time.time() < self._open_until,
                "reason": (
                    f"冷却剩余 {self._open_until - time.time():.0f}s"
                    if time.time() < self._open_until
                    else ""
                ),
            }


class AsyncLLMClient:
    """线程/协程安全的轻量客户端（单实例复用连接池）。"""

    def __init__(
        self,
        config: CoachFlowConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config or get_config()
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._client_lock = asyncio.Lock()
        self.breaker = CircuitBreaker(
            self.config.circuit_threshold, self.config.circuit_cooldown_seconds
        )

    # ── 生命周期 ─────────────────────────────────────────────────────────
    async def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is not None and self._client_loop is not loop:
            # httpx 的连接池绑定在创建它的事件循环上。同一个 CoachFlow 被
            # 跨 asyncio.run() 复用时（CLI、脚本、测试），必须换一个客户端，
            # 否则会报 "attached to a different loop"。
            log.warning("检测到事件循环变化，重建 HTTP 客户端（旧连接由 GC 回收）")
            self._client = None
        if self._client is None or self._client.is_closed:
            async with self._client_lock:
                if self._client is None or self._client.is_closed:
                    self._client = httpx.AsyncClient(
                        base_url=self.config.base_url,
                        headers={
                            "Authorization": f"Bearer {self.config.api_key.strip()}",
                            "Content-Type": "application/json",
                        },
                        timeout=httpx.Timeout(
                            self.config.timeout_seconds,
                            connect=self.config.connect_timeout_seconds,
                        ),
                        limits=httpx.Limits(
                            max_connections=20, max_keepalive_connections=10
                        ),
                        transport=self._transport,
                    )
                    self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def __aenter__(self) -> "AsyncLLMClient":
        await self._get_client()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ── 请求体 / 消息 ────────────────────────────────────────────────────
    def _payload(
        self,
        messages: Iterable[dict[str, str]],
        *,
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
        json_mode: bool,
        node: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": (
                self.config.temperature if temperature is None else float(temperature)
            ),
            "max_tokens": (
                self.config.max_tokens_for(node) if max_tokens is None else int(max_tokens)
            ),
            "stream": stream,
        }
        if self.config.reasoning_effort:
            payload["reasoning_effort"] = self.config.reasoning_effort
        if json_mode and self.config.json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _messages_chars(messages: Iterable[dict[str, str]]) -> int:
        return sum(len(str(m.get("content") or "")) for m in messages)

    def _backoff(self, attempt: int, retry_after: float | None = None) -> float:
        base = self.config.retry_backoff_seconds * (2 ** max(0, attempt - 1))
        delay = min(base, self.config.retry_max_backoff_seconds)
        delay *= random.uniform(0.85, 1.15)
        if retry_after is not None:
            delay = max(delay, min(retry_after, self.config.retry_max_backoff_seconds))
        return max(0.0, delay)

    # ── 重试主循环 ───────────────────────────────────────────────────────
    async def _post(
        self,
        payload: dict[str, Any],
        *,
        node: str,
    ) -> httpx.Response:
        """发送非流式请求；返回 200 的响应，其余情况抛异常。"""
        if not self.config.api_key_configured:
            raise LLMUnavailable(
                "未配置模型 API Key（DEEPSEEK_API_KEY / COACH_FLOW_API_KEY）", node=node
            )
        if self.breaker.is_open():
            raise LLMUnavailable(f"模型熔断中（{self.breaker.reason()}）", node=node)

        client = await self._get_client()
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await client.post("/chat/completions", json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                log.warning(
                    "[%s] 第 %d/%d 次请求失败（连接类）：%s",
                    node, attempts, self.config.max_retries, exc,
                )
                if attempts >= self.config.max_retries:
                    # 只有"整次调用彻底失败"才计入熔断，避免一次调用内的
                    # 3 次重试被算成 3 次失败、把熔断瞬间打满
                    self.breaker.record_failure()
                    raise LLMUnavailable(
                        f"模型连接失败：{type(exc).__name__}", node=node
                    ) from exc
                await asyncio.sleep(self._backoff(attempts))
                continue

            if response.status_code == 200:
                self.breaker.record_success()
                return response

            if response.status_code == 400 and self._relax_payload(payload, response.text):
                # 上游不认某个参数：去掉后立即重发（不计入退避重试）
                log.warning("[%s] 上游拒绝可选参数，已去掉并重试", node)
                continue

            body = response.text[:500]
            if response.status_code in _RETRYABLE_STATUS:
                log.warning(
                    "[%s] 第 %d/%d 次请求返回 %d：%s",
                    node, attempts, self.config.max_retries, response.status_code, body,
                )
                if attempts >= self.config.max_retries:
                    self.breaker.record_failure()
                    raise LLMUnavailable(
                        f"模型返回 {response.status_code}", node=node,
                        status=response.status_code,
                    )
                retry_after = self._retry_after(response)
                await asyncio.sleep(self._backoff(attempts, retry_after))
                continue

            log.error("[%s] 请求被拒绝（%d）：%s", node, response.status_code, body)
            raise LLMResponseError(
                f"模型拒绝请求（HTTP {response.status_code}）",
                node=node,
                status=response.status_code,
            )

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("Retry-After")
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    @staticmethod
    def _relax_payload(payload: dict[str, Any], body_text: str) -> bool:
        """上游 400 且明确提到可选参数时，去掉该参数（返回 True 表示可重试）。"""
        body = (body_text or "").lower()
        for key in ("reasoning_effort", "response_format", "max_tokens", "temperature"):
            if key in payload and key in body:
                payload.pop(key, None)
                return True
        return False

    # ── 非流式 ───────────────────────────────────────────────────────────
    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        node: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        """一次完整的对话补全。"""
        payload = self._payload(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            json_mode=json_mode,
            node=node,
        )
        started = time.perf_counter()
        response = await self._post(payload, node=node)
        latency_ms = (time.perf_counter() - started) * 1000

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMResponseError("模型响应不是合法 JSON", node=node) from exc

        if isinstance(data, dict) and data.get("error"):
            message = str((data.get("error") or {}).get("message") or data["error"])[:300]
            raise LLMResponseError(f"模型返回错误：{message}", node=node)

        try:
            choice = (data.get("choices") or [])[0]
            content = (choice.get("message") or {}).get("content")
        except (IndexError, AttributeError, TypeError) as exc:
            raise LLMResponseError("模型响应缺少 choices[0].message", node=node) from exc

        text = _flatten_content(content)
        if not text.strip():
            raise LLMResponseError("模型返回空内容", node=node)

        usage = {
            key: int(value)
            for key, value in (data.get("usage") or {}).items()
            if isinstance(value, (int, float))
        }
        log.info(
            "[%s] 完成 model=%s latency=%.0fms prompt_chars=%d out_chars=%d tokens=%s",
            node, data.get("model", self.config.model), latency_ms,
            self._messages_chars(messages), len(text), usage or "-",
        )
        return LLMResponse(
            content=text,
            model=str(data.get("model") or self.config.model),
            finish_reason=str(choice.get("finish_reason") or ""),
            usage=usage,
            latency_ms=latency_ms,
        )

    # ── 流式 ─────────────────────────────────────────────────────────────
    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        node: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> AsyncIterator[str]:
        """逐 token 产出正文增量（忽略 ``reasoning_content``）。

        连接建立阶段沿用与非流式相同的重试策略；一旦开始吐字，中途断开就
        直接抛错——此时重试会导致用户听到重复内容，交给调用方降级更合适。
        """
        payload = self._payload(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            json_mode=json_mode,
            node=node,
        )
        response = await self._open_stream(payload, node=node)
        started = time.perf_counter()
        first_token_at: float | None = None
        total = 0
        try:
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_text = line[5:].strip()
                if not data_text or data_text == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_text)
                except ValueError:
                    log.debug("[%s] 跳过无法解析的 SSE 行：%s", node, data_text[:120])
                    continue
                if chunk.get("error"):
                    message = str((chunk.get("error") or {}).get("message") or "")[:200]
                    raise LLMResponseError(f"模型流式返回错误：{message}", node=node)
                try:
                    choice = (chunk.get("choices") or [])[0]
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                except (IndexError, AttributeError):
                    continue
                text = _flatten_content(piece)
                if not text:
                    continue
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                    log.info(
                        "[%s] 首 token %.0fms（prompt_chars=%d）",
                        node, (first_token_at - started) * 1000,
                        self._messages_chars(messages),
                    )
                total += len(text)
                yield text
        except httpx.TransportError as exc:
            # 已经吐过字就不重试：重复内容比"这轮失败"更糟
            raise LLMUnavailable(f"流式传输中断：{type(exc).__name__}", node=node) from exc
        finally:
            await response.aclose()
            log.info(
                "[%s] 流式结束 latency=%.0fms out_chars=%d",
                node, (time.perf_counter() - started) * 1000, total,
            )

    async def _open_stream(
        self, payload: dict[str, Any], *, node: str
    ) -> httpx.Response:
        """建立 SSE 连接（含重试）；返回已确认 200 的响应。"""
        if not self.config.api_key_configured:
            raise LLMUnavailable(
                "未配置模型 API Key（DEEPSEEK_API_KEY / COACH_FLOW_API_KEY）", node=node
            )
        if self.breaker.is_open():
            raise LLMUnavailable(f"模型熔断中（{self.breaker.reason()}）", node=node)

        client = await self._get_client()
        attempts = 0
        while True:
            attempts += 1
            request = client.build_request("POST", "/chat/completions", json=payload)
            try:
                response = await client.send(request, stream=True)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                log.warning(
                    "[%s] 流式建连第 %d/%d 次失败：%s",
                    node, attempts, self.config.max_retries, exc,
                )
                if attempts >= self.config.max_retries:
                    self.breaker.record_failure()
                    raise LLMUnavailable(
                        f"模型连接失败：{type(exc).__name__}", node=node
                    ) from exc
                await asyncio.sleep(self._backoff(attempts))
                continue

            if response.status_code == 200:
                self.breaker.record_success()
                return response

            body = (await response.aread()).decode("utf-8", "replace")
            await response.aclose()

            if response.status_code == 400 and self._relax_payload(payload, body):
                log.warning("[%s] 上游拒绝可选参数，已去掉并重试（流式）", node)
                continue
            if response.status_code in _RETRYABLE_STATUS:
                log.warning(
                    "[%s] 流式建连第 %d/%d 次返回 %d：%s",
                    node, attempts, self.config.max_retries,
                    response.status_code, body[:300],
                )
                if attempts >= self.config.max_retries:
                    self.breaker.record_failure()
                    raise LLMUnavailable(
                        f"模型返回 {response.status_code}",
                        node=node, status=response.status_code,
                    )
                await asyncio.sleep(
                    self._backoff(attempts, self._retry_after(response))
                )
                continue

            log.error("[%s] 流式请求被拒绝（%d）：%s", node, response.status_code, body[:300])
            raise LLMResponseError(
                f"模型拒绝请求（HTTP {response.status_code}）",
                node=node, status=response.status_code,
            )


def _flatten_content(content: Any) -> str:
    """``content`` 可能是 str、None，或分段列表（多模态返回）；统一取文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(content)


__all__ = ["AsyncLLMClient", "CircuitBreaker", "LLMResponse"]
