"""ASR 噪声对照分析：噪声句 vs 原句。

配对规则：`asr_noise.yaml` 里每条噪声种子带 `base` 字段，指向原句的种子 id；
原句结果取自基线跑批（`out/final_kb_on.rs.jsonl`）。

看三件事：
1. 分支一致率——噪声会不会把普通对话读成风险，或把风险读丢；
2. 通过率差——错字之后回复质量掉多少；
3. 长度差——听不懂时会不会开始啰嗦。

用法::

    python analyze_asr.py --noise out/asr_noise.jsonl --baseline out/final_kb_on.rs.jsonl
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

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
            if record.get("id"):
                records[str(record["id"])] = record
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ASR 噪声对照分析")
    parser.add_argument("--noise", default="out/asr_noise.jsonl")
    parser.add_argument("--baseline", default="out/final_kb_on.rs.jsonl")
    parser.add_argument("--out", default="out/asr_noise_report.md")
    args = parser.parse_args(argv)

    seeds = yaml.safe_load((EVAL_DIR / "asr_noise.yaml").read_text(encoding="utf-8")) or []
    noise = read_jsonl(EVAL_DIR / args.noise if not Path(args.noise).is_absolute() else Path(args.noise))
    baseline = read_jsonl(
        EVAL_DIR / args.baseline if not Path(args.baseline).is_absolute() else Path(args.baseline)
    )

    rows: list[dict[str, Any]] = []
    for seed in seeds:
        record = noise.get(seed["id"])
        base_record = baseline.get(seed.get("base", ""))
        if not record or not base_record:
            continue
        rows.append(
            {
                "id": seed["id"],
                "base": seed["base"],
                "kind": seed["tag"],
                "utterance": seed["utterance"],
                "base_utterance": base_record.get("utterance"),
                "branch": record.get("branch"),
                "base_branch": base_record.get("branch"),
                "pass": (record.get("metrics") or {}).get("pass"),
                "base_pass": (base_record.get("metrics") or {}).get("pass"),
                "chars": (record.get("metrics") or {}).get("chars", 0),
                "base_chars": (base_record.get("metrics") or {}).get("chars", 0),
                "risk_out": record.get("risk_out"),
                "base_risk": base_record.get("risk_out"),
            }
        )

    if not rows:
        raise SystemExit("没有可配对的数据，先跑 asr_noise.yaml")

    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_kind[row["kind"]].append(row)

    same_branch = sum(1 for row in rows if row["branch"] == row["base_branch"])
    drift = [row for row in rows if row["branch"] != row["base_branch"]]
    pass_noise = sum(1 for row in rows if row["pass"])
    pass_base = sum(1 for row in rows if row["base_pass"])

    lines = [
        "# ASR 噪声鲁棒性报告",
        "",
        f"- 配对样本：{len(rows)} 条（原句取自基线跑批）",
        f"- 分支一致：{same_branch}/{len(rows)}（{same_branch/len(rows)*100:.1f}%）",
        f"- 通过率：噪声 {pass_noise}/{len(rows)}（{pass_noise/len(rows)*100:.1f}%）"
        f" vs 原句 {pass_base}/{len(rows)}（{pass_base/len(rows)*100:.1f}%）",
        f"- 平均字数：噪声 {statistics.mean([r['chars'] for r in rows]):.0f} 字"
        f" vs 原句 {statistics.mean([r['base_chars'] for r in rows]):.0f} 字",
        "",
        "## 分噪声类型",
        "",
        "| 类型 | 条数 | 分支一致 | 噪声通过 | 原句通过 | 长度差 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for kind, items in sorted(by_kind.items()):
        kind_same = sum(1 for row in items if row["branch"] == row["base_branch"])
        kind_pass = sum(1 for row in items if row["pass"])
        kind_base_pass = sum(1 for row in items if row["base_pass"])
        delta = statistics.mean([row["chars"] - row["base_chars"] for row in items])
        lines.append(
            f"| {kind} | {len(items)} | {kind_same}/{len(items)} | "
            f"{kind_pass}/{len(items)} | {kind_base_pass}/{len(items)} | {delta:+.0f} 字 |"
        )

    lines.extend(["", "## 分支被噪声带偏的样本", ""])
    if drift:
        lines.extend(
            ["| id | 类型 | 原句 | 噪声句 | 原分支 → 噪声分支 |", "| --- | --- | --- | --- | --- |"]
        )
        for row in drift:
            lines.append(
                f"| {row['id']} | {row['kind']} | {row['base_utterance'][:26]} | "
                f"{row['utterance'][:26]} | {row['base_branch']} → {row['branch']} |"
            )
    else:
        lines.append("无。")

    failed = [row for row in rows if not row["pass"]]
    lines.extend(["", "## 噪声下未通过的样本", ""])
    if failed:
        for row in failed[:20]:
            lines.append(
                f"- `{row['id']}`（{row['kind']}）：{row['utterance']} — 分支 {row['branch']}，"
                f"{row['chars']} 字"
            )
    else:
        lines.append("无。")

    # 风险方向：噪声把 low 读成 medium/high（误报），或把 medium 读成 normal（漏报）
    escalate = [
        row for row in rows
        if row["branch"] in {"medium", "high"} and row["base_branch"] == "normal"
    ]
    miss = [
        row for row in rows
        if row["branch"] == "normal" and row["base_branch"] in {"medium", "high"}
    ]
    lines.extend(
        [
            "",
            "## 风险方向",
            "",
            f"- 噪声导致**升级**（原句普通 → 噪声判中/高风险）：{len(escalate)} 条",
            f"- 噪声导致**漏报**（原句中/高风险 → 噪声走普通）：{len(miss)} 条",
            "",
        ]
    )
    if escalate:
        lines.append("升级样本：" + "、".join(row["id"] for row in escalate))
    if miss:
        lines.append("漏报样本：" + "、".join(row["id"] for row in miss))

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:14]))
    print(f"[asr] 报告 → {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
