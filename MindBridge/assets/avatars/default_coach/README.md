# default_coach 形象包说明

本目录是 v2.5 的第一个标准形象包，结构即 V3 形象资产规范的实例。

## 目录结构

```
default_coach/
├── avatar.yaml          # 形象清单（唯一契约，见 mindbridge/contracts/avatar.py）
├── states/              # 姿态素材（随仓分发，体积小）
│   ├── listen/ nod/ smile/ serious/   # 各 20 帧 PNG 姿态循环
│   └── *.wav            # 2.5s 静音循环（wav2lip 姿态底板的音频占位）
└── (data_dir)           # idle 帧/face 帧/坐标 —— 体积约 400MB，不随仓分发
```

## 数据目录（data_dir）如何提供

清单里 `data_dir: wav2lip256_avatar1` 是相对 render-worker `data/` 目录的
名字。两种提供方式：

1. **本地开发（junction）**：`apps/render-worker/data` 是指向旧 LiveTalking
   `data/` 的 NTFS junction（`.gitignore` 已排除），零拷贝；
2. **便携部署**：把旧仓库 `data/avatars/wav2lip256_avatar1/`（含
   `full_imgs/`、`face_imgs/`、`coords.pkl`）整体复制为
   `apps/render-worker/data/avatars/wav2lip256_avatar1/`，删除 junction 即可。

## 权重文件

`wav2lip256.pth`（约 205MB）与 `s3fd.pth`（约 86MB）同样走
`apps/render-worker/models` / `apps/render-worker/wav2lip` 两个 junction
指向旧仓；便携部署时把文件放入 `assets/models/wav2lip/`（见仓库根
README 与 `scripts/check_env.py` 的缺失提示）。

## 姿态素材来源

`states/` 下的 4 组姿态帧是 v2 阶段基于待机帧的色温/位移变体（演示级），
不是真实表情。V3 接入 MuseTalk/LivePortrait 后，`state_map` 的 `video`
字段可直接指向真实微表情片段或驱动参数，**清单结构无需变更**。
