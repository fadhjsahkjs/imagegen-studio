"""Threaded HTTP fixture with durable request logs and socket-level disconnects."""

import base64
import json
import math
import os
import socket
import struct
import zlib
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from urllib.parse import urlsplit
from uuid import uuid4

from .multipart import parse_parts

GENERATIONS = "/v1/images/generations"
EDITS = "/v1/images/edits"
SCENARIOS = {
    "b64", "url", "slow", "disconnect_after_receive", "rate_limit_429",
    "invalid_size", "moderation_rejected", "incomplete_200",
}
USAGE = {"input_tokens": 4, "output_tokens": 8, "total_tokens": 12}


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\x9e\xb7\xe3\xee\xe1\xf9" * 2))
        + chunk(b"IEND", b"")
    )


PNG = _png()


@dataclass(frozen=True)
class Scenario:
    kind: str = "b64"
    delay_seconds: float | None = None
    result: str = "b64"
    retry_after: str | int = 2
    stop_phrase: str = ""
    moderation_status: int = 400
    download: str = "ok"
    signed_download: bool = False

    @classmethod
    def parse(cls, value: str | dict) -> "Scenario":
        if isinstance(value, str):
            value = {"kind": value}
        if not isinstance(value, dict):
            raise ValueError("Scenario must be a name or an object")
        try:
            scenario = cls(**value)
        except TypeError as error:
            raise ValueError(str(error)) from error
        if (
            not isinstance(scenario.kind, str) or scenario.kind not in SCENARIOS
            or not isinstance(scenario.result, str) or scenario.result not in SCENARIOS - {"slow"}
        ):
            raise ValueError("Unknown scenario kind or slow result")
        delay = scenario.delay_seconds
        if delay is not None and (
            type(delay) not in {int, float} or not math.isfinite(delay) or not 0 <= delay <= 10
        ):
            raise ValueError("delay_seconds must be between 0 and 10")
        retry_after = scenario.retry_after
        if not (
            type(retry_after) is int and retry_after >= 0
            or isinstance(retry_after, str) and retry_after
            and retry_after.isascii() and retry_after.isprintable()
        ):
            raise ValueError("retry_after must be non-negative seconds or an HTTP date")
        if type(scenario.moderation_status) is not int or scenario.moderation_status not in (400, 403):
            raise ValueError("moderation_status must be 400 or 403")
        if scenario.download not in ("ok", "fail", "disconnect", "fail_once"):
            raise ValueError("download must be ok, fail, disconnect or fail_once")
        if type(scenario.signed_download) is not bool:
            raise ValueError("signed_download must be a boolean")
        if scenario.stop_phrase not in ("", "submission outcome is unknown", "upstream request failed"):
            raise ValueError("Unknown stop phrase")
        return scenario


