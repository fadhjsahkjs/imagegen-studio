"""Alpha-composite a patch with an optional mask and feathered edges."""

from argparse import ArgumentParser
from math import isfinite
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageFilter

from _pixels import color_mode, integers, load, save


def feather_mask(mask, radius):
    blurred = mask.filter(ImageFilter.GaussianBlur(radius))
    x = np.minimum(np.arange(mask.width) + 0.5, mask.width - np.arange(mask.width) - 0.5)
    y = np.minimum(np.arange(mask.height) + 0.5, mask.height - np.arange(mask.height) - 0.5)
    ramp = (np.minimum(y[:, None], x) / radius).clip(0, 1)
    return Image.fromarray(np.rint(np.asarray(blurred) * ramp).astype(np.uint8))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--patch", type=Path, required=True)
    parser.add_argument("--pos", type=lambda value: integers(value, 2), required=True)
    parser.add_argument("--mask", type=Path)
    parser.add_argument("--feather", type=float, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    base = load(args.base)
    mode = color_mode(base)
    base = base.convert("RGBA")
    patch = load(args.patch).convert("RGBA")
    x, y = args.pos
    if min(x, y) < 0 or x + patch.width > base.width or y + patch.height > base.height:
        parser.error("修补块必须落在底图内")
    if not isfinite(args.feather) or not 0 <= args.feather <= max(patch.size):
        parser.error("羽化半径须在零与修补块长边之间")
    mask = Image.new("L", patch.size, 255)
    if args.mask:
        source = load(args.mask)
        if source.size != patch.size:
            parser.error("遮罩与修补块尺寸必须相同")
        mask = source.convert("RGBA").getchannel("A") if color_mode(source) == "RGBA" else source.convert("L")
    if args.feather:
        mask = feather_mask(mask, args.feather)
    patch.putalpha(ImageChops.multiply(mask, patch.getchannel("A")))
    base.alpha_composite(patch, (x, y))
    save(base.convert(mode), args.output)


if __name__ == "__main__":
    main()
