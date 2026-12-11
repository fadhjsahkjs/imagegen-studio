"""Thin command-line entry point for the workbench."""

import json
import math
import os
import sys
import tomllib
from functools import wraps
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic

import click
import httpx
from click.core import ParameterSource
from PIL import Image

from ..migration import scan_source
from .client import ArtError, Studio, digest, emit, run_result
from .migration import apply_manifest, read_manifest
from .packets import output_dir, write_packet


class ArtGroup(click.Group):
    def main(self, args=None, prog_name=None, complete_var=None, standalone_mode=True, **extra):
        args = list(sys.argv[1:] if args is None else args)
        try:
            result = super().main(args, prog_name, complete_var, standalone_mode=False, **extra)
        except (ArtError, click.ClickException, OSError, ValueError, httpx.InvalidURL) as error:
            if not standalone_mode:
                raise
            if not isinstance(error, ArtError):
                error = ArtError("invalid_input", str(error))
            emit(error.body, "--json" in args, success=False)
            raise SystemExit(error.exit_code)
        except (click.Abort, KeyboardInterrupt):
            if not standalone_mode:
                raise
            error = ArtError("interrupted", "操作已中断", exit_code=5)
            emit(error.body, "--json" in args, success=False)
            raise SystemExit(error.exit_code)
        if standalone_mode:
            raise SystemExit(result if isinstance(result, int) else 0)
        return result


def package_version() -> str:
    try:
        return version("imagegen-studio")
    except PackageNotFoundError:
        project_file = Path(__file__).resolve().parents[3] / "pyproject.toml"
        with project_file.open("rb") as file:
            return tomllib.load(file)["project"]["version"]


@click.group(cls=ArtGroup, invoke_without_command=True)
@click.option("--version", "show_version", is_flag=True, help="显示版本。")
@click.option("--json", "as_json", is_flag=True, help="输出单个 JSON 对象。")
@click.option("--server", envvar="STUDIO_URL")
@click.option("--token", envvar="STUDIO_AGENT_TOKEN")
@click.option("--cache-dir", type=click.Path(path_type=Path), envvar="STUDIO_CACHE_DIR",
              default=Path("~/.cache/imagegen-studio"))
@click.pass_context
def cli(context, show_version, as_json, server, token, cache_dir):
    """生图工作台命令行。"""
    context.ensure_object(dict).update(as_json=as_json, server=server, token=token, cache=cache_dir)
    if context.invoked_subcommand is not None and not show_version:
        return
    data = {"version": package_version()}
    if not show_version:
        data["message"] = "M1 生图工作台。使用 art --help 查看命令。"
    if as_json:
        emit(data, as_json)
    else:
        click.echo(data.get("message", f"art {data['version']}"))
    if show_version:
        context.exit()


def connected(callback):
    @click.option("--json", "as_json", is_flag=True, help="输出单个 JSON 对象。")
    @click.option("--server")
    @click.option("--token")
    @click.option("--cache-dir", type=click.Path(path_type=Path))
    @click.pass_context
    @wraps(callback)
    def invoke(ctx, as_json, server, token, cache_dir, **kwargs):
        root = ctx.obj
        studio = Studio(server or root["server"], token or root["token"], cache_dir or root["cache"])
        with studio.http:
            result = callback(studio, **kwargs)
        emit(result, as_json or root["as_json"])
    return invoke


def import_studio(ctx, server, token):
    root = ctx.find_root()
    fallback = root.obj["token"]
    if root.get_parameter_source("token") != ParameterSource.COMMANDLINE:
        fallback = os.environ.get("STUDIO_USER_TOKEN") or fallback
    return Studio(server or root.obj["server"], token or fallback, root.obj["cache"])


@cli.group("import")
def import_commands():
    """扫描、导入或撤销存量清单。"""


