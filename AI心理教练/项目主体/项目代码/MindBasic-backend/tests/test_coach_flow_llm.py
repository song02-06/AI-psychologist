"""``AsyncLLMClient`` 的传输层测试（httpx.MockTransport，不访问网络）。

Dify 时代这些行为由平台保证：超时、重试、参数兼容、SSE 解析。
搬到自己的代码里之后，它们必须被单独验证，否则线上抖动时无从判断是
"模型的问题"还是"我们客户端的问题"。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.errors import LLMResponseError, LLMUnavailable
from app.services.ai_lab.coach_flow.llm import AsyncLLMClient


def make_config(**overrides: object) -> CoachFlowConfig:
    data: dict[str, object] = {
        "api_key": "test-key",
        "base_url": "https://stub.local",
        "model": "stub-model",
        "max_retries": 3,
        "retry_backoff_seconds": 0,
        "retry_max_backoff_seconds": 0,
        "timeout_seconds": 5,
    }
    data.update(overrides)
    return CoachFlowConfig(**data)


def _completion(content: str) -> dict:
    return {
        "model": "stub-model",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def run(coro):
    return asyncio.run(coro)


def test_retries_on_5xx_then_succeeds() -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            return httpx.Response(500, text="upstream error")
        return httpx.Response(200, json=_completion("好的"))

    client = AsyncLLMClient(make_config(max_retries=2), transport=httpx.MockTransport(handler))

    async def _run() -> str:
        try:
            response = await client.chat(
                [{"role": "user", "content": "hi"}], node="coach"
            )
            return response.content
        finally:
            await client.aclose()

    assert run(_run()) == "好的"
    assert len(calls) == 2
    # 默认关闭推理链：请求体里应带 reasoning_effort=none
    assert calls[0]["reasoning_effort"] == "none"


def test_drops_rejected_optional_parameter() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        if "reasoning_effort" in payload:
            return httpx.Response(
                400, json={"error": {"message": "reasoning_effort is not supported"}}
            )
        return httpx.Response(200, json=_completion("可以"))

    client = AsyncLLMClient(make_config(), transport=httpx.MockTransport(handler))

    async def _run() -> str:
        try:
            return (await client.chat([{"role": "user", "content": "hi"}], node="coach")).content
        finally:
            await client.aclose()

    assert run(_run()) == "可以"
    assert "reasoning_effort" in bodies[0]
    assert "reasoning_effort" not in bodies[1]


def test_json_mode_sets_response_format() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_completion('{"risk_level": "low"}'))

    client = AsyncLLMClient(make_config(), transport=httpx.MockTransport(handler))

    async def _run() -> str:
        try:
            return (
                await client.chat(
                    [{"role": "user", "content": "判断"}], node="risk", json_mode=True
                )
            ).content
        finally:
            await client.aclose()

    assert run(_run()).startswith("{")
    assert bodies[0]["response_format"] == {"type": "json_object"}


def test_non_retryable_4xx_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    client = AsyncLLMClient(make_config(), transport=httpx.MockTransport(handler))

    async def _run() -> None:
        try:
            await client.chat([{"role": "user", "content": "hi"}], node="coach")
        finally:
            await client.aclose()

    with pytest.raises(LLMResponseError):
        run(_run())


def test_circuit_breaker_opens() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="down")

    client = AsyncLLMClient(
        make_config(max_retries=1, circuit_threshold=2, circuit_cooldown_seconds=60),
        transport=httpx.MockTransport(handler),
    )

    async def _run() -> None:
        try:
            for _ in range(2):
                with pytest.raises(LLMUnavailable):
                    await client.chat([{"role": "user", "content": "hi"}], node="coach")
            # 熔断已打开：不再发请求
            with pytest.raises(LLMUnavailable):
                await client.chat([{"role": "user", "content": "hi"}], node="coach")
        finally:
            await client.aclose()

    run(_run())
    assert len(calls) == 2
    assert client.breaker.is_open() is True


def test_stream_parses_sse_and_ignores_reasoning() -> None:
    sse = (
        'data: {"choices": [{"delta": {"reasoning_content": "先想一想"}}]}\n\n'
        'data: {"choices": [{"delta": {"content": "你好"}}]}\n\n'
        'data: {"choices": [{"delta": {"content": "呀"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    client = AsyncLLMClient(make_config(), transport=httpx.MockTransport(handler))

    async def _run() -> str:
        try:
            pieces = [
                piece
                async for piece in client.stream_chat(
                    [{"role": "user", "content": "hi"}], node="coach"
                )
            ]
            return "".join(pieces)
        finally:
            await client.aclose()

    assert run(_run()) == "你好呀"


def test_empty_completion_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_completion("   "))

    client = AsyncLLMClient(make_config(), transport=httpx.MockTransport(handler))

    async def _run() -> None:
        try:
            await client.chat([{"role": "user", "content": "hi"}], node="coach")
        finally:
            await client.aclose()

    with pytest.raises(LLMResponseError):
        run(_run())


def test_missing_api_key_fails_fast() -> None:
    client = AsyncLLMClient(make_config(api_key=""))

    async def _run() -> None:
        try:
            await client.chat([{"role": "user", "content": "hi"}], node="coach")
        finally:
            await client.aclose()

    with pytest.raises(LLMUnavailable):
        run(_run())
