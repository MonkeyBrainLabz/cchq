"""Cut a drawing off its white background into a transparent PNG, with an optional ink outline.

  python cutout.py art/*.png -o cutouts
  python cutout.py shop.png -o cutouts --seed 790,400 --outline 4
  python cutout.py shop.png -o cutouts --drop-below 700
Needs: numpy pillow scipy
"""
import argparse, glob
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

INK = (26, 16, 32)


def cutout(src, threshold=236, seeds=(), keep_all=False, drop_below=None, outline=0.0, ink=INK):
    rgb = np.asarray(Image.open(src).convert("RGB")).astype(np.float32)
    white = rgb.min(axis=2) >= threshold
    lab, _ = ndimage.label(white)
    # background = white touching the border, plus any enclosed pocket you point at
    ids = set(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    for x, y in seeds:
        if not lab[y, x]:
            print(f"warning: seed {x},{y} is not on white")
        ids.add(lab[y, x])
    mask = ~np.isin(lab, [i for i in ids if i])
    if drop_below is not None:                       # baked-in ground slab
        mask[drop_below:] = False
    if not keep_all and mask.any():                  # keep the biggest piece, drop specks and shadows
        parts, n = ndimage.label(mask)
        mask = parts == 1 + np.argmax(ndimage.sum(mask, parts, range(1, n + 1)))
    for _ in range(2):                               # defringe: light pixels on the edge are leftover background
        edge = mask & ~ndimage.binary_erosion(mask)
        mask &= ~(edge & (rgb.min(axis=2) >= 205))
    alpha = np.clip(ndimage.gaussian_filter(mask.astype(np.float32), 0.8), 0, 1)
    if outline > 0:
        pad = int(outline) + 2
        rgb = np.pad(rgb, ((pad, pad), (pad, pad), (0, 0)), constant_values=255)
        alpha, mask = np.pad(alpha, pad), np.pad(mask, pad)
        ring = np.clip(outline + 0.5 - ndimage.distance_transform_edt(~mask), 0, 1) * ~mask
        rgb[ring > alpha] = ink
        alpha = np.maximum(alpha, ring)
    rgb[alpha < 0.02] = ink                          # stops the old white bleeding into edges when scaled
    out = Image.fromarray(np.dstack([rgb, alpha * 255]).clip(0, 255).astype(np.uint8), "RGBA")
    box = out.getchannel("A").point(lambda a: 255 if a > 5 else 0).getbbox()
    return out.crop(box) if box else out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images", nargs="+")
    ap.add_argument("-o", "--out", default="cutouts")
    ap.add_argument("--threshold", type=int, default=236, help="how white counts as background")
    ap.add_argument("--seed", action="append", default=[], help="x,y inside an enclosed white area to remove")
    ap.add_argument("--keep-all", action="store_true", help="keep every separate piece")
    ap.add_argument("--drop-below", type=int, help="erase everything under this row")
    ap.add_argument("--outline", type=float, default=0.0, help="ink line width in pixels")
    a = ap.parse_args()
    seeds = [tuple(int(v) for v in s.split(",")) for s in a.seed]
    files = [f for pat in a.images for f in (sorted(glob.glob(pat)) or [pat])]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in files:
        dest = out / (Path(f).stem + ".png")
        if dest.resolve() == Path(f).resolve():
            raise SystemExit(f"refusing to overwrite the source: {f}")
        cutout(f, a.threshold, seeds, a.keep_all, a.drop_below, a.outline).save(dest)
        print(dest)


if __name__ == "__main__":
    main()
