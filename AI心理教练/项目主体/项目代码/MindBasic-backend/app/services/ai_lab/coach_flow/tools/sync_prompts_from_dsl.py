"""从 Dify DSL 生成 ``prompts.py``（保持提示词逐字一致）。

为什么用生成而不是手抄
----------------------

重构的要求是「等价」。提示词动辄数千字，手抄必然出现漏行、改标点、动空格；
一旦提示词变了，"等价"就无从验证。这里直接解析 DSL，把每个 LLM 节点的
``prompt_template`` 原样写进 ``prompts.py``，并把节点 id / 标题 / temperature /
memory window / 结构化输出 schema 一并带过去，做到与工作流一一对应。

用法（在后端根目录执行）::

    python -m app.services.ai_lab.coach_flow.tools.sync_prompts_from_dsl \
        "..\\心理教练知识库与对话\\心理教练对话-流式版.yml"

生成的文件不要手改：DSL 更新后重新跑一次即可，diff 会精确告诉你提示词哪几行变了。
"""

from __future__ import annotations

import argparse
import pprint
import sys
from pathlib import Path
from typing import Any

import yaml

#: Dify 节点 id → 本项目内的语义化 key。顺序即文件内的输出顺序。
NODE_KEYS: dict[str, str] = {
    "1786974707383": "risk",        # 安全风险识别
    "1786977451508": "high_risk",   # 高风险安全支持
    "1786980152167": "medium_risk", # 中风险关注
    "1787216804182": "progress",    # 教练进度判断 LLM
    "1787217704248": "summary",     # 会话总结
    "llm": "coach",                 # 普通心理教练
}

HEADER = '''"""Dify 工作流提示词（由 tools/sync_prompts_from_dsl.py 生成，请勿手改）。

源文件：{source}
生成时间：{generated_at}

每个节点的 ``system`` / ``user`` 与 DSL 中的 ``prompt_template`` 逐字一致，
包括 ``{{{{#node_id.var#}}}}`` 形式的变量占位符——渲染逻辑在 ``nodes.py``，
占位符与 DSL 保持同名，便于两边对照排查。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class NodePrompt:
    """一个 LLM 节点的完整配置（对应 Dify graph 中的一个 ``llm`` 节点）。"""

    key: str
    node_id: str
    title: str
    model: str
    temperature: float
    memory_window: int
    system: str
    user: str
    #: DSL 中 ``structured_output.schema``（无则空字典）
    schema: dict[str, Any] = field(default_factory=dict)


#: 与 DSL 一一对应的 LLM 节点配置
PROMPTS: dict[str, NodePrompt] = {{}}

'''


def _prompt_texts(node: dict[str, Any]) -> tuple[str, str]:
    """取出 (system, user) 文本；DSL 允许缺少 user 消息，这里原样返回空串。"""
    system = ""
    user = ""
    for message in node.get("prompt_template") or []:
        role = message.get("role")
        text = str(message.get("text") or "")
        if role == "system" and not system:
            system = text
        elif role == "user" and not user:
            user = text
    return system, user


def _literal(text: str) -> str:
    """把提示词写成可读的三引号字面量；出现三引号或反斜杠时退回 ``repr``。"""
    if "'''" in text or "\\" in text:
        return repr(text)
    return "'''" + text + "'''"


def build_module(dsl_path: Path) -> str:
    raw = yaml.safe_load(dsl_path.read_text(encoding="utf-8"))
    graph = (raw.get("workflow") or {}).get("graph") or {}
    nodes = {str(n.get("id")): n for n in graph.get("nodes") or []}

    from datetime import datetime

    parts = [
        HEADER.format(
            source=dsl_path.name,
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
    ]
    for node_id, key in NODE_KEYS.items():
        node = nodes.get(node_id)
        if node is None:
            raise SystemExit(f"DSL 中找不到节点 {node_id}（{key}），请检查源文件版本")
        data = node.get("data") or {}
        if data.get("type") != "llm":
            raise SystemExit(f"节点 {node_id} 不是 llm 类型，而是 {data.get('type')!r}")
        system, user = _prompt_texts(data)
        model = data.get("model") or {}
        completion = model.get("completion_params") or {}
        window = ((data.get("memory") or {}).get("window") or {}).get("size", 0)
        schema = (data.get("structured_output") or {}).get("schema") or {}

        parts.append(f"PROMPTS[{key!r}] = NodePrompt(\n")
        parts.append(f"    key={key!r},\n")
        parts.append(f"    node_id={node_id!r},\n")
        parts.append(f"    title={str(data.get('title'))!r},\n")
        parts.append(f"    model={str(model.get('name'))!r},\n")
        parts.append(f"    temperature={float(completion.get('temperature', 0.7))!r},\n")
        parts.append(f"    memory_window={int(window)},\n")
        parts.append("    system=" + _literal(system) + ",\n")
        parts.append("    user=" + (_literal(user) if user else "''") + ",\n")
        parts.append("    schema=" + pprint.pformat(schema, width=88, sort_dicts=False) + ",\n")
        parts.append(")\n\n")

    parts.append(
        "\n#: 结构化输出 schema 缺失的节点（DSL 未开启 structured_output）\n"
        "STRUCTURED_NODES: tuple[str, ...] = ('risk', 'progress')\n"
    )
    return "".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 Dify DSL 生成 prompts.py")
    parser.add_argument(
        "dsl",
        nargs="?",
        default=str(
            Path(__file__).resolve().parents[7]
            / "心理教练知识库与对话"
            / "心理教练对话-流式版.yml"
        ),
        help="DSL 路径（默认指向仓库内的流式版 yml）",
    )
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[1] / "prompts.py"),
        help="输出文件（默认包内 prompts.py）",
    )
    args = parser.parse_args(argv)

    dsl_path = Path(args.dsl)
    if not dsl_path.is_file():
        print(f"DSL 文件不存在：{dsl_path}", file=sys.stderr)
        return 2

    module = build_module(dsl_path)
    out_path = Path(args.out)
    out_path.write_text(module, encoding="utf-8")
    print(f"已生成 {out_path}（源：{dsl_path}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
