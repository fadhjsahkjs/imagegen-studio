"""Evidence-based imports and the source directory index."""

import hashlib
import json
from collections import Counter, defaultdict, deque
from datetime import UTC
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..migration import ImportManifest, seed_items
from ..seeds import validate_seed
from .auth import require_actor, require_user
from .common import conflict, database, encode, invalid, missing, new_id
from .hierarchy import LEVELS, TABLES, active_rows, create_node
from .images import set_final
from .runs import literal_for, revision_detail

router = APIRouter(dependencies=[Depends(require_actor)])
SEED_KINDS = {
    "project": "projects", "subject": "subjects", "direction": "directions", "slot": "slots",
    "branch": "branches", "revision": "revisions", "run": "runs", "image": "images", "annotation": "annotations",
}
CREATED_KINDS = (*SEED_KINDS.values(), "slot_final_history", "legacy_index", "import_records")


def manifest_evidence(data):
    """Validate explicit links before opening the import transaction."""
    seed_images = {}
    for package in data.seed_packages:
        validate_seed(package.seed.model_dump_json(by_alias=True).encode())
        seed_images.update({item.source_key: item for item in seed_items(package)})
    seen = set()
    for item in data.items:
        if not item.target.slot:
            raise invalid("请补全成图版位", {"source_key": item.source_key})
        expected = seed_images.get(item.source_key)
        if expected is None:
            if (item.source_key.startswith("seed:") or item.seed_package is not None
                    or item.seed_image_id is not None or item.run_id is not None or item.parent_id is not None):
                raise invalid("成图的修订和运行必须由种子证据提供", {"source_key": item.source_key})
            if item.set_as_final and not item.evidence and not item.confirmed:
                raise invalid("拟定稿需提供依据或明确确认", {"source_key": item.source_key})
        else:
            if any(getattr(item, field) != getattr(expected, field) for field in
                   ("rel_path", "sha256", "bytes", "target", "seed_package", "seed_image_id", "parent_id", "run_id")):
                raise invalid("成图与种子证据不符", {"source_key": item.source_key})
            if item.set_as_final and not expected.set_as_final and not item.confirmed:
                raise invalid("种子未指定这张成图为定稿", {"source_key": item.source_key})
            seen.add(item.source_key)
    if absent := seed_images.keys() - seen:
        raise invalid("种子清单缺少成图条目", {"source_keys": sorted(absent)})


def check_assets(db, settings, data):
    originals, previews = data.required_assets()
    seed_files = defaultdict(set)
    for package in data.seed_packages:
        for file in package.seed.files:
            seed_files[file.sha256].add((file.width, file.height, file.mime))
    missing_shas, mismatches = [], []
    for sha in sorted(originals.keys() | previews.keys()):
        row = db.execute("SELECT bytes, width, height, mime, rel_path FROM assets WHERE sha256 = ?", (sha,)).fetchone()
        if row is None or not (settings.data_dir / row["rel_path"]).is_file():
            missing_shas.append(sha)
        elif (row["width"] is None or (sha in originals and row["bytes"] != originals[sha][0].bytes)
              or (sha in seed_files and seed_files[sha] != {(row["width"], row["height"], row["mime"])})):
            mismatches.append(sha)
    if missing_shas or mismatches:
        raise invalid("导入所需的对象尚未入池或元数据不符",
                      {"missing_shas": missing_shas, "invalid_shas": mismatches})


def utc(timestamp):
    return timestamp.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


