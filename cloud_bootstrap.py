"""Install a pinned, verified public demonstration bundle outside the checkout."""

import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

FILES = {
    "processed/analytics.sqlite", "processed/analytics.overview.json",
    "reports/dataset_profile.json", "reports/feature_report.json",
    "reports/evaluation_report.json", "reports/financial_impact_report.json",
}
MAX_ARCHIVE = 2_200_000_000
MAX_EXPANDED = 2_200_000_000


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack_verified(archive, destination, expected_sha):
    """Reject unpinned archives, unexpected paths, symlinks and altered members."""
    if digest(archive) != expected_sha:
        raise ValueError("Public demo download checksum mismatch.")
    destination = Path(destination)
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if len(entries) != len(FILES) + 1 or {i.filename for i in entries} != FILES | {"manifest.json"}:
            raise ValueError("Unexpected public demo bundle members.")
        if sum(i.file_size for i in entries) > MAX_EXPANDED:
            raise ValueError("Public demo bundle exceeds the size limit.")
        if any((i.external_attr >> 16) & 0o170000 == 0o120000 for i in entries):
            raise ValueError("Public demo bundle cannot contain symlinks.")
        if bundle.getinfo("manifest.json").file_size > 100_000:
            raise ValueError("Oversized public demo manifest.")
        manifest = json.loads(bundle.read("manifest.json"))
        if manifest.get("format") != "finsight-public-bundle-v1" or set(manifest.get("files", {})) != FILES:
            raise ValueError("Invalid public demo manifest.")
        for name in sorted(FILES):
            info = manifest["files"][name]
            if info["bytes"] != bundle.getinfo(name).file_size:
                raise ValueError("Public demo member size mismatch.")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(name) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            if digest(target) != info["sha256"]:
                raise ValueError("Public demo member checksum mismatch.")
    return manifest


def install_bundle(url, sha256, runtime):
    """Publish only a completely verified bundle; callers cache this per process."""
    runtime = Path(runtime)
    installed = runtime / sha256
    if (installed / ".complete").is_file():
        return installed
    runtime.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(runtime).free < MAX_EXPANDED + MAX_ARCHIVE:
        raise OSError("Public demo needs at least 4.4 GB free disk for installation.")
    with tempfile.TemporaryDirectory(prefix="finsight-install-", dir=runtime) as temporary:
        stage = Path(temporary)
        archive = stage / "bundle.zip"
        request = urllib.request.Request(url, headers={"User-Agent": "FinSight-public-demo/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response, archive.open("wb") as output:
            size = 0
            while block := response.read(1024 * 1024):
                size += len(block)
                if size > MAX_ARCHIVE:
                    raise ValueError("Public demo download exceeds the size limit.")
                output.write(block)
        data = stage / "data"
        unpack_verified(archive, data, sha256)
        # Rebind only filesystem identity after byte-level verification of the exact
        # published snapshot and summary. All computed values/provenance stay intact.
        from finsight.database import open_analytics
        from finsight.overview import provenance, snapshot_identity
        database = data / "processed/analytics.sqlite"
        summary_path = database.with_suffix(".overview.json")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        with open_analytics(database) as connection:
            if summary.get("provenance") != provenance(connection):
                raise ValueError("Public demo snapshot and overview provenance disagree.")
        summary["snapshot"] = snapshot_identity(database)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        os.replace(data, installed)
    # Moving a directory can change filesystem identity: bind at the final path.
    database = installed / "processed/analytics.sqlite"
    summary_path = database.with_suffix(".overview.json")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["snapshot"] = snapshot_identity(database)
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    (installed / ".complete").write_text(sha256, encoding="ascii")
    return installed