@import_commands.command("scan")
@click.argument("source_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--source", required=True)
@click.option("--out", required=True, type=click.Path(dir_okay=False, path_type=Path))
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def scan_import(ctx, source_dir, source, out, as_json):
    data = scan_source(source_dir, source, out)
    emit({"manifest": str(out.resolve()), "manifest_sha": data["manifest_sha"], "summary": data["summary"]},
         as_json or ctx.obj["as_json"])


@import_commands.command("apply")
@click.argument("manifest_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--server")
@click.option("--token")
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def apply_import(ctx, manifest_path, server, token, as_json):
    manifest, root = read_manifest(manifest_path)
    studio = import_studio(ctx, server, token)
    with studio.http:
        result = apply_manifest(studio, manifest, root)
    emit(result, as_json or ctx.obj["as_json"])


@import_commands.command("rollback")
@click.argument("batch_id")
@click.option("--server")
@click.option("--token")
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def rollback_import(ctx, batch_id, server, token, as_json):
    studio = import_studio(ctx, server, token)
    with studio.http:
        result = studio.call("POST", f"imports/{batch_id}/rollback")
    emit(result, as_json or ctx.obj["as_json"])


@cli.group("legacy")
def legacy():
    """查询旧图目录。"""


@legacy.command("search")
@click.option("--q", default="")
@click.option("--source", default="")
@connected
def legacy_search(studio, q, source):
    return studio.call("GET", "legacy-index", params={"q": q, "source": source})


@cli.group()
def create():
    """创建项目、版位或分支。"""


@create.command("slot")
@click.argument("name")
@click.option("--project", required=True)
@click.option("--subject")
@click.option("--direction")
@connected
def create_slot(studio, name, project, subject, direction):
    return studio.call("POST", "slots/ensure",
                       json={"name": name, "project": project, "subject": subject, "direction": direction})


def node_command(kind, parent=None):
    @click.argument("name")
    @connected
    def command(studio, name, parent_id=None):
        return studio.call("POST", "nodes", json={"kind": kind, "name": name, "parent_id": parent_id})
    if parent:
        command = click.option(f"--{parent}", "--parent", "parent_id", required=True)(command)
    create.command(kind)(command)


for kind, parent in (("project", None), ("subject", "project"), ("direction", "subject"), ("branch", "slot")):
    node_command(kind, parent)


@cli.command()
@click.option("--limit", type=click.IntRange(1, 100), default=5)
@connected
def status(studio, limit):
    return studio.call("GET", "status", params={"limit": limit})


@cli.command()
@click.option("--project")
@connected
def tree(studio, project):
    return studio.call("GET", "tree", params={"project_id": project} if project else {})


@cli.group()
def slot():
    """查询版位。"""


@slot.command("show")
@click.argument("slot_id")
@connected
def show_slot(studio, slot_id):
    return studio.call("GET", f"slots/{slot_id}")


EXISTING_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)
DIRECTORY = click.Path(file_okay=False, path_type=Path)


def timeout_value(_ctx, _param, value):
    if not math.isfinite(value):
        raise click.BadParameter("等待时间必须为有限秒数")
    return value


@cli.command()
@click.argument("files", nargs=-1, type=EXISTING_FILE, required=True)
@click.option("--tag", multiple=True)
@connected
def add(studio, files, tag):
    return studio.add(files, tag)


def pull_images(studio, rows, out):
    return [studio.pull(sha, out) for sha in dict.fromkeys(row["asset_sha"] for row in rows)]


@cli.command()
@click.option("--asset")
@click.option("--run", "run_id")
@click.option("--slot", "slot_id")
@click.option("--out", type=DIRECTORY)
@connected
def pull(studio, asset, run_id, slot_id, out):
    if sum(bool(value) for value in (asset, run_id, slot_id)) != 1:
        raise ArtError("invalid_input", "请指定 --asset、--run 或 --slot 中的一项")
    if asset:
        files = [studio.pull(asset, out)]
    else:
        record = studio.call("GET", f"runs/{run_id}" if run_id else f"slots/{slot_id}")
        files = pull_images(studio, record["images"], out)
    return {"files": files}


