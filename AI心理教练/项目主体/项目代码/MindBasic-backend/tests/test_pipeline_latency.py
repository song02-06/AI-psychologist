"""实时管线延迟优化的回归测试。

这一批改动全是"执行顺序"层面的：把本可以并行的东西从串行改成并行、把阻塞调用
挪出事件循环。这类改动的特点是没有新功能、也不容易从返回值上看出问题，
但一旦被后来的改动回退，延迟会悄悄变差且很难发现。

因此这里锁两类不变量：

1. **行为**：原生工作流预热的执行（配置与知识库索引提前初始化，且失败不打断通话）；
2. **结构**：管线里几处关键顺序（源码级断言）。

第 2 类用源码断言，而不是跑整条管线——完整管线要加载 SenseVoice / emotion2vec /
DeepFace 等重模型，单测代价过高；这一点与 ``test_runtime_guards`` /
``test_fallback_prompt`` 的处理方式一致。
"""

import asyncio
import inspect

from app.services.ai_lab import socket_events


_SRC = inspect.getsource(socket_events)


def _pos(needle: str) -> int:
    """返回片段在源码中的位置；不存在则断言失败（比 -1 更容易定位）。"""
    index = _SRC.find(needle)
    assert index >= 0, f"源码中找不到：{needle!r}"
    return index


# ============================================================
#  1) 原生工作流预热
# ============================================================
def test_warm_initializes_config_and_kb_index(monkeypatch):
    """预热要把配置与卡片索引都初始化一次（第一轮不必现场构建）。"""
    from app.services.ai_lab import kb_cards
    from app.services.ai_lab.coach_flow import config as coach_config

    called = {"config": 0, "kb": 0}
    monkeypatch.setattr(coach_config, "get_config", lambda: called.__setitem__("config", called["config"] + 1))
    monkeypatch.setattr(kb_cards, "load", lambda: called.__setitem__("kb", called["kb"] + 1) or {})

    asyncio.run(socket_events._warm_native_config())
    assert called == {"config": 1, "kb": 1}


def test_warm_failure_does_not_raise(monkeypatch):
    """预热失败只记日志：绝不能因为预热把通话打挂。"""
    from app.services.ai_lab import kb_cards

    def boom():
        raise RuntimeError("索引目录不可用")

    monkeypatch.setattr(kb_cards, "load", boom)
    asyncio.run(socket_events._warm_native_config())  # 不抛异常即通过


def test_warm_is_wired_into_call_start():
    """护栏：预热必须挂在通话开始，否则第一轮仍要现场初始化。"""
    assert "_warm_native_config()" in _SRC, "预热函数没有被调用"
    start = _pos("async def handle_vc_start")
    assert _SRC.find("_warm_native_config()", start) > -1, "预热没有放在 vc_start 里"


# ============================================================
#  2) 语调情感与 ASR 并行
# ============================================================
def test_voice_emotion_starts_before_asr():
    """语调情感分析只依赖音频，必须早于 await ASR 启动，才能与其重叠。"""
    voice_start = _pos("_voice_future = (")
    asr_call = _pos("asr_result = await loop.run_in_executor(None, _sv.transcribe")
    assert voice_start < asr_call, (
        "语调情感仍在 ASR 之后启动——两者本可并行，回退会直接增加首字延迟"
    )


def test_emotion_functions_defined_before_asr():
    """两个分析函数必须定义在 ASR 之前，否则无法提前启动。"""
    assert _pos("def _run_voice_emotion") < _pos("_voice_future = (")
    assert _pos("def _run_text_emotion") < _pos("_voice_future = (")


def test_gather_awaits_preexisting_voice_future():
    """取结果时要等那个已启动的 future，而不是重新提交一次。"""
    assert "_voice_future,\n" in _SRC, "gather 没有等待预先启动的语调分析"
    # 语调分析只应提交一次：既提前启动、又在下面重复提交会白跑一遍重模型
    submitted = _SRC.count("run_in_executor(None, _run_voice_emotion)")
    assert submitted == 1, f"语调分析被提交了 {submitted} 次，应恰好 1 次"


# ============================================================
#  3) VLM 与多模态并行
# ============================================================
def test_vlm_starts_before_multimodal_section():
    """VLM 依赖 ASR 文本但不依赖情感结果，应提前启动，与多模态并行。"""
    vlm_start = _pos("_vlm_future = None")
    multimodal = _pos("── 1.5) 多模态情感分析")
    assert vlm_start < multimodal, "VLM 仍串行排在多模态之后，会整段加到关键路径上"
    # 结果必须在构造 LLM 请求之前取回
    assert _pos("vlm_result = await _vlm_future") < _pos("── 3) 构造 LLM 请求")


# ============================================================
#  4) 供应商链与阻塞调用
# ============================================================
def test_provider_plan_has_no_dify():
    """Dify 已从供应商链移除：只允许 原生工作流 → DeepSeek 两跳。

    回退护栏：重新把 Dify 加回计划会造成每轮多一次云端往返，
    且它是唯一需要现场联网取配置（``GET /parameters``）的环节。
    """
    assert '"dify"' not in _SRC, "供应商计划里又出现了 Dify"
    assert '_provider_plan = ["native", "deepseek"]' in _SRC


def test_fallback_call_runs_in_executor():
    """兜底模型的同步 ``requests.post`` 必须放进线程池，不能阻塞事件循环。"""
    index = _pos("_call_llm_stream, _provider, _provider_key")
    window = _SRC[max(0, index - 400): index]
    assert "await loop.run_in_executor" in window, (
        "兜底模型调用直接跑在事件循环里（同步网络调用），会冻结整个服务"
    )
