"""Versioned seed manifest and validation before importing any data."""

import hashlib
import re
from collections import defaultdict
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, TypeVar

from PIL import Image
from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, NonNegativeInt, PositiveInt,
    StringConstraints,
)

ID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
SHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Mime = Literal["image/png"]


class SeedError(ValueError):
    """The seed package failed validation."""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Named(Record):
    id: ID
    name: Text


class Subject(Named):
    project_id: ID
    approval_required: bool = False
    batch_approval_threshold: PositiveInt | None = None


class Direction(Named):
    subject_id: ID
    status: Literal["active", "rejected", "final"] = "active"


class Slot(Named):
    direction_id: ID
    approval_required: bool | None = None
    batch_approval_threshold: NonNegativeInt | None = None
    final_image_id: ID | None = None


class Branch(Named):
    slot_id: ID
    head_revision_id: ID


class SeedFile(Record):
    path: Text
    sha256: SHA
    bytes: PositiveInt
    mime: Mime
    width: PositiveInt
    height: PositiveInt


class Reference(Record):
    asset_sha: SHA
    role: Text
    instruction: Text


class TextPart(Record):
    name: Text
    value: str


class ImagePart(Record):
    name: Literal["image[]"]
    asset_sha: SHA
    filename: Text
    mime: Mime


class GenerationLiteral(Record):
    endpoint: Literal["/v1/images/generations"]
    encoding: Literal["json"]
    body: dict[str, JsonValue]


class EditLiteral(Record):
    endpoint: Literal["/v1/images/edits"]
    encoding: Literal["multipart"]
    parts: Annotated[list[TextPart | ImagePart], Field(min_length=3)]


RequestLiteral = Annotated[GenerationLiteral | EditLiteral, Field(discriminator="encoding")]


class Revision(Record):
    id: ID
    branch_id: ID
    seq: PositiveInt
    parent_id: ID | None
    author: Text
    intent: Text
    change_note: Text
    prompt: Text
    binding_status: Literal["bound", "needs_agent"]
    base_literal: RequestLiteral | None
    refs: list[Reference]
    created_at: AwareDatetime


class Run(Record):
    id: ID
    revision_id: ID
    literal: RequestLiteral
    expected_count: PositiveInt
    status: Literal[
        "draft", "pending_approval", "queued", "sent", "succeeded", "failed", "unknown", "cancelled"
    ]
    created_at: AwareDatetime


class SeedImage(Record):
    id: ID
    slot_id: ID
    asset_sha: SHA
    run_id: ID
    ordinal: NonNegativeInt
    origin: Literal["generated", "reconciled", "imported"]
    review_state: Literal["unreviewed", "shortlisted", "rejected"] = "unreviewed"
    note: str | None = None
    created_at: AwareDatetime


class Selector(Record):
    type: Literal["FragmentSelector"]
    conformsTo: Literal["http://www.w3.org/TR/media-frags/"]
    value: Annotated[str, StringConstraints(pattern=r"^xywh=pixel:\d+,\d+,[1-9]\d*,[1-9]\d*$")]


class Target(Record):
    source: ID
    selector: Selector | None = None


class AnnotationBody(Record):
    type: Literal["TextualBody"]
    value: Text


class WebAnnotation(Record):
    context: Literal["http://www.w3.org/ns/anno.jsonld"] = Field(alias="@context")
    id: ID
    type: Literal["Annotation"]
    body: AnnotationBody
    target: ID | Target


class Annotation(Record):
    id: ID
    image_id: ID
    author: Text
    actor_kind: Literal["user", "agent"]
    kind: Literal["whole", "rect", "point"]
    w3c: WebAnnotation
    created_at: AwareDatetime


class SeedManifest(Record):
    schema_version: Literal[1]
    description: Text
    projects: list[Named]
    subjects: list[Subject]
    directions: list[Direction]
    slots: list[Slot]
    branches: list[Branch]
    revisions: list[Revision]
    runs: list[Run]
    images: list[SeedImage]
    annotations: list[Annotation]
    files: list[SeedFile]


T = TypeVar("T", bound=Record)


def _index(records: list[T], key: str = "id") -> dict[str, T]:
    indexed = {getattr(record, key): record for record in records}
    if len(indexed) != len(records):
        raise SeedError(f"Duplicate {key} in {type(records[0]).__name__}")
    return indexed


