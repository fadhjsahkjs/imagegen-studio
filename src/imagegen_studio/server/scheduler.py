"""Single-process sender with explicit retry and output recovery."""

import asyncio
import base64
import json
import logging
import math
import os
import re
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from time import monotonic
from urllib.parse import urlsplit

import httpx

from .assets import asset_path, staging, store_image
from .common import APIError, conflict, database, encode, now
from .runs import add_image, require_status, run_detail, run_images, run_row

log = logging.getLogger(__name__)
UNKNOWN_PHRASE = "submission outcome is unknown"
STOP_PHRASE = "upstream request failed"


def pending_downloads(settings, run_id):
    return settings.data_dir / "pending-downloads" / (sha256(run_id.encode()).hexdigest() + ".json")


def save_downloads(settings, run_id, links, complete_if_downloaded):
    target = pending_downloads(settings, run_id)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    part = staging(settings)
    try:
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            file.write(encode({"links": links, "complete_if_downloaded": complete_if_downloaded}))
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def redact(value, key, output_assets=None):
    if isinstance(value, dict):
        result = {}
        for field, item in value.items():
            field_name = redact(field, key)
            if field.casefold() in {"authorization", "api_key", "apikey", "cookie", "set-cookie"}:
                result[field_name] = "[redacted]"
            elif field == "b64_json" and output_assets is not None:
                found = output_assets.get(id(value), {})
                result[field_name] = {"omitted": True, "asset_sha": found.get("sha256"), "bytes": found.get("bytes")}
            else:
                result[field_name] = redact(item, key, output_assets)
        return result
    if isinstance(value, list):
        return [redact(item, key, output_assets) for item in value]
    if isinstance(value, str):
        clean = value.encode("utf-8", errors="replace").decode()
        clean = re.sub(r"(https?://[^\s?#<>\"]+)[?#][^\s<>\"]*", r"\1?[redacted]", clean, flags=re.I)
        return clean.replace(key, "[redacted]") if key else clean
    return value


def retry_at(response, policy):
    after = response.headers.get("retry-after", "")
    delay = 0.0
    try:
        if after.isdecimal():
            delay = int(after)
        elif after:
            date = parsedate_to_datetime(after)
            delay = (date - datetime.now(UTC)).total_seconds()
        when = datetime.now(UTC) + timedelta(seconds=max(delay, policy.retry_delay_seconds))
    except (ValueError, TypeError):
        when = datetime.now(UTC) + timedelta(seconds=policy.retry_delay_seconds)
    except OverflowError:
        when = datetime.max.replace(tzinfo=UTC)
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def classify_error(response, body, policy, ordinal):
    error = body.get("error") if isinstance(body, dict) else None
    evidence = response.text.casefold()
    if error is not None:
        evidence += " " + encode(error).casefold()
    if UNKNOWN_PHRASE in evidence:
        return "unknown", "submission_outcome_unknown", None
    stop = STOP_PHRASE in evidence
    accepted = error.get("accepted") if isinstance(error, dict) else None
    fields = [error.get(name) for name in ("code", "message") if isinstance(error, dict)]
    text = " ".join(value.casefold() for value in fields if isinstance(value, str))
    denied = response.status_code in {400, 403} and (
        "moderation" in text or ("size" in text and "invalid" in text)
    )
    explicit = accepted is False or (accepted is not True and (denied or "request was not accepted" in text))
    if stop:
        return ("failed" if explicit else "unknown"), "upstream_request_failed", None
    unaccepted = explicit or (bool(text) and accepted is not True and response.status_code in {429, 503})
    if not unaccepted:
        return "unknown", "unconfirmed_error", None
    if not denied and ordinal < policy.max_retries and any(word.casefold() in text for word in policy.retry_whitelist):
        return "queued", "retry_whitelisted", retry_at(response, policy)
    return "failed", "not_accepted", None


def finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Invalid JSON number")
    return result


def valid_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


