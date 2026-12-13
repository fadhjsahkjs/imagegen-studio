"""M1 API and art acceptance through real local TCP listeners."""

import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep

import httpx
import pytest
from click.testing import CliRunner
from PIL import Image

from imagegen_studio.cli.client import Studio
from imagegen_studio.cli.main import cli
from imagegen_studio.config import ModelPolicy, Settings
from imagegen_studio.fake_gateway.server import PNG
from test_m0_foundation import (
    EDITS, GENERATIONS, ROOT, SAMPLE, configure, gateway, request_log, studio_client,
)


def settings_for(tmp_path, gateway, **overrides):
    return Settings(data_dir=tmp_path / "studio", cpa_origin=str(gateway.base_url),
                    cpa_api_key="private-cpa-key", agent_token="m1-agent-token", user_token="m1-user-token",
                    scheduler_poll_interval=0.025, **overrides)


@contextmanager
def workbench(settings):
    with studio_client(settings) as client:
        client.headers["Authorization"] = f"Bearer {settings.agent_token}"
        yield client


def api(client, method, path, body=None, status=200, **kwargs):
    response = client.request(method, "/api/v1" + path, json=body, **kwargs)
    assert response.status_code == status, response.text
    return response.json()


def art(client, settings, cache, *args, exit_code=0):
    result = CliRunner().invoke(cli, [*map(str, args), "--json"], env={
        "STUDIO_URL": str(client.base_url), "STUDIO_AGENT_TOKEN": settings.agent_token,
        "STUDIO_CACHE_DIR": str(cache),
    })
    assert result.exit_code == exit_code, (result.output, result.exception)
    assert not result.stderr_bytes
    value = json.loads(result.output)
    assert value["ok"] is (exit_code == 0)
    return value["data"] if exit_code == 0 else value["error"]


def create_slot(client, **kwargs):
    return api(client, "POST", "/slots/ensure", {"project": "露娜壁纸", "name": "掀头纱"} | kwargs)


def generation(slot, model="m1", *, n=1, **fields):
    body = {"model": model, "prompt": "掀起头纱，保留眼神。", **fields}
    if n is not None:
        body["n"] = n
    return {"branch_id": slot["branch_id"], "prompt": body["prompt"], "intent": "试出首轮候选",
            "literal": {"endpoint": GENERATIONS, "encoding": "json", "body": body}}


def submit(client, recipe, **kwargs):
    return api(client, "POST", "/submissions", recipe | kwargs, status=201)


def await_run(client, run, state="succeeded", timeout=4):
    result = api(client, "GET", f"/runs/{run['id']}/wait?timeout={timeout}")
    assert not result["timed_out"] and result["status"] == state, result
    return result


def write_recipe(tmp_path, recipe):
    path = tmp_path / "配方.json"
    path.write_text(json.dumps(recipe, ensure_ascii=False), encoding="utf-8")
    return path


def wait_for(predicate, timeout=4):
    deadline = monotonic() + timeout
    while not predicate():
        assert monotonic() < deadline, "condition was not reached in time"
        sleep(0.025)


