"""Read Sparkov CSV files in bounded, text-preserving chunks."""

import csv
from pathlib import Path
from typing import Iterator, TextIO

import pandas as pd

DEFAULT_CHUNK_SIZE = 100_000
EXPORT_INDEX_HEADERS = {"", "Unnamed: 0"}


class DatasetError(ValueError):
    """A dataset could not be read or does not match the expected schema."""


def _check_structure(stream: TextIO, path: Path) -> list[str]:
    # Pandas can pad short records or infer an index from extra fields.
    # Check record widths and quoting before handing the stream to pandas.
    reader = csv.reader(stream, strict=True)
    try:
        header = next(reader, None)
        if not header:
            raise DatasetError(f"Empty dataset or missing CSV header: {path}")
        if any("\x00" in name for name in header):
            raise DatasetError(f"Malformed CSV header (NUL character): {path}")
        if len(set(header)) != len(header):
            raise DatasetError(f"Malformed CSV header (duplicate columns): {path}")
        if any(not name.strip() and (index != 0 or name != "")
               for index, name in enumerate(header)):
            raise DatasetError(f"Malformed CSV header (blank column name): {path}")
        if header[0] == "" and "Unnamed: 0" in header:
            raise DatasetError(f"Malformed CSV header (ambiguous export index): {path}")

        has_rows = False
        for row in reader:
            if not row:
                continue
            has_rows = True
            if len(row) != len(header) or any("\x00" in field for field in row):
                raise DatasetError(
                    f"Malformed CSV at line {reader.line_num}: expected "
                    f"{len(header)} fields and no NUL characters in {path}"
                )
        if not has_rows:
            raise DatasetError(f"Empty dataset (header without transactions): {path}")
        return header
    except csv.Error:
        raise DatasetError(f"Malformed CSV near line {reader.line_num}: {path}") from None


def read_csv_chunks(
    path: str | Path, chunk_size: int = DEFAULT_CHUNK_SIZE,
    *, columns: tuple[str, ...] | None = None,
) -> Iterator[pd.DataFrame]:
    """Yield DataFrames with text fields intact, excluding a leading export index."""
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("Chunk size must be a positive integer.")
    path = Path(path)
    if not path.is_file():
        raise DatasetError(f"Dataset file does not exist or is not a regular file: {path}")
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            header = _check_structure(stream, path)
            if columns is not None and (missing := sorted(set(columns).difference(header))):
                raise DatasetError(f"Missing required columns: {', '.join(missing)}")
            stream.seek(0)
            with pd.read_csv(
                stream, chunksize=chunk_size, dtype="string", keep_default_na=False,
                on_bad_lines="error", skip_blank_lines=True,
                usecols=None if columns is None else lambda name: name in columns,
            ) as reader:
                for chunk in reader:
                    if columns is not None:
                        chunk = chunk.loc[:, list(columns)]
                    elif chunk.columns[0] in EXPORT_INDEX_HEADERS:
                        chunk = chunk.iloc[:, 1:]
                    yield chunk
    except UnicodeError:
        raise DatasetError(f"Dataset is not valid UTF-8: {path}") from None
    except (pd.errors.ParserError, pd.errors.EmptyDataError):
        raise DatasetError(f"Unable to parse CSV: {path}") from None
    except OSError as exc:
        raise DatasetError(f"Unable to read dataset: {path} ({exc.strerror})") from None

