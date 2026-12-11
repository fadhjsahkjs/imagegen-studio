"""M3 acceptance through the local HTTP server, art and postprocess scripts."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event

import numpy as np
from PIL import Image, ImageDraw, ImageOps, PngImagePlugin

from imagegen_studio.db.connection import connect
from imagegen_studio.db.migrator import migrate
from imagegen_studio.server import fft_routes
from test_m0_foundation import ROOT, configure, gateway
from test_m1_run import api, art, await_run, create_slot, generation, settings_for, submit, workbench
from test_m2_collaboration import edit_recipe, user


def upload(client, image, *, fmt="PNG", **options):
    buffer = BytesIO()
    image.save(buffer, fmt, **options)
    raw = buffer.getvalue()
    sha = sha256(raw).hexdigest()
    response = client.put(f"/api/v1/assets/{sha}/content", content=raw)
    assert response.status_code in (200, 201), response.text
    return response.json(), raw


def recover_original(client, gateway, slot, asset, *, prompt="浅金头纱，保留手势与眼神。", note=None):
    configure(gateway, queue=["disconnect_after_receive"])
    recipe = generation(slot)
    recipe["prompt"] = recipe["literal"]["body"]["prompt"] = prompt
    run = await_run(client, submit(client, recipe), "unknown")
    return api(client, "POST", f"/runs/{run['id']}/reconcile",
               {"asset_sha": asset["sha256"], "note": note, "mark_complete": True})


def pixels_equal(actual, expected):
    assert actual.mode == expected.mode and actual.size == expected.size
    assert actual.tobytes() == expected.tobytes()


def run_script(name, *args, ok=True):
    command = [sys.executable, ROOT / "scripts" / "postprocess" / f"{name}.py", *args]
    result = subprocess.run([str(value) for value in command], capture_output=True)
    assert (result.returncode == 0) is ok, result.stderr


def test_incremental_roi_migration_preserves_existing_assets(tmp_path):
    path = tmp_path / "old.sqlite"
    original = ROOT / "src/imagegen_studio/db/migrations/0001_initial.sql"
    sha = "a" * 64
    with closing(connect(path)) as db, db:
        db.executescript(original.read_text(encoding="utf-8"))
        db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT DEFAULT 'old')")
        db.execute("INSERT INTO schema_migrations (version, name) VALUES (1, ?)", (original.name,))
        db.execute("""INSERT INTO assets (sha256, bytes, mime, ext, rel_path, width, height)
                      VALUES (?, 120, 'image/png', '.png', 'objects/aa/sample', 10, 20)""", (sha,))
        db.execute("INSERT INTO asset_tags VALUES (?, '锁定锚点')", (sha,))
    assert migrate(path) == migrate(path) == 4
    with closing(connect(path)) as db:
        row = dict(db.execute("SELECT * FROM assets").fetchone())
        assert (row["sha256"], row["width"], row["height"], row["face_roi_json"]) == (sha, 10, 20, None)
        assert db.execute("SELECT tag FROM asset_tags").fetchone()[0] == "锁定锚点"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_review_packet_grid_exact_crops_matched_anchor_and_strict_blind(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    roi_path = lambda sha: f"/assets/{sha}/roi"
    face = {"x": 150, "y": 120, "w": 90, "h": 120}
    anchor_face = {"x": 210, "y": 180, "w": 180, "h": 220}
    region = {"x": 40, "y": 30, "w": 64, "h": 64}
    with workbench(settings) as client:
        slot = create_slot(client)
        exif = Image.Exif()
        exif[274] = 6
        rng = np.random.default_rng(4)
        asset, raw = upload(client, Image.fromarray(rng.integers(0, 256, (400, 380, 3), dtype=np.uint8)),
                            fmt="JPEG", exif=exif)
        original = ImageOps.exif_transpose(Image.open(BytesIO(raw)))
        assert (asset["width"], asset["height"]) == (400, 380)
        target_sha = asset["sha256"]
        image_secret = "私有淘汰理由-M3-92Q"
        run = recover_original(client, gateway, slot, asset, note=image_secret)
        image = run["images"][0]["id"]
        manifest_url = f"/packets/manifest?run_id={run['id']}"
        empty = art(client, settings, cache, "packet", "--run", run["id"], "--out", tmp_path / "grid")
        directory = Path(empty["local_dir"])
        assert len(list((directory / "overview").glob("*-grid.png"))) == 1
        assert list((directory / "crops").iterdir()) == []
        with Image.open(next((directory / "overview").iterdir())) as grid:
            assert grid.size == original.size and grid.tobytes() != original.tobytes()

        expected = original.crop((40, 30, 104, 94))
        cut = art(client, settings, cache, "packet", "crop", "--image", image, "--rect", "40,30,64,64",
                  "--label", "脸", "--out", tmp_path / "cut")
        assert cut["source_rect"] == region and cut["label"] == "脸"
        pixels_equal(Image.open(cut["local_path"]), expected)
        for endpoint in (f"/images/{image}/crop", f"/assets/{target_sha}/crop"):
            response = client.get(f"/api/v1{endpoint}", params=region)
            assert response.headers["x-source-rect"] == "40,30,64,64"
            assert response.headers["content-type"] == "image/png"
            pixels_equal(Image.open(BytesIO(response.content)), expected)
            assert client.get(f"/api/v1{endpoint}", params=region | {"x": 399}).status_code == 422
        assert client.get(f"/api/v1/assets/{target_sha}/content").content == raw

        secret = "私有脸框-M3-71X"
        rect_note = api(client, "POST", "/annotations", {"image_id": image, "kind": "rect", "text": secret,
                                                        "rect": region}, status=201, **user(settings))
        art(client, settings, cache, "annotate", "--image", image, "--text", "沿用隐藏意见的历史回复",
            "--reply-to", rect_note["id"])
        normal = art(client, settings, cache, "packet", "--run", run["id"], "--out", tmp_path / "normal")
        standard = json.loads(Path(normal["manifest_path"]).read_text(encoding="utf-8"))
        [crop] = standard["crops"]
        assert crop["image_id"] == image and crop["asset_sha"] == target_sha and crop["source_rect"] == region
        pixels_equal(Image.open(Path(normal["local_dir"]) / crop["path"]), expected)

        anchor = Image.new("RGB", (600, 600), "navy")
        ImageDraw.Draw(anchor).rectangle((210, 180, 389, 399), fill="coral")
        anchor, _ = upload(client, anchor)
        anchor_sha = anchor["sha256"]
        api(client, "PUT", f"/assets/{anchor_sha}/tags", {"tags": ["锁定锚点"]})
        for invalid in (face | {"w": 400}, face | {"w": 0}, face | {"x": -1}, face | {"w": "90"}, face | {"x": True}):
            api(client, "PATCH", roi_path(target_sha), {"face_roi": invalid}, status=422)
        api(client, "PATCH", roi_path(target_sha), {"face_roi": face})
        api(client, "PATCH", roi_path(anchor_sha), {"face_roi": anchor_face})
        assert api(client, "GET", f"/assets/{target_sha}")["face_roi"] == face
        assert api(client, "GET", "/anchors")["items"][0]["face_roi"] == anchor_face
        packet = art(client, settings, cache, "packet", "--run", run["id"], "--out", tmp_path / "matched")
        manifest = json.loads(Path(packet["manifest_path"]).read_text(encoding="utf-8"))
        [matched] = manifest["anchors"]
        assert matched["scale_matched"] is True and matched["scale_factor"] == 0.5
        assert matched["face_roi"] == anchor_face and matched["target_face_roi"] == face
        with Image.open(Path(packet["local_dir"]) / matched["path"]) as scaled:
            assert scaled.size == (300, 300)
            assert scaled.getpixel((140, 120)) == (255, 127, 80)
        assert "锚点脸框 180 × 220 px · 成图脸框 90 × 120 px" in Path(packet["markdown_path"]).read_text(encoding="utf-8")
        api(client, "PATCH", roi_path(anchor_sha), {"face_roi": None})
        [unmatched] = api(client, "GET", manifest_url)["anchors"]
        assert unmatched["scale_matched"] is False and unmatched["message"] == "未匹配尺度"
        api(client, "PATCH", roi_path(target_sha), {"face_roi": None})

        api(client, "PATCH", f"/images/{image}/review", {"review_state": "rejected"}, **user(settings))
        api(client, "PATCH", f"/slots/{slot['slot_id']}/settings", {"approval_required": True}, **user(settings))
        rejected = api(client, "POST", "/runs", {"revision_id": run["revision_id"]}, status=201)
        rejection_secret = "私有运行否决-M3-E0Z"
        api(client, "POST", f"/runs/{rejected['id']}/reject", {"reason": rejection_secret}, **user(settings))
        assert api(client, "GET", manifest_url)["rejections"][0]["reject_reason"] == rejection_secret
        task = api(client, "POST", "/requests", {"type": "review", "slot_id": slot["slot_id"], "blind": True,
                   "selected_image_ids": [image], "question": "请检查整体和手势"}, status=201, **user(settings))
        blind_url = f"/packets/manifest?request_id={task['id']}&blind=false"
        blind = api(client, "GET", blind_url)
        assert blind["blind"] is True and blind["crops"] == [] and blind["annotations"] == []
        package = art(client, settings, cache, "packet", "--request", task["id"], "--out", tmp_path / "blind")
        text = Path(package["markdown_path"]).read_text(encoding="utf-8")
        listing = Path(package["manifest_path"]).read_text(encoding="utf-8")
        assert all(private not in text + listing + json.dumps(blind, ensure_ascii=False) for private in
                   (secret, image_secret, rejection_secret, "review_state", "is_final", "reject_reason",
                    "reply_to", "已采纳", "隐藏意见"))
        assert "请检查整体和手势" in text and "未匹配尺度" in text
        assert not any((Path(package["local_dir"]) / "crops").iterdir())
        explicit = art(client, settings, cache, "packet", "--request", task["id"], "--blind",
                       "--region", f"{image}:手:40,30,64,64", "--out", tmp_path / "explicit")
        [visible] = json.loads(Path(explicit["manifest_path"]).read_text(encoding="utf-8"))["crops"]
        assert visible["label"] == "手" and visible["source_rect"] == region


def test_asset_filters_and_complete_reverse_references(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slots = [create_slot(client, name="掀头纱", subject="精修", direction="人物"),
                 create_slot(client, name="回头", subject="精修", direction="人物")]
        shas = [upload(client, Image.new("RGB", (60, 30), color))[0]["sha256"] for color in ("navy", "coral")]
        first, second = shas
        api(client, "PUT", f"/assets/{first}/tags", {"tags": ["锁定锚点", "露娜"]})
        api(client, "PUT", f"/assets/{second}/tags", {"tags": ["露娜"]})
        original = submit(client, edit_recipe(slots[0], shas), draft=True)
        followup = submit(client, edit_recipe(slots[1], shas[::-1]), draft=True)
        with closing(connect(settings.db_path)) as db, db:
            db.execute("""INSERT INTO legacy_index (source, rel_path, asset_sha, note)
                          VALUES ('旧电脑', 'archive/luna.png', ?, '夜色袖口参考旧档')""", (first,))
        for query in (first[:12].upper(), "分工 2", "夜色袖口", "archive/luna"):
            response = client.get("/api/v1/assets", params=[("q", query), ("tag", "露娜"), ("tag", "锁定锚点"),
                                                            ("role", "参考 2"), ("limit", "1")])
            assert response.status_code == 200
            [found] = response.json()["items"]
            assert found["sha256"] == first and found["use_count"] == 2 and found["roles"] == ["参考 1", "参考 2"]
        listed = art(client, settings, cache, "assets", "--q", "分工 1", "--tag", "露娜", "--tag", "锁定锚点",
                     "--role", "参考 1")
        assert [row["sha256"] for row in listed["items"]] == [first]
        uses = api(client, "GET", f"/assets/{first}/uses")
        assert art(client, settings, cache, "asset", "uses", first) == uses
        assert [row["revision_id"] for row in uses["revisions"]] == [original["revision_id"], followup["revision_id"]]
        for index, row in enumerate(uses["revisions"]):
            assert row["slot_id"] == slots[index]["slot_id"] and row["branch_id"] == slots[index]["branch_id"]
            assert [node["name"] for node in row["path"].values()] == ["露娜壁纸", "精修", "人物", ["掀头纱", "回头"][index]]
            assert (row["seq"], row["ordinal"], row["role"], row["instruction"]) == (1, index, f"参考 {index + 1}", f"分工 {index + 1}")
            assert row["created_at"]


def test_postprocess_multiparent_final_and_unicode_png_export(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    original = Image.fromarray(np.random.default_rng(14).integers(0, 256, (160, 240, 3), dtype=np.uint8))
    base, cut, patch, mask, merged = [tmp_path / f"{name}.png" for name in ("base", "crop", "patch", "mask", "merged")]
    original.save(base)
    run_script("crop", "--input", base, "--rect", "40,30,64,64", "--output", cut)
    pixels_equal(Image.open(cut), original.crop((40, 30, 104, 94)))
    changed = Image.open(cut).copy()
    changed.paste("coral", (10, 10, 54, 54))
    changed.save(patch)
    matte = Image.new("L", (64, 64))
    ImageDraw.Draw(matte).rectangle((8, 8, 55, 55), fill=255)
    matte.save(mask)
    run_script("paste_back", "--base", base, "--patch", patch, "--pos", "40,30", "--mask", mask, "--feather", 2, "--output", merged)
    with Image.open(merged) as result:
        pixels_equal(result.crop((0, 0, 40, 160)), original.crop((0, 0, 40, 160)))
        assert result.getpixel((70, 60)) == (255, 127, 80)
    run_script("crop", "--input", base, "--rect", "40,30,64,64", "--output", base, ok=False)
    pixels_equal(Image.open(base), original)
    padded = tmp_path / "padded.png"
    run_script("pad", "--input", base, "--ratio", "1:1", "--anchor", "bottom", "--color", "#80a0b0", "--output", padded)
    with Image.open(padded) as result:
        assert result.size == (240, 240) and result.getpixel((0, 0)) == (128, 160, 176)
        pixels_equal(result.crop((0, 80, 240, 240)), original)
    blurred = tmp_path / "blurred.png"
    run_script("blur_head", "--input", base, "--ellipse", "75,68,30,40", "--radius", 12, "--feather", 8, "--output", blurred)
    array = np.array(Image.open(blurred))
    y, x = np.ogrid[:160, :240]
    outside = ((x - 75) / 30) ** 2 + ((y - 68) / 40) ** 2 > 1
    assert np.array_equal(array[outside], np.array(original)[outside])
    assert not np.array_equal(array[~outside], np.array(original)[~outside])
    green, keyed = tmp_path / "green.png", tmp_path / "keyed.png"
    screen = Image.new("RGB", (30, 30), "#00ff00")
    screen.putpixel((14, 15), (100, 165, 120))
    screen.putpixel((15, 15), (180, 25, 45))
    screen.save(green)
    run_script("chroma", "--input", green, "--dominance", .08, "--edge-low", .02, "--edge-high", .35,
               "--despill", .8, "--output", keyed)
    with Image.open(keyed) as result:
        assert result.mode == "RGBA" and result.getpixel((0, 0))[3] == 0
        assert result.getpixel((15, 15)) == (180, 25, 45, 255)
        assert 0 < result.getpixel((14, 15))[3] < 255 and result.getpixel((14, 15))[1] < 165

    with workbench(settings) as client:
        slot = create_slot(client)
        prompt_a, prompt_b = "浅金头纱\n手指自然，保留眼神。", "局部修补块，珊瑚橙手套。"
        base_asset, mask_asset = art(client, settings, cache, "add", base, mask)["assets"]
        patch_asset, _ = upload(client, changed)
        first = recover_original(client, gateway, slot, base_asset, prompt=prompt_a)
        second = recover_original(client, gateway, slot, patch_asset, prompt=prompt_b)
        first_image, second_image = first["images"][0]["id"], second["images"][0]["id"]
        derived = art(client, settings, cache, "derive", "import", merged, "--slot", slot["slot_id"],
                      "--kind", "composite", "--tool", "paste_back.py", "--params", '{"pos":[40,30],"feather":2}',
                      "--input-image", f"{first_image}:底图", "--input-image", f"{second_image}:修补块",
                      "--input-asset", f"{mask_asset['asset_sha']}:遮罩", "--final", "--token", settings.user_token)
        final_id = derived["image_id"]
        assert final_id == derived["final_image_id"]
        lineage = api(client, "GET", f"/images/{final_id}/lineage")
        assert [row["role"] for row in lineage["inputs"]] == ["底图", "修补块", "遮罩"]
        assert lineage["operation"]["params"] == {"pos": [40, 30], "feather": 2}
        assert [row["lineage"]["revision"]["prompt"] for row in lineage["inputs"][:2]] == [prompt_a, prompt_b]
        final_asset = api(client, "GET", f"/assets/{derived['image']['asset_sha']}")
        expected_assets = [(base_asset, base), (final_asset, merged)]
        snapshots = [(settings.data_dir / item["rel_path"], path.read_bytes()) for item, path in expected_assets]

        path = tmp_path / "handoff.png"
        exported = art(client, settings, cache, "export", "png", "--image", first_image, "--out", path)
        assert exported == {"local_path": str(path), "sha256": sha256(path.read_bytes()).hexdigest(),
                            "image_id": first_image, "revision_id": first["revision_id"],
                            "source_revision_ids": [first["revision_id"]]}
        with Image.open(path) as png:
            pixels_equal(png, original)
            assert isinstance(png.info["imagegen_studio_prompt"], PngImagePlugin.iTXt)
            assert png.info["imagegen_studio_prompt"] == prompt_a
        url = f"/api/v1/images/{final_id}/export.png"
        default = client.get(url)
        chosen = client.get(url, params={"primary_revision_id": second["revision_id"]})
        assert default.status_code == chosen.status_code == 200
        assert "attachment;" in chosen.headers["content-disposition"] and chosen.headers["content-type"] == "image/png"
        with Image.open(BytesIO(default.content)) as png:
            sources = json.loads(png.info["imagegen_studio_source_revisions"])
            assert set(sources) == {first["revision_id"], second["revision_id"]}
            assert png.info["imagegen_studio_revision_id"] == sources[0]
        with Image.open(BytesIO(chosen.content)) as png:
            pixels_equal(png, Image.open(merged))
            assert png.info["imagegen_studio_image_id"] == final_id
            assert png.info["imagegen_studio_revision_id"] == second["revision_id"]
            assert png.info["imagegen_studio_prompt"] == prompt_b
            assert json.loads(png.info["imagegen_studio_source_revisions"]) == sources
            graph = json.loads(png.info["imagegen_studio_lineage"])
            assert [item["role"] for item in graph["images"][final_id]["inputs"]] == ["底图", "修补块", "遮罩"]
        assert client.get(url, params={"primary_revision_id": "other-revision"}).status_code == 422
        for (object_path, raw), (item, _) in zip(snapshots, expected_assets):
            assert object_path.read_bytes() == raw and sha256(raw).hexdigest() == item["sha256"]
        [use] = api(client, "GET", f"/assets/{mask_asset['asset_sha']}/uses")["operations"]
        assert use["operation_id"] == derived["operation_id"] and use["ordinal"] == 2 and use["role"] == "遮罩"
        assert use["output_image_ids"] == [final_id] and use["created_at"]
        [output] = api(client, "GET", f"/assets/{final_asset['sha256']}/uses")["images"]
        assert output == {"slot_id": slot["slot_id"], "image_id": final_id, "origin": "derived", "is_final": True}


def test_fft_reports_original_vs_upscaled_and_generation_keeps_running(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    rng = np.random.default_rng(22)
    original = Image.fromarray(rng.integers(0, 256, (1600, 1600), dtype=np.uint8))
    enlarged = original.resize((400, 400), Image.Resampling.BICUBIC).resize(original.size, Image.Resampling.BICUBIC)
    with workbench(settings) as client:
        slot = create_slot(client)
        asset_a, _ = upload(client, original)
        asset_b, _ = upload(client, enlarged)
        run_a = recover_original(client, gateway, slot, asset_a)
        run_b = recover_original(client, gateway, slot, asset_b)
        image_a, image_b = run_a["images"][0]["id"], run_b["images"][0]["id"]
        a = art(client, settings, cache, "fft", "--image", image_a)
        b = api(client, "POST", f"/images/{image_b}/fft")
        for result in (a, b):
            assert result["sufficient_signal"] and result["crop_size"] == 1440
            assert result["original_width"] == result["original_height"] == 1600
            assert [band["label"] for band in result["bands"]] == [f"{i}-{i+10}%" for i in range(0, 100, 10)]
            assert all(band["sample_count"] > 0 for band in result["bands"])
            assert result["bands"][1]["db"] == 0.0
        assert a["high_frequency_mean_db"] - b["high_frequency_mean_db"] >= 10
        with closing(connect(settings.db_path)) as db:
            for result, image in ((a, image_a), (b, image_b)):
                op = db.execute("SELECT * FROM operations WHERE id = ?", (result["operation_id"],)).fetchone()
                assert op["kind"] == "fft" and op["status"] == "succeeded"
                assert json.loads(op["report_json"]) == {k: v for k, v in result.items() if k != "operation_id"}
                assert db.execute("SELECT image_id FROM operation_inputs WHERE operation_id = ?", (op["id"],)).fetchone()[0] == image
        small, _ = upload(client, original.resize((512, 384)))
        assert art(client, settings, cache, "fft", "--asset", small["sha256"])["crop_size"] == 384
        solid, _ = upload(client, Image.new("RGB", (512, 384), "teal"))
        flat = api(client, "POST", f"/assets/{solid['sha256']}/fft")
        assert not flat["sufficient_signal"] and flat["message"] == "图像基准频段信号过低，不足以判断"
        assert all(band["db"] is None for band in flat["bands"])

        started, release = Event(), Event()
        calculate = fft_routes.calculate

        def held_fft(path, timeout):
            started.set()
            assert release.wait(5)
            return calculate(path, timeout)

        monkeypatch.setattr(fft_routes, "calculate", held_fft)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(api, client, "POST", f"/images/{image_a}/fft")
            try:
                assert started.wait(2)
                api(client, "POST", f"/images/{image_b}/fft", status=429)
                assert await_run(client, submit(client, generation(slot)))["status"] == "succeeded"
                assert not pending.done()
            finally:
                release.set()
            assert pending.result(timeout=5)["sufficient_signal"]
