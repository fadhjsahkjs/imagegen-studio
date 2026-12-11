"""Per-output review, final selections and recorded derivations."""

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from PIL import Image, ImageOps, PngImagePlugin
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .assets import PRIVATE, Sha, asset_path, staging
from .auth import require_actor, require_user
from .common import conflict, database, encode, invalid, missing, new_id, now
from .hierarchy import Name
from .pixels import Rect, crop_png, crop_rect, png_image, validate_rect
from .runs import Actor, require_image, revision_detail, run_detail

router = APIRouter(dependencies=[Depends(require_actor)])
IMAGE_QUERY = """SELECT i.*, a.width, a.height, a.face_roi_json, r.revision_id, (s.final_image_id IS i.id) AS is_final,
    EXISTS(SELECT 1 FROM asset_tags t WHERE t.asset_sha = i.asset_sha
           AND t.tag IN ('锁定锚点', 'locked_anchor')) AS locked_anchor
    FROM images i JOIN assets a ON a.sha256 = i.asset_sha JOIN slots s ON s.id = i.slot_id
    LEFT JOIN runs r ON r.id = i.run_id"""


def image_detail(db, image_id):
    row = db.execute(IMAGE_QUERY + " WHERE i.id = ?", (image_id,)).fetchone()
    if row is None:
        raise missing("成图不存在")
    return serialize_image(row)


def serialize_image(row):
    item = dict(row)
    roi = item.pop("face_roi_json")
    return item | {"face_roi": json.loads(roi) if roi else None}


def slot_images(db, slot_id):
    items = [serialize_image(row) for row in db.execute(IMAGE_QUERY + " WHERE i.slot_id = ? ORDER BY i.created_at, i.rowid",
                                            (slot_id,))]
    for item in items:
        item["source_revision_ids"] = source_revisions(db, item)
    return items


def source_revisions(db, image):
    if image["revision_id"]:
        return [image["revision_id"]]
    if not image["operation_id"]:
        return []
    rows = db.execute("""
        WITH RECURSIVE parents(id) AS (
            SELECT ? UNION SELECT p.image_id FROM parents
            JOIN images i ON i.id = parents.id JOIN operation_inputs p ON p.operation_id = i.operation_id
            WHERE p.image_id IS NOT NULL
        ) SELECT DISTINCT r.revision_id FROM parents JOIN images i ON i.id = parents.id
          JOIN runs r ON r.id = i.run_id ORDER BY r.revision_id
    """, (image["id"],))
    return [row[0] for row in rows]


class ReviewInput(BaseModel):
    review_state: Literal["unreviewed", "shortlisted", "rejected"]
    clear_final: bool = False


class FinalInput(BaseModel):
    image_id: str | None
    note: str | None = None


def set_final(db, slot_id, image_id, note, *, import_batch_id=None):
    slot = db.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()
    if slot is None:
        raise missing("版位不存在")
    if image_id is not None:
        image = db.execute("SELECT review_state FROM images WHERE id = ? AND slot_id = ?", (image_id, slot_id)).fetchone()
        if image is None:
            raise invalid("定稿必须是此版位的成图")
        if image["review_state"] == "rejected":
            raise conflict("已淘汰的成图不能设为定稿")
    previous = slot["final_image_id"]
    if previous != image_id:
        db.execute("UPDATE slots SET final_image_id = ? WHERE id = ?", (image_id, slot_id))
        db.execute("""INSERT INTO slot_final_history
            (slot_id, previous_image_id, image_id, author, note, import_batch_id)
            VALUES (?, ?, ?, 'user', ?, ?)""", (slot_id, previous, image_id, note, import_batch_id))
    return {"slot_id": slot_id, "final_image_id": image_id, "previous_image_id": previous}


@router.patch("/images/{image_id}/review", dependencies=[Depends(require_user)])
def review(image_id: str, data: ReviewInput, request: Request):
    with database(request, write=True) as db:
        image = image_detail(db, image_id)
        if image["is_final"] and data.review_state == "rejected":
            if not data.clear_final:
                raise conflict("此图是当前定稿，请先确认清除定稿", {"final_image_id": image_id})
            set_final(db, image["slot_id"], None, "淘汰当前定稿")
        db.execute("UPDATE images SET review_state = ? WHERE id = ?", (data.review_state, image_id))
        return image_detail(db, image_id)


@router.put("/slots/{slot_id}/final", dependencies=[Depends(require_user)])
def final(slot_id: str, data: FinalInput, request: Request):
    with database(request, write=True) as db:
        return set_final(db, slot_id, data.image_id, data.note)


class OperationInput(BaseModel):
    asset_sha: Sha
    image_id: str | None = None
    role: Name = "来源"


class ImportInput(BaseModel):
    slot_id: str
    output_asset_sha: Sha
    kind: Name
    inputs: list[OperationInput]
    params: dict = Field(default_factory=dict)
    tool_name: str | None = None
    tool_version: str | None = None
    model_name: str | None = None
    scale_factor: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    note: str | None = None
    set_as_final: bool = False


