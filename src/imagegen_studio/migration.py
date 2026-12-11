"""Read source files and describe the evidence needed for a reversible import."""

import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from tempfile import NamedTemporaryFile
from typing import Literal

from PIL import Image, ImageOps
from pydantic import NonNegativeInt, field_validator, model_validator

from .seeds import ID, SHA, Record, SeedManifest, Text, validate_seed

ORIGINAL_FORMATS = {"PNG", "JPEG", "WEBP"}
OTHER_IMAGE_EXTENSIONS = {".svg", ".heic", ".heif", ".avif", ".dng", ".cr2", ".nef", ".arw"}
LEVELS = ("project", "subject", "direction", "slot", "branch")
FINAL_DIRECTORIES = {"final", "finals", "定稿"}
EVIDENCE_COLLECTIONS = {"revisions": "recipes", "runs": "logs", "images": "images", "annotations": "annotations",
                        "files": "files"}


def relative_path(value: str, *, allow_root=False) -> str:
    if value == "." and allow_root:
        return value
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or path.as_posix() != value
            or ".." in path.parts or any(char in value for char in ("\\", ":", "\0"))):
        raise ValueError("需要规范的相对 POSIX 路径")
    return value


class Target(Record):
    project: Text
    subject: Text
    direction: Text
    slot: Text | None
    branch: Text

    def names(self):
        return tuple(getattr(self, kind) for kind in LEVELS)


class SourceFile(Record):
    rel_path: Text
    sha256: SHA
    bytes: NonNegativeInt

    @field_validator("rel_path")
    @classmethod
    def validate_path(cls, value):
        return relative_path(value)


class Item(SourceFile):
    source_key: Text
    target: Target
    origin: Literal["imported"] = "imported"
    set_as_final: bool = False
    note: str = ""
    evidence: list[str] = []
    ambiguous: bool = False
    ambiguity_reason: str | None = None
    confirmed: bool = False
    parent_id: ID | None = None
    run_id: ID | None = None
    seed_package: str | None = None
    seed_image_id: ID | None = None


class LegacyItem(SourceFile):
    source: Text | None = None
    include_asset: bool = False
    preview_sha: SHA | None = None
    note: str = ""


class SeedPackage(Record):
    rel_dir: str
    seed: SeedManifest
    evidence: list[str] = []

    @field_validator("rel_dir")
    @classmethod
    def validate_dir(cls, value):
        return relative_path(value, allow_root=True)

    def source_key(self, kind, identifier):
        return f"seed:{self.rel_dir}:{kind}:{identifier}"

    def inventory(self):
        return {
            file.sha256: SourceFile(rel_path=(PurePosixPath(self.rel_dir) / file.path).as_posix(),
                                    sha256=file.sha256, bytes=file.bytes)
            for file in self.seed.files
        }


class ImportManifest(Record):
    schema_version: Literal[1]
    source: Text
    source_root: str | None = None
    generated_at: str | None = None
    manifest_sha: SHA | None = None
    seed_packages: list[SeedPackage] = []
    items: list[Item] = []
    legacy_items: list[LegacyItem] = []
    summary: dict[str, NonNegativeInt] = {}

    @model_validator(mode="after")
    def validate_keys(self):
        for values in ([item.source_key for item in self.items],
                       [item.rel_path for item in self.legacy_items],
                       [package.rel_dir for package in self.seed_packages]):
            if len(set(values)) != len(values):
                raise ValueError("清单包含重复来源键、旧图路径或种子目录")
        if any(item.source not in (None, self.source) for item in self.legacy_items):
            raise ValueError("旧图来源与清单来源不一致")
        return self

    def unconfirmed(self):
        return [{"source_key": item.source_key, "reason": item.ambiguity_reason}
                for item in self.items if item.ambiguous and not item.confirmed]

    def files(self):
        by_path = {}
        sizes = {}
        inventory = [*self.items, *self.legacy_items]
        for package in self.seed_packages:
            inventory.extend(package.inventory().values())
        for file in inventory:
            previous = by_path.setdefault(file.rel_path, file)
            if ((previous.sha256, previous.bytes) != (file.sha256, file.bytes)
                    or sizes.setdefault(file.sha256, file.bytes) != file.bytes):
                raise ValueError(f"清单文件哈希或字节数不一致：{file.rel_path}")
        return by_path

    def required_assets(self):
        originals = defaultdict(list)
        for item in self.items:
            originals[item.sha256].append(item)
        for package in self.seed_packages:
            for sha, file in package.inventory().items():
                originals[sha].append(file)
        for item in self.legacy_items:
            if item.include_asset:
                originals[item.sha256].append(item)
        previews = defaultdict(list)
        for item in self.legacy_items:
            if item.preview_sha:
                previews[item.preview_sha].append(item)
        return originals, previews

    def statistics(self):
        files = self.files()
        sizes = {file.sha256: file.bytes for file in files.values()}
        return {
            "total_files": len(files),
            "dedup_bytes": sum(sizes.values()),
            "mapped_slots": len({item.target.names()[:4] for item in self.items if item.target.slot}),
            "unconfirmed": len(self.unconfirmed()),
            "legacy_indexed": len(self.legacy_items),
        }

    def semantic_sha(self):
        content = self.model_dump(mode="json", by_alias=True, exclude={
            "source_root", "generated_at", "manifest_sha", "summary",
        })
        content["items"].sort(key=lambda item: item["source_key"])
        content["legacy_items"].sort(key=lambda item: item["rel_path"])
        content["seed_packages"].sort(key=lambda package: package["rel_dir"])
        for item in content["legacy_items"]:
            item["source"] = self.source
        for package in content["seed_packages"]:
            for key, rows in package["seed"].items():
                if isinstance(rows, list):
                    rows.sort(key=lambda row: row.get("id", row.get("path")))
        return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()


