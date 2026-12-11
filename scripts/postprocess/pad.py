"""Pad a file to an exact aspect ratio without resampling it."""

from argparse import ArgumentParser
from math import gcd
from pathlib import Path

from PIL import Image, ImageColor

from _pixels import color_mode, integers, load, save


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--ratio", type=lambda value: integers(value, 2, ":"), required=True)
    parser.add_argument("--anchor", choices=("center", "top", "bottom", "left", "right"), default="center")
    parser.add_argument("--color", default="#ffffff")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    w, h = args.ratio
    if min(w, h) <= 0:
        parser.error("宽高比例必须为正数")
    divisor = gcd(w, h)
    w, h = w // divisor, h // divisor
    image = load(args.input)
    color = (0, 0, 0, 0) if args.color.lower() == "transparent" else ImageColor.getcolor(args.color, "RGBA")
    mode = "RGBA" if color[3] != 255 else color_mode(image)
    factor = max((image.width + w - 1) // w, (image.height + h - 1) // h)
    if w * h * factor ** 2 > Image.MAX_IMAGE_PIXELS:
        parser.error("补边后的像素总量过大")
    result = Image.new(mode, (w * factor, h * factor), color if mode == "RGBA" else color[:3])
    dx, dy = result.width - image.width, result.height - image.height
    x = {"left": 0, "right": dx}.get(args.anchor, dx // 2)
    y = {"top": 0, "bottom": dy}.get(args.anchor, dy // 2)
    result.paste(image.convert(mode), (x, y))
    save(result, args.output)


if __name__ == "__main__":
    main()
