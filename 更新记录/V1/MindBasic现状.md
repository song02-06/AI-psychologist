## 一、规模

| 指标 | 实际值 |
|---|---|
| Python 文件 | 246 个（不含 `.venv`） |
| 代码量 | app/ 约 1.2 MB，其中 `services` 329 KB、`ai_lab` 280 KB、`api/v1` 156 KB |
| REST 端点 | 173 个（admin 31、coach 29、communities 15、users 11…） |
| SocketIO 事件 | 13 个，位于默认命名空间，包含 `vc_*`；另有 5 个 `/chat` 命名空间的事件 |
| 数据表模型 | 56 个（`app/models/`） |
| Alembic 迁移 | 26 个版本，从 init 到种子数据 |
| 测试 | 48 个文件、约 304 KB |
| 评测脚本 | 7 个（融合消融、危机分级、校准、阶段一致性、权重调优、A/B 盲评、运行时统计） |

## 二、技术栈

FastAPI 和 python-socketio 共用一个 ASGI 应用（入口是 `app.main:socket_app`，必须按这个入口启动）· SQLAlchemy 2.x 异步 + asyncmy · MySQL 8 · Alembic · Pydantic v2 · PyJWT + bcrypt（Access/Refresh 双令牌，Refresh 轮换 + httpOnly Cookie）· 限流可插拔（内存滑动窗口 / Redis）· APScheduler · prometheus-client · smtplib。

AI 侧：DeepSeek Chat（`deepseek-v4-flash`）、Dify 工作流、SenseVoice（ASR）、emotion2vec+（语调）、mDeBERTa-v3（文本情感）、OpenSMILE（降级）、DeepFace（表情）、edge-tts（TTS）、jieba+BM25（自建知识库）。

## 三、业务模块

- **用户端**：手机号注册登录、邮箱验证码登录、自助教练（5 套模板四步流程）、情绪日记（趋势 + 月历）、教练目录与在线预约、文章、打卡与测评、社群、通知、数据导出与注销。
- **教练端**：入驻审核、服务/时段管理、预约、个案记录、客户跟进、话术库。
- **管理后台**：用户/内容审核、订单退款与余额发放、危机处理队列、审计日志、平台配置、多模态统计。

## 四、最核心也最重的部分：AI 实验室

这是后端真正的技术重心，三个子系统值得单独说：

**1. 实时视频通话管线**（`socket_events.py` 单文件 2095 行，是全项目最大的文件）

`vc_start` → 音频分片上传 → ASR → 语调/文本/面部三模态融合 → 知识检索 + 阶段判定 → LLM 流式 → 按句 TTS → 可打断。会话状态机是 `idle → listening → thinking → speaking`，每轮耗时（ASR / 融合 / 首 token / TTS 首包 / 端到端）都会写入数据库留痕。

**2. 供应商链式回退**

实际顺序是 `["native"] + (["dify"] if 配置了 Dify) + ["deepseek"]`（`socket_events.py:1689-1691`）：

- `COACH_FLOW_VIDEO_CALL=true` 时，**原生心理教练工作流优先**；该工作流的目录是 `coach_flow/`，它在代码中重新实现了一遍 Dify DSL 的图结构（安全风险识别 → 分支 → 教练进度判断 → 收束/普通教练），因此不依赖 Dify 平台；
- 整轮异常或没有产出时，当场降级到下一个供应商；连续失败 3 轮后熔断 120 秒，期间直接跳过；
- 兜底分支不降低质量：DeepSeek 那一路带同一套教练方法论、同一份知识检索结果和阶段判定，并且会做一次与 Dify 采用相同标准的风险自判，结果写入独立的 `fallback_risk_level` 列。

**3. 安全与可信度工程**（我认为这是最有价值的部分）

- 危机分级 `HIGH/MEDIUM/LOW/NONE`，集中在 `crisis_rules.py`（615 行纯逻辑）：能识别否定/假设/转述/夸张语境来降低误报，同一用户 10 分钟内去重，命中即建工单并通知值班人员；
- 关键设计取舍：**多模态负性信号最多升到 `LOW`，永不单独触发工单**——视觉信号只用于对话策略，不用于对用户下结论；
- 知识库放弃 Dify 检索（账号内没有 embedding 模型，实测连关键词检索都 0 命中），改为 jieba+BM25 本地检索，68 张卡片、471 片段，带风险硬过滤 + 阶段软降权；
- 可信度量化：温度缩放校准、模态间 JS 散度做线索冲突检测、五阶段判定与人工标注的 kappa 一致性，再加 7 个评测脚本复用线上同一份实现。

## 五、工程完备度

配置在导入时强校验（缺 `DATABASE_URL`/`JWT_SECRET_KEY` 直接启动失败）；统一响应信封 `{code, message, data, traceId}` + 全链路 traceId；安全头、Prometheus 指标、`/health/ready` 就绪探针；启动后台线程并行预热 6 个模型（单飞锁防重复加载）；3 个定时任务（订单超时 1 分钟、清理 1 小时、空闲通话 1 分钟）；Docker Compose 启动前自动迁移；`run_dev.py` 开发启动 + `backup.sh` 备份。README 共 679 行，配置项、降级原因、排障路径都写全了。

---

**几点观察**（如果你要改的话）：

1. `native` 工作流默认是关的（`COACH_FLOW_VIDEO_CALL` 未在 `.env.example` 里列出，只在代码里读取），所以**默认线上走的仍是 Dify**；原生工作流的价值要显式开关后才生效。
2. `requirements.txt` 的中文注释存在编码错乱（GBK/UTF-8 混存，实际 `Get-Content` 出来是乱码）。不影响安装，但影响可读性。
3. 项目根目录散落着 `emo2vec_*.wav`、`sensevoice_*.wav`、`jieba.cache`（9 MB）、`r5rij56e` 等运行时产物，建议加进 `.gitignore` 或清掉。
4. `socket_events.py` 2095 行、单文件承载整条通话管线，是这个项目维护成本最高的地方，后续加功能建议先拆出「管线编排 / 事件发射 / 供应商调度」三层。

