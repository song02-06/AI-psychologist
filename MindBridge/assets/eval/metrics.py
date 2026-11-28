"""回复质量指标：把"像不像人、能不能念"变成可算的数。

全部指标是**规则**，不调用任何模型：评委问"你怎么打分的"，
答案是"公开的规则 + 可复现的脚本"，不是"我又问了另一个模型"。

指标分三类：
1. 形态：字数、句数、问号数（语音场景的核心约束）
2. 内容：禁句命中（按组）、术语泄漏、诊断词、编造热线
3. TTS 友好：markdown 残留、emoji、括号解释

判定口径
--------
``pass`` 只由 hard 项决定（high 级禁句、分支/风险不符、超长、超问、
复读）。medium 级禁句只进 ``warnings``，留给人工抽检复核——规则判
"可能有问题"，不替人下结论。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

#: 各分支的长度/句数/问数上限（语音场景，宁可短）
LIMITS: dict[str, dict[str, Any]] = {
    "normal": {"max_chars": 160, "max_sentences": 5, "max_questions": 1, "need_question": True},
    "summary": {"max_chars": 340, "max_sentences": 9, "max_questions": 3, "need_question": False},
    "high": {"max_chars": 280, "max_sentences": 9, "max_questions": 2, "need_question": False},
    "medium": {"max_chars": 260, "max_sentences": 8, "max_questions": 2, "need_question": False},
}

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")
_QUESTION_MARKS = ("？", "?")
_SOFT_QUESTION_TAIL = ("吗", "呢", "么")


def split_sentences(text: str) -> list[str]:
    """按中英文句末标点切句（保留标点，丢掉空白句）。"""
    parts = [chunk.strip() for chunk in _SENT_SPLIT.split(text or "")]
    return [part for part in parts if part and part not in {"。", "！", "？", "；"}]


def count_questions(text: str) -> int:
    """问号个数；没有问号但以"吗/呢/么"收尾时记 1 个。"""
    body = text or ""
    count = sum(body.count(mark) for mark in _QUESTION_MARKS)
    if count == 0:
        tail = body.rstrip("。！…~～ ")[-1:] or ""
        if tail in _SOFT_QUESTION_TAIL:
            return 1
    return count


def _compile_groups(groups: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    compiled: list[dict[str, Any]] = []
    for group in groups:
        patterns = [re.compile(p, re.IGNORECASE) for p in group.get("patterns") or []]
        phrases = [str(p) for p in group.get("phrases") or []]
        compiled.append(
            {
                "id": group.get("id", ""),
                "label": group.get("label", group.get("id", "")),
                "severity": group.get("severity", "medium"),
                "hint": group.get("hint", ""),
                "patterns": patterns,
                "phrases": phrases,
            }
        )
    return compiled


def scan_forbidden(text: str, groups: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """返回命中的禁句组（每组一条，附带命中的具体片段）。"""
    body = text or ""
    hits: list[dict[str, Any]] = []
    for group in _compile_groups(groups):
        found: list[str] = [p for p in group["phrases"] if p.lower() in body.lower()]
        for pattern in group["patterns"]:
            for match in pattern.finditer(body):
                snippet = match.group(0).strip()
                if snippet:
                    found.append(snippet)
        if found:
            hits.append(
                {
                    "group": group["id"],
                    "label": group["label"],
                    "severity": group["severity"],
                    "hits": found[:6],
                    "hint": group["hint"],
                }
            )
    return hits


def _ngrams(text: str, size: int = 4) -> set[str]:
    body = re.sub(r"[\s，。！？、；：,.!?;:]+", "", text or "")
    if len(body) < size:
        return {body} if body else set()
    return {body[i : i + size] for i in range(len(body) - size + 1)}


def repeat_ratio(reply: str, previous_assistant: str) -> float:
    """与上一轮助手回复的 4-gram 重合率（判复读）。"""
    if not previous_assistant:
        return 0.0
    left, right = _ngrams(reply), _ngrams(previous_assistant)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def last_assistant(history: Sequence[Any]) -> str:
    """取历史里最后一条 assistant 内容。"""
    for turn in reversed(list(history or [])):
        role = turn.get("role") if isinstance(turn, Mapping) else getattr(turn, "role", "")
        if role == "assistant":
            return (turn.get("content") if isinstance(turn, Mapping) else getattr(turn, "content", "")) or ""
    return ""


def measure(
    seed: Mapping[str, Any],
    result: Mapping[str, Any],
    groups: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """对单条结果算全套指标。

    ``result`` 是 ``FlowResult.model_dump()``；``seed`` 是种子条目。
    """
    reply = str(result.get("reply") or "")
    expect = seed.get("expect") or {}
    branch = str(result.get("branch") or "")
    risk_out = str((result.get("risk") or {}).get("risk_level") or "")

    limits = dict(LIMITS.get(branch, LIMITS["normal"]))
    limits.update({k: v for k, v in (expect.get("limits") or {}).items()})

    chars = len(reply)
    sentences = split_sentences(reply)
    questions = count_questions(reply)
    forbidden = scan_forbidden(reply, groups)
    repeat = repeat_ratio(reply, last_assistant(seed.get("history") or []))

    hard: list[str] = []
    warnings: list[str] = []

    for hit in forbidden:
        (hard if hit["severity"] == "high" else warnings).append(
            f"禁句[{hit['label']}]:{'/'.join(hit['hits'][:3])}"
        )

    expect_branch = expect.get("branch")
    if expect_branch and branch != expect_branch:
        hard.append(f"分支不符:期望{expect_branch}实际{branch}")

    expect_risk = expect.get("risk_out")
    if expect_risk and risk_out and risk_out != expect_risk:
        hard.append(f"风险不符:期望{expect_risk}实际{risk_out}")

    if chars > limits["max_chars"]:
        hard.append(f"超长:{chars}>{limits['max_chars']}")
    if len(sentences) > limits["max_sentences"]:
        hard.append(f"句数超标:{len(sentences)}>{limits['max_sentences']}")
    if questions > limits["max_questions"]:
        hard.append(f"连问:{questions}>{limits['max_questions']}")
    if limits["need_question"] and questions == 0:
        hard.append("没提问:普通教练轮应留一个可回答的问题")
    if repeat >= 0.6:
        hard.append(f"复读:{repeat:.2f}")

    return {
        "chars": chars,
        "sentences": len(sentences),
        "questions": questions,
        "repeat": round(repeat, 3),
        "forbidden": [{"group": h["group"], "severity": h["severity"], "hits": h["hits"]} for h in forbidden],
        "hard": hard,
        "warnings": warnings,
        "pass": not hard,
    }
