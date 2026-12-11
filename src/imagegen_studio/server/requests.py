"""Review and generation handoffs shared by the browser and CLI."""

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from .auth import require_actor
from .common import conflict, database, encode, invalid, missing, new_id, now

router = APIRouter(dependencies=[Depends(require_actor)])
RequestStatus = Literal["open", "done", "cancelled"]
QUERY = """SELECT q.*, r.id AS run_id, r.status AS run_status FROM requests q
           LEFT JOIN runs r ON r.request_id = q.id"""


class RequestInput(BaseModel):
    type: Literal["generate", "review"]
    slot_id: str
    revision_id: str | None = None
    selected_image_ids: list[str] = Field(default_factory=list)
    question: str | None = None
    blind: bool = False
    assigned_to: str | None = None


class FinishInput(BaseModel):
    result_ref: str | None = None


def serialize(row):
    values = dict(row)
    values["selected_image_ids"] = json.loads(values.pop("selected_image_ids_json"))
    values["blind"] = bool(values["blind"])
    return values


def request_detail(db, request_id):
    row = db.execute(QUERY + " WHERE q.id = ?", (request_id,)).fetchone()
    if row is None:
        raise missing("待处理请求不存在")
    return serialize(row)


def require_unbound_request(db, request_id, branch_id=None):
    task = request_detail(db, request_id)
    if task["run_id"] is not None:
        raise conflict("该请求已关联运行", {"run_id": task["run_id"]})
    if task["status"] != "open" or task["type"] != "generate":
        raise conflict("只有待处理的发图请求可以关联运行")
    if branch_id is not None and not db.execute("SELECT 1 FROM branches WHERE id = ? AND slot_id = ?",
                                                (branch_id, task["slot_id"])).fetchone():
        raise conflict("该请求属于另一个版位")
    return task


def insert_request(db, data):
    if not db.execute("SELECT 1 FROM slots WHERE id = ?", (data.slot_id,)).fetchone():
        raise missing("版位不存在")
    if data.revision_id is not None and not db.execute("""
        SELECT 1 FROM revisions v JOIN branches b ON b.id = v.branch_id
        WHERE v.id = ? AND b.slot_id = ?
    """, (data.revision_id, data.slot_id)).fetchone():
        raise invalid("修订不属于此版位")
    for image_id in data.selected_image_ids:
        if not db.execute("SELECT 1 FROM images WHERE id = ? AND slot_id = ?", (image_id, data.slot_id)).fetchone():
            raise invalid("所选图像不属于此版位", {"image_id": image_id})
    request_id = new_id()
    db.execute("""INSERT INTO requests (id, type, slot_id, revision_id, selected_image_ids_json,
        question, blind, assigned_to) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (request_id, data.type, data.slot_id, data.revision_id, encode(data.selected_image_ids),
         data.question, data.blind, data.assigned_to))
    return request_detail(db, request_id)


@router.post("/requests", status_code=201)
def add(data: RequestInput, request: Request):
    with database(request, write=True) as db:
        return insert_request(db, data)


@router.get("/requests")
async def list_requests(request: Request, slot_id: str | None = None, status: RequestStatus | None = None,
                        wait: bool = False, timeout: Annotated[float, Query(ge=0, allow_inf_nan=False)] = 25):
    clock = asyncio.get_running_loop().time
    deadline = clock() + min(timeout, 25)
    while True:
        with database(request) as db:
            has_open = bool(db.execute("""SELECT EXISTS(SELECT 1 FROM requests
                WHERE status = 'open' AND (? IS NULL OR slot_id = ?))""", (slot_id, slot_id)).fetchone()[0])
            remaining = deadline - clock()
            if not wait or has_open or remaining <= 0:
                items = [serialize(row) for row in db.execute(QUERY + """
                    WHERE (? IS NULL OR q.slot_id = ?) AND (? IS NULL OR q.status = ?)
                    ORDER BY q.created_at DESC, q.rowid DESC
                """, (slot_id, slot_id, status, status))]
                return {"items": items, "has_open": has_open, "timed_out": wait and not has_open}
        await asyncio.sleep(min(0.2, remaining))


def close_request(request, request_id, status, result_ref=None):
    with database(request, write=True) as db:
        task = request_detail(db, request_id)
        if task["status"] != "open":
            raise conflict("请求状态已变化", {"status": task["status"]})
        db.execute("UPDATE requests SET status = ?, result_ref = ?, finished_at = ? WHERE id = ?",
                   (status, result_ref, now(), request_id))
        return request_detail(db, request_id)


@router.post("/requests/{request_id}/finish")
def finish(request_id: str, request: Request, data: FinishInput = FinishInput()):
    return close_request(request, request_id, "done", data.result_ref)


@router.post("/requests/{request_id}/cancel")
def cancel(request_id: str, request: Request):
    return close_request(request, request_id, "cancelled")
