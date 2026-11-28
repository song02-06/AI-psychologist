"""形象注册表：avatar_id → AvatarManifest → LiveTalking 会话参数。

v2.5 目标架构 §五.4：渲染进程按 avatar_id 动态选择形象；清单驱动
customopt（姿态底板）与数据目录，替代旧的静态 customvideo_config.json。

- 本地布局：``assets/avatars/<avatar_id>/avatar.yaml``（清单）+ ``states/``
  （姿态素材，随仓分发）；数据目录（idle 帧/坐标）体积大，支持通过
  清单 ``data_dir`` 指向外部位置（见 default_coach 示例）。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from mindbridge.contracts.avatar import AvatarManifest, AvatarManifestError, list_manifests

log = logging.getLogger("render-worker.avatar-registry")

#: Monorepo 形象资产根（可用 MB_AVATARS_ROOT 覆盖，测试用）
REPO_ROOT = Path(__file__).resolve().parents[2]
AVATARS_ROOT = Path(os.environ.get("MB_AVATARS_ROOT", REPO_ROOT / "assets" / "avatars"))

#: 未指定 avatar_id 时的默认形象
DEFAULT_AVATAR_ID = os.environ.get("MB_DEFAULT_AVATAR", "default_coach")

_cache: dict[str, AvatarManifest] = {}


def list_avatars() -> list[AvatarManifest]:
    """扫描 assets/avatars/ 返回全部可用形象清单（契约层实现，无效跳过）。"""
    return list_manifests(AVATARS_ROOT)


def get_manifest(avatar_id: str | None) -> AvatarManifest:
    """按 id 取清单；未知 id 回退默认形象（不可用则抛错）。"""
    avatar_id = avatar_id or DEFAULT_AVATAR_ID
    if avatar_id in _cache:
        return _cache[avatar_id]
    try:
        manifest = AvatarManifest.from_yaml(AVATARS_ROOT / avatar_id / "avatar.yaml")
    except AvatarManifestError:
        if avatar_id == DEFAULT_AVATAR_ID:
            raise
        log.warning("[avatars] 形象 %s 不存在，回退默认形象 %s", avatar_id, DEFAULT_AVATAR_ID)
        manifest = AvatarManifest.from_yaml(AVATARS_ROOT / DEFAULT_AVATAR_ID / "avatar.yaml")
    _cache[avatar_id] = manifest
    return manifest


def manifest_to_customopt(manifest: AvatarManifest) -> list[dict[str, Any]]:
    """清单 → LiveTalking customopt 结构（wav2lip 后端的姿态底板）。

    仅导出声明了 audiotype 的姿态；素材路径用绝对路径（避免 CWD 依赖）。
    """
    customopt: list[dict[str, Any]] = []
    for state, spec in manifest.state_map.items():
        if spec.audiotype is None or not spec.video or not spec.audio:
            continue
        video_path = (manifest.root / spec.video).resolve()
        audio_path = (manifest.root / spec.audio).resolve()
        if not video_path.is_dir() or not audio_path.is_file():
            log.warning("[avatars] 姿态 %s 素材缺失，跳过: %s", state, video_path)
            continue
        customopt.append({
            "audiotype": int(spec.audiotype),
            "imgpath": str(video_path),
            "audiopath": str(audio_path),
        })
    return customopt


def avatar_data_dir(manifest: AvatarManifest, data_root: str) -> str:
    """形象数据目录（idle 帧/face 帧/坐标）。清单 data_dir 为相对其根目录的
    相对路径时按形象根解析；绝对路径直接使用。"""
    data_dir = getattr(manifest, "data_dir", None) or manifest.avatar_id
    p = Path(data_dir)
    if not p.is_absolute():
        p = Path(data_root) / p
    return str(p.resolve())
