import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import httpx
import pytest
import uvicorn
from imagegen_studio import __version__
from click.testing import CliRunner
from PIL import Image

from imagegen_studio.cli.main import cli
from imagegen_studio.config import Settings
from imagegen_studio.db import migrator
from imagegen_studio.db.connection import connect
from imagegen_studio.fake_gateway import running_gateway
from imagegen_studio.git_sync import session_start_sync
from imagegen_studio.seeds import SeedError, load_seed
from imagegen_studio.server.app import create_app

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "fixtures" / "seeds" / "luna_veil_sample"
GENERATIONS = "/v1/images/generations"
EDITS = "/v1/images/edits"


@contextmanager
def studio_client(settings: Settings):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(create_app(settings), lifespan="on", log_level="warning", ws="none")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            pause = Event()
            while not server.started and thread.is_alive() and monotonic() < deadline:
                pause.wait(0.01)
            assert server.started, "The local Studio server failed to start"
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "The local Studio server failed to shut down"


def test_server_initializes_storage_and_recovers_only_sent_runs(tmp_path):
    settings = Settings(data_dir=tmp_path / "studio")
    with studio_client(settings) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {
            "ok": True, "version": __version__, "schema_version": 5, "journal_mode": "wal",
            "foreign_keys": 1, "recovered_sent_runs": 0, "scheduler_enabled": False,
        }
        assert settings.db_path.is_file()
        assert all((settings.data_dir / folder).is_dir() for folder in ("objects", "thumbs", "staging"))

    with closing(connect(settings.db_path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        ledger = [tuple(row) for row in db.execute("SELECT * FROM schema_migrations")]
        db.executescript("""
            INSERT INTO projects (id, name) VALUES ('p', 'Project');
            INSERT INTO subjects (id, project_id, name) VALUES ('sub', 'p', 'Subject');
            INSERT INTO directions (id, subject_id, name) VALUES ('d', 'sub', 'Direction');
            INSERT INTO slots (id, direction_id, name) VALUES ('s', 'd', 'Slot');
            INSERT INTO branches (id, slot_id, name) VALUES ('b', 's', 'main');
            INSERT INTO revisions (id, branch_id, seq, author, intent, change_note, prompt)
                VALUES ('r', 'b', 1, 'acceptance', 'test', 'initial', 'moonlight');
            UPDATE branches SET head_revision_id = 'r' WHERE id = 'b';
            INSERT INTO requests (id, type, slot_id, revision_id) VALUES ('q', 'generate', 's', 'r');
        """)
        literal = json.dumps({
            "endpoint": GENERATIONS, "encoding": "json",
            "body": {"model": "sample", "prompt": "moonlight", "n": 1},
        })
        insert_run = """
            INSERT INTO runs
                (id, revision_id, request_id, literal_json, literal_hash, endpoint, model_key,
                 expected_count, status, next_attempt_at, sent_at)
            VALUES (?, 'r', ?, ?, ?, ?, 'sample', 1, ?, ?, ?)
        """
        args = (literal, hashlib.sha256(literal.encode()).hexdigest(), GENERATIONS)
        db.execute(insert_run, ("was-sent", "q", *args, "sent", None, "2026-01-01T00:00:00Z"))
        db.execute(insert_run, ("was-queued", None, *args, "queued", "2026-01-02T00:00:00Z", None))
        db.execute("UPDATE runs SET expected_count = NULL WHERE id = 'was-queued'")
        with pytest.raises(sqlite3.IntegrityError, match="expected_count"):
            db.execute("UPDATE runs SET expected_count = 0 WHERE id = 'was-queued'")
        with pytest.raises(sqlite3.IntegrityError, match=r"runs\.request_id"):
            db.execute(insert_run, ("duplicate-request", "q", *args, "queued", None, None))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("INSERT INTO subjects (id, project_id, name) VALUES ('bad', 'missing', 'bad')")

    with studio_client(settings) as client:
        health = client.get("/api/v1/health").json()
        assert health["schema_version"] == 5
        assert health["recovered_sent_runs"] == 1
        with closing(connect(settings.db_path)) as db:
            records = {row["id"]: row for row in db.execute("SELECT * FROM runs")}
            assert records["was-sent"]["status"] == "unknown"
            assert records["was-sent"]["stop_reason"] == "server_restarted_while_sent"
            assert records["was-sent"]["sent_at"] == "2026-01-01T00:00:00Z"
            assert records["was-sent"]["finished_at"] is not None
            assert records["was-queued"]["status"] == "queued"
            assert records["was-queued"]["expected_count"] is None
            assert records["was-queued"]["stop_reason"] is None
            assert records["was-queued"]["next_attempt_at"] == "2026-01-02T00:00:00Z"
            assert [tuple(row) for row in db.execute("SELECT * FROM schema_migrations")] == ledger
            assert not db.execute("PRAGMA foreign_key_check").fetchall()

    with studio_client(settings) as client:
        assert client.get("/api/v1/health").json()["recovered_sent_runs"] == 0


def test_nullable_json_checks_allow_sql_null(tmp_path):
    path = tmp_path / "studio.sqlite"
    assert migrator.migrate(path) == 5
    nullable_checks = set()
    with closing(connect(path)) as db:
        for table, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"):
            columns = db.execute("SELECT * FROM pragma_table_info(?)", (table,))
            required = {column["name"] for column in columns if column["notnull"]}
            for check in re.finditer(r"\bjson_valid\s*\(\s*(\w+)\s*\)", sql, re.IGNORECASE):
                column = check[1]
                if column not in required:
                    guard = rf"\bCHECK\s*\(\s*{column}\s+IS\s+NULL\s+OR\s*$"
                    assert re.search(guard, sql[:check.start()], re.IGNORECASE), (table, column, sql)
                    nullable_checks.add((table, column))
    assert {
        ("assets", "face_roi_json"),
        ("revisions", "base_literal_json"),
        ("attempts", "response_archive_json"),
        ("attempts", "usage_json"),
        ("operations", "report_json"),
        ("import_batches", "report_json"),
        ("import_records", "evidence_json"),
    } <= nullable_checks


def migrate_with_historical_package(path, tmp_path, monkeypatch, version):
    package = tmp_path / "historical-package"
    migrations = package / "migrations"
    migrations.mkdir(parents=True)
    for script in sorted((ROOT / "src/imagegen_studio/db/migrations").glob("*.sql"))[:version]:
        sql = script.read_text(encoding="utf-8")
        if script.name == "0003_import_metadata.sql":
            # Reproduce the constraint already installed on version 3 databases.
            sql = sql.replace("report_json IS NULL OR json_valid(report_json)", "json_valid(report_json)")
        (migrations / script.name).write_text(sql, encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(migrator, "files", lambda _: package)
        assert migrator.migrate(path) == version


@pytest.fixture
def version_three_library(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "studio", user_token="local-test-token", disable_scheduler=True)
    settings.db_path.parent.mkdir(parents=True)
    migrate_with_historical_package(settings.db_path, tmp_path, monkeypatch, 3)
    with closing(connect(settings.db_path)) as db:
        assets = []
        for source in sorted((SAMPLE / "images").glob("*.png"))[:6]:
            data = source.read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            relative = f"objects/{sha[:2]}/{sha[2:]}"
            target = settings.data_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            db.execute("""INSERT INTO assets (sha256, bytes, mime, width, height, rel_path, ext)
                VALUES (?, ?, 'image/png', 256, 256, ?, '.png')""", (sha, len(data), relative))
            assets.append(sha)
        literal = json.dumps({"endpoint": GENERATIONS, "encoding": "json",
                              "body": {"model": "sample", "prompt": "moonlight", "n": 1}})
        db.executescript("""
            INSERT INTO projects (id, name) VALUES ('p', 'Project');
            INSERT INTO subjects (id, project_id, name) VALUES ('sub', 'p', 'Subject');
            INSERT INTO directions (id, subject_id, name) VALUES ('d', 'sub', 'Direction');
            INSERT INTO slots (id, direction_id, name) VALUES ('s', 'd', 'Slot');
            INSERT INTO branches (id, slot_id, name) VALUES ('b', 's', 'main');
        """)
        db.executemany("""INSERT INTO revisions
            (rowid, id, branch_id, seq, parent_id, author, intent, change_note, prompt, base_literal_json, binding_status)
            VALUES (?, ?, 'b', ?, ?, 'user', 'illustration', 'moon phase', 'moonlight', ?, 'bound')""",
            [(7, "r1", 1, None, literal), (22, "r2", 2, "r1", literal)])
        db.executescript("""
            UPDATE branches SET head_revision_id = 'r2' WHERE id = 'b';
            INSERT INTO requests (id, type, slot_id, revision_id) VALUES ('q', 'generate', 's', 'r2');
        """)
        args = (literal, hashlib.sha256(literal.encode()).hexdigest(), GENERATIONS)
        db.executemany("""INSERT INTO runs
            (id, revision_id, request_id, literal_json, literal_hash, endpoint, model_key, expected_count, status)
            VALUES (?, ?, ?, ?, ?, ?, 'sample', 1, ?)""",
            [("generated", "r1", None, *args, "succeeded"), ("draft", "r2", "q", *args, "draft")])
        db.executescript("""
            INSERT INTO attempts (rowid, run_id, ordinal, request_archive_json, response_archive_json,
                status_code, elapsed_ms, usage_json, policy_snapshot_json)
                VALUES (14, 'generated', 0, '{}', '{"data":[1]}', 200, 120, '{"images":1}', '{}');
            INSERT INTO operations (rowid, id, slot_id, kind, status, report_json, author)
                VALUES (17, 'edit', 's', 'retouch', 'succeeded', '{"tool":"editor"}', 'user');
            INSERT INTO import_batches (rowid, id, source, manifest_sha, status, report_json)
                VALUES (23, 'batch', 'archive', 'manifest', 'applied', '{"images":1}');
        """)
        db.execute("INSERT INTO revision_refs VALUES ('r2', 0, ?, 'reference', 'Retain lighting')", (assets[0],))
        db.execute("""INSERT INTO images (id, slot_id, asset_sha, run_id, origin, import_branch_id)
            VALUES ('original', 's', ?, 'generated', 'generated', 'b')""", (assets[0],))
        db.execute("""INSERT INTO images (id, slot_id, asset_sha, operation_id, origin)
            VALUES ('derived', 's', ?, 'edit', 'derived')""", (assets[1],))
        db.execute("INSERT INTO operation_inputs VALUES ('edit', 0, ?, 'original', 'source')", (assets[0],))
        db.execute("""INSERT INTO import_records
            (id, batch_id, source, source_key, asset_sha, image_id, evidence_json, entity_kind, entity_id)
            VALUES (42, 'batch', 'archive', 'original.png', ?, 'original', '{"legacy":true}', 'image', 'original')""",
            (assets[0],))
        db.execute("""INSERT INTO legacy_index (batch_id, source, rel_path, asset_sha, preview_sha)
            VALUES ('batch', 'archive', 'original.png', ?, ?)""", (assets[0], assets[2]))
        db.executescript("""
            UPDATE slots SET final_image_id = 'derived' WHERE id = 's';
            INSERT INTO slot_final_history (slot_id, image_id, author, import_batch_id)
                VALUES ('s', 'derived', 'user', 'batch');
        """)
    return settings, assets


def test_version_three_upgrade_preserves_library_and_allows_nullable_writes(version_three_library):
    settings, assets = version_three_library
    index_sql = "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' ORDER BY name"
    with closing(connect(settings.db_path)) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        old_rows = {table: db.execute(f'SELECT rowid, * FROM "{table}" ORDER BY rowid').fetchall()
                    for table in tables}
        old_fks = {table: db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)).fetchall()
                   for table in tables}
        old_indexes = db.execute(index_sql).fetchall()
        old_objects = {row[0]: (settings.data_dir / row[0]).read_bytes()
                       for row in db.execute("SELECT rel_path FROM assets")}
        assert [row["version"] for row in old_rows["schema_migrations"]] == [1, 2, 3]
        assert len(old_objects) == 6
        assert not db.execute("PRAGMA foreign_key_check").fetchall()

    assert migrator.migrate(settings.db_path) == 5
    with closing(connect(settings.db_path)) as db:
        actual_tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        assert sorted(actual_tables) == sorted([*tables, "handoff_notes"])
        for table, previous in old_rows.items():
            actual = db.execute(f'SELECT rowid, * FROM "{table}" ORDER BY rowid').fetchall()
            if table == "schema_migrations":
                newest = actual.pop()
                assert (newest["version"], newest["name"]) == (5, "0005_conversation.sql")
                migration = actual.pop()
                assert (migration["version"], migration["name"]) == (4, "0004_nullable_json_checks.sql")
            new_fields = {"revisions": ["agent_model"], "runs": ["submitted_by", "agent_model"],
                          "review_sets": ["agent_model"], "annotations": ["agent_model", "note_source"]}
            assert [dict(r) for r in actual] == [
                dict(r) | dict.fromkeys(new_fields.get(table, [])) for r in previous
            ], table
            assert db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)).fetchall() == old_fks[table]
        indexes = db.execute(index_sql).fetchall()
        assert [row for row in indexes if row["tbl_name"] != "handoff_notes"] == old_indexes
        assert any(row["name"] == "handoff_by_slot" for row in indexes)
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert {path: (settings.data_dir / path).read_bytes() for path in old_objects} == old_objects

    with studio_client(settings) as client:
        response = client.post("/api/v1/operations/import", json={
            "slot_id": "s", "kind": "retouch", "output_asset_sha": assets[3],
            "inputs": [{"asset_sha": assets[0], "image_id": "original"}],
        }, headers={"Authorization": f"Bearer {settings.user_token}"})
        assert response.status_code == 201, response.text
        imported = response.json()
        assert imported["image"]["asset_sha"] == assets[3]
        assert imported["final_image_id"] == "derived"

    with closing(connect(settings.db_path)) as db:
        operation = db.execute("SELECT report_json FROM operations WHERE id = ?",
                               (imported["operation_id"],)).fetchone()
        assert tuple(operation) == (None,)
        db.executescript("""
            INSERT INTO attempts (run_id, ordinal, request_archive_json, policy_snapshot_json)
                VALUES ('draft', 0, '{}', '{}');
            INSERT INTO revisions (id, branch_id, seq, parent_id, author, intent, change_note, prompt)
                VALUES ('r3', 'b', 3, 'r2', 'agent', 'illustration', 'review', 'moonlight');
            INSERT INTO import_batches (id, source, manifest_sha) VALUES ('pending', 'archive', 'new');
            INSERT INTO import_records (batch_id, source, source_key) VALUES ('pending', 'archive', 'pending.png');
        """)
        attempt = db.execute("SELECT response_archive_json, usage_json FROM attempts WHERE run_id = 'draft'").fetchone()
        assert tuple(attempt) == (None, None)
        assert db.execute("SELECT base_literal_json FROM revisions WHERE id = 'r3'").fetchone()[0] is None
        assert db.execute("SELECT report_json FROM import_batches WHERE id = 'pending'").fetchone()[0] is None
        assert db.execute("SELECT evidence_json FROM import_records WHERE batch_id = 'pending'").fetchone()[0] is None
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.execute("UPDATE revisions SET base_literal_json = 'invalid JSON' WHERE id = 'r3'")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_version_two_upgrade_keeps_existing_import_batch(tmp_path, monkeypatch):
    path = tmp_path / "studio.sqlite"
    migrate_with_historical_package(path, tmp_path, monkeypatch, 2)
    with closing(connect(path)) as db:
        db.execute("INSERT INTO import_batches (id, source, manifest_sha) VALUES ('batch', 'archive', 'manifest')")
    assert migrator.migrate(path) == 5
    with closing(connect(path)) as db:
        assert tuple(db.execute("SELECT id, source, manifest_sha, report_json FROM import_batches").fetchone()) == (
            "batch", "archive", "manifest", None,
        )


