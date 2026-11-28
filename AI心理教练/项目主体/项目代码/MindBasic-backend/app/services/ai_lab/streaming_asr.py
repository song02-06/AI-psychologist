"""SenseVoice 分块增量转写（全双工 Phase 2 上行链路）。

SenseVoice 是非流式整句模型，这里的「流式转写」实现为：

- 说话过程中对「最近窗口」（上限 12s，防 CPU 成本随轮次增长）做增量推理，
  产出部分字幕（``vc_asr_stream`` is_final=False），供前端实时字幕与
  SemanticPausePolicy 判断句子是否完结；
- 句末的整句重识别复用主管线自身的 ASR（对完整轮次 WAV 的转写），
  同一份音频不做两次全量推理——部分转写与最终转写天然分工。

约束：
- 推理全部进线程池，绝不阻塞事件循环；
- 部分转写限频：最短 600ms 间隔、且距离上次至少新增 800ms 音频；
- 同一轮只保留最新一次部分转写任务，迟到结果直接丢弃（seq 校验）；
- 本模块不持有任何 MindBridge / socket 依赖，转写函数可注入（测试友好）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
import wave
from typing import Any, Awaitable, Callable

log = logging.getLogger("ai-lab.streaming-asr")

PCM_SAMPLE_RATE = 16_000
PCM_FRAME_BYTES = 640          # 20ms @16k/16bit/单声道
PARTIAL_MIN_MS = 600           # 转写的最小音频长度
PARTIAL_INTERVAL_MS = 800      # 两次部分转写之间的最小新增音频
PARTIAL_WINDOW_BYTES = 12 * 50 * PCM_FRAME_BYTES  # 12s 窗口上限

#: 转写函数签名：transcribe(wav_path) -> {"text": str, "emo": str, ...}
TranscribeFn = Callable[[str], dict[str, Any]]
#: 部分转写回调：async fn(turn_id, text, emo)
PartialCallback = Callable[[int, str, str], Awaitable[None]]


def _write_wav(pcm: bytes) -> str:
    """把 16k/16bit/单声道 PCM 字节流落盘为 WAV，返回路径（调用方负责清理）。

    使用 tempfile.gettempdir()（而非环境变量 TEMP）：本机 python 子进程的
    TEMP 可能指向不可写的 AppData 目录（DSH 沙箱差异），gettempdir 解析
    出的目录与 upload_store 一致、已验证可写。
    """
    import tempfile
    path = os.path.join(
        tempfile.gettempdir(),
        f"streaming_asr_{uuid.uuid4().hex}.wav",
    )
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(PCM_SAMPLE_RATE)
        wf.writeframes(pcm)
    return path


class DuplexAsrSession:
    """单会话的流式转写调度器（单事件循环内使用）。"""

    def __init__(
        self,
        *,
        on_partial: PartialCallback | None = None,
        transcribe: TranscribeFn | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        if transcribe is None:
            from app.services.ai_lab import sensevoice_service

            transcribe = sensevoice_service.transcribe
        self._transcribe = transcribe
        self._on_partial = on_partial
        self._loop = loop

        self._buffer = bytearray()          # 当前轮次 PCM（SPEECH_START 起）
        self._turn_id = 0
        self._active = False                # 当前轮次说话中
        self._speech_generation = 0         # 每轮 SPEECH_START 递增（判停确认用）
        self._last_partial_len = 0
        self._last_partial_at = 0.0
        self._pending: asyncio.Future | None = None
        self._partial_seq = 0
        self._latest_partial_text = ""

    # ─── 会话状态推进（由 vc_pcm_frame 处理函数驱动）───────────────

    def set_turn_id(self, turn_id: int) -> None:
        self._turn_id = turn_id

    def speech_start(self, preroll_pcm: bytes = b"") -> None:
        """新一段语音开始：清空旧缓冲，保留 200ms 预滚（防吞首字）。"""
        self._speech_generation += 1
        self._active = True
        self._buffer = bytearray(preroll_pcm)
        self._last_partial_len = 0
        self._last_partial_at = 0.0
        self._latest_partial_text = ""

    def feed(self, pcm: bytes) -> None:
        """累积本轮音频；达到限频条件时调度一次部分转写。"""
        if not self._active:
            return
        self._buffer.extend(pcm)
        now = time.monotonic()
        since_last_ms = (now - self._last_partial_at) * 1000.0
        if len(self._buffer) < PARTIAL_MIN_MS // 20 * PCM_FRAME_BYTES:
            return
        if self._pending is not None and not self._pending.done():
            return  # 上一次部分转写仍在跑：丢弃本次调度（只保留最新优先）
        if (
            self._last_partial_len == 0
            or len(self._buffer) - self._last_partial_len >= PARTIAL_INTERVAL_MS // 20 * PCM_FRAME_BYTES
        ) and since_last_ms >= PARTIAL_MIN_MS:
            self._schedule_partial()

    def speech_end(self) -> None:
        """本段语音结束：停止部分转写调度（缓冲保留，供调用方按 seq 切片）。"""
        self._active = False
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()

    def is_speech_active(self) -> bool:
        return self._active

    @property
    def speech_generation(self) -> int:
        return self._speech_generation

    @property
    def latest_partial_text(self) -> str:
        return self._latest_partial_text

    def sentence_incomplete(self) -> bool:
        """最近部分转写是否看起来句子未完结（语义判停：未完结 → 延长确认）。"""
        text = self._latest_partial_text.strip()
        if not text:
            return True
        return not text[-1] in "。！？；…!?;."

    # ─── 部分转写 ──────────────────────────────────────────────────

    def _schedule_partial(self) -> None:
        window = bytes(self._buffer[-PARTIAL_WINDOW_BYTES:])
        seq = self._partial_seq + 1
        self._partial_seq = seq
        self._last_partial_len = len(self._buffer)
        self._last_partial_at = time.monotonic()

        def _run() -> dict[str, Any] | None:
            wav_path = _write_wav(window)
            try:
                return self._transcribe(wav_path)
            finally:
                try:
                    os.remove(wav_path)
                except OSError:
                    pass

        loop = self._loop or asyncio.get_running_loop()
        future = loop.run_in_executor(None, _run)
        self._pending = future

        async def _collect() -> None:
            try:
                result = await asyncio.wrap_future(future)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                log.warning("[StreamingAsr] 部分转写失败: %s", exc)
                return
            if self._pending is not future or seq != self._partial_seq:
                return  # 已被更新的部分转写取代
            self._pending = None
            if not result or not result.get("text", "").strip():
                return
            text = result["text"].strip()
            emo = str(result.get("emo") or "neutral")
            self._latest_partial_text = text
            if self._on_partial is not None:
                try:
                    await self._on_partial(self._turn_id, text, emo)
                except Exception:
                    log.exception("[StreamingAsr] 部分转写回调失败")

        asyncio.ensure_future(_collect())

    def reset(self) -> None:
        """会话重置：作废在途部分转写并清空状态。"""
        self._active = False
        self._speech_generation += 1
        self._partial_seq += 1
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()
        self._pending = None
        self._buffer = bytearray()
        self._latest_partial_text = ""


def slice_turn_pcm(
    pcm_buffer: bytes | bytearray,
    *,
    start_seq: int,
    end_seq: int,
) -> bytes | None:
    """按 VAD 帧序号从会话 PCM 缓冲切出本轮音频（含 200ms 预滚与尾静音）。

    帧序号为会话级单调（VAD 不跨轮 reset）；pcm_buffer 上限 60s，
    若预滚起点已滚出缓冲则从缓冲起点切（长会话极端情况下的兜底）。
    """
    pre_frames = 10  # 200ms 预滚
    # 有效语音时长按「语音段跨度」判定（不含预滚/尾静音）：短于 250ms
    # 过滤按键声/噪声误触发（v2改进 Phase 2）
    if (end_seq - start_seq) * 20 < 250:
        return None
    start_byte = max(0, (start_seq - pre_frames) * PCM_FRAME_BYTES)
    end_byte = min(len(pcm_buffer), end_seq * PCM_FRAME_BYTES)
    if start_byte >= end_byte:
        return None
    return bytes(pcm_buffer[start_byte:end_byte])


def write_turn_wav(pcm: bytes) -> str:
    """把本轮 PCM 写入 vc_uploads 目录（走既有上传生命周期，管线结束自动清理）。"""
    from app.services.ai_lab import upload_store

    file_id = uuid.uuid4().hex
    path = upload_store.UPLOAD_DIR / f"{file_id}.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(PCM_SAMPLE_RATE)
        wf.writeframes(pcm)
    return str(path)