def read_recipe(studio, path, branch, slot_id, draft):
    recipe = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(recipe, dict):
        raise ArtError("invalid_recipe", "配方必须为 JSON 对象")
    if "endpoint" in recipe:
        literal = {key: recipe.pop(key) for key in ("endpoint", "encoding", "body", "parts") if key in recipe}
        recipe["literal"] = literal
    if isinstance(recipe.get("revision"), dict):
        recipe = recipe.pop("revision") | recipe
    literal = recipe.get("literal", recipe.get("base_literal"))
    if not isinstance(literal, dict):
        raise ArtError("invalid_recipe", "配方缺少字面请求")
    refs = recipe.get("refs", [])
    parts = literal.get("parts", [])
    if any(not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows) for rows in (refs, parts)):
        raise ArtError("invalid_recipe", "配方的 refs 和 parts 必须为对象数组")
    local = []
    for entry in refs + parts:
        value = entry.pop("local_path", None)
        if value is not None:
            if not isinstance(value, str) or not value:
                raise ArtError("invalid_recipe", "local_path 必须是非空路径")
            local.append((entry, (path.parent / value).resolve()))
    if local:
        assets = studio.add(list(dict.fromkeys(file for _, file in local)))["assets"]
        by_path = {item["path"]: item for item in assets}
        for entry, file in local:
            metadata = by_path[str(file)]
            if entry.get("asset_sha", metadata["asset_sha"]) != metadata["asset_sha"]:
                raise ArtError("invalid_recipe", "local_path 的内容与配方的 asset_sha 不一致", {"path": str(file)})
            entry["asset_sha"] = metadata["asset_sha"]
    if "refs" not in recipe and parts:
        recipe["refs"] = [{"asset_sha": part["asset_sha"]} for part in parts if "asset_sha" in part]
    if "prompt" not in recipe:
        body = literal.get("body") or {part.get("name"): part.get("value") for part in parts if "value" in part}
        if isinstance(body, dict):
            recipe["prompt"] = body.get("prompt")
    if branch or slot_id:
        recipe.pop("branch_id", None)
        recipe.pop("slot_id", None)
        recipe["branch_id" if branch else "slot_id"] = branch or slot_id
    recipe["draft"] = draft
    return recipe


@cli.command()
@click.option("-f", "--file", "recipe", type=EXISTING_FILE)
@click.option("--run", "run_id")
@click.option("--branch")
@click.option("--slot", "slot_id")
@click.option("--request", "request_id")
@click.option("--revision", "revision_id")
@click.option("--draft", is_flag=True)
@click.option("--wait", "wait_for_run", is_flag=True)
@click.option("--pull", "pull_files", is_flag=True)
@click.option("--out", type=DIRECTORY)
@click.option("--timeout", type=click.FloatRange(min=0), callback=timeout_value, default=600.0)
@connected
def submit(studio, recipe, run_id, branch, slot_id, request_id, revision_id, draft, wait_for_run, pull_files, out, timeout):
    if (bool(recipe) == bool(run_id) or (branch and slot_id) or
            (run_id and (branch or slot_id or draft or request_id or revision_id)) or
            (revision_id and (branch or slot_id))):
        raise ArtError("invalid_input", "请提供配方和唯一目标，或用 --run 提交已有草稿")
    if run_id:
        run = studio.call("POST", f"runs/{run_id}/submit")
    else:
        data = read_recipe(studio, recipe, branch, slot_id, draft)
        if request_id is not None:
            data["request_id"] = request_id
        if revision_id:
            data = {"revision_id": revision_id, "literal": data.get("literal", data.get("base_literal")),
                    "draft": draft, "request_id": data.get("request_id")}
        run = studio.call("POST", "runs" if revision_id else "submissions", json=data)
    if wait_for_run and not draft:
        run = studio.wait(run["id"], timeout)
    if pull_files and run["images"]:
        run["files"] = pull_images(studio, run["images"], out)
    return run_result(run)