def test_migration_rolls_back_on_foreign_key_violation(version_three_library):
    settings, _ = version_three_library
    with closing(connect(settings.db_path)) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("UPDATE import_records SET batch_id = 'missing' WHERE id = 42")
        old_schema = db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()

    with pytest.raises(sqlite3.IntegrityError, match="Foreign key check failed: import_records"):
        migrator.migrate(settings.db_path)

    with closing(connect(settings.db_path)) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3
        assert db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall() == old_schema
        assert db.execute("SELECT batch_id FROM import_records WHERE id = 42").fetchone()[0] == "missing"
        db.execute("UPDATE import_records SET batch_id = 'batch' WHERE id = 42")
    assert migrator.migrate(settings.db_path) == 5


def test_settings_cli_and_authentication(tmp_path):
    settings = Settings.from_env({
        "STUDIO_DATA_DIR": str(tmp_path / "unused"),
        "STUDIO_CPA_ORIGIN": "http://127.0.0.1:1/",
        "STUDIO_CPA_API_KEY": "local-cpa-test-key",
        "STUDIO_USER_TOKEN": "local-user-test-token",
        "STUDIO_AGENT_TOKEN": "local-agent-test-token",
        "STUDIO_MODEL_POLICIES": '{"model-x":{"concurrency":2,"retry_whitelist":["rate_limit"]}}',
    }, data_dir=tmp_path / "studio")
    assert settings.cpa_origin == "http://127.0.0.1:1"
    assert settings.default_model_policy.concurrency == 4
    assert settings.max_concurrency == 6
    assert settings.default_model_policy.max_retries == 0
    assert settings.model_policies["model-x"].concurrency == 2
    assert settings.model_policies["model-x"].max_retries == 0
    assert settings.model_policies["model-x"].retry_whitelist == ("rate_limit",)
    assert "local-cpa-test-key" not in repr(settings)
    with studio_client(settings) as client:
        assert not (tmp_path / "unused").exists()
        assert client.get("/api/v1/health").status_code == 200
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
            denied = client.get("/api/v1/session", headers=headers)
            assert denied.status_code == 401
            assert denied.headers["www-authenticate"] == "Bearer"
        for kind, token in (("user", settings.user_token), ("agent", settings.agent_token)):
            response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            assert response.json() == {"ok": True, "actor_kind": kind}
        for path in ("/openapi.json", "/docs", "/redoc"):
            assert client.get(path).status_code == 404

    result = CliRunner().invoke(cli, ["--json", "--version"])
    assert result.exit_code == 0
    assert json.loads(result.output) == {"ok": True, "data": {"version": __version__}}
    result = CliRunner().invoke(cli, ["--json"])
    assert result.exit_code == 0
    assert __version__ in json.loads(result.output)["data"]["message"]


