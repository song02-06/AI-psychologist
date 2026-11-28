"""心理教练对话工作流（原生版）连通性自检。

检查原生心理教练工作流（app/services/ai_lab/coach_flow）的配置与一整轮真实调用。

    # 默认报文，走非流式
    python scripts/check_coach_flow.py

    # 指定文本 / 流式
    python scripts/check_coach_flow.py --text "我最近很焦虑" --stream

    # 只看配置，不打模型
    python scripts/check_coach_flow.py --config-only

退出码：0 成功，1 配置缺失，2 调用失败。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

# 允许从任意目录以绝对路径执行
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.ai_lab.coach_flow.config import get_config  # noqa: E402
from app.services.ai_lab.coach_flow.errors import CoachFlowError  # noqa: E402
from app.services.ai_lab.coach_flow.schemas import FlowInputs  # noqa: E402
from app.services.ai_lab.coach_flow.workflow import CoachFlow  # noqa: E402

DEFAULT_TEXT = "最近论文压力特别大，晚上总是睡不着，一躺下就开始想那些没做完的事。"


def _setup_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass


async def _main(args: argparse.Namespace) -> int:
    config = get_config()
    print("== 配置 ==")
    print(json.dumps(config.describe(), ensure_ascii=False, indent=2))
    if not config.api_key_configured:
        print("\n未配置 API Key：请在 .env 里设置 DEEPSEEK_API_KEY", file=sys.stderr)
        return 1
    if args.config_only:
        return 0

    inputs = FlowInputs(user_utterance=args.text)
    flow = CoachFlow(config)
    try:
        if args.stream:
            print("\n== 流式回复 ==")
            meta_seen = False
            async for event in flow.stream(inputs):
                if event["type"] == "meta":
                    meta_seen = True
                    print(
                        f"[meta] branch={event['branch']} "
                        f"risk={(event.get('risk') or {}).get('risk_level')} "
                        f"stage={(event.get('progress') or {}).get('stage')} "
                        f"knowledge_chars={event['knowledge_chars']}"
                    )
                    print("-" * 60)
                elif event["type"] == "delta":
                    print(event["text"], end="", flush=True)
                elif event["type"] == "done":
                    result = event["result"]
                    print("\n" + "-" * 60)
                    print(
                        f"[done] latency={result['latency_ms']:.0f}ms "
                        f"usage={result['usage']} fixes={result['prompt_fixes']}"
                    )
            return 0 if meta_seen else 2

        print("\n== 非流式回复 ==")
        result = await flow.run(inputs)
        print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
        return 0
    except CoachFlowError as exc:
        print("\n调用失败：" + json.dumps(exc.to_dict(), ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        await flow.aclose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="心理教练对话工作流自检")
    parser.add_argument("--text", default=DEFAULT_TEXT, help="本轮用户表达")
    parser.add_argument("--stream", action="store_true", help="用流式接口")
    parser.add_argument("--config-only", action="store_true", help="只打印配置")
    parser.add_argument("--verbose", action="store_true", help="输出节点级日志")
    return parser


if __name__ == "__main__":
    _setup_stdout()
    arguments = build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if arguments.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    raise SystemExit(asyncio.run(_main(arguments)))