@cli.command("runs")
@click.option("--slot", "slot_id")
@click.option("--status", "state")
@connected
def list_runs(studio, slot_id, state):
    return studio.call("GET", "runs", params={key: value for key, value in {
        "slot_id": slot_id, "status": state,
    }.items() if value is not None})


@cli.group()
def run():
    """查询运行详情。"""


@run.command("show")
@click.argument("run_id")
@connected
def show_run(studio, run_id):
    return studio.call("GET", f"runs/{run_id}")


@run.command("diff")
@click.argument("a")
@click.argument("b")
@connected
def diff_run(studio, a, b):
    return studio.call("GET", "diff", params={"run_a": a, "run_b": b})


@cli.group()
def revision():
    """查看和比较修订。"""


@revision.command("show")
@click.argument("revision_id")
@connected
def show_revision(studio, revision_id):
    return studio.call("GET", f"revisions/{revision_id}")


@revision.command("diff")
@click.argument("a")
@click.argument("b")
@connected
def diff_revision(studio, a, b):
    return studio.call("GET", "diff", params={"revision_a": a, "revision_b": b})


@cli.group(invoke_without_command=True)
@click.option("--slot", "slot_id")
@click.option("--status", "state", type=click.Choice(["open", "done", "cancelled"]))
@click.option("--wait", "wait_for_request", is_flag=True)
@click.option("--timeout", type=click.FloatRange(min=0), callback=timeout_value, default=120.0)
@click.option("--json", "as_json", is_flag=True)
@click.option("--server")
@click.option("--token")
@click.pass_context
def requests(ctx, slot_id, state, wait_for_request, timeout, as_json, server, token):
    """查看、等待或结束协作待办。"""
    if ctx.invoked_subcommand is None:
        root = ctx.obj
        studio = Studio(server or root["server"], token or root["token"], root["cache"])
        with studio.http:
            result = list_requests(studio, slot_id, state, wait_for_request, timeout)
        emit(result, as_json or root["as_json"])


def list_requests(studio, slot_id, state, wait_for_request, timeout):
    params = {key: value for key, value in {"slot_id": slot_id, "status": state}.items() if value is not None}
    if not wait_for_request:
        return studio.call("GET", "requests", params=params)
    deadline = monotonic() + timeout
    while True:
        seconds = min(25, max(0, deadline - monotonic()))
        result = studio.call("GET", "requests", params=params | {"wait": True, "timeout": seconds},
                             timeout=seconds + 2)
        if result["has_open"]:
            return result
        if monotonic() >= deadline:
            raise ArtError("wait_timeout", "等待到期，暂无待处理请求", {"slot_id": slot_id}, 5)


@requests.command("finish")
@click.argument("request_id")
@click.option("--result", "result_ref")
@connected
def finish_request(studio, request_id, result_ref):
    return studio.call("POST", f"requests/{request_id}/finish", json={"result_ref": result_ref})


@requests.command("cancel")
@click.argument("request_id")
@connected
def cancel_request(studio, request_id):
    return studio.call("POST", f"requests/{request_id}/cancel")


def coordinates(value, keys):
    values = value.split(",")
    if len(values) != len(keys):
        raise ArtError("invalid_input", f"坐标格式为 {','.join(keys)}")
    return dict(zip(keys, map(int, values)))


@cli.command()
@click.option("--image", "image_id", required=True)
@click.option("--text", required=True)
@click.option("--rect")
@click.option("--point")
@click.option("--reply-to")
@connected
def annotate(studio, image_id, text, rect, point, reply_to):
    if rect is not None and point is not None:
        raise ArtError("invalid_input", "请选择框选或钉点中的一项")
    data = {"image_id": image_id, "text": text, "kind": "whole", "reply_to": reply_to}
    if rect is not None:
        data |= {"kind": "rect", "rect": coordinates(rect, ("x", "y", "w", "h"))}
    if point is not None:
        data |= {"kind": "point", "point": coordinates(point, ("x", "y"))}
    return studio.call("POST", "annotations", json=data)


