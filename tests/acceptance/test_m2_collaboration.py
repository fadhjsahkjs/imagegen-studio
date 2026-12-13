"""M2 acceptance against isolated Studio and fake CPA listeners."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image

from imagegen_studio.cli.client import Studio
from imagegen_studio.db.connection import connect
from test_m0_foundation import EDITS, SAMPLE, gateway, request_log  # pytest fixture
from test_m1_run import api, art, await_run, create_slot, generation, settings_for, submit, workbench, write_recipe


def user(settings):
    return {"headers": {"Authorization": f"Bearer {settings.user_token}"}}


def test_branch_lifecycle_and_reuse(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    with workbench(settings) as client:
        slot = create_slot(client)
        sid = slot["slot_id"]
        path = f"/slots/{sid}/branches"
        with ThreadPoolExecutor(max_workers=4) as pool:
            branches = list(pool.map(lambda _: api(client, "POST", path + "/ensure", {"name": "claude"}), range(4)))
        bid = branches[0]["id"]
        assert {b["id"] for b in branches} == {bid}
        cache = tmp_path / "cli"
        assert art(client, settings, cache, "branch", "ensure", "claude", "--slot", sid)["id"] == bid
        assert len(art(client, settings, cache, "branch", "list", "--slot", sid)["items"]) == 2
        archive = {"action": "archive"}
        api(client, "PATCH", f"/branches/{slot['branch_id']}", archive, status=409)
        assert art(client, settings, cache, "branch", "rename", bid, "探索")["name"] == "探索"
        recipe = generation({"branch_id": bid})
        first = await_run(client, submit(client, recipe))
        draft = submit(client, recipe, draft=True)
        delegate = {"type": "generate", "slot_id": sid, "revision_id": first["revision_id"]}
        task = api(client, "POST", "/requests", delegate, status=201)
        api(client, "PATCH", f"/branches/{bid}", archive, status=409)
        api(client, "POST", f"/requests/{task['id']}/cancel")
        assert art(client, settings, cache, "branch", "archive", bid)["archived_at"]
        api(client, "POST", "/requests", delegate, status=409)
        api(client, "POST", "/runs", {"revision_id": first["revision_id"]}, status=409)
        api(client, "POST", f"/runs/{draft['id']}/submit", status=409)
        api(client, "POST", path + "/ensure", {"name": "探索"}, status=409)
        assert api(client, "GET", "/status")["items"][0]["latest_revision"] is None
        api(client, "POST", "/nodes", {"kind": "branch", "parent_id": sid, "name": "探索"}, status=201)
        api(client, "PATCH", f"/branches/{bid}", {"action": "restore"}, status=409)
        restored = art(client, settings, cache, "branch", "restore", bid, "--name", "claude")
        assert restored["id"] == bid and restored["head_revision_id"] == draft["revision_id"]
        assert api(client, "GET", f"/runs/{first['id']}")["images"] == first["images"]
        await_run(client, api(client, "POST", f"/runs/{draft['id']}/submit"))
        edit = {"action": "direct", "branch_id": bid, "base_run_id": first["id"],
                "expected_head": draft["revision_id"], "prompt": "回到第一版本", "refs": []}
        result = api(client, "POST", f"/slots/{sid}/edits", edit, status=201, **user(settings))
        assert result["revision"]["parent_id"] == first["revision_id"]
        await_run(client, result["run"])
        api(client, "PATCH", f"/slots/{sid}/settings", {"approval_required": True}, **user(settings))
        waiting = submit(client, recipe)
        assert waiting["status"] == "pending_approval"
        api(client, "PATCH", f"/branches/{bid}", archive, status=409)
        api(client, "POST", f"/runs/{waiting['id']}/reject", **user(settings))
        # Competing a new run against archiving must produce exactly one winner.
        with ThreadPoolExecutor(max_workers=2) as pool:
            closing = pool.submit(client.patch, f"/api/v1/branches/{bid}", json=archive)
            running = pool.submit(client.post, "/api/v1/runs", json={"revision_id": first["revision_id"]})
            pair = closing.result(timeout=8).status_code, running.result(timeout=8).status_code
        assert pair in ((200, 409), (409, 201))


def edit_recipe(slot, shas, prompt="保留眼神，抬起头纱。", model="edits-v1"):
    return {"branch_id": slot["branch_id"], "prompt": prompt, "intent": "保持人物一致",
            "change_note": "首轮配方", "refs": [{"asset_sha": sha, "role": f"参考 {i}", "instruction": f"分工 {i}"}
                                                for i, sha in enumerate(shas, 1)],
            "literal": {"endpoint": EDITS, "encoding": "multipart", "parts": [
                {"name": "model", "value": model},
                {"name": "prompt", "value": prompt},
                *[{"name": "image[]", "filename": f"参考-{i}.png", "mime": "image/png", "asset_sha": sha}
                  for i, sha in enumerate(shas, 1)],
                {"name": "n", "value": "1"}, {"name": "quality", "value": "high"},
            ]}}


def refs_for(client, settings, cache):
    return art(client, settings, cache, "add", SAMPLE / "images" / "locked-anchor.png",
               SAMPLE / "images" / "hand-pose.png")["uploaded"]


def rotated_jpeg():
    raw = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40), "teal").save(raw, "JPEG", exif=exif)
    return raw.getvalue()


def test_m1_exif_dimensions_are_normalized_on_restart(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    data = rotated_jpeg()
    sha = hashlib.sha256(data).hexdigest()
    with workbench(settings) as client:
        assert client.put(f"/api/v1/assets/{sha}/content", content=data).status_code == 201
    db = connect(settings.db_path)
    try:
        db.execute("UPDATE assets SET width = 80, height = 40 WHERE sha256 = ?", (sha,))
        db.execute("PRAGMA user_version = 0")
    finally:
        db.close()
    with workbench(settings) as client:
        metadata = api(client, "GET", f"/assets/{sha}")
        assert (metadata["width"], metadata["height"]) == (40, 80)
        assert client.get(f"/api/v1/assets/{sha}/content").content == data


def test_approval_and_explicit_draft(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    with workbench(settings) as client:
        slot = create_slot(client)
        recipe = write_recipe(tmp_path, generation(slot))
        ordinary = art(client, settings, tmp_path / "cache", "submit", "-f", recipe, "--wait")
        draft = art(client, settings, tmp_path / "cache", "submit", "-f", recipe, "--draft")
        assert draft["status"] == "draft" and draft["literal"] == ordinary["literal"]
        assert len(request_log(gateway)) == 1
        assert art(client, settings, tmp_path / "cache", "submit", "--run", draft["id"], "--wait")["status"] == "succeeded"
        subject = f"/subjects/{slot['subject_id']}/settings"
        local = f"/slots/{slot['slot_id']}/settings"
        api(client, "PATCH", subject, {"approval_required": True}, status=403)
        api(client, "PATCH", local, {"approval_required": True}, status=403)
        api(client, "PATCH", subject, {"approval_required": None}, status=422, **user(settings))
        api(client, "PATCH", subject, {"batch_approval_threshold": 0}, status=422, **user(settings))
        api(client, "PATCH", subject, {"approval_required": True, "batch_approval_threshold": 1}, **user(settings))
        pending = submit(client, generation(slot))
        assert pending["status"] == "pending_approval"
        assert len(request_log(gateway)) == 2
        api(client, "POST", f"/runs/{pending['id']}/approve", **user(settings))
        await_run(client, pending)
        api(client, "PATCH", local, {"approval_required": False}, **user(settings))
        assert submit(client, generation(slot, n=2))["status"] == "pending_approval"
        api(client, "PATCH", local, {"batch_approval_threshold": 0}, **user(settings))
        await_run(client, submit(client, generation(slot, n=2)))
        api(client, "PATCH", local, {"approval_required": True}, **user(settings))
        assert submit(client, generation(slot))["status"] == "pending_approval"
        api(client, "PATCH", subject, {"approval_required": False}, **user(settings))
        api(client, "PATCH", local, {"approval_required": None, "batch_approval_threshold": None}, **user(settings))
        assert submit(client, generation(slot, n=2))["status"] == "pending_approval"


def test_edits_direct_delegate_and_single_binding(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slot = create_slot(client)
        slot_id = slot["slot_id"]
        shas = refs_for(client, settings, cache)
        recipe = edit_recipe(slot, shas)
        first = await_run(client, submit(client, recipe))
        path = f"/slots/{slot_id}/edits"
        data = {"base_run_id": first["id"], "expected_head": first["revision_id"], "intent": recipe["intent"],
                "refs": recipe["refs"], "prompt": "保留眼神，改为暖光。", "change_note": "调整光线", "action": "direct"}
        api(client, "POST", path, data, status=403)
        direct = api(client, "POST", path, data, status=201, **user(settings))
        assert direct["revision"]["author"] == "user" and direct["revision"]["binding_status"] == "bound"
        run = await_run(client, direct["run"])
        assert run["literal"] == direct["revision"]["base_literal"]
        a, b = request_log(gateway)
        assert b["parts"] == [part | {"value": data["prompt"]} if part["name"] == "prompt" else part for part in a["parts"]]
        assert [part["sha256"] for part in b["parts"] if part["name"] == "image[]"] == shas
        stale = api(client, "POST", path, data, status=409, **user(settings))
        assert stale["error"]["details"]["head_revision_id"] == direct["revision"]["id"]
        data["expected_head"] = direct["revision"]["id"]
        for changes in ({"refs": recipe["refs"][::-1]}, {"refs": recipe["refs"][:1]},
                        {"requested_changes": {"model": "edits-v2"}}):
            error = api(client, "POST", path, data | changes, status=422, **user(settings))
            assert "交给 agent" in error["error"]["message"]
        assert len(request_log(gateway)) == 2
        delegated = api(client, "POST", path, data | {"action": "delegate", "refs": recipe["refs"][::-1],
                        "question": "请按反向顺序参考", "assigned_to": "agent", "requested_changes": {"model": "edits-v2"}},
                        status=201, **user(settings))
        assert delegated["revision"]["binding_status"] == "needs_agent"
        assert len(api(client, "GET", f"/slots/{slot_id}")["runs"]) == 2
        [task] = art(client, settings, cache, "requests", "--slot", slot_id, "--status", "open", "--wait")["items"]
        assert task["id"] == delegated["request_id"] and task["run_id"] is None and "edits-v2" in task["question"]
        agent_recipe = edit_recipe(slot, shas[::-1], data["prompt"], model="edits-v2")
        file = write_recipe(tmp_path, agent_recipe)
        result = art(client, settings, cache, "submit", "-f", file, "--request", task["id"], "--wait")
        assert result["revision_id"] == delegated["revision_id"] and result["request_id"] == task["id"]
        assert len(request_log(gateway)) == 3
        duplicate = art(client, settings, cache, "submit", "-f", file, "--request", task["id"], exit_code=2)
        assert duplicate["code"] == "conflict" and duplicate["details"]["run_id"] == result["id"]
        [done] = api(client, "GET", "/requests?status=done")["items"]
        assert done["result_ref"] == done["run_id"] == result["id"] and done["run_status"] == "succeeded"
        api(client, "POST", f"/requests/{task['id']}/cancel", status=409)
        assert len(request_log(gateway)) == 3

        task = api(client, "POST", "/requests", {"slot_id": slot_id, "type": "generate"}, status=201)
        args = {"revision_id": delegated["revision_id"], "literal": agent_recipe["literal"],
                "request_id": task["id"], "draft": True}
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: client.post("/api/v1/runs", json=args), range(4)))
        assert sorted(item.status_code for item in responses) == [201, 409, 409, 409]
        draft = next(item.json() for item in responses if item.status_code == 201)
        assert api(client, "GET", "/requests?status=open")["items"][0]["run_id"] == draft["id"]
        api(client, "POST", f"/runs/{draft['id']}/submit")
        await_run(client, draft)
        assert len(request_log(gateway)) == 4
        art(client, settings, cache, "requests", "--wait", "--timeout", "0.1", exit_code=5)


def test_conversation_handoff_without_claim_and_real_progress(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slot = create_slot(client)
        sid = slot["slot_id"]
        file = write_recipe(tmp_path, generation(slot))
        first = art(client, settings, cache, "submit", "-f", file, "--agent", "Claude",
                    "--agent-model", "talk-model", "--wait")
        image = first["images"][0]["id"]
        monkeypatch.setenv("STUDIO_AGENT_NAME", "Gemini")
        art(client, settings, cache, "handoff", "--slot", sid, "--text", "保留表情，下一轮只讨论构图")
        art(client, settings, cache, "review", "add", "--slot", sid, "--images", image, "--question", "脸部如何？")
        art(client, settings, cache, "annotate", "--image", image, "--source", "user-feedback", "--text", "保留这张的表情")
        assert not api(client, "GET", f"/packets/manifest?run_id={first['id']}&blind=true")["annotations"]
        api(client, "PATCH", f"/slots/{sid}/settings", {"approval_required": True}, **user(settings))
        task = api(client, "POST", "/requests", {"slot_id": sid, "type": "generate",
                   "revision_id": first["revision_id"], "assigned_to": "Claude"}, status=201)
        qid = task["id"]
        second = art(client, settings, cache, "submit", "-f", file, "--request", qid, "--agent", "Codex",
                     "--agent-model", "Astra", "--wait")
        assert second["status"] == "pending_approval"
        handoff = art(client, settings, cache, "resume")
        assert handoff["handoffs"][0]["summary"] == "保留表情，下一轮只讨论构图"
        assert handoff["handoffs"][0]["author"] == "Gemini"
        assert handoff["recent_revisions"][0]["author"] == "Claude"
        assert handoff["recent_revisions"][0]["agent_model"] == "talk-model"
        assert handoff["recent_reviews"][0]["author"] == "Gemini"
        assert handoff["unresolved_notes"][0]["note_source"] == "user_feedback"
        [active] = handoff["requests"]
        assert active["submitted_by"] == "Codex" and active["agent_model"] == "Astra"
        assert active["status"] == "pending_approval" and active["finished_at"] is None
        assert active["assigned_to"] == "Claude" and "Claude" in active["assignment_hint"]
        api(client, "POST", f"/runs/{second['id']}/reject", {"reason": "换方案"}, **user(settings))
        feed = api(client, "GET", "/inbox")["items"]
        assert next(r for r in feed if r["item_id"] == qid)["status"] == "cancelled"
        assert api(client, "GET", "/requests?status=done")["items"] == []
        task2 = api(client, "POST", "/requests", {"slot_id": sid, "type": "review"}, status=201)
        art(client, settings, cache, "requests", "finish", task2["id"])
        matched = art(client, settings, cache, "requests", "--status", "done", "--id", task2["id"],
                      "--wait", "--timeout", "0")
        assert not matched["timed_out"] and matched["items"][0]["id"] == task2["id"]
        assert len(request_log(gateway)) == 1


def test_independent_review_final_and_w3c_decisions(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slot = create_slot(client)
        first, second = [await_run(client, submit(client, generation(slot)))["images"][0] for _ in range(2)]
        assert first["asset_sha"] == second["asset_sha"] and first["id"] != second["id"]
        slot_path = f"/slots/{slot['slot_id']}"
        final = f"{slot_path}/final"
        review = f"/images/{first['id']}/review"
        api(client, "PATCH", review, {"review_state": "shortlisted"}, status=403)
        api(client, "PUT", final, {"image_id": first["id"]}, status=403)
        api(client, "PATCH", review, {"review_state": "shortlisted"}, **user(settings))
        api(client, "PATCH", f"/images/{second['id']}/review", {"review_state": "rejected"}, **user(settings))
        api(client, "PUT", final, {"image_id": second["id"]}, status=409, **user(settings))
        api(client, "PUT", final, {"image_id": first["id"]}, **user(settings))
        api(client, "PATCH", review, {"review_state": "rejected"}, status=409, **user(settings))
        api(client, "PATCH", f"/images/{second['id']}/review", {"review_state": "shortlisted"}, **user(settings))
        api(client, "PUT", final, {"image_id": second["id"], "note": "换候选"}, **user(settings))
        api(client, "PATCH", f"/images/{second['id']}/review", {"review_state": "rejected", "clear_final": True}, **user(settings))
        assert api(client, "GET", slot_path)["final_image_id"] is None
        db = connect(settings.db_path)
        try:
            assert [tuple(row) for row in db.execute("SELECT previous_image_id, image_id FROM slot_final_history ORDER BY id")] == [
                (None, first["id"]), (first["id"], second["id"]), (second["id"], None)]
        finally:
            db.close()

        raw = rotated_jpeg()
        sha = hashlib.sha256(raw).hexdigest()
        uploaded = client.put(f"/api/v1/assets/{sha}/content", content=raw)
        assert uploaded.status_code == 201 and (uploaded.json()["width"], uploaded.json()["height"]) == (40, 80)
        assert client.get(f"/api/v1/assets/{sha}/content").content == raw
        assert Image.open(BytesIO(client.get(f"/api/v1/assets/{sha}/thumb").content)).size == (40, 80)
        image = api(client, "POST", "/operations/import", {"slot_id": slot["slot_id"], "kind": "retouch",
                    "output_asset_sha": sha, "inputs": []}, status=201)["image_id"]
        data = {"image_id": image, "text": "记录批注", "actor_kind": "agent"}
        whole = api(client, "POST", "/annotations", data | {"kind": "whole"}, status=201, **user(settings))
        rect = api(client, "POST", "/annotations", data | {"kind": "rect", "rect": {"x": 10, "y": 21, "w": 30, "h": 59}},
                   status=201, **user(settings))
        point = api(client, "POST", "/annotations", data | {"kind": "point", "point": {"x": 39, "y": 79}},
                    status=201, **user(settings))
        assert whole["actor_kind"] == "user" and whole["w3c"] == {
            "@context": "http://www.w3.org/ns/anno.jsonld", "id": whole["id"], "type": "Annotation",
            "body": {"type": "TextualBody", "value": data["text"]}, "target": image,
        }
        assert rect["w3c"]["target"]["selector"] == {"type": "FragmentSelector", "conformsTo": "http://www.w3.org/TR/media-frags/",
                                                      "value": "xywh=pixel:10,21,30,59"}
        assert point["w3c"]["target"]["selector"]["value"] == "xywh=pixel:39,79,1,1"
        for payload in [{"kind": "point", "point": {"x": 40, "y": 79}},
                        {"kind": "rect", "rect": {"x": 10, "y": 21, "w": 31, "h": 59}},
                        {"kind": "whole", "reply_to": "missing"}]:
            api(client, "POST", "/annotations", data | payload, status=422, **user(settings))
        agent = art(client, settings, cache, "annotate", "--image", image, "--text", "调整脸部轮廓", "--rect", "10,21,30,59")
        another = art(client, settings, cache, "annotate", "--image", image, "--text", "背景改白")
        path = f"/annotations/{agent['id']}"
        api(client, "POST", f"{path}/adopt", status=403)
        adopted = api(client, "POST", f"{path}/adopt", **user(settings))
        assert api(client, "POST", f"{path}/adopt", **user(settings)) == adopted
        assert adopted["adopted_from"] == agent["id"] and adopted["actor_kind"] == "user"
        assert adopted["w3c"] == agent["w3c"] | {"id": adopted["id"]}
        api(client, "POST", f"/annotations/{another['id']}/ignore", **user(settings))
        api(client, "POST", f"{path}/resolve", **user(settings))
        reply = art(client, settings, cache, "annotate", "--image", image, "--text", "收到", "--reply-to", adopted["id"])
        items = art(client, settings, cache, "annotations", "--image", image, "--unresolved")["items"]
        assert [item["number"] for item in items] == [1, 2, 3, 5, 6, 7]
        assert items[3]["disposition"] == "ignored" and items[-1]["reply_to"] == reply["reply_to"]
        api(client, "POST", f"{path}/reopen", **user(settings))
        items = api(client, "GET", f"/annotations?image_id={image}")["items"]
        assert items[3]["w3c"] == agent["w3c"] and items[3]["resolved_at"] is None and items[3]["disposition"] == "adopted"


def test_two_machine_diffs_and_packets(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache_a, cache_b = tmp_path / "machine-a", tmp_path / "machine-b"
    with workbench(settings) as client:
        slot = create_slot(client)
        slot_id = slot["slot_id"]
        shas = refs_for(client, settings, cache_a)
        first = await_run(client, submit(client, edit_recipe(slot, shas)))
        second_recipe = edit_recipe(slot, shas[::-1], "保留微笑，降低暖光。")
        second = await_run(client, submit(client, second_recipe))
        literal = edit_recipe(slot, shas[::-1], second_recipe["prompt"], model="另一个渠道")["literal"]
        file = write_recipe(tmp_path, literal)
        comparison = art(client, settings, cache_b, "submit", "--revision", second["revision_id"], "-f", file, "--wait")
        diff = art(client, settings, cache_a, "run", "diff", second["id"], comparison["id"])
        assert diff["same_revision"] and diff["model_changed"] and not diff["prompt_changed"]
        assert [field["field"] for field in diff["field_changes"]] == ["model"]
        diff = art(client, settings, cache_b, "revision", "diff", first["revision_id"], second["revision_id"])
        assert diff["prompt_changed"] and len(diff["refs_changes"]) == 2 and len(diff["base_literal_diff"]["image_changes"]) == 2
        assert art(client, settings, cache_b, "revision", "show", second["revision_id"])["prompt"] == second_recipe["prompt"]
        image = second["images"][0]["id"]
        secret = "私有结论-不可出现在盲审包-82931"
        private = api(client, "POST", "/annotations", {"image_id": image, "kind": "whole", "text": secret}, status=201, **user(settings))
        reply = art(client, settings, cache_a, "annotate", "--image", image, "--text", "回复这条决定", "--reply-to", private["id"])
        art(client, settings, cache_a, "annotate", "--image", image, "--text", "回复决定的回复", "--reply-to", reply["id"])
        art(client, settings, cache_a, "annotate", "--image", image, "--text", f"引用 {secret}")
        suggestion = art(client, settings, cache_a, "annotate", "--image", image, "--text", "请核对发丝层次")
        api(client, "POST", f"/annotations/{suggestion['id']}/adopt", **user(settings))
        api(client, "PATCH", f"/images/{image}/review", {"review_state": "rejected"}, **user(settings))
        request_data = {"type": "review", "slot_id": slot_id, "selected_image_ids": [image], "question": "这组的头纱形态怎样？"}
        blind = api(client, "POST", "/requests", request_data | {"blind": True}, status=201, **user(settings))
        normal = api(client, "POST", "/requests", request_data, status=201, **user(settings))
        latest = art(client, settings, cache_b, "status")["items"][0]
        assert latest["slot_id"] == slot_id and latest["latest_revision"]["id"] == second["revision_id"]
        assert latest["unresolved_annotations_count"] == 6 and latest["open_requests_count"] == 2
        for text in ("【废稿 / 用户否决记录】不要这张", "【用户反馈｜线条已到位】"):
            art(client, settings, cache_a, "annotate", "--image", image, "--text", text)
        manifest = api(client, "GET", f"/packets/manifest?request_id={blind['id']}&blind=false")
        serialized = json.dumps(manifest, ensure_ascii=False)
        assert manifest["blind"] and [item["id"] for item in manifest["annotations"]] == [suggestion["id"]]
        assert not any(value in serialized for value in [secret, "review_state", "is_final", "disposition", "adopted_from", "回复"])
        for flag in ([], ["--blind"]):
            packet = art(client, settings, cache_b, "packet", "--request", blind["id"], *flag,
                         "--out", tmp_path / f"blind-{len(flag)}")
            text = Path(packet["markdown_path"]).read_text(encoding="utf-8")
            assert packet["blind"] and not any(value in text for value in [secret, "用户决定", "已采纳", "淘汰", "回复"])
            assert len(packet["files"]) == 3 and all(Path(item["path"]).is_file() for item in packet["files"])
            assert "整体 → 脸 → 手 → 服装 → 画风 → 进入版面" in text
        packet = art(client, settings, cache_b, "packet", "--request", normal["id"], "--out", tmp_path / "normal")
        text = Path(packet["markdown_path"]).read_text(encoding="utf-8")
        assert not packet["blind"] and all(value in text for value in (secret, "淘汰", "已采纳", "分工 1", "分工 2"))
        assert art(client, settings, cache_a, "requests", "finish", blind["id"], "--result", "review.md")["status"] == "done"
        assert art(client, settings, cache_b, "requests", "cancel", normal["id"])["status"] == "cancelled"


def test_derived_multi_parent_lineage_and_anchor_reuse(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slot = create_slot(client)
        slot_id = slot["slot_id"]
        first = await_run(client, submit(client, generation(slot)))
        image = first["images"][0]
        reference = refs_for(client, settings, cache)[0]
        file = tmp_path / "derivative.png"
        Image.new("RGB", (480, 420), "navy").save(file)
        derived = art(client, settings, cache, "derive", "import", file, "--slot", slot_id, "--kind", "upscale",
                      "--input-asset", f"{reference}:参考", "--input-image", f"{image['id']}:底图",
                      "--tool", "Upscayl", "--tool-version", "1.0",
                      "--model", "digital-art-4x", "--scale", 4)
        assert derived["final_image_id"] is None and derived["image"]["origin"] == "derived"
        body = {"slot_id": slot_id, "output_asset_sha": derived["image"]["asset_sha"], "kind": "composite", "set_as_final": True,
                "inputs": [{"asset_sha": derived["image"]["asset_sha"], "image_id": derived["image_id"], "role": "超分底图"},
                           {"asset_sha": reference, "role": "参考"}]}
        api(client, "POST", "/operations/import", body, status=403)
        api(client, "POST", "/operations/import", body | {"output_asset_sha": "0" * 64}, status=422, **user(settings))
        api(client, "POST", "/operations/import", body | {"inputs": [{"asset_sha": reference, "image_id": image["id"]}]},
            status=422, **user(settings))
        result = api(client, "POST", "/operations/import", body, status=201, **user(settings))
        assert result["image_id"] == result["final_image_id"]
        assert api(client, "GET", f"/slots/{slot_id}")["final_image_id"] == result["image_id"]
        lineage = api(client, "GET", f"/images/{result['image_id']}/lineage")
        one, two = lineage["inputs"]
        assert lineage["operation"]["kind"] == "composite" and two["asset_sha"] == reference and two["lineage"] is None
        assert one["lineage"]["operation"]["model_name"] == "digital-art-4x"
        recorded_inputs = one["lineage"]["inputs"]
        assert [item["role"] for item in recorded_inputs] == ["参考", "底图"]
        assert recorded_inputs[0]["asset_sha"] == reference
        original = recorded_inputs[1]["lineage"]
        assert original["image"]["id"] == image["id"] and original["revision"]["id"] == first["revision_id"]
        assert original["run"]["attempts"][0]["request_archive"] and original["run"]["literal"] == first["literal"]
        sha = result["image"]["asset_sha"]
        assert "锁定锚点" in api(client, "PUT", f"/assets/{sha}/tags", {"tags": ["锁定锚点"]})["tags"]
        packet = api(client, "GET", f"/packets/manifest?run_id={first['id']}")
        assert [item["sha256"] for item in packet["anchors"]] == [sha]

        prior_call = Studio.call

        def no_upload(self, method, path, **options):
            assert method != "PUT" or not path.endswith("/content")
            return prior_call(self, method, path, **options)

        monkeypatch.setattr(Studio, "call", no_upload)
        file = write_recipe(tmp_path, edit_recipe(slot, [sha], "沿用锁定锚点"))
        art(client, settings, cache, "submit", "-f", file, "--wait")
        assert [part["sha256"] for part in request_log(gateway)[-1]["parts"] if "sha256" in part] == [sha]
        assert api(client, "DELETE", f"/assets/{sha}/tags/锁定锚点")["tags"] == []
