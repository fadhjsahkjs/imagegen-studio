"""Crop an exact pixel rectangle after correcting EXIF orientation."""

from argparse import ArgumentParser
from pathlib import Path

from _pixels import integers, load, save


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--rect", type=lambda value: integers(value, 4), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    image = load(args.input)
    x, y, w, h = args.rect
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > image.width or y + h > image.height:
        parser.error("裁切矩形超出方向校正后的原图范围")
    save(image.crop((x, y, x + w, y + h)), args.output)


if __name__ == "__main__":
    main()