@cli.command()
@click.option("--slot", "slot_id")
@click.option("--image", "image_id")
@click.option("--unresolved", is_flag=True)
@connected
def annotations(studio, slot_id, image_id, unresolved):
    params = {key: value for key, value in {"slot_id": slot_id, "image_id": image_id}.items() if value is not None}
    return studio.call("GET", "annotations", params=params | {"unresolved_only": unresolved})


@cli.group(invoke_without_command=True)
@click.option("--request", "request_id")
@click.option("--run", "run_id")
@click.option("--blind", is_flag=True)
@click.option("--region", multiple=True, help="IMAGE_ID:LABEL:x,y,w,h")
@click.option("--out", type=DIRECTORY)
@click.option("--json", "as_json", is_flag=True)
@click.option("--server")
@click.option("--token")
@click.option("--cache-dir", type=click.Path(path_type=Path))
@click.pass_context
def packet(ctx, request_id, run_id, blind, region, out, as_json, server, token, cache_dir):
    """组装审图包或按原图坐标切块。"""
    if ctx.invoked_subcommand is not None:
        return
    if bool(request_id) == bool(run_id):
        raise ArtError("invalid_input", "请选择 --request 或 --run 中的一项")
    params = {"request_id": request_id} if request_id else {"run_id": run_id}
    root = ctx.obj
    studio = Studio(server or root["server"], token or root["token"], cache_dir or root["cache"])
    with studio.http:
        manifest = studio.call("GET", "packets/manifest", params=params | {"blind": blind, "region": region})
        result = write_packet(studio, manifest, out)
    emit(result, as_json or root["as_json"])


@packet.command("crop")
@click.option("--image", "image_id", required=True)
@click.option("--rect", required=True)
@click.option("--label", default="选区")
@click.option("--out", type=DIRECTORY)
@connected
def packet_crop(studio, image_id, rect, label, out):
    source_rect = coordinates(rect, ("x", "y", "w", "h"))
    image = studio.call("GET", f"images/{image_id}")
    sha = image["asset_sha"]
    directory = output_dir(None, "review-crop-") if out is None else out.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    coords = "-".join(map(str, source_rect.values()))
    path = directory / f"{sha}-{coords}.png"
    if path.exists():
        path = output_dir(directory, "review-crop-") / path.name
    studio.fetch_file(f"images/{image_id}/crop", path, params=source_rect)
    return {"local_path": str(path), "image_id": image_id, "asset_sha": sha,
            "source_rect": source_rect, "label": label}


@cli.group()
def export():
    """导出可用成品。"""


@export.command("png")
@click.option("--image", "image_id", required=True)
@click.option("--revision", "revision_id")
@click.option("--out", type=click.Path(dir_okay=False, path_type=Path), required=True)
@connected
def export_png(studio, image_id, revision_id, out):
    path = out.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    studio.fetch_file(f"images/{image_id}/export.png", path,
                      params={"primary_revision_id": revision_id} if revision_id else {})
    with Image.open(path) as png:
        metadata = png.info
    return {"local_path": str(path), "sha256": digest(path), "image_id": metadata["imagegen_studio_image_id"],
            "revision_id": metadata["imagegen_studio_revision_id"] or None,
            "source_revision_ids": json.loads(metadata["imagegen_studio_source_revisions"])}


@cli.command()
@click.option("--q", default="")
@click.option("--tag", multiple=True)
@click.option("--role", default="")
@click.option("--limit", type=click.IntRange(1, 500), default=50)
@connected
def assets(studio, q, tag, role, limit):
    """搜索资产库。"""
    return studio.call("GET", "assets", params={"q": q, "tag": tag, "role": role, "limit": limit})


@cli.group()
def asset():
    """查看单个资产。"""


@asset.command("uses")
@click.argument("sha")
@connected
def asset_uses(studio, sha):
    return studio.call("GET", f"assets/{sha}/uses")


@cli.command()
@click.option("--image", "image_id")
@click.option("--asset", "sha")
@connected
def fft(studio, image_id, sha):
    """按需检查分辨率频谱。"""
    if bool(image_id) == bool(sha):
        raise ArtError("invalid_input", "请选择 --image 或 --asset 中的一项")
    path = f"images/{image_id}/fft" if image_id else f"assets/{sha}/fft"
    return studio.call("POST", path)


