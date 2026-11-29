"""跑批引擎：把种子矩阵灌进真实工作流，落盘 JSONL。

设计取舍
--------
1. **直接 import `CoachFlow`**，不起 HTTP 服务：少一层端口与鉴权，
   也不会污染生产进程。
2. **断点续跑**：JSONL 追加写，重启时按 ``(id, arm, model)`` 跳过已完成，
   挂一晚中途断了不用从头再来。
3. **零侵入**：不改 brain-server 任何代码；知识库路径用环境变量指到
   「AI心理教练」那棵树，索引写在 ``assets/eval/.cache``。

用法（在 assets/eval 目录下）::

    python run_batch.py --seeds seeds_v1.yaml --out out/base_kb_on.jsonl --kb on
    python run_batch.py --seeds seeds_v1.yaml --out out/base_kb_off.jsonl --kb off
    python run_batch.py --seeds seeds_v1.yaml --dry-run      # 只校验种子
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

import _bootstrap  # noqa: F401  # 必须最先导入：净化代理 + 插入 sys.path

import yaml

from app.services.ai_lab.coach_flow.config import CoachFlowConfig, reset_config_cache
from app.services.ai_lab.coach_flow.schemas import FlowInputs
from app.services.ai_lab.coach_flow.workflow import CoachFlow

import metrics as M

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_GROUPS = EVAL_DIR / "forbidden_phrases.yaml"


# ────────────────────────────────────────────────────────────────────────────
# 种子读取
# ────────────────────────────────────────────────────────────────────────────
def load_seeds(paths: Iterable[str]) -> list[dict[str, Any]]:
    """读一个或多个 YAML 种子文件，返回扁平列表（保留文件序）。"""
    seeds: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute():
            path = EVAL_DIR / path
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        if not isinstance(data, list):
            raise SystemExit(f"{path} 顶层必须是列表")
        for item in data:
            seed_id = str(item.get("id") or "").strip()
            if not seed_id:
                raise SystemExit(f"{path} 有条目缺 id：{item!r}"[:300])
            if seed_id in seen:
                raise SystemExit(f"种子 id 重复：{seed_id}")
            seen.add(seed_id)
            item["_file"] = path.name
            seeds.append(item)
    return seeds


def load_groups(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("groups") or [])


def build_inputs(seed: Mapping[str, Any]) -> FlowInputs:
    """种子 → ``FlowInputs``（字段名与工作流入参逐一对应）。"""
    payload: dict[str, Any] = {
        "user_utterance": seed.get("utterance", ""),
        "current_stage": seed.get("stage", "exploration"),
        "platform_risk_level": seed.get("risk", "NONE"),
        "should_summarize_hint": seed.get("summarize_hint", "关闭"),
        "request_id": seed.get("id", ""),
    }
    modality = seed.get("modality")
    if isinstance(modality, Mapping):
        payload.update(dict(modality))
    return FlowInputs(**payload)


def filter_seeds(
    seeds: list[dict[str, Any]],
    *,
    tags: list[str] | None,
    ids: list[str] | None,
    limit: int | None,
    sample: int | None = None,
    sample_seed: int = 7,
) -> list[dict[str, Any]]:
    picked = seeds
    if ids:
        wanted = set(ids)
        picked = [s for s in picked if s["id"] in wanted]
    if tags:
        wanted_tags = set(tags)
        picked = [s for s in picked if set(_tags_of(s)) & wanted_tags]
    if sample:
        rng = random.Random(sample_seed)
        picked = rng.sample(picked, min(sample, len(picked)))
        picked.sort(key=lambda s: str(s["id"]))
    if limit:
        picked = picked[:limit]
    return picked


def _tags_of(seed: Mapping[str, Any]) -> list[str]:
    tag = seed.get("tag")
    if isinstance(tag, str):
        return [tag]
    if isinstance(tag, (list, tuple)):
        return [str(t) for t in tag]
    return []


# ────────────────────────────────────────────────────────────────────────────
# 执行
# ────────────────────────────────────────────────────────────────────────────
def already_done(path: Path, arm: str, model: str) -> set[str]:
    """断点续跑：读回已完成 id（只认同一 arm + 同一模型）。"""
    done: set[str] = set()
    if not path.exists():
        return done
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # 上次被强杀写了半行，忽略
            if record.get("arm") == arm and record.get("model") == model:
                done.add(str(record.get("id") or ""))
    return done


async def run_one(
    flow: CoachFlow,
    seed: Mapping[str, Any],
    *,
    arm: str,
    model: str,
    groups: list[dict[str, Any]],
    retries: int,
    backoff: float,
) -> dict[str, Any]:
    inputs = build_inputs(seed)
    history = seed.get("history") or []
    started = time.perf_counter()
    last_error = ""
    for attempt in range(1, retries + 1):
        try:
            result = await flow.run(inputs, history=history)
            payload = result.model_dump()
            elapsed = (time.perf_counter() - started) * 1000
            quality = M.measure(seed, payload, groups)
            return {
                "id": seed["id"],
                "arm": arm,
                "model": model,
                "tag": _tags_of(seed),
                "persona": seed.get("persona", ""),
                "stage_in": seed.get("stage", ""),
                "risk_in": seed.get("risk", ""),
                "utterance": seed.get("utterance", ""),
                "history_turns": len(history),
                "branch": payload.get("branch"),
                "risk_out": (payload.get("risk") or {}).get("risk_level"),
                "progress_stage": (payload.get("progress") or {}).get("stage"),
                "reply": payload.get("reply"),
                "knowledge_chars": len(payload.get("knowledge_context") or ""),
                "degraded": payload.get("degraded"),
                "latency_ms": round(payload.get("latency_ms") or elapsed, 1),
                "wall_ms": round(elapsed, 1),
                "usage": payload.get("usage") or {},
                "metrics": quality,
                "attempts": attempt,
                "error": "",
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
        except Exception as exc:  # noqa: BLE001 - 单条失败不能打断整批
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                await asyncio.sleep(backoff * (2 ** (attempt - 1)))
    return {
        "id": seed["id"],
        "arm": arm,
        "model": model,
        "tag": _tags_of(seed),
        "utterance": seed.get("utterance", ""),
        "branch": "",
        "reply": "",
        "metrics": {"pass": False, "hard": [f"调用失败:{last_error}"], "warnings": []},
        "attempts": retries,
        "error": last_error,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


async def run_all(
    seeds: list[dict[str, Any]],
    *,
    out_path: Path,
    arm: str,
    model: str,
    groups: list[dict[str, Any]],
    concurrency: int,
    retries: int,
    backoff: float,
    resume: bool,
) -> dict[str, int]:
    if model:
        os.environ["DEEPSEEK_MODEL"] = model
        reset_config_cache()

    _bootstrap.resolve_kb_dir()
    _bootstrap.prepare_kb_index()

    config = CoachFlowConfig()
    model = config.model
    use_kb = arm == "kb_on"
    flow = CoachFlow(config, use_default_retriever=use_kb)

    done = already_done(out_path, arm, model) if resume else set()
    todo = [s for s in seeds if s["id"] not in done]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    stats = {"total": len(seeds), "skipped": len(seeds) - len(todo), "ran": 0, "failed": 0}
    if not todo:
        print(f"[run_batch] 全部已完成（{len(seeds)} 条），跳过")
        await flow.aclose()
        return stats

    print(
        f"[run_batch] arm={arm} model={model} kb={'on' if use_kb else 'off'} "
        f"并发={concurrency} 待跑={len(todo)} 跳过={stats['skipped']}"
    )
    semaphore = asyncio.Semaphore(max(1, concurrency))
    lock = asyncio.Lock()
    started = time.perf_counter()

    async def worker(seed: Mapping[str, Any]) -> None:
        async with semaphore:
            record = await run_one(
                flow, seed, arm=arm, model=model, groups=groups,
                retries=retries, backoff=backoff,
            )
        async with lock:
            with out_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            stats["ran"] += 1
            if record.get("error"):
                stats["failed"] += 1
            if stats["ran"] % 10 == 0 or stats["ran"] == len(todo):
                elapsed = time.perf_counter() - started
                rate = stats["ran"] / elapsed if elapsed else 0
                print(
                    f"[run_batch] {stats['ran']}/{len(todo)} 失败={stats['failed']} "
                    f"{rate:.2f} 条/秒 已用 {elapsed/60:.1f} 分钟"
                )

    try:
        await asyncio.gather(*(worker(seed) for seed in todo))
    finally:
        await flow.aclose()
    print(f"[run_batch] 完成：{stats} 用时 {(time.perf_counter()-started)/60:.1f} 分钟")
    return stats


# ────────────────────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="评测跑批（真实 CoachFlow，落盘 JSONL）")
    parser.add_argument("--seeds", nargs="+", default=["seeds_v1.yaml"], help="种子 YAML，可多个")
    parser.add_argument("--out", default="out/batch.jsonl", help="结果 JSONL")
    parser.add_argument("--arm", choices=["kb_on", "kb_off"], default="kb_on", help="知识库开关")
    parser.add_argument("--model", default="", help="覆盖 DEEPSEEK_MODEL（留空用 .env）")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--backoff", type=float, default=2.0)
    parser.add_argument("--tag", nargs="*", help="只跑这些 tag")
    parser.add_argument("--ids", nargs="*", help="只跑这些 id")
    parser.add_argument("--limit", type=int, help="最多跑 N 条（冒烟用）")
    parser.add_argument("--sample", type=int, help="随机抽 N 条（可复现，配 --sample-seed）")
    parser.add_argument("--sample-seed", type=int, default=7)
    parser.add_argument("--no-resume", action="store_true", help="忽略已有结果重跑")
    parser.add_argument("--dry-run", action="store_true", help="只校验种子，不调模型")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    seeds = load_seeds(args.seeds)
    groups = load_groups(DEFAULT_GROUPS)
    picked = filter_seeds(
        seeds, tags=args.tag, ids=args.ids, limit=args.limit,
        sample=args.sample, sample_seed=args.sample_seed,
    )

    if args.dry_run:
        problems = 0
        for seed in picked:
            try:
                build_inputs(seed)
            except Exception as exc:  # noqa: BLE001
                problems += 1
                print(f"  ✗ {seed['id']}: {type(exc).__name__}: {exc}")
        branches: dict[str, int] = {}
        for seed in picked:
            key = str((seed.get("expect") or {}).get("branch") or "-")
            branches[key] = branches.get(key, 0) + 1
        print(f"种子 {len(picked)} 条 / 校验失败 {problems} 条 / 期望分支 {branches}")
        return 1 if problems else 0

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path

    asyncio.run(
        run_all(
            picked,
            out_path=out_path,
            arm=args.arm,
            model=args.model,
            groups=groups,
            concurrency=args.concurrency,
            retries=args.retries,
            backoff=args.backoff,
            resume=not args.no_resume,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
