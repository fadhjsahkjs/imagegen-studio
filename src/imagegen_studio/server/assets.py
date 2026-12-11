"""Content-addressed original files and on-demand previews."""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from PIL import ExifTags, Image, ImageOps
from pydantic import BaseModel, StringConstraints
from starlette.concurrency import run_in_threadpool

from .auth import require_actor
from .common import database, encode, invalid, missing, new_id
from .hierarchy import PATH_QUERY, slot_path
from .pixels import Rect, crop_png, crop_rect, validate_rect

router = APIRouter(prefix="/assets", dependencies=[Depends(require_actor)])
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
FORMATS = {"PNG": ("image/png", ".png"), "JPEG": ("image/jpeg", ".jpg"), "WEBP": ("image/webp", ".webp")}
CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
    "font-src data: blob:; media-src data: blob:; connect-src 'none'; frame-src 'none'; "
    "form-action 'none'; base-uri 'none'"
)
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def staging(settings) -> Path:
    return settings.data_dir / "staging" / f"{new_id()}.part"


def asset(db, sha: str) -> dict:
    row = db.execute("SELECT * FROM assets WHERE sha256 = ?", (sha,)).fetchone()
    if row is None:
        raise missing("资产不存在")
    return asset_metadata(db, row)


def asset_metadata(db, row):
    result = dict(row)
    sha = result["sha256"]
    roi = result.pop("face_roi_json")
    refs = db.execute("""SELECT role, count(*) AS count FROM revision_refs
        WHERE asset_sha = ? GROUP BY role ORDER BY role""", (sha,)).fetchall()
    return result | {"face_roi": json.loads(roi) if roi else None,
                     "use_count": sum(row["count"] for row in refs),
                     "roles": [row["role"] for row in refs], "tags": [
        row[0] for row in db.execute("SELECT tag FROM asset_tags WHERE asset_sha = ? ORDER BY tag", (sha,))
    ]}


def asset_path(db, settings, sha: str) -> Path:
    path = settings.data_dir / asset(db, sha)["rel_path"]
    if not path.is_file():
        raise missing("对象池缺少资产文件")
    return path


def inspect(path: Path, content_type: str):
    if content_type == "text/html":
        try:
            value = path.read_text(encoding="utf-8")
        except UnicodeError as error:
            raise invalid("HTML 必须为 UTF-8 文本") from error
        if not value.strip() or any(ord(char) < 32 and char not in "\r\n\t\f" for char in value):
            raise invalid("HTML 必须为 UTF-8 文本")
        return "text/html", ".html", None, None
    try:
        with Image.open(path) as image:
            mime, ext = FORMATS[image.format]
            image.verify()
        with Image.open(path) as image:
            return mime, ext, *ImageOps.exif_transpose(image).size
    except (OSError, ValueError, KeyError, SyntaxError, Image.DecompressionBombError) as error:
        raise invalid("需要有效的 PNG、JPEG、WebP 或 UTF-8 HTML") from error


def normalize_existing_dimensions(settings):
    """Bring the M1 catalogue into the preview coordinate system once."""
    with database(settings) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != 0:
            return
        rows = db.execute("SELECT sha256, rel_path, width, height FROM assets WHERE width IS NOT NULL").fetchall()
    corrections = []
    for row in rows:
        try:
            with Image.open(settings.data_dir / row["rel_path"]) as image:
                if image.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
                    size = (image.height, image.width)
                    if size != (row["width"], row["height"]):
                        corrections.append((*size, row["sha256"]))
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            # An unreadable object should not prevent access to the rest of the catalogue.
            continue
    with database(settings, write=True) as db:
        db.executemany("UPDATE assets SET width = ?, height = ? WHERE sha256 = ?", corrections)
        # This version tracks asset metadata semantics independently of the SQL schema.
        db.execute("PRAGMA user_version = 1")


