"""Immutable recipes, run submission and explicit recovery."""

import asyncio
import hashlib
import json
import re
from copy import deepcopy
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from .assets import Sha
from .auth import ActorKind, Contributor, require_actor, require_user
from .common import conflict, database, encode, invalid, missing, new_id, now
from .hierarchy import main_branch

router = APIRouter(dependencies=[Depends(require_actor)])
Actor = Annotated[ActorKind, Depends(require_actor)]
WAITING_ON_SCHEDULER = {"queued", "sent"}
RunStatus = Literal["draft", "pending_approval", "queued", "sent", "succeeded", "failed", "unknown", "cancelled"]
GENERATIONS = "/v1/images/generations"
EDITS = "/v1/images/edits"
RUN_QUERY = """
    SELECT r.*, v.branch_id, b.slot_id, v.seq AS revision_seq, b.name AS branch_name,
        (SELECT name FROM slots WHERE id = b.slot_id) AS slot_name,
        (SELECT elapsed_ms FROM attempts WHERE run_id = r.id ORDER BY ordinal DESC LIMIT 1) AS elapsed_ms
    FROM runs r JOIN revisions v ON v.id = r.revision_id
    JOIN branches b ON b.id = v.branch_id
"""


class RefInput(BaseModel):
    asset_sha: Sha
    role: str = ""
    instruction: str = ""


class RevisionInput(Contributor):
    branch_id: str | None = None
    slot_id: str | None = None
    expected_head: str | None = None
    parent_id: str | None = None
    intent: str = ""
    change_note: str = ""
    prompt: str
    refs: list[RefInput] = Field(default_factory=list)
    literal: dict | None = None
    base_literal: dict | None = None


class SubmissionInput(RevisionInput):
    draft: bool = False
    request_id: str | None = None


class RunInput(Contributor):
    revision_id: str
    literal: dict | None = None
    draft: bool = False
    request_id: str | None = None


class EditInput(BaseModel):
    branch_id: str | None = None
    expected_head: str | None = None
    base_run_id: str
    prompt: str
    intent: str = ""
    change_note: str = ""
    refs: list[RefInput] = Field(default_factory=list)
    action: Literal["direct", "delegate"]
    question: str | None = None
    assigned_to: str | None = None
    requested_changes: str | dict | list | None = None


def literal_for(db, settings, literal, prompt, refs):
    if literal is None:
        raise invalid("运行需要完整的字面请求")
    endpoint = literal.get("endpoint")
    if (endpoint == GENERATIONS and literal.get("encoding") == "json"
            and set(literal) == {"endpoint", "encoding", "body"} and isinstance(literal["body"], dict)):
        fields = literal["body"]
        if fields.get("prompt") != prompt:
            raise invalid("字面请求与修订的提示词不一致")
    elif (endpoint == EDITS and literal.get("encoding") == "multipart"
            and set(literal) == {"endpoint", "encoding", "parts"} and isinstance(literal["parts"], list)):
        fields = {}
        files = []
        for part in literal["parts"]:
            if not isinstance(part, dict) or not safe_part_field(part.get("name")):
                raise invalid("multipart part 需要有效名称")
            name = part["name"]
            if set(part) == {"name", "value"} and isinstance(part["value"], str):
                fields[name] = part["value"]
                if name == "prompt" and part["value"] != prompt:
                    raise invalid("字面请求与修订的提示词不一致")
            elif (set(part) == {"name", "asset_sha", "filename", "mime"}
                  and isinstance(part["asset_sha"], str) and re.fullmatch(r"[0-9a-f]{64}", part["asset_sha"])
                  and safe_part_field(part["filename"]) and safe_part_field(part["mime"]) and part["mime"].isascii()):
                files.append(part["asset_sha"])
            else:
                raise invalid("multipart part 需要文本值或完整的文件字段")
        if fields.get("prompt") != prompt:
            raise invalid("字面请求缺少与修订一致的提示词")
        if files != refs:
            raise invalid("multipart 文件顺序与修订参考图不一致")
    else:
        raise invalid("只支持 JSON generations 或有序 multipart edits 字面请求")
    for sha in dict.fromkeys(refs):
        require_image(db, settings, sha)
    try:
        encode(literal).encode("utf-8")
    except (ValueError, UnicodeError) as error:
        raise invalid("字面请求含无效的 JSON 值") from error
    model = fields.get("model")
    count = fields.get("n")
    if endpoint == EDITS and isinstance(count, str) and re.fullmatch(r"[0-9]{1,18}", count):
        count = int(count)
    return (model if isinstance(model, str) and model else "default",
            count if type(count) is int and 0 < count <= 2**63 - 1 else None)


