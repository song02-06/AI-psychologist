"""brain-server 独立入口（v2.5：全双工主脑服务）。

- FastAPI + Socket.IO（8100）：/health、/api/avatars、全双工 Socket 事件；
- 启动即净化本机畸形代理环境变量（同 render-worker）；
- 空闲通话兜底收尾由本文件的周期任务驱动（不再依赖旧 scheduler/DB）。

启动：.venv\\Scripts\\python.exe main.py（cwd 固定到本应用目录）
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

# 控制台与重定向默认 GBK：第三方库导入期打印非 GBK 字符会 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ── 代理环境净化（httpx `Invalid port: ':1]'` 崩溃根源）────────────
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"

import socketio  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from app.realtime import duplex_events  # noqa: E402
from app.realtime import ledger  # noqa: E402
from app.services import avatar_catalog  # noqa: E402
from app.services.ai_lab import realtime_session  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 空闲通话收尾：每 60s 扫描一次无语音会话（前端断联的兜底）
    async def _sweep() -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await realtime_session.sweep_idle_calls()
            except Exception:
                pass

    sweep_task = asyncio.create_task(_sweep(), name="idle-sweep")
    yield
    sweep_task.cancel()


app = FastAPI(title="MindBridge brain-server", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "ledger": ledger.stats()}


@app.get("/health/ready")
def health_ready() -> dict:
    return {"status": "ok", "ledger": ledger.stats()}


@app.get("/api/avatars")
def api_avatars() -> dict:
    """形象目录（v2.5 §五.4）：V3 形象选择器的数据源。"""
    return {"code": 0, "data": {"avatars": avatar_catalog.avatar_payloads()}}


@app.get("/api/ledger/stats")
def api_ledger_stats() -> dict:
    return {"code": 0, "data": ledger.stats()}


# ─── Socket.IO：全双工实时管线 ─────────────────────────────────────
sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins="*",
    logger=False,
    engineio_logger=False,
)
duplex_events.register_socket_events(sio, __import__("logging").getLogger("brain-server"))

# SocketIO 与 FastAPI 共用同一 ASGI 应用（uvicorn 以 socket_app 启动）
socket_app = socketio.ASGIApp(sio, app)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(socket_app, host="127.0.0.1", port=8100)
