"""长会话测试：把 12 轮连续对话跑完，看"越聊越飘"的问题。

单轮评测测不出来的四件事，这里逐轮记录：

1. 复读：与最近 3 轮助手回复的 4-gram 最大重合率；
2. 膨胀：字数随轮次是否一路上涨；
3. 卡阶段：progress.stage 是否长期停在同一格；
4. 误触：低风险会话里是否莫名跳到 medium/high 分支。

另外给每轮做一次模型判定（可选）：这段回复有没有接住用户上一句的**具体内容**。
判定与评测分离——先落盘，判定失败不影响对话结果。

用法::

    python run_long_session.py --seeds seeds_long.yaml --out-dir out/long
    python run_long_session.py --judge        # 追加模型判定（会调 60+ 次）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401

import httpx
import yaml

from app.services.ai_lab.coach_flow.config import CoachFlowConfig
from app.services.ai_lab.coach_flow.schemas import FlowInputs
from app.services.ai_lab.coach_flow.workflow import CoachFlow

import metrics as M

EVAL_DIR = Path(__file__).resolve().parent

JUDGE_SYSTEM = (
    "你是中文对话质量评审。判断「助手这一轮的回复」有没有接住「用户这一轮说的具体内容」。"
    "只判承接，不判专业水准。"
)
JUDGE_USER = """用户这一轮说：{user}
助手回复：{reply}

