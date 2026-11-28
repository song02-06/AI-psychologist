"""危机干预关键词快速拦截（快通道，毫秒级）。

命中自伤/自杀高危词时，优先触发 12356 危机话术，抢在普通 LLM 回复之前。
复杂语义风险判断放在异步旁路持续监测（阶段 1）。
"""
from __future__ import annotations

import logging

from backend import config

log = logging.getLogger("dsc-crisis")

CRISIS_REPLY = (
    "我听到你说的这些，很担心你。你并不孤单，请一定先照顾好自己的安全。"
    "如果可以，现在请拨打全国心理援助热线 12356，24 小时都有人接听，"
    "也请尽量联系一位你信任的人陪在身边。"
)


class CrisisGuard:
    def __init__(self, hotwords: tuple[str, ...]):
        self.hotwords = hotwords

    def hit(self, text: str) -> bool:
        """纯关键词匹配，毫秒级。"""
        if not text:
            return False
        return any(w in text for w in self.hotwords)


def build_crisis_guard(settings: config.Settings) -> CrisisGuard:
    g = CrisisGuard(settings.crisis_hotwords)
    log.info("危机关键词已加载 %d 个", len(g.hotwords))
    return g