class GatewayState:
    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = log_dir
        self.lock = Lock()
        self.in_flight = 0
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.queue: deque[Scenario] = deque()
            self.by_model: dict[str, Scenario] = {}
            self.default = Scenario()
            self.downloads: dict[str, str] = {}
            self.next_id = 1
            self.max_in_flight = 0
            for name in ("requests", "downloads"):
                (self.log_dir / f"{name}.jsonl").write_text("", encoding="utf-8")

    def configure(self, body: dict) -> None:
        if unknown := body.keys() - {"queue", "by_model", "default"}:
            raise ValueError(f"Unknown configuration keys: {sorted(unknown)}")
        queue = body.get("queue", [])
        models = body.get("by_model", {})
        if not isinstance(queue, list) or not isinstance(models, dict):
            raise ValueError("Expected queue array and by_model object")
        queue = deque(Scenario.parse(value) for value in queue)
        by_model = {model: Scenario.parse(value) for model, value in models.items()}
        default = Scenario.parse(body.get("default", "b64"))
        with self.lock:
            self.queue, self.by_model, self.default = queue, by_model, default

    def _append(self, name: str, entry: dict) -> None:
        with (self.log_dir / f"{name}.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())

    def log(self, name: str) -> dict:
        with self.lock:
            with (self.log_dir / f"{name}.jsonl").open(encoding="utf-8") as file:
                entries = [json.loads(line) for line in file]
            if name == "requests":
                return {"requests": entries, "max_in_flight": self.max_in_flight}
            return {name: entries}

    def start_request(self) -> None:
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)

    def finish_request(self) -> None:
        with self.lock:
            self.in_flight -= 1

    def receive(self, entry: dict, model: str | None, header: str | None) -> tuple[str, Scenario]:
        with self.lock:
            if header is not None:
                scenario = Scenario.parse(header)
            elif model in self.by_model:
                scenario = self.by_model[model]
            elif model in SCENARIOS:
                scenario = Scenario(kind=model)
            else:
                scenario = self.queue.popleft() if self.queue else self.default
            request_id = f"fake-{self.next_id:04d}"
            self._append("requests", entry | {
                "request_id": request_id, "scenario": scenario.kind,
                "in_flight_at_receive": self.in_flight,
            })
            # A reset may have cleared the peak while this request was uploading.
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.next_id += 1
            return request_id, scenario

    def new_download(self, behavior: str) -> str:
        token = uuid4().hex
        with self.lock:
            self.downloads[token] = behavior
        return token

    def download(self, token: str, has_authorization: bool, has_cookie: bool) -> str | None:
        with self.lock:
            behavior = self.downloads.get(token)
            if behavior == "fail_once":
                self.downloads[token] = "ok"
                behavior = "fail"
            self._append("downloads", {
                "token": token, "has_authorization": has_authorization,
                "has_cookie": has_cookie, "behavior": behavior,
            })
            return behavior