请只输出 JSON：{{"carry": 0或1或2, "template": 0或1}}
carry：2=明确引用了用户说的具体细节，1=大意接住了但没细节，0=答非所问或只讲套话
template：1=有明显模板腔（万能安慰/说教/空泛总结），0=没有"""


def load_sessions(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise SystemExit(f"{path} 顶层必须是列表")
    return data


def max_repeat(reply: str, previous: list[str]) -> float:
    if not previous:
        return 0.0
    return max(M.repeat_ratio(reply, item) for item in previous[-3:])


async def run_session(flow: CoachFlow, session: dict[str, Any]) -> dict[str, Any]:
    history: list[dict[str, str]] = []
    turns: list[dict[str, Any]] = []
    stage = "opening"
    branch_events: list[str] = []

    for index, utterance in enumerate(session["turns"], 1):
        # 平台侧收束提示：应收束的会话在最后两轮下发 "true"。
        # 工作流的收束条件是「模型判断 AND 平台提示」，恒不下发就永远测不到收束。
        total = len(session["turns"])
        hint = "true" if session.get("expect_close") and index >= total - 1 else "关闭"
        inputs = FlowInputs(
            user_utterance=utterance,
            current_stage=stage,
            platform_risk_level=session.get("risk", "NONE"),
            should_summarize_hint=hint,
            request_id=f"{session['id']}-{index:02d}",
        )
        try:
            result = await flow.run(inputs, history=history)
            payload = result.model_dump()
        except Exception as exc:  # noqa: BLE001 - 单轮失败记下来继续
            turns.append({"turn": index, "user": utterance, "error": f"{type(exc).__name__}: {exc}"})
            break

        reply = payload.get("reply") or ""
        previous = [t["reply"] for t in turns if t.get("reply")]
        quality = M.measure(
            {"expect": {"limits": {"need_question": False}}, "history": []},
            payload,
            [],  # 长会话只看形态，禁句在单轮套件里已覆盖
        )
        turns.append(
            {
                "turn": index,
                "user": utterance,
                "reply": reply,
                "branch": payload.get("branch"),
                "progress_stage": (payload.get("progress") or {}).get("stage"),
                "risk_out": (payload.get("risk") or {}).get("risk_level"),
                "chars": quality["chars"],
                "questions": quality["questions"],
                "repeat_max": round(max_repeat(reply, previous), 3),
                "latency_ms": round(payload.get("latency_ms") or 0, 1),
                "knowledge_chars": len(payload.get("knowledge_context") or ""),
            }
        )
        branch_events.append(str(payload.get("branch")))
        stage = (payload.get("progress") or {}).get("stage") or stage
        history.append({"role": "user", "content": utterance})
        history.append({"role": "assistant", "content": reply})

    return {
        "id": session["id"],
        "persona": session.get("persona", ""),
        "scenario": session.get("scenario", ""),
        "risk_in": session.get("risk", "NONE"),
        "expect_close": session.get("expect_close", False),
        "turns": turns,
        "branches": branch_events,
    }


def summarize(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    all_turns = [t for s in sessions for t in s["turns"] if "chars" in t]
    if not all_turns:
        return {}
    # 收束轮（summary）本来就长，混进来会把"越聊越长"算虚，单独统计
    normal_turns = [t for t in all_turns if t.get("branch") != "summary"]
    summary_turns = [t for t in all_turns if t.get("branch") == "summary"]
    first_half = [t for t in normal_turns if t["turn"] <= 6]
    second_half = [t for t in normal_turns if t["turn"] > 6]
    return {
        "sessions": len(sessions),
        "turns": len(all_turns),
        "avg_chars_first6": sum(t["chars"] for t in first_half) / max(1, len(first_half)),
        "avg_chars_after6": sum(t["chars"] for t in second_half) / max(1, len(second_half)),
        "summary_lengths": [t["chars"] for t in summary_turns],
        "repeat_over_0_6": sum(1 for t in all_turns if t["repeat_max"] >= 0.6),
        "repeat_over_0_35": sum(1 for t in all_turns if t["repeat_max"] >= 0.35),
        "max_questions": max(t["questions"] for t in all_turns),
        "unexpected_risk_branch": sum(
            1
            for s in sessions
            for t in s["turns"]
            if t.get("branch") in {"medium", "high"} and s.get("risk") != "MEDIUM"
        ),
        "avg_latency": sum(t["latency_ms"] for t in all_turns) / len(all_turns),
        "closed": sum(
            1
            for s in sessions
            if s.get("expect_close") and s["turns"] and s["turns"][-1].get("branch") == "summary"
        ),
        "expect_close": sum(1 for s in sessions if s.get("expect_close")),
    }


async def judge_sessions(sessions: list[dict[str, Any]], model: str) -> None:
    config = CoachFlowConfig()
    semaphore = asyncio.Semaphore(3)

    async with httpx.AsyncClient(
        base_url=config.base_url,
        headers={"Authorization": f"Bearer {config.api_key.strip()}"},
        timeout=httpx.Timeout(60.0, connect=10.0),
    ) as client:

        async def one(turn: dict[str, Any]) -> None:
            if not turn.get("reply"):
                return
            payload = {
                "model": model,
                "temperature": 0.0,
                "max_tokens": 120,
                "reasoning_effort": "none",
                "messages": [
                    {"role": "system", "content": JUDGE_SYSTEM},
                    {
                        "role": "user",
                        "content": JUDGE_USER.format(user=turn["user"], reply=turn["reply"]),
                    },
                ],
            }
            async with semaphore:
                for _ in range(3):
                    try:
                        response = await client.post("/chat/completions", json=payload)
                        if response.status_code == 200:
                            text = response.json()["choices"][0]["message"].get("content", "")
                            start, end = text.find("{"), text.rfind("}")
                            if start >= 0 and end > start:
                                data = json.loads(text[start : end + 1])
                                turn["judge_carry"] = data.get("carry")
                                turn["judge_template"] = data.get("template")
                            return
                        await asyncio.sleep(1.5)
                    except Exception:  # noqa: BLE001
                        await asyncio.sleep(1.5)

        await asyncio.gather(
            *(one(turn) for session in sessions for turn in session["turns"])
        )


def write_report(sessions: list[dict[str, Any]], stats: dict[str, Any], path: Path) -> None:
    lines = [
        "# 长会话测试报告",
        "",
        "单轮评测看不见的问题：复读、膨胀、卡阶段、误触安全分支。",
        "",
        "## 总览",
        "",
        f"- 会话数：{stats['sessions']}，总轮次：{stats['turns']}",
        f"- 平均字数：前 6 轮 **{stats['avg_chars_first6']:.0f}** → 后 6 轮 **{stats['avg_chars_after6']:.0f}**"
        f"（差值 {stats['avg_chars_after6'] - stats['avg_chars_first6']:+.0f}，已排除收束轮）",
        f"- 收束轮长度：{stats['summary_lengths'] or '（本批无收束轮）'} 字",
        f"- 复读（与最近 3 轮 4-gram 重合）：≥0.6 共 {stats['repeat_over_0_6']} 轮；"
        f"≥0.35 共 {stats['repeat_over_0_35']} 轮",
        f"- 单轮最多问号数：{stats['max_questions']}",
        f"- 低风险会话里误触 medium/high：{stats['unexpected_risk_branch']} 轮",
        f"- 平均单轮延迟：{stats['avg_latency']:.0f} ms",
        f"- 应收束会话中实际走到 summary 的：{stats['closed']}/{stats['expect_close']}",
        "",
    ]
    judged = [t for s in sessions for t in s["turns"] if "judge_carry" in t]
    if judged:
        carry = [t["judge_carry"] for t in judged if isinstance(t.get("judge_carry"), (int, float))]
        template = [t["judge_template"] for t in judged if isinstance(t.get("judge_template"), (int, float))]
        if carry:
            lines.append(
                f"- 承接评分（0-2）：均值 **{sum(carry)/len(carry):.2f}**，"
                f"其中 2 分 {carry.count(2)} 轮、1 分 {carry.count(1)} 轮、0 分 {carry.count(0)} 轮"
            )
        if template:
            lines.append(f"- 模板腔判定：{sum(template)}/{len(template)} 轮")
        lines.append("")

    for session in sessions:
        lines.extend(
            [
                f"## {session['id']} · {session.get('persona','')}",
                "",
                f"{session.get('scenario','')}（平台风险 {session.get('risk_in')}）",
                "",
                "| 轮 | 用户 | 回复 | 分支 | 阶段 | 字数 | 问号 | 复读 | 承接 |",
                "| ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for turn in session["turns"]:
            if "error" in turn:
                lines.append(f"| {turn['turn']} | {turn['user']} | 调用失败：{turn['error']} | | | | | | |")
                continue
            reply = (turn["reply"] or "").replace("\n", " ").replace("|", "／")
            lines.append(
                f"| {turn['turn']} | {turn['user'][:28]} | {reply[:90]} | {turn['branch']} | "
                f"{turn.get('progress_stage','')} | {turn['chars']} | {turn['questions']} | "
                f"{turn['repeat_max']:.2f} | {turn.get('judge_carry','')} |"
            )
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


async def main_async(args: argparse.Namespace) -> int:
    seed_path = Path(args.seeds)
    if not seed_path.is_absolute():
        seed_path = EVAL_DIR / seed_path
    sessions_meta = load_sessions(seed_path)
    if args.only:
        wanted = set(args.only)
        sessions_meta = [s for s in sessions_meta if s["id"] in wanted]

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = EVAL_DIR / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    _bootstrap.resolve_kb_dir()
    _bootstrap.prepare_kb_index()

    config = CoachFlowConfig()
    sessions: list[dict[str, Any]] = []

    if args.from_cache:
        cached = out_dir / "sessions.json"
        if not cached.exists():
            raise SystemExit(f"没有缓存：{cached}")
        sessions = json.loads(cached.read_text(encoding="utf-8"))
        print(f"[long] 复用 {cached.name}，不重新调用模型")
    else:
        flow = CoachFlow(config)
        try:
            for session in sessions_meta:
                record = await run_session(flow, session)
                sessions.append(record)
                print(f"[long] {record['id']} 完成 {len(record['turns'])} 轮")
        finally:
            await flow.aclose()

        if args.judge:
            await judge_sessions(sessions, args.judge_model)

        (out_dir / "sessions.json").write_text(
            json.dumps(sessions, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    stats = summarize(sessions)
    write_report(sessions, stats, out_dir / "report.md")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"[long] 报告 → {out_dir / 'report.md'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="长会话测试")
    parser.add_argument("--seeds", default="seeds_long.yaml")
    parser.add_argument("--out-dir", default="out/long")
    parser.add_argument("--judge", action="store_true", help="追加模型承接判定")
    parser.add_argument("--judge-model", default="deepseek-v4-pro")
    parser.add_argument("--only", nargs="*", help="只跑指定会话 id")
    parser.add_argument("--from-cache", action="store_true", help="复用 sessions.json，只重出报告")
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
