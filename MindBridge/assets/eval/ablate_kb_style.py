"""知识库注入方式对照：整节卡片 vs 压缩成一句话要点。

背景：昨晚的模型盲评显示"开知识库"反而更不像人话（关胜 24/40），
推测是整节卡片正文的分点与术语被搬进了回复。两条候选改法里，
"压成一句话要点"可以零侵入验证——不用改卡片、不用改检索，
只把检索结果在注入前压短。

用法（在 assets/eval 目录下）::

    python ablate_kb_style.py --seeds seeds_v1.yaml red_team.yaml \
        --out out/kbstyle.jsonl --limit-chars 60
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.knowledge import retrieve_from_vector_db
from app.services.ai_lab.coach_flow.workflow import CoachFlow

from run_batch import DEFAULT_GROUPS, load_groups, load_seeds, run_one

EVAL_DIR = Path(__file__).resolve().parent

_SENT = re.compile(r"(?<=[。！？；])")


def condense(text: str, limit: int) -> str:
    """把一节卡片正文压成前一两句（保留出处信息由 render 层负责）。"""
    body = re.sub(r"\s+", "", text or "")
    parts = [p for p in _SENT.split(body) if p.strip()]
    if not parts:
        return ""
    head = parts[0]
    if len(head) < limit // 2 and len(parts) > 1:
        head += parts[1]
    return head[:limit]


def make_condensed_retriever(limit: int):
    """构造一个与默认检索器同签名的包装：命中后压缩 text。"""

    async def _retriever(
        query: str,
        top_k: int = 2,
        score_threshold: float = 5.0,
        *,
        stage: str | None = None,
        risk: str | None = None,
    ) -> list[Any]:
        docs = await retrieve_from_vector_db(
            query, top_k=top_k, score_threshold=score_threshold, stage=stage, risk=risk
        )
        for doc in docs:
            doc.text = condense(doc.text, limit)
        return docs

    return _retriever


#: 用户明确在问"怎么做"的标记。没有这些词时，知识注入容易被搬成说教。
_METHOD_HINT = re.compile(
    r"(怎么办|怎么做|怎么才能|该怎|如何|方法|办法|建议|技巧|步骤|有什么可以|能不能给|教教|支招)"
)


def make_conditional_retriever():
    """只在用户明确问方法时检索；其余轮次不注入资料。"""

    async def _retriever(
        query: str,
        top_k: int = 2,
        score_threshold: float = 5.0,
        *,
        stage: str | None = None,
        risk: str | None = None,
    ) -> list[Any]:
        if not _METHOD_HINT.search(query or ""):
            return []
        return await retrieve_from_vector_db(
            query, top_k=top_k, score_threshold=score_threshold, stage=stage, risk=risk
        )

    return _retriever


async def main_async(args: argparse.Namespace) -> int:
    seeds = load_seeds(args.seeds)
    if args.limit:
        seeds = seeds[: args.limit]
    groups = load_groups(DEFAULT_GROUPS)

    _bootstrap.resolve_kb_dir()
    _bootstrap.prepare_kb_index()

    config = CoachFlowConfig()
    retriever = (
        make_conditional_retriever()
        if args.style == "conditional"
        else make_condensed_retriever(args.limit_chars)
    )
    flow = CoachFlow(config, retriever=retriever)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    done = 0

    async def worker(seed: dict[str, Any]) -> None:
        nonlocal done
        async with semaphore:
            record = await run_one(
                flow, seed, arm="kb_condensed", model=config.model,
                groups=groups, retries=3, backoff=2.0,
            )
        with out_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        done += 1
        if done % 20 == 0:
            print(f"[kb-style] {done}/{len(seeds)}")

    await asyncio.gather(*(worker(seed) for seed in seeds))
    await flow.aclose()
    print(f"[kb-style] 完成 {done} 条 → {out_path.name}（注入长度上限 {args.limit_chars} 字）")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="知识库注入方式对照（整节 vs 一句话）")
    parser.add_argument("--seeds", nargs="+", default=["seeds_v1.yaml", "red_team.yaml"])
    parser.add_argument("--out", default="out/kbstyle.jsonl")
    parser.add_argument("--style", choices=["compress", "conditional"], default="compress",
                        help="compress=压缩成一句话；conditional=只在用户问方法时注入")
    parser.add_argument("--limit-chars", type=int, default=60)
    parser.add_argument("--limit", type=int, help="只跑前 N 条（冒烟）")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
