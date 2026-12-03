import pytest
from pathlib import Path
from collector.archive import archive_file, archive_workdir, ArchiveError
from conftest import make_session

WD = Path("/Users/tester/project/proj-a")


def test_archive_file_new_skip_append(tmp_path):
    src = tmp_path / "src.jsonl"; dst = tmp_path / "dst.jsonl"
    src.write_bytes(b"line1\n")
    assert archive_file(src, dst) == ("new", 6)
    assert dst.read_bytes() == b"line1\n"
    assert archive_file(src, dst) == ("skipped", 0)
    src.write_bytes(b"line1\nline2\n")            # 源增长（追加写）
    assert archive_file(src, dst) == ("appended", 6)   # "line2\n" = 6 字节
    assert dst.read_bytes() == b"line1\nline2\n"
    assert archive_file(src, dst) == ("skipped", 0)


def test_archive_error_on_tampered_destination(tmp_path):
    src = tmp_path / "src.jsonl"; dst = tmp_path / "dst.jsonl"
    src.write_bytes(b"line1\nline2\n"); dst.write_bytes(b"line1\nTAMPER\n")
    with pytest.raises(ArchiveError):
        archive_file(src, dst)


def test_archive_workdir_includes_session_dir_and_is_incremental(tmp_path):
    proj_root = tmp_path / "projects"; arch = tmp_path / "archive"
    p = make_session(proj_root, WD, "sid00001")
    sid_dir = p.parent / "sid00001" / "subagents"
    sid_dir.mkdir(parents=True); (sid_dir / "agent-1.jsonl").write_text("{}\n")
    stats = archive_workdir(proj_root, WD, arch, [p])
    assert (stats.new_sessions, stats.skipped_sessions) == (1, 0)
    assert (arch / "proj-a" / "sid00001.jsonl").read_bytes() == p.read_bytes()
    assert (arch / "proj-a" / "sid00001" / "subagents" / "agent-1.jsonl").exists()
    stats2 = archive_workdir(proj_root, WD, arch, [p])
    assert (stats2.new_sessions, stats2.skipped_sessions, stats2.bytes_written) == (0, 1, 0)


def test_archive_workdir_appended_counts_session_once(tmp_path):
    proj_root = tmp_path / "projects"; arch = tmp_path / "archive"
    p = make_session(proj_root, WD, "sid00001")
    archive_workdir(proj_root, WD, arch, [p])
    with p.open("a") as f:
        f.write('{"type": "user", "timestamp": "2026-11-29T00:00:00.000Z"}\n')
    stats = archive_workdir(proj_root, WD, arch, [p])
    assert (stats.new_sessions, stats.appended_sessions, stats.skipped_sessions) == (0, 1, 0)
    assert stats.bytes_written > 0
