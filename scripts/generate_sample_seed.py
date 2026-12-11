"""Rebuild the procedural Luna sample and its versioned manifest schema."""

import hashlib
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from imagegen_studio.seeds import SeedManifest, load_seed

SEEDS = ROOT / "fixtures" / "seeds"
SAMPLE = SEEDS / "luna_veil_sample"
SIZE = (256, 256)
BRANCHES = {
    "a": ("建立正面半身构图", "降低右手，露出双眼", "收窄头纱边缘", "扩大左侧留白"),
    "b": ("改成三分之二侧身", "保留脸型，把手指分开", "压低月轮亮度"),
    "c": ("换成贴近肩部的特写", "整理手腕角度与眼前空间", "保留清晰指尖，减薄前景头纱"),
}
PALETTES = {
    "a": ((30, 33, 70), (90, 111, 158), (200, 208, 245)),
    "b": ((40, 27, 63), (112, 85, 125), (231, 193, 225)),
    "c": ((19, 42, 69), (69, 125, 150), (184, 226, 235)),
}


def portrait(branch: str, step: int, *, anchor: bool = False) -> Image.Image:
    dark, mid, light = PALETTES[branch]
    image = Image.new("RGB", SIZE, dark)
    draw = ImageDraw.Draw(image)
    for y in range(256):
        color = tuple((a * (255 - y) + b * y) // 255 for a, b in zip(dark, mid))
        draw.line((0, y, 255, y), fill=color)
    rng = random.Random(f"veil-{branch}-{step}")
    for _ in range(46):
        x, y = rng.randrange(256), rng.randrange(220)
        draw.point((x, y), fill=light)
    center = {"a": 122, "b": 136, "c": 112}[branch] + 2 * step
    draw.ellipse((center - 58, 31, center + 58, 147), outline=light, width=2)
    draw.ellipse((center - 44, 60, center + 43, 199), fill=dark)
    draw.polygon([(center - 73, 255), (center - 45, 182), (center, 163),
                  (center + 49, 182), (center + 83, 255)], fill=light)
    skin = (237, 182, 170)
    draw.rectangle((center - 13, 143, center + 14, 177), fill=skin)
    draw.ellipse((center - 31, 78, center + 29, 157), fill=skin)
    draw.polygon([(center - 38, 114), (center - 35, 83), (center - 21, 67),
                  (center + 19, 63), (center + 34, 84), (center + 30, 110),
                  (center + 8, 88), (center - 13, 103)], fill=dark)
    for x in (center - 16, center + 12):
        draw.arc((x - 6, 112, x + 6, 124), 193, 347, fill=dark, width=2)
    draw.arc((center - 7, 131, center + 7, 140), 12, 157, fill=(171, 96, 108), width=2)
    draw.line((center - 49, 202, center, 232, center + 55, 195), fill=mid, width=5)
    if not anchor:
        hand_y = {"a": 79, "b": 70, "c": 56}[branch] + 3 * step
        draw.line((center + 42, 214, 211, 159, 193, hand_y + 12), fill=skin, width=15)
        draw.ellipse((182, hand_y - 7, 200, hand_y + 18), fill=skin)
        for offset in (0, 4, 9):
            draw.line((192 + offset // 2, hand_y + 6, 186 + offset, hand_y - 12), fill=skin, width=3)
        overlay = Image.new("RGBA", SIZE)
        veil = [(center - 75, 211), (center - 41, 70), (center + 6, 47),
                (194, hand_y - 11), (224, hand_y + 22), (241, 181),
                (center + 56, 156), (center + 23, 112), (center - 49, 193)]
        veil_draw = ImageDraw.Draw(overlay)
        veil_draw.polygon(veil, fill=(*light, 65 - step * 4))
        veil_draw.line(veil + [veil[0]], fill=(*light, 180), width=2)
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    return image


def pose() -> Image.Image:
    image = Image.new("RGB", SIZE, (32, 36, 48))
    draw = ImageDraw.Draw(image)
    for n in range(16, 256, 16):
        draw.line((n, 0, n, 255), fill=(41, 45, 57))
        draw.line((0, n, 255, n), fill=(41, 45, 57))
    joints = [(63, 223), (75, 166), (105, 129), (161, 130), (208, 133), (191, 71)]
    draw.line(joints, fill=(195, 201, 212), width=6)
    draw.line((131, 103, 131, 159, 146, 232), fill=(195, 201, 212), width=7)
    draw.ellipse((109, 57, 151, 103), outline=(195, 201, 212), width=4)
    for x, y in joints:
        draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=(132, 217, 224))
    return image


def main() -> None:
    (SAMPLE / "images").mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "description": "露娜壁纸「掀头纱」的程序绘制演示样本，运行和决定均为模拟记录。",
        "projects": [{"id": "luna", "name": "露娜壁纸"}],
        "subjects": [{"id": "moonlight", "name": "月下礼服", "project_id": "luna"}],
        "directions": [{"id": "night-portrait", "name": "月夜人像", "subject_id": "moonlight", "status": "final"}],
        "slots": [{"id": "veil", "name": "掀头纱", "direction_id": "night-portrait", "final_image_id": "image-c3"}],
        "branches": [], "revisions": [], "runs": [], "images": [], "annotations": [], "files": [],
    }

    def save(filename: str, image: Image.Image) -> dict:
        path = SAMPLE / "images" / filename
        image.save(path, format="PNG", compress_level=9)
        content = path.read_bytes()
        entry = {
            "path": f"images/{filename}", "sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content), "mime": "image/png", "width": image.width, "height": image.height,
        }
        manifest["files"].append(entry)
        return entry

    anchor = save("locked-anchor.png", portrait("a", 0, anchor=True))
    pose_ref = save("hand-pose.png", pose())
    references = [
        (anchor, "锁定锚点", "只锁定脸型、五官比例和发色。"),
        (pose_ref, "参考姿势", "只参考抬手掀纱的腕位和指尖方向，不采用脸或服装。"),
    ]
    clock = datetime(2026, 1, 1, 10, tzinfo=UTC)
    branch_bases = {"a": None, "b": "rev-a2", "c": "rev-b2"}

    for branch, notes in BRANCHES.items():
        manifest["branches"].append({
            "id": branch, "name": branch, "slot_id": "veil",
            "head_revision_id": f"rev-{branch}{len(notes)}",
        })
        parent = branch_bases[branch]
        for step, note in enumerate(notes, start=1):
            key = f"{branch}{step}"
            stamp = clock.isoformat().replace("+00:00", "Z")
            clock += timedelta(minutes=5)
            prompt = (
                f"露娜在月夜抬右手掀起半透明头纱。{note}。银蓝月光、细密礼服刺绣、"
                "眼睛可见，背景左上保留月轮。手腕自然，指尖与纱边接触，脸和指尖清晰。"
            )
            if key == "a1":
                refs = []
                literal = {
                    "endpoint": "/v1/images/generations", "encoding": "json",
                    "body": {"model": "sample-image-v1", "prompt": prompt, "size": "256x256", "n": 1},
                }
            else:
                ordered = references[::-1] if branch == "b" else references
                refs = [
                    {"asset_sha": file["sha256"], "role": role, "instruction": instruction}
                    for file, role, instruction in ordered
                ]
                parts = [{"name": "model", "value": "sample-image-v1"}, {"name": "prompt", "value": prompt}]
                parts += [
                    {"name": "image[]", "asset_sha": file["sha256"],
                     "filename": Path(file["path"]).name, "mime": file["mime"]}
                    for file, _, _ in ordered
                ]
                parts += [{"name": "size", "value": "256x256"}, {"name": "n", "value": "1"}]
                literal = {"endpoint": "/v1/images/edits", "encoding": "multipart", "parts": parts}
            revision_id = f"rev-{key}"
            manifest["revisions"].append({
                "id": revision_id, "branch_id": branch, "seq": step, "parent_id": parent,
                "author": "sample-agent", "intent": "确认掀头纱时眼睛和手势仍清楚",
                "change_note": note, "prompt": prompt, "binding_status": "bound",
                "base_literal": literal, "refs": refs, "created_at": stamp,
            })
            run_id = f"run-{key}"
            manifest["runs"].append({
                "id": run_id, "revision_id": revision_id, "literal": literal, "expected_count": 1,
                "status": "succeeded", "created_at": stamp,
            })
            output = save(f"{key}.png", portrait(branch, step))
            manifest["images"].append({
                "id": f"image-{key}", "slot_id": "veil", "asset_sha": output["sha256"],
                "run_id": run_id, "ordinal": 0, "origin": "generated",
                "review_state": {"b1": "rejected", "b3": "shortlisted", "c3": "shortlisted"}.get(
                    key, "unreviewed"
                ),
                "created_at": stamp,
            })
            parent = revision_id

    for key, image, actor, kind, region, message in (
        ("face", "image-a2", "user", "rect", "96,100,58,57", "下轮保留脸型，减轻眼前纱影。"),
        ("hand", "image-b2", "agent", "point", "190,80,1,1", "建议分开指尖，露出纱边接触点。"),
        ("final", "image-c3", "user", "whole", None, "面部清晰、手势成立，定稿。"),
    ):
        annotation_id = f"anno-{key}"
        target = image if region is None else {
            "source": image, "selector": {
                "type": "FragmentSelector", "conformsTo": "http://www.w3.org/TR/media-frags/",
                "value": f"xywh=pixel:{region}",
            },
        }
        manifest["annotations"].append({
            "id": annotation_id, "image_id": image, "author": f"sample-{actor}",
            "actor_kind": actor, "kind": kind, "created_at": clock.isoformat().replace("+00:00", "Z"),
            "w3c": {"@context": "http://www.w3.org/ns/anno.jsonld", "id": annotation_id,
                    "type": "Annotation", "body": {"type": "TextualBody", "value": message}, "target": target},
        })
    (SAMPLE / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n",
    )
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", **SeedManifest.model_json_schema()}
    (SEEDS / "schema.json").write_text(
        json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n",
    )
    load_seed(SAMPLE)


if __name__ == "__main__":
    main()
