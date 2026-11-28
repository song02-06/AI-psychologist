# 心理教练对话 · Dify Chatflow 原生重构

把 Dify 工作流 `心理教练对话-流式版.yml`（导出 app：`心理教练对话`，Chatflow / advanced-chat）
完整重构为可独立运行的 Python 代码，落在后端 `MindBasic-backend` 内，作为
`app.services.ai_lab.coach_flow` 包。

> **当前状态：这是视频通话唯一的教练引擎。** Dify 已从供应商链移除，本包不再是
> "可选实现"——`socket_events.py` 的供应商顺序是「本包 → DeepSeek 兜底」，
> 本包整轮无产出时才由 DeepSeek 直连接管。`DIFY_*` 配置项与 `dify_service.py`
> 均已删除。

- **源 DSL**：`docs/心理教练对话.yml`（2026-10-07 版，15 个节点）
- **提示词**：`prompts.py` 由 `tools/sync_prompts_from_dsl.py` 从 DSL 直接生成，逐字一致
- **依赖**：只用后端已有依赖（`httpx` / `pydantic` / `fastapi` / `jieba`），未引入 `openai` / `langgraph`
- **可独立运行**：不 import `app.core.config`，不需要数据库 / JWT 配置

---

## 1. 执行链路

工作流是**一条主干 + 两级分支**，没有迭代节点、没有 HTTP 工具节点、没有工作流内置检索
（`knowledge_context` 由平台侧检索后作为开始节点变量传入）：

```
Start（19 个入参）
  │
  ├─[LLM 1786974707383] 安全风险识别（structured output: risk_level/risk_reason/needs_safety_check）
  │        │
  │        └─[Code 1790168013931] 解析模型输出（白名单字段 + 从后往前找 JSON）
  │                 │
  │        ┌────────┴─────────[If-Else 1786976628409]──────────┐
  │        │ high                  │ medium                    │ 其他（low / 解析失败）
  │        ▼                       ▼                           ▼
  │  [LLM 1786977451508]     [LLM 1786980152167]      [LLM 1787216804182] 教练进度判断
  │   高风险安全支持            中风险关注              （structured output: stage/…/should_summarize）
  │        │                       │                           │
  │        ▼                       ▼                  [Code 1790168230700] 解析
  │   answer_high              answer_medium                   │
  │                                                     [If-Else 1787217119842]
  │                                          should_summarize == true
  │                                          AND should_summarize_hint contains 'true'
  │                                              │                      │
  │                                              ▼ true                 ▼ false
  │                                    [LLM 1787217704248]      [LLM llm] 普通心理教练
  │                                      会话总结                  │
  │                                       │                       ▼
  │                                       ▼                  answer_normal
  │                                  answer_summary
  │
  └─ 4 个 answer 节点都只是把对应 LLM 的 text 原样输出（无模板、无后处理）
```

每个 LLM 节点都带 Dify memory（窗口见下表）；`query_prompt_template` 只影响平台侧
memory 检索，原生实现里由调用方传入的 `history` 承担同等职责。

---

## 2. 模块划分

| 文件 | 职责 |
| --- | --- |
| `config.py` | 运行配置（`pydantic-settings`，读环境变量 + 后端 `.env`；`strict_dsl` 一键回退到完全等价） |
| `schemas.py` | `FlowInputs`（= Start 节点 19 个变量）、`RiskVerdict`、`StageVerdict`、`FlowResult`、留痕结构 |
| `prompts.py` | **自动生成**的 6 个节点提示词（含 schema / temperature / memory window） |
| `llm.py` | DeepSeek（OpenAI 兼容）异步客户端：超时、重试、参数回退、SSE、熔断 |
| `knowledge.py` | `retrieve_from_vector_db(query, top_k, score_threshold)` 抽象 + 仓库内 BM25 实现 |
| `nodes.py` | 各节点等价实现、变量渲染、结构化输出解析、两个路由函数 |
| `workflow.py` | 编排（含并发检索、降级）、`run()` / `stream()`、`run_coach_flow()` 便捷入口 |
| `main.py` | 独立 FastAPI（`/healthz`、`/v1/coach/chat`、`/v1/coach/stream`）+ CLI |
| `tools/sync_prompts_from_dsl.py` | 从 DSL 重新生成 `prompts.py`（DSL 更新后跑一次） |

