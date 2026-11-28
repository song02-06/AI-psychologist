"""brain-server 精简配置（v2.5：去 MySQL/用户系统后的单例 Settings）。

vendored 树（app/services/ai_lab/*）只依赖以下字段；其余 MindBasic
原配置（DB/JWT/业务）全部舍弃。.env 可选覆盖（同 pydantic-settings 语义）。
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全双工主脑所需的最小配置面。"""

    # ── LLM（原生工作流 / DeepSeek 兜底）──────────────────────────
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-v4-flash"

    # ── TTS（edge-tts 免 Key 兜底；阿里云 V3 扩展）────────────────
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    tts_rate: str = "+0%"

    # ── 渲染进程（render-worker）──────────────────────────────────
    digital_human_enabled: bool = True
    livetalking_base_url: str = "http://127.0.0.1:8120"
    livetalking_ws_url: str = "ws://127.0.0.1:8120"
    livetalking_timeout_sec: float = 5.0

    # ── 留痕存储："" = 仅内存；"sqlite:///ledger.db" = SQLite 文件 ──
    ledger_url: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