@pytest.fixture
def gateway(tmp_path):
    with running_gateway(tmp_path / "cpa") as base_url:
        with httpx.Client(base_url=base_url, trust_env=False, timeout=5) as client:
            yield client


def configure(client: httpx.Client, **scenario) -> None:
    result = client.post("/__fake/scenario", json=scenario)
    assert result.status_code == 200, result.text


def request_log(client: httpx.Client) -> list[dict]:
    response = client.get("/__fake/requests")
    response.raise_for_status()
    return response.json()["requests"]


def assert_png(content: bytes) -> None:
    with Image.open(BytesIO(content)) as image:
        assert image.format == "PNG" and image.size == (2, 2)
        image.load()


def test_gateway_b64_and_url_over_real_tcp(gateway, tmp_path):
    configure(gateway, queue=["b64", "url"])
    payload = {"prompt": "抬手，露出双眼。", "model": "fake-model", "size": "256x256", "n": 2}
    encoded = gateway.post(GENERATIONS, json=payload, headers={"Authorization": "Bearer fake-cpa-key"})
    assert encoded.status_code == 200
    assert len(encoded.json()["data"]) == 2
    for item in encoded.json()["data"]:
        assert_png(base64.b64decode(item["b64_json"], validate=True))
    assert encoded.json()["usage"] == {"input_tokens": 4, "output_tokens": 8, "total_tokens": 12}
    linked = gateway.post(GENERATIONS, json=payload | {"n": 1})
    assert linked.status_code == 200
    assert linked.json()["usage"] == encoded.json()["usage"]
    url = linked.json()["data"][0]["url"]
    assert url.startswith(str(gateway.base_url).rstrip("/") + "/downloads/")
    with httpx.Client(trust_env=False, timeout=5) as download_client:
        downloaded = download_client.get(url)
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "image/png"
    assert_png(downloaded.content)
    logs = request_log(gateway)
    assert [row["scenario"] for row in logs] == ["b64", "url"]
    assert [row["path"] for row in logs] == [GENERATIONS, GENERATIONS]
    assert [row["json"] for row in logs] == [payload, payload | {"n": 1}]
    assert logs[0]["has_authorization"] is True
    assert logs[1]["has_authorization"] is False
    assert "fake-cpa-key" not in (tmp_path / "cpa" / "requests.jsonl").read_text(encoding="utf-8")
    assert [row["request_id"] for row in logs] == [encoded.headers["x-request-id"], linked.headers["x-request-id"]]
    assert logs[0]["request_id"] != logs[1]["request_id"]
    downloads = gateway.get("/__fake/downloads").json()["downloads"]
    assert downloads == [{
        "token": url.rsplit("/", 1)[1], "has_authorization": False, "has_cookie": False, "behavior": "ok",
    }]
    # Calibrate the log independently so a constant False for either header fails.
    gateway.get(url, headers={"Authorization": "Bearer fake-cpa-key", "Cookie": "fake=test"})
    tagged = gateway.get("/__fake/downloads").json()["downloads"][-1]
    assert tagged["has_authorization"] is True and tagged["has_cookie"] is True


