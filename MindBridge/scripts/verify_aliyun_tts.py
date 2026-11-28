"""阿里云 TTS Provider 连通性验证脚本（真实联网，仅手动运行，不属于测试套件）。

用法（需先配置环境变量 ALIYUN_TOKEN_PLAN_API_KEY）：

    $env:PYTHONPATH = "<repo>/MindBridge"
    python scripts/verify_aliyun_tts.py --text "你好，我是你的心理教练" \
        --style-emotion 温和 --rate "-10%"
    python scripts/verify_aliyun_tts.py --text "测试打断" --cancel-after-ms 800

退出码：0=成功（含取消测试完成）；2=配置错误或连接失败（附明确原因）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="验证阿里云 DashScope 实时 TTS（ALIYUN_TOKEN_PLAN_API_KEY 必配）"
    )
    parser.add_argument("--text", default="你好，我是你的心理教练，今天感觉怎么样？",
                        help="待合成文本（默认一句示例）")
    parser.add_argument("--style-emotion", default="",
                        help="语气标签透传给 dashscope（如 温和/平静/中性）")
    parser.add_argument("--rate", default="",
                        help="语速透传给 dashscope（如 -10%% / +0%%）")
    parser.add_argument("--cancel-after-ms", type=int, default=0,
                        help=">0 时在该毫秒后取消合成，验证 cancel 语义")
    parser.add_argument("--timeout", type=float, default=30.0,
                        help="等待响应的总超时（秒）")
    return parser


async def _verify(args: argparse.Namespace) -> int:
    # 放在函数内导入：--help 无需 PYTHONPATH 也能运行
    from mindbridge.providers.tts import AliyunTTS, TTSConfigError, TTSRequestError
    from mindbridge.providers.tts.base import TTSStyle

    style = TTSStyle(
        emotion=args.style_emotion or None,
        rate=args.rate or None,
    ).as_mapping()

    provider = AliyunTTS()
    t0 = time.monotonic()
    state = {"first_ms": None, "bytes": 0, "chunks": 0, "cancelled": False}

    async def consume() -> None:
        async for chunk in provider.stream(args.text, style, request_id="verify"):
            if state["first_ms"] is None:
                state["first_ms"] = (time.monotonic() - t0) * 1000.0
            state["bytes"] += len(chunk.data)
            state["chunks"] += 1

    consumer = asyncio.ensure_future(consume())
    if args.cancel_after_ms and args.cancel_after_ms > 0:
        await asyncio.sleep(args.cancel_after_ms / 1000.0)
        await provider.cancel("verify")
        state["cancelled"] = True

    try:
        await asyncio.wait_for(asyncio.shield(consumer), timeout=args.timeout)
    except asyncio.CancelledError:
        pass  # 取消测试的预期路径：生成器在 cancel 后停止
    except asyncio.TimeoutError:
        print(f"错误: 等待响应超过 {args.timeout}s（网络或 dashscope 服务异常）", file=sys.stderr)
        return 2
    except TTSConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except TTSRequestError as exc:
        print(f"连接/请求失败: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # 验证脚本：任何未预期异常都转为明确失败
        print(f"未知错误: {exc!r}", file=sys.stderr)
        return 2

    first_ms = state["first_ms"] or provider.first_packet_ms.get("verify")
    duration_s = state["bytes"] / (2 * 16_000)
    print(f"模型: {provider._model}")
    print(f"首包延迟: {first_ms:.0f} ms" if first_ms is not None else "首包延迟: 未收到音频")
    print(f"音频块数: {state['chunks']}")
    print(f"总音频字节: {state['bytes']}")
    print(f"音频时长估算: {duration_s:.2f} s")
    print("采样率: 16000 Hz（dashscope 输出 24kHz，已重采样）")
    print(f"取消测试: {'已执行（流式合成被中止，无异常）' if state['cancelled'] else '未执行（--cancel-after-ms=0）'}")
    return 0


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    return asyncio.run(_verify(args))


if __name__ == "__main__":
    sys.exit(main())
