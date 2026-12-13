"""Install only a newer, signed wheel from the configured Studio origin."""

import base64
import csv
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
from importlib.metadata import distribution

import httpx

from .. import __version__
from ..releases import Release, version_parts
from ._release_key import PUBLIC_PEM, PUBLIC_XML
from .client import ArtError


def verify_signature(release: Release, folder: Path) -> None:
    # Use the OS verifier so upgrades also work offline with the original dependencies.
    if os.name == "nt":
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """
$ErrorActionPreference = 'Stop'
$d = [Console]::In.ReadToEnd() | ConvertFrom-Json
$rsa = [Security.Cryptography.RSACryptoServiceProvider]::new()
$rsa.PersistKeyInCsp = $false
try {
    $rsa.FromXmlString($d.key)
    if (-not $rsa.VerifyData([Convert]::FromBase64String($d.payload), 'SHA256',
                             [Convert]::FromBase64String($d.sig))) { exit 1 }
} finally { $rsa.Dispose() }
"""
        command = [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script]
        payload = json.dumps({"key": PUBLIC_XML, "payload": base64.b64encode(release.payload()).decode(),
                              "sig": release.signature}).encode()
    else:
        key, signature = folder / "public.pem", folder / "signature.bin"
        key.write_text(PUBLIC_PEM, encoding="ascii")
        signature.write_bytes(base64.b64decode(release.signature))
        command = ["openssl", "dgst", "-sha256", "-verify", str(key), "-signature", str(signature)]
        payload = release.payload()
    try:
        result = subprocess.run(command, input=payload, capture_output=True, timeout=15,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ArtError("verification_unavailable", "无法调用系统签名校验工具，已停止更新") from error
    if result.returncode:
        raise ArtError("invalid_signature", "发布签名未通过校验，已停止更新")


def download(studio, release: Release, folder: Path) -> Path:
    target = folder / release.filename
    checksum = hashlib.sha256()
    size = 0
    try:
        with studio.http.stream("GET", "art/" + release.filename, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                raise ArtError("download_failed", f"安装包下载失败，HTTP {response.status_code}")
            with target.open("xb") as output:
                for chunk in response.iter_bytes(65536):
                    size += len(chunk)
                    if size > release.size:
                        raise ArtError("invalid_wheel", "安装包超出签名清单中的大小")
                    checksum.update(chunk)
                    output.write(chunk)
    except httpx.HTTPError as error:
        raise ArtError("download_failed", "下载中断，尚未安装。可重新运行 art update") from error
    if size != release.size or checksum.hexdigest() != release.sha256:
        raise ArtError("invalid_wheel", "安装包长度或 SHA-256 不匹配，已停止更新")
    return target


def install(wheel: Path, version: str):
    """Stage with pip, retain the running Windows launcher, then verify or roll back."""
    package = distribution("imagegen-studio")
    site = Path(package.locate_file("")).resolve()
    records = list(package.files or ())
    metadata = next((p for p in records if p.name == "METADATA" and p.parent.name.endswith(".dist-info")), None)
    if metadata is None:
        raise ArtError("unknown_install", "没有找到已安装的工作台包，请用当前环境的 pip 安装正式版")
    old_info = metadata.locate().parent
    source = site / "imagegen_studio"
    if (not old_info.name.startswith("imagegen_studio-") or old_info.parent.resolve() != site
            or old_info.is_symlink() or source.is_symlink()):
        raise ArtError("unknown_install", "当前安装目录不适合自动更新")
    editable = [p.locate() for p in records if p.name.startswith("__editable__") and
                p.name.endswith((".pth", ".py")) and p.locate().parent.resolve() == site]
    if editable and source.exists():
        raise ArtError("ambiguous_install", "同一环境中存在源码和发行包，请先核对当前 Python 环境")
    if not editable and source.resolve() != Path(__file__).resolve().parents[1]:
        raise ArtError("ambiguous_install", "art 加载的源码与 Python 安装路径不一致")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STUDIO_", "PIP_")) and k != "PYTHONPATH"}
    env.update(PIP_CONFIG_FILE=os.devnull, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

    def invoke(*args):
        return subprocess.run([sys.executable, *args], cwd=wheel.parent, env=env,
                              capture_output=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    # The console entry point is stable. Never overwrite an in-use art.exe or edit the user's checkout.
    with tempfile.TemporaryDirectory(prefix=".art-stage-", dir=site) as name:
        stage = Path(name)
        target = stage / "wheel"
        result = invoke("-m", "pip", "--disable-pip-version-check", "--no-input", "install",
                        "--target", str(target), "--no-index", "--no-deps", "--no-compile", str(wheel))
        if result.returncode:
            raise ArtError("install_failed", "当前 Python 未能预安装更新，旧版保持不变",
                           {"python": sys.executable, "error": result.stderr.decode("utf-8", "replace")[-300:]})
        new_info = target / f"imagegen_studio-{version}.dist-info"
        entry = new_info / "entry_points.txt"
        if not entry.is_file() or "art = imagegen_studio.cli.main:cli" not in entry.read_text(encoding="utf-8").splitlines():
            raise ArtError("incompatible_release", "启动器接口已变更，需手动升级")
        if (site / new_info.name).exists():
            raise ArtError("ambiguous_install", "目标版本已有安装记录，请核对 Python 环境")
        # Keep the original launcher's RECORD entry so pip uninstall remains correct.
        with (old_info / "RECORD").open(encoding="utf-8", newline="") as stream:
            launcher = [r for r in csv.reader(stream) if Path(r[0]).name.lower() in {"art", "art.exe"}]
        record = new_info / "RECORD"
        with record.open(encoding="utf-8", newline="") as stream:
            files = [r for r in csv.reader(stream) if r[0].split("/")[0] in {"imagegen_studio", new_info.name}]
        with record.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(files + launcher)
        # Keep backups on the same volume until a clean Python process imports the new CLI.
        backup = Path(tempfile.mkdtemp(prefix=".art-previous-", dir=site))
        moves = []
        try:
            for path in [old_info, *editable, *([source] if source.exists() else [])]:
                path.rename(backup / path.name)
                moves.append((backup / path.name, path))
            for path in [target / "imagegen_studio", new_info]:
                path.rename(site / path.name)
                moves.append((site / path.name, path))
            probe = invoke("-c", "from imagegen_studio.cli.main import cli; cli()", "--version", "--json")
            if probe.returncode or json.loads(probe.stdout)["data"]["version"] != version:
                raise ArtError("verify_install_failed", "新版启动检查未通过，已回退")
        except BaseException:
            for src, dst in reversed(moves):
                src.rename(dst)
            backup.rmdir()
            raise
        # Only the managed directories we just moved are eligible for cleanup.
        if backup.resolve().parent == site and backup.name.startswith(".art-previous-"):
            shutil.rmtree(backup, ignore_errors=True)


def update(studio, check=False):
    info = studio.call("GET", "art/latest")
    try:
        release = Release(**info)
    except (ValueError, TypeError) as error:
        raise ArtError("invalid_manifest", "工作台未返回有效的 art 更新清单") from error
    with tempfile.TemporaryDirectory(prefix="studio-art-") as temp:
        folder = Path(temp)
        verify_signature(release, folder)
        newer = version_parts(release.version) > version_parts(__version__)
        result = {"current": __version__, "latest": release.version, "update_available": newer, "updated": False}
        if not newer:
            return result | {"message": f"当前 art {__version__}，NAS 发布版 {release.version}，无需更新。"}
        if check:
            return result | {"message": f"art {__version__} 可更新到 {release.version}，请运行 art update。"}
        wheel = download(studio, release, folder)
        try:
            install(wheel, release.version)
        except subprocess.TimeoutExpired as error:
            raise ArtError("install_timeout", "安装超时，请核对当前版本及 Python 环境") from error
        return result | {"previous": __version__, "current": release.version, "updated": True,
                         "update_available": False, "message": f"art 已从 {__version__} 更新到 {release.version}。"}
