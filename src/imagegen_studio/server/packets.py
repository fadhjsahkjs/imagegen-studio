"""Assemble a review packet, applying blind-review rules before serialization."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from .annotations import list_annotations
from .assets import asset
from .auth import require_actor
from .common import database, invalid, missing
from .hierarchy import PATH_QUERY, slot_path
from .images import image_detail, slot_images, source_revisions
from .pixels import Rect, validate_rect
from .requests import request_detail
from .runs import revision_detail, run_row

router = APIRouter(dependencies=[Depends(require_actor)])
CHECKLIST = ["整体", "脸", "手", "服装", "画风", "进入版面"]


def locked_anchors(db):
    rows = db.execute("""SELECT DISTINCT t.asset_sha FROM asset_tags t JOIN assets a ON a.sha256 = t.asset_sha
        WHERE t.tag IN ('锁定锚点', 'locked_anchor') AND a.width IS NOT NULL ORDER BY t.asset_sha""").fetchall()
    return [asset(db, row[0]) for row in rows]


@router.get("/anchors")
def anchors(request: Request):
    with database(request) as db:
        return {"items": locked_anchors(db)}


def blind_annotations(db, slot_id, annotations):
    excluded = {item["id"] for item in annotations if item["actor_kind"] == "user"
                or item.get("note_source") in {"user_feedback", "user_decision"}}
    # Adopted copies reproduce the original agent text. Only original user-authored
    # wording is private text, while links into either kind of decision are private.
    private_text = [item["text"] for item in annotations if item["id"] in excluded and not item["adopted_from"]]
    private_text += [row[0] for row in db.execute("""
        SELECT reject_reason FROM runs r JOIN revisions v ON v.id = r.revision_id
        JOIN branches b ON b.id = v.branch_id WHERE b.slot_id = ? AND reject_reason IS NOT NULL
        UNION ALL SELECT note FROM images WHERE slot_id = ? AND review_state = 'rejected' AND note IS NOT NULL
    """, (slot_id, slot_id))]
    phrases = {" ".join(value.casefold().split()) for value in private_text if value.strip()}
    # Agents also transcribe decisions made in chat. Keep ordinary independent suggestions.
    phrases.update(("否决理由", "淘汰原因", "拒绝原因", "用户反馈", "用户否决", "用户决定", "用户意见", "用户已确认"))
    excluded.update(item["id"] for item in annotations
                    if any(phrase in " ".join(item["text"].casefold().split()) for phrase in phrases))
    return [item for item in annotations if item["id"] not in excluded and not item["reply_to"]
            and not item["adopted_from"]]


def packet_annotations(db, slot_id, images, blind):
    image_ids = {image["id"] for image in images}
    annotations = list_annotations(db, slot_id)
    if not blind:
        return [item for item in annotations if item["image_id"] in image_ids]
    visible = []
    numbers = {}
    for item in blind_annotations(db, slot_id, annotations):
        image_id = item["image_id"]
        if image_id in image_ids:
            numbers[image_id] = numbers.get(image_id, 0) + 1
            visible.append({key: item[key] for key in (
                "id", "image_id", "actor_kind", "author", "agent_model", "kind", "text", "w3c", "rect", "point",
            )} | {"number": numbers[image_id]})
    return visible


def explicit_regions(regions, targets):
    result = {key: [] for key in targets}
    for value in regions:
        try:
            image_id, rest = value.split(":", 1)
            label, coords = rest.rsplit(":", 1)
            x, y, w, h = map(int, coords.split(","))
            rect = Rect(x=x, y=y, w=w, h=h)
        except ValueError as error:
            raise invalid("显式选区格式为 IMAGE_ID:LABEL:x,y,w,h") from error
        if image_id not in targets or not label.strip():
            raise invalid("显式选区须指定本包中的成图和区域名称")
        target = targets[image_id]
        validate_rect(rect, target["width"], target["height"])
        result[image_id].append((label.strip(), rect.model_dump()))
    return result


def packet_media(db, targets, revisions, annotations, regions):
    explicit = explicit_regions(regions, {image["image_id"]: image for image in targets})
    locked = [{key: anchor[key] for key in ("sha256", "ext", "width", "height", "face_roi")}
              for anchor in locked_anchors(db)]
    crops, anchors, refs = [], [], []
    for index, target in enumerate(targets, 1):
        image_id, sha = target["image_id"], target["asset_sha"]
        notes = [item for item in annotations if item["image_id"] == image_id and item["rect"]]
        selected = explicit[image_id].copy()
        if target["face_roi"]:
            selected.append(("脸部框", target["face_roi"]))
        selected.extend((f"批注选区 {item['number']}", item["rect"]) for item in notes)
        target["coordinate_grid"] = not selected
        target["path"] = f"overview/image-{index:02d}" + ("-grid.png" if not selected else ".webp")
        seen = set()
        for label, rect in selected:
            key = tuple(rect[k] for k in ("x", "y", "w", "h"))
            if key in seen:
                continue
            seen.add(key)
            crops.append({"image_id": image_id, "asset_sha": sha, "label": label, "source_rect": rect,
                          "path": f"crops/image-{index:02d}-{len(seen):02d}.png"})
        explicit_face = next((rect for label, rect in explicit[image_id]
                              if "脸" in label or "face" in label.casefold()), None)
        face = target["face_roi"] or explicit_face
        for n, anchor in enumerate(locked, 1):
            anchor_face = anchor["face_roi"]
            scale = face["w"] / anchor_face["w"] if face and anchor_face else None
            path = f"anchors/image-{index:02d}-anchor-{n:02d}" + (".png" if scale is not None else anchor["ext"])
            anchors.append(anchor | {"image_id": image_id, "target_face_roi": face, "scale_factor": scale,
                                     "scale_matched": scale is not None, "path": path,
                                     "message": None if scale is not None else "未匹配尺度"})
    if not targets:
        anchors = [anchor | {"image_id": None, "target_face_roi": None, "scale_factor": None,
                             "scale_matched": False, "message": "未匹配尺度",
                             "path": f"anchors/anchor-{index:02d}{anchor['ext']}"}
                   for index, anchor in enumerate(locked, 1)]
    for index, revision in enumerate(revisions, 1):
        for ref in revision["refs"]:
            refs.append(ref | {"revision_id": revision["id"],
                               "path": f"refs/revision-{index:02d}-ref-{ref['ordinal'] + 1:02d}.webp"})
    return {"crops": crops, "anchors": anchors, "refs": refs}


@router.get("/packets/manifest")
def manifest(request: Request, request_id: str | None = None, run_id: str | None = None,
             blind: bool = False, region: Annotated[list[str] | None, Query()] = None):
    if (request_id is None) == (run_id is None):
        raise invalid("请选择 request_id 或 run_id 中的一项")
    with database(request) as db:
        question, revision_ids = None, []
        if request_id is not None:
            task = request_detail(db, request_id)
            slot_id, question = task["slot_id"], task["question"]
            blind = blind or task["blind"]
            if task["revision_id"]:
                revision_ids.append(task["revision_id"])
            if task["selected_image_ids"]:
                images = [image_detail(db, image_id) for image_id in task["selected_image_ids"]]
            else:
                images = [image for image in slot_images(db, slot_id)
                          if not revision_ids or task["revision_id"] in image["source_revision_ids"]]
        else:
            run = run_row(db, run_id)
            slot_id = run["slot_id"]
            revision_ids.append(run["revision_id"])
            images = [image for image in slot_images(db, slot_id) if image["run_id"] == run_id]
        row = db.execute(PATH_QUERY + " WHERE s.id = ?", (slot_id,)).fetchone()
        if row is None:
            raise missing("版位不存在")

        targets = []
        for image in images:
            sources = image["source_revision_ids"] if "source_revision_ids" in image else source_revisions(db, image)
            revision_ids.extend(sources)
            target = {key: image[key] for key in ("asset_sha", "width", "height", "ordinal", "face_roi")}
            target |= {"image_id": image["id"], "revision_ids": sources}
            if not blind:
                target |= {"review_state": image["review_state"], "is_final": bool(image["is_final"])}
                if image["note"]:
                    target["note"] = image["note"]
            targets.append(target)
        revisions = [{key: revision[key] for key in ("id", "seq", "intent", "change_note", "prompt", "refs")}
                     for revision in (revision_detail(db, key) for key in dict.fromkeys(revision_ids))]
        annotations = packet_annotations(db, slot_id, images, blind)
        result = {"blind": blind, "question": question, "slot": slot_path(row), "images": targets,
                  "revision": revisions[0] if revisions else None, "revisions": revisions,
                  "annotations": annotations, "checklist": CHECKLIST}
        if not blind:
            result["rejections"] = [dict(item) for item in db.execute("""
                SELECT r.id AS run_id, r.revision_id, r.reject_reason FROM runs r
                JOIN revisions v ON v.id = r.revision_id JOIN branches b ON b.id = v.branch_id
                WHERE b.slot_id = ? AND r.reject_reason IS NOT NULL ORDER BY r.created_at, r.rowid
            """, (slot_id,)) if item["revision_id"] in revision_ids]
        return result | packet_media(db, targets, revisions, annotations, region or [])
