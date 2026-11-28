"""异常类型（与 FastAPI/业务层的错误码约定解耦）。"""

from __future__ import annotations


class CoachFlowError(RuntimeError):
    """工作流执行失败。

    调用方（例如 ``socket_events``）可以据 ``code`` 决定降级策略：
    本轮改走备用供应商、返回兜底话术，或直接告知前端稍后再试。
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "COACH_FLOW_ERROR",
        node: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.node = node
        self.retryable = retryable

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": str(self),
            "node": self.node,
            "retryable": self.retryable,
        }


class FlowInputError(CoachFlowError):
    """入参不合法（相当于 Dify 开始节点的必填校验失败）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_INPUT", retryable=False)


class LLMError(CoachFlowError):
    """上游模型调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "LLM_ERROR",
        node: str = "",
        retryable: bool = True,
        status: int | None = None,
    ) -> None:
        super().__init__(message, code=code, node=node, retryable=retryable)
        self.status = status


class LLMUnavailable(LLMError):
    """重试耗尽 / 熔断打开：这一轮不可能再等到结果。"""

    def __init__(self, message: str, *, node: str = "", status: int | None = None) -> None:
        super().__init__(
            message, code="LLM_UNAVAILABLE", node=node, retryable=True, status=status
        )


class LLMResponseError(LLMError):
    """上游返回了 2xx 但内容不可用（空 choices、非 JSON 等）。"""

    def __init__(self, message: str, *, node: str = "", status: int | None = None) -> None:
        super().__init__(
            message, code="LLM_BAD_RESPONSE", node=node, retryable=False, status=status
        )


__all__ = [
    "CoachFlowError",
    "FlowInputError",
    "LLMError",
    "LLMResponseError",
    "LLMUnavailable",
]