def safe_part_field(value) -> bool:
    return isinstance(value, str) and bool(value) and all(ord(char) >= 32 and char != "\x7f" for char in value)


def require_image(db, settings, sha):
    row = db.execute("SELECT rel_path FROM assets WHERE sha256 = ? AND width IS NOT NULL", (sha,)).fetchone()
    if row is None or not (settings.data_dir / row["rel_path"]).is_file():
        raise invalid("图片资产尚未入库", {"asset_sha": sha})


def revision_detail(db, revision_id):
    row = db.execute("SELECT * FROM revisions WHERE id = ?", (revision_id,)).fetchone()
    if row is None:
        raise missing("修订不存在")
    result = dict(row)
    raw = result.pop("base_literal_json")
    return result | {
        "base_literal": json.loads(raw) if raw is not None else None,
        "refs": [dict(ref) for ref in db.execute(
            "SELECT ordinal, asset_sha, role, instruction FROM revision_refs WHERE revision_id = ? ORDER BY ordinal",
            (revision_id,),
        )],
    }


def submission_literal(data):
    if data.literal is not None and data.base_literal is not None and data.literal != data.base_literal:
        raise invalid("literal 与 base_literal 同时填写时必须一致")
    return data.literal if data.literal is not None else data.base_literal


def insert_revision(db, settings, data: RevisionInput, actor):
    if data.branch_id and data.slot_id:
        raise invalid("请选择 branch_id 或 slot_id")
    branch_id = data.branch_id or (main_branch(db, data.slot_id, fallback=True) if data.slot_id else None)
    if not branch_id and not data.slot_id:
        raise invalid("需要指定 branch_id 或 slot_id")
    branch = db.execute("SELECT * FROM branches WHERE id = ? AND archived_at IS NULL", (branch_id,)).fetchone()
    if branch is None:
        raise missing("找不到可用分支")
    head = branch["head_revision_id"]
    if "expected_head" in data.model_fields_set and data.expected_head != head:
        raise conflict("分支已有新修订", {"head_revision_id": head})
    parent = data.parent_id if "parent_id" in data.model_fields_set else head
    if parent is not None:
        source = revision_detail(db, parent)
        if not db.execute("SELECT 1 FROM branches WHERE id = ? AND slot_id = ?",
                          (source["branch_id"], branch["slot_id"])).fetchone():
            raise invalid("来源修订属于另一个版位")
    literal = submission_literal(data)
    refs = [ref.asset_sha for ref in data.refs]
    if literal is not None:
        literal_for(db, settings, literal, data.prompt, refs)
    else:
        for sha in dict.fromkeys(refs):
            require_image(db, settings, sha)
    seq = db.execute("SELECT COALESCE(max(seq), 0) + 1 FROM revisions WHERE branch_id = ?", (branch_id,)).fetchone()[0]
    revision_id = new_id()
    author, agent_model = data.credit(actor)
    db.execute("""
        INSERT INTO revisions (id, branch_id, seq, parent_id, author, intent, change_note, prompt,
                               base_literal_json, binding_status, agent_model)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (revision_id, branch_id, seq, parent, author, data.intent, data.change_note, data.prompt,
          encode(literal) if literal is not None else None, "bound" if literal is not None else "needs_agent", agent_model))
    db.executemany("INSERT INTO revision_refs VALUES (?, ?, ?, ?, ?)", [
        (revision_id, index, ref.asset_sha, ref.role, ref.instruction) for index, ref in enumerate(data.refs)
    ])
    db.execute("UPDATE branches SET head_revision_id = ? WHERE id = ?", (revision_id, branch_id))
    return revision_detail(db, revision_id)


def approval_status(db, branch_id, count):
    row = db.execute("""
        SELECT COALESCE(s.approval_required, u.approval_required) AS approval,
               COALESCE(s.batch_approval_threshold, u.batch_approval_threshold) AS threshold
        FROM branches b JOIN slots s ON s.id = b.slot_id JOIN directions d ON d.id = s.direction_id
        JOIN subjects u ON u.id = d.subject_id WHERE b.id = ?
    """, (branch_id,)).fetchone()
    if row["approval"] or (row["threshold"] and (count is None or count > row["threshold"])):
        return "pending_approval"
    return "queued"


def require_active_branch(db, branch_id):
    if not db.execute("SELECT 1 FROM branches WHERE id = ? AND archived_at IS NULL", (branch_id,)).fetchone():
        raise conflict("分支已归档，请先恢复再发图")


def create_run(db, settings, revision, literal, draft, request_id, credit=None):
    require_active_branch(db, revision["branch_id"])
    if request_id is not None:
        from .requests import require_unbound_request

        require_unbound_request(db, request_id, revision["branch_id"])
    if literal is None:
        literal = revision["base_literal"]
    model, count = literal_for(
        db, settings, literal, revision["prompt"], [ref["asset_sha"] for ref in revision["refs"]],
    )
    run_id = new_id()
    raw = encode(literal)
    status = "draft" if draft else approval_status(db, revision["branch_id"], count)
    db.execute("""
        INSERT INTO runs (id, revision_id, request_id, literal_json, literal_hash, endpoint, model_key,
                          expected_count, status, submitted_at, submitted_by, agent_model)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (run_id, revision["id"], request_id, raw, hashlib.sha256(raw.encode()).hexdigest(),
          literal["endpoint"], model, count, status, None if draft else now(),
          *(credit or (revision["author"], revision.get("agent_model")))))
    if not draft:
        record_dispatch(db, request_id, run_id)
    return run_detail(db, run_id)


