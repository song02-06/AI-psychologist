"""环境与端口预检（v2.5 §六.第一步）。

启动前一次跑完三类检查：
1. 权重文件是否齐全（缺什么、去哪个地址下载）；
2. 畸形 HTTP_PROXY 环境净化（httpx `Invalid port: ':1]'` 崩溃根源）；
3. Windows 动态排除端口探测（WinError 10013 崩溃根源）。

用法：python scripts/check_env.py [--fix-proxy] [--ports 8100 8120 5173]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 渲染权重清单：相对 assets/models 的路径 -> 缺失时的提示（不内置下载地址，防失效）
MODEL_HINTS: dict[str, str] = {
    "wav2lip/wav2lip.pth": "LiveTalking models/wav2lip.pth（wav2lip 推理权重，约 300MB）",
}

PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def check_models() -> list[str]:
    problems = []
    for rel, hint in MODEL_HINTS.items():
        p = ROOT / "assets" / "models" / rel
        if not p.is_file():
            problems.append(f"缺失 {rel}：请放入 {hint}")
    return problems


def check_proxy_env() -> list[str]:
    problems = []
    for key in PROXY_KEYS:
        if key in os.environ:
            problems.append(f"{key}={os.environ[key]}")
    return problems


def sanitize_proxy_env() -> None:
    for key in PROXY_KEYS:
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "*"


def check_ports(ports: list[int]) -> list[str]:
    """探测端口是否可绑定（绕开 Windows 动态排除端口）。"""
    problems = []
    import socket
    for port in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
        except OSError as exc:
            problems.append(f"端口 {port} 不可绑定: {exc}")
        finally:
            s.close()
    if problems and sys.platform == "win32":
        problems.append("Windows 动态排除端口范围可能覆盖了目标端口；"
                        "查看：netsh interface ipv4 show excludedportrange protocol=tcp")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="MindBridge 环境预检")
    parser.add_argument("--fix-proxy", action="store_true", help="净化进程内代理变量（当前进程）")
    parser.add_argument("--ports", nargs="*", type=int, default=[8100, 8120, 5173])
    args = parser.parse_args()

    ok = True
    print("== 权重检查 ==")
    for problem in check_models():
        ok = False
        print(f"  [缺] {problem}")
    if not check_models():
        print("  全部就绪")

    print("== 代理环境 ==")
    proxies = check_proxy_env()
    if proxies:
        for p in proxies:
            print(f"  [警告] {p}")
        if args.fix_proxy:
            sanitize_proxy_env()
            print("  已净化（本进程）")
        else:
            print("  提示：--fix-proxy 或按 run_dev/start_all 的启动逻辑净化")
    else:
        print("  无代理变量")

    print("== 端口检查 ==")
    for problem in check_ports(args.ports):
        ok = False
        print(f"  [冲突] {problem}")
    if not check_ports(args.ports):
        print(f"  {args.ports} 全部可用")

    print("预检结论：", "OK" if ok else "存在需处理项（见上）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
