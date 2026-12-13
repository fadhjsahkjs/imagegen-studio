"""Review sets and the workbench inbox."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .assets import Sha, asset, asset_path
from .auth import Contributor, require_actor
from .common import database, invalid, missing, new_id, now
from .runs import Actor

router = APIRouter(dependencies=[Depends(require_actor)])


class ReviewItem(BaseModel):
    image_id: str | None = None
    html_asset_sha: Sha | None = None
    ordinal: int | None = Field(default=None, ge=0, le=2**63 - 1)


class ReviewInput(Contributor):
    slot_id: str | None = None
    question: str | None = None
    items: list[ReviewItem] = Field(min_length=1)


def review_detail(db, review_id):
    row = db.execute("SELECT * FROM review_sets WHERE id = ?", (review_id,)).fetchone()
    if row is None:
        raise missing("图组不存在")
    return dict(row) | {"items": [dict(item) for item in db.execute("""
        SELECT ri.ordinal, ri.image_id, i.slot_id, ri.html_asset_sha, COALESCE(i.asset_sha, ri.html_asset_sha) AS asset_sha
        FROM review_set_items ri LEFT JOIN images i ON i.id = ri.image_id
        WHERE ri.review_set_id = ? ORDER BY ri.ordinal
    """, (review_id,))]}


@router.post("/review-sets", status_code=201)
def add_review(data: ReviewInput, request: Request, actor: Actor):
    settings = request.app.state.settings
    review_id = new_id()
    with database(request, write=True) as db:
        if data.slot_id is not None and db.execute(
            "SELECT 1 FROM slots WHERE id = ?", (data.slot_id,)
        ).fetchone() is None:
            raise missing("版位不存在")
        db.execute("INSERT INTO review_sets (id, slot_id, question, author, agent_model) VALUES (?, ?, ?, ?, ?)",
                   (review_id, data.slot_id, data.question, *data.credit(actor)))
        ordinals = set()
        for index, item in enumerate(data.items):
            ordinal = item.ordinal if item.ordinal is not None else index
            if ordinal in ordinals or (item.image_id is None) == (item.html_asset_sha is None):
                raise invalid("每个图组序号只能关联一张候选图或一个 HTML")
            ordinals.add(ordinal)
            if item.image_id is not None:
                if db.execute("SELECT 1 FROM images WHERE id = ?", (item.image_id,)).fetchone() is None:
                    raise invalid("候选图不存在", {"image_id": item.image_id})
            elif asset(db, item.html_asset_sha)["mime"] != "text/html":
                raise invalid("预览资产必须是 HTML")
            else:
                asset_path(db, settings, item.html_asset_sha)
            db.execute("INSERT INTO review_set_items VALUES (?, ?, ?, ?)",
                       (review_id, ordinal, item.image_id, item.html_asset_sha))
        return review_detail(db, review_id)


@router.get("/review-sets")
def list_reviews(request: Request):
    with database(request) as db:
        return {"items": [
            review_detail(db, row[0]) for row in db.execute("SELECT id FROM review_sets ORDER BY created_at DESC, rowid DESC")
        ]}


@router.get("/review-sets/{review_id}")
def show_review(review_id: str, request: Request):
    with database(request) as db:
        return review_detail(db, review_id)


INBOX = """
    WITH feed AS (
        SELECT 'review_set' AS item_kind, id AS item_id, slot_id, created_at, 1 AS needs_action,
            question, NULL AS status, NULL AS model_key, NULL AS slot_name,
            (SELECT i.asset_sha FROM review_set_items ri JOIN images i
             ON i.id = ri.image_id WHERE ri.review_set_id = review_sets.id
             ORDER BY ri.ordinal LIMIT 1) AS cover_sha,
            EXISTS (SELECT 1 FROM review_set_items WHERE review_set_id = review_sets.id AND html_asset_sha IS NOT NULL)
            AS has_html,
            (SELECT name FROM slots WHERE id = review_sets.slot_id) AS review_slot_name,
            (SELECT json_group_array(asset_sha) FROM (
                SELECT i.asset_sha FROM review_set_items ri JOIN images i ON i.id = ri.image_id
                WHERE ri.review_set_id = review_sets.id ORDER BY ri.ordinal LIMIT 3
            )) AS cover_shas,
            (SELECT min(ordinal) FROM review_set_items WHERE review_set_id = review_sets.id AND html_asset_sha IS NOT NULL)
                AS html_ordinal,
            NULL AS expected_count, NULL AS stop_reason, NULL AS elapsed_ms,
            author, agent_model, NULL AS assigned_to, NULL AS run_id
        FROM review_sets
        UNION ALL
        SELECT 'run', r.id, s.id, COALESCE(r.finished_at, r.sent_at, r.submitted_at, r.created_at),
            r.status IN ('pending_approval', 'unknown'), NULL, r.status, r.model_key, s.name,
            (SELECT asset_sha FROM images WHERE run_id = r.id ORDER BY ordinal LIMIT 1), 0,
            NULL, NULL, NULL, r.expected_count, r.stop_reason,
            (SELECT elapsed_ms FROM attempts WHERE run_id = r.id ORDER BY ordinal DESC LIMIT 1),
            r.submitted_by, r.agent_model, NULL, r.id
        FROM runs r JOIN revisions v ON v.id = r.revision_id JOIN branches b ON b.id = v.branch_id
            JOIN slots s ON s.id = b.slot_id
        WHERE r.status IN ('succeeded', 'failed', 'cancelled', 'pending_approval', 'unknown', 'queued', 'sent')
        UNION ALL
        SELECT 'request', q.id, q.slot_id, COALESCE(q.finished_at, q.created_at), q.status = 'open',
            q.question, q.status, NULL, s.name, NULL, 0, NULL, NULL, NULL, NULL, NULL, NULL,
            q.submitted_by, q.agent_model, q.assigned_to, q.run_id
        FROM request_progress q JOIN slots s ON s.id = q.slot_id
    )
    SELECT feed.*, reads.item_id IS NOT NULL AS is_read FROM feed LEFT JOIN inbox_reads reads
        ON reads.item_kind = feed.item_kind AND reads.item_id = feed.item_id