class GatewayServer(ThreadingHTTPServer):
    def __init__(self, log_dir: Path, port: int):
        self.state = GatewayState(log_dir)
        super().__init__(("127.0.0.1", port), GatewayHandler)
        self.base_url = f"http://127.0.0.1:{self.server_port}"


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: GatewayServer
    timeout = 5

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, payload: bytes, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, status: int, data: dict, **headers: str) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json", **headers)

    def _error(self, status: int, code: str, message: str, **headers: str) -> None:
        self._json(status, {"error": {"code": code, "type": code, "message": message,
                                     "accepted": False}}, **headers)

    def _disconnect(self) -> None:
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.connection.close()

    def _body(self) -> bytes:
        if transfer := self.headers.get("Transfer-Encoding"):
            if transfer.strip().lower() != "chunked" or "Content-Length" in self.headers:
                raise ValueError("Invalid request transfer encoding")
            return self._chunked_body()
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0:
            raise ValueError("Invalid Content-Length")
        return self._read_exactly(length)

    def _read_exactly(self, length: int) -> bytes:
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("Incomplete request body")
        return body

    def _chunked_body(self) -> bytes:
        body = bytearray()
        while True:
            line = self.rfile.readline(8192)
            size_field = line.removesuffix(b"\r\n").split(b";", 1)[0]
            if not line.endswith(b"\r\n") or not size_field or any(
                byte not in b"0123456789abcdefABCDEF" for byte in size_field
            ):
                raise ValueError("Invalid chunk size")
            size = int(size_field, 16)
            if size == 0:
                while (trailer := self.rfile.readline(8192)) != b"\r\n":
                    if not trailer.endswith(b"\r\n"):
                        raise ValueError("Incomplete chunked request trailers")
                return bytes(body)
            body += self._read_exactly(size)
            if self._read_exactly(2) != b"\r\n":
                raise ValueError("Invalid chunk terminator")

    @staticmethod
    def _object(body: bytes) -> dict:
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/__fake/requests", "/__fake/downloads"):
            name = path.rsplit("/", 1)[1]
            self._json(200, self.server.state.log(name))
        elif path.startswith("/downloads/"):
            behavior = self.server.state.download(
                path.removeprefix("/downloads/"),
                "Authorization" in self.headers, "Cookie" in self.headers,
            )
            if behavior == "disconnect":
                self._disconnect()
            elif behavior == "ok":
                self._send(200, PNG, "image/png")
            elif behavior == "fail":
                self._error(503, "download_unavailable", "Fake download unavailable")
            else:
                self._error(404, "not_found", "Unknown download")
        else:
            self._error(404, "not_found", "Unknown endpoint")

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        state = self.server.state
        is_image_request = path in (GENERATIONS, EDITS)
        if is_image_request:
            state.start_request()
        try:
            body = self._body()
            if path == "/__fake/reset":
                state.reset()
                self._json(200, {"ok": True})
            elif path == "/__fake/scenario":
                state.configure(self._object(body))
                self._json(200, {"ok": True})
            elif is_image_request:
                self._generate(path, body)
            else:
                self._error(404, "not_found", "Unknown endpoint")
        except ValueError as error:
            self.close_connection = True
            self._error(400, "invalid_request", str(error), Connection="close")
        finally:
            if is_image_request:
                state.finish_request()

    def _generate(self, path: str, body: bytes) -> None:
        content_type = self.headers.get("Content-Type", "")
        entry = {
            "method": "POST", "path": path, "content_type": content_type, "size_bytes": len(body),
            "has_authorization": "Authorization" in self.headers,
        }
        if path == GENERATIONS:
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise ValueError("Expected application/json")
            fields = self._object(body)
            entry["json"] = fields
        else:
            parts = parse_parts(content_type, body)
            entry["parts"] = parts
            fields = {part["name"]: part["value"] for part in parts if "value" in part}
        model = fields.get("model")
        request_id, scenario = self.server.state.receive(
            entry, model if isinstance(model, str) else None, self.headers.get("X-Fake-Scenario"),
        )
        kind = scenario.result if scenario.kind == "slow" else scenario.kind
        delay = scenario.delay_seconds
        sleep((0.5 if scenario.kind == "slow" else 0) if delay is None else delay)
        headers = {"x-request-id": request_id}

        if kind == "disconnect_after_receive":
            self._disconnect()
        elif kind == "rate_limit_429":
            message = "Rate limit: request was not accepted"
            if scenario.stop_phrase:
                message += f"; {scenario.stop_phrase}"
            self._error(429, "rate_limit", message, **headers, **{"Retry-After": str(scenario.retry_after)})
        elif kind == "invalid_size":
            self._error(400, "invalid_size", "Requested size is invalid", **headers)
        elif kind == "moderation_rejected":
            self._error(scenario.moderation_status, "moderation_rejected",
                        "Prompt rejected by content moderation", **headers)
        elif kind == "incomplete_200":
            self._json(200, {"data": [], "error": {"code": "rate_limit", "accepted": False}}, **headers)
        else:
            count = fields.get("n", 1)
            if isinstance(count, str) and count.isascii() and count.isdecimal():
                count = int(count)
            if type(count) is not int or not 1 <= count <= 64:
                raise ValueError("n must be between 1 and 64")
            if kind == "b64":
                items = [{"b64_json": base64.b64encode(PNG).decode("ascii")} for _ in range(count)]
            else:
                items = [
                    {"url": f"{self.server.base_url}/downloads/{self.server.state.new_download(scenario.download)}"
                            + ("?signature=fake-download-signature" if scenario.signed_download else "")}
                    for _ in range(count)
                ]
            self._json(200, {"data": items, "usage": USAGE}, **headers)


def create_server(log_dir: Path, port: int = 0) -> GatewayServer:
    return GatewayServer(Path(log_dir), port)


@contextmanager
def running_gateway(log_dir: Path):
    """Yield the base URL of a real, dynamically allocated local TCP listener."""
    with create_server(log_dir) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield server.base_url
        finally:
            server.shutdown()
            thread.join(timeout=2)