def test_gateway_slow_request_leaves_other_connections_responsive(gateway):
    configure(gateway, by_model={"slow-test": {"kind": "slow", "delay_seconds": 2}})
    with ThreadPoolExecutor(max_workers=2) as pool:
        started = monotonic()
        slow = pool.submit(gateway.post, GENERATIONS, json={"model": "slow-test", "prompt": "slow"})
        poll_until = monotonic() + 1.5
        pause = Event()
        while not request_log(gateway) and monotonic() < poll_until:
            pause.wait(0.02)
        assert [entry["scenario"] for entry in request_log(gateway)] == ["slow"]
        second = pool.submit(gateway.post, GENERATIONS, json={"model": "slow-test", "prompt": "second"})
        fast = gateway.post(GENERATIONS, json={"model": "other", "prompt": "fast"})
        assert fast.status_code == 200
        assert not slow.done()
        completed = slow.result(timeout=5)
        assert completed.status_code == 200
        assert monotonic() - started >= 2
        assert_png(base64.b64decode(completed.json()["data"][0]["b64_json"], validate=True))
        assert second.result(timeout=5).status_code == 200
    snapshot = gateway.get("/__fake/requests").json()
    assert sorted(row["scenario"] for row in snapshot["requests"]) == ["b64", "slow", "slow"]
    assert any(row["in_flight_at_receive"] >= 2 for row in snapshot["requests"] if row["scenario"] == "slow")
    assert snapshot["max_in_flight"] >= 2
    assert gateway.post("/__fake/reset").json() == {"ok": True}
    assert gateway.get("/__fake/requests").json() == {"requests": [], "max_in_flight": 0}
    assert gateway.post(GENERATIONS, json={"prompt": "after reset"}).status_code == 200
    assert request_log(gateway)[0]["in_flight_at_receive"] == 1


