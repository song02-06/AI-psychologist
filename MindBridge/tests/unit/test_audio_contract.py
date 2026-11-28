"""音频契约测试：PCM 上行协议 v1（评审 v1.1 §3.4）。"""

import io
import wave

import numpy as np
import pytest

from mindbridge.contracts.audio import (
    AudioChunk,
    AudioContractError,
    AudioFormat,
    PCM_FRAME_BYTES,
    PCM_FRAME_SAMPLES,
    PCM_SAMPLE_RATE,
    PcmAccumulator,
    iter_frames,
    validate_pcm_payload,
)


def test_pcm_frame_constants():
    """20ms@16kHz/16bit/单声道 = 320 样本 = 640 字节。"""
    assert PCM_FRAME_SAMPLES == 320
    assert PCM_FRAME_BYTES == 640
    assert PCM_SAMPLE_RATE * 20 // 1000 == PCM_FRAME_SAMPLES


def test_iter_frames_splits_and_drops_tail():
    data = b"\x00" * (640 * 3 + 100)
    frames = list(iter_frames(data))
    assert len(frames) == 3
    assert all(len(f) == 640 for f in frames)
    assert b"".join(frames) == data[: 640 * 3]


@pytest.mark.parametrize(
    "payload, aligned",
    [
        (b"", True),
        (b"\x00" * 640, False),
        (b"\x00" * 639, True),
        (b"\x00" * 1280, True),
        (b"\x00" * 640, True),
    ],
)
def test_validate_pcm_payload_edges(payload, aligned):
    """空/错位负载必须拒绝；整数倍帧放行（错位由 require_aligned 控制）。"""
    should_raise = not payload or (aligned and len(payload) % 640 != 0)
    if should_raise:
        with pytest.raises(AudioContractError):
            validate_pcm_payload(payload, require_aligned=aligned)
    else:
        validate_pcm_payload(payload, require_aligned=aligned)


def test_audio_chunk_float_conversion():
    """int16 → float32 换算正确且保持帧结构 (n,320)。"""
    raw = np.arange(-320, 320, dtype=np.int16).tobytes()  # 640 样本 = 2 帧
    chunk = AudioChunk(data=raw)
    frames = chunk.to_float32_frames()
    assert frames.shape == (2, 320)
    expected = np.arange(-320, 320, dtype=np.int16).astype(np.float32) / 32768.0
    assert np.allclose(frames.reshape(-1), expected)


def test_audio_chunk_wav_roundtrip():
    """WAV 容器往返无损（/humanaudio 降级路径的数据正确性）。"""
    raw = (np.sin(np.linspace(0, 100, 1600)) * 12000).astype(np.int16).tobytes()
    chunk = AudioChunk(data=raw)
    container = chunk.to_wav_container()
    with wave.open(io.BytesIO(container), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(wf.getnframes()) == raw


def test_wav_container_rejects_non_pcm():
    chunk = AudioChunk(data=b"\x00" * 640, format=AudioFormat.MP3)
    with pytest.raises(AudioContractError):
        chunk.to_wav_container()


def test_pcm_accumulator_reassembles_misaligned_feeds():
    """WS 分片不保证 640 字节对齐：累加器必须拼帧、seq 单调递增。"""
    acc = PcmAccumulator()
    # 三个不齐的分片，总长 640*2
    chunks = list(acc.feed(b"\x11" * 100)) + list(acc.feed(b"\x22" * 700)) + list(acc.feed(b"\x33" * 480))
    assert len(chunks) == 2
    assert all(c.is_frame_aligned() for c in chunks)
    assert [c.seq for c in chunks] == [0, 1]
    # 尾帧完整
    assert b"".join(c.data for c in chunks) == b"\x11" * 100 + b"\x22" * 700 + b"\x33" * 480


def test_pcm_accumulator_reset():
    acc = PcmAccumulator()
    list(acc.feed(b"\x00" * 100))
    acc.reset()
    chunks = list(acc.feed(b"\x00" * 640))
    assert len(chunks) == 1
    assert chunks[0].seq == 0
