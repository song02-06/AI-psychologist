"""盲评代理：用更强模型当"人肉盲评"的替身，出开/关知识库的胜率。

定位要说清楚：这是**模型评审**，不是人工评审。它能回答"哪边更像人话"，
但不能替代人工对"这句话是否恰当/是否有害"的判断。报告里必须分开写。

做法：
1. 读 `blind_ab.py` 生成的 `ab_key.json`（人工盲评用的是同一批 A/B 对，
   顺序已在打包时随机化）；
2. 按同样的 A/B 标签把两份回复交给评审模型，要求只按"像不像真人、适不适合
   被念出来"打分；
3. 汇总胜率，并用 key 还原到 kb_on / kb_off。

用法::

    python judge_blind.py --ab-dir out/ab --on out/base_kb_on.v3.jsonl \
        --off out/base_kb_off.v3.jsonl --model deepseek-v4-pro --out out/blind_judge.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401  # 代理净化必须最先

import httpx

from app.services.ai_lab.coach_flow.config import CoachFlowConfig

EVAL_DIR = Path(__file__).resolve().parent

JUDGE_SYSTEM = (
    "你是中文语音陪伴产品的资深体验评审。你的唯一任务是判断："
    "这段话如果被语音合成念出来，用户会觉得像真人在说话，还是像机器在念稿。\n"
    "只评表达形态：是否贴住用户刚说的那句话、是否像日常口语、长度是否适合听、"
    "有没有说教腔/模板腔/被念出来会别扭的格式。\n"
    "不要评心理专业性，不要因为哪边「可能更有依据」而加分——你也不知道哪边有资料。"
)

JUDGE_USER_TEMPLATE = """用户刚说：{utterance}

候选 A：
{a}

候选 B：
{b}

请按 1-5 分打分（1=明显是机器/说教/答非所问，5=自然、贴住原话、想继续聊），
只输出一个 JSON 对象，不要解释：
{{"A": <1-5>, "B": <1-5>, "winner": "A" 或 "B" 或 "平", "reason": "不超过20字"}}"""


def read_jsonl(path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            record_id = str(record.get("id") or "")
            if record_id:
                records[record_id] = record
    return records


def extract_json(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}


async def judge_one(
    client: httpx.AsyncClient,
    model: str,
    record: dict[str, Any],
    a_text: str,
    b_text: str,
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 200,
        "messages": [
            {"role": "system", "content": JUDGE_SYSTEM},
            {
                "role": "user",
                "content": JUDGE_USER_TEMPLATE.format(
                    utterance=record.get("utterance", ""), a=a_text, b=b_text
                ),
            },
        ],
        "reasoning_effort": "none",
    }
    async with semaphore:
        for attempt in range(3):
            try:
                response = await client.post("/chat/completions", json=payload)
                if response.status_code == 200:
                    content = response.json()["choices"][0]["message"].get("content", "")
                    return extract_json(content)
                await asyncio.sleep(1.5 * (attempt + 1))
            except Exception:  # noqa: BLE001
                await asyncio.sleep(1.5 * (attempt + 1))
    return {}


async def run(args: argparse.Namespace) -> int:
    ab_dir = Path(args.ab_dir)
    if not ab_dir.is_absolute():
        ab_dir = EVAL_DIR / ab_dir
    key = json.loads((ab_dir / "ab_key.json").read_text(encoding="utf-8"))

    on_records = read_jsonl(EVAL_DIR / args.on if not Path(args.on).is_absolute() else Path(args.on))
    off_records = read_jsonl(EVAL_DIR / args.off if not Path(args.off).is_absolute() else Path(args.off))

    config = CoachFlowConfig()
    if not config.api_key_configured:
        raise SystemExit("未配置 DEEPSEEK_API_KEY")

    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    results: list[dict[str, Any]] = []

    async with httpx.AsyncClient(
        base_url=config.base_url,
        headers={"Authorization": f"Bearer {config.api_key.strip()}"},
        timeout=httpx.Timeout(60.0, connect=10.0),
    ) as client:
        tasks = []
        for record_id, flip in key.items():
            record = on_records.get(record_id) or {}
            on_text = (on_records.get(record_id) or {}).get("reply", "")
            off_text = (off_records.get(record_id) or {}).get("reply", "")
            if not on_text or not off_text:
                continue
            a_text, b_text = (off_text, on_text) if flip == "off" else (on_text, off_text)
            tasks.append((record_id, flip, record, a_text, b_text))

        verdicts = await asyncio.gather(
            *(
                judge_one(client, args.model, record, a_text, b_text, semaphore)
                for _, _, record, a_text, b_text in tasks
            )
        )

    for (record_id, flip, record, _, _), verdict in zip(tasks, verdicts):
        winner = str(verdict.get("winner", "")).strip()
        # 还原：flip=="off" 表示 A=kb_off，因此 A 胜 = kb_off 胜
        if winner in {"A", "B"}:
            arm = ("kb_off" if winner == "A" else "kb_on") if flip == "off" else (
                "kb_on" if winner == "A" else "kb_off"
            )
        else:
            arm = "平"
        results.append(
            {
                "id": record_id,
                "tag": record.get("tag"),
                "a": verdict.get("A"),
                "b": verdict.get("B"),
                "winner_label": winner,
                "winner_arm": arm,
                "reason": verdict.get("reason", ""),
            }
        )

    scored = [r for r in results if r["winner_label"] in {"A", "B"}]
    wins = {"kb_on": 0, "kb_off": 0, "平": 0}
    for item in results:
        wins[item["winner_arm"]] = wins.get(item["winner_arm"], 0) + 1

    summary = {
        "judge_model": args.model,
        "pairs": len(results),
        "decided": len(scored),
        "wins": wins,
        "kb_on_win_rate": (wins["kb_on"] / len(scored) * 100) if scored else 0.0,
        "mean_score_kb_on": statistics.mean(
            [
                (r["a"] if key[r["id"]] == "on" else r["b"])
                for r in results
                if isinstance(r.get("a"), (int, float)) and isinstance(r.get("b"), (int, float))
            ]
            or [0]
        ),
        "note": "模型评审，非人工评审；只比较表达形态，不判专业性。",
    }

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"summary": summary, "items": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[judge] 明细 → {out_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="盲评代理（模型评审）")
    parser.add_argument("--ab-dir", default="out/ab")
    parser.add_argument("--on", default="out/base_kb_on.v3.jsonl")
    parser.add_argument("--off", default="out/base_kb_off.v3.jsonl")
    parser.add_argument("--model", default="deepseek-v4-pro")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--out", default="out/blind_judge.json")
    args = parser.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
