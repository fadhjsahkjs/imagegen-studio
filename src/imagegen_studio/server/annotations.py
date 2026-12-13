"""Persist W3C image annotations and user decisions."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import field_validator

from .auth import Contributor, require_actor, require_user
from .common import database, encode, invalid, missing, new_id, now
from .images import image_detail
from .pixels import Point, Rect
from .runs import Actor

router = APIRouter(dependencies=[Depends(require_actor)])
QUERY = """WITH numbered AS (
    SELECT a.*, i.slot_id, a.rowid AS position,
        row_number() OVER (PARTITION BY a.image_id ORDER BY a.rowid) AS number
    FROM annotations a JOIN images i ON i.id = a.image_id
) SELECT * FROM numbered"""


class AnnotationInput(Contributor):
    image_id: str
    kind: Literal["whole", "rect", "point"]
    text: str
    note_source: Literal["suggestion", "user_feedback", "user_decision"] = "suggestion"
    rect: Rect | None = None
    point: Point | None = None
    reply_to: str | None = None

    @field_validator("text")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("批注文字不能为空")
        return value


def serialize(row):
    annotation = dict(row)
    annotation.pop("position")
    w3c = json.loads(annotation.pop("w3c_json"))
    body = w3c.get("body", {})
    result = annotation | {"w3c": w3c, "text": body.get("value", ""), "rect": None, "point": None}
    target = w3c.get("target")
    if annotation["kind"] != "whole" and isinstance(target, dict):
        xywh = target.get("selector", {}).get("value", "").removeprefix("xywh=pixel:").removeprefix("xywh=")
        try:
            x, y, w, h = map(int, xywh.split(","))
        except ValueError:
            return result
        if annotation["kind"] == "rect":
            result["rect"] = {"x": x, "y": y, "w": w, "h": h}
        else:
            result["point"] = {"x": x, "y": y}
    return result


def annotation_detail(db, annotation_id):
    row = db.execute(QUERY + " WHERE id = ?", (annotation_id,)).fetchone()
    if row is None:
        raise missing("批注不存在")
    return serialize(row)


def list_annotations(db, slot_id=None, image_id=None, unresolved_only=False):
    return [serialize(row) for row in db.execute(QUERY + """
        WHERE (? IS NULL OR slot_id = ?) AND (? IS NULL OR image_id = ?)
          AND (NOT ? OR resolved_at IS NULL)
        ORDER BY created_at, position
    """, (slot_id, slot_id, image_id, image_id, unresolved_only))]


def target_for(data, image):
    if (data.rect is not None) != (data.kind == "rect") or (data.point is not None) != (data.kind == "point"):
        raise invalid("请提供与批注类型匹配的坐标")
    if data.kind == "whole":
        return data.image_id
    region = data.rect or data.point
    width, height = (region.w, region.h) if data.rect else (1, 1)
    if not image["width"] or region.x + width > image["width"] or region.y + height > image["height"]:
        raise invalid("批注坐标超出原图范围")
    return {"source": data.image_id, "selector": {"type": "FragmentSelector",
            "conformsTo": "http://www.w3.org/TR/media-frags/",
            "value": f"xywh=pixel:{region.x},{region.y},{width},{height}"}}


@router.post("/annotations", status_code=201)
def add(data: AnnotationInput, request: Request, actor: Actor):
    with database(request, write=True) as db:
        image = image_detail(db, data.image_id)
        if data.reply_to is not None and not db.execute("SELECT 1 FROM annotations WHERE id = ? AND image_id = ?",
                                                       (data.reply_to, data.image_id)).fetchone():
            raise invalid("只能回复同一张成图的批注")
        annotation_id = new_id()
        w3c = {"@context": "http://www.w3.org/ns/anno.jsonld", "id": annotation_id, "type": "Annotation",
               "body": {"type": "TextualBody", "value": data.text}, "target": target_for(data, image)}
        author, model = data.credit(actor)
        db.execute("""INSERT INTO annotations (id, image_id, author, actor_kind, kind, w3c_json, reply_to,
                      agent_model, note_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (annotation_id, data.image_id, author, actor, data.kind, encode(w3c), data.reply_to, model,
                    "user_decision" if actor == "user" else data.note_source))
        return annotation_detail(db, annotation_id)


@router.get("/annotations")
def list_items(request: Request, slot_id: str | None = None, image_id: str | None = None,
               unresolved_only: bool = False):
    with database(request) as db:
        return {"items": list_annotations(db, slot_id, image_id, unresolved_only)}


def agent_annotation(db, annotation_id):
    annotation = annotation_detail(db, annotation_id)
    if annotation["actor_kind"] != "agent":
        raise invalid("只能处理 agent 的建议")
    return annotation


@router.post("/annotations/{annotation_id}/adopt", dependencies=[Depends(require_user)])
def adopt(annotation_id: str, request: Request):
    with database(request, write=True) as db:
        original = agent_annotation(db, annotation_id)
        prior = db.execute("SELECT id FROM annotations WHERE adopted_from = ?", (annotation_id,)).fetchone()
        db.execute("UPDATE annotations SET disposition = 'adopted' WHERE id = ?", (annotation_id,))
        if prior:
            return annotation_detail(db, prior["id"])
        decision_id = new_id()
        w3c = original["w3c"] | {"id": decision_id}
        db.execute("""INSERT INTO annotations (id, image_id, author, actor_kind, kind, w3c_json, adopted_from)
                      VALUES (?, ?, 'user', 'user', ?, ?, ?)""",
                   (decision_id, original["image_id"], original["kind"], encode(w3c), annotation_id))
        return annotation_detail(db, decision_id)


@router.post("/annotations/{annotation_id}/ignore", dependencies=[Depends(require_user)])
def ignore(annotation_id: str, request: Request):
    with database(request, write=True) as db:
        agent_annotation(db, annotation_id)
        db.execute("UPDATE annotations SET disposition = 'ignored' WHERE id = ?", (annotation_id,))
        return annotation_detail(db, annotation_id)


def resolve_to(annotation_id, request, value):
    with database(request, write=True) as db:
        prior = annotation_detail(db, annotation_id)
        if bool(prior["resolved_at"]) != bool(value):
            db.execute("UPDATE annotations SET resolved_at = ? WHERE id = ?", (value, annotation_id))
        return annotation_detail(db, annotation_id)


@router.post("/annotations/{annotation_id}/resolve", dependencies=[Depends(require_user)])
def resolve(annotation_id: str, request: Request):
    return resolve_to(annotation_id, request, now())


@router.post("/annotations/{annotation_id}/reopen", dependencies=[Depends(require_user)])
def reopen(annotation_id: str, request: Request):
    return resolve_to(annotation_id, request, None)