"""


@router.get("/inbox")
def inbox(request: Request, filter: Literal["all", "actionable"] = "all"):
    with database(request) as db:
        rows = db.execute(INBOX + """
            WHERE (? = 'all' OR feed.needs_action = 1)
            ORDER BY feed.created_at DESC, feed.item_id DESC
        """, (filter,))
        items = [dict(row) | {key: bool(row[key]) for key in ("needs_action", "is_read", "has_html")} for row in rows]
        for item in items:
            if item["cover_shas"] is not None:
                item["cover_shas"] = json.loads(item["cover_shas"])
        running = db.execute("SELECT count(*) FROM runs WHERE status IN ('queued', 'sent')").fetchone()[0]
        actionable = sum(item["needs_action"] for item in items)
        return {"items": items, "has_active_runs": bool(running), "active_count": running,
                "actionable_count": actionable, "server_time": now()}


@router.post("/inbox/{item_kind}/{item_id}/read")
def mark_read(item_kind: Literal["review_set", "run", "request"], item_id: str, request: Request):
    tables = {"review_set": "review_sets", "run": "runs", "request": "requests"}
    with database(request, write=True) as db:
        if db.execute(f"SELECT 1 FROM {tables[item_kind]} WHERE id = ?", (item_id,)).fetchone() is None:
            raise missing("收件箱条目不存在")
        db.execute("INSERT OR IGNORE INTO inbox_reads (item_kind, item_id) VALUES (?, ?)", (item_kind, item_id))
        return {"item_kind": item_kind, "item_id": item_id, "is_read": True}
