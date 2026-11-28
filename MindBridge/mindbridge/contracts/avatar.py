"""V3 形象资产清单协议（v2.5 §五.1）。

每个数字人形象都是 ``assets/avatars/<avatar_id>/`` 下一个自包含目录，
通过 ``avatar.yaml`` 声明元数据。清单是渲染后端（wav2lip/musetalk/
liveportrait）与主脑（行为指令翻译、声线人设注入）之间的唯一契约：

- ``state_map``：语义姿态状态（listen/nod/smile/serious…）→ 素材片段或
  渲染参数；语义层与具体引擎解耦（§五.3）。
- ``voice_profile``：声线与人设绑定——换形象即换声音与性格（§五.1）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class AvatarManifestError(ValueError):
    """avatar.yaml 缺失、格式非法或字段不全。"""


#: 语义姿态状态的可选值（渲染后端可扩展，未知状态由后端降级为 idle）
KNOWN_STATES = ("idle", "listen", "nod", "smile", "serious", "comfort", "think")


@dataclass(slots=True)
class AvatarStateDef:
    """一个语义姿态在该形象下的渲染素材定义。"""

    state: str
    #: 素材片段路径（相对 avatar 目录）；wav2lip 后端 = 帧序列目录 + 可选静音循环
    video: str | None = None
    audio: str | None = None
    #: 旧版 LiveTalking 整数 audiotype（仅 wav2lip 后端的翻译目标，§五.3）
    audiotype: int | None = None
    #: 姿态参数（musetalk/liveportrait 后端使用：如幅度/速度）
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class VoiceProfile:
    """声线与人设绑定：换形象即换声音与性格。"""

    engine: str = "edge"            # edge / aliyun / (V3) voice_clone
    voice_id: str = "zh-CN-XiaoxiaoNeural"
    rate: str = "+0%"
    ref_audio: str | None = None    # V3 声音复刻参考音频路径
    persona_prompt: str | None = None  # 注入 coach_flow 的角色提示词


@dataclass(slots=True)
class AvatarManifest:
    """``avatar.yaml`` 的解析结果（只读视图）。"""

    avatar_id: str
    name: str
    backend: str = "wav2lip"
    preview_image: str | None = None
    #: 形象数据目录（idle 帧/face 帧/坐标）；相对路径按 avatar 目录解析，
    #: 绝对路径直接使用（大体积素材可放仓外，见 default_coach 示例）
    data_dir: str | None = None
    state_map: dict[str, AvatarStateDef] = field(default_factory=dict)
    voice_profile: VoiceProfile = field(default_factory=VoiceProfile)
    root: Path | None = None        # avatar 目录绝对路径（loader 填充）

    @classmethod
    def from_yaml(cls, path: str | Path) -> "AvatarManifest":
        """解析并校验一个形象包。字段缺失/类型错误抛 AvatarManifestError。"""
        p = Path(path)
        if not p.is_file():
            raise AvatarManifestError(f"清单不存在: {p}")
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise AvatarManifestError(f"YAML 解析失败 {p}: {exc}") from exc
        if not isinstance(raw, dict):
            raise AvatarManifestError(f"{p} 内容不是映射")

        avatar_id = str(raw.get("avatar_id") or p.parent.name)
        name = str(raw.get("name") or avatar_id)
        backend = str(raw.get("backend") or "wav2lip")
        preview = raw.get("preview_image")

        state_map: dict[str, AvatarStateDef] = {}
        raw_states = raw.get("state_map") or {}
        if not isinstance(raw_states, dict):
            raise AvatarManifestError(f"{p}: state_map 必须是映射")
        for state, spec in raw_states.items():
            if not isinstance(spec, dict):
                raise AvatarManifestError(f"{p}: state_map.{state} 必须是映射")
            state_map[str(state)] = AvatarStateDef(
                state=str(state),
                video=spec.get("video"),
                audio=spec.get("audio"),
                audiotype=spec.get("audiotype"),
                params=dict(spec.get("params") or {}),
            )
        for state in KNOWN_STATES:
            if state not in state_map:
                # 未声明的姿态在加载时报错？不——语义降级由后端处理；
                # 清单只声明"存在"的素材。idle 是必须的：
                if state == "idle":
                    raise AvatarManifestError(f"{p}: state_map 缺少必需的 idle 姿态")

        voice_raw = raw.get("voice_profile") or {}
        if not isinstance(voice_raw, dict):
            raise AvatarManifestError(f"{p}: voice_profile 必须是映射")
        voice = VoiceProfile(
            engine=str(voice_raw.get("engine") or "edge"),
            voice_id=str(voice_raw.get("voice_id") or "zh-CN-XiaoxiaoNeural"),
            rate=str(voice_raw.get("rate") or "+0%"),
            ref_audio=voice_raw.get("ref_audio"),
            persona_prompt=voice_raw.get("persona_prompt"),
        )

        return cls(
            avatar_id=avatar_id,
            name=name,
            backend=backend,
            preview_image=str(preview) if preview else None,
            data_dir=raw.get("data_dir"),
            state_map=state_map,
            voice_profile=voice,
            root=p.parent.resolve(),
        )

    def resolve_state(self, state: str) -> AvatarStateDef | None:
        """语义姿态 → 素材定义；未知姿态返回 None（后端降级 idle）。"""
        return self.state_map.get(state)

    def resolve_audiotype(self, state: str) -> int | None:
        """语义姿态 → 旧版整数 audiotype（wav2lip 后端翻译用，§五.3）。"""
        spec = self.resolve_state(state)
        return spec.audiotype if spec is not None else None


def load_manifest(avatar_root: str | Path) -> AvatarManifest:
    """加载 ``<avatar_root>/avatar.yaml``（主脑 /api/avatars 与渲染后端共用入口）。"""
    root = Path(avatar_root)
    return AvatarManifest.from_yaml(root / "avatar.yaml")


def list_manifests(avatars_root: str | Path) -> list[AvatarManifest]:
    """扫描 ``<avatars_root>/*/avatar.yaml`` 返回全部有效清单。

    无效清单（缺失/格式错/缺 idle）静默跳过——目录里放一个坏形象包不应
    拖垮整个目录接口；调用方如需告警可自行对比目录数。brain-server 的
    avatar_catalog 与 render-worker 的 avatar_registry 共用本实现（v2.6
    收敛前两处各写一份）。
    """
    root = Path(avatars_root)
    manifests: list[AvatarManifest] = []
    if not root.is_dir():
        return manifests
    for yaml_path in sorted(root.glob("*/avatar.yaml")):
        try:
            manifests.append(AvatarManifest.from_yaml(yaml_path))
        except AvatarManifestError:
            continue
    return manifests