def test_gateway_multipart_disconnect_after_durable_full_receive(gateway, tmp_path):
    anchor = (SAMPLE / "images" / "locked-anchor.png").read_bytes()
    pose = (SAMPLE / "images" / "hand-pose.png").read_bytes()
    prompt = "第一张锁脸。\r\n第二张只参考姿势。"
    transmitted = [
        ("model", (None, "test-image")),
        ("image[]", ("anchor.png", anchor, "image/png")),
        ("prompt", (None, prompt)),
        ("image[]", ("pose.png", pose, "image/png")),
        ("size", (None, "256x256")),
        ("detail", (None, "前景")),
        ("detail", (None, "背景")),
    ]
    with pytest.raises(httpx.RemoteProtocolError) as disconnected:
        gateway.post(EDITS, files=transmitted, headers={"X-Fake-Scenario": "disconnect_after_receive"})
    assert not hasattr(disconnected.value, "response")
    logs = request_log(gateway)
    assert len(logs) == 1
    record = logs[0]
    assert record["method"] == "POST" and record["path"] == EDITS
    assert record["scenario"] == "disconnect_after_receive"
    assert record["content_type"].startswith("multipart/form-data; boundary=")
    assert record["size_bytes"] > len(anchor) + len(pose)
    assert record["parts"] == [
        {"name": "model", "value": "test-image"},
        {"name": "image[]", "filename": "anchor.png", "content_type": "image/png",
         "sha256": hashlib.sha256(anchor).hexdigest(), "size_bytes": len(anchor)},
        {"name": "prompt", "value": prompt},
        {"name": "image[]", "filename": "pose.png", "content_type": "image/png",
         "sha256": hashlib.sha256(pose).hexdigest(), "size_bytes": len(pose)},
        {"name": "size", "value": "256x256"},
        {"name": "detail", "value": "前景"},
        {"name": "detail", "value": "背景"},
    ]
    durable = (tmp_path / "cpa" / "requests.jsonl").read_text(encoding="utf-8")
    assert [json.loads(line) for line in durable.splitlines()] == logs