---

## 3. 节点映射表

| DSL 节点 id | 标题 | DSL 参数 | 原生实现 | 输出 |
| --- | --- | --- | --- | --- |
| `1786523214663` | 用户输入（start） | 19 个变量 | `schemas.FlowInputs` | 入口入参 |
| `1786974707383` | 安全风险识别 | `deepseek-v4-flash` / T=0.7 / window=10 / structured output | `nodes.risk_verdict()` | `RiskVerdict` |
| `1790168013931` | 代码执行 | python3 解析脚本 | `nodes.parse_structured_payload()` | `dict` |
| `1786976628409` | 条件分支 | `risk_level is high` / `is medium` | `nodes.route_by_risk()` | `"high"`/`"medium"`/`"normal"` |
| `1786977451508` | 高风险安全支持 | T=0.7 / window=20 | `nodes.high_risk_support()` | 回复文本 |
| `1786980152167` | 中风险关注 | T=0.7 / window=10 / **无 user 提示词** | `nodes.medium_risk_support()` | 回复文本 |
| `1787216804182` | 教练进度判断 LLM | T=0.7 / window=11 / structured output | `nodes.coach_progress()` | `StageVerdict` |
| `1790168230700` | 代码执行 2 | 同解析脚本 | `nodes.parse_structured_payload()` | `dict` |
| `1787217119842` | 条件分支 2 | `should_summarize is true AND should_summarize_hint contains 'true'` | `nodes.should_summarize()` | `bool` |
| `1787217704248` | 会话总结 | T=0.7 / window=10 / **无 user 提示词** | `nodes.session_summary()` | 回复文本 |
| `llm` | 普通心理教练 | T=0.7 / window=10 / `knowledge_context` | `nodes.normal_coach()` | 回复文本 |
| `answer_high` / `answer_medium` / `answer_summary` / `answer_normal` | 4 个直接回复 | 纯透传 | `FlowResult.branch` + `FlowResult.reply` | 分支标签 |

DSL 的 `variable-aggregator`（旧的非流式版才有）在原生实现里等价于
`FlowResult.branch` 决定返回值——流式版直接用 4 个 answer 节点，已无聚合器。

---

## 4. 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | **必填**。沿用后端既有配置（也接受 `COACH_FLOW_API_KEY`） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | 接口根地址（也接受 `COACH_FLOW_BASE_URL`） |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | 与 DSL 绑定的模型保持一致（也接受 `COACH_FLOW_MODEL`） |
| `COACH_FLOW_STRICT_DSL` | `false` | `true` = 关闭全部加固，严格等价原 Chatflow |
| `COACH_FLOW_PLATFORM_RISK_ESCALATION` | `high` | 平台等级高于模型时升级：`off`（等价 DSL）/`high`（仅 HIGH）/`all`（MEDIUM 也升级） |
| `COACH_FLOW_INJECT_STAGE_HINT` | `true` | 把平台侧阶段判定作为 system 消息注入 |
| `COACH_FLOW_INJECT_MODALITY_CONFLICT` | `true` | 线索冲突时注入"先澄清"提示 |
| `COACH_FLOW_RISK_PARSE_FAILURE_LEVEL` | `medium` | 风险解析失败时兜底：`medium`（失败关闭）/`low`（等价原 DSL） |
| `COACH_FLOW_KNOWLEDGE_ENABLED` | `true` | 外部没传 `knowledge_context` 时是否自动检索 |
| `COACH_FLOW_KNOWLEDGE_RETRIEVER` | `kb_cards` | `kb_cards`（本地 BM25）/`none` |
| `COACH_FLOW_KNOWLEDGE_TOP_K` | `2` | 检索条数 |
| `COACH_FLOW_KNOWLEDGE_SCORE_THRESHOLD` | `5.0` | 最低有效分（与 `kb_cards` 一致） |
| `COACH_FLOW_TIMEOUT_SECONDS` | `90` | 单次请求总超时 |
| `COACH_FLOW_CONNECT_TIMEOUT_SECONDS` | `10` | 连接超时 |
| `COACH_FLOW_MAX_RETRIES` | `3` | 瞬时错误重试次数 |
| `COACH_FLOW_REASONING_EFFORT` | `none` | 关闭推理链；置空则不下发该参数 |
| `COACH_FLOW_JSON_MODE` | `true` | 结构化节点下发 `response_format=json_object` |
| `COACH_FLOW_MAX_TOKENS_{RISK,PROGRESS,HIGH,MEDIUM,SUMMARY,COACH}` | 400/400/700/600/800/600 | 各节点生成长度上限 |
| `COACH_FLOW_CIRCUIT_THRESHOLD` / `COACH_FLOW_CIRCUIT_COOLDOWN_SECONDS` | `3` / `120` | 熔断阈值与冷却 |

