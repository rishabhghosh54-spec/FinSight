import hashlib
import json
import zipfile

import pytest

from cloud_bootstrap import FILES, digest, unpack_verified


def make_bundle(path, *, extra=False, altered=False):
    payload = {name: b"synthetic fixture" for name in FILES}
    manifest = {"format": "finsight-public-bundle-v1", "files": {
        name: {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
        for name, value in payload.items()
    }}
    if altered:
        manifest["files"][next(iter(FILES))]["sha256"] = "0" * 64
    with zipfile.ZipFile(path, "w") as z:
        for name, value in payload.items():
            z.writestr(name, value)
        z.writestr("manifest.json", json.dumps(manifest))
        if extra:
            z.writestr("../escape.txt", b"blocked")
    return digest(path)


def test_verified_bundle_extracts_only_expected_members(tmp_path):
    archive = tmp_path / "data.zip"
    pin = make_bundle(archive)
    unpack_verified(archive, tmp_path / "out", pin)
    assert all((tmp_path / "out" / name).read_bytes() == b"synthetic fixture" for name in FILES)


def test_changed_download_is_rejected_before_extracting(tmp_path):
    archive = tmp_path / "data.zip"
    make_bundle(archive)
    with pytest.raises(ValueError, match="download checksum"):
        unpack_verified(archive, tmp_path / "out", "0" * 64)
    assert not (tmp_path / "out").exists()


def test_unexpected_archive_path_is_rejected(tmp_path):
    archive = tmp_path / "data.zip"
    pin = make_bundle(archive, extra=True)
    with pytest.raises(ValueError, match="Unexpected"):
        unpack_verified(archive, tmp_path / "out", pin)
    assert not (tmp_path / "escape.txt").exists()


def test_mismatched_member_manifest_is_rejected(tmp_path):
    archive = tmp_path / "data.zip"
    pin = make_bundle(archive, altered=True)
    with pytest.raises(ValueError, match="member checksum"):
        unpack_verified(archive, tmp_path / "out", pin)
