"""Compute a radial power spectrum in a standalone worker."""

import json
import sys
from math import log10

import numpy as np
from PIL import Image, ImageOps


def report(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        width, height = image.size
        side = min(width, height, 1440)
        left, top = (width - side) // 2, (height - side) // 2
        rgb = np.asarray(image.crop((left, top, left + side, top + side)).convert("RGB"), dtype=np.float64)
    light = rgb @ np.array([0.2126, 0.7152, 0.0722])
    light -= light.mean()
    window = np.hanning(side)
    light *= window[:, None] * window
    power = np.abs(np.fft.fftshift(np.fft.fft2(light))) ** 2

    axis = np.arange(side) - side // 2
    radius = np.hypot(axis[:, None], axis) / (side / 2)
    valid = radius <= 1
    bins = np.minimum((radius[valid] * 10).astype(int), 9)
    counts = np.bincount(bins, minlength=10)
    totals = np.bincount(bins, weights=power[valid], minlength=10)
    means = np.divide(totals, counts, out=np.zeros(10), where=counts != 0)
    reference = float(means[1])
    sufficient = reference > 1e-12
    bands = [
        {"label": f"{10 * i}-{10 * (i + 1)}%", "sample_count": int(counts[i]), "mean_power": float(mean),
         "db": 10 * log10(max(float(mean), 1e-30) / reference) if sufficient else None}
        for i, mean in enumerate(means)
    ]
    high = sum(band["db"] for band in bands[5:]) / 5 if sufficient else None
    return {
        "original_width": width, "original_height": height, "crop_size": side, "bands": bands,
        "reference_mean_power": reference, "sufficient_signal": sufficient, "high_frequency_mean_db": high,
        "message": None if sufficient else "图像基准频段信号过低，不足以判断",
    }


if __name__ == "__main__":
    print(json.dumps(report(sys.argv[1]), allow_nan=False))
