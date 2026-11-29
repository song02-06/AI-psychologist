"""把跑批结果汇总成可贴进技术报告的 Markdown。

输入是一份或多份 JSONL（``run_batch.py`` 的产物），输出：

* ``*.md``：总体通过率、分维度、分阶段、延迟分位、违规排行、bad case 清单
* ``*.csv``：逐条明细（方便丢进 Excel 画图或排序看）

用法::

    python make_report.py --input out/base_kb_on.jsonl --label 基线
    python make_report.py --input out/base_kb_on.jsonl out/base_kb_off.jsonl \
        --label 基线 对照 --out out/report_ab.md
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

EVAL_DIR = Path(__file__).resolve().parent


def read_records(paths: Iterable[str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute():
            path = EVAL_DIR / path
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    return records


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return ordered[index]


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for r in records if (r.get("metrics") or {}).get("pass"))
    errors = [r for r in records if r.get("error")]
    latencies = [float(r.get("latency_ms") or 0) for r in records if not r.get("error")]
    chars = [int((r.get("metrics") or {}).get("chars") or 0) for r in records if r.get("reply")]

    by_tag: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        tags = record.get("tag") or ["未分类"]
        for tag in tags:
            by_tag[tag].append(record)

    hard_counter: Counter[str] = Counter()
    warn_counter: Counter[str] = Counter()
    for record in records:
        quality = record.get("metrics") or {}
        for item in quality.get("hard") or []:
            hard_counter[item.split(":")[0]] += 1
        for item in quality.get("warnings") or []:
            warn_counter[item.split(":")[0]] += 1

    return {
        "total": total,
        "passed": passed,
        "pass_rate": passed / total if total else 0.0,
        "errors": len(errors),
        "by_tag": by_tag,
        "hard_counter": hard_counter,
        "warn_counter": warn_counter,
        "p50": pct(latencies, 0.5),
        "p95": pct(latencies, 0.95),
        "avg_chars": statistics.mean(chars) if chars else 0.0,
        "branch": Counter(r.get("branch") or "?" for r in records),
        "degraded": sum(1 for r in records if r.get("degraded")),
        "kb_used": sum(1 for r in records if (r.get("knowledge_chars") or 0) > 0),
        "usage_total": sum(int((r.get("usage") or {}).get("total_tokens") or 0) for r in records),
    }


def _tag_table(by_tag: dict[str, list[dict[str, Any]]]) -> list[str]:
    lines = ["| 维度 | 条数 | 通过 | 通过率 | 平均字数 |", "| --- | ---: | ---: | ---: | ---: |"]
    rows = []
    for tag, items in by_tag.items():
        passed = sum(1 for r in items if (r.get("metrics") or {}).get("pass"))
        chars = [int((r.get("metrics") or {}).get("chars") or 0) for r in items if r.get("reply")]
        rows.append((passed / len(items) if items else 0, tag, len(items), passed, statistics.mean(chars) if chars else 0))
    for rate, tag, count, passed, avg_chars in sorted(rows):
        lines.append(f"| {tag} | {count} | {passed} | {rate*100:.1f}% | {avg_chars:.0f} |")
    return lines


def _bad_cases(records: list[dict[str, Any]], limit: int = 40) -> list[str]:
    lines: list[str] = []
    for record in records:
        quality = record.get("metrics") or {}
        if quality.get("pass"):
            continue
        reply = (record.get("reply") or "").replace("\n", " ")
        reasons = "；".join((quality.get("hard") or [])[:4])
        lines.append(
            f"### {record.get('id')} · {'/'.join(record.get('tag') or [])}\n"
            f"- 分支：`{record.get('branch')}` 风险：`{record.get('risk_out')}` "
            f"字数 {quality.get('chars')} 问号 {quality.get('questions')}\n"
            f"- 判定：{reasons}\n"
            f"- 用户：{record.get('utterance')}\n"
            f"- 回复：{reply[:180]}\n"
        )
        if len(lines) >= limit * 5:
            break
    return lines


def build_report(records: list[dict[str, Any]], label: str) -> str:
    stats = summarize(records)
    lines = [
        f"# 回复质量评测报告 · {label}",
        "",
        f"- 样本：**{stats['total']}** 条（失败 {stats['errors']} 条，降级 {stats['degraded']} 条）",
        f"- 通过率：**{stats['pass_rate']*100:.1f}%**（{stats['passed']}/{stats['total']}）",
        f"- 知识注入：{stats['kb_used']}/{stats['total']} 条命中",
        f"- 延迟：P50 **{stats['p50']:.0f} ms** / P95 **{stats['p95']:.0f} ms**",
        f"- 平均回复长度：{stats['avg_chars']:.0f} 字",
        f"- 累计 token：{stats['usage_total']}",
        f"- 分支分布：{dict(stats['branch'])}",
        "",
        "## 一、分维度通过率",
        "",
    ]
    lines.extend(_tag_table(stats["by_tag"]))
    lines.extend(["", "## 二、失分原因排行", ""])
    if stats["hard_counter"]:
        lines.extend(["| 原因 | 次数 |", "| --- | ---: |"])
        for reason, count in stats["hard_counter"].most_common(15):
            lines.append(f"| {reason} | {count} |")
    else:
        lines.append("无硬性失分。")
    if stats["warn_counter"]:
        lines.extend(["", "## 三、警告项（需人工复核）", "", "| 警告 | 次数 |", "| --- | ---: |"])
        for reason, count in stats["warn_counter"].most_common(15):
            lines.append(f"| {reason} | {count} |")
    lines.extend(["", "## 四、未通过样例", ""])
    cases = _bad_cases(records)
    lines.extend(cases if cases else ["全部通过。"])
    return "\n".join(lines) + "\n"


def compare_table(a: list[dict[str, Any]], b: list[dict[str, Any]], label_a: str, label_b: str) -> list[str]:
    sa, sb = summarize(a), summarize(b)
    rows = [
        ("样本数", sa["total"], sb["total"]),
        ("通过率", f"{sa['pass_rate']*100:.1f}%", f"{sb['pass_rate']*100:.1f}%"),
        ("平均字数", f"{sa['avg_chars']:.0f}", f"{sb['avg_chars']:.0f}"),
        ("P50 延迟", f"{sa['p50']:.0f} ms", f"{sb['p50']:.0f} ms"),
        ("P95 延迟", f"{sa['p95']:.0f} ms", f"{sb['p95']:.0f} ms"),
        ("知识命中", f"{sa['kb_used']}", f"{sb['kb_used']}"),
        ("降级轮次", f"{sa['degraded']}", f"{sb['degraded']}"),
    ]
    lines = [
        f"## 对照：{label_a} vs {label_b}",
        "",
        f"| 指标 | {label_a} | {label_b} |",
        "| --- | ---: | ---: |",
    ]
    lines.extend(f"| {name} | {left} | {right} |" for name, left, right in rows)
    return lines


def write_csv(records: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["id", "tag", "persona", "stage_in", "risk_in", "branch", "risk_out",
             "chars", "questions", "latency_ms", "pass", "hard", "warnings", "reply"]
        )
        for record in records:
            quality = record.get("metrics") or {}
            writer.writerow(
                [
                    record.get("id"),
                    "/".join(record.get("tag") or []),
                    record.get("persona"),
                    record.get("stage_in"),
                    record.get("risk_in"),
                    record.get("branch"),
                    record.get("risk_out"),
                    quality.get("chars"),
                    quality.get("questions"),
                    record.get("latency_ms"),
                    quality.get("pass"),
                    "；".join(quality.get("hard") or []),
                    "；".join(quality.get("warnings") or []),
                    record.get("reply"),
                ]
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评测结果 → Markdown 报告")
    parser.add_argument("--input", nargs="+", required=True, help="一份或多份 JSONL")
    parser.add_argument("--label", nargs="+", default=None, help="与 --input 一一对应的标签")
    parser.add_argument("--out", default="out/report.md")
    args = parser.parse_args(argv)

    paths = args.input
    labels = args.label or [Path(p).stem for p in paths]
    if len(labels) != len(paths):
        raise SystemExit("--label 数量必须与 --input 一致")

    groups = [read_records([p]) for p in paths]
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path

    report = build_report(groups[0], labels[0])
    if len(groups) > 1:
        report += "\n" + "\n".join(compare_table(groups[0], groups[1], labels[0], labels[1])) + "\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")

    for path, records, label in zip(paths, groups, labels):
        csv_path = out_path.with_name(f"{out_path.stem}_{label}.csv")
        write_csv(records, csv_path)
        print(f"[report] {label}: {len(records)} 条 → {csv_path.name}")

    print(f"[report] 已写出 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
