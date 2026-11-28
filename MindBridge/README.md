# MindBridge（v2.5：AI 心理教练数字人 · 独立 Monorepo）

全双工多模态情感数字人系统：`brain-server`（主脑：ASR/情绪/危机/LLM/TTS）
+ `render-worker`（渲染：Wav2Lip 数字人 WebRTC）+ `web`（演示前端）。
v2.5 起从 MindBasic-backend 与 LiveTalking 两个仓库完成「抽血移植」，
单仓双进程、形象资产包化，为 V3 专属定制数字人铺路。

## 快速开始

```powershell
# 1) 环境预检（权重/代理/端口）
python scripts/check_env.py --fix-proxy

# 2) 一键启动（双后端 + 前端）
python scripts/start_all.py

# 或分开启动：
#   render-worker: livetalking环境 python apps/render-worker/main.py     (8120)
#   brain-server : 后端venv    python apps/brain-server/main.py          (8100)
#   web          : cd apps/web && npm run dev                            (5173)
```

访问 http://127.0.0.1:5173 → 选择形象 → 开始演示。

## 目录结构

```text
MindBridge/
├── apps/
│   ├── brain-server/            # 主脑：FastAPI + Socket.IO 全双工管线（8100）
│   │   ├── main.py              #   /health /api/avatars /api/ledger/stats
│   │   ├── app/realtime/        #   duplex_events（管线）/ duplex_runtime（渲染集成）/ ledger
│   │   ├── app/services/ai_lab/ #   ASR/情绪融合/危机/教练工作流/TTS（vendored）
│   │   └── scripts/e2e_duplex_loopback.py  # 20 步回环验收
│   ├── render-worker/           # 渲染：Wav2Lip + aiortc 无头服务（8120）
│   │   ├── main.py              #   manifest 驱动会话构建（v2.5 §五.4）
│   │   ├── backends/            #   AvatarRenderBackend 抽象 + wav2lip 适配（V3 插槽）
│   │   ├── server/ws_routes.py  #   原生 WS：PCM 口型驱动 + 语义行为指令
│   │   └── avatar_registry.py   #   形象清单注册表
│   └── web/                     # 演示前端（vue3 + tailwind + vite）
├── assets/
│   ├── avatars/default_coach/   # 标准形象包：avatar.yaml + states/ 姿态素材
│   └── models/                  # 权重放置位（见 check_env.py 提示）
├── mindbridge/                  # 共享包（pip install -e .）
│   ├── contracts/               #   avatar.py 形象清单 / behavior.py 语义行为指令（V3 契约）
│   ├── core/  adapters/  providers/  observability/
├── scripts/                     # check_env.py / start_all.py / e2e_smoke.py
└── .run/                        # 启动日志（start_all 生成）
```

## 端口与环境

| 服务 | 端口 | 运行环境 |
|---|---|---|
| brain-server | 8100 | MindBasic venv（FunASR/SenseVoice） |
| render-worker | 8120 | livetalking conda env（aiortc/Wav2Lip） |
| web | 5173 | npm（vite 代理 /api、/socket.io→8100，/lt-api→8120） |

本地开发的权重/帧数据复用：`apps/render-worker/{models,data,wav2lip}` 是
指向旧 LiveTalking 仓库的 NTFS junction（.gitignore 已排除）；便携部署时
按 `assets/avatars/default_coach/README.md` 把文件实体放入即可。

## V3 定制数字人插槽（v2.5 已铺设）

1. **形象清单**（`mindbridge/contracts/avatar.py`）：`avatar.yaml` 声明
   声线/人设/姿态素材 → `/api/avatars` 对外目录，前端形象选择器已接通；
2. **渲染后端抽象**（`apps/render-worker/backends/`）：wav2lip 为默认实现，
   MuseTalk/LivePortrait/Ditto 实现同名接口即可替换；
3. **语义行为指令**（`mindbridge/contracts/behavior.py`）：主脑下发
   `set_behavior(state=…, emotion=…, intensity=…)`，渲染端按清单翻译，
   微表情引擎可直接驱动连续表情；
4. **avatar_id 贯通**：前端 `/offer` + `vc_start` → 渲染会话 manifest 绑定。

## 开发规范（V2.6 起强制，防回潮）

改动合入前必须全绿（用 brain-server 的 venv 执行）：

```powershell
python scripts/lint.py                       # 静态检查（pyflakes，排除 vendored 上游）
python -m pytest tests -q                    # MindBridge 包套件
python -m pytest apps/brain-server/tests -q  # brain-server 套件
# 涉及渲染/全双工链路时追加：
#   python scripts/e2e_smoke.py（需 8120）
#   python apps/brain-server/scripts/e2e_duplex_loopback.py（需 8100+8120）
```

- 新代码必须配单测；vendored 上游源码（sensevoice/、render-worker 渲染内核）
  一律不改，问题列入 lint 排除清单；
- 敏感配置（`.env`）与权重/数据目录不入库（.gitignore 已排除）；
- 封版以 git tag 为准（当前：`v2.5-standalone`）。

## 验收（v2.5 执行报告）

- 回环 e2e **20/20**（独立 brain-server + render-worker 全链路）；
- brain-server 单测 **49/49**；render-worker 冒烟 **7/7** + 语义行为指令链路；
- 浏览器实测：WS/WebRTC 连接、avatar 选择器、`vc_start(avatar_id)` 贯通、
  渲染会话 customopt 全部指向本仓资产包。
