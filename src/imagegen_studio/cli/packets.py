"""Write a local Markdown review packet from the server's filtered manifest."""

import json
from pathlib import Path
from shutil import copyfile
from tempfile import mkdtemp

from PIL import Image, ImageDraw


def coordinate_grid(path, width, height):
    with Image.open(path) as preview:
        image = preview.convert("RGBA")
    canvas = Image.new("RGBA", image.size, "#29333c")
    canvas.alpha_composite(image)
    grid = Image.new("RGBA", canvas.size)
    draw = ImageDraw.Draw(grid)
    # Use round pixel coordinates with labels spaced for the preview resolution.
    for axis, original_size, preview_size in ((0, width, image.width), (1, height, image.height)):
        step = next((n for n in (1, 5, 10, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000)
                     if n * preview_size / original_size >= 60), original_size)
        for value in range(0, original_size, step):
            position = min(preview_size - 1, round(value * preview_size / original_size))
            vertical = axis == 0
            start = (position, 0) if vertical else (0, position)
            end = (position, image.height) if vertical else (image.width, position)
            draw.line([start, end], fill=(0, 0, 0, 180), width=3)
            draw.line([start, end], fill=(255, 255, 255, 150))
            if value != 0 or vertical:
                label = (position + 4, 4) if vertical else (4, position + 4)
                draw.text(label, str(value), fill="white", stroke_width=2, stroke_fill="#18242e")
    Image.alpha_composite(canvas, grid).convert("RGB").save(path.with_suffix(".png"), "PNG")


def output_dir(out, prefix):
    path = out.expanduser().resolve() if out is not None else Path.cwd()
    path.mkdir(parents=True, exist_ok=True)
    if out is None or any(path.iterdir()):
        return Path(mkdtemp(prefix=prefix, dir=path))
    return path


def write_packet(studio, manifest, out):
    out = output_dir(out, "review-packet-")
    files = []
    for directory in ("overview", "crops", "anchors", "refs"):
        (out / directory).mkdir()

    def fetch(item, endpoint, params=None):
        path = out / item["path"]
        studio.fetch_file(endpoint, path, params=params)
        return path

    def register(item):
        files.append(item | {"path": str(out / item["path"])})

    slot = " / ".join(item["name"] for item in manifest["slot"].values())
    lines = [f"# 审图包 · {slot}", "", "盲审" if manifest["blind"] else "常规审图", "",
             "## 问题", "", manifest["question"] or "—", "", "## 成图", ""]
    image_numbers = {}
    for index, image in enumerate(manifest["images"], 1):
        sha, image_id, path = image["asset_sha"], image["image_id"], image["path"]
        endpoint = f"assets/{sha}/thumb"
        if image["coordinate_grid"]:
            webp = fetch(image | {"path": str(Path(path).with_suffix(".webp"))}, endpoint, {"size": "medium"})
            coordinate_grid(webp, image["width"], image["height"])
            webp.unlink()
        else:
            fetch(image, endpoint, {"size": "medium"})
        register(image)
        image_numbers[image_id] = index
        state = ""
        if not manifest["blind"]:
            state = " · " + {"unreviewed": "未判定", "shortlisted": "入围", "rejected": "淘汰"}[image["review_state"]]
            if image["is_final"]:
                state += " · 定稿"
        lines += [f"### 成图 {index} · {image['width']} × {image['height']}{state}", "",
                  f"成图 ID {image_id} · SHA-256 {sha}", "", f"![成图 {index}]({path})", ""]
        if image["coordinate_grid"]:
            lines += ["刻度为方向校正后的原图坐标。按需切块时指定矩形 (x,y,w,h)。", ""]
        if image.get("note"):
            lines += [image["note"], ""]
        for crop in manifest["crops"]:
            if crop["image_id"] != image_id:
                continue
            fetch(crop, f"images/{image_id}/crop", crop["source_rect"])
            register(crop)
            r = crop["source_rect"]
            lines += [f"- [{crop['label']} · 1:1]({crop['path']}) · ({r['x']},{r['y']},{r['w']},{r['h']})"]
        lines.append("")

    for revision in manifest["revisions"]:
        lines += [f"## 修订 #{revision['seq']}", "", f"意图　{revision['intent']}", "",
                  f"改动　{revision['change_note']}", "", "### 提示词", "", revision["prompt"], "",
                  "### 有序参考图", ""]
        for ref in manifest["refs"]:
            if ref["revision_id"] != revision["id"]:
                continue
            fetch(ref, f"assets/{ref['asset_sha']}/thumb", {"size": "medium"})
            register(ref)
            lines.append(f"{ref['ordinal'] + 1}. [参考图]({ref['path']}) · {ref['role']} · {ref['instruction']}")
        lines.append("")

    lines += ["## 锁定锚点", ""]
    for anchor in manifest["anchors"]:
        sha, path = anchor["sha256"], anchor["path"]
        if anchor["scale_matched"]:
            fetch(anchor, f"assets/{sha}/crop", {"x": 0, "y": 0, "w": anchor["width"], "h": anchor["height"],
                                                "scale": anchor["scale_factor"]})
            a, b = anchor["face_roi"], anchor["target_face_roi"]
            status = (f"scale_matched: true · {anchor['scale_factor']:.6g}× · "
                      f"锚点脸框 {a['w']} × {a['h']} px · 成图脸框 {b['w']} × {b['h']} px")
        else:
            copyfile(studio.pull(sha)["path"], out / path)
            status = "scale_matched: false · 未匹配尺度"
        register(anchor | {"asset_sha": sha})
        target = image_numbers.get(anchor["image_id"])
        context = f"成图 {target} · " if target else ""
        lines.append(f"- {context}[锚点]({path}) · {status}")

    lines += ["", "## 批注", ""]
    for item in manifest["annotations"]:
        region = item["rect"] or item["point"]
        coords = "" if not region else " · 原图坐标 " + ", ".join(f"{key}={value}" for key, value in region.items())
        state = ""
        if not manifest["blind"]:
            state = {"adopted": " · 已采纳", "ignored": " · 已忽略"}.get(item["disposition"], "")
            if item["resolved_at"]:
                state += " · 已解决"
        actor = "用户决定" if item["actor_kind"] == "user" else "agent 建议"
        if item["actor_kind"] == "agent":
            actor = {"user_feedback": "代记用户反馈", "user_decision": "代记用户决定"}.get(item.get("note_source"), actor)
        if item.get("agent_model"):
            actor += f" · {item['agent_model']}"
        lines += [f"- 成图 {image_numbers[item['image_id']]} #{item['number']} · {actor} · {item['author']}{coords}{state}",
                  "  " + item["text"].replace("\n", "\n  ")]
    if manifest.get("rejections"):
        lines += ["", "## 运行否决理由", ""]
        lines.extend(f"- {item['run_id']} · {item['reject_reason']}" for item in manifest["rejections"])
    lines += ["", "## 验图顺序", "", " → ".join(manifest["checklist"]), ""]
    markdown = out / "review.md"
    markdown.write_text("\n".join(lines), encoding="utf-8")
    listing = out / "manifest.json"
    listing.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"local_dir": str(out), "markdown_path": str(markdown), "manifest_path": str(listing),
            "files": files, "blind": manifest["blind"]}
