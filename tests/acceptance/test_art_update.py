"""Authenticated distribution and rejection paths, isolated from the installed CLI."""

import base64
import hashlib
import json

import pytest

from imagegen_studio import __version__
from imagegen_studio.cli import update as updater
from imagegen_studio.cli.client import ArtError, Studio
from imagegen_studio.config import Settings
from imagegen_studio.releases import version_parts
from test_m0_foundation import studio_client


def test_only_authenticated_release_files(tmp_path, monkeypatch):
    folder = tmp_path / "published"
    folder.mkdir()
    settings = Settings(data_dir=tmp_path / "store", agent_token="local-fixture", disable_scheduler=True,
                        art_release_dir=folder)
    content = b"offline test fixture"
    name = "imagegen_studio-88.0.0-py3-none-any.whl"
    manifest = {"version": "88.0.0", "filename": name, "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(), "signature": base64.b64encode(bytes(384)).decode()}
    (folder / name).write_bytes(content)
    (folder / "private.txt").write_text("unpublished")
    (folder / "latest.json").write_text(json.dumps(manifest))
    with studio_client(settings) as api:
        assert api.get("/api/v1/art/latest").status_code == 401
        assert api.get("/api/v1/art/" + name).status_code == 401
        api.headers["Authorization"] = "Bearer local-fixture"
        assert api.get("/api/v1/art/private.txt").status_code == 404
        assert api.get("/api/v1/art/latest").json() == manifest
        assert api.get("/api/v1/art/" + name).content == content
        client = Studio(str(api.base_url), settings.agent_token, tmp_path / "cache")
        with client.http:
            monkeypatch.setattr(updater, "install", lambda *_: pytest.fail("must not install"))
            with pytest.raises(ArtError, match="签名"):
                updater.update(client)
            monkeypatch.setattr(updater, "verify_signature", lambda *_: None)
            assert updater.update(client, check=True)["update_available"]
            (folder / name).write_bytes(b"x" * len(content))
            with pytest.raises(ArtError, match="SHA-256"):
                updater.update(client)
            monkeypatch.setattr(updater, "__version__", "89.0.0")
            assert not updater.update(client)["updated"]
        (folder / "latest.json").write_text(json.dumps(manifest | {"filename": "../private.txt"}))
        assert api.get("/api/v1/art/latest").status_code == 503


def test_release_order():
    assert version_parts("0.10.0") > version_parts("0.9.9")
    assert len(version_parts(__version__)) == 3
    for invalid in ["0.2.0-dev", "01.0.0", "0.2", "0.2.0/extra", None]:
        with pytest.raises(ValueError):
            version_parts(invalid)
