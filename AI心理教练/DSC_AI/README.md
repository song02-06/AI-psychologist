# DSC_AI — 全双工 3D 心理陪伴数字人

独立于 `MindBasic-backend` 的全新**管道式全双工语音 + 3D 数字人**系统。

## 目标指标（务实版）

| 指标 | 目标 | 说明 |
| --- | --- | --- |
| 启动成本 | ¥0 | 阶段 0 全本地（FunASR + edge-tts 兜底），无需任何 API Key |
| 首字延迟 | **≤ 1.5s**（冲刺 800ms） | VAD 停顿 0.25s + ASR 收尾 + LLM 首字 + TTS 首包 |
| 可插拔 | ASR / LLM / TTS 三模型 | 统一接口，`.env` 切换，不动业务代码 |
| 资产复用 | 异步旁路 | 情绪融合 / 危机干预(12356) / 知识库，不拖慢主链路 |

## 目录结构

```
DSC_AI/
├── README.md
├── .env.example
├── requirements.txt
├── backend/
│   ├── config.py            # 读取 ASR_PROVIDER / LLM_PROVIDER / TTS_PROVIDER
│   ├── main.py              # 启动入口（Pipecat WebRTC + FastAPI 辅助接口）
│   ├── pipeline/
│   │   ├── factory.py       # 工厂类：按配置动态组装三模型服务
│   │   ├── builders.py      # 串联 VAD → ASR → CrisisGuard → LLM → TTS
│   │   └── emotion_sidecar.py  # 异步旁路：调用老后端情绪融合与知识库（阶段 1）
│   └── providers/
│       ├── asr_providers.py # funasr / azure / deepgram 适配器
│       ├── llm_providers.py # 本地 / openai 兼容(百炼/DeepSeek) / gemini 适配器
│       └── tts_providers.py # edge-tts / azure(带viseme) / minimax(预留) 适配器
└── frontend/                # 阶段 0 之后搭建（three-vrm 3D 数字人）
```

## 阶段 0 技术决策（已确认）

- **口型**：VRM 原生只有 `aa/ih/ou/ee/oh` 5 类基础口型，阶段 0 直接用前端
  `AudioContext` 的 RMS 音量振幅驱动 `aa` 张嘴幅度，**不写 viseme_mapper.py**。
- **ASR**：本地 FunASR 流式（CPU 够用，阶段 1 接回老后端若 CPU 吃紧再切云端）。
- **LLM**：云端 DeepSeek（默认，避免与 FunASR 抢 CPU）。
- **TTS**：阶段 0 首次联调用免费 `edge` 跑通闭环；全双工/打断调顺后再切
  `minimax`（流式 + 情感 + viseme 口型）。

## 环境准备（独立 Python 3.11，避开 3.13 编译坑）

```bash
# 1) 用 conda 建独立 3.11 环境（已建好 dsc-ai）
conda create -n dsc-ai python=3.11 -y
conda activate dsc-ai

# 2) 安装核心依赖（国内镜像加速）
pip install "pipecat-ai[silero,webrtc,openai]" fastapi "uvicorn[standard]" \
    python-dotenv httpx edge-tts -i https://pypi.tuna.tsinghua.edu.cn/simple

# 3) 本地 ASR（FunASR）。先装 CPU 版 torch 避免拉几 GB 的 CUDA 版，再装 funasr
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install "pipecat-ai[funasr]" -i https://pypi.tuna.tsinghua.edu.cn/simple

# 4) 配置密钥
cp .env.example .env
# 阶段 0 首次联调只需填 DEEPSEEK_API_KEY（TTS 用 edge 免费兜底）
```

## 启动（阶段 0）

```bash
conda activate dsc-ai
cd DSC_AI
python backend/main.py -t webrtc
# 浏览器打开 http://localhost:7860/client/ 即可开口测试 1.5s 延迟与打断
```

> **阶段 0 首次联调只需 `DEEPSEEK_API_KEY` 一个密钥**（ASR 本地 FunASR 免费，
> TTS 用 edge 免费兜底跑通闭环）。全双工/打断调顺后，再填 `MINIMAX_API_KEY` +
> `MINIMAX_GROUP_ID` 并把 `TTS_PROVIDER` 切到 `minimax` 拿情感音色 + viseme 口型。

