"""Shared lossless I/O and coordinate parsing for local postprocessing."""

from argparse import ArgumentTypeError

from PIL import Image, ImageOps


def integers(value, count, separator=","):
    try:
        values = tuple(map(int, value.split(separator)))
        if len(values) == count:
            return values
    except ValueError:
        pass
    raise ArgumentTypeError(f"需要 {count} 个以 {separator} 分隔的整数")


def load(path):
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image)


def color_mode(image):
    return "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"


def save(image, path):
    if image.mode == "I;16B":
        image = image.convert("I;16")
    if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
        image = image.convert(color_mode(image))
    # Exclusive creation also protects read-only caches reached through links.
    with open(path, "xb") as file:
        try:
            image.save(file, "PNG")
        except BaseException:
            file.close()
            path.unlink()
            raise
