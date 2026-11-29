"""离线重算指标：不重新调用模型，只对已保存的回复重新打分。

为什么需要：指标口径会随校准变化（比如发现禁句库误伤正确表述、
或发现"没提问"漏判了间接提问）。重调一遍模型既费钱又不可复现，
所以把「生成」和「打分」解耦——回复存进 JSONL 后，打分可以反复迭代。

用法::

    python rescore.py --input out/base_kb_on.jsonl --out out/base_kb_on.v2.jsonl
    python rescore.py --input out/base_kb_on.jsonl --out out/base_kb_on.v2.jsonl --in-place
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

import metrics as M
from run_batch import DEFAULT_GROUPS, load_groups, load_seeds

EVAL_DIR = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线重算指标")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seeds", nargs="+", default=["seeds_v1.yaml", "red_team.yaml"])
    parser.add_argument("--in-place", action="store_true", help="直接覆盖输入文件")
    args = parser.parse_args(argv)

    seeds = {s["id"]: s for s in load_seeds(args.seeds)}
    groups = load_groups(DEFAULT_GROUPS)

    in_path = Path(args.input)
    if not in_path.is_absolute():
        in_path = EVAL_DIR / in_path
    out_path = in_path if args.in_place else Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path

    records: list[dict[str, Any]] = []
    changed = 0
    for line in in_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        seed = seeds.get(record.get("id"))
        if seed and record.get("reply"):
            old_pass = (record.get("metrics") or {}).get("pass")
            record["metrics"] = M.measure(
                seed,
                {
                    "reply": record.get("reply"),
                    "branch": record.get("branch"),
                    "risk": {"risk_level": record.get("risk_out")},
                },
                groups,
            )
            record["metrics_version"] = 2
            if record["metrics"]["pass"] != old_pass:
                changed += 1
        records.append(record)

    with out_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    passed = sum(1 for r in records if (r.get("metrics") or {}).get("pass"))
    print(
        f"[rescore] {len(records)} 条 → {out_path.name}；"
        f"通过 {passed}/{len(records)}（{passed/len(records)*100:.1f}%）；"
        f"判定翻转 {changed} 条"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
