"""Migration, consistent restore and the two-device demonstration over local TCP."""

import json
import shutil
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from time import sleep

import pytest
from PIL import Image

from imagegen_studio.backup import BackupVerificationError, create_snapshot, restore_and_verify
from imagegen_studio.db.connection import connect
from imagegen_studio.fake_gateway import server as fake_cpa
from imagegen_studio.migration import file_sha, scan_source
from test_m0_foundation import ROOT, SAMPLE, gateway, git, request_log
from test_m1_run import api, art, settings_for, workbench, write_recipe
from test_m2_collaboration import edit_recipe, user


def picture(root, name, color):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 96), color).save(path)
    return path


def source_fingerprint(root):
    return {path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.stat().st_size, file_sha(path))
            for path in root.rglob("*") if path.is_file()}


def save_manifest(path, manifest):
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def counts(settings):
    tables = ("projects", "subjects", "directions", "slots", "branches", "revisions", "runs", "images",
              "slot_final_history", "annotations", "legacy_index", "import_batches", "import_records", "assets")
    with closing(connect(settings.db_path)) as db:
        return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}


def test_scan_confirm_import_and_replay(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    monkeypatch.setenv("STUDIO_USER_TOKEN", settings.user_token)
    source = tmp_path / "source"
    shutil.copytree(SAMPLE, source / "露娜壁纸")
    kh = picture(source, "KH心盘-v2/合成/旧成品.png", "teal")
    picture(source, "露娜壁纸/掀头纱/c/补拣.png", "tomato")
    daily = picture(source, "日报主题/黄泉/finals/晚报-定稿.png", "navy")
    picture(source, "日报主题/黄泉/drafts/预览.png", "purple")
    old = source / "旧图档案/同字节复件.png"
    old.parent.mkdir()
    shutil.copyfile(kh, old)
    tiff = picture(source, "旧图档案/扫描件.tiff", "yellow")
    before = source_fingerprint(source)
    picture_sizes = {sha: size for rel, (_, size, sha) in before.items() if not rel.endswith(".json")}
    picture_count = sum(not rel.endswith(".json") for rel in before)
    manifest_path, cache = tmp_path / "laptop.json", tmp_path / "laptop-cache"
    with workbench(settings) as client:
        scanned = art(client, settings, cache, "import", "scan", source, "--source", "laptop", "--out", manifest_path)
        manifest = json.loads(manifest_path.read_bytes())
        assert source_fingerprint(source) == before
        assert scanned["manifest_sha"] == manifest["manifest_sha"]
        assert manifest["summary"] == {"total_files": picture_count,
                                       "dedup_bytes": sum(picture_sizes.values()),
                                       "mapped_slots": 3, "unconfirmed": 2, "legacy_indexed": 3}
        entries = {item["rel_path"]: item for item in manifest["items"]}
        kh_row = entries[kh.relative_to(source).as_posix()]
        assert kh_row["target"] == {"project": "KH 心盘", "subject": "开拓者", "direction": "v2",
                                    "slot": "合成", "branch": "main"}
        lunar = entries["露娜壁纸/掀头纱/c/补拣.png"]
        assert lunar["target"]["branch"] == "c"
        assert all(item["ambiguous"] and item["ambiguity_reason"] and item["parent_id"] is None
                   and item["run_id"] is None for item in (kh_row, lunar))
        assert entries[daily.relative_to(source).as_posix()]["set_as_final"]
        assert len(manifest["seed_packages"]) == 1
        blocked = art(client, settings, cache, "import", "apply", manifest_path, exit_code=2)
        assert blocked["details"]["status"] == 409
        api(client, "POST", "/imports/apply", manifest, status=403)
        rejected = api(client, "POST", "/imports/apply", manifest, status=409, **user(settings))
        assert rejected["error"]["details"]["unconfirmed"] == blocked["details"]["unconfirmed"]
        assert {item["source_key"] for item in blocked["details"]["unconfirmed"]} == {
            kh_row["source_key"], lunar["source_key"]}
        assert not counts(settings)["assets"]
        for row in manifest["items"]:
            if row["ambiguous"]:
                row["confirmed"] = True
        legacy = next(item for item in manifest["legacy_items"] if item["sha256"] == file_sha(old))
        assert not legacy["include_asset"] and legacy["preview_sha"]
        legacy["include_asset"] = True
        legacy["note"] = "待整理的巡展素材"
        save_manifest(manifest_path, manifest)
        missing = api(client, "POST", "/imports/apply", manifest, status=422, **user(settings))
        preview_sha = next(item["preview_sha"] for item in manifest["legacy_items"]
                           if item["rel_path"].endswith(".tiff"))
        assert {file_sha(kh), file_sha(daily), preview_sha} <= set(missing["error"]["details"]["missing_shas"])

        report = art(client, settings, cache, "import", "apply", manifest_path)
        assert report["status"] == "applied" and report["batch_id"]
        assert report["total_files"] == picture_count and report["dedup_bytes"] == manifest["summary"]["dedup_bytes"]
        assert report["created"]["runs"] == report["created"]["revisions"] == 10
        assert report["created"]["images"] == 13 and report["created"]["slot_final_history"] == 2
        assert report["created"]["annotations"] > 0 and report["created"]["legacy_index"] == 3
        assert report["legacy_indexed"] == 3 and len(report["unassigned_report"]) == 3
        batch = api(client, "GET", f"/imports/{report['batch_id']}")
        assert batch["report"] == report
        assert api(client, "GET", "/imports")["items"] == [batch]
        trees = {project["name"]: project for project in api(client, "GET", "/tree")["projects"]}
        kh_slot = trees["KH 心盘"]["subjects"][0]["directions"][0]["slots"][0]
        detail = api(client, "GET", f"/slots/{kh_slot['id']}")
        assert not detail["runs"] and detail["final_image_id"] is None
        assert detail["branches"][0]["head_revision_id"] is None
        imported = detail["images"][0]
        assert imported["run_id"] is None and imported["revision_id"] is None and imported["operation_id"] is None
        assert imported["asset_sha"] == file_sha(kh) and "父图" in imported["note"]
        assert any(item.get("run_id") is None and item.get("parent_id") is None
                   for item in report["sample_lineage"] if item["image_id"] == imported["id"])

        luna = trees["露娜壁纸"]["subjects"][0]["directions"][0]["slots"][0]
        detail = api(client, "GET", f"/slots/{luna['id']}")
        assert {branch["name"]: len(branch["revisions"]) for branch in detail["branches"]} == {"a": 4, "b": 3, "c": 3}
        assert len(detail["runs"]) == 10 and len(detail["images"]) == 11
        lunar_image = next(item for item in detail["images"] if item["run_id"] is None)
        assert lunar_image["import_branch_id"] == next(b["id"] for b in detail["branches"] if b["name"] == "c")
        final = api(client, "GET", f"/images/{detail['final_image_id']}/lineage")
        assert final["revision"]["parent_id"] and final["revision"]["refs"]
        assert final["run"]["status"] == "succeeded" and final["run"]["attempts"] == []
        annotations = api(client, "GET", f"/annotations?slot_id={luna['id']}")["items"]
        assert len(annotations) == report["created"]["annotations"]
        assert all(item["w3c"]["id"] == item["id"] for item in annotations)
        dated = trees["日报"]["subjects"][0]["directions"][0]["slots"][0]
        assert api(client, "GET", f"/images/{dated['final_image_id']}")["asset_sha"] == file_sha(daily)

        found = art(client, settings, cache, "legacy", "search", "--q", "巡展素材", "--source", "laptop")["items"]
        assert len(found) == 1 and found[0]["asset_sha"] == file_sha(kh)
        assert api(client, "GET", "/legacy-index", params={"q": "同字节复件", "limit": 1})["items"] == found
        assert api(client, "GET", "/legacy-index", params={"q": "laptop", "source": "other"})["items"] == []
        preview = api(client, "GET", "/legacy-index", params={"q": tiff.name})["items"][0]
        assert preview["asset_sha"] is None and preview["preview_sha"] == preview_sha
        media = client.get(f"/api/v1/assets/{preview_sha}/content")
        assert media.status_code == 200 and media.headers["content-type"] == "image/png"

        baseline = counts(settings)
        for _ in range(2):
            replay = art(client, settings, cache, "import", "apply", manifest_path)
            assert replay["batch_id"] == report["batch_id"] and all(value == 0 for value in replay["created"].values())
            assert replay["skipped"] == baseline["import_records"] + baseline["legacy_index"]
            assert counts(settings) == baseline
        manifest["generated_at"] = "2030-01-01T00:00:00Z"
        manifest["items"].reverse()
        save_manifest(manifest_path, manifest)
        assert art(client, settings, cache, "import", "apply", manifest_path)["batch_id"] == report["batch_id"]

        legacy["note"] += "，原索引已存在"
        save_manifest(manifest_path, manifest)
        new_batch = art(client, settings, cache, "import", "apply", manifest_path)
        assert new_batch["batch_id"] != report["batch_id"] and all(n == 0 for n in new_batch["created"].values())
        assert all(row["batch_id"] == report["batch_id"] for row in new_batch["existing_records"])
        assert counts(settings) == baseline | {"import_batches": baseline["import_batches"] + 1}
    assert source_fingerprint(source) == before
    assert request_log(gateway) == []


def test_split_recipe_and_log_evidence(tmp_path):
    source = tmp_path / "露娜壁纸"
    shutil.copytree(SAMPLE, source)
    seed = json.loads((source / "manifest.json").read_bytes())
    (source / "manifest.json").unlink()
    for stem, key in [("recipes", "revisions"), ("logs", "runs"), ("images", "images"),
                      ("annotations", "annotations"), ("files", "files")]:
        save_manifest(source / (stem + ".json"), seed.pop(key))
    save_manifest(source / "hierarchy.json", seed)
    with pytest.raises(ValueError, match="来源目录之外"):
        scan_source(source, "laptop", source / "output.json")
    before = source_fingerprint(source)
    manifest = scan_source(source, "laptop", tmp_path / "split.json")
    assert len(manifest["items"]) == 10 and all(item["run_id"] for item in manifest["items"])
    assert manifest["summary"]["unconfirmed"] == 0 and source_fingerprint(source) == before
    assert {"recipes.json", "logs.json", "hierarchy.json"} <= set(manifest["seed_packages"][0]["evidence"])


def test_rollback_restores_previous_final_and_keeps_referenced_images(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    source_a, source_b = tmp_path / "a", tmp_path / "b"
    previous = picture(source_a, "themes/黄泉/finals/前版.png", "blue")
    old = picture(source_b, "其他图/前版复件.png", "blue")
    current = picture(source_b, "themes/黄泉/finals/新版.png", "red")
    separate = picture(source_b, "KH心盘-v2/圆盘/带后续引用-final.png", "blue")
    assert file_sha(previous) == file_sha(old) == file_sha(separate)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        for source, name in [(source_a, "a"), (source_b, "b")]:
            manifest = tmp_path / f"{name}.json"
            art(client, settings, cache, "import", "scan", source, "--source", name, "--out", manifest)
            report = art(client, settings, cache, "import", "apply", manifest, "--token", settings.user_token)
            result = {item["rel_path"]: item for item in report["sample_lineage"]}
            if name == "a":
                first = result[previous.relative_to(source_a).as_posix()]
        second = result[current.relative_to(source_b).as_posix()]
        retained = result[separate.relative_to(source_b).as_posix()]
        assert second["slot_id"] == first["slot_id"] and second["is_final"]
        api(client, "POST", "/operations/import", {
            "slot_id": first["slot_id"], "output_asset_sha": file_sha(old), "kind": "composite",
            "inputs": [{"asset_sha": file_sha(separate), "image_id": retained["image_id"], "role": "底图"}],
        }, status=201, **user(settings))
        api(client, "POST", f"/imports/{report['batch_id']}/rollback", status=403)
        rolled = art(client, settings, cache, "import", "rollback", report["batch_id"], "--token", settings.user_token)
        assert rolled["status"] == "rolled_back"
        assert rolled["removed"] == {"slot_final_history": 2, "images": 1, "import_records": 1, "legacy_index": 1}
        assert rolled["retained_image_ids"] == [retained["image_id"]]
        assert api(client, "POST", f"/imports/{report['batch_id']}/rollback", **user(settings)) == rolled
        assert api(client, "GET", f"/slots/{first['slot_id']}")["final_image_id"] == first["image_id"]
        api(client, "GET", f"/images/{second['image_id']}", status=404)
        assert api(client, "GET", f"/images/{retained['image_id']}")["is_final"] == 0
        assert api(client, "GET", "/legacy-index?source=b")["items"] == []
        for path in (old, current):
            response = client.get(f"/api/v1/assets/{file_sha(path)}/content")
            assert response.status_code == 200 and response.content == path.read_bytes()
        with closing(connect(settings.db_path)) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def demonstrate(client, settings, tmp_path, gateway, monkeypatch):
    laptop, desktop = tmp_path / "laptop", tmp_path / "desktop"
    slot = art(client, settings, laptop, "create", "slot", "掀头纱", "--project", "露娜壁纸")
    slot_id = slot["slot_id"]
    refs = [picture(laptop, "脸部参考.png", "cyan"), picture(laptop, "手势参考.png", "gold")]
    source_shas = [file_sha(path) for path in refs]
    first_recipe = edit_recipe(slot, source_shas, "保留眼神，抬起头纱。")
    for ref, part, path in zip(first_recipe["refs"], first_recipe["literal"]["parts"][2:4], refs, strict=True):
        for row in (ref, part):
            row["local_path"] = path.name
    monkeypatch.setattr(fake_cpa, "PNG", picture(tmp_path, "first-output.png", "salmon").read_bytes())
    first = art(client, settings, laptop, "submit", "-f", write_recipe(laptop, first_recipe), "--wait", "--pull")
    original = first["images"][0]
    original_path = Path(first["files"][0]["path"])
    assert original_path.is_relative_to(laptop) and file_sha(original_path) == original["asset_sha"]
    annotation = api(client, "POST", "/annotations", {
        "image_id": original["id"], "kind": "rect", "rect": {"x": 2, "y": 2, "w": 8, "h": 8},
        "text": "脸部阴影太重，请减弱。",
    }, status=201, **user(settings))
    assert annotation["w3c"]["target"]["selector"]["value"] == "xywh=pixel:2,2,8,8"
    assert art(client, settings, laptop, "annotations", "--image", original["id"])["items"] == [annotation]
    second_recipe = edit_recipe(slot, source_shas, "脸部减弱阴影，保留眼神，抬起头纱。")
    second_recipe["change_note"] = annotation["w3c"]["body"]["value"]
    monkeypatch.setattr(fake_cpa, "PNG", picture(tmp_path, "second-output.png", "lightsalmon").read_bytes())
    second = art(client, settings, laptop, "submit", "-f", write_recipe(laptop, second_recipe), "--wait", "--pull")
    recent = art(client, settings, desktop, "status")["items"][0]
    assert recent["slot_id"] == slot_id and recent["latest_revision"]["id"] == second["revision_id"]
    assert recent["unresolved_annotations_count"] == 1
    pulled = []
    for run in (first, second):
        pull = art(client, settings, desktop, "pull", "--run", run["id"])["files"][0]
        path = Path(pull["path"])
        assert path.is_relative_to(desktop) and file_sha(path) == run["images"][0]["asset_sha"]
        with Image.open(path) as result:
            pulled.append(result.getpixel((2, 2)))
    assert pulled[0] != pulled[1]
    diff = art(client, settings, desktop, "revision", "diff", first["revision_id"], second["revision_id"])
    assert diff["prompt_changed"] and not diff["refs_changes"]
    third_recipe = edit_recipe({"branch_id": recent["default_branch_id"]}, source_shas, "脸部柔光，保留第二轮眼神，补清纱边。")
    third_recipe["change_note"] = "对比前两轮后补清纱边"
    monkeypatch.setattr(fake_cpa, "PNG", picture(tmp_path, "third-output.png", "peachpuff").read_bytes())
    third = art(client, settings, desktop, "submit", "-f", write_recipe(desktop, third_recipe), "--wait", "--pull",
                "--out", desktop / "work")
    work_copy = Path(third["files"][0]["path"])
    with Image.open(work_copy) as source:
        repaired = source.convert("RGB")
    repaired.putpixel((3, 3), (12, 75, 222))
    repaired.save(work_copy)
    third_image = third["images"][0]
    final = art(client, settings, desktop, "derive", "import", work_copy, "--slot", slot_id, "--kind", "repair",
                "--input-image", f"{third_image['id']}:第三轮底图", "--final", "--token", settings.user_token)
    assert final["final_image_id"] == final["image_id"] and final["image"]["asset_sha"] == file_sha(work_copy)
    assert file_sha(Path(third["files"][0]["cache_path"])) == third_image["asset_sha"]
    assert len(request_log(gateway)) == 3
    runs = [first, second, third]
    verify_final(client, slot_id, final, runs, annotation, source_shas, work_copy)
    return slot, final, runs, annotation, source_shas, work_copy


def verify_final(client, slot_id, final, runs, annotation, source_shas, work_copy):
    selected = api(client, "GET", f"/slots/{slot_id}")["final_image_id"]
    assert selected == final["image_id"]
    lineage = api(client, "GET", f"/images/{selected}/lineage")
    output_sha = lineage["image"]["asset_sha"]
    response = client.get(f"/api/v1/assets/{output_sha}/content")
    assert response.status_code == 200 and response.content == work_copy.read_bytes()
    assert response.headers["etag"] == f'"{file_sha(work_copy)}"'
    third = lineage["inputs"][0]["lineage"]
    assert lineage["operation"]["kind"] == "repair" and third["run"]["id"] == runs[-1]["id"]
    revision = third["revision"]
    for run in reversed(runs):
        assert revision["id"] == run["revision_id"]
        assert [ref["asset_sha"] for ref in revision["refs"]] == source_shas
        assert [ref["instruction"] for ref in revision["refs"]] == ["分工 1", "分工 2"]
        if revision["parent_id"]:
            revision = api(client, "GET", f"/revisions/{revision['parent_id']}")
    assert revision["prompt"] == "保留眼神，抬起头纱。" and revision["parent_id"] is None
    assert revision["base_literal"] == runs[0]["literal"]
    assert api(client, "GET", f"/annotations?slot_id={slot_id}")["items"] == [annotation]


def test_final_demonstration_snapshot_and_isolated_restore(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    with workbench(settings) as client:
        slot, final, runs, annotation, shas, edited = demonstrate(client, settings, tmp_path, gateway, monkeypatch)
        pending = [art(client, settings, tmp_path / "laptop", "submit", "-f",
                       write_recipe(tmp_path, edit_recipe(slot, shas, prompt)), "--draft")
                   for prompt in ("备份时排队", "备份时已发")]
    slot_id = slot["slot_id"]
    picture(settings.data_dir / "thumbs", "可重建.png", "white")
    (settings.data_dir / "staging" / "部分上传.part").write_bytes(b"not an object")
    working_git, bare_git = tmp_path / "text", tmp_path / "text.git"
    working_git.mkdir()
    git(working_git, "init", "-b", "main")
    (working_git / "recipe.md").write_text("text workspace", encoding="utf-8")
    git(working_git, "add", "recipe.md")
    git(working_git, "-c", "user.name=Acceptance", "-c", "user.email=acceptance@example.test", "commit", "-m", "recipe")
    git(tmp_path, "clone", "--bare", str(working_git), str(bare_git))

    # Keep a live WAL writer connected while the Online Backup API captures committed changes.
    snapshot = tmp_path / "snapshot"
    with workbench(replace(settings, cpa_origin=None)), closing(connect(settings.db_path)) as db:
        db.execute("UPDATE runs SET status = 'queued' WHERE id = ?", (pending[0]["id"],))
        db.execute("UPDATE runs SET status = 'sent', sent_at = '2026-01-01T00:00:00Z' WHERE id = ?", (pending[1]["id"],))
        assert settings.db_path.with_name("studio.sqlite-wal").stat().st_size > 0
        saved = create_snapshot(settings.data_dir, snapshot, git_repo_dir=bare_git)
        second = create_snapshot(settings.data_dir, tmp_path / "from-worktree", git_repo_dir=working_git)
    assert file_sha(snapshot / "db/studio.sqlite") == saved["db_sha256"]
    assert saved["git_bundle_sha256"] and second["git_bundle_sha256"]
    for bundle in (snapshot / "repo.bundle", tmp_path / "from-worktree/repo.bundle"):
        assert "refs/heads/main" in git(working_git, "bundle", "verify", str(bundle)).stdout
    assert set(path.name for path in snapshot.iterdir()) == {"db", "objects", "repo.bundle", "backup_manifest.json"}
    assert set(path.name for path in (snapshot / "db").iterdir()) == {"studio.sqlite"}
    assert {run["run_id"]: run["status"] for run in saved["pending_reconciliation_runs"]} == {
        pending[0]["id"]: "queued", pending[1]["id"]: "sent",
    }

    damaged = tmp_path / "damaged-snapshot"
    shutil.copytree(snapshot, damaged)
    entries = {entry["sha256"]: entry for entry in saved["objects"]}
    final_sha = final["image"]["asset_sha"]
    corrupted = damaged / entries[final_sha]["rel_path"]
    content = bytearray(corrupted.read_bytes())
    content[-1] ^= 1
    corrupted.write_bytes(content)
    failed_restore = tmp_path / "failed-restore"
    with pytest.raises(BackupVerificationError, match="sha256_mismatch") as error:
        restore_and_verify(damaged, failed_restore)
    assert error.value.details["corrupt_objects"][0]["sha256"] == final_sha
    assert not failed_restore.exists()
    (damaged / entries[shas[0]]["rel_path"]).unlink()
    with pytest.raises(BackupVerificationError, match="missing_file") as error:
        restore_and_verify(damaged, failed_restore)
    assert error.value.details["missing_objects"][0]["sha256"] == shas[0]
    assert error.value.details["corrupt_objects"][0]["sha256"] == final_sha
    with pytest.raises(BackupVerificationError, match="空目录"):
        restore_and_verify(snapshot, settings.data_dir)

    isolated = tmp_path / "isolated"
    isolated.mkdir()
    report = restore_and_verify(snapshot, isolated)
    assert report["integrity_check"] == "ok" and report["foreign_key_check"] == []
    assert report["verified_objects"] == len(entries)
    assert report["pending_reconciliation_runs"] == saved["pending_reconciliation_runs"]
    assert all(not list((isolated / folder).iterdir()) for folder in ("thumbs", "staging"))
    assert len(report["finals"]) == 1
    restored = report["finals"][0]
    assert restored["final_image_id"] == final["image_id"] and restored["sha256"] == final_sha
    assert restored["annotations"] == {"total": 1, "unresolved": 1}
    assert [item["id"] for item in restored["revisions"]] == [run["revision_id"] for run in reversed(runs)]
    assert restored["revisions"][-1]["refs"][0]["instruction"] == "分工 1"

    safe = replace(settings, data_dir=isolated, disable_scheduler=True)
    before = request_log(gateway)
    with workbench(safe) as client:
        health = client.get("/api/v1/health").json()
        assert health["scheduler_enabled"] is False and health["recovered_sent_runs"] == 0
        verify_final(client, slot_id, final, runs, annotation, shas, edited)
        sleep(0.15)
        assert [api(client, "GET", f"/runs/{run['id']}")["status"] for run in pending] == ["queued", "sent"]
        assert request_log(gateway) == before


def test_backup_operator_templates():
    backup = (ROOT / "deploy/backup/backup-restic.sh").read_text()
    restore = (ROOT / "deploy/backup/restore-restic.sh").read_text()
    service = (ROOT / "deploy/systemd/imagegen-studio-backup.service").read_text()
    timer = (ROOT / "deploy/systemd/imagegen-studio-backup.timer").read_text()
    assert "imagegen_studio.backup" in backup and backup.index("snapshot_args=(snapshot") < backup.index("restic backup")
    assert "trap" in backup and "RESTIC_REPOSITORY" in backup
    assert restore.index("restic restore") < restore.index("imagegen_studio.backup restore-verify")
    assert "--target" in restore and "$work/snapshot" in restore
    assert "Type=oneshot" in service and "backup-restic.sh" in service
    assert "OnCalendar=daily" in timer and "Persistent=true" in timer and "imagegen-studio-backup.service" in timer
