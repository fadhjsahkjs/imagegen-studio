"""PNG responses in the direction-corrected coordinate system."""

from io import BytesIO
from typing import Annotated

from fastapi import Query
from fastapi.responses import Response
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field

from .common import invalid


class Point(BaseModel):
    x: int = Field(strict=True, ge=0)
    y: int = Field(strict=True, ge=0)


class Rect(Point):
    model_config = ConfigDict(extra="forbid")
    w: int = Field(strict=True, gt=0)
    h: int = Field(strict=True, gt=0)

    @property
    def box(self):
        return self.x, self.y, self.x + self.w, self.y + self.h


def crop_rect(x: Annotated[int, Query(ge=0)], y: Annotated[int, Query(ge=0)],
              w: Annotated[int, Query(gt=0)], h: Annotated[int, Query(gt=0)]) -> Rect:
    return Rect(x=x, y=y, w=w, h=h)


def validate_rect(rect: Rect, width: int | None, height: int | None):
    if width is None or height is None or rect.box[2] > width or rect.box[3] > height:
        raise invalid("矩形选区超出方向校正后的原图范围")


def png_image(image):
    # PNG supports palette transparency and 16-bit grayscale directly.
    if image.mode == "I;16B":
        return image.convert("I;16")
    if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
        return image.convert("RGBA" if "A" in image.getbands() else "RGB")
    return image


def crop_png(path, rect: Rect, scale=1.0):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        validate_rect(rect, *image.size)
        crop = png_image(image.crop(rect.box))
        if scale != 1:
            if scale > Image.MAX_IMAGE_PIXELS:
                raise invalid("缩放后的像素总量过大")
            size = tuple(max(1, round(edge * scale)) for edge in crop.size)
            if size[0] * size[1] > Image.MAX_IMAGE_PIXELS:
                raise invalid("缩放后的像素总量过大")
            if crop.mode in {"1", "P"}:
                crop = crop.convert("RGBA" if "transparency" in crop.info else "RGB")
            if crop.mode.startswith("I;16"):
                crop = crop.convert("I")
            crop = crop.resize(size, Image.Resampling.LANCZOS)
        output = BytesIO()
        crop.save(output, "PNG")
    coordinates = f"{rect.x},{rect.y},{rect.w},{rect.h}"
    return Response(output.getvalue(), media_type="image/png", headers={
        "Cache-Control": "private, no-store", "X-Source-Rect": coordinates,
        "X-Source-Width": str(image.width), "X-Source-Height": str(image.height),
        "X-Scale-Factor": str(scale),
    })
