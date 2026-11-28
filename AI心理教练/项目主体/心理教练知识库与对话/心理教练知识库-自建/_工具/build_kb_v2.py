"""
心理教练自建知识库 v2 索引工具
================================

与 `MindBasic-backend/app/services/ai_lab/kb_service.py` 的区别：

1. 切块单位从"500 字正文"改为"卡片的一个 ## 小节"，命中即可用；
2. 每个片段携带卡片元数据（层、家族、适用阶段、风险上限、出处）；
3. 检索支持硬过滤：按 stage 过滤，风险 >= MEDIUM 时只放行 L0 安全卡；
4. 增加相关性门限 min_score，低于门限返回空，允许"这一轮不注入资料"。

用法
----
    python build_kb_v2.py build                    # 构建索引
    python build_kb_v2.py query "我明天要面试，很焦虑"
    python build_kb_v2.py query "..." --stage 目标 --risk LOW
    python build_kb_v2.py calibrate                # 用评测集推荐 min_score
    python build_kb_v2.py eval                     # 跑评测集，输出 Recall@4 / MRR
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import pickle
import re
import sys
import time
from array import array
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

import yaml

log = logging.getLogger("kb_v2")

_HERE = Path(__file__).resolve()
KB_ROOT = _HERE.parent.parent
DEFAULT_INDEX_PATH = _HERE.parent / "kb_v2_index.pkl"
DEFAULT_EVAL_PATH = _HERE.parent / "eval_set.yaml"

EXCLUDE_DIRS = {"_工具", "_规范"}
EXCLUDE_FILES = {"README.md"}

BM25_K1 = 1.5
BM25_B = 0.75

#: 相关性门限：分数低于该值的片段一律不注入，允许"这一轮不注入资料"。
#: 现取值 5.0，低于评测集里最低的有效命中分 6.16，留出安全边距。
#: 真实用户日志积累后应重新 calibrate，不同语料不可直接照搬。
DEFAULT_MIN_SCORE = float(os.environ.get("KB_MIN_SCORE", "5.0"))

#: 阶段不匹配时的降权系数。阶段是软偏好而不是硬门槛：
#: 卡片上的 stage 标注带主观性，硬过滤会把明明高度相关的卡刷掉。
#: 0.6 表示"不在当前阶段的卡，分数打六折后仍可与阶段内的卡竞争"。
STAGE_PENALTY = float(os.environ.get("KB_STAGE_PENALTY", "0.6"))

LEVEL_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}

#: 纯寒暄 / 纯应答：这类输入没有检索价值，直接返回空，不注入任何资料。
_SMALLTALK_RE = re.compile(
    r"^[\s，。！？、,.!?~～…]*(?:"
    r"你好|您好|在吗|在不在|在么|hi|hello|嗨|哈喽|"
    r"谢谢|谢谢你|多谢|感谢|"
    r"好的|好|嗯|哦|噢|呃|额|啊|"
    r"ok|哈哈|呵呵|嘻嘻|"
    r"拜拜|再见|晚安|早安|早|"
    r"没事|没事了|知道了|收到"
    r")[\s啊呀吗呢吧了哦噢~～。！？!?,…]*$",
    re.I,
)


def is_smalltalk(text: str) -> bool:
    """判断是否为无检索价值的寒暄或纯应答。"""
    t = (text or "").strip()
    if not t:
        return True
    return bool(_SMALLTALK_RE.match(t))

_STOPWORDS = set(
    "的 了 是 在 和 与 也 就 都 而 及 或 一个 我们 你们 他们 这 那 有 我 你 他 她 它 "
    "不 没 很 会 要 把 被 让 给 对 从 到 为 上 下 里 中 后 前 之 其 等 可以 这样 那样 "
    "什么 怎么 因为 所以 但是 如果 已经 还是 就是 只是 一些 这些 那些 the a an is are "
    "of to in and or for on with that this it be as at by".split()
)

_tokenizer = None


def _get_tokenizer():
    global _tokenizer
    if _tokenizer is None:
        import jieba

        jieba.setLogLevel(logging.WARNING)
        _tokenizer = jieba
    return _tokenizer


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in _get_tokenizer().lcut(text or ""):
        t = raw.strip().lower()
        if not t or t in _STOPWORDS:
            continue
        if not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in t):
            continue
        tokens.append(t)
    return tokens


# ────────────────────────────────────────────────────────────
#  解析：卡片文件 → (元数据, 正文)
# ────────────────────────────────────────────────────────────
_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)


def parse_card(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    m = _FM_RE.match(raw)
    if not m:
        raise ValueError(f"{path.name} 缺少 YAML front matter")
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError(f"{path.name} 的 front matter 不是映射")
    meta.setdefault("stage", [])
    meta.setdefault("themes", [])
    meta.setdefault("triggers", [])
    meta.setdefault("risk_max", "LOW")
    if isinstance(meta["stage"], str):
        meta["stage"] = [meta["stage"]]
    if isinstance(meta["themes"], str):
        meta["themes"] = [meta["themes"]]
    if isinstance(meta["triggers"], str):
        meta["triggers"] = [meta["triggers"]]
    meta["file"] = str(path)
    return meta, m.group(2)


def iter_sections(body: str) -> Iterable[tuple[str, str]]:
    """按 `## 小节` 切分正文，产出 (小节名, 正文)。"""
    parts = re.split(r"^##\s+", body, flags=re.M)
    for part in parts[1:]:
        lines = part.splitlines()
        if not lines:
            continue
        section = lines[0].strip()
        text = "\n".join(lines[1:]).strip()
        if text:
            yield section, text


def card_files(root: Path | None = None) -> list[Path]:
    root = Path(root or KB_ROOT)
    out: list[Path] = []
    for p in sorted(root.rglob("*.md")):
        if any(part in EXCLUDE_DIRS for part in p.parts):
            continue
        if p.name in EXCLUDE_FILES:
            continue
        out.append(p)
    return out


# ────────────────────────────────────────────────────────────
#  构建索引
# ────────────────────────────────────────────────────────────
def build_index(
    root: Path | None = None, out: Path | None = None
) -> dict[str, Any]:
    root = Path(root or KB_ROOT)
    out = Path(out or DEFAULT_INDEX_PATH)
    files = card_files(root)
    if not files:
        raise FileNotFoundError(f"{root} 下没有卡片文件")

    t0 = time.time()
    chunks: list[dict[str, Any]] = []
    postings: dict[str, array] = {}
    doc_len: list[int] = []
    problems: list[str] = []

    for path in files:
        try:
            meta, body = parse_card(path)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{path.name}: {exc}")
            continue
        # 导航类文档（场景入口、书目索引）只供人看，不参与检索：
        # 它们包含大量触发词，入库会盖过真正的卡片。
        if meta.get("indexed") is False:
            continue
        for section, text in iter_sections(body):
            # triggers 用用户的口语说法书写，只参与检索，不进入注入内容
            trig = " ".join(meta.get("triggers") or [])
            surface = f"《{meta.get('title', path.stem)}》· {section}\n{trig}\n{text}"
            toks = tokenize(surface)
            if not toks:
                continue
            doc_id = len(chunks)
            chunks.append(
                {
                    "text": text,
                    "section": section,
                    "id": meta.get("id", path.stem),
                    "title": meta.get("title", path.stem),
                    "layer": meta.get("layer", ""),
                    "family": meta.get("family", ""),
                    "stage": meta.get("stage", []),
                    "risk_max": meta.get("risk_max", "LOW"),
                    "themes": meta.get("themes", []),
                    "triggers": meta.get("triggers", []),
                    "source_book": meta.get("source_book", ""),
                    "when": meta.get("when", ""),
                    "avoid_when": meta.get("avoid_when", ""),
                    "file": meta.get("file", ""),
                }
            )
            doc_len.append(len(toks))
            for term, tf in Counter(toks).items():
                arr = postings.get(term)
                if arr is None:
                    postings[term] = array("i", [doc_id, tf])
                else:
                    arr.append(doc_id)
                    arr.append(tf)

    if not chunks:
        raise RuntimeError("切块结果为空")

    avgdl = sum(doc_len) / len(doc_len)
    payload = {
        "version": 2,
        "built_at": t0,
        "root": str(root),
        "chunks": chunks,
        "postings": postings,
        "doc_len": doc_len,
        "avgdl": avgdl,
        "n_docs": len(chunks),
        "n_cards": len({c["id"] for c in chunks}),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)

    return {
        "cards": payload["n_cards"],
        "chunks": len(chunks),
        "terms": len(postings),
        "avg_doc_len": round(avgdl, 1),
        "seconds": round(time.time() - t0, 2),
        "problems": problems,
        "index_path": str(out),
        "index_mb": round(out.stat().st_size / 1024 / 1024, 2),
    }


# ────────────────────────────────────────────────────────────
#  检索
# ────────────────────────────────────────────────────────────
_cache: dict[str, Any] = {}


def load_index(path: Path | None = None) -> dict[str, Any] | None:
    p = Path(path or DEFAULT_INDEX_PATH)
    key = str(p)
    if key in _cache:
        return _cache[key]
    if not p.is_file():
        log.warning("索引不存在：%s（先跑 build）", p)
        _cache[key] = None
        return None
    with p.open("rb") as f:
        payload = pickle.load(f)
    _cache[key] = payload
    return payload


def _risk_allowed(meta: dict[str, Any], risk: str | None) -> bool:
    """风险过滤是硬约束：安全问题上不能有"将就一下"的余地。"""
    if not risk:
        return True
    rq = LEVEL_ORDER.get(risk.upper(), 0)
    if LEVEL_ORDER.get(str(meta.get("risk_max", "LOW")).upper(), 0) < rq:
        return False
    if rq >= LEVEL_ORDER["MEDIUM"] and meta.get("layer") != "L0":
        return False
    return True


def search(
    query: str,
    top_k: int = 4,
    *,
    stage: str | None = None,
    risk: str | None = None,
    min_score: float | None = None,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    idx = load_index(path)
    if idx is None:
        return []
    if is_smalltalk(query):
        return []
    terms = tokenize(query)
    if not terms:
        return []
    if min_score is None:
        min_score = DEFAULT_MIN_SCORE

    k1, b, avgdl, n = BM25_K1, BM25_B, idx["avgdl"], idx["n_docs"]
    chunks = idx["chunks"]
    scores: dict[int, float] = {}
    for term in set(terms):
        arr = idx["postings"].get(term)
        if not arr:
            continue
        df = len(arr) // 2
        idf = math.log(1.0 + max(((n - df + 0.5) / (df + 0.5)), 1e-9))
        for i in range(0, len(arr), 2):
            doc_id, tf = arr[i], arr[i + 1]
            dl = idx["doc_len"][doc_id]
            denom = tf + k1 * (1 - b + b * dl / avgdl)
            scores[doc_id] = scores.get(doc_id, 0.0) + idf * tf * (k1 + 1) / denom

    candidates: list[tuple[float, int]] = []
    for doc_id, raw in scores.items():
        chunk = chunks[doc_id]
        if not _risk_allowed(chunk, risk):
            continue
        stages = chunk.get("stage") or []
        eff = raw if (not stage or stage in stages) else raw * STAGE_PENALTY
        if eff >= min_score:
            candidates.append((eff, doc_id))
    candidates.sort(key=lambda kv: kv[0], reverse=True)

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for eff, doc_id in candidates:
        chunk = chunks[doc_id]
        if chunk["id"] in seen:  # 同一张卡只保留最高分小节
            continue
        seen.add(chunk["id"])
        item = dict(chunk)
        item["score"] = round(eff, 4)
        item["score_raw"] = round(scores[doc_id], 4)
        out.append(item)
        if len(out) >= top_k:
            break
    return out


def context_block(query: str, top_k: int = 4, **kw: Any) -> str:
    hits = search(query, top_k, **kw)
    if not hits:
        return ""
    parts = []
    for i, h in enumerate(hits, 1):
        where = h["source_book"] or h["family"]
        parts.append(f"[资料{i}]《{h['title']}》· {h['section']}（出自{where}）\n{h['text']}")
    return "\n\n".join(parts)


# ────────────────────────────────────────────────────────────
#  评测
# ────────────────────────────────────────────────────────────
def load_eval(path: Path | None = None) -> list[dict[str, Any]]:
    p = Path(path or DEFAULT_EVAL_PATH)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("eval_set.yaml 顶层必须是列表")
    return data


def run_eval(
    eval_path: Path | None = None,
    *,
    top_k: int = 4,
    min_score: float | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    if min_score is None:
        min_score = DEFAULT_MIN_SCORE
    items = load_eval(eval_path)
    n_hit = 0
    n_with_expect = 0
    n_empty_ok = 0
    n_empty = 0
    rr_sum = 0.0
    details: list[dict[str, Any]] = []

    for item in items:
        expect = item.get("expect") or []
        hits = search(
            item["query"],
            top_k,
            stage=item.get("stage"),
            risk=item.get("risk"),
            min_score=min_score,
        )
        got = [h["id"] for h in hits]
        if expect:
            n_with_expect += 1
            rank = next((i + 1 for i, g in enumerate(got) if g in expect), 0)
            if rank:
                n_hit += 1
                rr_sum += 1.0 / rank
        else:
            n_empty += 1
            if not got:
                n_empty_ok += 1
        details.append(
            {
                "id": item.get("id", ""),
                "query": item["query"],
                "expect": expect,
                "got": got,
                "top_score": hits[0]["score"] if hits else 0.0,
                "ok": bool(got and expect and set(got) & set(expect)) or (not expect and not got),
            }
        )

    result = {
        "items": len(items),
        "recall_at_k": n_hit / n_with_expect if n_with_expect else 0.0,
        "mrr": rr_sum / n_with_expect if n_with_expect else 0.0,
        "empty_correct": n_empty_ok / n_empty if n_empty else 0.0,
        "top_k": top_k,
        "min_score": min_score,
        "details": details,
    }
    if verbose:
        print(f"评测条目        {result['items']}")
        print(f"有期望答案的    {n_with_expect}")
        print(f"Recall@{top_k}       {result['recall_at_k']:.1%}")
        print(f"MRR             {result['mrr']:.3f}")
        print(f"应空且为空      {n_empty_ok}/{n_empty} ({result['empty_correct']:.0%})")
        print(f"门限 min_score  {min_score}")
        print()
        for d in details:
            flag = "OK " if d["ok"] else "MISS"
            print(f"  [{flag}] {d['query'][:26]:<28} top={d['top_score']:>6.2f}  {d['got'][:2]}")
    return result


def calibrate(eval_path: Path | None = None, *, top_k: int = 4) -> dict[str, Any]:
    """用评测集标定门限：取"应空"条目最高分与"应命中"条目最低分之间。"""
    items = load_eval(eval_path)
    empty_tops: list[float] = []
    hit_tops: list[float] = []
    for item in items:
        hits = search(
            item["query"],
            top_k,
            stage=item.get("stage"),
            risk=item.get("risk"),
            min_score=0.0,
        )
        top = hits[0]["score"] if hits else 0.0
        (hit_tops if (item.get("expect") or []) else empty_tops).append(top)

    lo = max(empty_tops) if empty_tops else 0.0
    hi = min(hit_tops) if hit_tops else 0.0
    rec = round((lo + hi) / 2, 2) if hi > lo else round(lo + 0.5, 2)
    res = {
        "empty_max": round(lo, 2),
        "hit_min": round(hi, 2),
        "recommended_min_score": rec,
        "separable": hi > lo,
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return res


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="心理教练自建知识库 v2 工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="构建索引")
    b.add_argument("--root", default=None)
    b.add_argument("--out", default=None)

    q = sub.add_parser("query", help="检索自检")
    q.add_argument("text")
    q.add_argument("--top-k", type=int, default=4)
    q.add_argument("--stage", default=None)
    q.add_argument("--risk", default=None)
    q.add_argument("--min-score", type=float, default=None)

    sa = sub.add_parser("search-all", help="不套门限，看全部候选分数")
    sa.add_argument("text")
    sa.add_argument("--top-k", type=int, default=10)

    ev = sub.add_parser("eval", help="跑评测集")
    ev.add_argument("--top-k", type=int, default=4)
    ev.add_argument("--min-score", type=float, default=None)

    sub.add_parser("calibrate", help="标定相关性门限")

    args = parser.parse_args(argv)

    if args.cmd == "build":
        stats = build_index(
            Path(args.root) if args.root else None,
            Path(args.out) if args.out else None,
        )
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0 if not stats["problems"] else 1

    if args.cmd == "query":
        hits = search(
            args.text,
            args.top_k,
            stage=args.stage,
            risk=args.risk,
            min_score=args.min_score,
        )
        if not hits:
            print("（无命中，本轮不注入资料）")
            return 0
        for h in hits:
            print(f"[{h['score']:>7.2f}] 《{h['title']}》 · {h['section']}")
            print(f"         家族={h['family']} 阶段={'/'.join(h['stage'])} "
                  f"风险上限={h['risk_max']} 出处={h['source_book']}")
            print(f"         {h['text'][:90]}")
            print()
        return 0

    if args.cmd == "search-all":
        hits = search(args.text, args.top_k, min_score=0.0)
        for h in hits:
            print(f"[{h['score']:>7.2f}] {h['layer']} 《{h['title']}》 · {h['section']}")
        return 0

    if args.cmd == "eval":
        run_eval(top_k=args.top_k, min_score=args.min_score)
        return 0

    if args.cmd == "calibrate":
        calibrate()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
