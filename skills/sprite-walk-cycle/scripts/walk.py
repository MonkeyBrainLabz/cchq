"""Turn a few side-view drawings (white background) into an aligned walk cycle.

  python walk.py left.png passing.png right.png -o walk --order 0,1,2,1
Writes walk_NN.png frames, sheet.png and walk.gif. Needs: numpy pillow scipy
"""
import argparse
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage


def cut(src):
    rgb = np.asarray(Image.open(src).convert("RGB")).astype(np.float32)
    dist = 255 - rgb.min(axis=2)
    lab, n = ndimage.label(ndimage.binary_closing(dist > 22, iterations=2))
    if not n:
        raise SystemExit(f"no figure found in {src}")
    sizes = ndimage.sum(lab > 0, lab, range(1, n + 1))
    keep = np.isin(lab, 1 + np.where(sizes > 0.02 * sizes.max())[0])
    keep = ndimage.binary_fill_holes(keep)
    alpha = np.where(ndimage.binary_erosion(keep, iterations=3), 1.0, np.clip((dist - 10) / 25, 0, 1) * keep)
    img = Image.fromarray(np.dstack([rgb, alpha * 255]).astype(np.uint8), "RGBA")
    ys, _ = np.where(keep)
    top, bottom = ys.min(), ys.max()
    head_x = np.where(keep[top: top + int(0.22 * (bottom - top)) + 1])[1].mean()
    return img, head_x, top, bottom


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images", nargs="+", help="drawings in pose order")
    ap.add_argument("-o", "--out", default="walk")
    ap.add_argument("--order", help="frame order, e.g. 0,1,2,1 (default: as given)")
    ap.add_argument("--fps", type=float, default=6)
    ap.add_argument("--flip", action="store_true", help="mirror to walk the other way")
    ap.add_argument("--scale", action="store_true", help="resize drawings to the same figure height")
    a = ap.parse_args()
    cuts = [cut(f) for f in a.images]
    order = [int(i) for i in a.order.split(",")] if a.order else list(range(len(cuts)))
    height = float(np.median([b - t for _, _, t, b in cuts]))
    placed = []
    for img, hx, top, bottom in cuts:
        s = height / (bottom - top) if a.scale else 1.0
        img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
        placed.append((img, hx * s, bottom * s))
    pad = 40                                          # shared canvas: same head x, same feet line
    left = max(x for _, x, _ in placed)
    right = max(i.width - x for i, x, _ in placed)
    up = max(y for _, _, y in placed)
    down = max(i.height - y for i, _, y in placed)
    size = (int(left + right) + 2 * pad, int(up + down) + 2 * pad)
    frames = []
    for k in order:
        img, hx, feet = placed[k]
        canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        canvas.alpha_composite(img, (round(pad + left - hx), round(pad + up - feet)))
        frames.append(canvas.transpose(Image.FLIP_LEFT_RIGHT) if a.flip else canvas)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    sheet = Image.new("RGBA", (size[0] * len(frames), size[1]), (255, 255, 255, 255))
    preview = []
    for i, f in enumerate(frames):
        f.save(out / f"walk_{i + 1:02d}.png")
        sheet.alpha_composite(f, (i * size[0], 0))
        preview.append(Image.alpha_composite(Image.new("RGBA", size, (90, 90, 110, 255)), f).convert("RGB"))
    sheet.save(out / "sheet.png")
    preview[0].save(out / "walk.gif", save_all=True, append_images=preview[1:], duration=round(1000 / a.fps), loop=0)
    print(f"{len(frames)} frames, {size[0]}x{size[1]} -> {out}")


if __name__ == "__main__":
    main()