def test_create_slot_reuses_single_children_and_reports_ambiguity(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        first = art(client, settings, cache, "create", "slot", "掀头纱", "--project", "露娜壁纸")
        second = art(client, settings, cache, "create", "slot", "换背景", "--project", first["project_id"])
        assert first["subject_id"] == second["subject_id"] and first["direction_id"] == second["direction_id"]
        detail = art(client, settings, cache, "slot", "show", first["slot_id"])
        assert detail["default_branch_id"] == first["branch_id"]
        assert [branch["name"] for branch in detail["branches"]] == ["main"]
        subject = art(client, settings, cache, "create", "subject", "另一主题", "--project", first["project_id"])
        error = art(client, settings, cache, "create", "slot", "重选", "--project", "露娜壁纸", exit_code=2)
        assert {row["id"] for row in error["details"]["candidates"]} == {subject["id"], first["subject_id"]}
        direction = art(client, settings, cache, "create", "direction", "新方向", "--subject", first["subject_id"])
        error = art(client, settings, cache, "create", "slot", "重选", "--project", "露娜壁纸",
                    "--subject", first["subject_id"], exit_code=2)
        assert {row["id"] for row in error["details"]["candidates"]} == {direction["id"], first["direction_id"]}
        tree = art(client, settings, cache, "tree", "--project", first["project_id"])
        assert tree["projects"][0]["subjects"][0]["directions"][0]["slots"][0]["name"] == "掀头纱"


def test_asset_dedup_literal_edits_pull_and_review(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    cache = tmp_path / "cache"
    reference_files = [SAMPLE / "images" / name for name in ("locked-anchor.png", "hand-pose.png")]
    shas = [hashlib.sha256(path.read_bytes()).hexdigest() for path in reference_files]
    uploads = []
    call = Studio.call

    def observe_put(self, method, path, **options):
        if method == "PUT" and path.endswith("/content"):
            uploads.append(path)
        return call(self, method, path, **options)

    monkeypatch.setattr(Studio, "call", observe_put)
    with workbench(settings) as client:
        slot = create_slot(client)
        added = art(client, settings, cache, "add", *reference_files, "--tag", "参考")
        repeated = art(client, settings, cache, "add", *reference_files)
        assert added["uploaded"] == shas and repeated["existing"] == shas
        assert uploads == [f"assets/{sha}/content" for sha in shas]
        assert [row["tags"] for row in repeated["assets"]] == [["参考"], ["参考"]]

        data = generation(slot, MixedCase={"shape": ["2026", None, {"Upper": False}]}, background=None)
        recipe = write_recipe(tmp_path, data)
        first = art(client, settings, cache, "submit", "-f", recipe, "--wait", "--pull")
        sent = request_log(gateway)[0]
        shown = art(client, settings, cache, "run", "show", first["id"])
        assert shown["literal"] == data["literal"]
        assert sent["json"] == shown["literal"]["body"] and sent["has_authorization"]
        assert shown["cpa_request_id"] == sent["request_id"]
        assert shown["usage"]["total_tokens"] == 12 and shown["elapsed_ms"] >= 0
        [image] = first["images"]
        [file] = first["files"]
        cached = Path(file["path"])
        assert cached.suffix == ".png" and not cached.stat().st_mode & stat.S_IWRITE
        assert hashlib.sha256(cached.read_bytes()).hexdigest() == image["asset_sha"]
        working = art(client, settings, cache, "pull", "--asset", image["asset_sha"], "--out", tmp_path / "out")
        copy = Path(working["files"][0]["path"])
        assert copy.stat().st_mode & stat.S_IWRITE and copy.read_bytes() == cached.read_bytes()
        copy.write_bytes(b"local edit")
        assert cached.read_bytes() == PNG
        redacted = shown["attempts"][0]["response_archive"]["data"][0]["b64_json"]
        assert redacted == {"omitted": True, "asset_sha": image["asset_sha"], "bytes": len(PNG)}

        relative = [os.path.relpath(path, tmp_path) for path in reference_files]
        parts = [
            {"name": "model", "value": "edits-model"},
            {"name": "image[]", "local_path": relative[0], "filename": "脸型.png", "mime": "image/png"},
            {"name": "prompt", "value": "第一张锁定脸型，第二张参考抬手。"},
            {"name": "image[]", "local_path": relative[1], "filename": "手势.png", "mime": "image/png"},
            {"name": "n", "value": "1"},
        ]
        recipe = write_recipe(tmp_path, {
            "branch_id": slot["branch_id"], "prompt": parts[2]["value"],
            "refs": [{"local_path": path, "role": role} for path, role in zip(relative, ("锁脸", "姿势"))],
            "literal": {"endpoint": EDITS, "encoding": "multipart", "parts": parts},
        })
        edited = art(client, settings, cache, "submit", "-f", recipe, "--wait", "--pull")
        shown = api(client, "GET", f"/runs/{edited['id']}")
        wire = request_log(gateway)[1]
        assert wire["path"] == shown["literal"]["endpoint"]
        expected = [{
            "name": part["name"], "filename": part["filename"], "content_type": part["mime"],
            "sha256": part["asset_sha"], "size_bytes": reference_files[shas.index(part["asset_sha"])].stat().st_size,
        } if "asset_sha" in part else part for part in shown["literal"]["parts"]]
        assert wire["parts"] == expected
        assert [part["sha256"] for part in wire["parts"] if "sha256" in part] == shas
        assert edited["images"][0]["id"] != image["id"]
        assert edited["images"][0]["asset_sha"] == image["asset_sha"]
        assert len(uploads) == 2

        other_cache = tmp_path / "second-machine"
        recovered = art(client, settings, other_cache, "status")["items"][0]
        assert recovered["slot_id"] == slot["slot_id"] and recovered["path"]["project"]["name"] == "露娜壁纸"
        assert recovered["latest_revision"]["id"] == edited["revision_id"]
        sha = image["asset_sha"]
        partial = other_cache / sha[:2] / (sha[2:] + ".png.part")
        partial.parent.mkdir(parents=True)
        partial.write_bytes(PNG[:17])
        response = client.get(f"/api/v1/assets/{sha}/content", headers={"Range": "bytes=17-23"})
        assert response.status_code == 206 and response.content == PNG[17:24]
        assert response.headers["etag"] == f'"{sha}"' and response.headers["accept-ranges"] == "bytes"
        pulled = art(client, settings, other_cache, "pull", "--slot", recovered["slot_id"])
        assert Path(pulled["files"][0]["path"]).read_bytes() == PNG and not partial.exists()
        assert Path(pulled["files"][0]["path"]).is_relative_to(other_cache)

        html = tmp_path / "交付页.html"
        html.write_text("<!doctype html><title>整页</title><style>body{color:navy}</style><p>交付</p>", encoding="utf-8")
        review = art(client, settings, cache, "review", "add", "--slot", slot["slot_id"], "--images",
                     image["id"], edited["images"][0]["id"], "--html", html, "--question", "哪张适合封面？")
        assert [item["image_id"] for item in review["items"]] == [image["id"], edited["images"][0]["id"], None]
        feed = api(client, "GET", "/inbox")
        item = next(item for item in feed["items"] if item["item_id"] == review["id"])
        assert item["question"] == "哪张适合封面？" and item["has_html"] and item["needs_action"]
        response = client.get(f"/api/v1/assets/{review['items'][2]['asset_sha']}/html-preview")
        assert response.content == html.read_bytes() and response.headers["content-type"] == "text/html; charset=utf-8"
        directives = response.headers["content-security-policy"].split("; ")
        assert {"default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'",
                "img-src data: blob:", "font-src data: blob:", "media-src data: blob:", "connect-src 'none'",
                "frame-src 'none'", "form-action 'none'", "base-uri 'none'"} <= set(directives)


def test_url_fetch_retry_persists_signed_links_without_leaking_credentials(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    configure(gateway, queue=[{"kind": "url", "download": "fail_once", "signed_download": True}])
    with workbench(settings) as client:
        slot = create_slot(client)
        run = await_run(client, submit(client, generation(slot)), "unknown")
        assert run["stop_reason"] == "download_failed" and not run["images"]
        assert len(request_log(gateway)) == 1
        archive = run["attempts"][0]["response_archive"]
        assert "?[redacted]" in archive["data"][0]["url"]
        assert "fake-download-signature" not in json.dumps(run)
        assert settings.cpa_api_key not in json.dumps(run["attempts"])
    with workbench(settings) as client:
        result = api(client, "POST", f"/runs/{run['id']}/retry-download")
        assert result["status"] == "succeeded" and result["images"][0]["run_id"] == run["id"]
        assert len(request_log(gateway)) == 1
        downloads = gateway.get("/__fake/downloads").json()["downloads"]
        assert [item["behavior"] for item in downloads] == ["fail", "ok"]
        assert all(not item["has_authorization"] and not item["has_cookie"] for item in downloads)


def test_disconnect_is_unknown_and_manual_reconcile_is_idempotent(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    configure(gateway, queue=["disconnect_after_receive"])
    cache = tmp_path / "cache"
    with workbench(settings) as client:
        slot = create_slot(client)
        run = submit(client, generation(slot))
        result = art(client, settings, cache, "wait", run["id"], "--timeout", "3", exit_code=4)
        assert result["details"]["status"] == "unknown"
        assert len(request_log(gateway)) == 1
    with workbench(settings) as client:
        assert api(client, "GET", f"/runs/{run['id']}")["status"] == "unknown"
        assert len(request_log(gateway)) == 1
        other = await_run(client, submit(client, generation(slot)))
        assert [row["json"] for row in request_log(gateway)] == [run["literal"]["body"], other["literal"]["body"]]
        original = SAMPLE / "images" / "a1.png"
        args = ("reconcile", "--run", run["id"], "--file", original, "--index", 0, "--note", "从上游找回")
        reconciled = art(client, settings, cache, *args)
        assert reconciled["status"] == "succeeded" and reconciled["image"]["run_id"] == run["id"]
        assert reconciled["image"]["asset_sha"] == hashlib.sha256(original.read_bytes()).hexdigest()
        assert art(client, settings, cache, *args)["image"]["id"] == reconciled["image"]["id"]
        assert len(request_log(gateway)) == 2


def test_killed_sender_recovers_sent_without_replaying_post(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    configure(gateway, by_model={
        "interrupted": {"kind": "slow", "delay_seconds": 2.5, "result": "disconnect_after_receive"},
    })
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = os.environ | {
        "PYTHONPATH": str(ROOT / "src"), "STUDIO_DATA_DIR": str(settings.data_dir),
        "STUDIO_CPA_ORIGIN": settings.cpa_origin, "STUDIO_CPA_API_KEY": settings.cpa_api_key,
        "STUDIO_AGENT_TOKEN": settings.agent_token, "STUDIO_USER_TOKEN": settings.user_token,
        "STUDIO_SCHEDULER_POLL_INTERVAL": str(settings.scheduler_poll_interval),
        "STUDIO_DEFAULT_MODEL_POLICY": "{}", "STUDIO_MODEL_POLICIES": "{}",
    }
    with (tmp_path / "sender.log").open("wb") as log, subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "imagegen_studio.server.app:create_app", "--factory",
         "--host", "127.0.0.1", "--port", str(port), "--ws", "none", "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=log, stderr=log,
    ) as process, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=0.5,
        headers={"Authorization": f"Bearer {settings.agent_token}"},
    ) as client:
        def listening():
            assert process.poll() is None
            try:
                return client.get("/api/v1/health").is_success
            except httpx.TransportError:
                return False

        try:
            wait_for(listening, timeout=8)
            slot = create_slot(client)
            run = submit(client, generation(slot, "interrupted"))
            wait_for(lambda: len(request_log(gateway)) == 1)
            assert api(client, "GET", f"/runs/{run['id']}")["status"] == "sent"
        finally:
            process.kill()
            process.wait(timeout=5)
    with workbench(settings) as client:
        assert api(client, "GET", "/health")["recovered_sent_runs"] == 1
        recovered = await_run(client, run, "unknown")
        assert recovered["stop_reason"] == "server_restarted_while_sent"
        assert recovered["attempts"][0]["classification"] == "server_restarted_while_sent"
        await_run(client, submit(client, generation(slot, "subsequent-model")))
        assert [row["json"]["model"] for row in request_log(gateway)] == ["interrupted", "subsequent-model"]


@pytest.mark.parametrize(("policy", "stop", "state", "posts"), [
    (ModelPolicy(), "", "failed", 1),
    (ModelPolicy(max_retries=1, retry_delay_seconds=0, retry_whitelist=["rate_limit"]), "", "succeeded", 2),
    (ModelPolicy(max_retries=1, retry_delay_seconds=0, retry_whitelist=["rate_limit"]),
     "submission outcome is unknown", "unknown", 1),
    (ModelPolicy(max_retries=1, retry_delay_seconds=0, retry_whitelist=["rate_limit"]),
     "upstream request failed", "failed", 1),
])
def test_fuse_default_whitelist_and_stop_words(tmp_path, gateway, policy, stop, state, posts):
    settings = settings_for(tmp_path, gateway, model_policies={"fuse": policy})
    configure(gateway, queue=[{"kind": "rate_limit_429", "retry_after": 0, "stop_phrase": stop}, "b64"])
    with workbench(settings) as client:
        run = submit(client, generation(create_slot(client), "fuse"))
        result = art(client, settings, tmp_path / "cache", "wait", run["id"], "--timeout", "4",
                     exit_code={"succeeded": 0, "failed": 3, "unknown": 4}[state])
        detail = result if state == "succeeded" else result["details"]
        assert detail["status"] == state and len(detail["attempts"]) == posts
        assert len(request_log(gateway)) == posts
        assert detail["attempts"][0]["policy_snapshot"]["max_retries"] == policy.max_retries
        if posts == 2:
            assert detail["attempts"][0]["classification"] == "retry_whitelisted"
            assert [row["json"] for row in request_log(gateway)] == [run["literal"]["body"]] * 2


def test_retry_after_delays_post_without_blocking_wait(tmp_path, gateway):
    policy = ModelPolicy(max_retries=1, retry_delay_seconds=0, retry_whitelist=["rate_limit"])
    settings = settings_for(tmp_path, gateway, default_model_policy=policy)
    configure(gateway, queue=[{"kind": "rate_limit_429", "retry_after": 1}, "b64"])
    with workbench(settings) as client:
        started = monotonic()
        run = submit(client, generation(create_slot(client)))
        error = art(client, settings, tmp_path / "cache", "wait", run["id"], "--timeout", "0", exit_code=5)
        assert error["code"] == "wait_timeout" and error["details"]["run_id"] == run["id"]
        assert await_run(client, run)["id"] == run["id"]
        assert monotonic() - started >= 1.0
        assert len(request_log(gateway)) == 2


def test_incomplete_200_is_unknown_even_if_error_matches_retry_policy(tmp_path, gateway):
    policy = ModelPolicy(max_retries=1, retry_delay_seconds=0, retry_whitelist=["rate_limit"])
    settings = settings_for(tmp_path, gateway, default_model_policy=policy)
    configure(gateway, queue=["incomplete_200", "b64"])
    with workbench(settings) as client:
        run = await_run(client, submit(client, generation(create_slot(client))), "unknown")
        assert run["attempts"][0]["status_code"] == 200 and not run["images"]
        assert len(request_log(gateway)) == 1


def test_same_branch_parallel_limits_and_selected_queue_cancel(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    configure(gateway, by_model={model: {"kind": "slow", "delay_seconds": 2} for model in ("A", "B")})
    with workbench(settings) as client:
        slot = create_slot(client)
        first = [submit(client, generation(slot, "A", prompt=f"A{i}")) for i in range(6)]
        second = [submit(client, generation(slot, "B", prompt=f"B{i}")) for i in range(4)]
        wait_for(lambda: len(request_log(gateway)) >= 6)
        active = [r["json"]["model"] for r in request_log(gateway)]
        assert active.count("A") == 4 and active.count("B") == 2
        queue = art(client, settings, tmp_path, "status")["queue"]
        assert (queue["default_model_concurrency"], queue["max_concurrency"]) == (4, 6)
        assert (queue["sent"], queue["queued"], queue["pending_approval"]) == (6, 4, 0)
        ids = [first[4]["id"], first[5]["id"], first[0]["id"], first[4]["id"], "missing"]
        result = art(client, settings, tmp_path, "run", "cancel", *ids)
        assert (result["cancelled"], result["skipped"]) == (2, 2)
        assert [r["status"] for r in result["items"]] == ["cancelled", "cancelled", "sent", "not_found"]
        api(client, "POST", f"/runs/{first[0]['id']}/cancel", status=409)
        api(client, "POST", f"/runs/{second[3]['id']}/cancel")
        for run in (first[4], first[5], second[3]):
            stopped = await_run(client, run, "cancelled")
            assert stopped["attempts"] == [] and stopped["finished_at"] and stopped["sent_at"] is None
        for run in first[:4] + second[:3]:
            await_run(client, run, timeout=7)
        receipts = gateway.get("/__fake/requests").json()
        assert receipts["max_in_flight"] == 6
        assert sorted(item["json"]["prompt"] for item in receipts["requests"]) == [
            "A0", "A1", "A2", "A3", "B0", "B1", "B2",
        ]


def test_cancel_and_claim_have_one_winner(tmp_path, gateway):
    from imagegen_studio.server.scheduler import Scheduler

    settings = settings_for(tmp_path, gateway, disable_scheduler=True)
    with workbench(settings) as client, ThreadPoolExecutor(max_workers=2) as pool:
        slot = create_slot(client)
        scheduler = Scheduler(settings)
        for _ in range(8):
            run = submit(client, generation(slot))
            claim = pool.submit(scheduler.claim)
            cancel = pool.submit(client.post, f"/api/v1/runs/{run['id']}/cancel")
            picked = claim.result(timeout=7)
            code = cancel.result(timeout=7).status_code
            detail = api(client, "GET", f"/runs/{run['id']}")
            if picked:
                assert picked[0] == run["id"] and code == 409 and detail["status"] == "sent"
                assert len(detail["attempts"]) == 1
            else:
                assert code == 200 and detail["status"] == "cancelled" and not detail["attempts"]


def test_chat_wait_approval_and_recheck_branch(tmp_path, gateway, monkeypatch):
    settings = settings_for(tmp_path, gateway)
    monkeypatch.delenv("STUDIO_USER_TOKEN", raising=False)
    with workbench(settings) as client:
        slot = create_slot(client)
        cache = tmp_path / "cache"
        policy = f"/slots/{slot['slot_id']}/settings"
        api(client, "PATCH", policy, {"approval_required": True},
            headers={"Authorization": f"Bearer {settings.user_token}"})
        recipe = write_recipe(tmp_path, generation(slot))
        pending = art(client, settings, cache, "submit", "-f", recipe, "--wait", "--timeout", "0")
        assert pending["status"] == "pending_approval" and pending["action_required"] == "approval"
        rid = pending["id"]
        assert not art(client, settings, cache, "wait", rid, "--timeout", "0")["timed_out"]
        assert not api(client, "GET", f"/runs/{rid}/wait?timeout=0")["timed_out"]
        art(client, settings, cache, "run", "approve", rid, exit_code=2)
        assert request_log(gateway) == []
        monkeypatch.setenv("STUDIO_USER_TOKEN", settings.user_token)
        assert art(client, settings, cache, "run", "approve", rid)["status"] == "queued"
        await_run(client, pending)
        art(client, settings, cache, "run", "approve", rid, exit_code=2)
        next_run = submit(client, generation(slot))
        error = art(client, settings, cache, "submit", "-f", recipe, "--expected-head",
                    pending["revision_id"], exit_code=2)
        assert error["details"]["head_revision_id"] == next_run["revision_id"]
        kept = art(client, settings, cache, "submit", "-f", recipe, "--parent", pending["revision_id"],
                   "--expected-head", next_run["revision_id"])
        child = api(client, "GET", "/revisions/" + kept["revision_id"])
        assert child["parent_id"] == pending["revision_id"] and child["seq"] == 3
        assert child["branch_id"] == slot["branch_id"]
        rejected = art(client, settings, cache, "run", "reject", kept["id"], "--reason", "已改方向")
        assert rejected["status"] == "cancelled" and rejected["reject_reason"] == "已改方向"
        assert len(request_log(gateway)) == 1


def test_parallel_groups_and_database_writes_during_slow_post(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway, model_policies={"slow-model": ModelPolicy(concurrency=2)})
    configure(gateway, by_model={"slow-model": {"kind": "slow", "delay_seconds": 0.65}})
    with workbench(settings) as client:
        slot = create_slot(client)
        slow = [submit(client, generation(slot, "slow-model")) for _ in range(5)]
        for run in slow:
            await_run(client, run)
        receipts = gateway.get("/__fake/requests").json()
        assert len(receipts["requests"]) == 5 and receipts["max_in_flight"] == 2
        assert gateway.post("/__fake/reset").is_success
        configure(gateway, by_model={"slow-model": {"kind": "slow", "delay_seconds": 1.25}})
        slow = [submit(client, generation(slot, "slow-model")) for _ in range(3)]
        wait_for(lambda: len(request_log(gateway)) == 2)
        started = monotonic()
        fast = submit(client, generation(slot, "other-model"))
        await_run(client, fast)
        assert monotonic() - started < 1.0
        assert api(client, "GET", f"/runs/{slow[2]['id']}")["status"] == "queued"
        for run in slow:
            await_run(client, run)
        assert [row["json"]["model"] for row in request_log(gateway)] == [
            "slow-model", "slow-model", "other-model", "slow-model",
        ]


def test_revision_validation_and_atomic_draft_approval(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    with workbench(settings) as client:
        slot = create_slot(client)
        recipe = generation(slot)
        missing = "a" * 64
        edits = {"endpoint": EDITS, "encoding": "multipart", "parts": [
            {"name": "prompt", "value": recipe["prompt"]},
            {"name": "image[]", "asset_sha": missing, "filename": "missing.png", "mime": "image/png"},
        ]}
        for data in (
            recipe | {"prompt": "和字面请求不一致"},
            recipe | {"literal": edits, "refs": [{"asset_sha": missing}]},
            recipe | {"literal": edits, "refs": []},
        ):
            api(client, "POST", "/submissions", data, status=422)
        assert request_log(gateway) == []
        draft = submit(client, recipe, draft=True, expected_head=None)
        assert draft["status"] == "draft"
        api(client, "POST", "/revisions", recipe | {"expected_head": None}, status=409)
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(
                lambda _: client.post(f"/api/v1/runs/{draft['id']}/submit").status_code, range(4),
            ))
        assert sorted(codes) == [200, 409, 409, 409]
        await_run(client, draft)
        assert len(request_log(gateway)) == 1
        comparison = api(client, "POST", "/runs", {
            "revision_id": draft["revision_id"], "literal": generation(slot, "compare")["literal"],
        }, status=201)
        assert await_run(client, comparison)["model_key"] == "compare" and len(request_log(gateway)) == 2
        regulated = api(client, "POST", "/nodes", {
            "kind": "slot", "name": "有单批阈值", "parent_id": slot["direction_id"], "batch_approval_threshold": 1,
        }, status=201)
        user = {"Authorization": f"Bearer {settings.user_token}"}
        for n in (2, None):
            run = submit(client, generation(regulated, n=n))
            assert run["status"] == "pending_approval"
            api(client, "POST", f"/runs/{run['id']}/approve", status=403)
            api(client, "POST", f"/runs/{run['id']}/reject", {"reason": "暂缓"}, status=403)
            if n is None:
                cancelled = api(client, "POST", f"/runs/{run['id']}/reject", {"reason": "暂缓"}, headers=user)
                assert cancelled["reject_reason"] == "暂缓" and cancelled["status"] == "cancelled"
            else:
                api(client, "POST", f"/runs/{run['id']}/approve", headers=user)
                assert len(await_run(client, run)["images"]) == n
        assert len(request_log(gateway)) == 3


def test_asset_type_checksum_and_thumbnail_dimensions(tmp_path, gateway):
    settings = settings_for(tmp_path, gateway)
    with workbench(settings) as client:
        buffer = BytesIO()
        Image.new("RGB", (1800, 810), "skyblue").save(buffer, "PNG")
        data = buffer.getvalue()
        sha = hashlib.sha256(data).hexdigest()
        path = f"/api/v1/assets/{sha}/content"
        assert client.put(path, content=b"invalid").status_code == 422
        assert client.put(path, content=data[:-1]).status_code == 422
        first = client.put(path, content=data)
        assert first.status_code == 201 and client.put(path, content=data).status_code == 200
        assert (settings.data_dir / "objects" / sha[:2] / sha[2:]).read_bytes() == data
        assert (first.json()["width"], first.json()["height"]) == (1800, 810)
        for size, edges in (("thumb", (480, 216)), ("medium", (1600, 720))):
            response = client.get(f"/api/v1/assets/{sha}/thumb?size={size}")
            with Image.open(BytesIO(response.content)) as image:
                assert image.format == "WEBP" and image.size == edges
            assert (settings.data_dir / "thumbs" / size / f"{sha}.webp").is_file()