def test_gateway_accepts_chunked_multipart_and_preserves_text(gateway):
    image = (SAMPLE / "images" / "hand-pose.png").read_bytes()
    chunks = iter([
        b'--fake-boundary\r\nContent-Disposition: form-data; name="model"\r\n\r\nmock\r\n',
        b'--fake-boundary\r\nContent-Disposition: form-data; name="prompt"\r\n\r\n',
        "画面\u2028留白".encode(),
        b'\r\n--fake-boundary\r\nContent-Disposition: form-data; name="image[]"; filename="pose.png"\r\n',
        b"Content-Type: image/png\r\n\r\n",
        image,
        b"\r\n--fake-boundary--\r\n",
    ])
    response = gateway.post(EDITS, content=chunks, headers={
        "Content-Type": "multipart/form-data; boundary=fake-boundary",
    })
    assert response.status_code == 200
    assert request_log(gateway)[0]["parts"] == [
        {"name": "model", "value": "mock"},
        {"name": "prompt", "value": "画面\u2028留白"},
        {"name": "image[]", "filename": "pose.png", "content_type": "image/png",
         "sha256": hashlib.sha256(image).hexdigest(), "size_bytes": len(image)},
    ]


@pytest.mark.parametrize(("scenario", "status", "code", "message", "retry_after"), [
    ({"kind": "rate_limit_429", "retry_after": 7}, 429, "rate_limit", "not accepted", "7"),
    ({"kind": "rate_limit_429", "stop_phrase": "submission outcome is unknown"},
     429, "rate_limit", "submission outcome is unknown", "2"),
    ({"kind": "rate_limit_429", "stop_phrase": "upstream request failed"},
     429, "rate_limit", "upstream request failed", "2"),
    ("invalid_size", 400, "invalid_size", "size is invalid", None),
    ("moderation_rejected", 400, "moderation_rejected", "content moderation", None),
    ({"kind": "moderation_rejected", "moderation_status": 403},
     403, "moderation_rejected", "content moderation", None),
])
def test_gateway_rejections(gateway, scenario, status, code, message, retry_after):
    configure(gateway, queue=[scenario])
    payload = {"model": "ordinary-test-model", "prompt": "keep the hands visible"}
    response = gateway.post(GENERATIONS, json=payload)
    assert response.status_code == status
    assert response.headers.get("Retry-After") == retry_after
    error = response.json()["error"]
    assert error["type"] == error["code"] == code
    assert error["accepted"] is False and message in error["message"]
    logs = request_log(gateway)
    assert len(logs) == 1
    assert logs[0]["scenario"] == (scenario if isinstance(scenario, str) else scenario["kind"])
    assert logs[0]["path"] == GENERATIONS and logs[0]["json"] == payload
    assert logs[0]["request_id"] == response.headers["x-request-id"]


@pytest.mark.parametrize("behavior", ["fail", "disconnect"])
def test_gateway_download_failure_composes_with_url(gateway, behavior):
    configure(gateway, by_model={"bad-download": {
        "kind": "slow", "delay_seconds": 0.01, "result": "url", "download": behavior,
    }})
    response = gateway.post(GENERATIONS, json={"model": "bad-download", "prompt": "still generated"})
    assert response.status_code == 200
    url = response.json()["data"][0]["url"]
    if behavior == "disconnect":
        with pytest.raises(httpx.RemoteProtocolError):
            gateway.get(url)
    else:
        assert gateway.get(url).status_code == 503
    assert len(request_log(gateway)) == 1
    downloads = gateway.get("/__fake/downloads").json()["downloads"]
    assert len(downloads) == 1 and downloads[0]["behavior"] == behavior
    assert gateway.post("/__fake/reset").json() == {"ok": True}
    assert not request_log(gateway)
    assert not gateway.get("/__fake/downloads").json()["downloads"]