---

## 5. 外部依赖 / 需要你补齐的部分

1. **知识库检索**（可选，已内置默认实现）
   - 外部传入 `knowledge_context` 时优先级最高（与开始节点变量完全一致，不再检索）；
   - 否则调用 `knowledge.retrieve_from_vector_db()`，默认复用
     `knowledge_base/` 卡片索引（`data/kb_cards_index.pkl`，可用
     `python -m app.services.ai_lab.kb_cards build` 重建）；
   - 接 Milvus / Qdrant / 外部 RAG API：实现同样签名的 `retriever` 传给
     `CoachFlow(retriever=...)` 即可，失败会自动降级为"本轮不带资料"。

2. **危机资源**（强烈建议补）
   - DSL 的高风险提示词明令禁止模型编造热线号码，但工作流没有提供"已验证资源"入口；
   - 原生实现新增 `crisis_resources: list[CrisisResource]` 入参，
     **只有 `verified=True` 的条目才会进提示词**；
   - 建议由后台配置或本地化资源表提供（例如学校心理咨询中心、属地危机干预热线），
     并保留人工核验记录。

3. **会话历史存储**：由调用方传入 `history`（不含本轮最新一句）。工作流本身不存对话。

4. **对话留痕 / 工单**：`FlowResult.risk` 可直接用于建危机工单（等价于
   `crisis_service.flag_crisis_safely` 的输入）。

---

## 6. 快速开始

```bash
cd 项目主体/项目代码/MindBasic-backend

# 配置检查（不调用模型）
.\.venv\Scripts\python.exe scripts\check_coach_flow.py --config-only

# 单轮真实调用（非流式，打印完整 JSON：分支/风险/阶段/知识/留痕/usage）
.\.venv\Scripts\python.exe scripts\check_coach_flow.py

# 流式
.\.venv\Scripts\python.exe scripts\check_coach_flow.py --stream

# 独立 HTTP 服务（默认 127.0.0.1:8099）
.\.venv\Scripts\python.exe -m app.services.ai_lab.coach_flow.main --serve

# CLI 单次
.\.venv\Scripts\python.exe -m app.services.ai_lab.coach_flow.main --once "最近很焦虑"
```

作为库调用：

```python
import asyncio
from app.services.ai_lab.coach_flow import FlowInputs
from app.services.ai_lab.coach_flow.workflow import run_coach_flow

result = asyncio.run(run_coach_flow(FlowInputs(user_utterance="最近论文压力特别大")))
print(result.branch, result.reply, result.risk, result.progress)
```

---

## 7. 接进现有通话链路（`socket_events.py`）

**已接入，无需再做任何事。** 接入点在 `handle_vc_audio_end` 里：

- 供应商顺序为 `_provider_plan = ["native", "deepseek"]`（`use_native` 只看
  `DEEPSEEK_API_KEY` 是否配置，不再有额外开关）；
- `_native_event_stream()` 把本包的 `stream()` 事件流转成 token 交给统一的
  `_consume_llm_stream`，与兜底模型共用同一套"分句 → TTS → 前端推送"逻辑；
