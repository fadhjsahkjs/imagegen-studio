"""Consistent SQLite and immutable object snapshots, with isolated verification."""

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, NonNegativeInt

from .migration import file_sha, read_source_path
from .seeds import SHA
from .server.common import now
from .server.images import image_lineage
from .server.runs import revision_detail

DB = "db/studio.sqlite"
MANIFEST = "backup_manifest.json"


class ObjectEntry(BaseModel):
    sha256: SHA
    rel_path: str
    bytes: NonNegativeInt


class BackupManifest(BaseModel):
    schema_version: Literal[1]
    snapshot_at: str
    db_sha256: SHA
    objects: list[ObjectEntry]
    pending_reconciliation_runs: list[dict]
    git_bundle_sha256: SHA | None = None


class BackupVerificationError(ValueError):
    def __init__(self, message, **details):
        self.details = details
        super().__init__(message + (f" {json.dumps(details, ensure_ascii=False)}" if details else ""))


def require_empty(path):
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise BackupVerificationError("快照或恢复目标必须为空目录", directory=str(path))


@contextmanager
def publish_directory(source, target):
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise BackupVerificationError("来源和目标必须是相互独立的目录")
    require_empty(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".studio-backup-", dir=target.parent) as temporary:
        stage = Path(temporary) / "data"
        stage.mkdir()
        yield stage
        # rmdir fails if another process populated the destination during verification.
        if target.exists():
            target.rmdir()
        stage.rename(target)


def readonly(path, *, immutable=False):
    connection = sqlite3.connect(path.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else ""),
                                 timeout=5, uri=True)
    connection.row_factory = sqlite3.Row
    return closing(connection)


def pending_runs(db):
    return [dict(row) for row in db.execute("""
        SELECT r.id AS run_id, r.status, r.revision_id, b.slot_id, r.model_key, r.endpoint, r.created_at,
            r.submitted_at, r.sent_at, r.next_attempt_at,
            (SELECT a.cpa_request_id FROM attempts a WHERE a.run_id = r.id ORDER BY a.ordinal DESC LIMIT 1)
                AS cpa_request_id
        FROM runs r JOIN revisions v ON v.id = r.revision_id JOIN branches b ON b.id = v.branch_id
        WHERE r.status IN ('queued', 'sent') ORDER BY r.created_at, r.id
    """)]


def object_inventory(db):
    return [ObjectEntry(**dict(row)) for row in db.execute("SELECT sha256, rel_path, bytes FROM assets ORDER BY sha256")]


def copy_objects(source, target, objects):
    missing_objects, corrupt_objects = [], []
    for entry in objects:
        sha = entry.sha256
        canonical = f"objects/{sha[:2]}/{sha[2:]}"
        if entry.rel_path != canonical:
            corrupt_objects.append(entry.model_dump() | {"reason": "noncanonical_path"})
            continue
        try:
            original = read_source_path(source, canonical)
        except FileNotFoundError:
            missing_objects.append(entry.model_dump() | {"reason": "missing_file"})
            continue
        except (OSError, ValueError):
            corrupt_objects.append(entry.model_dump() | {"reason": "unreadable_object"})
            continue
        destination = target / canonical
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)
        actual_bytes = destination.stat().st_size
        actual_sha = file_sha(destination)
        if actual_bytes != entry.bytes or actual_sha != sha:
            corrupt_objects.append(entry.model_dump() | {
                "reason": "sha256_mismatch" if actual_sha != sha else "size_mismatch",
                "actual_sha256": actual_sha, "actual_bytes": actual_bytes,
            })
    if missing_objects or corrupt_objects:
        raise BackupVerificationError("对象文件校验失败", missing_objects=missing_objects,
                                      corrupt_objects=corrupt_objects)


