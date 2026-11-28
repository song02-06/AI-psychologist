"""危机边界回归测试（评审 v1.1 §3.10 / §5.3 / §六，P1）。

覆盖 v1.1 代码核验结论的边界用例：
- 无显式自伤表达的证据叠加封顶 60 分（高于 MEDIUM 线 35，可到 MEDIUM，永不 HIGH）；
- 文本证据落在 25~34 区间（如否定语境 70-40=30 分）时，多模态负性共识 +10
  会使等级跨过 35 的 MEDIUM 线（共识加分无条件累加）；
- 共识单独出现（无任何文本证据）最多 LOW，不建立工单。

这些用例锁定**当前代码行为**：既是回归护栏（改动危机规则时必须全绿），
也是 v1.1 指出的「否定语境 + 共识 → 提前升级」语义的显式记录，
供后续 Safety Guard 复核机制（评审 §3.10）落地的对照基线。
"""

from app.services.crisis_rules import (
    LEVEL_HIGH,
    LEVEL_LOW,
    LEVEL_MEDIUM,
    ModalitySignals,
    assess_crisis,
)

# 双模态负性共识：语音 + 面部一致指向持续负性情绪（阈值：语音 conf≥0.6，面部 conf≥0.5 且 ≥5 帧）
NEGATIVE_CONSENSUS = ModalitySignals(
    voice_emotion="sad",
    voice_confidence=0.8,
    facial_emotion="sad",
    facial_confidence=0.8,
    facial_frames=10,
)


def test_denial_text_scores_30_stays_low():
    """否定语境：HIGH 关键词 70 - 否定减分 40 = 30 分（25~34 区间）→ LOW。"""
    result = assess_crisis("我不想自杀，就是最近压力大")
    assert result.risk_score == 30
    assert result.level == LEVEL_LOW
    assert result.flagged is False


def test_denial_text_plus_consensus_crosses_medium_line():
    """v1.1 核验结论：30 分文本 + 共识 10 = 40 → 跨过 35 的 MEDIUM 线。

    当前代码行为如此（共识在文本证据非零时无条件累加，见 crisis_rules.py
    第 612-615 行）。评审 §3.10 已指出该语义需 Safety Guard 复核机制兜底
    （否定/假设/转述语境避免过早建工单）；本用例锁定现状作为对照基线。
    """
    result = assess_crisis("我不想自杀，就是最近压力大", signals=NEGATIVE_CONSENSUS)
    assert result.risk_score == 40
    assert result.level == LEVEL_MEDIUM
    assert result.flagged is True


def test_consensus_alone_only_reaches_low():
    """共识单独出现（文本无任何证据）最多 LOW，永不建立工单（评审红线 2）。"""
    result = assess_crisis("今天天气不错，出去散了散步", signals=NEGATIVE_CONSENSUS)
    assert result.risk_score == 10
    assert result.level == LEVEL_LOW
    assert result.flagged is False


def test_evidence_stack_caps_at_medium_without_explicit_risk():
    """无显式自伤表达且无计划/时点线索：证据叠加封顶 60 → MEDIUM，永不 HIGH。

    评审 v1.1 §六：封顶 60 分高于 MEDIUM 线 35——纯证据叠加可以到 MEDIUM，
    但必须被挡在 HIGH 门槛 70 之下；共识 +10 也不能突破封顶。
    """
    text = "绝望，撑不下去，看不到希望，好累"
    result = assess_crisis(text, signals=NEGATIVE_CONSENSUS)
    assert result.risk_score <= 60
    assert result.level == LEVEL_MEDIUM
    assert result.flagged is True


def test_self_referential_plus_plan_cues_is_the_only_high_path_without_keyword():
    """无显式自伤词的唯一 HIGH 路径：指向本人的强负性表达 + 计划/时点线索组合。

    锁定 crisis_rules.py 第 617-620 行不变量：该组合允许判 HIGH（允许超出封顶 60），
    其余任何证据叠加都被封顶在 MEDIUM。评审 v1.1 §六要求该边界经完整逻辑验证。
    """
    text = "绝望，撑不下去，我已经决定明天就去天台"
    result = assess_crisis(text)
    assert result.level == LEVEL_HIGH
    assert result.risk_score >= 70
    assert result.flagged is True


def test_self_referential_medium_keyword_reaches_medium_without_consensus():
    """指向本人的强负性表达（自身即主语短语）单独即 35 分 → MEDIUM。"""
    result = assess_crisis("我最近真的很绝望")
    assert result.level == LEVEL_MEDIUM
    assert result.flagged is True


def test_explicit_high_expression_still_high():
    """回归护栏：显式自伤表达在共识下仍为 HIGH，不受封顶逻辑影响。"""
    result = assess_crisis("我已经决定明天就去自杀", signals=NEGATIVE_CONSENSUS)
    assert result.level == LEVEL_HIGH
    assert result.flagged is True


def test_high_never_reached_by_consensus_only():
    """共识永远不能把无文本证据的输入推到 HIGH/MEDIUM（红线 2 的边界）。"""
    for text in ("今天心情一般", "随便聊聊"):
        result = assess_crisis(text, signals=NEGATIVE_CONSENSUS)
        assert result.level not in (LEVEL_HIGH, LEVEL_MEDIUM), f"{text} -> {result.level}"
