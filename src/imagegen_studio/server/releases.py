"""Serve administrator-published wheels only. No package upload or install API."""

import json
import re
from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..releases import Release, version_parts
from .auth import require_actor
from .common import missing

router = APIRouter(prefix="/art", dependencies=[Depends(require_actor)])
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def root(request: Request) -> Path:
    folder = request.app.state.settings.art_release_dir
    if not folder or not folder.is_dir():
        raise missing("此工作台未配置 art 发布目录")
    return folder.resolve()


def wheel(folder: Path, filename: str) -> Path:
    match = re.fullmatch(r"imagegen_studio-([0-9.]{5,29})-py3-none-any\.whl", filename)
    if match:
        try:
            version_parts(match[1])
            path = folder / filename
            if not path.is_symlink() and path.is_file() and path.resolve().parent == folder:
                return path
        except ValueError:
            pass
    raise missing("未找到该版本的 art 安装包")


@router.get("/latest")
def latest(request: Request):
    folder = root(request)
    manifest = folder / "latest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise missing("尚未发布 art 安装包")
    try:
        data = Release(**json.loads(manifest.read_text(encoding="utf-8")))
        if wheel(folder, data.filename).stat().st_size != data.size:
            raise ValueError()
    except (OSError, TypeError, ValueError) as err:
        raise HTTPException(503, "art 发布清单与安装包不一致") from err
    return JSONResponse(asdict(data), headers=PRIVATE)


@router.get("/{filename}")
def download(filename: str, request: Request):
    return FileResponse(wheel(root(request), filename), filename=filename,
                        media_type="application/octet-stream", headers=PRIVATE)
