"""形象目录与注册表单测（v2.6 Stage C/D：catalog + registry + 契约扫描收敛）。

registry 位于 render-worker 但模块级只依赖 mindbridge 契约（无渲染内核
import），可在本 venv 直接测；用 monkeypatch 指向临时资产目录。
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

# 本文件位于 apps/brain-server/tests/ → parents[3] = 仓库根
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps" / "render-worker"))

import avatar_registry as registry  # noqa: E402
from app.services import avatar_catalog as catalog  # noqa: E402

VALID_YAML = textwrap.dedent("""\
    avatar_id: demo
    name: 演示
    backend: wav2lip
    data_dir: demo_data
    state_map:
      idle:
        audiotype: 0
      listen:
        video: states/listen
        audio: states/listen.wav
        audiotype: 2
      nod:
        video: states/nod
        audio: states/nod.wav
        audiotype: 3
    voice_profile:
      engine: edge
      voice_id: zh-CN-XiaoxiaoNeural
      rate: "+0%"
""")


def _make_assets(tmp_path: Path) -> Path:
    root = tmp_path / "avatars"
    pkg = root / "demo"
    (pkg / "states" / "listen").mkdir(parents=True)
    (pkg / "states" / "nod").mkdir(parents=True)
    (pkg / "avatar.yaml").write_text(VALID_YAML, encoding="utf-8")
    (pkg / "states" / "listen.wav").write_bytes(b"RIFF" + b"\x00" * 40)
    (pkg / "states" / "nod.wav").write_bytes(b"RIFF" + b"\x00" * 40)
    return root


def test_catalog_payloads(tmp_path, monkeypatch):
    root = _make_assets(tmp_path)
    monkeypatch.setattr(catalog, "AVATARS_ROOT", root)
    payloads = catalog.avatar_payloads()
    assert len(payloads) == 1
    p = payloads[0]
    assert p["id"] == "demo" and p["backend"] == "wav2lip"
    assert p["voice"]["voice_id"] == "zh-CN-XiaoxiaoNeural"


def test_registry_manifest_to_customopt(tmp_path, monkeypatch):
    root = _make_assets(tmp_path)
    from mindbridge.contracts.avatar import AvatarManifest
    m = AvatarManifest.from_yaml(root / "demo" / "avatar.yaml")
    customopt = registry.manifest_to_customopt(m)
    audiotypes = sorted(c["audiotype"] for c in customopt)
    assert audiotypes == [2, 3]
    for c in customopt:
        assert str(root / "demo" / "states" / "listen") in c["imgpath"] or \
               str(root / "demo" / "states" / "nod") in c["imgpath"]


def test_registry_manifest_to_customopt_skips_missing_assets(tmp_path):
    from mindbridge.contracts.avatar import AvatarManifest

    # nod 素材缺失（只有目录声明，无实际 wav）→ 跳过该姿态
    root = tmp_path / "avatars"
    pkg = root / "demo"
    (pkg / "states" / "listen").mkdir(parents=True)
    (pkg / "states" / "nod").mkdir(parents=True)
    (pkg / "avatar.yaml").write_text(VALID_YAML, encoding="utf-8")
    (pkg / "states" / "listen.wav").write_bytes(b"RIFF" + b"\x00" * 40)
    m = AvatarManifest.from_yaml(pkg / "avatar.yaml")
    customopt = registry.manifest_to_customopt(m)
    assert [c["audiotype"] for c in customopt] == [2]


def test_registry_get_manifest_fallback_to_default(tmp_path, monkeypatch):
    root = _make_assets(tmp_path)
    monkeypatch.setattr(registry, "AVATARS_ROOT", root)
    monkeypatch.setattr(registry, "DEFAULT_AVATAR_ID", "demo")
    registry._cache.clear()
    m = registry.get_manifest("unknown_avatar")
    assert m.avatar_id == "demo"


def test_registry_get_manifest_missing_default_raises(tmp_path, monkeypatch):
    root = tmp_path / "empty"
    monkeypatch.setattr(registry, "AVATARS_ROOT", root)
    monkeypatch.setattr(registry, "DEFAULT_AVATAR_ID", "demo")
    registry._cache.clear()
    import pytest
    from mindbridge.contracts.avatar import AvatarManifestError
    with pytest.raises(AvatarManifestError):
        registry.get_manifest(None)
