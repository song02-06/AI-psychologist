"""MindBridge 统一静态检查（V2.6 Stage A 引入，防回潮门槛）。

用当前解释器的 pyflakes 扫本仓「自有代码」，输出问题数并作为 CI/验收门槛：

    python scripts/lint.py            # 退出码 0 = 无问题
    python scripts/lint.py --verbose  # 打印每条问题

排除范围（有意不扫）：
- vendored 第三方源码：brain-server 的 sensevoice/（FunASR 上游）；
- render-worker 的上游渲染内核（server/avatars/streamout/utils/tts/config.py/
  registry.py 来自 LiveTalking，维持原样），仅扫我们新增的文件。

依赖：pip install pyflakes（brain-server 环境的 venv 已装）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: 扫描目标（相对仓库根）
SCAN_PATHS = [
    "mindbridge/contracts",
    "mindbridge/core",
    "mindbridge/adapters",
    "mindbridge/providers",
    "mindbridge/observability",
    "apps/brain-server/main.py",
    "apps/brain-server/app/core",
    "apps/brain-server/app/realtime",
    "apps/brain-server/app/services/avatar_catalog.py",
    "apps/brain-server/app/services/crisis_service.py",
    "apps/brain-server/app/services/coach_stage_service.py",
    "apps/brain-server/app/services/crisis_rules.py",
    "apps/brain-server/app/services/ai_lab/tts_service.py",
    "apps/brain-server/app/services/ai_lab/streaming_asr.py",
    "apps/brain-server/app/services/ai_lab/upload_store.py",
    "apps/brain-server/app/services/ai_lab/facial_buffer.py",
    "apps/brain-server/app/services/ai_lab/fusion_service.py",
    "apps/brain-server/app/services/ai_lab/calibration.py",
    "apps/brain-server/app/services/ai_lab/config.py",
    "apps/brain-server/app/services/ai_lab/emotion2vec_service.py",
    "apps/brain-server/app/services/ai_lab/text_emotion_service.py",
    "apps/brain-server/app/services/ai_lab/opensmile_service.py",
    "apps/brain-server/app/services/ai_lab/sensevoice_service.py",
    "apps/brain-server/app/services/ai_lab/vlm_service.py",
    "apps/brain-server/app/services/ai_lab/kb_cards.py",
    "apps/brain-server/app/services/ai_lab/fallback_prompt.py",
    "apps/brain-server/app/services/ai_lab/realtime_session.py",
    "apps/brain-server/app/services/ai_lab/coach_flow",
    "apps/brain-server/scripts",
    "apps/brain-server/tests",
    "apps/render-worker/main.py",
    "apps/render-worker/avatar_registry.py",
    "apps/render-worker/server/ws_routes.py",
    "apps/render-worker/backends",
    "scripts",
]

#: 问题路径含任一子串即排除（vendored 上游源码）
EXCLUDE_SUBSTRINGS = [
    "apps/brain-server/app/services/ai_lab/sensevoice/",
]


def collect(paths: list[Path]) -> list[str]:
    lines: list[str] = []
    for path in paths:
        if not path.exists():
            lines.append(f"[lint] 扫描目标不存在: {path}")
            continue
        proc = subprocess.run(
            [sys.executable, "-m", "pyflakes", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        for line in proc.stdout.splitlines():
            if line.strip() and not any(ex in line for ex in EXCLUDE_SUBSTRINGS):
                lines.append(line)
    return lines


def main() -> int:
    verbose = "--verbose" in sys.argv
    targets = [REPO / p for p in SCAN_PATHS]
    problems = collect(targets)
    if verbose:
        for line in problems:
            print(line)
    if any(line.startswith("[lint]") for line in problems):
        for line in problems:
            if line.startswith("[lint]"):
                print(line)
        return 2
    print(f"[lint] {len(problems)} 个问题")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
