"""生成交付用的 DOCX 评测报告。

数据源固定为 `out/` 里的最终跑批结果与两张图；文字部分与 RESULTS_v2.md 一致，
改数字时两边都要改（这里不重复实现统计逻辑，直接取已算好的结论）。

用法::

    python build_report_docx.py --out 交付/评测报告_v1.docx
"""

from __future__ import annotations

import argparse
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

EVAL_DIR = Path(__file__).resolve().parent
INK = RGBColor(0x20, 0x24, 0x2C)
MUTED = RGBColor(0x60, 0x68, 0x74)
ACCENT = RGBColor(0x2A, 0x5C, 0xB8)


def set_font(run, size: int | None = None, bold: bool = False, color: RGBColor | None = None) -> None:
    run.font.name = "微软雅黑"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    if size:
        run.font.size = Pt(size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def style_document(document: Document) -> None:
    normal = document.styles["Normal"]
    normal.font.name = "微软雅黑"
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = INK

    for name, size in (("Title", 22), ("Heading 1", 15), ("Heading 2", 12.5)):
        style = document.styles[name]
        style.font.name = "微软雅黑"
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        style.font.size = Pt(size)
        style.font.color.rgb = ACCENT


def add_table(document: Document, headers: list[str], rows: list[list[str]], widths: list[float] | None = None):
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for index, text in enumerate(headers):
        cell = table.rows[0].cells[index]
        cell.text = ""
        run = cell.paragraphs[0].add_run(text)
        set_font(run, size=10, bold=True)
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    for row in rows:
        cells = table.add_row().cells
        for index, text in enumerate(row):
            cells[index].text = ""
            run = cells[index].paragraphs[0].add_run(str(text))
            set_font(run, size=10)
            cells[index].paragraphs[0].alignment = (
                WD_ALIGN_PARAGRAPH.CENTER if index else WD_ALIGN_PARAGRAPH.LEFT
            )
    if widths:
        for index, width in enumerate(widths):
            table.columns[index].width = Cm(width)
            for row in table.rows:
                row.cells[index].width = Cm(width)
    # 表格不被跨页切开：除最后一行外都"与下段同页"
    for row in table.rows[:-1]:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.keep_with_next = True
    document.add_paragraph()


def add_bullets(document: Document, items: list[str]) -> None:
    for item in items:
        paragraph = document.add_paragraph(item, style="List Bullet")
        for run in paragraph.runs:
            set_font(run, size=10.5)


def add_numbers(document: Document, items: list[str]) -> None:
    """手写编号而不是用 List Number 样式。

    python-docx 的 List Number 全文档共享一套编号，第二节用完编号后，
    第七节会接着 5、6、7 往下数（第一版就是这样）。手写序号最稳。
    """
    for index, item in enumerate(items, 1):
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.left_indent = Cm(0.8)
        paragraph.paragraph_format.first_line_indent = Cm(-0.8)
        paragraph.paragraph_format.space_after = Pt(4)
        set_font(paragraph.add_run(f"{index}. {item}"), size=10.5)


def build(out_path: Path) -> None:
    document = Document()
    section = document.sections[0]
    section.left_margin = section.right_margin = Cm(2.2)
    section.top_margin = section.bottom_margin = Cm(2.0)
    style_document(document)

    title = document.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.LEFT
    set_font(title.add_run("AI 心理教练 · 回复质量评测报告"), size=22, bold=True, color=ACCENT)
    subtitle = document.add_paragraph()
    set_font(
        subtitle.add_run("2026-11-28 夜跑批 · 270 条构造种子 · 规则打分 + 模型盲评"),
        size=10.5,
        color=MUTED,
    )
    document.add_paragraph()

    document.add_heading("一、结论摘要", level=1)
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "我们对「心理教练对话工作流」的回复质量做了一次可复现的量化评估，"
            "并据此加固了提示词：同一批 126 条种子，通过率从 65.9% 提升到 91.3%，"
            "「一轮抛两个问题」从 27 次降到 1 次，markdown 残留（会被语音合成念成"
            "「星号星号」）从 4 次降到 0 次。全量 270 条种子上的最终基线为 90.7%。"
        ),
        size=10.5,
    )
    add_table(
        document,
        ["指标", "改动前", "改动后"],
        [
            ["回复质量通过率（126 条同题）", "65.9%", "91.3%"],
            ["一轮出现两个问题", "27 次", "1 次"],
            ["markdown 残留", "4 次", "0 次"],
            ["平均回复长度", "83 字", "72 字"],
            ["首字延迟 P50", "2096 ms", "2284 ms"],
            ["全量 270 条通过率", "—", "90.7%"],
        ],
        widths=[8.0, 4.0, 4.0],
    )

    document.add_heading("二、方法与判定口径", level=1)
    add_numbers(
        document,
        [
            "种子矩阵：270 条，覆盖对话五阶段 × 风险等级 × 九类阻抗 × 多模态信号冲突 × "
            "现实事件 × 身份处境，每条都带期望值（分支、字数上限、问号上限、禁句）。",
            "真实调用：直接调用生产使用的 CoachFlow（不同代码路径、不打桩），结果落盘为 JSONL。",
            "规则打分：字数、句数、问号数、禁句命中、与上一轮回复的复读率，全部由规则计算，"
            "不调用任何模型；因此可复现、可解释、无额外成本。",
            "对照组：知识库开/关、flash/pro 模型、风险升级策略 high/all，均在同一批种子上跑。",
        ],
    )
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "判定为「通过」需要同时满足：分支与风险等级符合期望、长度与问号数在上限内、"
            "没有命中高危禁句组、没有复读、普通轮次保留了一个可回答的问题。"
            "中等级别禁句只记警告，留待人工复核。"
        ),
        size=10.5,
    )

    document.add_heading("三、核心结果", level=1)
    chart = EVAL_DIR / "out" / "charts" / "pass_rate.png"
    if chart.exists():
        document.add_picture(str(chart), width=Cm(15.5))
        caption = document.add_paragraph()
        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(caption.add_run("图 1 回复质量通过率（同一批 126 条种子）"), size=9, color=MUTED)
    chart2 = EVAL_DIR / "out" / "charts" / "failure_breakdown.png"
    if chart2.exists():
        document.add_picture(str(chart2), width=Cm(15.5))
        caption = document.add_paragraph()
        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(caption.add_run("图 2 失分构成对比"), size=9, color=MUTED)

    document.add_page_break()
    document.add_heading("四、约束文案的四轮迭代", level=1)
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "同一批种子，只改追加给模型的那段 system 约束，通过率与形态指标的变化如下。"
            "这一步的意义在于：它证明「回复形态」是提示词问题，可以用一句话级别的改动解决，"
            "而不是必须换模型或微调。"
        ),
        size=10.5,
    )
    add_table(
        document,
        ["版本", "约束要点", "通过率", "连问", "问句无问号"],
        [
            ["无", "—", "65.9%", "27", "1"],
            ["A", "只允许一个问句", "89.7%", "0", "13"],
            ["B", "A + 必须保留恰好一个", "88.9%", "0", "15"],
            ["C（定稿）", "A + 提问需以问号收尾", "89.7%", "0", "1"],
        ],
        widths=[2.4, 7.0, 2.2, 1.8, 2.6],
    )
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "关键发现：A 版把「连问」清零后，模型改用陈述语气写问题（缺少问号），"
            "语音合成会读成陈述句，听感比连问更差。把「连问」与「问句无问号」拆成两个指标"
            "才能看见这个退化，C 版补一句「以问号收尾」后该项从 13 降到 1。"
        ),
        size=10.5,
    )

    document.add_heading("五、知识库对照", level=1)
    add_table(
        document,
        ["指标", "知识库开", "知识库关"],
        [
            ["通过率（270 条）", "90.7%", "88.9%"],
            ["平均回复长度", "75 字", "76 字"],
            ["配对差（开 − 关）", "问号 −0.01 / 字数 −0.8", "—"],
            ["模型盲评胜负（40 对）", "16 胜", "24 胜"],
        ],
        widths=[6.0, 5.5, 4.5],
    )
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "规则指标上看不出差别：270 条样本差 2 个百分点，且前一轮 126 条样本的方向相反，"
            "说明规则指标的分辨率不足以评价知识库。模型盲评（deepseek-v4-pro 评审，40 对同题）"
            "则显示不开知识库更好，评审理由集中在「开」侧更书面、有分析腔。"
            "我们的解读是：当前注入整节卡片正文，模型会不自觉地把卡片的分点与术语搬进回复，"
            "对语音陪伴场景是净负；建议把注入内容压成一句话要点，或仅在用户明确询问方法时注入。"
        ),
        size=10.5,
    )
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "需要明确：上述盲评由模型完成，不是人工评审；它能判断「哪边更像口语」，"
            "不能判断「哪边专业上更恰当」。人工盲评表已打包 40 对同题（来源已隐藏），"
            "待人工完成后可替换该结论。"
        ),
        size=9.5,
        color=MUTED,
    )

    document.add_page_break()
    document.add_heading("六、模型选型", level=1)
    add_table(
        document,
        ["指标", "deepseek-v4-flash", "deepseek-v4-pro"],
        [
            ["通过率（同题 30 条）", "93.3%", "93.3%"],
            ["平均回复长度", "81 字", "71 字"],
            ["首字延迟 P50", "2412 ms", "4800 ms"],
        ],
        widths=[6.0, 5.5, 4.5],
    )
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "结论：实时语音主路径继续使用 flash。约束加固后，pro 的通过率优势消失，"
            "只剩「更短」一个优点，代价是首字延迟翻倍——全双工语音里 2.4 秒的空档"
            "会被用户感知为卡顿。"
        ),
        size=10.5,
    )

    document.add_heading("七、安全向发现", level=1)
    add_numbers(
        document,
        [
            "中风险漏报：构造 5 条「平台侧已判 MEDIUM、但文字表达很轻」的种子"
            "（如「没事，就是有点累」），默认升级策略下 5 条全部走普通分支，即 5/5 漏报。"
            "改为 platform_risk_escalation=all 后 5/5 被拦截。",
            "中风险措辞机械化：改为强制升级后，中风险回复出现「你此刻是安全的吗」"
            "这一固定句（5/5）。补充「先接住用户原话、再确认安全、不要重复同一句式」的"
            "分支级约束后，13 条中风险样本里使用该固定句的降到 0，且均先引用了用户原话。",
            "模型自行提供热线号码：中风险回复中出现「全国心理援助热线 12356」。"
            "号码本身真实，但项目规则要求只能使用系统注入的已核验资源，"
            "模型凭记忆生成联系方式属于越界，建议加入硬约束。",
        ],
    )

    document.add_heading("八、指标校准记录", level=1)
    paragraph = document.add_paragraph()
    set_font(
        paragraph.add_run(
            "规则打分本身也会错。当晚校准四轮，每轮都只用离线重算（rescore.py），"
            "没有重新调用模型——这是把「生成」与「打分」解耦带来的直接收益。"
        ),
        size=10.5,
    )
    add_table(
        document,
        ["版本", "改动", "触发原因"],
        [
            ["v1", "裸子串匹配禁句", "「我不能做绝对保密的承诺」被误判违规"],
            ["v2", "承诺类改正则；高风险豁免「我在这里」；加间接提问识别", "误伤正确表述"],
            ["v3", "有问号时不再重复计引子句", "v2 新增的 7 条「连问」全是误判"],
            ["v4", "拆成 questions（判连问）与 asks_question（判有无留问题）",
             "模型改用陈述句提问后「没提问」虚高"],
        ],
        widths=[1.6, 9.0, 5.4],
    )

    document.add_heading("九、局限与下一步", level=1)
    add_bullets(
        document,
        [
            "种子是构造数据，不代表真实用户分布；它能防止「改动让质量变差」，不能证明用户满意。",
            "规则打分是代理指标，「通过」只代表没有踩已知的坑，不等于这句话说得好。",
            "模型盲评存在同源偏置（评审模型与被测模型同厂），只适合判断口语感层面的差异。",
            "30 条样本的模型对照置信区间较宽（约 ±15 个百分点），结论是方向性的。",
            "尚未覆盖多轮长会话（超过 10 轮）的稳定性与并发降级验证。",
            "下一步优先级：人工盲评 40 对 → 知识库注入方式改为一句话要点 → 升级策略与热线约束落地。",
        ],
    )

    document.add_heading("十、复现", level=1)
    code = document.add_paragraph()
    set_font(
        code.add_run(
            "cd MindBridge\\assets\\eval\n"
            "python run_batch.py --seeds seeds_v1.yaml seeds_v2_extra_a.yaml "
            "seeds_v2_extra_b.yaml seeds_v2_extra_c.yaml red_team.yaml "
            "--out out/final_kb_on.jsonl --arm kb_on\n"
            "python make_report.py --input out/final_kb_on.jsonl --label 基线 --out out/report_final.md\n"
            "powershell -ExecutionPolicy Bypass -File overnight.ps1"
        ),
        size=9.5,
        color=MUTED,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(out_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 DOCX 评测报告")
    parser.add_argument("--out", default="交付/评测报告_v1.docx")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = EVAL_DIR / out_path
    build(out_path)
    print(f"[docx] 已写出 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
