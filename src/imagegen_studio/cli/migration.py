"""Transfer only missing objects for a confirmed migration manifest."""

import hashlib
from io import BytesIO
from pathlib import Path

from ..migration import ImportManifest, file_sha, legacy_preview, read_source_path
from .client import ArtError


def apply_manifest(studio, manifest, root):
    originals, previews = manifest.required_assets()
    if studio.call("GET", "session")["actor_kind"] != "user":
        raise ArtError("forbidden", "此操作需要用户令牌")
    shas = sorted(originals.keys() | previews.keys())
    for start in range(0, len(shas), 256):
        missing = studio.call("POST", "assets/check", json={"shas": shas[start:start + 256]})["missing"]
        for sha in missing:
            upload_missing(studio, sha, root, originals.get(sha, []), previews.get(sha, []))
    payload = manifest.model_dump(mode="json", by_alias=True, exclude={"source_root"})
    return studio.call("POST", "imports/apply", json=payload)


def upload_missing(studio, sha, root, originals, previews):
    paths = set()
    for item in originals:
        if item.rel_path in paths:
            continue
        paths.add(item.rel_path)
        try:
            path = read_source_path(root, item.rel_path)
            if path.stat().st_size != item.bytes or file_sha(path) != sha:
                continue
        except (OSError, ValueError):
            continue
        with path.open("rb") as content:
            studio.upload_asset(sha, content, item.bytes)
        return
    for item in previews:
        paths.add(item.rel_path)
        try:
            path = read_source_path(root, item.rel_path)
            if file_sha(path) != item.sha256:
                continue
            output = BytesIO()
            legacy_preview(path, output)
        except (OSError, ValueError):
            continue
        if hashlib.sha256(output.getbuffer()).hexdigest() == sha:
            studio.upload_asset(sha, output.getvalue(), output.tell(), "image/png")
            return
    raise ArtError("missing_asset", "来源文件缺失或与扫描清单不符",
                   {"missing_shas": [sha], "rel_paths": sorted(paths)})


def read_manifest(path):
    manifest = ImportManifest.model_validate_json(path.read_bytes(), strict=True)
    if unconfirmed := manifest.unconfirmed():
        raise ArtError("conflict", "请先确认清单中的歧义项",
                       {"status": 409, "unconfirmed": unconfirmed})
    manifest.summary = manifest.statistics()
    manifest.manifest_sha = manifest.semantic_sha()
    root = Path(manifest.source_root).expanduser().resolve() if manifest.source_root else path.resolve().parent
    return manifest, root