def record_dispatch(db, request_id, run_id):
    # requests tracks the handoff. All user-facing progress is read from request_progress.
    if request_id is not None:
        db.execute("""UPDATE requests SET status = 'done', result_ref = ?, finished_at = COALESCE(finished_at, ?)
                      WHERE id = ? AND status IN ('open', 'done')""", (run_id, now(), request_id))


def run_row(db, run_id):
    row = db.execute(RUN_QUERY + " WHERE r.id = ?", (run_id,)).fetchone()
    if row is None:
        raise missing("运行不存在")
    return row


def run_images(db, run_id):
    return [dict(row) for row in db.execute(
        """SELECT i.*, a.width, a.height FROM images i JOIN assets a ON a.sha256 = i.asset_sha
           WHERE i.run_id = ? ORDER BY i.ordinal""", (run_id,)
    )]


def requested_image_settings(literal):
    if literal["encoding"] == "json":
        fields = literal["body"]
    else:
        fields = {part["name"]: part["value"] for part in literal["parts"] if "value" in part}
    return {f"request_{key}": fields.get(key) for key in ("size", "quality")}


def run_detail(db, run_id):
    result = dict(run_row(db, run_id))
    literal = json.loads(result.pop("literal_json"))
    attempts = []
    for row in db.execute("SELECT * FROM attempts WHERE run_id = ? ORDER BY ordinal", (run_id,)):
        attempt = dict(row)
        for key in ("request_archive", "response_archive", "policy_snapshot", "usage"):
            raw = attempt.pop(key + "_json")
            attempt[key] = json.loads(raw) if raw is not None else None
        attempts.append(attempt)
    last = attempts[-1] if attempts else {}
    return result | {"run_id": run_id, "literal": literal, "attempts": attempts, "images": run_images(db, run_id),
                     **requested_image_settings(literal),
                     **{key: last.get(key) for key in ("usage", "elapsed_ms", "cpa_request_id")}}