def create_snapshot(data_dir, snapshot_dir, *, git_repo_dir=None):
    source, target = Path(data_dir).resolve(), Path(snapshot_dir).resolve()
    with publish_directory(source, target) as stage:
        snapshot_db = stage / DB
        snapshot_db.parent.mkdir()
        (stage / "objects").mkdir()
        with readonly(source / DB) as source_conn, closing(sqlite3.connect(snapshot_db)) as dest_conn:
            source_conn.backup(dest_conn)
            dest_conn.execute("PRAGMA journal_mode = DELETE")
        with readonly(snapshot_db, immutable=True) as saved_db:
            objects = object_inventory(saved_db)
            pending = pending_runs(saved_db)
        manifest = BackupManifest(schema_version=1, snapshot_at=now(), db_sha256=file_sha(snapshot_db),
                                  objects=objects, pending_reconciliation_runs=pending)
        copy_objects(source, stage, objects)
        if git_repo_dir is not None:
            bundle = stage / "repo.bundle"
            subprocess.run(["git", "-C", str(Path(git_repo_dir).resolve()), "bundle", "create",
                            str(bundle), "--all"], check=True)
            manifest.git_bundle_sha256 = file_sha(bundle)
        (stage / MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return manifest.model_dump(mode="json")


def check_inventory(declared, actual):
    indexed = {entry.sha256: entry for entry in declared}
    database = {entry.sha256: entry for entry in actual}
    differences = [entry.model_dump() | {"reason": "manifest_metadata_mismatch"}
                   for sha, entry in database.items() if sha in indexed and indexed[sha] != entry]
    differences.extend(indexed[sha].model_dump() | {"reason": "unknown_manifest_object"}
                       for sha in sorted(indexed.keys() - database.keys()))
    missing = [database[sha].model_dump() | {"reason": "missing_manifest_object"}
               for sha in sorted(database.keys() - indexed.keys())]
    if missing or differences or len(declared) != len(indexed):
        raise BackupVerificationError("清单对象与数据库 assets 不一致", missing_objects=missing,
                                      corrupt_objects=differences, duplicate_entries=len(declared) - len(indexed))


def final_provenance(db, slot_id, image_id):
    lineage = image_lineage(db, image_id)
    image_ids, revision_ids = set(), set()
    nodes = [lineage]
    while nodes:
        node = nodes.pop()
        image_ids.add(node["image"]["id"])
        if "revision" in node:
            revision_ids.add(node["revision"]["id"])
        nodes.extend(item["lineage"] for item in node.get("inputs", []) if item["lineage"])
    revisions = {}
    for revision_id in sorted(revision_ids):
        while revision_id is not None and revision_id not in revisions:
            revision = revision_detail(db, revision_id)
            revisions[revision_id] = revision
            revision_id = revision["parent_id"]
    image_ids.update(row[0] for row in db.execute("""SELECT i.id FROM images i JOIN runs r ON r.id = i.run_id
        WHERE r.revision_id IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(revisions)),)))
    annotations = dict(db.execute("""SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE resolved_at IS NULL) AS unresolved
        FROM annotations WHERE image_id IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(image_ids)),)).fetchone())
    return {"slot_id": slot_id, "final_image_id": image_id, "sha256": lineage["image"]["asset_sha"],
            "lineage": lineage, "revisions": list(revisions.values()), "annotations": annotations}


def restore_and_verify(snapshot_dir, restore_data_dir):
    source, target = Path(snapshot_dir).resolve(), Path(restore_data_dir).resolve()
    with publish_directory(source, target) as stage:
        for name in ("db", "objects", "thumbs", "staging"):
            (stage / name).mkdir()
        try:
            manifest = BackupManifest.model_validate_json(read_source_path(source, MANIFEST).read_bytes(), strict=True)
            shutil.copyfile(read_source_path(source, DB), stage / DB)
        except (OSError, ValueError) as error:
            raise BackupVerificationError("无法读取快照数据库或清单", error=str(error)) from error
        if file_sha(stage / DB) != manifest.db_sha256:
            raise BackupVerificationError("快照数据库 SHA-256 不匹配", rel_path=DB)
        with readonly(stage / DB, immutable=True) as restored:
            integrity = [row[0] for row in restored.execute("PRAGMA integrity_check")]
            foreign_keys = [list(row) for row in restored.execute("PRAGMA foreign_key_check")]
            if integrity != ["ok"] or foreign_keys:
                raise BackupVerificationError("SQLite 完整性校验失败", integrity_check=integrity,
                                              foreign_key_check=foreign_keys)
            objects = object_inventory(restored)
            check_inventory(manifest.objects, objects)
            copy_objects(source, stage, objects)
            pending = pending_runs(restored)
            if pending != manifest.pending_reconciliation_runs:
                raise BackupVerificationError("快照待核对运行清单与数据库不符")
            finals = [final_provenance(restored, row["id"], row["final_image_id"]) for row in restored.execute(
                "SELECT id, final_image_id FROM slots WHERE final_image_id IS NOT NULL ORDER BY id"
            )]
        if manifest.git_bundle_sha256:
            bundle = stage / "repo.bundle"
            try:
                shutil.copyfile(read_source_path(source, "repo.bundle"), bundle)
            except (OSError, ValueError) as error:
                raise BackupVerificationError("快照缺少 Git bundle") from error
            if file_sha(bundle) != manifest.git_bundle_sha256:
                raise BackupVerificationError("Git bundle SHA-256 不匹配")
        (stage / MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "integrity_check": integrity[0], "foreign_key_check": foreign_keys,
            "verified_objects": len(objects), "finals": finals, "pending_reconciliation_runs": pending,
            "snapshot_at": manifest.snapshot_at}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("data_dir", type=Path)
    snapshot.add_argument("snapshot_dir", type=Path)
    snapshot.add_argument("--git-repo-dir", type=Path)
    restore = commands.add_parser("restore-verify")
    restore.add_argument("snapshot_dir", type=Path)
    restore.add_argument("restore_data_dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "snapshot":
            result = create_snapshot(args.data_dir, args.snapshot_dir, git_repo_dir=args.git_repo_dir)
        else:
            result = restore_and_verify(args.snapshot_dir, args.restore_data_dir)
    except (OSError, sqlite3.Error, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"{error}\n")
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
