"""一次性脚本：为 LiveTalking 生成情感姿态底板资产（listen/nod/smile/serious）。

基于 wav2lip256_avatar1 的待机帧做真实可见的视觉变化：
- listen  : 原始帧 + 轻微暖色（倾听）
- nod     : 垂直位移振荡（点头）
- smile   : 提亮 + 饱和度提升（微笑）
- serious : 冷色 + 压暗（严肃）
每个姿态配 2.5s 静音音频循环（set_custom_state 要求 audiopath 存在才生效；
短循环保证 TTS 到达时姿态循环已结束，不会劫持回复语音）。
"""
import json
import os
import struct
import wave

import cv2
import numpy as np

ROOT = r"C:\Users\26329\Desktop\具体项目\AI_psychologist\LiveTalking"
SRC_DIR = os.path.join(ROOT, "data", "avatars", "wav2lip256_avatar1", "full_imgs")
OUT_DIR = os.path.join(ROOT, "data", "custom")

POSTURES = {
    "listen": {"audiotype": 2, "frames": range(0, 20), "mode": "warm"},
    "nod": {"audiotype": 3, "frames": range(20, 40), "mode": "nod"},
    "smile": {"audiotype": 4, "frames": range(40, 60), "mode": "bright"},
    "serious": {"audiotype": 5, "frames": range(60, 80), "mode": "cold"},
}


def imread_cn(path):
    """cv2.imread 不支持中文路径：np.fromfile + imdecode 绕开。"""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"读取失败: {path}")
    return img


def imwrite_cn(path, img):
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise RuntimeError(f"编码失败: {path}")
    buf.tofile(path)


def grade(frame, mode, idx):
    img = frame.astype(np.float32)
    if mode == "warm":
        img = img * np.array([1.06, 1.03, 0.97], dtype=np.float32) + 6.0
    elif mode == "bright":
        img = img * 1.10 + 8.0
    elif mode == "cold":
        img = img * np.array([0.94, 0.99, 1.07], dtype=np.float32) - 6.0
    elif mode == "nod":
        h, w = img.shape[:2]
        shift = int(round(3.0 * np.sin(idx / 20.0 * 2 * np.pi * 2)))
        m = np.float32([[1, 0, 0], [0, 1, shift]])
        img = cv2.warpAffine(img, m, (w, h), borderValue=(16, 19, 28))
    return np.clip(img, 0, 255).astype(np.uint8)


def write_silence(path, seconds=2.5):
    n = int(16000 * seconds)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(struct.pack(f"<{n}h", *([0] * n)))


def main():
    config = []
    os.makedirs(OUT_DIR, exist_ok=True)
    for audiotype, spec in POSTURES.items():
        img_dir = os.path.join(OUT_DIR, audiotype)
        os.makedirs(img_dir, exist_ok=True)
        for i, frame_no in enumerate(spec["frames"]):
            src = os.path.join(SRC_DIR, f"{frame_no:08d}.png")
            img = imread_cn(src)
            out = grade(img, spec["mode"], i)
            imwrite_cn(os.path.join(img_dir, f"{i:02d}.png"), out)
        audio_path = os.path.join(OUT_DIR, f"{audiotype}.wav")
        write_silence(audio_path)
        config.append({
            "audiotype": spec["audiotype"],  # 整数键：base_avatar 用 custom_audiotype>1 比较
            "imgpath": img_dir,
            "audiopath": audio_path,
        })
    cfg_path = os.path.join(OUT_DIR, "customvideo_config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    print(f"生成完成: {cfg_path}")


if __name__ == "__main__":
    main()