def publish(settings, part: Path, sha: str, content_type: str) -> tuple[dict, bool]:
    rel_path = f"objects/{sha[:2]}/{sha[2:]}"
    target = settings.data_dir / rel_path
    with database(settings) as db:
        if target.is_file() and db.execute("SELECT 1 FROM assets WHERE sha256 = ?", (sha,)).fetchone():
            return asset(db, sha), False
    mime, ext, width, height = inspect(part, content_type)
    size = part.stat().st_size
    target.parent.mkdir(parents=True, exist_ok=True)
    with database(settings, write=True) as db:
        result = db.execute("""
            INSERT INTO assets (sha256, bytes, mime, width, height, rel_path, ext)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (sha256) DO NOTHING
        """, (sha, size, mime, width, height, rel_path, ext))
        existing = asset(db, sha)
        target = settings.data_dir / existing["rel_path"]
        if result.rowcount == 1 or not target.is_file():
            os.replace(part, target)
        return existing, result.rowcount == 1


def store_image(settings, content: bytes) -> dict:
    part = staging(settings)
    try:
        part.write_bytes(content)
        # Check an existing asset's type too, since content addresses are shared with HTML.
        result, _ = publish(settings, part, hashlib.sha256(content).hexdigest(), "")
        if result["width"] is None:
            raise invalid("网关输出不是图片")
        return result
    finally:
        part.unlink(missing_ok=True)


class CheckInput(BaseModel):
    shas: list[Sha]


@router.post("/check")
def check(data: CheckInput, request: Request):
    result = {"existing": [], "missing": []}
    settings = request.app.state.settings
    with database(request) as db:
        for sha in dict.fromkeys(data.shas):
            row = db.execute("SELECT rel_path FROM assets WHERE sha256 = ?", (sha,)).fetchone()
            key = "existing" if row and (settings.data_dir / row[0]).is_file() else "missing"
            result[key].append(sha)
    return result


@router.put("/{sha}/content")
async def upload(sha: Sha, request: Request):
    settings = request.app.state.settings
    part = staging(settings)
    checksum = hashlib.sha256()
    try:
        with part.open("wb") as file:
            async for chunk in request.stream():
                checksum.update(chunk)
                await run_in_threadpool(file.write, chunk)
        if checksum.hexdigest() != sha:
            raise invalid("上传内容与 SHA-256 不一致")
        mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        record, created = await run_in_threadpool(publish, settings, part, sha, mime)
        return JSONResponse(record, status_code=201 if created else 200)
    finally:
        part.unlink(missing_ok=True)


@router.get("/{sha}")
def metadata(sha: Sha, request: Request):
    with database(request) as db:
        return asset(db, sha)


@router.get("")
def catalogue(request: Request, q: str = "", tag: Annotated[list[str] | None, Query()] = None,
              role: str = "", limit: Annotated[int, Query(ge=1, le=500)] = 50):
    q = q.strip().lower()
    role = role.strip()
    clauses, args = [], []
    if q:
        clauses.append("""(substr(a.sha256, 1, length(?)) = ?
            OR EXISTS (SELECT 1 FROM asset_tags t WHERE t.asset_sha = a.sha256 AND instr(lower(t.tag), ?))
            OR EXISTS (SELECT 1 FROM revision_refs r WHERE r.asset_sha = a.sha256
                AND (instr(lower(r.role), ?) OR instr(lower(r.instruction), ?)))
            OR EXISTS (SELECT 1 FROM legacy_index l WHERE (l.asset_sha = a.sha256 OR l.preview_sha = a.sha256
                OR l.sha256 = a.sha256) AND (instr(lower(l.rel_path), ?) OR instr(lower(l.note), ?)
                OR instr(lower(l.source), ?))))""")
        args.extend([q] * 8)
    for value in dict.fromkeys(t.strip() for t in tag or [] if t.strip()):
        clauses.append("""EXISTS (SELECT 1 FROM asset_tags t WHERE t.asset_sha = a.sha256
            AND (t.tag = ? OR (? = '锁定锚点' AND t.tag = 'locked_anchor')))""")
        args.extend([value, value])
    if role:
        clauses.append("EXISTS (SELECT 1 FROM revision_refs r WHERE r.asset_sha = a.sha256 AND r.role = ?)")
        args.append(role)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with database(request) as db:
        rows = db.execute("SELECT a.* FROM assets a" + where + " ORDER BY a.created_at DESC, a.sha256 LIMIT ?",
                          [*args, limit]).fetchall()
        tags = [row[0] for row in db.execute("SELECT DISTINCT tag FROM asset_tags ORDER BY tag")]
        roles = [row[0] for row in db.execute("SELECT DISTINCT role FROM revision_refs WHERE role != '' ORDER BY role")]
        return {"items": [asset_metadata(db, row) for row in rows], "tags": tags, "roles": roles}


