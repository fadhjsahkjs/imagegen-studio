"""HTTP transport and verified local copies for art."""

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from time import monotonic
from uuid import uuid4

import click
import httpx


class ArtError(Exception):
    def __init__(self, code, message, details=None, exit_code=2):
        super().__init__(message)
        self.exit_code = exit_code
        self.body = {"ok": False, "error": {"code": code, "message": message, "details": details}}


def emit(value, as_json, success=True):
    payload = {"ok": True, "data": value} if success else value
    if as_json:
        stream = click.get_binary_stream("stdout")
        stream.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        stream.flush()
    elif success:
        click.echo(value.get("message", json.dumps(value, ensure_ascii=False, indent=2)))
    else:
        click.echo(payload["error"]["message"], err=True)
        if payload["error"]["details"]:
            click.echo(json.dumps(payload["error"]["details"], ensure_ascii=False, indent=2), err=True)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class Studio:
    def __init__(self, server, token, cache):
        if not server:
            raise ArtError("missing_server", "请设置 STUDIO_URL 或 --server")
        if not token:
            raise ArtError("missing_token", "请设置 STUDIO_AGENT_TOKEN 或 --token")
        url = httpx.URL(server)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
            raise ArtError("invalid_server", "工作台地址必须为 HTTP(S) URL")
        self.cache = cache
        self.http = httpx.Client(
            base_url=server.rstrip("/") + "/api/v1/", headers={"Authorization": f"Bearer {token}"},
            timeout=32, trust_env=False, follow_redirects=False,
            transport=httpx.HTTPTransport(retries=0, trust_env=False),
        )

    @staticmethod
    def check(response):
        if response.is_success:
            return response
        try:
            body = response.json()
        except ValueError:
            body = {}
        error = body.get("error", {})
        status = response.status_code
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict"}.get(status, "http_error")
        raise ArtError(error.get("code", code), error.get("message", body.get("detail") or f"工作台返回 HTTP {status}"),
                       error.get("details"), 5 if status >= 500 else 2)

    def call(self, method, path, **options):
        try:
            response = self.http.request(method, path, **options)
            return self.check(response).json()
        except (httpx.HTTPError, ValueError) as error:
            if method == "POST" and (
                path in {"submissions", "runs"} or (path.startswith("runs/") and path.endswith("/submit"))
            ):
                raise ArtError("submission_unconfirmed", "提交结果未确认，请查看最近运行",
                               {"endpoint": path}, 5) from error
            raise ArtError("studio_unreachable", "工作台不可达或回包不完整",
                           {"endpoint": path, "error_type": type(error).__name__}, 5) from error

    def fetch_file(self, path, target, **options):
        # Reserving the requested path protects work copies and read-only caches.
        with target.open("xb") as file:
            try:
                with self.http.stream("GET", path, **options) as response:
                    if not response.is_success:
                        response.read()
                    self.check(response)
                    for chunk in response.iter_bytes():
                        file.write(chunk)
            except BaseException as error:
                file.close()
                target.unlink(missing_ok=True)
                if isinstance(error, httpx.HTTPError):
                    raise ArtError("download_interrupted", "文件下载失败", {"endpoint": path}, 5) from error
                raise

    def add(self, paths, tags=()):
        shas = {path: digest(path) for path in paths}
        checked = self.call("POST", "assets/check", json={"shas": list(dict.fromkeys(shas.values()))})
        missing = set(checked["missing"])
        uploaded = []
        results = []
        for path in paths:
            sha = shas[path]
            was_uploaded = sha in missing
            if was_uploaded:
                mime = "text/html" if path.suffix.lower() in {".html", ".htm"} else "application/octet-stream"
                with path.open("rb") as file:
                    record = self.upload_asset(sha, file, path.stat().st_size, mime)
                missing.remove(sha)
                uploaded.append(sha)
            else:
                record = self.call("GET", f"assets/{sha}")
            if tags:
                record = self.call("PUT", f"assets/{sha}/tags", json={"tags": tags})
            results.append(record | {"path": str(path), "asset_sha": sha, "uploaded": was_uploaded})
        return {"assets": results, "uploaded": uploaded, "existing": checked["existing"]}

    def upload_asset(self, sha, content, size, mime="application/octet-stream"):
        return self.call("PUT", f"assets/{sha}/content", content=content,
                         headers={"Content-Type": mime, "Content-Length": str(size)})

    def wait(self, run_id, timeout):
        deadline = monotonic() + timeout
        while True:
            remaining = max(0, deadline - monotonic())
            run = self.call("GET", f"runs/{run_id}/wait", params={"timeout": min(25, remaining)},
                            timeout=min(25, remaining) + 2)
            if run["status"] not in {"queued", "sent"} or not run["timed_out"]:
                return run
            if monotonic() >= deadline:
                raise ArtError("wait_timeout", "等待到期，可凭运行 ID 继续查询", {"run_id": run_id, "status": run["status"]}, 5)

    def pull(self, sha, out=None):
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ArtError("invalid_sha", "资产 SHA-256 格式无效")
        record = self.call("GET", f"assets/{sha}")
        ext = record["ext"]
        if not re.fullmatch(r"\.?[a-z0-9]{1,8}", ext):
            raise ArtError("invalid_asset", "资产扩展名无效")
        ext = "." + ext.lstrip(".")
        cache = self.cache.expanduser().resolve() / sha[:2] / (sha[2:] + ext)
        cache.parent.mkdir(parents=True, exist_ok=True)
        if not cache.is_file() or digest(cache) != sha:
            self.download(cache, sha, record["bytes"])
        cache.chmod(stat.S_IREAD)
        result = cache
        if out is not None:
            out = out.expanduser().resolve()
            out.mkdir(parents=True, exist_ok=True)
            result = self.work_copy(cache, out, sha, ext)
        return {"asset_sha": sha, "path": str(result), "cache_path": str(cache)}

    def download(self, cache, sha, size):
        resume = cache.with_suffix(cache.suffix + ".part")
        part = cache.with_suffix(cache.suffix + f".{uuid4().hex}.part")
        etag = f'"{sha}"'
        try:
            try:
                shutil.copyfile(resume, part)
            except FileNotFoundError:
                pass
            offset = part.stat().st_size if part.exists() else 0
            if offset >= size:
                offset = 0
            headers = {"Accept-Encoding": "identity"}
            if offset:
                headers |= {"Range": f"bytes={offset}-", "If-Range": etag}
            with self.http.stream("GET", f"assets/{sha}/content", headers=headers) as response:
                if response.status_code not in {200, 206}:
                    response.read()
                    self.check(response)
                if response.headers.get("etag") != etag or (
                    response.status_code == 206
                    and response.headers.get("content-range") != f"bytes {offset}-{size - 1}/{size}"
                ):
                    raise ArtError("invalid_download", "工作台返回的资产校验头不一致", {"asset_sha": sha}, 5)
                with part.open("ab" if response.status_code == 206 else "wb") as file:
                    for chunk in response.iter_bytes():
                        file.write(chunk)
            if part.stat().st_size != size or digest(part) != sha:
                resume.unlink(missing_ok=True)
                raise ArtError("checksum_mismatch", "下载文件 SHA-256 校验失败", {"asset_sha": sha}, 5)
            if cache.exists() and digest(cache) != sha:
                cache.chmod(stat.S_IREAD | stat.S_IWRITE)
            try:
                os.replace(part, cache)
            except PermissionError:
                if not cache.is_file() or digest(cache) != sha:
                    raise
            resume.unlink(missing_ok=True)
        except httpx.HTTPError as error:
            if part.exists():
                os.replace(part, resume)
            raise ArtError("download_interrupted", "下载中断，可续传", {"asset_sha": sha}, 5) from error
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def work_copy(cache, out, sha, ext):
        # Reserve a fresh destination without replacing a user's edited copy.
        for index in range(1_000_000):
            name = sha if index == 0 else f"{sha}-{index}"
            target = out / (name + ext)
            try:
                file = target.open("xb")
            except FileExistsError:
                continue
            try:
                with file, cache.open("rb") as source:
                    shutil.copyfileobj(source, file)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
            return target
        raise ArtError("output_exists", "输出目录中已有过多同名文件")


def run_result(run):
    state = run.get("status")
    if state == "pending_approval":
        return run | {"action_required": "approval", "message": f"运行 {run['id']} 待审批，尚未发图。请确认后批准或拒绝此运行，无需重复提交。"}
    if state in {"failed", "cancelled", "unknown"}:
        message = {"failed": "运行失败", "cancelled": "运行已取消", "unknown": "运行结果未知"}[state]
        raise ArtError(state, message, run, 4 if state == "unknown" else 3)
    return run