def list_run_rows(db, slot_id=None, status=None):
    rows = db.execute(RUN_QUERY + """
        WHERE (? IS NULL OR b.slot_id = ?) AND (? IS NULL OR r.status = ?)
        ORDER BY r.created_at DESC, r.rowid DESC
    """, (slot_id, slot_id, status, status))
    return [{key: row[key] for key in row.keys() if key != "literal_json"} | {"run_id": row["id"]}
            | requested_image_settings(json.loads(row["literal_json"])) for row in rows]


@router.post("/revisions", status_code=201)
def add_revision(data: RevisionInput, request: Request, actor: Actor):
    with database(request, write=True) as db:
        return insert_revision(db, request.app.state.settings, data, actor)


@router.get("/revisions/{revision_id}")
def show_revision(revision_id: str, request: Request):
    with database(request) as db:
        return revision_detail(db, revision_id)


@router.post("/submissions", status_code=201)
def submit_new(data: SubmissionInput, request: Request, actor: Actor):
    settings = request.app.state.settings
    with database(request, write=True) as db:
        if data.request_id is not None:
            from .requests import require_unbound_request

            task = require_unbound_request(db, data.request_id)
            if task["revision_id"]:
                target_revision = revision_detail(db, task["revision_id"])
                if data.branch_id in (None, target_revision["branch_id"]) and data.slot_id in (None, task["slot_id"]):
                    if data.branch_id and data.slot_id:
                        raise invalid("请选择 branch_id 或 slot_id")
                    literal = submission_literal(data)
                    if data.prompt != target_revision["prompt"]:
                        raise invalid("配方提示词与委托修订不一致，请从委托修订准备字面请求")
                    if ("refs" in data.model_fields_set and
                            [ref.asset_sha for ref in data.refs] != [ref["asset_sha"] for ref in target_revision["refs"]]):
                        raise invalid("配方参考图顺序与委托修订不一致")
                    return create_run(db, settings, target_revision, literal, data.draft, data.request_id, data.credit(actor))
            if not data.branch_id and not data.slot_id:
                data = data.model_copy(update={"slot_id": task["slot_id"]})
        revision = insert_revision(db, settings, data, actor)
        return create_run(db, settings, revision, None, data.draft, data.request_id)


@router.post("/runs", status_code=201)
def add_run(data: RunInput, request: Request, actor: Actor):
    with database(request, write=True) as db:
        revision = revision_detail(db, data.revision_id)
        return create_run(db, request.app.state.settings, revision, data.literal, data.draft, data.request_id, data.credit(actor))


def replace_prompt(literal, prompt):
    if literal.get("encoding") == "json" and isinstance(literal.get("body"), dict) and "prompt" in literal["body"]:
        literal["body"]["prompt"] = prompt
        return literal
    if literal.get("encoding") == "multipart" and isinstance(literal.get("parts"), list):
        fields = [part for part in literal["parts"] if isinstance(part, dict) and part.get("name") == "prompt"]
        if len(fields) == 1 and isinstance(fields[0].get("value"), str):
            fields[0]["value"] = prompt
            return literal
    raise invalid("上版请求没有唯一的提示词字段，必须交给 agent")