@router.get("/{sha}/uses")
def uses(sha: Sha, request: Request):
    with database(request) as db:
        asset(db, sha)
        revisions = []
        paths = {}
        for row in db.execute("""SELECT b.slot_id, b.id AS branch_id, v.id AS revision_id, v.seq,
                r.ordinal, r.role, r.instruction, v.created_at
            FROM revision_refs r JOIN revisions v ON v.id = r.revision_id
            JOIN branches b ON b.id = v.branch_id WHERE r.asset_sha = ?
            ORDER BY v.created_at, v.rowid, r.ordinal""", (sha,)):
            slot_id = row["slot_id"]
            if slot_id not in paths:
                paths[slot_id] = slot_path(db.execute(PATH_QUERY + " WHERE s.id = ?", (slot_id,)).fetchone())
            revisions.append(dict(row) | {"path": paths[slot_id]})
        operations = [dict(row) | {"output_image_ids": [item[0] for item in db.execute(
            "SELECT id FROM images WHERE operation_id = ? ORDER BY ordinal, rowid", (row["operation_id"],)
        )]} for row in db.execute("""SELECT o.id AS operation_id, o.kind, o.slot_id, p.ordinal, p.role, o.created_at
            FROM operation_inputs p JOIN operations o ON o.id = p.operation_id WHERE p.asset_sha = ?
            ORDER BY o.created_at, o.rowid, p.ordinal""", (sha,))]
        images = [dict(row) | {"is_final": bool(row["is_final"])} for row in db.execute("""
            SELECT i.slot_id, i.id AS image_id, i.origin, (s.final_image_id IS i.id) AS is_final
            FROM images i JOIN slots s ON s.id = i.slot_id WHERE i.asset_sha = ?
            ORDER BY i.created_at, i.rowid""", (sha,))]
    return {"asset_sha": sha, "revisions": revisions, "operations": operations, "images": images}


class RoiInput(BaseModel):
    face_roi: Rect | None


@router.patch("/{sha}/roi")
def update_roi(sha: Sha, data: RoiInput, request: Request):
    with database(request, write=True) as db:
        record = asset(db, sha)
        rect = data.face_roi
        if rect is not None:
            validate_rect(rect, record["width"], record["height"])
        value = rect.model_dump() if rect is not None else None
        db.execute("UPDATE assets SET face_roi_json = ? WHERE sha256 = ?", (encode(value) if value else None, sha))
        return record | {"face_roi": value}


@router.get("/{sha}/crop")
def crop_asset(sha: Sha, request: Request, rect: Annotated[Rect, Depends(crop_rect)],
               scale: Annotated[float, Query(gt=0, allow_inf_nan=False)] = 1.0):
    settings = request.app.state.settings
    with database(request) as db:
        record = asset(db, sha)
        validate_rect(rect, record["width"], record["height"])
        path = asset_path(db, settings, sha)
    return crop_png(path, rect, scale)


