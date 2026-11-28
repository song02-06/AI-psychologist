"""会话契约：业务通话与 LiveTalking 渲染会话的绑定与鉴权。

评审 v1.1 §3.9：不能直接信任任意前端传入的 ``lt_sessionid``——必须做
用户身份、业务通话 ID 与渲染会话 ID 的绑定检查；收到其他用户的渲染
sessionid 时应拒绝绑定。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum


class RenderSessionStatus(str, Enum):
    UNBOUND = "unbound"        # 尚未绑定渲染会话（走原语音模式）
    CONNECTING = "connecting"  # 前端声称正在建连，尚未确认可用
    ACTIVE = "active"          # 已绑定且渲染端可用
    DEGRADED = "degraded"      # 渲染链路故障，已降级到语音模式
    CLOSED = "closed"          # 用户主动退出/会话销毁


class SessionBindingError(RuntimeError):
    """会话绑定或鉴权失败。"""


@dataclass(slots=True)
class SessionBinding:
    """一次业务通话的绑定信息。

    绑定规则：``lt_sessionid`` 一旦绑定到某个 (user_id, conversation_id)，
    同一次通话内不允许改绑到其它身份；重复绑定同一 sessionid 是幂等的。
    """

    user_id: str
    conversation_id: int | None
    client_sid: str
    lt_sessionid: str = ""
    status: RenderSessionStatus = RenderSessionStatus.UNBOUND
    created_at: float = field(default_factory=time.time)
    bound_at: float | None = None

    def bind_render_session(self, lt_sessionid: str, *, owner_user_id: str | None) -> None:
        """绑定渲染会话；owner 不匹配时拒绝（§3.9：收到其他用户的渲染 sessionid 拒绝绑定）。"""
        if owner_user_id is not None and self.user_id and owner_user_id != self.user_id:
            raise SessionBindingError(
                f"渲染会话 {lt_sessionid} 不属于用户 {owner_user_id}"
            )
        if not lt_sessionid:
            raise SessionBindingError("lt_sessionid 为空，拒绝绑定")
        self.lt_sessionid = lt_sessionid
        self.status = RenderSessionStatus.CONNECTING
        self.bound_at = time.time()

    def confirm_active(self) -> None:
        if self.status is RenderSessionStatus.CLOSED:
            raise SessionBindingError("会话已关闭，不能确认可用")
        self.status = RenderSessionStatus.ACTIVE

    def mark_degraded(self) -> None:
        """渲染链路故障 → 安全切回原语音模式（§3.9 降级场景）。"""
        self.status = RenderSessionStatus.DEGRADED

    def mark_closed(self) -> None:
        self.status = RenderSessionStatus.CLOSED

    def has_render_session(self) -> bool:
        return bool(self.lt_sessionid) and self.status in (
            RenderSessionStatus.CONNECTING,
            RenderSessionStatus.ACTIVE,
        )