class Batch:
    def __init__(self, db, settings, data, batch_id):
        self.db = db
        self.settings = settings
        self.source = data.source
        self.id = batch_id
        self.created = dict.fromkeys(CREATED_KINDS, 0)
        self.existing = {}
        self.legacy_skipped = 0
        self.finals = {}
        self.samples = []

    def lookup(self, key):
        return self.db.execute("SELECT * FROM import_records WHERE source = ? AND source_key = ?",
                               (self.source, key)).fetchone()

    def reuse(self, row):
        self.existing[row["source_key"]] = public_record(row)
        return row["entity_id"] or row["image_id"]

    def record(self, key, kind, identifier, sha=None, evidence=None):
        self.db.execute("""INSERT INTO import_records
            (batch_id, source, source_key, asset_sha, image_id, evidence_json, entity_kind, entity_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (self.id, self.source, key, sha, identifier if kind == "image" else None,
             encode(evidence) if evidence is not None else None, kind, identifier))
        self.created["import_records"] += 1

    def node(self, kind, name, parent, *, approval=None, threshold=None, status="active"):
        matches = [row for row in active_rows(self.db, kind, parent) if row["name"] == name]
        if len(matches) > 1:
            raise conflict("导入目标存在多个同名节点", {"kind": kind, "name": name, "parent_id": parent})
        if matches:
            return matches[0]["id"]
        node = create_node(self.db, kind, name, parent, approval, threshold, with_main=False)
        self.created[TABLES[kind]] += 1
        if kind == "direction" and status != "active":
            self.db.execute("UPDATE directions SET status = ? WHERE id = ?", (status, node["id"]))
        return node["id"]

    def seed_nodes(self, package):
        identifiers = {kind: {} for kind in SEED_KINDS}
        for index, kind in enumerate(LEVELS):
            parent_kind = LEVELS[index - 1] if index else None
            for node in getattr(package.seed, TABLES[kind]):
                key = package.source_key(kind, node.id)
                if row := self.lookup(key):
                    identifier = self.reuse(row)
                else:
                    parent = identifiers[parent_kind][getattr(node, f"{parent_kind}_id")] if parent_kind else None
                    identifier = self.node(kind, node.name, parent, approval=getattr(node, "approval_required", None),
                                           threshold=getattr(node, "batch_approval_threshold", None),
                                           status=getattr(node, "status", "active"))
                    self.record(key, kind, identifier, evidence=package.evidence)
                identifiers[kind][node.id] = identifier
        return identifiers

    def insert_seed_revisions(self, package, ids):
        children = defaultdict(list)
        offsets = {}
        for branch in package.seed.branches:
            offsets[branch.id] = self.db.execute("SELECT COALESCE(max(seq), 0) FROM revisions WHERE branch_id = ?",
                                                 (ids["branch"][branch.id],)).fetchone()[0]
        for revision in package.seed.revisions:
            children[revision.parent_id].append(revision)
        pending = deque(children[None])
        while pending:
            revision = pending.popleft()
            key = package.source_key("revision", revision.id)
            branch_id = ids["branch"][revision.branch_id]
            parent_id = ids["revision"].get(revision.parent_id)
            if row := self.lookup(key):
                identifier = self.reuse(row)
            else:
                if parent_id and not self.db.execute("""SELECT 1 FROM revisions v
                    JOIN branches parent ON parent.id = v.branch_id JOIN branches child ON child.id = ?
                    WHERE v.id = ? AND parent.slot_id = child.slot_id""", (branch_id, parent_id)).fetchone():
                    raise conflict("种子父修订与已有版位不一致", {"source_key": key})
                identifier = new_id()
                recipe = revision.base_literal
                self.db.execute("""INSERT INTO revisions (id, branch_id, seq, parent_id, author, intent, change_note,
                    prompt, base_literal_json, binding_status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (identifier, branch_id, offsets[revision.branch_id] + revision.seq,
                     parent_id, revision.author, revision.intent, revision.change_note,
                     revision.prompt, recipe.model_dump_json() if recipe else None, revision.binding_status,
                     utc(revision.created_at)))
                self.db.executemany("INSERT INTO revision_refs VALUES (?, ?, ?, ?, ?)", [
                    (identifier, index, ref.asset_sha, ref.role, ref.instruction)
                    for index, ref in enumerate(revision.refs)
                ])
                self.created["revisions"] += 1
                self.record(key, "revision", identifier, evidence=package.evidence)
            ids["revision"][revision.id] = identifier
            pending.extend(children[revision.id])
        for branch in package.seed.branches:
            self.db.execute("""UPDATE branches SET head_revision_id = ? WHERE id = ? AND head_revision_id IS NULL
                AND EXISTS (SELECT 1 FROM revisions WHERE id = ? AND branch_id = branches.id)""",
                (ids["revision"][branch.head_revision_id], ids["branch"][branch.id],
                 ids["revision"][branch.head_revision_id]))

    def insert_seed_runs(self, package, ids):
        for run in package.seed.runs:
            key = package.source_key("run", run.id)
            revision_id = ids["revision"][run.revision_id]
            if row := self.lookup(key):
                identifier = self.reuse(row)
            else:
                identifier = new_id()
                literal = run.literal.model_dump(mode="json")
                revision = revision_detail(self.db, revision_id)
                model, _ = literal_for(self.db, self.settings, literal, revision["prompt"],
                                       [ref["asset_sha"] for ref in revision["refs"]])
                raw = encode(literal)
                status = "unknown" if run.status in ("queued", "sent") else run.status
                self.db.execute("""INSERT INTO runs (id, revision_id, literal_json, literal_hash, endpoint,
                    model_key, expected_count, status, stop_reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (identifier, revision_id, raw, hashlib.sha256(raw.encode()).hexdigest(),
                     run.literal.endpoint, model, run.expected_count, status,
                     "imported_pending_reconciliation" if status != run.status else None, utc(run.created_at)))
                self.created["runs"] += 1
                self.record(key, "run", identifier, evidence={"paths": package.evidence, "source_status": run.status})
            ids["run"][run.id] = identifier

    def insert_image(self, item, slot_id, *, branch_id=None, run_id=None, ordinal=0, state="unreviewed", created_at=None):
        image_id = new_id()
        note = "\n".join(filter(None, (item.note, f"来源路径：{item.rel_path}")))
        self.db.execute("""INSERT INTO images
            (id, slot_id, asset_sha, import_branch_id, run_id, ordinal, origin, review_state, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'imported', ?, ?, COALESCE(?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')))""",
            (image_id, slot_id, item.sha256, branch_id, run_id, ordinal, state, note, created_at))
        self.created["images"] += 1
        self.record(item.source_key, "image", image_id, item.sha256, {
            "rel_path": item.rel_path, "paths": item.evidence, "review_state": state,
            "confirmed": item.confirmed, "ambiguity_reason": item.ambiguity_reason,
        })
        if item.set_as_final:
            if slot_id in self.finals:
                raise conflict("同一版位只能导入一张当前定稿", {"slot_id": slot_id})
            self.finals[slot_id] = (image_id, note)
        return image_id

    def sample(self, item, image_id):
        # At most five examples per source family before selecting the final report.
        category = "seed" if item.seed_image_id else item.target.project
        if sum(1 for key, _, _ in self.samples if key == category) < 5:
            self.samples.append((category, item, image_id))

    def add_seed(self, package, items):
        ids = self.seed_nodes(package)
        self.insert_seed_revisions(package, ids)
        self.insert_seed_runs(package, ids)
        for image in package.seed.images:
            item = items[package.source_key("image", image.id)]
            slot_id, run_id = ids["slot"][image.slot_id], ids["run"][image.run_id]
            if row := self.lookup(item.source_key):
                image_id = self.reuse(row)
            else:
                run = self.db.execute("""SELECT r.expected_count, b.slot_id FROM runs r
                    JOIN revisions v ON v.id = r.revision_id JOIN branches b ON b.id = v.branch_id
                    WHERE r.id = ?""", (run_id,)).fetchone()
                duplicate = self.db.execute("SELECT 1 FROM images WHERE run_id = ? AND ordinal = ?",
                                            (run_id, image.ordinal)).fetchone()
                if (run["slot_id"] != slot_id or duplicate
                        or (run["expected_count"] is not None and image.ordinal >= run["expected_count"])):
                    raise conflict("种子成图与已有运行的产出记录不一致", {"source_key": item.source_key})
                image_id = self.insert_image(item, slot_id, run_id=run_id,
                                             ordinal=image.ordinal, state=image.review_state,
                                             created_at=utc(image.created_at))
            ids["image"][image.id] = image_id
            self.sample(item, image_id)
        for annotation in package.seed.annotations:
            key = package.source_key("annotation", annotation.id)
            image_id = ids["image"][annotation.image_id]
            if row := self.lookup(key):
                self.reuse(row)
                continue
            identifier = new_id()
            w3c = annotation.w3c.model_dump(mode="json", by_alias=True, exclude_none=True)
            w3c["id"] = identifier
            if isinstance(w3c["target"], dict):
                w3c["target"]["source"] = image_id
            else:
                w3c["target"] = image_id
            self.db.execute("""INSERT INTO annotations
                (id, image_id, author, actor_kind, kind, w3c_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (identifier, image_id, annotation.author, annotation.actor_kind, annotation.kind,
                 encode(w3c), utc(annotation.created_at)))
            self.record(key, "annotation", identifier, evidence=package.evidence)
            self.created["annotations"] += 1

    def add_item(self, item):
        if row := self.lookup(item.source_key):
            image_id = self.reuse(row)
        else:
            slot = None
            for kind, name in zip(LEVELS[:-1], item.target.names()[:-1], strict=True):
                slot = self.node(kind, name, slot)
            branch = self.node("branch", item.target.branch, slot)
            image_id = self.insert_image(item, slot, branch_id=branch)
        self.sample(item, image_id)

    def add_legacy(self, item):
        row = self.db.execute("""INSERT OR IGNORE INTO legacy_index
            (batch_id, source, rel_path, sha256, asset_sha, preview_sha, note) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (self.id, self.source, item.rel_path, item.sha256, item.sha256 if item.include_asset else None,
             item.preview_sha, item.note))
        self.created["legacy_index"] += row.rowcount
        self.legacy_skipped += 1 - row.rowcount

    def finish(self, data, stats):
        for slot_id, (image_id, note) in self.finals.items():
            result = set_final(self.db, slot_id, image_id, note, import_batch_id=self.id)
            self.created["slot_final_history"] += result["previous_image_id"] != image_id
        categories = {}
        for category, item, image_id in sorted(self.samples, key=lambda sample: not sample[1].set_as_final):
            categories.setdefault(category, []).append((item, image_id))
        samples = [items[0] for items in categories.values()]
        samples.extend(sample for items in categories.values() for sample in items[1:])
        return {
            "batch_id": self.id, "status": "applied", "created": self.created,
            "skipped": len(self.existing) + self.legacy_skipped,
            "existing_records": list(self.existing.values()),
            "total_files": stats["total_files"], "dedup_bytes": stats["dedup_bytes"],
            "legacy_indexed": len(data.legacy_items),
            "unassigned_report": [{"rel_path": item.rel_path, "note": item.note} for item in data.legacy_items],
            "sample_lineage": [self.lineage(item, image_id) for item, image_id in samples[:5]],
        }

    def lineage(self, item, image_id):
        row = self.db.execute("""SELECT i.id AS image_id, i.slot_id, i.run_id, r.revision_id, v.parent_id,
            i.asset_sha, (s.final_image_id IS i.id) AS is_final FROM images i JOIN slots s ON s.id = i.slot_id
            LEFT JOIN runs r ON r.id = i.run_id LEFT JOIN revisions v ON v.id = r.revision_id
            WHERE i.id = ?""", (image_id,)).fetchone()
        return dict(row or {}) | {"source_key": item.source_key, "rel_path": item.rel_path,
                                  "target": item.target.model_dump(), "evidence": item.evidence}


def public_record(row):
    return {key: row[key] for key in ("source_key", "batch_id", "entity_kind", "entity_id", "image_id", "asset_sha")}


def batch_row(db, batch_id):
    row = db.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise missing("导入批次不存在")
    return row


def batch_detail(row):
    data = dict(row)
    report = data.pop("report_json")
    return data | {"batch_id": row["id"], "report": json.loads(report) if report else None}


def replay(db, row, data):
    report = batch_detail(row)["report"]
    keys = {item.source_key for item in data.items}
    for package in data.seed_packages:
        for kind, table in SEED_KINDS.items():
            keys.update(package.source_key(kind, item.id) for item in getattr(package.seed, table))
    records = db.execute("SELECT * FROM import_records WHERE source = ? AND source_key IN (SELECT value FROM json_each(?))"
                         " ORDER BY id", (data.source, encode(sorted(keys))))
    existing = [public_record(record) for record in records]
    return report | {"created": dict.fromkeys(CREATED_KINDS, 0), "skipped": len(existing) + len(data.legacy_items),
                     "existing_records": existing}


@router.post("/imports/apply", dependencies=[Depends(require_user)])
def apply(data: ImportManifest, request: Request):
    if unconfirmed := data.unconfirmed():
        raise conflict("请先确认清单中的歧义项", {"unconfirmed": unconfirmed})
    try:
        manifest_evidence(data)
        stats = data.statistics()
        manifest_sha = data.semantic_sha()
    except ValueError as error:
        raise invalid(str(error)) from error
    settings = request.app.state.settings
    with database(request, write=True) as db:
        row = db.execute("SELECT * FROM import_batches WHERE source = ? AND manifest_sha = ?",
                         (data.source, manifest_sha)).fetchone()
        if row and row["status"] == "rolled_back":
            raise conflict("此清单对应的批次已撤销", {"batch_id": row["id"]})
        if row and row["status"] == "applied":
            return replay(db, row, data)
        check_assets(db, settings, data)
        batch_id = row["id"] if row else new_id()
        if row is None:
            db.execute("INSERT INTO import_batches (id, source, manifest_sha) VALUES (?, ?, ?)",
                       (batch_id, data.source, manifest_sha))
        batch = Batch(db, settings, data, batch_id)
        items = {item.source_key: item for item in data.items}
        for package in sorted(data.seed_packages, key=lambda entry: entry.rel_dir):
            batch.add_seed(package, items)
        for item in sorted(data.items, key=lambda entry: entry.source_key):
            if item.seed_package is None:
                batch.add_item(item)
        for item in data.legacy_items:
            batch.add_legacy(item)
        report = batch.finish(data, stats)
        db.execute("UPDATE import_batches SET status = 'applied', report_json = ? WHERE id = ?",
                   (encode(report), batch_id))
        return report


def rollback_finals(db, batch_id):
    reverted = 0
    rows = db.execute("SELECT * FROM slot_final_history WHERE import_batch_id = ? ORDER BY id DESC", (batch_id,))
    for row in rows.fetchall():
        slot_id, previous, image_id = row["slot_id"], row["previous_image_id"], row["image_id"]
        current = db.execute("SELECT final_image_id FROM slots WHERE id = ?", (slot_id,)).fetchone()[0]
        later = db.execute("SELECT 1 FROM slot_final_history WHERE slot_id = ? AND id > ?", (slot_id, row["id"])).fetchone()
        rejected = db.execute("SELECT 1 FROM images WHERE id = ? AND review_state = 'rejected'", (previous,)).fetchone()
        if current == image_id and not later and not rejected:
            db.execute("UPDATE slots SET final_image_id = ? WHERE id = ?", (previous, slot_id))
            db.execute("DELETE FROM slot_final_history WHERE id = ?", (row["id"],))
            reverted += 1
    return reverted


def remove_imported_image(db, row):
    image_id = row["image_id"]
    evidence = json.loads(row["evidence_json"] or "{}")
    if not isinstance(evidence, dict):
        evidence = {}
    # Archived run outputs and any images subsequently used or reviewed remain traceable.
    return db.execute("""
        DELETE FROM images WHERE id = ? AND run_id IS NULL AND review_state = ?
        AND NOT EXISTS (SELECT 1 FROM import_records WHERE image_id = images.id AND id <> ?)
        AND NOT EXISTS (SELECT 1 FROM annotations WHERE image_id = images.id)
        AND NOT EXISTS (SELECT 1 FROM operation_inputs WHERE image_id = images.id)
        AND NOT EXISTS (SELECT 1 FROM review_set_items WHERE image_id = images.id)
        AND NOT EXISTS (SELECT 1 FROM slots WHERE final_image_id = images.id)
        AND NOT EXISTS (SELECT 1 FROM slot_final_history WHERE images.id IN (image_id, previous_image_id))
        AND NOT EXISTS (SELECT 1 FROM requests, json_each(requests.selected_image_ids_json) WHERE value = images.id)
        AND NOT EXISTS (SELECT 1 FROM requests WHERE result_ref = images.id)
    """, (image_id, evidence.get("review_state", "unreviewed"), row["id"])).rowcount


@router.post("/imports/{batch_id}/rollback", dependencies=[Depends(require_user)])
def rollback(batch_id: str, request: Request):
    with database(request, write=True) as db:
        row = batch_row(db, batch_id)
        detail = batch_detail(row)
        report = detail["report"] or {}
        if row["status"] == "rolled_back":
            return report
        removed = Counter(slot_final_history=rollback_finals(db, batch_id), images=0, import_records=0, legacy_index=0)
        retained = []
        records = db.execute("SELECT * FROM import_records WHERE batch_id = ? AND image_id IS NOT NULL",
                             (batch_id,)).fetchall()
        for record in records:
            # Drop the referencing ledger row only if the image can be safely removed.
            db.execute("SAVEPOINT rollback_image")
            db.execute("DELETE FROM import_records WHERE id = ?", (record["id"],))
            if remove_imported_image(db, record):
                removed.update(images=1, import_records=1)
            else:
                db.execute("ROLLBACK TO rollback_image")
                retained.append(record["image_id"])
            db.execute("RELEASE rollback_image")
        removed["legacy_index"] = db.execute("DELETE FROM legacy_index WHERE batch_id = ?", (batch_id,)).rowcount
        report |= {"batch_id": batch_id, "status": "rolled_back", "removed": dict(removed),
                   "retained_image_ids": retained}
        db.execute("UPDATE import_batches SET status = 'rolled_back', report_json = ? WHERE id = ?",
                   (encode(report), batch_id))
        return report


@router.get("/imports")
def list_batches(request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    with database(request) as db:
        rows = db.execute("SELECT * FROM import_batches ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
        return {"items": [batch_detail(row) for row in rows]}


@router.get("/imports/{batch_id}")
def show_batch(batch_id: str, request: Request):
    with database(request) as db:
        return batch_detail(batch_row(db, batch_id))


@router.get("/legacy-index")
def search_legacy(request: Request, q: str = "", source: str = "",
                  limit: Annotated[int, Query(ge=1, le=200)] = 50):
    with database(request) as db:
        rows = db.execute("""
            SELECT source, rel_path, sha256, asset_sha, preview_sha, note FROM legacy_index
            WHERE (? = '' OR source = ?)
              AND (? = '' OR instr(lower(rel_path), lower(?)) OR instr(lower(source), lower(?))
                          OR instr(lower(note), lower(?)))
            ORDER BY source, rel_path LIMIT ?
        """, (source, source, q, q, q, q, limit))
        return {"items": [dict(row) for row in rows]}
