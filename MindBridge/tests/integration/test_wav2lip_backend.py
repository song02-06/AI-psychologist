"""wav2lip 渲染后端适配器单测（v2.6 Stage D：AvatarRenderBackend 委托语义）。

被测模块位于 render-worker，但只依赖 mindbridge 契约 + numpy（会话对象
注入），可在本 venv 直接测；渲染循环不做真实推理。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "render-worker"))

from backends.base import BackendError, create_backend  # noqa: E402
from backends.wav2lip.backend import Wav2LipBackend  # noqa: E402
from mindbridge.contracts.avatar import AvatarManifest  # noqa: E402
from mindbridge.contracts.behavior import BehaviorCommand  # noqa: E402


class FakeSession:
    def __init__(self) -> None:
        self.frames: list[np.ndarray] = []
        self.audiotypes: list[int] = []
        self.flushes = 0
        self._speaking = False

    def put_audio_frame(self, frame, datainfo):
        self.frames.append(np.asarray(frame).copy())

    def set_custom_state(self, audiotype, reinit=True):
        self.audiotypes.append(audiotype)

    def flush_talk(self):
        self.flushes += 1

    def is_speaking(self) -> bool:
        return self._speaking


class FakeManifest:
    def __init__(self, mapping: dict[str, int]) -> None:
        self._mapping = mapping

    def resolve_audiotype(self, state: str) -> int | None:
        return self._mapping.get(state)


def _run(coro_factory):
    return asyncio.run(coro_factory())


def test_registered_in_backends():
    assert create_backend("wav2lip").name == "wav2lip"


def test_push_pcm_frame_delegates_and_validates_shape():
    async def scenario():
        session = FakeSession()
        backend = Wav2LipBackend(session=session)
        await backend.push_pcm_frame(np.zeros(320, dtype=np.float32))
        assert len(session.frames) == 1
        assert session.frames[0].shape == (320,)
        with pytest.raises(BackendError):
            await backend.push_pcm_frame(np.zeros(640, dtype=np.float32))

    _run(scenario)


def test_set_behavior_translates_via_manifest():
    async def scenario():
        session = FakeSession()
        backend = Wav2LipBackend(session=session)
        await backend.load_avatar(AvatarManifest(avatar_id="x", name="x"))  # type: ignore[call-arg]
        backend._manifest = FakeManifest({"nod": 3, "idle": 0})  # type: ignore[assignment]
        await backend.set_behavior(BehaviorCommand(state="nod"))
        assert session.audiotypes == [3]
        # 未知姿态 → idle 兜底
        await backend.set_behavior(BehaviorCommand(state="unknown"))
        assert session.audiotypes == [3, 0]

    _run(scenario)


def test_interrupt_and_is_speaking_delegate():
    async def scenario():
        session = FakeSession()
        session._speaking = True
        backend = Wav2LipBackend(session=session)
        assert backend.is_speaking() is True
        await backend.interrupt()
        assert session.flushes == 1
        # 未挂会话时 is_speaking 返回 False（不抛错）
        assert Wav2LipBackend(session=None).is_speaking() is False

    _run(scenario)
