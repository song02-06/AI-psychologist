"""形象目录 API（v2.5 §五.4）：主脑按资产包清单枚举可用形象。

与 render-worker/avatar_registry 的职责边界：那边负责「渲染会话构建」
（manifest → customopt/数据目录）；这边负责「对外目录」（/api/avatars）。
两者共用同一份清单契约与扫描实现（mindbridge.contracts.avatar）。
"""

from __future__ import annotations

import os
from pathlib import Path

from mindbridge.contracts.avatar import AvatarManifest, list_manifests

# 本文件位于 <repo>/apps/brain-server/app/services/ → parents[4] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]
AVATARS_ROOT = Path(os.environ.get("MB_AVATARS_ROOT", REPO_ROOT / "assets" / "avatars"))


def list_avatars() -> list[AvatarManifest]:
    """扫描 assets/avatars/ 返回可用形象（无效清单由契约层跳过）。"""
    return list_manifests(AVATARS_ROOT)


def avatar_payloads() -> list[dict]:
    """/api/avatars 响应负载。"""
    return [
        {
            "id": m.avatar_id,
            "name": m.name,
            "backend": m.backend,
            "preview_image": m.preview_image,
            "voice": {
                "engine": m.voice_profile.engine,
                "voice_id": m.voice_profile.voice_id,
                "rate": m.voice_profile.rate,
            },
        }
        for m in list_avatars()
    ]