def _ref(records: dict[str, T], key: str, owner: str) -> T:
    try:
        return records[key]
    except KeyError as error:
        raise SeedError(f"{owner}: missing reference {key}") from error


def _check_file_path(file: SeedFile) -> PurePosixPath:
    relative = PurePosixPath(file.path)
    if (
        relative.parts[:1] != ("images",) or relative.as_posix() != file.path
        or ".." in relative.parts or "\\" in file.path or ":" in file.path
        or relative.suffix != ".png"
    ):
        raise SeedError(f"Invalid PNG path: {file.path}")
    return relative


def _check_file(directory: Path, file: SeedFile, relative: PurePosixPath) -> None:
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory):
        raise SeedError(f"File escapes seed directory: {file.path}")
    try:
        content = path.read_bytes()
        if len(content) != file.bytes or hashlib.sha256(content).hexdigest() != file.sha256:
            raise SeedError(f"Size or SHA-256 mismatch: {file.path}")
        with Image.open(BytesIO(content)) as image:
            if image.format != "PNG" or image.size != (file.width, file.height):
                raise SeedError(f"PNG metadata mismatch: {file.path}")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise SeedError(f"Cannot read PNG: {file.path}") from error


def _check_literal(
    literal: RequestLiteral, revision: Revision, owner: str, assets: dict[str, SeedFile],
    *, match_revision: bool = True,
) -> int:
    order = []
    if isinstance(literal, GenerationLiteral):
        model = literal.body.get("model")
        prompt = literal.body.get("prompt")
        count = literal.body.get("n", 1)
    else:
        text = defaultdict(list)
        for part in literal.parts:
            if isinstance(part, ImagePart):
                _ref(assets, part.asset_sha, owner)
                order.append(part.asset_sha)
                if re.search(r'[\\/:\r\n]', part.filename):
                    raise SeedError(f"{owner}: filename must be a plain filename")
            elif part.name == "image[]":
                raise SeedError(f"{owner}: image[] must be a file part")
            else:
                text[part.name].append(part.value)
        if not order or len(text["model"]) != 1 or len(text["prompt"]) != 1 or len(text["n"]) > 1:
            raise SeedError(f"{owner}: edits requires image[], one model and one prompt")
        model = text["model"][0]
        prompt = text["prompt"][0]
        count = text["n"][0] if text["n"] else "1"
        count = int(count) if re.fullmatch(r"[1-9][0-9]*", count) else 0
    if not isinstance(model, str) or not model.strip() or type(count) is not int or count < 1:
        raise SeedError(f"{owner}: invalid model or image count")
    if not isinstance(prompt, str) or not prompt.strip():
        raise SeedError(f"{owner}: literal requires a prompt")
    if match_revision and prompt != revision.prompt:
        raise SeedError(f"{owner}: literal prompt differs from revision {revision.id}")
    if match_revision and order != [ref.asset_sha for ref in revision.refs]:
        raise SeedError(f"{owner}: literal reference order differs from revision {revision.id}")
    return count


def _check_parent_cycles(revisions: dict[str, Revision]) -> None:
    verified: set[str] = set()
    for start in revisions:
        current = start
        path: set[str] = set()
        while current is not None and current not in verified:
            if current in path:
                raise SeedError(f"Revision parent cycle at {current}")
            path.add(current)
            current = revisions[current].parent_id
        verified.update(path)


