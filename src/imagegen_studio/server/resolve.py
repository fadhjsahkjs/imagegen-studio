"""Resolve a copied workbench identifier without changing its state."""

import re

from fastapi import APIRouter, Depends, Request

from .auth import require_actor
from .common import conflict, database, invalid, missing

router = APIRouter(dependencies=[Depends(require_actor)])


@router.get("/resolve")
def resolve(q: str, request: Request):
    code = q.strip().lstrip("#").strip().lower()
    if "-" in code and not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){0,3}(?:-[0-9a-f]{0,12})?", code):
        raise invalid("请输入至少 6 位十六进制短 ID 或 UUID")
    code = code.replace("-", "")
    if not re.fullmatch(r"[0-9a-f]{6,64}", code):
        raise invalid("请输入至少 6 位十六进制短 ID 或 UUID")

    with database(request) as db:
        rows = db.execute("""
            SELECT 'image' AS kind, id, slot_id FROM images WHERE id GLOB :prefix
            UNION ALL
            SELECT 'run', r.id, b.slot_id FROM runs r JOIN revisions v ON v.id = r.revision_id
                JOIN branches b ON b.id = v.branch_id WHERE r.id GLOB :prefix
            UNION ALL
            SELECT 'review_set', id, slot_id FROM review_sets WHERE id GLOB :prefix
            UNION ALL
            SELECT 'slot', id, id FROM slots WHERE id GLOB :prefix
            UNION ALL
            SELECT 'asset', sha256 AS id, NULL FROM assets WHERE sha256 GLOB :prefix
            ORDER BY kind, id
        """, {"prefix": code + "*"}).fetchall()

    exact = [row for row in rows if row["id"] == code]
    matches = []
    for row in exact or rows:
        kind, id_, slot_id = row
        url = {
            "image": f"/slots/{slot_id}?image={id_}", "run": f"/runs/{id_}",
            "review_set": f"/review-sets/{id_}", "slot": f"/slots/{id_}", "asset": f"/assets/{id_}",
        }[kind]
        matches.append({"kind": kind, "id": id_, "url": url, **({"slot_id": slot_id} if slot_id else {})})
    if not matches:
        raise missing("找不到与此 ID 匹配的记录")
    if len(matches) > 1:
        raise conflict("此短 ID 对应多条记录，请选择候选或输入更多字符", {"candidates": matches})
    return matches[0]