def file_sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def regular_source_path(path: Path) -> bool:
    info = path.lstat()
    return not (path.is_symlink() or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def read_source_path(root: Path, rel_path: str) -> Path:
    path = root
    for part in PurePosixPath(relative_path(rel_path)).parts:
        path = path / part
        if not regular_source_path(path):
            raise ValueError(f"来源路径包含链接：{rel_path}")
    if not path.is_file():
        raise ValueError(f"来源路径不是文件：{rel_path}")
    return path


def legacy_preview(path: Path, output):
    with Image.open(path) as image:
        preview = ImageOps.exif_transpose(image)
        preview.thumbnail((768, 768), Image.Resampling.LANCZOS)
        preview.convert("RGBA").save(output, "PNG")


def seed_targets(package: SeedPackage):
    seed = package.seed
    names = {row.id: row.name for row in seed.projects}
    subjects = {row.id: (names[row.project_id], row.name) for row in seed.subjects}
    directions = {row.id: (*subjects[row.subject_id], row.name) for row in seed.directions}
    slots = {row.id: (*directions[row.direction_id], row.name) for row in seed.slots}
    branches = {row.id: (*slots[row.slot_id], row.name) for row in seed.branches}
    revisions = {row.id: row for row in seed.revisions}
    runs = {row.id: row for row in seed.runs}
    return {image.id: Target(**dict(zip(LEVELS, branches[revisions[runs[image.run_id].revision_id].branch_id],
                                      strict=True))) for image in seed.images}


def seed_items(package: SeedPackage):
    files = package.inventory()
    targets = seed_targets(package)
    finals = {slot.final_image_id for slot in package.seed.slots}
    run_revisions = {run.id: run.revision_id for run in package.seed.runs}
    parents = {revision.id: revision.parent_id for revision in package.seed.revisions}
    return [
        Item(**files[image.asset_sha].model_dump(), source_key=package.source_key("image", image.id),
             target=targets[image.id], set_as_final=image.id in finals, note=image.note or "",
             evidence=[*package.evidence, f"image:{image.id}", f"run:{image.run_id}",
                       f"revision:{run_revisions[image.run_id]}"],
             seed_package=package.rel_dir, seed_image_id=image.id, run_id=image.run_id,
             parent_id=parents[run_revisions[image.run_id]])
        for image in package.seed.images
    ]


def token(value):
    return re.sub(r"[\s_.-]+", "", value.casefold())


def final_evidence(parts, stem):
    for component in parts:
        if component.casefold() in FINAL_DIRECTORIES:
            return f"定稿目录 {component}"
    words = re.split(r"[\s_.-]+", stem.casefold())
    if re.search(r"(?:^|[-_ .])(?:draft|preview|candidate|test)(?:$|[-_ .])|草稿|预览|候选", stem, re.I):
        return None
    if "final" in words or words[-1] == "finals" or (stem.endswith("定稿") and not stem.endswith("未定稿")):
        return "文件名中的定稿标记"
    return None


def loose_item(file: SourceFile, root_name, daily_finals):
    path = PurePosixPath(file.rel_path)
    directories = (root_name, *path.parts[:-1])
    final = final_evidence(directories, path.stem)
    for index, name in enumerate(directories):
        group = token(name)
        if group in {"kh心盘", "kh心盘v2", "khheartv2", "khheart"}:
            context = directories[index + 1:]
            if context and re.fullmatch(r"v[0-9]+", token(context[0])) and token(context[0]) != "v2":
                return None
            labels = {"合成": r"合成(?:图|成品)?\d*|composite\d*", "圆盘": r"(?:圆盘|心盘|disc|disk)\d*",
                      "穹": r"(?:开拓者)?穹\d*|caelus\d*", "星": r"(?:开拓者)?星\d*|stelle\d*"}
            hints = {token(part) for part in (*context, *re.split(r"[\s_.-]+", path.stem))}
            slots = [label for label, pattern in labels.items() if any(re.fullmatch(pattern, hint) for hint in hints)]
            slot = "合成" if "合成" in slots else slots[0] if len(slots) == 1 else None
            reasons = (["无法确定 KH 版位"] if slot is None else []) + (["缺少定稿证据"] if not final else [])
            return proposal(file, Target(project="KH 心盘", subject="开拓者", direction="v2",
                                         slot=slot, branch="main"), name, final, reasons,
                            "未找到可验证的父图或字面请求")
        if group in {"露娜壁纸", "luna", "lunawallpaper", "lunaveilsample"}:
            context = directories[index + 1:]
            branch = next((part.lower() for part in reversed(context) if part.lower() in {"a", "b", "c"}), "main")
            slot = "掀头纱" if "掀头纱" in file.rel_path else None
            return proposal(file, Target(project="露娜壁纸", subject="月下礼服", direction="月夜人像",
                                         slot=slot, branch=branch), name, final,
                            ["缺少修订父子关联证据" + ("，版位待确认" if not slot else "")])
        if group in {"themes", "日报", "日报主题"}:
            context = directories[index + 1:]
            final = daily_finals.get(file.rel_path, final)
            if not final and not any(word in path.stem.casefold() for word in ("final", "定稿", "最终版")):
                return None
            theme = context[0] if context and context[0].casefold() not in FINAL_DIRECTORIES else None
            slot = next((part for part in reversed(context[1:]) if part.casefold() not in FINAL_DIRECTORIES), theme)
            reasons = (["日报主题或版位待确认"] if not theme else []) + (["命名需补充定稿证据"] if not final else [])
            return proposal(file, Target(project="日报", subject=theme or "待确认", direction="定稿",
                                         slot=slot, branch="main"), name, final, reasons)
    return None


def proposal(file, target, folder, final, reasons, note=""):
    return Item(**file.model_dump(), source_key=f"file:{file.rel_path}", target=target, set_as_final=bool(final),
                note=note, evidence=[folder, *([final] if final else [])],
                ambiguous=bool(reasons), ambiguity_reason="；".join(reasons) or None)


def load_package(root, path, name):
    relative = path.relative_to(root).as_posix()
    entry = path / name
    try:
        raw = json.loads(entry.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError):
        if any(token(part) in {"露娜壁纸", "luna", "lunawallpaper", "lunaveilsample"} for part in path.parts):
            raise
        return None
    if not isinstance(raw, dict) or not {"projects", "subjects", "slots"} <= raw.keys():
        return None
    evidence = [entry.relative_to(root).as_posix()]
    if name == "hierarchy.json":
        for key, stem in EVIDENCE_COLLECTIONS.items():
            collection_path = path / (stem + ".json")
            folder = path / stem
            if collection_path.is_file() and regular_source_path(collection_path):
                entries = [collection_path]
            elif key != "files" and folder.is_dir() and regular_source_path(folder):
                entries = sorted(file for file in folder.glob("*.json") if regular_source_path(file))
            else:
                entries = []
            if entries:
                raw[key] = []
            for file in entries:
                data = json.loads(file.read_text(encoding="utf-8-sig"))
                raw[key].extend(data if isinstance(data, list) else [data])
                evidence.append(file.relative_to(root).as_posix())
        raw.setdefault("annotations", [])
    seed = validate_seed(json.dumps(raw, ensure_ascii=False).encode("utf-8"), path)
    return SeedPackage(rel_dir=relative, seed=seed, evidence=evidence)


def daily_final_paths(root, path, names):
    if not any(token(part) in {"themes", "日报", "日报主题"} for part in (root.name, *path.relative_to(root).parts)):
        return {}
    approved = {}
    for name in ("final.json", "finals.json"):
        if name not in names:
            continue
        evidence = (path / name).relative_to(root).as_posix()
        data = json.loads((path / name).read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data = data.get("finals", data.get("final"))
        if isinstance(data, str):
            data = [data]
        if not isinstance(data, list) or any(not isinstance(value, str) for value in data):
            raise ValueError(f"定稿证据须列出相对文件路径：{evidence}")
        for value in data:
            rel = (PurePosixPath(path.relative_to(root).as_posix()) / relative_path(value)).as_posix()
            read_source_path(root, rel)
            approved[rel] = evidence
    return approved


def suggest_luna_slot(item, packages):
    """A unique structured slot can suggest a target while leaving history ambiguous."""
    if item.target.project != "露娜壁纸" or item.target.slot is not None:
        return
    candidates = {
        target.names()[:4] for package in packages if PurePosixPath(item.rel_path).is_relative_to(package.rel_dir)
        for target in seed_targets(package).values() if target.project == "露娜壁纸"
    }
    if len(candidates) == 1:
        names = next(iter(candidates))
        item.target = Target(**dict(zip(LEVELS, (*names, item.target.branch), strict=True)))


def scan_source(source_root: Path, source_name: str, output_manifest: Path) -> dict:
    """Scan regular files only, publishing the manifest outside the source tree."""
    root = source_root.resolve(strict=True)
    output = output_manifest.resolve()
    if not root.is_dir() or output.is_relative_to(root):
        raise ValueError("来源必须是目录，清单必须写到来源目录之外")
    manifest = ImportManifest(schema_version=1, source=source_name, source_root=str(root),
                              generated_at=datetime.now(UTC).isoformat())
    extensions = Image.registered_extensions()
    known_files = {}
    daily_finals = {}
    pictures = []
    previews = {}

    def fail(error):
        raise error

    for directory, folders, names in os.walk(root, onerror=fail):
        path = Path(directory)
        folders[:] = sorted(folder for folder in folders if regular_source_path(path / folder))
        names = sorted(name for name in names if regular_source_path(path / name) and (path / name).is_file())
        daily_finals.update(daily_final_paths(root, path, names))
        for entry in ("manifest.json", "hierarchy.json"):
            if entry in names and (package := load_package(root, path, entry)):
                manifest.seed_packages.append(package)
                known_files.update({file.rel_path: file for file in package.inventory().values()})
                manifest.items.extend(seed_items(package))
                break
        pictures.extend(path / name for name in names
                        if (suffix := Path(name).suffix.lower()) in OTHER_IMAGE_EXTENSIONS
                        or (suffix in extensions and extensions[suffix] != "PDF"))
    for picture in pictures:
        rel = picture.relative_to(root).as_posix()
        if rel in known_files:
            continue  # The seed validator has already checked the exact file.
        file = SourceFile(rel_path=rel, sha256=file_sha(picture), bytes=picture.stat().st_size)
        extension = picture.suffix.lower()
        original = extensions.get(extension) in ORIGINAL_FORMATS
        item = loose_item(file, root.name, daily_finals) if original else None
        if item:
            suggest_luna_slot(item, manifest.seed_packages)
            manifest.items.append(item)
            continue
        note = f"旧图目录索引：{PurePosixPath(rel).parent.as_posix()}"
        if file.sha256 not in previews:
            try:
                preview = BytesIO()
                legacy_preview(picture, preview)
                previews[file.sha256] = hashlib.sha256(preview.getbuffer()).hexdigest()
            except (OSError, ValueError, Image.DecompressionBombError):
                previews[file.sha256] = None
        preview_sha = previews[file.sha256]
        if preview_sha is None:
            note += "，此文件无法生成预览"
        manifest.legacy_items.append(LegacyItem(**file.model_dump(), source=source_name,
                                                preview_sha=preview_sha, note=note))
    finals = Counter(item.target.names()[:4] for item in manifest.items if item.set_as_final)
    for item in manifest.items:
        if item.set_as_final and finals[item.target.names()[:4]] > 1:
            item.ambiguous = True
            item.ambiguity_reason = "同一版位存在多张拟定稿，请确认唯一一张"
    manifest.summary = manifest.statistics()
    manifest.manifest_sha = manifest.semantic_sha()
    payload = manifest.model_dump(mode="json", by_alias=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, mode="w", encoding="utf-8", delete=False) as stream:
        part = Path(stream.name)
        try:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            part.replace(output)
        finally:
            part.unlink(missing_ok=True)
    return payload


if __name__ == "__main__":
    import sys

    from .cli.main import cli

    cli(args=["import", *sys.argv[1:]])