class Scheduler:
    def __init__(self, settings):
        self.settings = settings
        self.in_flight = Counter()
        self.work = set()
        self.downloading = set()
        self.loop = None

    def start(self):
        if self.settings.cpa_origin and not self.settings.disable_scheduler:
            self.loop = asyncio.create_task(self.poll())

    async def stop(self):
        if self.loop is not None:
            self.loop.cancel()
            await asyncio.gather(self.loop, return_exceptions=True)
        active = list(self.work)
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)

    def policy(self, model):
        return self.settings.model_policies.get(model, self.settings.default_model_policy)

    def claim(self):
        blocked = [model for model, count in self.in_flight.items() if count >= self.policy(model).concurrency]
        ts = now()
        with database(self.settings, write=True) as db:
            run = db.execute("""
                UPDATE runs SET status = 'sent', sent_at = ?, next_attempt_at = NULL, stop_reason = NULL
                WHERE id = (
                    SELECT id FROM runs WHERE status = 'queued'
                        AND (next_attempt_at IS NULL OR julianday(next_attempt_at) <= julianday(?))
                        AND model_key NOT IN (SELECT value FROM json_each(?))
                    ORDER BY created_at, rowid LIMIT 1
                ) AND status = 'queued' RETURNING id, model_key, literal_json
            """, (ts, ts, encode(blocked))).fetchone()
            if run is None:
                return None
            ordinal = db.execute(
                "SELECT COALESCE(max(ordinal), -1) + 1 FROM attempts WHERE run_id = ?", (run["id"],)
            ).fetchone()[0]
            policy = self.policy(run["model_key"])
            literal = json.loads(run["literal_json"])
            db.execute("""
                INSERT INTO attempts (run_id, ordinal, request_archive_json, policy_snapshot_json)
                VALUES (?, ?, ?, ?)
            """, (run["id"], ordinal, encode(redact(literal, self.settings.cpa_api_key)), encode(asdict(policy))))
            return run["id"], run["model_key"], ordinal, literal, policy

    async def poll(self):
        while True:
            try:
                # Keep the whole generation pipeline bounded, including decoding and saving outputs.
                while len(self.work) < self.settings.max_concurrency and (claim := self.claim()):
                    self.in_flight[claim[1]] += 1
                    task = asyncio.create_task(self.send(*claim))
                    self.work.add(task)
                    task.add_done_callback(self.work.discard)
            except Exception:
                log.exception("Could not claim a queued run")
            await asyncio.sleep(self.settings.scheduler_poll_interval)

    def client(self):
        return httpx.AsyncClient(
            follow_redirects=False, transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
            trust_env=False,
            timeout=httpx.Timeout(self.settings.cpa_read_timeout, connect=self.settings.cpa_connect_timeout),
        )

    async def post(self, literal):
        settings = self.settings
        headers = {"Authorization": f"Bearer {settings.cpa_api_key}"} if settings.cpa_api_key else {}
        url = settings.cpa_origin + literal["endpoint"]
        async with asyncio.timeout(settings.cpa_total_timeout), self.client() as client:
            if literal["encoding"] == "json":
                return await client.post(url, headers=headers, json=literal["body"])
            with ExitStack() as stack:
                with database(settings) as db:
                    paths = {p["asset_sha"]: asset_path(db, settings, p["asset_sha"])
                             for p in literal["parts"] if "asset_sha" in p}
                files = []
                for part in literal["parts"]:
                    if "asset_sha" in part:
                        file = stack.enter_context(paths[part["asset_sha"]].open("rb"))
                        files.append((part["name"], (part["filename"], file, part["mime"])))
                    else:
                        files.append((part["name"], (None, part["value"])))
                return await client.post(url, headers=headers, files=files)

    def record_response(self, db, run_id, ordinal, response, body, output_assets, elapsed, classification):
        key = self.settings.cpa_api_key
        request_id = None
        if response is not None:
            request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
        if request_id is None and isinstance(body, dict) and isinstance(body.get("request_id"), str):
            request_id = body["request_id"]
        archive = encode(redact(body, key, output_assets)) if body is not None else None
        usage = redact(body.get("usage"), key) if isinstance(body, dict) else None
        db.execute("""
            UPDATE attempts SET response_archive_json = ?, status_code = ?, elapsed_ms = ?,
                cpa_request_id = ?, usage_json = ?, classification = ?, ended_at = ?
            WHERE run_id = ? AND ordinal = ?
        """, (archive, response.status_code if response is not None else None, elapsed,
              redact(request_id, key), encode(usage) if usage is not None else None, classification,
              now() if classification else None, run_id, ordinal))

    def finish(self, run_id, ordinal, outcome, response, body, output_assets, elapsed):
        status, reason, next_at = outcome
        with database(self.settings, write=True) as db:
            self.record_response(db, run_id, ordinal, response, body, output_assets, elapsed, reason)
            db.execute("""
                UPDATE runs SET status = ?, stop_reason = ?, next_attempt_at = ?, finished_at = ?
                WHERE id = ? AND status = 'sent'
            """, (status, reason if status != "succeeded" else None, next_at,
                  None if next_at is not None else now(), run_id))

    async def send(self, run_id, model, ordinal, literal, policy):
        response = body = None
        output_assets = {}
        started = monotonic()
        elapsed = None
        try:
            try:
                response = await self.post(literal)
            finally:
                elapsed = int((monotonic() - started) * 1000)
                self.in_flight[model] -= 1
                if not self.in_flight[model]:
                    del self.in_flight[model]
            try:
                body = response.json(parse_constant=finite_float, parse_float=finite_float)
            except (ValueError, UnicodeError, RecursionError):
                body = None
            if response.status_code == 200:
                outcome = await self.process_outputs(run_id, ordinal, response, body, output_assets, elapsed)
            else:
                outcome = classify_error(response, body, policy, ordinal)
            self.finish(run_id, ordinal, outcome, response, body, output_assets, elapsed)
        except asyncio.CancelledError:
            self.finish(run_id, ordinal, ("unknown", "sender_stopped", None), response, body, output_assets, elapsed)
            raise
        except (httpx.HTTPError, TimeoutError):
            self.finish(run_id, ordinal, ("unknown", "transport_error", None), response, body, output_assets, elapsed)
        except Exception:
            # Avoid logging exception text containing signed URLs, request fields or credentials.
            log.error("Sender could not finish run %s", run_id)
            self.finish(run_id, ordinal, ("unknown", "sender_error", None), response, body, output_assets, elapsed)

    async def process_outputs(self, run_id, ordinal, response, body, output_assets, elapsed):
        outputs = body.get("data") if isinstance(body, dict) and not body.get("error") else None
        if not isinstance(outputs, list) or not outputs:
            return "unknown", "invalid_output", None
        with database(self.settings) as db:
            count = run_row(db, run_id)["expected_count"]
        complete = count is None or count == len(outputs)
        links = {}
        for index, item in enumerate(outputs):
            if isinstance(item, dict) and valid_url(item.get("url")):
                links[index] = item["url"]
            if isinstance(item, dict) and "b64_json" in item:
                try:
                    data = base64.b64decode(item["b64_json"], validate=True)
                    asset = await asyncio.to_thread(store_image, self.settings, data)
                except (ValueError, TypeError, APIError):
                    complete = complete and index in links
                else:
                    output_assets[id(item)] = asset
                    self.attach(run_id, index, asset["sha256"], "sent")
                    links.pop(index, None)
            elif index not in links:
                complete = False
        if links:
            save_downloads(self.settings, run_id, links, complete)
            with database(self.settings, write=True) as db:
                self.record_response(db, run_id, ordinal, response, body, output_assets, elapsed, None)
            if not await self.fetch_links(run_id, links, "sent"):
                return "unknown", "download_failed", None
            pending_downloads(self.settings, run_id).unlink(missing_ok=True)
        if not complete:
            return "unknown", "incomplete_output", None
        return "succeeded", "succeeded", None

    def attach(self, run_id, ordinal, sha, expected_status):
        with database(self.settings, write=True) as db:
            run = run_row(db, run_id)
            if run["status"] == expected_status:
                existing = db.execute("SELECT 1 FROM images WHERE run_id = ? AND ordinal = ?",
                                      (run_id, ordinal)).fetchone()
                if not existing:
                    add_image(db, run, ordinal, sha, "generated")

    async def fetch_links(self, run_id, links, expected_status):
        with database(self.settings) as db:
            existing = {image["ordinal"] for image in run_images(db, run_id)}
        complete = True
        for ordinal, url in links.items():
            if ordinal in existing:
                continue
            try:
                async with asyncio.timeout(self.settings.cpa_total_timeout), self.client() as client:
                    response = await client.get(url)
                    response.raise_for_status()
                image = await asyncio.to_thread(store_image, self.settings, response.content)
            except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, APIError):
                complete = False
            else:
                self.attach(run_id, ordinal, image["sha256"], expected_status)
        return complete

    async def retry_download(self, run_id):
        with database(self.settings) as db:
            require_status(run_row(db, run_id), "unknown")
        target = pending_downloads(self.settings, run_id)
        if run_id in self.downloading:
            raise conflict("正在补取此运行的图片")
        if not target.is_file():
            raise conflict("此运行没有可补取的图片链接")
        saved = json.loads(target.read_text(encoding="utf-8"))
        self.downloading.add(run_id)
        try:
            fetched = await self.fetch_links(run_id, {int(k): url for k, url in saved["links"].items()}, "unknown")
            with database(self.settings, write=True) as db:
                run = run_row(db, run_id)
                if fetched and run["status"] == "unknown":
                    if saved["complete_if_downloaded"]:
                        db.execute("""
                            UPDATE runs SET status = 'succeeded', stop_reason = NULL, finished_at = ?
                            WHERE id = ?
                        """, (now(), run_id))
                    else:
                        db.execute("UPDATE runs SET stop_reason = 'incomplete_output' WHERE id = ?", (run_id,))
                result = run_detail(db, run_id)
            if fetched:
                target.unlink(missing_ok=True)
            return result
        finally:
            self.downloading.discard(run_id)