@router.post("/slots/{slot_id}/edits", status_code=201, dependencies=[Depends(require_user)])
def edit_slot(slot_id: str, data: EditInput, request: Request):
    from .requests import RequestInput, insert_request

    settings = request.app.state.settings
    with database(request, write=True) as db:
        branch_id = main_branch(db, slot_id) if data.branch_id in (None, "main") else data.branch_id
        branch = db.execute("SELECT * FROM branches WHERE id = ? AND slot_id = ? AND archived_at IS NULL",
                            (branch_id, slot_id)).fetchone()
        if branch is None:
            raise missing("此版位没有该分支")
        if "expected_head" in data.model_fields_set and data.expected_head != branch["head_revision_id"]:
            raise conflict("分支已有新修订", {"head_revision_id": branch["head_revision_id"]})
        base = run_row(db, data.base_run_id)
        if base["slot_id"] != slot_id or base["status"] != "succeeded":
            raise invalid("请选择本版位中已验证成功的运行")
        literal = None
        if data.action == "direct":
            original = revision_detail(db, base["revision_id"])
            if (data.requested_changes is not None or
                    [ref.asset_sha for ref in data.refs] != [ref["asset_sha"] for ref in original["refs"]]):
                raise invalid("参考图顺序、数量或生成参数有变化，必须交给 agent")
            literal = replace_prompt(deepcopy(json.loads(base["literal_json"])), data.prompt)
        revision = insert_revision(db, settings, RevisionInput(
            branch_id=branch_id, parent_id=base["revision_id"],
            prompt=data.prompt, intent=data.intent, change_note=data.change_note, refs=data.refs, literal=literal,
        ), "user")
        if data.action == "direct":
            run = create_run(db, settings, revision, literal, False, None)
            return {"revision_id": revision["id"], "revision": revision, "run_id": run["id"], "run": run}
        question = data.question
        if data.requested_changes is not None:
            changes = data.requested_changes if isinstance(data.requested_changes, str) else encode(data.requested_changes)
            question = "\n\n".join(filter(None, (question, changes)))
        task = insert_request(db, RequestInput(type="generate", slot_id=slot_id,
                              revision_id=revision["id"], question=question, assigned_to=data.assigned_to))
        return {"revision_id": revision["id"], "revision": revision, "request_id": task["id"], "request": task}


def require_status(run, status):
    if run["status"] != status:
        raise conflict("运行状态已变化", {"status": run["status"], "required_status": status})


class CancelQueued(BaseModel):
    run_ids: list[str] = Field(min_length=1, max_length=500)


def cancel_queued(db, run_id, timestamp):
    # Competes with Scheduler.claim in one short write transaction. Never interrupt a sent POST.
    if db.execute("""
        UPDATE runs SET status = 'cancelled', stop_reason = 'queue_cancelled',
                        next_attempt_at = NULL, finished_at = ?
        WHERE id = ? AND status = 'queued'
    """, (timestamp, run_id)).rowcount:
        return {"id": run_id, "status": "cancelled", "changed": True}
    row = db.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
    return {"id": run_id, "status": row["status"] if row else "not_found", "changed": False}


@router.post("/runs/cancel")
def cancel_selected(data: CancelQueued, request: Request):
    with database(request, write=True) as db:
        timestamp = now()
        items = [cancel_queued(db, run_id, timestamp) for run_id in dict.fromkeys(data.run_ids)]
    count = sum(item["changed"] for item in items)
    return {"cancelled": count, "skipped": len(items) - count, "items": items}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request):
    with database(request, write=True) as db:
        result = cancel_queued(db, run_id, now())
        if result["status"] == "not_found":
            raise missing("运行不存在")
        if not result["changed"]:
            raise conflict("只能取消排队中的任务，当前运行未修改", result)
        return run_detail(db, run_id)


@router.post("/runs/{run_id}/submit")
def submit_draft(run_id: str, request: Request, actor: Actor, data: Contributor = Contributor()):
    with database(request, write=True) as db:
        run = run_row(db, run_id)
        require_status(run, "draft")
        require_active_branch(db, run["branch_id"])
        task = db.execute("SELECT status FROM requests WHERE id = ?", (run["request_id"],)).fetchone()
        if task and task["status"] == "cancelled":
            raise conflict("此草稿关联的发图委托已取消")
        revision = revision_detail(db, run["revision_id"])
        literal_for(db, request.app.state.settings, json.loads(run["literal_json"]), revision["prompt"],
                    [ref["asset_sha"] for ref in revision["refs"]])
        status = approval_status(db, run["branch_id"], run["expected_count"])
        db.execute("""UPDATE runs SET status = ?, submitted_at = ?, submitted_by = ?, agent_model = ?
                   WHERE id = ? AND status = 'draft'""", (status, now(), *data.credit(actor), run_id))
        record_dispatch(db, run["request_id"], run_id)
        return run_detail(db, run_id)


class RejectInput(BaseModel):
    reason: str = Field(default="", validation_alias=AliasChoices("reason", "reject_reason"))


