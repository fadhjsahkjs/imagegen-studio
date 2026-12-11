"""Key a green screen to RGBA with soft edges and spill suppression."""

from argparse import ArgumentParser
from pathlib import Path

import numpy as np
from PIL import Image

from _pixels import load, save


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--dominance", type=float, default=0.08, help="Minimum green dominance, on a 0–1 scale")
    parser.add_argument("--edge-low", type=float, default=0.02)
    parser.add_argument("--edge-high", type=float, default=0.35)
    parser.add_argument("--despill", type=float, default=0.8)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (0 <= args.dominance <= 1 and 0 <= args.edge_low < args.edge_high <= 1 and 0 <= args.despill <= 1):
        parser.error("参数须在 0 和 1 之间，且 edge-low 小于 edge-high")
    pixels = np.asarray(load(args.input).convert("RGBA"), dtype=np.float32) / 255
    r, g, b, alpha = np.moveaxis(pixels, -1, 0)
    green = np.maximum(0, g - np.maximum(r, b))
    t = ((green - args.dominance - args.edge_low) / (args.edge_high - args.edge_low)).clip(0, 1)
    keyed = t * t * (3 - 2 * t)
    g -= args.despill * keyed * green
    alpha *= 1 - keyed
    save(Image.fromarray(np.rint(pixels * 255).astype(np.uint8)), args.output)


if __name__ == "__main__":
    main()