@cli.group()
def derive():
    """登记本机完成的衍生图。"""


class DeriveImportCommand(click.Command):
    def parse_args(self, ctx, args):
        _, _, encountered = self.make_parser(ctx).parse_args(args.copy())
        remaining = super().parse_args(ctx, args)
        ctx.meta["derive_input_order"] = [option.name for option in encountered
                                          if option.name in {"input_image", "input_asset"}]
        return remaining


@derive.command("import", cls=DeriveImportCommand)
@click.argument("file", type=EXISTING_FILE)
@click.option("--slot", "slot_id", required=True)
@click.option("--kind", required=True)
@click.option("--input-image", multiple=True)
@click.option("--input-asset", multiple=True)
@click.option("--tool", "tool_name")
@click.option("--tool-version")
@click.option("--model", "model_name")
@click.option("--scale", "scale_factor", type=float)
@click.option("--note")
@click.option("--params", help="操作参数的 JSON 对象。")
@click.option("--final", "--set-as-final", "set_as_final", is_flag=True)
@connected
@click.pass_context
def import_derived(ctx, studio, file, input_image, input_asset, **options):
    scale = options["scale_factor"]
    if scale is not None and (not math.isfinite(scale) or scale <= 0):
        raise ArtError("invalid_input", "倍率必须为正数")
    options["params"] = json.loads(options["params"]) if options["params"] is not None else {}
    if not isinstance(options["params"], dict):
        raise ArtError("invalid_input", "操作参数必须是 JSON 对象")
    inputs = []
    values = {"input_image": iter(input_image), "input_asset": iter(input_asset)}
    for kind in ctx.meta["derive_input_order"]:
        value, _, role = next(values[kind]).partition(":")
        item = {"asset_sha": value, "role": role or "来源"}
        if kind == "input_image":
            image = studio.call("GET", f"images/{value}")
            item |= {"asset_sha": image["asset_sha"], "image_id": value}
        inputs.append(item)
    output = studio.add([file])["assets"][0]
    return studio.call("POST", "operations/import", json=options | {"output_asset_sha": output["asset_sha"], "inputs": inputs})


@cli.command()
@click.argument("run_id")
@click.option("--timeout", type=click.FloatRange(min=0), callback=timeout_value, default=600.0)
@connected
def wait(studio, run_id, timeout):
    return run_result(studio.wait(run_id, timeout))


@cli.group()
def review():
    """投递候选图和整页 HTML。"""


@review.command("add")
@click.option("--slot", "slot_id")
@click.option("--images", "image_ids", multiple=True, metavar="ID")
@click.argument("more_images", nargs=-1)
@click.option("--html", type=EXISTING_FILE)
@click.option("--question", required=True)
@connected
def review_add(studio, slot_id, image_ids, more_images, html, question):
    items = [{"image_id": image} for image in (*image_ids, *more_images)]
    if not items and not html:
        raise ArtError("invalid_input", "请提供候选图 ID 或 HTML 文件")
    if html:
        record = studio.add([html])["assets"][0]
        items.append({"html_asset_sha": record["asset_sha"]})
    return studio.call("POST", "review-sets", json={"slot_id": slot_id, "question": question, "items": items})


@cli.command()
@click.option("--run", "run_id", required=True)
@click.option("--file", required=True, type=EXISTING_FILE)
@click.option("--index", type=click.IntRange(min=0), default=0)
@click.option("--note")
@click.option("--complete", is_flag=True)
@connected
def reconcile(studio, run_id, file, index, note, complete):
    asset = studio.add([file])["assets"][0]
    return studio.call("POST", f"runs/{run_id}/reconcile", json={
        "asset_sha": asset["asset_sha"], "ordinal": index, "note": note, "mark_complete": complete,
    })


if __name__ == "__main__":
    cli()
