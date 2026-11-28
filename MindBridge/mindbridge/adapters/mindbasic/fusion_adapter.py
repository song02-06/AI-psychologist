"""融合适配器：EmotionBuffer 快照 → MindBasic fusion_service 入参（评审 v1.1 §3.6）。

评审结论：最终融合计算复用 MindBasic ``fusion_service.fuse``（权威实现），
桥接层只负责把零等待快照翻译成 fuse 的入参结构。本适配器：

- 从 ``snapshot.effective_observations()`` 构造 text/voice/sv_emo 三个 result dict
  （与 MindBasic text_emotion_service / emotion2vec_service / SenseVoice 输出同构）；
- 视觉观测未通过时效门控时 ``include_facial=False``——被门控排除的视觉信号
  不允许静默参与 MindBasic 的面部缓冲聚合（§3.6 门控语义必须贯穿到融合）；
- 快照无任何有效观测时不调用 fuse，返回 ``fusion=None``（评审结论：
  无可靠情感证据时不强行预测中性，也不复用旧轮次结论）。

默认融合函数懒导入 ``app.services.ai_lab.fusion_service.fuse``：import 失败抛
``FusionUnavailableError``——本包被 LiveTalking 环境 import 时不会误触 MindBasic 依赖。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from mindbridge.core.emotion_buffer import FusedEmotionSnapshot, Modality

log = logging.getLogger("mindbridge.fusion_adapter")

#: MindBasic fuse 的签名（app/services/ai_lab/fusion_service.py:85）：
#: fuse(text_result, voice_result, sv_emo_result, sid, record_start_ts, record_end_ts,
#:      *, weights_override=None, temperature=None, include_facial=True) -> dict
FusionFn = Callable[..., dict[str, Any]]


class FusionUnavailableError(RuntimeError):
    """MindBasic fusion_service 不可导入（非 MindBasic 宿主环境）。"""


class FusionAdapter:
    """快照 → MindBasic fuse 的薄适配层；融合数学完全留在 MindBasic 侧。"""

    def __init__(self, fusion_fn: FusionFn | None = None) -> None:
        self._fusion_fn = fusion_fn

    def _ensure_loaded(self) -> FusionFn:
        if self._fusion_fn is None:
            try:
                from app.services.ai_lab.fusion_service import fuse  # noqa: PLC0415
            except ImportError as exc:
                raise FusionUnavailableError(
                    "无法导入 app.services.ai_lab.fusion_service.fuse："
                    "MindBasic 融合服务不在当前 Python 路径中"
                ) from exc
            self._fusion_fn = fuse
        return self._fusion_fn

    async def fuse(
        self,
        snapshot: FusedEmotionSnapshot,
        sid: str,
        record_start_ts: float,
        record_end_ts: float,
        *,
        temperature: float | None = None,
        weights_override: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """把快照翻译成 MindBasic fuse 入参并调用；返回 ``{"fusion": 原返回值, "gate_meta": ...}``。

        MindBasic fuse 是纯 CPU 同步计算，本方法为 async 仅为与编排层任务接口对齐。
        """
        observations = snapshot.effective_observations()
        text_obs = observations.get(Modality.TEXT)
        voice_obs = observations.get(Modality.VOICE)
        visual_obs = observations.get(Modality.VISUAL)

        text_result: dict[str, Any] = (
            {"probabilities": text_obs.prob_map()} if text_obs is not None else {"probabilities": {}}
        )
        voice_result: dict[str, Any] = (
            {"probabilities": voice_obs.prob_map()} if voice_obs is not None else {"probabilities": {}}
        )
        sv_emo_result: dict[str, Any] = (
            {"emotion": voice_obs.primary_label()} if voice_obs is not None else {"emotion": None}
        )

        excluded = {
            modality.value: gate.excluded_reason
            for modality, gate in snapshot.gates.items()
            if not gate.fresh
        }
        gate_meta: dict[str, Any] = {
            "included": [modality.value for modality in observations],
            "excluded": excluded,
            "weights": snapshot.weights,
        }
        if not observations:
            log.info("[fusion_adapter] 无有效模态观测，跳过融合（§3.6 不强行预测）")
            return {"fusion": None, "gate_meta": gate_meta}

        # 视觉观测被门控排除（不新鲜/低置信/旧轮次）→ 面部模态不参与 MindBasic 融合
        include_facial = visual_obs is not None
        fusion_fn = self._ensure_loaded()
        result = fusion_fn(
            text_result,
            voice_result,
            sv_emo_result,
            sid,
            record_start_ts,
            record_end_ts,
            weights_override=weights_override,
            temperature=temperature,
            include_facial=include_facial,
        )
        return {"fusion": result, "gate_meta": gate_meta}
