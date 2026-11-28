"""轻量留痕（v2.5 去 MySQL：内存 + 可选 SQLite）。

替代 MindBasic 的 ai_conversation_service / analysis_record_service /
crisis 工单三个 DB 服务。默认纯内存（演示/回环 e2e 场景）；设置
``LEDGER_URL=sqlite:///ledger.db`` 时追加 SQLite 文件（对话、消息、
危机、快照四张表，供竞赛/长期使用）。所有写入尽力而为：失败只记日志。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any

from app.core.config import settings

log = logging.getLogger("brain-server.ledger")

_lock = threading.Lock()

#: 内存存储（默认）
_conversations: dict[int, dict[str, Any]] = {}
_messages: list[dict[str, Any]] = []
_crises: list[dict[str, Any]] = []
_snapshots: list[dict[str, Any]] = []
_next_conversation_id = 1

#: SQLite 连接（LEDGER_URL 配置时启用）
_conn: sqlite3.Connection | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY, user_id TEXT, client_session_id TEXT,
    consent TEXT, status TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER,
    role TEXT, content TEXT, turn_index INTEGER,
    emotion TEXT, snapshot TEXT, timings TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS crises (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, source TEXT,
    text TEXT, level TEXT, score INTEGER, reasons TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, user_id TEXT,
    asr_text TEXT, risk_level TEXT, payload TEXT, created_at REAL
);
"""


def _sqlite() -> sqlite3.Connection | None:
    global _conn
    if settings.ledger_url and _conn is None:
        import os
        path = settings.ledger_url.removeprefix("sqlite:///")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.executescript(_SCHEMA)
        _conn.commit()
        log.info("[ledger] SQLite 留痕已启用: %s", path)
    return _conn


def _exec(sql: str, params: tuple = ()) -> None:
    conn = _sqlite()
    if conn is None:
        return
    try:
        with _lock:
            conn.execute(sql, params)
            conn.commit()
    except sqlite3.Error:
        log.exception("[ledger] SQLite 写入失败（忽略）")


# ─── 对话会话 ────────────────────────────────────────────────────────────

async def start_session(user_id, client_session_id: str, consent: dict | None) -> int:
    """开新对话，返回 conversation_id（内存自增）。"""
    global _next_conversation_id
    with _lock:
        cid = _next_conversation_id
        _next_conversation_id += 1
        _conversations[cid] = {
            "id": cid, "user_id": user_id, "client_session_id": client_session_id,
            "consent": consent or {}, "status": "ACTIVE", "created_at": time.time(),
        }
    _exec(
        "INSERT INTO conversations (id, user_id, client_session_id, consent, status, created_at) "
        "VALUES (?, ?, ?, ?, 'ACTIVE', ?)",
        (cid, str(user_id or ""), client_session_id, str(consent or {}), time.time()),
    )
    return cid


async def resume_session(conversation_id, user_id, client_session_id: str):
    """接回既有对话；返回 (conversation_id, 历史消息列表)。不存在返回 (None, [])。"""
    with _lock:
        conv = _conversations.get(int(conversation_id))
        if conv is None:
            return None, []
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in _messages
            if m["conversation_id"] == int(conversation_id)
            and m["role"] in ("USER", "ASSISTANT")
        ]
        return conv["id"], history


async def end_session(conversation_id, status: str) -> None:
    with _lock:
        conv = _conversations.get(int(conversation_id))
        if conv is not None:
            conv["status"] = status
    _exec("UPDATE conversations SET status=? WHERE id=?", (status, int(conversation_id)))


async def record_message(
    conversation_id, role: str, content: str, turn_index: int,
    emotion: dict | None = None, snapshot: dict | None = None, timings: dict | None = None,
) -> None:
    row = {
        "conversation_id": int(conversation_id), "role": role, "content": content,
        "turn_index": int(turn_index), "emotion": emotion or {},
        "snapshot": snapshot or {}, "timings": timings or {},
        "created_at": time.time(),
    }
    with _lock:
        _messages.append(row)
    _exec(
        "INSERT INTO messages (conversation_id, role, content, turn_index, emotion, snapshot, timings, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (int(conversation_id), role, content, int(turn_index),
         str(emotion or {}), str(snapshot or {}), str(timings or {}), time.time()),
    )


async def save_snapshot(session_id: str, user_id, payload: dict) -> None:
    row = {"session_id": session_id, "user_id": user_id, "payload": payload, "created_at": time.time()}
    with _lock:
        _snapshots.append(row)
    _exec(
        "INSERT INTO snapshots (session_id, user_id, asr_text, risk_level, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, str(user_id or ""), str(payload.get("asr_text") or ""),
         str(payload.get("risk_level") or ""), str(payload), time.time()),
    )


async def flag_crisis(user_id, source: str, text: str, level: str, score: int, reasons: list[str]) -> None:
    row = {
        "user_id": user_id, "source": source, "text": text, "level": level,
        "score": score, "reasons": reasons, "created_at": time.time(),
    }
    with _lock:
        _crises.append(row)
    _exec(
        "INSERT INTO crises (user_id, source, text, level, score, reasons, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(user_id or ""), source, text, level, int(score), str(reasons), time.time()),
    )
    log.warning("[ledger] 危机留痕 level=%s score=%s", level, score)


# ─── 观测 ────────────────────────────────────────────────────────────────

def stats() -> dict[str, int]:
    with _lock:
        return {
            "conversations": len(_conversations),
            "messages": len(_messages),
            "crises": len(_crises),
            "snapshots": len(_snapshots),
        }