- 本包整轮无产出/抛异常时，同一轮内自动降级到 DeepSeek（`vc_interrupt` 导致的
  空回复不算失败）；
- 本包 `meta` 事件里的 `risk.risk_level` 会写入留痕表 `dify_risk_level` 列
  （列名沿用历史，含义已是"工作流引擎自判等级"）；
- `vc_start` 时会后台预热配置与卡片索引（`_warm_native_config`）。

若要在别处单独调用，下面是等价的最小示例：

```python
from app.services.ai_lab.coach_flow import FlowInputs
from app.services.ai_lab.coach_flow.workflow import get_default_flow

flow = get_default_flow()
inputs = FlowInputs(
    user_utterance=asr_text,
    asr_text=asr_text,
    fusion_emotion_cn=_emo_ctx.get("fusion_emotion", ""),
    fusion_confidence=float(_emo_ctx.get("fusion_confidence", 0) or 0),
    facial_emotion_cn=_facial_cn,
    facial_confidence=_facial_conf,
    voice_emotion_cn=_voice_cn,
    voice_confidence=_voice_conf,
    text_emotion_cn=_text_cn,
    text_confidence=_text_conf,
    live_score=_facial_conf,
    live_level=_facial_cn,
    visual_description=visual_context,
    current_stage=_stage_decision.stage,
    goal_clear=_stage_decision.goal_clear,
    action_ready=_stage_decision.action_ready,
    should_summarize_hint="true" if _stage_decision.should_summarize else "false",
    platform_risk_level=_risk.level,
    modality_conflict=bool(_emo_ctx.get("needs_clarification")),
    modality_conflict_reason=str(_emo_ctx.get("conflict_reason") or ""),
    knowledge_context=knowledge_context,
)

async for event in flow.stream(inputs, history=history_turns):
    if event["type"] == "delta":
        # 直接喂给现有的句级 TTS 缓冲
        ...
    elif event["type"] == "done":
        result = event["result"]   # 含 risk / progress / usage / trace
```

注意事项：

- `history` 不要包含本轮最新一句（原生实现会自动去掉重复的尾部 user 消息）；
- `should_summarize_hint` 布尔/`"TRUE"`/`"开启"` 都能正确识别，不必特意下发小写字符串；
- 语音场景建议给 `run()`/`stream()` 套一层总超时，并把 `COACH_FLOW_MAX_TOKENS_COACH`
  调到与现有语音管线一致（当前默认 600）。

---

## 8. 与 DSL 的差异清单

“等价”是默认目标：提示词逐字一致、分支条件一致、memory 窗口一致。
下面这些是**有意的工程化修正**，`COACH_FLOW_STRICT_DSL=true` 可全部关闭（除 J1）。

| 编号 | 问题 | 原生处理 | 默认 |
| --- | --- | --- | --- |
| **J1** | Dify 的结构化输出由平台实现 | 改为 `response_format=json_object` + 显式 JSON Schema 指令；解析逻辑仍是 DSL 代码节点原算法 | 始终 |
| **D2** | `platform_risk_level` 是**死变量**：模型判 low 时平台的高风险等级被忽略 | 平台等级更重时向上取高；默认只对 HIGH 升级（`COACH_FLOW_PLATFORM_RISK_ESCALATION=high`），避免关键词规则把普通对话误送进风险话术 | 开 |
| **D3** | 「中风险关注」节点**只有 system 提示词、没有 user 消息**，当前用户表达根本没进模型 | 按同工作流其他节点的格式补齐 user 消息 | 开 |
| **D4** | 「会话总结」节点同样**缺 user 消息** | 补一段"历史 + 最新输入" | 开 |
| **D5** | 普通教练 system 提示词里的 `{{knowledge_context}}` 缺 `{{#…#}}` 包裹，Dify 会渲染成字面量 | 替换为空串；真实资料仍由 user 消息注入（避免重复） | 开 |
| **D6** | 解析失败时 DSL 静默走普通分支，无日志 | 打日志 + `risk_parse_failure_level`（默认 medium，失败关闭） | 开 |
| **D7** | `current_stage`/`goal_clear`/`action_ready` 是死变量，平台阶段判定对生成无影响 | 注入一条阶段 system 消息（开场且无信号时不注入） | 开 |
| **D8** | `modality_conflict`/`modality_conflict_reason` 是死变量 | 冲突时注入"先澄清再回应" | 开 |
| **D9** | 进度判断 user 提示词里的 `{{conversation_history}}` 是字面量 | 渲染真实历史（memory 仍保留） | 开 |
| **D10** | 高风险提示词禁止编造号码，但系统没有"已验证资源"入口 | 新增 `crisis_resources`（仅 `verified=True` 注入） | 开 |
| **D11** | DSL 无超时/重试/熔断/降级 | 客户端级超时、指数退避重试、参数自动回退、熔断、进度/总结节点降级 | 始终 |

