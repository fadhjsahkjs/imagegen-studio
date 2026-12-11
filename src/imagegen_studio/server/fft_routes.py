"""Run requested FFT reports with bounded concurrency and a hard subprocess timeout."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from .assets import Sha, asset, asset_path
from .auth import require_actor
from .common import APIError, database, encode, invalid, new_id, now
from .images import image_detail
from .runs import Actor

router = APIRouter(dependencies=[Depends(require_actor)])


def calculate(path, timeout):
    env = os.environ | {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).with_name("fft.py")), str(path)],
                                timeout=timeout, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                creationflags=flags, check=True)
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired as error:
        raise APIError(504, "fft_timeout", "频谱检查超时") from error
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        raise APIError(500, "fft_failed", "无法读取图片或计算频谱") from error


async def run_fft(request, path):
    worker = request.app.state.fft_worker
    if worker.locked():
        raise APIError(429, "fft_busy", "另有频谱检查正在运行，请稍后再试")
    async with worker:
        return await run_in_threadpool(calculate, path, request.app.state.settings.fft_timeout)


def source_file(settings, key, *, is_image):
    with database(settings) as db:
        record = image_detail(db, key) if is_image else asset(db, key)
        if record["width"] is None:
            raise invalid("只有图片资产可以进行频谱检查")
        sha = record["asset_sha"] if is_image else key
        return asset_path(db, settings, sha), record


@router.post("/assets/{sha}/fft")
async def asset_fft(sha: Sha, request: Request):
    path, _ = await run_in_threadpool(source_file, request.app.state.settings, sha, is_image=False)
    return await run_fft(request, path)


def save_report(settings, image, actor, report, started):
    operation_id = new_id()
    with database(settings, write=True) as db:
        db.execute("""INSERT INTO operations
            (id, slot_id, kind, status, report_json, tool_name, author, started_at, finished_at)
            VALUES (?, ?, 'fft', 'succeeded', ?, 'NumPy', ?, ?, ?)""",
            (operation_id, image["slot_id"], encode(report), actor, started, now()))
        db.execute("INSERT INTO operation_inputs VALUES (?, 0, ?, ?, '频谱输入')",
                   (operation_id, image["asset_sha"], image["id"]))
    return operation_id


@router.post("/images/{image_id}/fft")
async def image_fft(image_id: str, request: Request, actor: Actor):
    settings = request.app.state.settings
    path, image = await run_in_threadpool(source_file, settings, image_id, is_image=True)
    started = now()
    report = await run_fft(request, path)
    operation_id = await run_in_threadpool(save_report, settings, image, actor, report, started)
    return report | {"operation_id": operation_id}
