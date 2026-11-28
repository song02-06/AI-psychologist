"""心理教练对话工作流的原生实现（Dify Chatflow → Python）。

模块划分：

``config``     运行参数（环境变量 / .env）
``schemas``    入口入参、结构化输出、运行结果的数据结构（Pydantic）
``prompts``    从 DSL 自动生成的提示词（逐字一致）
``llm``        DeepSeek（OpenAI 兼容）异步客户端：重试、熔断、流式
``knowledge``  知识库检索抽象 ``retrieve_from_vector_db``
``nodes``      各 Dify 节点的等价实现 + 路由函数
``workflow``   执行链路编排（含流式事件）
``main``       独立运行的 FastAPI / CLI 入口
"""

from __future__ import annotations

from app.services.ai_lab.coach_flow.schemas import (
    ChatTurn,
    CrisisResource,
    FlowInputs,
    FlowResult,
    RiskVerdict,
    StageVerdict,
)
from app.services.ai_lab.coach_flow.workflow import CoachFlow

__all__ = [
    "ChatTurn",
    "CoachFlow",
    "CrisisResource",
    "FlowInputs",
    "FlowResult",
    "RiskVerdict",
    "StageVerdict",
]
