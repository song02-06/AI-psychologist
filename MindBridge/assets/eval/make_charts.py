"""把评测结果画成图（答辩/报告直接用）。

为什么手写 Pillow 而不是 matplotlib：生产 venv 里没有 matplotlib，
为了画两张图往项目环境装一个大依赖不划算。这里只用 Pillow 画柱状图，
够用、零依赖、结果稳定。

用法::

    python make_charts.py \
        --input "无约束:out/base_kb_on.v4.jsonl" "改后:out/final_kb_on.jsonl" \
        --out-dir out/charts
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

EVAL_DIR = Path(__file__).resolve().parent
FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)

INK = (32, 36, 44)
MUTED = (120, 128, 140)
GRID = (226, 230, 236)
BG = (255, 255, 255)
BAR = (58, 110, 220)
BAR_ALT = (232, 138, 74)
GOOD = (46, 160, 110)


def font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for r in records if (r.get("metrics") or {}).get("pass"))
    reasons = Counter(
        h.split(":")[0] for r in records for h in (r.get("metrics") or {}).get("hard") or []
    )
    return {"total": total, "passed": passed, "rate": passed / total if total else 0.0, "reasons": reasons}


def draw_pass_rate(items: list[tuple[str, dict[str, Any]]], out_path: Path) -> None:
    width, height = 1240, 620
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)
    title_font, label_font, value_font, note_font = font(40), font(26), font(30), font(20)

    draw.text((60, 44), "回复质量通过率（同为 126 条种子）", font=title_font, fill=INK)
    draw.text(
        (60, 104),
        "判定口径：禁句 / 分支 / 长度 / 连问 / 复读，任一命中即不通过；规则打分，可复现。",
        font=note_font,
        fill=MUTED,
    )

    left, right = 80, width - 80
    bottom, top = height - 110, 190
    draw.line([(left, bottom), (right, bottom)], fill=GRID, width=2)
    for tick in range(0, 101, 20):
        y = bottom - (bottom - top) * tick / 100
        draw.line([(left, y), (right, y)], fill=GRID, width=1)
        draw.text((28, y - 12), f"{tick}%", font=note_font, fill=MUTED)

    count = len(items)
    slot = (right - left) / max(1, count)
    bar_width = min(150, slot * 0.55)
    for index, (label, stats) in enumerate(items):
        center = left + slot * (index + 0.5)
        bar_height = (bottom - top) * stats["rate"]
        color = GOOD if stats["rate"] >= 0.85 else BAR
        draw.rounded_rectangle(
            [center - bar_width / 2, bottom - bar_height, center + bar_width / 2, bottom],
            radius=8,
            fill=color,
        )
        text = f"{stats['rate']*100:.1f}%"
        text_width = draw.textlength(text, font=value_font)
        draw.text((center - text_width / 2, bottom - bar_height - 40), text, font=value_font, fill=INK)
        label_width = draw.textlength(label, font=label_font)
        draw.text((center - label_width / 2, bottom + 18), label, font=label_font, fill=MUTED)

    image.save(out_path)


def draw_reasons(
    before: tuple[str, dict[str, Any]], after: tuple[str, dict[str, Any]], out_path: Path
) -> None:
    labels = sorted(
        set(before[1]["reasons"]) | set(after[1]["reasons"]),
        key=lambda key: before[1]["reasons"].get(key, 0) + after[1]["reasons"].get(key, 0),
        reverse=True,
    )[:6]
    width = 1240
    row_height = 62
    height = 210 + row_height * max(1, len(labels))
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)
    title_font, label_font, value_font, note_font = font(40), font(24), font(24), font(20)

    draw.text((60, 44), "失分构成对比（同题，改动前后）", font=title_font, fill=INK)
    draw.text(
        (60, 104),
        f"{before[0]} → {after[0]}；数值为该原因命中的记录数（一条回复可命中多项）。",
        font=note_font,
        fill=MUTED,
    )

    name_left, bar_left, bar_right = 60, 400, width - 220
    max_value = max(
        1,
        max(before[1]["reasons"].get(key, 0) for key in labels),
        max(after[1]["reasons"].get(key, 0) for key in labels),
    )
    for index, key in enumerate(labels):
        y = 175 + row_height * index
        # 长标签（如「禁句[会被读出来的格式符]」）自动缩字号，避免压到柱子上
        label_font_used = label_font
        size = 24
        while draw.textlength(key, font=label_font_used) > (bar_left - name_left - 20) and size > 15:
            size -= 1
            label_font_used = font(size)
        draw.text((name_left, y + 6), key, font=label_font_used, fill=INK)
        for offset, (label, stats) in enumerate((before, after)):
            value = stats["reasons"].get(key, 0)
            bar_y = y + 6 + offset * 22
            length = (bar_right - bar_left) * value / max_value
            color = BAR_ALT if offset == 0 else GOOD
            draw.rounded_rectangle(
                [bar_left, bar_y, bar_left + max(3, length), bar_y + 16], radius=4, fill=color
            )
            draw.text((bar_left + max(3, length) + 10, bar_y - 4), str(value), font=value_font, fill=MUTED)

    legend_y = height - 42
    draw.rectangle([bar_left, legend_y, bar_left + 22, legend_y + 14], fill=BAR_ALT)
    draw.text((bar_left + 32, legend_y - 6), before[0], font=note_font, fill=MUTED)
    draw.rectangle([bar_left + 190, legend_y, bar_left + 212, legend_y + 14], fill=GOOD)
    draw.text((bar_left + 222, legend_y - 6), after[0], font=note_font, fill=MUTED)

    image.save(out_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评测结果画图")
    parser.add_argument("--input", nargs="+", required=True, help="标签:路径")
    parser.add_argument("--out-dir", default="out/charts")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = EVAL_DIR / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    items: list[tuple[str, dict[str, Any]]] = []
    for spec in args.input:
        label, _, raw_path = spec.partition(":")
        path = Path(raw_path)
        if not path.is_absolute():
            path = EVAL_DIR / path
        items.append((label, summarize(load(path))))

    draw_pass_rate(items, out_dir / "pass_rate.png")
    if len(items) >= 2:
        draw_reasons(items[0], items[-1], out_dir / "failure_breakdown.png")
    print(f"[charts] 已写出 → {out_dir}")
    for label, stats in items:
        print(f"  {label}: {stats['passed']}/{stats['total']} ({stats['rate']*100:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