@router.post("/operations/import", status_code=201)
def import_operation(data: ImportInput, request: Request, actor: Actor):
    if data.set_as_final and actor != "user":
        raise HTTPException(403, "设为版位定稿需要用户令牌")
    settings = request.app.state.settings
    with database(request, write=True) as db:
        slot = db.execute("SELECT final_image_id FROM slots WHERE id = ?", (data.slot_id,)).fetchone()
        if slot is None:
            raise missing("版位不存在")
        require_image(db, settings, data.output_asset_sha)
        for item in data.inputs:
            input_asset = db.execute("SELECT rel_path FROM assets WHERE sha256 = ?", (item.asset_sha,)).fetchone()
            if input_asset is None or not (settings.data_dir / input_asset["rel_path"]).is_file():
                raise invalid("来源资产尚未入库", {"asset_sha": item.asset_sha})
            if item.image_id is not None and not db.execute("SELECT 1 FROM images WHERE id = ? AND asset_sha = ?",
                                                            (item.image_id, item.asset_sha)).fetchone():
                raise invalid("来源成图不存在或与资产不符", {"image_id": item.image_id})
        operation_id, image_id = new_id(), new_id()
        try:
            params = encode(data.params)
        except ValueError as error:
            raise invalid("操作参数含无效的 JSON 值") from error
        db.execute("""INSERT INTO operations (id, slot_id, kind, params_json, tool_name, tool_version,
            model_name, scale_factor, status, author, note, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'succeeded', ?, ?, ?)""",
            (operation_id, data.slot_id, data.kind, params, data.tool_name, data.tool_version,
             data.model_name, data.scale_factor, actor, data.note, now()))
        db.executemany("INSERT INTO operation_inputs VALUES (?, ?, ?, ?, ?)", [
            (operation_id, index, item.asset_sha, item.image_id, item.role)
            for index, item in enumerate(data.inputs)
        ])
        db.execute("""INSERT INTO images (id, slot_id, asset_sha, operation_id, origin) VALUES (?, ?, ?, ?, 'derived')""",
                   (image_id, data.slot_id, data.output_asset_sha, operation_id))
        final_id = slot["final_image_id"]
        if data.set_as_final:
            final_id = set_final(db, data.slot_id, image_id, data.note)["final_image_id"]
        return {"operation_id": operation_id, "image_id": image_id, "image": image_detail(db, image_id),
                "final_image_id": final_id}


def image_lineage(db, image_id, ancestors=frozenset()):
    image = image_detail(db, image_id)
    if image_id in ancestors:
        return {"image": image, "source_recorded": False}
    if image["operation_id"]:
        operation_id = image["operation_id"]
        operation = dict(db.execute("SELECT * FROM operations WHERE id = ?", (operation_id,)).fetchone())
        operation["params"] = json.loads(operation.pop("params_json"))
        inputs = []
        for row in db.execute("SELECT * FROM operation_inputs WHERE operation_id = ? ORDER BY ordinal", (operation_id,)):
            parent = image_lineage(db, row["image_id"], ancestors | {image_id}) if row["image_id"] else None
            inputs.append(dict(row) | {"lineage": parent})
        return {"image": image, "source_recorded": True, "operation": operation, "inputs": inputs}
    if image["run_id"]:
        run = run_detail(db, image["run_id"])
        return {"image": image, "source_recorded": True, "run": run,
                "revision": revision_detail(db, run["revision_id"])}
    return {"image": image, "source_recorded": False}


@router.get("/images/{image_id}")
def show(image_id: str, request: Request):
    with database(request) as db:
        return image_detail(db, image_id)


@router.get("/images/{image_id}/lineage")
def lineage(image_id: str, request: Request):
    with database(request) as db:
        return image_lineage(db, image_id)


@router.get("/images/{image_id}/crop")
def crop_image(image_id: str, request: Request, rect: Annotated[Rect, Depends(crop_rect)]):
    settings = request.app.state.settings
    with database(request) as db:
        image = image_detail(db, image_id)
        validate_rect(rect, image["width"], image["height"])
        path = asset_path(db, settings, image["asset_sha"])
    return crop_png(path, rect)


def export_provenance(db, image):
    """Serialize each ancestor once, retaining ordered edges even after joins."""
    nodes = {}
    pending = [image]
    while pending:
        item = pending.pop()
        if item["id"] in nodes:
            continue
        node = {key: item[key] for key in ("id", "asset_sha", "revision_id", "run_id", "operation_id")}
        nodes[item["id"]] = node
        if item["operation_id"]:
            node["inputs"] = [dict(row) for row in db.execute("""
                SELECT asset_sha, image_id, role, ordinal FROM operation_inputs
                WHERE operation_id = ? ORDER BY ordinal
            """, (item["operation_id"],))]
            pending.extend(image_detail(db, row["image_id"]) for row in reversed(node["inputs"]) if row["image_id"])
    return {"root_image_id": image["id"], "images": nodes}


@router.get("/images/{image_id}/export.png")
def export_png(image_id: str, request: Request, primary_revision_id: str | None = None):
    settings = request.app.state.settings
    with database(request) as db:
        image = image_detail(db, image_id)
        path = asset_path(db, settings, image["asset_sha"])
        sources = source_revisions(db, image)
        if primary_revision_id is not None and primary_revision_id not in sources:
            raise invalid("主修订必须属于成图的来源修订", {"source_revision_ids": sources})
        primary = primary_revision_id if primary_revision_id is not None else next(iter(sources), None)
        prompt = db.execute("SELECT prompt FROM revisions WHERE id = ?", (primary,)).fetchone()[0] if primary else ""
        provenance = export_provenance(db, image)
    metadata = PngImagePlugin.PngInfo()
    for key, value in {
        "image_id": image_id, "revision_id": primary or "", "prompt": prompt,
        "source_revisions": encode(sources), "lineage": encode(provenance),
    }.items():
        metadata.add_itxt(f"imagegen_studio_{key}", value)
    target = staging(settings)
    try:
        with Image.open(path) as source:
            pixels = png_image(ImageOps.exif_transpose(source))
            pixels.save(target, "PNG", pnginfo=metadata)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return FileResponse(target, media_type="image/png", filename=f"{image_id}.png", headers=PRIVATE,
                        background=BackgroundTask(target.unlink, missing_ok=True))