def test_seed_loads_full_luna_history_and_real_pngs(tmp_path):
    seed_dir = tmp_path / "seed"
    shutil.copytree(SAMPLE, seed_dir)
    seed = load_seed(seed_dir)
    assert [branch.name for branch in seed.branches] == ["a", "b", "c"]
    assert 9 <= len(seed.runs) <= 12
    assert {run.literal.endpoint for run in seed.runs} == {GENERATIONS, EDITS}
    assert {run.literal.encoding for run in seed.runs} == {"json", "multipart"}
    assert len(seed.images) == len(seed.runs)
    assert {entry.path for entry in seed.files} == {
        file.relative_to(seed_dir).as_posix() for file in (seed_dir / "images").glob("*.png")
    }
    for entry in seed.files:
        data = (seed_dir / entry.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry.sha256
        with Image.open(BytesIO(data)) as image:
            assert image.format == "PNG" and image.size == (256, 256)
            image.load()
    revisions = {revision.id: revision for revision in seed.revisions}
    for revision in seed.revisions:
        chain = {revision.id}
        parent = revision.parent_id
        while parent is not None:
            assert parent not in chain and parent in revisions
            chain.add(parent)
            parent = revisions[parent].parent_id
    edit = next(run for run in seed.runs if run.literal.encoding == "multipart")
    parts = [part for part in edit.literal.parts if part.name == "image[]"]
    assert len(parts) == 2 and parts[0].asset_sha != parts[1].asset_sha
    assert [part.asset_sha for part in parts] == [
        ref.asset_sha for ref in revisions[edit.revision_id].refs
    ]
    assert seed.slots[0].final_image_id == "image-c3"
    assert any(anno.actor_kind == "user" and anno.image_id == "image-c3" for anno in seed.annotations)


@pytest.mark.parametrize(("mutation", "error"), [
    ("sha", "SHA-256 mismatch"),
    ("parent", "parent cycle"),
    ("order", "reference order"),
    ("missing", "missing reference"),
    ("field", "Invalid seed manifest"),
])
def test_seed_validator_rejects_corruption(tmp_path, mutation, error):
    seed = tmp_path / "seed"
    shutil.copytree(SAMPLE, seed)
    manifest_path = seed / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if mutation == "sha":
        target = seed / manifest["files"][0]["path"]
        data = target.read_bytes()
        target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif mutation == "parent":
        manifest["revisions"][0]["parent_id"] = "rev-c3"
    elif mutation == "order":
        parts = manifest["runs"][1]["literal"]["parts"]
        parts[2], parts[3] = parts[3], parts[2]
    elif mutation == "missing":
        manifest["revisions"][1]["refs"][0]["asset_sha"] = "f" * 64
    else:
        manifest["directions"][0]["status"] = "bogus"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeedError, match=error):
        load_seed(seed)


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, check=check, capture_output=True, timeout=10,
        encoding="utf-8", errors="replace",
    )


@pytest.fixture
def git_worktrees(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin, laptop, desktop = (tmp_path / name for name in ("origin.git", "laptop", "desktop"))
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(origin))
    git(origin, "config", "receive.denyNonFastForwards", "true")
    git(tmp_path, "clone", str(origin), str(laptop))
    git(laptop, "config", "user.name", "Laptop")
    git(laptop, "config", "user.email", "laptop@example.invalid")
    git(laptop, "config", "core.autocrlf", "false")
    relative = Path("agent-memory/claude/notes.md")
    (laptop / relative).parent.mkdir(parents=True)
    (laptop / relative).write_bytes("原始记忆\n".encode())
    git(laptop, "add", relative.as_posix())
    git(laptop, "commit", "-m", "initial memory")
    git(laptop, "push", "-u", "origin", "main")
    git(tmp_path, "clone", str(origin), str(desktop))
    git(desktop, "config", "user.name", "Desktop")
    git(desktop, "config", "user.email", "desktop@example.invalid")
    git(desktop, "config", "core.autocrlf", "false")
    return origin, laptop, desktop, relative


def _edit_memory(repo: Path, relative: Path, text: str) -> str:
    (repo / relative).write_bytes((text + "\n").encode())
    git(repo, "add", relative.as_posix())
    git(repo, "commit", "-m", text)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows PowerShell")
