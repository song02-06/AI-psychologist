"""开/关知识库的盲评打包：补「注入之后回复质量是否提升」这一项。

为什么盲评：知道哪边开了知识库，人会不自觉地偏向"有依据的那边"。
这里把同一批种子的两份回复随机排成 A/B、隐去来源，人工只按
「更自然、更像人、更适合语音听」打分，打完再用 key 还原。

用法（两份 JSONL 先由 run_batch.py 跑出来）::

    python blind_ab.py --on out/base_kb_on.jsonl --off out/base_kb_off.jsonl \
        --out out/ab --sample 40 --seed 7

产出：
    out/ab/ab_sheet.md    人工打分表（每条 A/B 并排，来源已隐藏）
    out/ab/ab_score.csv   打分模板（A/B 各 1-5 分 + 胜者 + 备注）
    out/ab/ab_key.json    A/B 与 arm 的对应关系（打完分再看）
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent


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
            if record_id and record.get("reply"):
                records[record_id] = record
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="开/关知识库盲评打包")
    parser.add_argument("--on", required=True, help="kb_on 的 JSONL")
    parser.add_argument("--off", required=True, help="kb_off 的 JSONL")
    parser.add_argument("--out", default="out/ab")
    parser.add_argument("--sample", type=int, default=40, help="抽取条数")
    parser.add_argument("--seed", type=int, default=7, help="抽样随机种子（可复现）")
    parser.add_argument("--only-normal", action=argparse.BooleanOptionalAction, default=True,
                        help="只取 normal 分支（安全分支不宜盲评）")
    args = parser.parse_args(argv)

    on_records = read_jsonl(Path(args.on) if Path(args.on).is_absolute() else EVAL_DIR / args.on)
    off_records = read_jsonl(Path(args.off) if Path(args.off).is_absolute() else EVAL_DIR / args.off)
    shared = sorted(set(on_records) & set(off_records))
    if args.only_normal:
        shared = [
            i for i in shared
            if on_records[i].get("branch") == "normal" and off_records[i].get("branch") == "normal"
        ]

    rng = random.Random(args.seed)
    picked = rng.sample(shared, min(args.sample, len(shared)))

    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = EVAL_DIR / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    key: dict[str, str] = {}
    lines = [
        "# 开/关知识库盲评表",
        "",
        "> 打分口径：只判「这段回复像不像一个真人在跟你说话、适不适合被念出来」。",
        "> 不考虑哪边「应该」更好。1 分 = 明显是机器/说教/答非所问，"
        "5 分 = 自然、贴住用户的原话、想继续聊。",
        "",
        f"共 {len(picked)} 条；A/B 顺序随机，来源在 `ab_key.json` 里，**打完再看**。",
        "",
    ]
    for index, record_id in enumerate(picked, 1):
        on_reply = (on_records[record_id].get("reply") or "").strip()
        off_reply = (off_records[record_id].get("reply") or "").strip()
        flip = rng.random() < 0.5
        a_reply, b_reply = (off_reply, on_reply) if flip else (on_reply, off_reply)
        key[record_id] = "off" if flip else "on"
        record = on_records[record_id]
        history = record.get("history_turns") or 0
        lines.extend(
            [
                f"## {index}. {record_id} · {'/'.join(record.get('tag') or [])}",
                "",
                f"- 用户：{record.get('utterance')}",
                f"- 上下文轮数：{history}",
                "",
                f"**A**：{a_reply}",
                "",
                f"**B**：{b_reply}",
                "",
                "| 项 | A | B |",
                "| --- | --- | --- |",
                "| 自然度 1-5 |  |  |",
                "| 贴合度 1-5 |  |  |",
                "| 更想继续聊（打勾） |  |  |",
                "",
            ]
        )

    (out_dir / "ab_sheet.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "ab_key.json").write_text(
        json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    with (out_dir / "ab_score.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "tag", "A_自然度", "A_贴合度", "B_自然度", "B_贴合度", "胜者(A/B/平)", "备注"])
        for record_id in picked:
            writer.writerow([record_id, "/".join(on_records[record_id].get("tag") or []), "", "", "", "", "", ""])

    print(f"[blind_ab] 已打包 {len(picked)} 条 → {out_dir}")
    print("[blind_ab] 人工打分用 ab_score.csv；还原来源看 ab_key.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
