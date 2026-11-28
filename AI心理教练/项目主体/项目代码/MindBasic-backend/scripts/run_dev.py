"""开发环境启动脚本：从任意 cwd 启动后端。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(BASE_DIR)
sys.path.insert(0, BASE_DIR)

# ── 本机代理环境净化 ─────────────────────────────────────────────────────
# 本机 HTTP_PROXY=127.0.0.1:7897 且 NO_PROXY 含 `[::1]`（畸形条目）：
# httpx 0.28 解析 NO_PROXY 条目时直接抛 `Invalid port: ':1]'`，凡是
# trust_env=True 的客户端（coach_flow 的 httpx.AsyncClient、text_emotion
# 的 HF 下载）全部崩溃。实测本机直连外网可用（DeepSeek API 直连 200），
# 该代理纯属遗留残留 → 开发启动时清空代理变量、NO_PROXY 放行全部。
# 生产部署不经本脚本，不受影响（需要代理的环境保持自身 env 即可）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"

import uvicorn

uvicorn.run("app.main:socket_app", host="127.0.0.1", port=8100)
