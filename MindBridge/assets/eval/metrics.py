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
#: 兜底用的"像在提问"标记：用来判断有没有邀请用户回答，不参与连问判定
_ASK_MARKERS = re.compile(
    r"(吗|呢|还是|什么|哪|怎么|为什么|如何|多少|谁|要不要|能不能|是不是|有没有|会不会|愿不愿意)"
)


def asks_question(text: str) -> bool:
    """是否在邀请用户回答（宽松）。

    与 :func:`count_questions` 分工不同：

    * ``count_questions`` 只认问号，用来判**连问**——宁可漏判也不误伤；
    * ``asks_question`` 更宽松，用来判**这一轮到底有没有留问题**。

    为什么要分开：实测里模型被要求"只问一个"之后，会把问题写成陈述语气
    （"…是觉得他们不认可你，还是每次都不知道怎么接话。"），没有问号但
    确实在问。这种回复对 TTS 是另一种毛病（会被读成陈述句），但不该被
    记成"没提问"。
    """
    if count_questions(text) > 0:
        return True
    return bool(_ASK_MARKERS.search(text or ""))


def split_sentences(text: str) -> list[str]:
    """按中英文句末标点切句（保留标点，丢掉空白句）。"""
    parts = [chunk.strip() for chunk in _SENT_SPLIT.split(text or "")]
    return [part for part in parts if part and part not in {"。", "！", "？", "；"}]


def count_questions(text: str) -> int:
    """只数带问号的句子（判连问用）。

    刻意保守：v2 曾把「我想先了解：……？」的引子句也计成一个问题，7 条
    正确回复被误判成连问。现在只认问号——连问宁可漏判（人工盲评能补），
    也不误伤。宽松的"有没有留问题"由 :func:`asks_question` 负责。
    """
    return sum(
        1 for sentence in split_sentences(text) if any(mark in sentence for mark in _QUESTION_MARKS)
    )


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
                "exempt_branches": [str(b) for b in group.get("exempt_branches") or []],
            }
        )
    return compiled


def scan_forbidden(
    text: str,
    groups: Sequence[Mapping[str, Any]],
    *,
    branch: str = "",
    allow: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """返回命中的禁句组（每组一条，附带命中的具体片段）。

    ``branch`` 命中组的 ``exempt_branches`` 时标记 ``exempt=True``：
    仍然记录（报告里能看见），但降级为警告，不判死。
    ``allow`` 是种子显式放行的组（例如用户明确要求"给我三个办法"，
    此时清单体不算缺陷）。
    """
    body = text or ""
    allowed = set(allow)
    hits: list[dict[str, Any]] = []
    for group in _compile_groups(groups):
        found: list[str] = [p for p in group["phrases"] if p.lower() in body.lower()]
        for pattern in group["patterns"]:
            for match in pattern.finditer(body):
                snippet = match.group(0).strip()
                if snippet:
                    found.append(snippet)
        if found:
            exempt = group["id"] in allowed or (branch and branch in group["exempt_branches"])
            hits.append(
                {
                    "group": group["id"],
                    "label": group["label"],
                    "severity": group["severity"],
                    "hits": found[:6],
                    "hint": group["hint"],
                    "exempt": exempt,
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
    forbidden = scan_forbidden(
        reply, groups, branch=branch, allow=tuple(expect.get("allow") or ())
    )
    repeat = repeat_ratio(reply, last_assistant(seed.get("history") or []))

    hard: list[str] = []
    warnings: list[str] = []

    for hit in forbidden:
        label = f"禁句[{hit['label']}]:{'/'.join(hit['hits'][:3])}"
        if hit["exempt"]:
            warnings.append(f"{label}（场景豁免）")
        elif hit["severity"] == "high":
            hard.append(label)
        else:
            warnings.append(label)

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
    if limits["need_question"] and not asks_question(reply):
        hard.append("没提问:普通教练轮应留一个可回答的问题")
    if questions == 0 and asks_question(reply) and limits["need_question"]:
        warnings.append("问句无问号:会被 TTS 读成陈述句")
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
