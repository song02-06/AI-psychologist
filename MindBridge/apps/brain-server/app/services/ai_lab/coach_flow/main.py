"""独立运行入口：FastAPI 接口 + CLI。

三种跑法（都在后端根目录执行）::

    # 1) HTTP 服务（默认 127.0.0.1:8099）
    python -m app.services.ai_lab.coach_flow.main --serve

    # 2) 命令行单次调用
    python -m app.services.ai_lab.coach_flow.main --once "最近论文压力很大"

    # 3) 流式打印（--stream 需配合 --once）
    python -m app.services.ai_lab.coach_flow.main --once "最近论文压力很大" --stream

这个入口只依赖本包，不 import ``app.core.config``，所以不需要数据库/JWT 配置；
把它接进主应用时用 ``workflow.run_coach_flow`` 即可（见 README）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field

from app.services.ai_lab.coach_flow.config import CoachFlowConfig, get_config
from app.services.ai_lab.coach_flow.errors import CoachFlowError, FlowInputError
from app.services.ai_lab.coach_flow.schemas import CrisisResource, FlowInputs
from app.services.ai_lab.coach_flow.workflow import CoachFlow

log = logging.getLogger("coach_flow.main")


class ChatRequest(FlowInputs):
    """HTTP 请求体：Start 节点入参 + 可选的已核验危机资源。"""

    crisis_resources: list[CrisisResource] = Field(
        default_factory=list,
        description="高风险分支唯一允许展示的具体联系方式（需已人工核验）",
    )


def _error_response(exc: CoachFlowError) -> JSONResponse:
    if isinstance(exc, FlowInputError):
        status = 422
    elif exc.code == "LLM_UNAVAILABLE":
        status = 503
    else:
        status = 502
    return JSONResponse(status_code=status, content={"detail": exc.to_dict()})


def create_app(flow: CoachFlow | None = None) -> FastAPI:
    """构造独立 FastAPI 应用（可注入自定义 ``CoachFlow`` 便于测试）。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if getattr(app.state, "flow", None) is not None:
            await app.state.flow.aclose()

    app = FastAPI(
        title="心理教练对话（Dify Chatflow 原生重构）",
        version="1.0.0",
        description="等价实现 Dify 工作流：安全风险分级 → 分支（高/中/普通）→ 教练进度 → 总结",
        lifespan=lifespan,
    )
    app.state.flow = flow or CoachFlow()

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        cfg: CoachFlowConfig = app.state.flow.config
        breaker = getattr(app.state.flow._llm, "breaker", None)  # noqa: SLF001
        return {
            "status": "ok" if cfg.api_key_configured else "degraded",
            "config": cfg.describe(),
            "circuit": breaker.state() if breaker is not None else {},
            "nodes": [
                {"id": "1786974707383", "title": "安全风险识别"},
                {"id": "1786976628409", "title": "条件分支"},
                {"id": "1786977451508", "title": "高风险安全支持"},
                {"id": "1786980152167", "title": "中风险关注"},
                {"id": "1787216804182", "title": "教练进度判断"},
                {"id": "1787217119842", "title": "条件分支 2"},
                {"id": "1787217704248", "title": "会话总结"},
                {"id": "llm", "title": "普通心理教练"},
            ],
        }

    @app.post("/v1/coach/chat")
    async def coach_chat(req: ChatRequest) -> Any:
        """非流式：返回分支、回复正文、风险/阶段判定与节点留痕。"""
        inputs = FlowInputs.model_validate(req.model_dump(exclude={"crisis_resources"}))
        try:
            result = await app.state.flow.run(
                inputs, crisis_resources=req.crisis_resources
            )
        except CoachFlowError as exc:
            log.warning("对话请求失败：%s", exc.to_dict())
            return _error_response(exc)
        return result.model_dump()

    @app.post("/v1/coach/stream")
    async def coach_stream(req: ChatRequest) -> StreamingResponse:
        """流式：SSE，data 为 ``{"type": "meta"|"delta"|"done"|"error"}``。"""
        inputs = FlowInputs.model_validate(req.model_dump(exclude={"crisis_resources"}))
        resources = req.crisis_resources

        async def event_stream() -> AsyncIterator[str]:
            try:
                async for event in app.state.flow.stream(
                    inputs, crisis_resources=resources
                ):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except CoachFlowError as exc:
                payload = {"type": "error", **exc.to_dict()}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()


# ────────────────────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────────────────────
def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


def _load_history(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    text = raw.strip()
    if text.startswith("[") or text.startswith("{"):
        data = json.loads(text)
    else:
        with open(text, encoding="utf-8") as handle:
            data = json.load(handle)
    if isinstance(data, dict):
        data = data.get("history") or []
    return list(data)


async def _run_once(args: argparse.Namespace) -> int:
    flow = CoachFlow()
    try:
        history = _load_history(args.history)
        inputs = FlowInputs(user_utterance=args.once)
        if args.stream:
            full: list[str] = []
            async for event in flow.stream(inputs, history=history):
                if event["type"] == "delta":
                    full.append(event["text"])
                    print(event["text"], end="", flush=True)
                elif event["type"] == "meta":
                    log.info(
                        "branch=%s risk=%s", event["branch"],
                        (event.get("risk") or {}).get("risk_level"),
                    )
            print()
            return 0 if full else 1

        result = await flow.run(inputs, history=history)
        print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
        return 0
    except CoachFlowError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:  # 历史文件不存在 / JSON 不合法
        print(f"读取 --history 失败：{exc}", file=sys.stderr)
        return 2
    finally:
        await flow.aclose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="心理教练对话工作流（Dify Chatflow 的原生重构）",
    )
    parser.add_argument("--serve", action="store_true", help="启动 HTTP 服务（默认行为）")
    parser.add_argument("--once", metavar="TEXT", help="单次非流式调用，打印 JSON 结果")
    parser.add_argument("--stream", action="store_true", help="配合 --once 使用：流式打印")
    parser.add_argument("--history", metavar="JSON|FILE", help="历史消息 JSON 字符串或文件路径")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--show-config", action="store_true", help="打印配置摘要后退出")
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:  # Windows 控制台默认 GBK，中文输出会崩
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    args = _build_parser().parse_args(argv)
    _setup_logging(args.log_level)

    if args.show_config:
        print(json.dumps(get_config().describe(), ensure_ascii=False, indent=2))
        return 0

    if args.stream and not args.once:
        _build_parser().error("--stream 需要配合 --once 使用")

    if args.once:
        return asyncio.run(_run_once(args))

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
