"""Capture incoming parts in wire order, hashing the received file bytes."""

import hashlib
from io import BytesIO

from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header


def parse_parts(content_type: str, body: bytes) -> list[dict]:
    media_type, options = parse_options_header(content_type)
    if media_type != b"multipart/form-data" or not options.get(b"boundary"):
        raise ValueError("Expected multipart/form-data with a boundary")

    parts: list[dict] = []
    headers: dict[bytes, bytes] = {}
    header_name, header_value = bytearray(), bytearray()
    content = BytesIO()
    complete = False

    def part_begin() -> None:
        nonlocal content
        headers.clear()
        content = BytesIO()

    def header_field(data: bytes, start: int, end: int) -> None:
        header_name.extend(data[start:end])

    def header_data(data: bytes, start: int, end: int) -> None:
        header_value.extend(data[start:end])

    def header_end() -> None:
        headers[bytes(header_name).lower()] = bytes(header_value)
        header_name.clear()
        header_value.clear()

    def part_data(data: bytes, start: int, end: int) -> None:
        content.write(data[start:end])

    def part_end() -> None:
        disposition, params = parse_options_header(headers.get(b"content-disposition"))
        if disposition != b"form-data" or b"name" not in params:
            raise ValueError("Multipart part is missing its form-data name")
        part = {"name": params[b"name"].decode("utf-8")}
        value = content.getvalue()
        if b"filename" in params:
            content_type = headers.get(b"content-type")
            part.update(
                filename=params[b"filename"].decode("utf-8"),
                content_type=content_type.decode("latin-1") if content_type else None,
                sha256=hashlib.sha256(value).hexdigest(),
                size_bytes=len(value),
            )
        else:
            part["value"] = value.decode("utf-8")
        parts.append(part)

    def end() -> None:
        nonlocal complete
        complete = True

    parser = MultipartParser(options[b"boundary"], {
        "on_part_begin": part_begin,
        "on_header_field": header_field,
        "on_header_value": header_data,
        "on_header_end": header_end,
        "on_part_data": part_data,
        "on_part_end": part_end,
        "on_end": end,
    })
    parser.write(body)
    parser.finalize()
    if not complete:
        raise ValueError("Incomplete multipart body")
    return parts
