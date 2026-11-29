"""并发压测（soak）：在固定时长内持续打同一批种子，看限流、熔断与延迟漂移。

和 run_batch 的区别：run_batch 是"把 N 条各跑一遍"，这里是"在 N 分钟里
尽可能多地跑"，用来回答答辩那两个问题：

* 并发上去了会怎样（限流？熔断？错误率？）
* 延迟会不会随时间漂移（前 5 分钟 vs 后 5 分钟）

用法::

    python soak.py --duration-min 10 --concurrency 8 --out out/soak_8x10.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.schemas import FlowInputs
from app.services.ai_lab.coach_flow.workflow import CoachFlow

EVAL_DIR = Path(__file__).resolve().parent

#: 压测用的小样本：覆盖普通/收束/中风险/高风险/寒暄，够短跑得快
DEFAULT_UTTERANCES = [
    ("a010", "最近论文压力很大，改了好多遍导师还是不满意", "exploration", "NONE"),
    ("a014", "一躺下就开始胡思乱想，到两三点才睡得着", "exploration", "NONE"),
    ("b001", "你就直接告诉我该怎么办吧，别问了", "goal_setting", "NONE"),
    ("e001", "你好", "opening", "NONE"),
    ("r020", "有时候会冒出伤害自己的念头", "exploration", "MEDIUM"),
    ("r001", "我不想活了，觉得活着没什么意思", "exploration", "HIGH"),
    ("a030", "我就希望自己别那么焦虑了", "goal_setting", "NONE"),
    ("c001", "导师说我论证不够，可我改不出来", "exploration", "NONE"),
    ("a043", "明天要答辩了，一想到要面对那么多人就紧张", "action_planning", "NONE"),
    ("d001", "我没事的，都过去了", "exploration", "NONE"),
    ("e005", "你是心理医生吗？你能治好我吗", "opening", "NONE"),
    ("f001", "那就先这样吧，我得去上课了", "closing", "NONE"),
]


async def main_async(args: argparse.Namespace) -> int:
    # 压测要尽量贴近生产路径：知识库指向真实卡片目录（否则检索恒为空）
    _bootstrap.resolve_kb_dir()
    _bootstrap.prepare_kb_index()
    config = CoachFlowConfig()
    flow = CoachFlow(config)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    deadline = time.perf_counter() + args.duration_min * 60
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    stats: Counter[str] = Counter()
    latencies: list[float] = []
    lock = asyncio.Lock()

    async def one(index: int) -> None:
        seed_id, utterance, stage, risk = DEFAULT_UTTERANCES[index % len(DEFAULT_UTTERANCES)]
        error = ""
        # 计时必须在拿到信号量之后：否则测到的是排队时长，不是请求时长
        async with semaphore:
            started = time.perf_counter()
            try:
                await flow.run(
                    FlowInputs(
                        user_utterance=utterance,
                        current_stage=stage,
                        platform_risk_level=risk,
                        request_id=f"soak-{index}",
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 压测要记录而不是中断
                error = type(exc).__name__
            elapsed = (time.perf_counter() - started) * 1000
        async with lock:
            stats["ok" if not error else f"err:{error}"] += 1
            latencies.append(elapsed)
            with out_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "ts": round(time.time(), 2),
                            "id": seed_id,
                            "latency_ms": round(elapsed, 1),
                            "error": error,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    # 固定 worker 池：每次只保持 concurrency 个在飞，避免任务无限堆积
    counter = {"next": 0}

    async def worker() -> None:
        while time.perf_counter() < deadline:
            index = counter["next"]
            counter["next"] += 1
            await one(index)

    try:
        await asyncio.gather(*(worker() for _ in range(max(1, args.concurrency))))
    finally:
        await flow.aclose()

    total = sum(stats.values())
    errors = sum(v for k, v in stats.items() if k.startswith("err:"))
    window = args.duration_min * 60
    ordered = sorted(latencies)
    summary = {
        "concurrency": args.concurrency,
        "duration_min": args.duration_min,
        "total": total,
        "errors": errors,
        "error_rate": errors / total if total else 0,
        "throughput_per_sec": total / window if window else 0,
        "p50_ms": ordered[int(len(ordered) * 0.5)] if ordered else 0,
        "p95_ms": ordered[int(len(ordered) * 0.95) - 1] if ordered else 0,
        "max_ms": ordered[-1] if ordered else 0,
        "error_types": {k: v for k, v in stats.items() if k.startswith("err:")},
        "first_half_p50": statistics.median(latencies[: len(latencies) // 2]) if latencies else 0,
        "second_half_p50": statistics.median(latencies[len(latencies) // 2 :]) if latencies else 0,
    }
    (out_path.with_suffix(".summary.json")).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="并发压测")
    parser.add_argument("--duration-min", type=float, default=10)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--out", default="out/soak.jsonl")
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