@router.get("/{sha}/content")
def content(sha: Sha, request: Request):
    settings = request.app.state.settings
    with database(request) as db:
        record = asset(db, sha)
        path = asset_path(db, settings, sha)
    headers = PRIVATE | {"ETag": f'"{sha}"', "Accept-Ranges": "bytes"}
    matches = request.headers.get("if-none-match", "").split(",")
    if any(value.strip().removeprefix("W/") in {"*", headers["ETag"]} for value in matches):
        return Response(status_code=304, headers=headers)
    byte_range = request.headers.get("range")
    filename = f"{sha}.{record['ext'].lstrip('.')}"
    download_headers = headers | {"Content-Disposition": f'attachment; filename="{filename}"'}
    if byte_range and request.headers.get("if-range", headers["ETag"]) == headers["ETag"]:
        bounds = parse_range(byte_range, record["bytes"])
        if bounds is None:
            return Response(status_code=416, headers=headers | {"Content-Range": f"bytes */{record['bytes']}"})
        start, end = bounds
        return StreamingResponse(file_slice(path, start, end), media_type=record["mime"], status_code=206,
                                 headers=download_headers | {
                                     "Content-Range": f"bytes {start}-{end}/{record['bytes']}",
                                     "Content-Length": str(end - start + 1),
                                 })
    # The range is implemented here so it also works with the earliest supported Starlette.
    if byte_range:
        return StreamingResponse(file_slice(path, 0, record["bytes"] - 1), media_type=record["mime"],
                                 headers=download_headers | {"Content-Length": str(record["bytes"])})
    return FileResponse(path, media_type=record["mime"], filename=filename, headers=headers)


def parse_range(value, size):
    match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", value)
    if not match or size == 0:
        return None
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    elif last:
        start, end = max(0, size - int(last)), size - 1
    else:
        return None
    return (start, end) if start <= end else None


def file_slice(path, start, end):
    remaining = end - start + 1
    with path.open("rb") as file:
        file.seek(start)
        while remaining > 0:
            chunk = file.read(min(remaining, 64 * 1024))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/{sha}/thumb")
def thumbnail(sha: Sha, request: Request, size: Literal["thumb", "medium"] = "thumb"):
    settings = request.app.state.settings
    with database(request) as db:
        record = asset(db, sha)
        path = asset_path(db, settings, sha)
    if record["width"] is None:
        raise invalid("此资产没有图片缩略图")
    target = settings.data_dir / "thumbs" / size / f"{sha}.webp"
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        part = staging(settings)
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source)
                edge = {"thumb": 480, "medium": 1600}[size]
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                image.save(part, "WEBP", quality=86)
            try:
                os.replace(part, target)
            except PermissionError:
                if not target.is_file():
                    raise
        finally:
            part.unlink(missing_ok=True)
    return FileResponse(target, media_type="image/webp", headers=PRIVATE)


class TagsInput(BaseModel):
    tags: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]]
    replace: bool = False


@router.put("/{sha}/tags")
def tags(sha: Sha, data: TagsInput, request: Request):
    with database(request, write=True) as db:
        asset(db, sha)
        if data.replace:
            db.execute("DELETE FROM asset_tags WHERE asset_sha = ?", (sha,))
        db.executemany("INSERT OR IGNORE INTO asset_tags VALUES (?, ?)", [(sha, tag) for tag in data.tags])
        return asset(db, sha)


@router.delete("/{sha}/tags/{tag}")
def remove_tag(sha: Sha, tag: str, request: Request):
    with database(request, write=True) as db:
        asset(db, sha)
        db.execute("DELETE FROM asset_tags WHERE asset_sha = ? AND tag = ?", (sha, tag))
        return asset(db, sha)


@router.get("/{sha}/html-preview")
def html_preview(sha: Sha, request: Request):
    settings = request.app.state.settings
    with database(request) as db:
        if asset(db, sha)["mime"] != "text/html":
            raise invalid("此资产不是 HTML")
        path = asset_path(db, settings, sha)
    return FileResponse(path, media_type="text/html; charset=utf-8", headers=PRIVATE | {
        "Content-Security-Policy": CSP + "; sandbox allow-scripts",
    })