def test_windows_session_start_hook_syncs_explicit_repo(git_worktrees):
    _, laptop, desktop, relative = git_worktrees
    command = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(ROOT / "scripts" / "git_sync" / "session_start_sync.ps1"),
        "-RepoDir", str(desktop),
    ]

    def run_sync(*args: str) -> dict:
        result = subprocess.run([*command, *args], cwd=desktop.parent, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        response = json.loads(result.stdout.decode("utf-8"))
        assert isinstance(response, dict)
        return response

    synced = _edit_memory(laptop, relative, "钩子快进测试")
    git(laptop, "push")
    assert run_sync("-ClaudeHook")["systemMessage"].startswith("Git fast_forwarded · 已快进")
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == synced
    desktop_file = desktop / relative
    assert desktop_file.read_bytes() == "钩子快进测试\n".encode()

    upstream = _edit_memory(laptop, relative, "钩子收到的新提交")
    git(laptop, "push")
    local_content = "台式机未提交的修改\r\n".encode()
    desktop_file.write_bytes(local_content)
    assert run_sync("-ClaudeHook")["systemMessage"].startswith("Git dirty_worktree · 工作区")
    structured = run_sync()
    assert structured["status"] == "dirty_worktree" and structured["message"].startswith("工作区")
    assert desktop_file.read_bytes() == local_content
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == synced
    assert git(desktop, "rev-parse", "@{u}").stdout.strip() == upstream


def test_dual_machine_fast_forward_dirty_and_divergence(git_worktrees):
    origin, laptop, desktop, relative = git_worktrees
    newer = _edit_memory(laptop, relative, "笔记本第一次同步")
    git(laptop, "push")
    result = session_start_sync(desktop)
    assert result.status == "fast_forwarded" and (result.ahead, result.behind) == (0, 1)
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == newer
    assert (desktop / relative).read_text(encoding="utf-8") == "笔记本第一次同步\n"
    assert session_start_sync(desktop).status == "up_to_date"

    laptop_change = _edit_memory(laptop, relative, "笔记本第二次同步")
    git(laptop, "push")
    desktop_file = desktop / relative
    desktop_file.write_bytes("台式机未提交的意见\r\n".encode())
    before = desktop_file.read_bytes()
    result = session_start_sync(desktop)
    assert result.status == "dirty_worktree" and result.details
    assert desktop_file.read_bytes() == before
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == newer
    assert git(desktop, "rev-parse", "@{u}").stdout.strip() == laptop_change

    desktop_change = _edit_memory(desktop, relative, "台式机同一行的意见")
    rejected = git(desktop, "push", check=False)
    assert rejected.returncode != 0
    assert "non-fast-forward" in rejected.stderr or "fetch first" in rejected.stderr
    result = session_start_sync(desktop)
    assert result.status == "diverged" and (result.ahead, result.behind) == (1, 1)
    assert "git diff" in result.message
    assert any("台式机同一行的意见" in commit for commit in result.details)
    assert any("笔记本第二次同步" in commit for commit in result.details)
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == desktop_change
    assert git(origin, "rev-parse", "HEAD").stdout.strip() == laptop_change
    diff = git(desktop, "diff", "@{u}", "HEAD", "--", relative.as_posix()).stdout
    assert "-笔记本第二次同步" in diff and "+台式机同一行的意见" in diff
    assert git(desktop, "show", f"{laptop_change}:{relative.as_posix()}").stdout == "笔记本第二次同步\n"
    assert git(desktop, "show", f"{desktop_change}:{relative.as_posix()}").stdout == "台式机同一行的意见\n"
    assert git(desktop, "status", "--porcelain").stdout == ""


def test_dual_machine_other_non_mutating_states(git_worktrees):
    _, laptop, desktop, relative = git_worktrees
    upstream = _edit_memory(laptop, relative, "上游新提交")
    git(laptop, "push")
    head = git(desktop, "rev-parse", "HEAD").stdout.strip()
    untracked = desktop / "local.txt"
    untracked.write_bytes(b"keep")
    assert session_start_sync(desktop).status == "dirty_worktree"
    assert untracked.read_bytes() == b"keep"
    git(desktop, "add", "local.txt")
    assert session_start_sync(desktop).status == "dirty_worktree"
    assert git(desktop, "diff", "--cached", "--name-only").stdout == "local.txt\n"
    git(desktop, "restore", "--staged", "local.txt")
    untracked.unlink()
    git(desktop, "merge", "--no-ff", "--no-commit", upstream)
    assert session_start_sync(desktop).status == "operation_in_progress"
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == head
    git(desktop, "merge", "--abort")
    assert session_start_sync(desktop).status == "fast_forwarded"

    local = _edit_memory(desktop, relative, "本地领先")
    result = session_start_sync(desktop)
    assert result.status == "ahead" and (result.ahead, result.behind) == (1, 0)
    git(desktop, "branch", "--unset-upstream")
    assert session_start_sync(desktop).status == "no_upstream"
    git(desktop, "branch", "--set-upstream-to=origin/main")
    git(desktop, "remote", "set-url", "origin", str(desktop / "missing.git"))
    assert session_start_sync(desktop).status == "fetch_failed"
    assert git(desktop, "rev-parse", "HEAD").stdout.strip() == local
    assert (desktop / relative).read_text(encoding="utf-8") == "本地领先\n"
