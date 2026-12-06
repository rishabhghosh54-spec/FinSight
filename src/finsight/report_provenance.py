"""Input fingerprints shared by paired aggregate reports."""

import hashlib
import os
import re
from contextlib import contextmanager
from pathlib import Path

from .ingestion import DatasetError

RAW_FORMAT = "finsight-sparkov-raw-v1"
EVALUATION_FORMAT = "finsight-evaluation-v1"
SPLITS = ("train", "test")


def file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@contextmanager
def raw_input_provenance(train, test):
    """Fingerprint the split inputs and check that they stay stable while consumed."""
    paths = {"train": Path(train), "test": Path(test)}
    identities, digests = {}, {}
    for split, path in paths.items():
        with path.open("rb") as stream:
            identities[split] = file_identity(os.fstat(stream.fileno()))
            digests[split] = hashlib.file_digest(stream, "sha256").hexdigest()
            if identities[split] != file_identity(os.fstat(stream.fileno())):
                raise DatasetError(f"The {split} CSV changed while it was being hashed. Rerun with stable input files.")
    yield {"format": RAW_FORMAT, "raw_sha256": digests}
    for split, path in paths.items():
        with path.open("rb") as stream:
            if identities[split] != file_identity(os.fstat(stream.fileno())):
                raise DatasetError(f"The {split} CSV changed during report generation. Rerun with stable input files.")


def has_digests(value, roles):
    return isinstance(value, dict) and value.keys() == set(roles) and all(
        isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in value.values()
    )
