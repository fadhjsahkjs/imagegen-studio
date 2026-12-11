"""Blur and feather an ellipse while retaining every pixel outside it."""

from argparse import ArgumentParser
from math import isfinite
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from _pixels import color_mode, integers, load, save


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--ellipse", type=lambda value: integers(value, 4), required=True)
    parser.add_argument("--radius", type=float, required=True)
    parser.add_argument("--feather", type=float, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cx, cy, rx, ry = args.ellipse
    if min(rx, ry) <= 0 or any(not isfinite(value) or value < 0 for value in (args.radius, args.feather)):
        parser.error("椭圆半径必须为正，模糊半径与羽化宽度须为有限非负数")
    source = load(args.input)
    image = source if source.mode in {"L", "LA", "RGB", "RGBA"} else source.convert(color_mode(source))
    distance = np.hypot((np.arange(image.width) - cx) / rx, ((np.arange(image.height) - cy) / ry)[:, None])
    weight = ((1 - distance) * min(rx, ry) / args.feather).clip(0, 1) if args.feather else distance <= 1
    mask = Image.fromarray(np.rint(weight * 255).astype(np.uint8))
    blur = image.filter(ImageFilter.GaussianBlur(args.radius))
    save(Image.composite(blur, image, mask), args.output)


if __name__ == "__main__":
    main()
