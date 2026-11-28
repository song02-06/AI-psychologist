"""brain-server 测试根：确保 app 包与依赖路径正确。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 本目录（apps/brain-server）加入 sys.path：tests 直接 import app.*
sys.path.insert(0, str(Path(__file__).resolve().parent))

# 代理环境净化（与 main.py 同源：httpx trust_env 崩溃防护）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"
