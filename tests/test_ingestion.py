import pytest

from finsight.ingestion import DatasetError, read_csv_chunks


def test_preserves_text_and_drops_export_index(tmp_path):
    path = tmp_path / "source.csv"
    original = ",cc_num,trans_num,merchant\n0,0000123,0004,\"Shop, Inc.\"\n\n1,12345678901234567890,NA,Other\n"
    path.write_text(original, encoding="utf-8")

    first, second = read_csv_chunks(path, 1)

    assert list(first.columns) == ["cc_num", "trans_num", "merchant"]
    assert first.iloc[0].tolist() == ["0000123", "0004", "Shop, Inc."]
    assert second.iloc[0].tolist() == ["12345678901234567890", "NA", "Other"]
    assert path.read_text(encoding="utf-8") == original


def test_projection_preserves_requested_column_order_across_chunks(tmp_path):
    path = tmp_path / "reordered.csv"
    path.write_text(
        ",merchant,trans_num,cc_num\n0,Shop,0004,000123\n1,Other,NA,000456\n",
        encoding="utf-8",
    )
    columns = ("cc_num", "merchant", "trans_num")

    chunks = list(read_csv_chunks(path, 1, columns=columns))

    assert [tuple(chunk.columns) for chunk in chunks] == [columns, columns]
    assert [chunk.iloc[0].tolist() for chunk in chunks] == [
        ["000123", "Shop", "0004"],
        ["000456", "Other", "NA"],
    ]


def test_missing_file(tmp_path):
    with pytest.raises(DatasetError, match="does not exist"):
        list(read_csv_chunks(tmp_path / "missing.csv"))


@pytest.mark.parametrize("content", ["", "cc_num,trans_num\n"])
def test_empty_dataset(tmp_path, content):
    path = tmp_path / "empty.csv"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(DatasetError, match="Empty dataset"):
        list(read_csv_chunks(path))


@pytest.mark.parametrize("row", ["one", "one,two,three", '"unclosed,two'])
def test_malformed_record(tmp_path, row):
    path = tmp_path / "malformed.csv"
    path.write_text(f"cc_num,trans_num\n{row}\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="Malformed CSV"):
        list(read_csv_chunks(path))


def test_invalid_chunk_size(tmp_path):
    with pytest.raises(ValueError, match="positive integer"):
        list(read_csv_chunks(tmp_path / "unused.csv", 0))

@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"cc_num,trans_num\n01,\xff\n", "not valid UTF-8"),
        (b"cc_num,trans_num\x00\n01,id\n", "NUL character"),
        (b"cc_num,trans_num\n01,id\x00\n", "no NUL characters"),
        (b",cc_num,Unnamed: 0\n0,01,id\n", "ambiguous export index"),
        (b"cc_num,cc_num\n01,id\n", "duplicate columns"),
        (b"cc_num, \n01,id\n", "blank column name"),
    ],
)
def test_rejects_ambiguous_or_corrupted_input(tmp_path, content, error):
    path = tmp_path / "corrupt.csv"
    path.write_bytes(content)
    with pytest.raises(DatasetError, match=error):
        list(read_csv_chunks(path, 1))
