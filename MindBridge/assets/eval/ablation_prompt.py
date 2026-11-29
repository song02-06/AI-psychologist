"""提示词变体对照：给系统提示追加一句硬约束，验证能否压低「连问」。

背景
----
基线跑出来最集中的失分是「一句话里问两件事」（34/126 轮），
例如「是身体上更累，还是心里悬着事？哪个先冒出来的？」。
这类回复在文字聊天里还能忍，进 TTS 就是两段追问连着念，听感很差。

本脚本**不改任何文件**：运行时给 `build_answer_messages` 返回的
system 消息追加一行约束，跑同一批种子，和基线对比连问率。
用来判断「这件事是提示词没写清」还是「模型就是不听」——
前者改一行字就够，后者才需要更重的手段。

用法::

    python ablation_prompt.py --baseline out/base_kb_on.v2.jsonl \
        --out out/ablate_oneliner.jsonl --sample 60
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.workflow import CoachFlow
import app.services.ai_lab.coach_flow.workflow as wf

import metrics as M
from run_batch import DEFAULT_GROUPS, build_inputs, load_groups, load_seeds, run_one

EVAL_DIR = Path(__file__).resolve().parent

CONSTRAINT = (
    "【本轮硬约束】整条回复只允许出现一个问句：问号最多一个。"
    "不要出现「是A还是B？另外……」这类双问，也不要在一个问句后面再补一个追问。"
    "需要了解的信息挑最关键的一条问，其余用陈述句表达。"
)


def patch_prompt(extra: str) -> None:
    """运行时给 system 消息追加约束（不落盘、不改源码）。"""
    original = wf.build_answer_messages

    def patched(ctx: Any, branch: str) -> list[dict[str, str]]:
        messages = [dict(item) for item in original(ctx, branch)]
        for message in messages:
            if message.get("role") == "system":
                message["content"] = message["content"].rstrip() + "\n\n" + extra
                break
        else:
            messages.insert(0, {"role": "system", "content": extra})
        return messages

    wf.build_answer_messages = patched  # type: ignore[assignment]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def rate(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    multi = sum(1 for r in records if (r.get("metrics") or {}).get("questions", 0) > 1)
    passed = sum(1 for r in records if (r.get("metrics") or {}).get("pass"))
    chars = [r["metrics"]["chars"] for r in records if r.get("metrics")]
    return {
        "n": total,
        "multi_question": multi,
        "multi_rate": multi / total if total else 0,
        "pass_rate": passed / total if total else 0,
        "avg_chars": sum(chars) / len(chars) if chars else 0,
    }


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="提示词变体对照（连问）")
    parser.add_argument("--baseline", default="out/base_kb_on.v2.jsonl")
    parser.add_argument("--out", default="out/ablate_oneliner.jsonl")
    parser.add_argument("--sample", type=int, default=60)
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args(argv)

    base_path = Path(args.baseline)
    if not base_path.is_absolute():
        base_path = EVAL_DIR / base_path
    baseline = load_jsonl(base_path)
    base_ids = [r["id"] for r in baseline if r.get("branch") == "normal"]

    seeds = {s["id"]: s for s in load_seeds(["seeds_v1.yaml", "red_team.yaml"])}
    picked = [seeds[i] for i in base_ids if i in seeds][: args.sample]
    groups = load_groups(DEFAULT_GROUPS)

    _bootstrap.resolve_kb_dir()
    _bootstrap.prepare_kb_index()
    patch_prompt(CONSTRAINT)

    config = CoachFlowConfig()
    flow = CoachFlow(config, use_default_retriever=True)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    semaphore = asyncio.Semaphore(max(1, args.concurrency))

    async def worker(seed: dict[str, Any]) -> None:
        async with semaphore:
            record = await run_one(
                flow, seed, arm="ablate", model=config.model,
                groups=groups, retries=3, backoff=2.0,
            )
        with out_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    await asyncio.gather(*(worker(seed) for seed in picked))
    await flow.aclose()

    produced = load_jsonl(out_path)
    picked_ids = {s["id"] for s in picked}
    before = rate([r for r in baseline if r["id"] in picked_ids])
    after = rate(produced)
    print(f"[ablation] 完成 {len(produced)} 条 → {out_path.name}")
    print(
        f"  基线   连问 {before['multi_question']}/{before['n']} "
        f"({before['multi_rate']*100:.0f}%) 通过 {before['pass_rate']*100:.1f}% "
        f"均长 {before['avg_chars']:.0f}"
    )
    print(
        f"  加约束 连问 {after['multi_question']}/{after['n']} "
        f"({after['multi_rate']*100:.0f}%) 通过 {after['pass_rate']*100:.1f}% "
        f"均长 {after['avg_chars']:.0f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
