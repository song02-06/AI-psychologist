"""V3 契约回归测试（v2.5 §五.1/五.3：AvatarManifest / 语义行为指令）。"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from mindbridge.contracts.avatar import (
    AvatarManifest,
    AvatarManifestError,
    list_manifests,
)
from mindbridge.contracts.behavior import BehaviorCommand


VALID_YAML = textwrap.dedent("""\
    avatar_id: demo
    name: 演示形象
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
      rate: "-5%"
""")


def _write(tmp_path: Path, content: str = VALID_YAML) -> Path:
    p = tmp_path / "avatar.yaml"
    p.write_text(content, encoding="utf-8")
    return p


def test_manifest_parse_and_state_resolution(tmp_path):
    m = AvatarManifest.from_yaml(_write(tmp_path))
    assert m.avatar_id == "demo"
    assert m.backend == "wav2lip"
    assert m.data_dir == "demo_data"
    assert m.resolve_audiotype("nod") == 3
    assert m.resolve_audiotype("listen") == 2
    assert m.resolve_audiotype("unknown") is None
    # 声线人设绑定
    assert m.voice_profile.voice_id == "zh-CN-XiaoxiaoNeural"
    assert m.voice_profile.rate == "-5%"


def test_manifest_missing_idle_rejected(tmp_path):
    bad = textwrap.dedent("""\
        avatar_id: demo
        name: 演示形象
        backend: wav2lip
        state_map:
          listen:
            video: states/listen
            audio: states/listen.wav
            audiotype: 2
    """)
    with pytest.raises(AvatarManifestError, match="idle"):
        AvatarManifest.from_yaml(_write(tmp_path, bad))


def test_manifest_missing_file_rejected(tmp_path):
    with pytest.raises(AvatarManifestError):
        AvatarManifest.from_yaml(tmp_path / "avatar.yaml")


def test_behavior_command_wire_roundtrip():
    cmd = BehaviorCommand(state="nod", emotion="sad", intensity=0.8, reason="emotion:sad")
    wire = cmd.to_wire()
    assert wire == {
        "cmd": "set_behavior",
        "state": "nod",
        "emotion": "sad",
        "intensity": 0.8,
        "reason": "emotion:sad",
        "params": {},
    }
    back = BehaviorCommand.from_wire(wire)
    assert back.state == "nod" and back.emotion == "sad"
    # 非法负载拒绝
    with pytest.raises(ValueError):
        BehaviorCommand.from_wire({"cmd": "other"})


def test_behavior_command_intensity_clamped():
    cmd = BehaviorCommand(state="smile", intensity=2.0)
    assert cmd.intensity == 1.0


def test_behavior_command_of_directive():
    class Directive:
        avatar_audiotype = "smile"
        tts_emotion = "积极"
        source = "emotion:happy"

    cmd = BehaviorCommand.of_directive(Directive())
    assert cmd.state == "smile"
    assert cmd.emotion == "积极"


def test_list_manifests_skips_invalid_packages(tmp_path):
    """扫描器：坏形象包跳过、好形象包保留（v2.6 收敛实现）。"""
    good = tmp_path / "good"
    good.mkdir()
    (good / "avatar.yaml").write_text(VALID_YAML, encoding="utf-8")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "avatar.yaml").write_text("avatar_id: [broken", encoding="utf-8")
    no_idle = tmp_path / "no_idle"
    no_idle.mkdir()
    (no_idle / "avatar.yaml").write_text(
        "avatar_id: x\nname: x\nstate_map:\n  listen:\n    audiotype: 2\n",
        encoding="utf-8",
    )
    manifests = list_manifests(tmp_path)
    # VALID_YAML 声明 avatar_id=demo（清单字段优先于目录名）
    assert [m.avatar_id for m in manifests] == ["demo"]


def test_list_manifests_missing_root(tmp_path):
    assert list_manifests(tmp_path / "nope") == []