另外两处**归一化**（不改变语义）：`should_summarize_hint` 统一小写比较；
数字变量按 `:g` 渲染（`0` / `0.87`）。

---

## 9. 测试与自检

```bash
# 离线单测（不需要数据库、不访问网络）
.\.venv\Scripts\python.exe -m pytest tests/test_coach_flow.py tests/test_coach_flow_llm.py -q --noconftest
```

- `tests/test_coach_flow.py`：分支路由、AND/contains 语义、结构化解析、memory window、
  提示词渲染、平台升级、`strict_dsl`、降级路径、流式事件顺序、HTTP 入口；
- `tests/test_coach_flow_llm.py`：`httpx.MockTransport` 覆盖 5xx 重试、参数回退、
  JSON 模式、SSE 解析、熔断、空返回、缺 Key；
- `scripts/check_coach_flow.py`：真实链路自检（`--config-only` / 默认 / `--stream`）；
- 注：仓库 `tests/conftest.py` 要求 `TEST_DATABASE_URL`，跑本包测试时用 `--noconftest`。

---

## 10. 运维要点

- **首字延迟**：语音场景关注 `coach_flow.llm` 的"首 token"日志；实测（DeepSeek
  `deepseek-v4-flash`，关闭推理）风险节点 0.6–5.6s（首次无缓存）、教练节点 ~0.9s。
- **Prompt cache**：6 个节点的 system 提示词是静态常量，命中率随对话轮次上升
  （实测第二轮 `prompt_cache_hit_tokens=1664`）；不要在 system 里插入时间戳等易变量。
- **成本**：一轮普通对话 = 3 次调用（风险 + 进度 + 教练），约 4k 输入 / 200 输出 token；
  高风险/中风险/总结分支为 2 次。
- **失败语义**：风险节点失败 → 直接抛 `LLM_UNAVAILABLE`（不降级，交给调用方兜底链路）；
  进度节点失败 → 按平台阶段继续；总结失败 → 退回普通教练。
- **熔断**：连续 3 次失败冷却 120s，`/healthz` 可见状态。

---

## 11. 已知限制

1. 中风险/总结节点的 user 消息是根据同工作流其他节点的格式补齐的（DSL 本身缺失），
   若产品侧有既定文案，建议在 `nodes.build_medium_risk_messages()` /
   `build_summary_messages()` 里替换成正式版本；
2. memory 窗口按"消息条数"截断，Dify 的 `window.size` 语义在版本间有差异，
   跨版本对比实验前需要核对；
3. 高风险分支没有"升级回写"通道（Dify 也没有）：需要调用方把 `FlowResult.risk`
   落到工单/留痕，才能驱动平台的危机流程；
4. 未实现多轮"风险连续性"的显式状态（DSL 依赖模型读历史判断），history 传得越完整越准。

---

## 12. 更新提示词

DSL 变动后（改文案、加节点、调 temperature / memory）：

```bash
.\.venv\Scripts\python.exe -m app.services.ai_lab.coach_flow.tools.sync_prompts_from_dsl
```

会重新生成 `prompts.py`，diff 精确显示提示词与参数的变化；节点 id 增删改时同步
维护 `tools/sync_prompts_from_dsl.py` 里的 `NODE_KEYS`。
