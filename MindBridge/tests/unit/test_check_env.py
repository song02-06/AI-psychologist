"""check_env 纯函数单测（v2.6 Stage D：端口探测 / 代理净化 / 模型提示）。"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_env", REPO / "scripts" / "check_env.py")
assert _spec is not None and _spec.loader is not None
check_env = importlib.util.module_from_spec(_spec)
sys.modules["check_env"] = check_env
_spec.loader.exec_module(check_env)


def test_check_ports_reports_busy():
    # 占住一个端口后探测应报告冲突
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    probe.listen(1)
    port = probe.getsockname()[1]
    try:
        problems = check_env.check_ports([port])
        assert any(f"端口 {port} 不可绑定" in p for p in problems)
    finally:
        probe.close()


def test_check_ports_free_ok():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    assert check_env.check_ports([port]) == []


def test_sanitize_proxy_env(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7897")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:7897")
    check_env.sanitize_proxy_env()
    import os
    assert "HTTP_PROXY" not in os.environ
    assert "https_proxy" not in os.environ
    assert os.environ["NO_PROXY"] == "*"
