from pathlib import Path
from collector.artifacts import snapshot_artifacts

WD = Path("/Users/tester/project/proj-a")


def test_skip_when_missing(tmp_path):
    assert snapshot_artifacts(tmp_path, ".pev", tmp_path / "dest") == "跳过: 不存在"
    assert not (tmp_path / "dest").exists()


def test_snapshot_tree_and_refresh_semantics(tmp_path):
    (tmp_path / "proj-a" / ".pev" / "round1").mkdir(parents=True)
    f = tmp_path / "proj-a" / ".pev" / "round1" / "state.json"; f.write_text("{}")
    assert "ok: 1 文件" in snapshot_artifacts(tmp_path / "proj-a", ".pev", tmp_path / "dest")
    assert (tmp_path / "dest" / "proj-a" / ".pev" / "round1" / "state.json").read_text() == "{}"
    f.unlink()                                    # 源删了文件，快照刷新后不再有
    snapshot_artifacts(tmp_path / "proj-a", ".pev", tmp_path / "dest")
    assert not (tmp_path / "dest" / "proj-a" / ".pev" / "round1" / "state.json").exists()
