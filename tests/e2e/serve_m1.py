"""Run isolated Studio and fake CPA listeners for the Chromium tests."""

import json
import socket
import sys
from pathlib import Path
from threading import Thread

import uvicorn

from imagegen_studio.config import Settings
from imagegen_studio.fake_gateway import running_gateway
from imagegen_studio.server.app import create_app


def serve(data_dir):
    with running_gateway(data_dir / "fake-cpa") as gateway, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        settings = Settings(
            data_dir=data_dir / "studio", cpa_origin=gateway, cpa_api_key="playwright-cpa-key",
            user_token="playwright-user-token", agent_token="playwright-agent-token",
            cpa_read_timeout=8, cpa_total_timeout=10, scheduler_poll_interval=0.025,
        )
        server = uvicorn.Server(uvicorn.Config(
            create_app(settings), lifespan="on", log_level="warning", ws="none", timeout_graceful_shutdown=3,
        ))

        def stop_on_eof():
            sys.stdin.read()
            server.should_exit = True

        Thread(target=stop_on_eof, daemon=True).start()
        print(json.dumps({"studio": f"http://127.0.0.1:{port}", "gateway": gateway}), flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