def _check_relationships(seed: SeedManifest) -> None:
    projects = _index(seed.projects)
    subjects = _index(seed.subjects)
    directions = _index(seed.directions)
    slots = _index(seed.slots)
    branches = _index(seed.branches)
    revisions = _index(seed.revisions)
    runs = _index(seed.runs)
    images = _index(seed.images)
    _index(seed.annotations)
    assets = _index(seed.files, "sha256")
    _index(seed.files, "path")

    for subject in seed.subjects:
        _ref(projects, subject.project_id, subject.id)
    for direction in seed.directions:
        _ref(subjects, direction.subject_id, direction.id)
    for slot in seed.slots:
        _ref(directions, slot.direction_id, slot.id)
        if slot.final_image_id is not None:
            final = _ref(images, slot.final_image_id, slot.id)
            if final.slot_id != slot.id or final.review_state == "rejected":
                raise SeedError(f"{slot.id}: invalid final image {final.id}")
    for branch in seed.branches:
        _ref(slots, branch.slot_id, branch.id)
        if _ref(revisions, branch.head_revision_id, branch.id).branch_id != branch.id:
            raise SeedError(f"{branch.id}: head belongs to another branch")

    sequences = set()
    for revision in seed.revisions:
        branch = _ref(branches, revision.branch_id, revision.id)
        sequence = (branch.id, revision.seq)
        if sequence in sequences:
            raise SeedError(f"{revision.id}: duplicate revision sequence {sequence}")
        sequences.add(sequence)
        if revision.parent_id is not None:
            parent = _ref(revisions, revision.parent_id, revision.id)
            if _ref(branches, parent.branch_id, parent.id).slot_id != branch.slot_id:
                raise SeedError(f"{revision.id}: parent belongs to another slot")
        for ref in revision.refs:
            _ref(assets, ref.asset_sha, revision.id)
        if revision.binding_status == "bound" and revision.base_literal is None:
            raise SeedError(f"{revision.id}: bound revision requires a base literal")
        if revision.base_literal is not None:
            _check_literal(
                revision.base_literal, revision, revision.id, assets,
                match_revision=revision.binding_status == "bound",
            )
    _check_parent_cycles(revisions)
    for revision in seed.revisions:
        if revision.parent_id is not None:
            parent = revisions[revision.parent_id]
            if parent.branch_id == revision.branch_id and parent.seq >= revision.seq:
                raise SeedError(f"{revision.id}: parent must precede its child in the branch")

    ordinals: dict[str, set[int]] = defaultdict(set)
    for run in seed.runs:
        revision = _ref(revisions, run.revision_id, run.id)
        if _check_literal(run.literal, revision, run.id, assets) != run.expected_count:
            raise SeedError(f"{run.id}: expected_count differs from the literal")
    for image in seed.images:
        run = _ref(runs, image.run_id, image.id)
        _ref(assets, image.asset_sha, image.id)
        if branches[revisions[run.revision_id].branch_id].slot_id != image.slot_id:
            raise SeedError(f"{image.id}: image and run belong to different slots")
        if image.ordinal in ordinals[run.id] or image.ordinal >= run.expected_count:
            raise SeedError(f"{image.id}: invalid or duplicate output ordinal")
        ordinals[run.id].add(image.ordinal)
    for run in seed.runs:
        if run.status == "succeeded" and len(ordinals[run.id]) != run.expected_count:
            raise SeedError(f"{run.id}: succeeded run is missing outputs")
    for annotation in seed.annotations:
        image = _ref(images, annotation.image_id, annotation.id)
        _check_annotation(annotation, assets[image.asset_sha])


def _check_annotation(annotation: Annotation, asset: SeedFile) -> None:
    target = annotation.w3c.target
    source, selector = (target.source, target.selector) if isinstance(target, Target) else (target, None)
    if source != annotation.image_id or annotation.w3c.id != annotation.id:
        raise SeedError(f"{annotation.id}: W3C identifiers do not match the annotation")
    if (annotation.kind == "whole") != (selector is None):
        raise SeedError(f"{annotation.id}: unexpected W3C selector")
    if selector is not None:
        x, y, width, height = map(int, selector.value.removeprefix("xywh=pixel:").split(","))
        if (
            x + width > asset.width or y + height > asset.height
            or annotation.kind == "point" and (width, height) != (1, 1)
        ):
            raise SeedError(f"{annotation.id}: invalid selector for the target image")


def load_seed(directory: Path) -> SeedManifest:
    """Return a fully validated manifest without touching the workbench database."""
    directory = Path(directory).resolve()
    try:
        return validate_seed((directory / "manifest.json").read_bytes(), directory)
    except OSError as error:
        raise SeedError(f"Cannot read seed manifest in {directory}") from error


def validate_seed(content: bytes, directory: Path | None = None) -> SeedManifest:
    """Check embedded evidence, and verify original files when scanning locally."""
    try:
        manifest = SeedManifest.model_validate_json(content, strict=True)
    except ValueError as error:
        raise SeedError(f"Invalid seed manifest: {error}") from error
    _check_relationships(manifest)
    if directory is not None:
        directory = directory.resolve()
    for file in manifest.files:
        relative = _check_file_path(file)
        if directory is not None:
            _check_file(directory, file, relative)
    return manifest
