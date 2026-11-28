"""MindBridge 一键编排（v2.5 §四：单仓双进程 + 前端）。

    python scripts/start_all.py [--no-web] [--with-ledger]

- render-worker：livetalking conda 环境（aiortc/Wav2Lip 依赖隔离）
- brain-server ：MindBasic venv（FunASR/SenseVoice 依赖隔离）
- web         ：apps/web vite dev（5173，代理 8100/8120）

产物日志写入 .run/ 目录；Ctrl+C 停全部。两个服务共用本进程启动前
完成的代理净化（子进程继承），无需各自再配。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# 两个进程的 Python 环境（本机开发布局；可被环境变量覆盖）
LT_PYTHON = os.environ.get("MB_LT_PYTHON", r"C:\Programmingneeds\miniconda3\envs\livetalking\python.exe")
BRAIN_PYTHON = os.environ.get("MB_BRAIN_PYTHON", "")

#: 默认从 MindBasic venv 取 brain-server 解释器
if not BRAIN_PYTHON:
    _cand = r"C:\Users\26329\Desktop\具体项目\AI_psychologist\AI心理教练\项目主体\项目代码\MindBasic-backend\.venv\Scripts\python.exe"
    BRAIN_PYTHON = _cand if Path(_cand).is_file() else sys.executable


def sanitize_proxy() -> None:
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(k, None)
    os.environ["NO_PROXY"] = "*"


def check_ports(ports: list[int]) -> list[int]:
    import socket
    busy = []
    for port in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            busy.append(port)
        finally:
            s.close()
    return busy


def main() -> int:
    parser = argparse.ArgumentParser(description="MindBridge 一键启动")
    parser.add_argument("--no-web", action="store_true", help="不启动前端 dev server")
    parser.add_argument("--with-ledger", action="store_true", help="brain-server 留痕落 SQLite")
    args = parser.parse_args()

    sanitize_proxy()

    busy = check_ports([8100, 8120, 5173] if not args.no_web else [8100, 8120])
    if busy:
        print(f"[start_all] 端口被占用: {busy}（先停掉旧进程再启动）")
        return 1

    run_dir = REPO / ".run"
    run_dir.mkdir(exist_ok=True)

    env = os.environ.copy()
    if args.with_ledger:
        env["LEDGER_URL"] = "sqlite:///ledger.db"

    procs: list[subprocess.Popen] = []
    try:
        procs.append(subprocess.Popen(
            [LT_PYTHON, "main.py"],
            cwd=REPO / "apps" / "render-worker",
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=open(run_dir / "render-worker.log", "w", encoding="utf-8", errors="replace"),
            stderr=subprocess.STDOUT,
        ))
        print("[start_all] render-worker 启动中（8120）…")
        procs.append(subprocess.Popen(
            [BRAIN_PYTHON, "main.py"],
            cwd=REPO / "apps" / "brain-server",
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=open(run_dir / "brain-server.log", "w", encoding="utf-8", errors="replace"),
            stderr=subprocess.STDOUT,
        ))
        print("[start_all] brain-server 启动中（8100）…")

        if not args.no_web:
            procs.append(subprocess.Popen(
                ["npm", "run", "dev"],
                cwd=REPO / "apps" / "web",
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=open(run_dir / "web.log", "w", encoding="utf-8", errors="replace"),
                stderr=subprocess.STDOUT,
                shell=True,
            ))
            print("[start_all] web dev server 启动中（5173）…")

        # 等两个后端就绪（最多 120s：wav2lip 权重加载 + warmup 较慢）
        deadline = time.time() + 120
        import urllib.request
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:8120/", timeout=2)
                rw_ok = True
            except Exception:
                rw_ok = False
            try:
                urllib.request.urlopen("http://127.0.0.1:8100/health", timeout=2)
                br_ok = True
            except Exception:
                br_ok = False
            if rw_ok and br_ok:
                print("[start_all] 就绪：brain-server http://127.0.0.1:8100 | "
                      "render-worker http://127.0.0.1:8120")
                if not args.no_web:
                    print("[start_all] 前端：http://127.0.0.1:5173")
                print("[start_all] 日志：.run/ 目录；Ctrl+C 停止全部")
                for p in procs:
                    p.wait()
                return 0
            time.sleep(3)
        print("[start_all] 启动超时，日志见 .run/ 目录")
        return 1
    except KeyboardInterrupt:
        print("[start_all] 停止全部进程…")
        for p in procs:
            p.terminate()
        return 0


if __name__ == "__main__":
    sys.exit(main())
