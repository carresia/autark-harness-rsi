from datetime import datetime, timezone
from pathlib import Path
from collector.scope import (encode_workdir, list_sessions, session_first_ts,
                             since_cutoff, sessions_in_scope)
from conftest import make_session

WD = Path("/Users/tester/project/proj-a")


def test_encode_workdir_normalization():
    assert encode_workdir(WD) == "-Users-tester-project-proj-a"
    assert encode_workdir(Path("/Users/tester/project/proj-a/")) == "-Users-tester-project-proj-a"


def test_list_sessions_sorted_and_missing_dir(tmp_path):
    b = make_session(tmp_path, WD, "bbbb1111"); a = make_session(tmp_path, WD, "aaaa2222")
    assert list_sessions(tmp_path, WD) == [a, b]
    assert list_sessions(tmp_path, Path("/Users/tester/project/never")) == []


def test_session_first_ts_skips_meta_lines(tmp_path):
    p = make_session(tmp_path, WD, "sid00001", first_ts="2026-11-28T10:55:00.735Z")
    assert session_first_ts(p) == datetime(2026, 11, 28, 10, 55, 0, 735000, tzinfo=timezone.utc)
    assert session_first_ts(make_session(tmp_path, WD, "sid00002", first_ts=None)) is None


def test_since_boundary_and_inclusion(tmp_path):
    cutoff = since_cutoff("T-7", now=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc))
    old = make_session(tmp_path, WD, "old00001", first_ts="2026-11-20T00:00:00.000Z")
    edge = make_session(tmp_path, WD, "edge0001", first_ts=cutoff.isoformat())
    new = make_session(tmp_path, WD, "new00001", first_ts="2026-11-27T00:00:00.000Z")
    no_ts = make_session(tmp_path, WD, "nots0001", first_ts=None)
    got = {p.name for p in sessions_in_scope(tmp_path, WD, cutoff)}
    assert old.name not in got and {edge.name, new.name, no_ts.name} <= got
    assert len(sessions_in_scope(tmp_path, WD, None)) == 4
