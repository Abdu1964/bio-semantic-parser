"""Upload IDs come from the file's content: files with the same name never share an ID or overwrite each other."""
import io

from api.pipeline_utils import _upload_id, save_upload


def test_same_stem_different_files_get_different_ids(tmp_path):
    a = save_upload(io.BytesIO(b"docx bytes"), "ui_test.docx", tmp_path)
    b = save_upload(io.BytesIO(b"zip bytes"), "ui_test.zip", tmp_path)
    assert _upload_id(a) != _upload_id(b)
    assert _upload_id(a).startswith("ui_test-")


def test_same_name_different_content_is_not_overwritten(tmp_path):
    first = save_upload(io.BytesIO(b"first paper"), "paper.pdf", tmp_path)
    second = save_upload(io.BytesIO(b"second paper"), "paper.pdf", tmp_path)
    assert first != second
    assert first.read_bytes() == b"first paper"
    assert second.read_bytes() == b"second paper"
    assert _upload_id(first) != _upload_id(second)


def test_same_file_again_keeps_its_path_and_id(tmp_path):
    first = save_upload(io.BytesIO(b"same paper"), "paper.pdf", tmp_path)
    again = save_upload(io.BytesIO(b"same paper"), "paper.pdf", tmp_path)
    assert first == again
    assert _upload_id(first) == _upload_id(again)
    assert not list(tmp_path.glob(".*.part"))


def test_renamed_copy_keeps_one_hash(tmp_path):
    save_upload(io.BytesIO(b"v1"), "paper.tar.gz", tmp_path)
    second = save_upload(io.BytesIO(b"v2"), "paper.tar.gz", tmp_path)
    assert second.name.endswith(".tar.gz")
    uid = _upload_id(second)
    assert uid.count("-") == 1 and uid.startswith("paper-")