@router.post("/runs/{run_id}/approve", dependencies=[Depends(require_user)])
def approve(run_id: str, request: Request):
    with database(request, write=True) as db:
        require_status(run_row(db, run_id), "pending_approval")
        db.execute("UPDATE runs SET status = 'queued' WHERE id = ?", (run_id,))
        return run_detail(db, run_id)


@router.post("/runs/{run_id}/reject", dependencies=[Depends(require_user)])
def reject(run_id: str, request: Request, data: RejectInput = RejectInput()):
    with database(request, write=True) as db:
        require_status(run_row(db, run_id), "pending_approval")
        db.execute("UPDATE runs SET status = 'cancelled', reject_reason = ?, finished_at = ? WHERE id = ?",
                   (data.reason, now(), run_id))
        return run_detail(db, run_id)


@router.get("/runs")
def list_runs(request: Request, slot_id: str | None = None, status: RunStatus | None = None):
    with database(request) as db:
        return {"items": list_run_rows(db, slot_id, status)}


@router.get("/runs/{run_id}")
def show_run(run_id: str, request: Request):
    with database(request) as db:
        return run_detail(db, run_id)


@router.get("/runs/{run_id}/wait")
async def wait(run_id: str, request: Request, timeout: Annotated[float, Query(ge=0, allow_inf_nan=False)] = 25):
    clock = asyncio.get_running_loop().time
    until = clock() + min(timeout, 25)
    while True:
        with database(request) as db:
            state = run_row(db, run_id)["status"]
            remaining = until - clock()
            if state not in WAITING_ON_SCHEDULER or remaining <= 0:
                detail = run_detail(db, run_id)
                return detail | {"timed_out": detail["status"] in WAITING_ON_SCHEDULER and remaining <= 0}
        await asyncio.sleep(min(0.1, remaining))


def add_image(db, run, ordinal, sha, origin, note=None):
    row = db.execute("SELECT * FROM images WHERE run_id = ? AND ordinal = ?", (run["id"], ordinal)).fetchone()
    if row is not None:
        if row["asset_sha"] != sha:
            raise conflict("此输出序号已关联另一张图片", {"ordinal": ordinal, "asset_sha": row["asset_sha"]})
        return dict(row)
    image_id = new_id()
    return dict(db.execute("""
        INSERT INTO images (id, slot_id, run_id, ordinal, asset_sha, origin, note)
        VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING *
    """, (image_id, run["slot_id"], run["id"], ordinal, sha, origin, note)).fetchone())


def outputs_complete(db, run):
    count = run["expected_count"]
    return count is not None and db.execute("""
        SELECT count(*) FROM images WHERE run_id = ? AND ordinal < ?
    """, (run["id"], count)).fetchone()[0] == count


class ReconcileInput(BaseModel):
    asset_sha: Sha
    ordinal: int = Field(default=0, ge=0, le=2**63 - 1)
    note: str | None = None
    mark_complete: bool = False


@router.post("/runs/{run_id}/reconcile")
def reconcile(run_id: str, data: ReconcileInput, request: Request):
    from .scheduler import pending_downloads

    settings = request.app.state.settings
    with database(request, write=True) as db:
        run = run_row(db, run_id)
        if run["status"] == "succeeded":
            prior = db.execute("SELECT * FROM images WHERE run_id = ? AND ordinal = ?",
                               (run_id, data.ordinal)).fetchone()
            if prior is not None and prior["asset_sha"] == data.asset_sha:
                return run_detail(db, run_id) | {"image": dict(prior)}
        require_status(run, "unknown")
        require_image(db, settings, data.asset_sha)
        image = add_image(db, run, data.ordinal, data.asset_sha, "reconciled", data.note)
        complete = data.mark_complete or outputs_complete(db, run)
        if complete:
            db.execute("UPDATE runs SET status = 'succeeded', stop_reason = NULL, finished_at = ? WHERE id = ?",
                       (now(), run_id))
        result = run_detail(db, run_id) | {"image": image}
    if complete:
        pending_downloads(settings, run_id).unlink(missing_ok=True)
    return result


@router.post("/runs/{run_id}/retry-download")
async def retry_download(run_id: str, request: Request):
    return await request.app.state.scheduler.retry_download(run_id)
