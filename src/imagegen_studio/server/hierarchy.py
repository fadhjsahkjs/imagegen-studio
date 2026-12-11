"""Project tree, slot creation and recent work."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, StringConstraints, field_validator

from .auth import require_actor, require_user
from .common import conflict, database, invalid, missing, new_id

router = APIRouter(dependencies=[Depends(require_actor)])
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
UNRESOLVED_COUNT = """(SELECT count(*) FROM annotations a JOIN images i ON i.id = a.image_id
    WHERE i.slot_id = s.id AND a.resolved_at IS NULL)"""
Kind = Literal["project", "subject", "direction", "slot", "branch"]
LEVELS = ("project", "subject", "direction", "slot", "branch")
TABLES = {"project": "projects", "subject": "subjects", "direction": "directions",
          "slot": "slots", "branch": "branches"}

PATH_QUERY = """
    SELECT s.*, d.id AS direction_id, d.name AS direction_name,
           u.id AS subject_id, u.name AS subject_name, p.id AS project_id, p.name AS project_name
    FROM slots s JOIN directions d ON d.id = s.direction_id
    JOIN subjects u ON u.id = d.subject_id JOIN projects p ON p.id = u.project_id
"""
VISIBLE = "s.archived_at IS NULL AND d.archived_at IS NULL AND u.archived_at IS NULL AND p.archived_at IS NULL"


class NodeInput(BaseModel):
    kind: Kind
    name: Name
    parent_id: str | None = None
    approval_required: bool | None = None
    batch_approval_threshold: int | None = Field(default=None, ge=0, le=2**63 - 1)


class EnsureInput(BaseModel):
    name: Name
    project: Name
    subject: str | None = None
    direction: str | None = None

    @field_validator("subject", "direction")
    @classmethod
    def optional_name(cls, value):
        return (value.strip() or None) if value is not None else None


def active_rows(db, kind, parent_id):
    table = TABLES[kind]
    index = LEVELS.index(kind)
    sql = f"SELECT * FROM {table} WHERE archived_at IS NULL"
    if index:
        sql += f" AND {LEVELS[index - 1]}_id = ?"
    args = (parent_id,) if index else ()
    return db.execute(sql + " ORDER BY created_at, rowid", args).fetchall()


def create_node(db, kind, name, parent_id=None, approval=None, threshold=None, *, with_main=True):
    index = LEVELS.index(kind)
    values = {"id": new_id(), "name": name}
    if index:
        parent = LEVELS[index - 1]
        if not parent_id or not db.execute(
            f"SELECT 1 FROM {TABLES[parent]} WHERE id = ? AND archived_at IS NULL", (parent_id,)
        ).fetchone():
            raise missing("找不到上一级节点")
        values[f"{parent}_id"] = parent_id
    elif parent_id is not None:
        raise invalid("大项目没有上一级节点")
    matches = [row for row in active_rows(db, kind, parent_id) if row["name"] == name]
    if matches:
        raise conflict("同一级已有同名节点", {"candidates": candidates(matches)})
    if approval is not None or threshold is not None:
        if kind not in {"subject", "slot"} or (kind == "subject" and threshold == 0):
            raise invalid("审批设置仅适用于小项目或版位")
        if approval is not None:
            values["approval_required"] = int(approval)
        if threshold is not None:
            values["batch_approval_threshold"] = threshold
    table = TABLES[kind]
    db.execute(
        f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )
    row = dict(db.execute(f"SELECT * FROM {table} WHERE id = ?", (values["id"],)).fetchone())
    if kind == "slot" and with_main:
        row["branch_id"] = create_node(db, "branch", "main", row["id"])["id"]
    return row


def candidates(rows):
    return [{"id": row["id"], "name": row["name"]} for row in rows]


def resolve(db, kind, name, parent_id=None):
    rows = active_rows(db, kind, parent_id)
    if name:
        for row in rows:
            if row["id"] == name:
                return row
        matches = [row for row in rows if row["name"] == name]
        if len(matches) > 1:
            raise conflict("同名节点有多个，请指定 ID", {"candidates": candidates(matches)})
        return matches[0] if matches else create_node(db, kind, name, parent_id)
    usable = [row for row in rows if kind != "direction" or row["status"] != "rejected"]
    if len(usable) > 1:
        raise conflict("存在多个可用节点，请指定名称或 ID", {"candidates": candidates(usable), "kind": kind})
    if usable:
        return usable[0]
    default = "默认小项目" if kind == "subject" else "默认方向"
    while any(row["name"] == default for row in rows):
        default += "（新）"
    return create_node(db, kind, default, parent_id)


def slot_path(row):
    return {
        kind: {"id": row[f"{kind}_id"], "name": row[f"{kind}_name"]}
        for kind in LEVELS[:3]
    } | {"slot": {"id": row["id"], "name": row["name"]}}


def main_branch(db, slot_id, *, fallback=False):
    row = db.execute("""
        SELECT id FROM branches WHERE slot_id = ? AND name = 'main' AND archived_at IS NULL
        ORDER BY created_at, rowid LIMIT 1
    """, (slot_id,)).fetchone()
    if row is None and fallback:
        row = db.execute("""
            SELECT b.id FROM branches b JOIN slots s ON s.id = b.slot_id
            LEFT JOIN images i ON s.final_image_id = i.id
            LEFT JOIN runs r ON r.id = i.run_id
            LEFT JOIN revisions v ON v.id = r.revision_id
            LEFT JOIN revisions head ON b.head_revision_id = head.id
            WHERE b.slot_id = ? AND b.archived_at IS NULL
            ORDER BY (b.id IS COALESCE(i.import_branch_id, v.branch_id)) DESC,
                head.created_at DESC, b.rowid LIMIT 1
        """, (slot_id,)).fetchone()
    return row[0] if row else None


@router.post("/nodes", status_code=201)
def create(data: NodeInput, request: Request):
    with database(request, write=True) as db:
        return create_node(db, data.kind, data.name, data.parent_id, data.approval_required, data.batch_approval_threshold)


@router.post("/slots/ensure")
def ensure(data: EnsureInput, request: Request):
    with database(request, write=True) as db:
        project = resolve(db, "project", data.project)
        subject = resolve(db, "subject", data.subject, project["id"])
        direction = resolve(db, "direction", data.direction, subject["id"])
        slot = resolve(db, "slot", data.name, direction["id"])
        branch_id = main_branch(db, slot["id"])
        if branch_id is None:
            branch_id = create_node(db, "branch", "main", slot["id"])["id"]
        row = db.execute(PATH_QUERY + " WHERE s.id = ?", (slot["id"],)).fetchone()
        return {"slot_id": slot["id"], "branch_id": branch_id, "project_id": project["id"],
                "subject_id": subject["id"], "direction_id": direction["id"], "path": slot_path(row)}


@router.get("/tree")
def tree(request: Request, project_id: str | None = None):
    def subtree(db, kind, row):
        node = dict(row)
        index = LEVELS.index(kind)
        if index < len(LEVELS) - 1:
            child = LEVELS[index + 1]
            node[TABLES[child]] = [subtree(db, child, item) for item in active_rows(db, child, row["id"])]
        if kind == "slot":
            node |= dict(db.execute(f"""
                SELECT {UNRESOLVED_COUNT} AS unresolved_annotations_count,
                    (SELECT count(*) FROM runs r JOIN revisions v ON v.id = r.revision_id
                     JOIN branches b ON b.id = v.branch_id WHERE b.slot_id = s.id) AS run_count,
                    (SELECT count(*) FROM runs r JOIN revisions v ON v.id = r.revision_id
                     JOIN branches b ON b.id = v.branch_id WHERE b.slot_id = s.id
                       AND r.status IN ('pending_approval', 'unknown')) AS pending_count,
                    (SELECT asset_sha FROM images WHERE slot_id = s.id AND review_state = 'shortlisted'
                     ORDER BY created_at DESC, rowid DESC LIMIT 1) AS shortlist_sha,
                    COALESCE((SELECT asset_sha FROM images WHERE id = s.final_image_id),
                        (SELECT asset_sha FROM images WHERE slot_id = s.id
                         ORDER BY created_at DESC, rowid DESC LIMIT 1)) AS cover_sha
                FROM slots s WHERE s.id = ?
            """, (row["id"],)).fetchone())
        return node

    with database(request) as db:
        rows = active_rows(db, "project", None)
        return {"projects": [subtree(db, "project", row) for row in rows if project_id in (None, row["id"])]}


@router.get("/status")
def recent(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 5):
    with database(request) as db:
        rows = db.execute("""
            WITH activity AS (
                SELECT slot_id, created_at AS time FROM branches
                UNION ALL SELECT b.slot_id, r.created_at FROM revisions r JOIN branches b ON b.id = r.branch_id
                UNION ALL SELECT b.slot_id, max(r.created_at, COALESCE(r.submitted_at, ''),
                    COALESCE(r.sent_at, ''), COALESCE(r.finished_at, ''))
                    FROM runs r JOIN revisions v ON v.id = r.revision_id JOIN branches b ON b.id = v.branch_id
                UNION ALL SELECT slot_id, created_at FROM images
                UNION ALL SELECT slot_id, max(created_at, COALESCE(finished_at, '')) FROM requests
                UNION ALL SELECT slot_id, created_at FROM review_sets
                UNION ALL SELECT i.slot_id, max(a.created_at, COALESCE(a.resolved_at, ''))
                    FROM annotations a JOIN images i ON i.id = a.image_id
                UNION ALL SELECT slot_id, created_at FROM slot_final_history
            ), latest AS (SELECT slot_id, max(time) AS time FROM activity GROUP BY slot_id)
        """ + PATH_QUERY.replace("SELECT s.*,", "SELECT s.*, max(s.created_at, COALESCE(l.time, '')) AS last_activity_at,")
            + " LEFT JOIN latest l ON l.slot_id = s.id WHERE " + VISIBLE
            + " ORDER BY last_activity_at DESC, s.rowid DESC LIMIT ?", (limit,)).fetchall()
        items = []
        for row in rows:
            slot_id = row["id"]
            revision = db.execute("""
                SELECT r.id, r.branch_id, r.seq, r.prompt, r.change_note, r.created_at
                FROM revisions r JOIN branches b ON b.id = r.branch_id
                WHERE b.slot_id = ? ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1
            """, (slot_id,)).fetchone()
            unresolved = db.execute(f"SELECT {UNRESOLVED_COUNT} FROM slots s WHERE s.id = ?", (slot_id,)).fetchone()[0]
            open_requests = db.execute(
                "SELECT count(*) FROM requests WHERE slot_id = ? AND status = 'open'", (slot_id,)
            ).fetchone()[0]
            items.append({
                "slot_id": slot_id, "default_branch_id": main_branch(db, slot_id, fallback=True), "path": slot_path(row),
                "latest_revision": dict(revision) if revision else None, "final_image_id": row["final_image_id"],
                "unresolved_annotations_count": unresolved, "open_requests_count": open_requests,
                "last_activity_at": row["last_activity_at"],
            })
        return {"items": items}


@router.get("/slots/{slot_id}")
def show_slot(slot_id: str, request: Request):
    from .images import slot_images
    from .runs import list_run_rows, revision_detail

    with database(request) as db:
        row = db.execute(PATH_QUERY + " WHERE s.id = ?", (slot_id,)).fetchone()
        if not row:
            raise missing("版位不存在")
        branches = [dict(item) for item in db.execute(
            "SELECT * FROM branches WHERE slot_id = ? ORDER BY created_at, rowid", (slot_id,)
        )]
        for branch in branches:
            branch["revisions"] = [revision_detail(db, item[0]) for item in db.execute(
                "SELECT id FROM revisions WHERE branch_id = ? ORDER BY seq DESC", (branch["id"],)
            )]
        subject = db.execute("SELECT approval_required, batch_approval_threshold FROM subjects WHERE id = ?",
                             (row["subject_id"],)).fetchone()
        return dict(row) | {
            "slot_id": slot_id, "default_branch_id": main_branch(db, slot_id, fallback=True), "path": slot_path(row),
            "branches": branches, "runs": list_run_rows(db, slot_id),
            "images": slot_images(db, slot_id), "subject_settings": dict(subject),
        }


class SlotSettings(BaseModel):
    approval_required: bool | None = Field(default=None, strict=True)
    batch_approval_threshold: int | None = Field(default=None, strict=True, ge=0, le=2**63 - 1)


class SubjectSettings(BaseModel):
    approval_required: bool = Field(default=False, strict=True)
    batch_approval_threshold: int | None = Field(default=None, strict=True, gt=0, le=2**63 - 1)


def update_settings(request, table, node_id, settings):
    fields = settings.model_dump(exclude_unset=True)
    with database(request, write=True) as db:
        if fields:
            assignments = ", ".join(f"{key} = ?" for key in fields)
            db.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", (*fields.values(), node_id))
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (node_id,)).fetchone()
        if row is None:
            raise missing("找不到设置对应的节点")
        approval = row["approval_required"]
        return dict(row) | {"approval_required": None if approval is None else bool(approval)}


@router.patch("/subjects/{subject_id}/settings", dependencies=[Depends(require_user)])
def subject_settings(subject_id: str, data: SubjectSettings, request: Request):
    return update_settings(request, "subjects", subject_id, data)


@router.patch("/slots/{slot_id}/settings", dependencies=[Depends(require_user)])
def slot_settings(slot_id: str, data: SlotSettings, request: Request):
    return update_settings(request, "slots", slot_id, data)
