import os
import sys
import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def corner_bg(arr):
    h, w = arr.shape[:2]
    patch = np.concatenate([
        arr[0:24, 0:24].reshape(-1, 3),
        arr[0:24, w - 24:w].reshape(-1, 3),
        arr[h - 24:h, 0:24].reshape(-1, 3),
        arr[h - 24:h, w - 24:w].reshape(-1, 3),
    ])
    return np.median(patch, axis=0)


def row_runs(mask):
    rows = mask.any(axis=1)
    runs, inrun, start = [], False, 0
    for y, v in enumerate(rows):
        if v and not inrun:
            start, inrun = y, True
        elif not v and inrun:
            runs.append((start, y - 1))
            inrun = False
    if inrun:
        runs.append((start, len(rows) - 1))
    return runs


def illustration_matte(arr, dist, bg, bgish_thr=12):
    """分离主体：去掉外部背景、地面投影与背景噪点，并输出去底色污染的边缘颜色。"""
    bgish = dist < bgish_thr
    lbl, _ = ndimage.label(bgish)
    border = set(lbl[0, :]) | set(lbl[-1, :]) | set(lbl[:, 0]) | set(lbl[:, -1])
    border.discard(0)
    outside_bg = np.isin(lbl, list(border))
    content = ~outside_bg

    lblc, nc = ndimage.label(content)
    if nc:
        sizes = ndimage.sum(content, lblc, range(1, nc + 1))
        keep = np.zeros(nc + 1, dtype=bool)
        keep[1:] = sizes >= max(300, 0.0002 * content.size)
        h, w = content.shape
        for i, sl in enumerate(ndimage.find_objects(lblc), start=1):
            if sl is None:
                continue
            # 去掉右下角平台水印残留
            if sl[0].start > 0.85 * h and sl[1].start > 0.70 * w:
                keep[i] = False
        content = keep[lblc]

    runs = row_runs(content)
    if runs:
        main = max(runs, key=lambda r: r[1] - r[0])
        content[main[1] + 1:, :] = False

    alpha = np.where(content, 255.0, 0.0)
    band = ndimage.binary_dilation(outside_bg, iterations=1) & content
    a = np.clip((dist - 5.0) / 18.0, 0.0, 1.0)
    alpha[band] = a[band] * 255.0

    rgb = arr.copy()
    ab = np.maximum(a[band], 0.18)[:, None]
    rgb[band] = np.clip((arr[band] - (1.0 - ab) * bg) / ab, 0, 255)
    return rgb, alpha


def lineart_alpha(dist):
    """线稿：按与底色的距离生成柔和 alpha，内部保持透明。"""
    return np.clip((dist - 5.0) / 26.0, 0.0, 1.0) * 255.0


def process(src, dst, mode="illustration", max_side=1024, pad_ratio=0.06):
    img = Image.open(src).convert("RGB")
    arr = np.asarray(img).astype(np.float32)
    bg = corner_bg(arr)
    dist = np.sqrt(((arr - bg) ** 2).sum(axis=2))
    if mode == "illustration":
        rgb, alpha = illustration_matte(arr, dist, bg)
    else:
        rgb, alpha = arr, lineart_alpha(dist)

    rgba = np.dstack([rgb, alpha]).astype(np.uint8)
    out = Image.fromarray(rgba, "RGBA")
    bbox = out.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
    out = out.crop(bbox)

    w, h = out.size
    pad = int(max(w, h) * pad_ratio)
    canvas = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    canvas.paste(out, (pad, pad), out)

    if max(canvas.size) > max_side:
        scale = max_side / max(canvas.size)
        canvas = canvas.resize(
            (round(canvas.width * scale), round(canvas.height * scale)), Image.LANCZOS
        )
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    canvas.save(dst, "PNG", optimize=True)
    print("saved:", os.path.relpath(dst, ROOT), canvas.size)


def recolor(src, dst, rgb):
    img = Image.open(src).convert("RGBA")
    a = np.asarray(img).astype(np.float32)
    a[..., 0], a[..., 1], a[..., 2] = rgb
    Image.fromarray(a.astype(np.uint8), "RGBA").save(dst, "PNG", optimize=True)
    print("saved:", os.path.relpath(dst, ROOT))


if __name__ == "__main__":
    emo = os.path.join(ROOT, "表情")
    out_emo = os.path.join(ROOT, "透明版", "表情")
    for name in ["平静", "开心", "焦虑", "低落", "烦躁", "其他"]:
        process(os.path.join(emo, name + ".jpg"), os.path.join(out_emo, name + ".png"))

    logo_src = os.path.join(ROOT, "项目logo", "logo.jpg")
    logo_out = os.path.join(ROOT, "透明版", "项目logo")
    process(logo_src, os.path.join(logo_out, "logo-透明-梅紫.png"), mode="lineart", max_side=1024, pad_ratio=0.02)
    recolor(os.path.join(logo_out, "logo-透明-梅紫.png"), os.path.join(logo_out, "logo-透明-奶白.png"), (253, 250, 246))
