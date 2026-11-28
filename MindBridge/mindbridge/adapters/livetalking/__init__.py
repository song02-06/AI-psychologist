"""LiveTalking 适配器：HTTP 客户端与渲染输出 Sink（MindBasic/brain-server 侧使用）。

- ``client.py``    —— LiveTalking HTTP API 封装；
- ``avatar_sink.py``—— VoiceOutputSink 实现（WS 主路径 + HTTP 降级）。

WS 音频上行路由（原 ``ws_routes.py``）已于 v2.6 随独立化内聚为
render-worker 原生模块 ``apps/render-worker/server/ws_routes.py``，
本包不再携带副本。
"""

from mindbridge.adapters.livetalking.avatar_sink import LiveTalkingOutputSink
from mindbridge.adapters.livetalking.client import LiveTalkingClient, LiveTalkingError

__all__ = [
    "LiveTalkingClient",
    "LiveTalkingError",
    "LiveTalkingOutputSink",
]
