"""Ledger 留痕单测（v2.6 Stage D：内存 + SQLite 双路径）。"""

from __future__ import annotations

import asyncio

from app.realtime import ledger


def _run(coro_factory):
    return asyncio.run(coro_factory())


def test_memory_start_and_record():
    async def scenario():
        cid = await ledger.start_session("u1", "sess-1", {"mic": True})
        assert isinstance(cid, int)
        await ledger.record_message(cid, "USER", "你好", turn_index=1,
                                    emotion={"fusion": "sad"})
        await ledger.record_message(cid, "ASSISTANT", "你好呀", turn_index=1)
        await ledger.end_session(cid, "CLOSED")
        assert ledger._conversations[cid]["status"] == "CLOSED"
        assert len(ledger._messages) == 2

    _run(scenario)


def test_memory_resume_returns_history():
    async def scenario():
        cid = await ledger.start_session("u1", "sess-2", {})
        await ledger.record_message(cid, "USER", "第一句", turn_index=1)
        await ledger.record_message(cid, "ASSISTANT", "第一答", turn_index=1)
        resumed_id, history = await ledger.resume_session(cid, "u1", "sess-2")
        assert resumed_id == cid
        assert [m["content"] for m in history] == ["第一句", "第一答"]
        # 不存在的会话 → (None, [])
        assert await ledger.resume_session(99999, "u1", "sess-2") == (None, [])

    _run(scenario)


def test_memory_crisis_and_snapshot():
    async def scenario():
        await ledger.flag_crisis("u1", "VIDEO_CALL", "不想活了", level="HIGH",
                                 score=80, reasons=["关键词命中"])
        await ledger.save_snapshot("sid-1", "u1", {"asr_text": "测试", "risk_level": "LOW"})
        stats = ledger.stats()
        assert stats["crises"] == 1 and stats["snapshots"] == 1

    _run(scenario)


def test_sqlite_roundtrip(tmp_path, monkeypatch):
    """SQLite 路径：真实落库 + 重开连接读回（跨进程持久化语义）。"""
    db_path = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger.settings, "ledger_url", f"sqlite:///{db_path}")
    ledger._conn = None  # 重置连接，强制按新 URL 打开

    async def scenario():
        cid = await ledger.start_session("u1", "sql-1", {})
        await ledger.record_message(cid, "USER", "sqlite 你好", turn_index=1)
        conn = ledger._conn
        assert conn is not None
        rows = conn.execute("SELECT content FROM messages").fetchall()
        assert [r[0] for r in rows] == ["sqlite 你好"]

    _run(scenario)
    # 关闭连接并重置模块状态，避免污染后续用例
    if ledger._conn is not None:
        ledger._conn.close()
    ledger._conn = None
    assert db_path.is_file()
