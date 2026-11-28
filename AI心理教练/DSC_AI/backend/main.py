"""DSC_AI 启动入口（基于 Pipecat 官方 runner 模式）。

启动：``python backend/main.py -t webrtc``
浏览器打开 Pipecat 测试客户端（默认 http://localhost:7860/client/）即可开口测试
全双工 / 打断 / 延迟。

阶段 0 默认：ASR=funasr(本地) + LLM=deepseek(云端) + TTS=minimax(云端带口型)。
"""
from __future__ import annotations

import logging

from dotenv import load_dotenv

from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.transports.base_transport import BaseTransport, TransportParams

load_dotenv(override=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
log = logging.getLogger("dsc-main")

from backend import config
from backend.pipeline.builders import build_pipeline


def _transport_params() -> dict:
    """按传输类型延迟构造 TransportParams（与官方 voice-agent 一致）。"""
    return {
        "webrtc": lambda: TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        ),
    }


async def run_bot(transport: BaseTransport, runner_args):
    log.info(
        "启动 bot | asr=%s llm=%s tts=%s vad_stop=%.2fs 情绪旁路=%s",
        config.settings.asr_provider,
        config.settings.llm_provider,
        config.settings.tts_provider,
        config.settings.vad_stop_secs,
        config.settings.enable_emotion_sidecar,
    )

    pipeline, context, _components = build_pipeline(transport, config.settings)

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        idle_timeout_secs=runner_args.pipeline_idle_timeout_secs,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    from pipecat.workers.runner import WorkerRunner

    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        log.info("客户端已连接")
        # 开场白：让数字人主动打招呼
        context.add_message(
            {"role": "developer", "content": "请先用温暖、口语化的语气向用户打个招呼，简短一点。"}
        )
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        log.info("客户端已断开")
        await runner.cancel()

    await runner.run()


async def bot(runner_args):
    """兼容 Pipecat Cloud 的入口。"""
    from pipecat.runner.utils import create_transport

    transport = await create_transport(runner_args, _transport_params())
    await run_bot(transport, runner_args)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
