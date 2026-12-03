import subprocess
from pathlib import Path
from collector.cli import main
from conftest import write_card, make_session

REPO = Path(__file__).resolve().parent.parent
WD_A = Path("/Users/tester/project/proj-a")
WD_B = Path("/Users/tester/project/proj-b")


def run_collect(tmp_path, capsys, *extra):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    make_session(projects, WD_B, "sid00002")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data), *extra])
    out = capsys.readouterr().out
    return rc, out, data


def test_collect_then_rerun_all_skipped(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc == 0
    assert "新增 2 会话 / " in out and "、跳过 0" in out
    assert (data / "artifacts" / "proj-a").exists() is False       # 卡未声明 artifacts → 不做快照且不建目录
    assert "卡未声明产物目录" in out
    rc2, out2, _ = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc2 == 0 and "新增 0 会话 / 0 字节、跳过 2" in out2


def test_workdir_override_limits_scope(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A))
    assert rc == 0 and (data / "archive" / "proj-b").exists() is False


def test_since_override_excludes_old_sessions(tmp_path, capsys):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "old00001", first_ts="2020-01-01T00:00:00.000Z")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A), "--since", "T-1"])
    out = capsys.readouterr().out
    assert rc == 0 and "新增 0 会话 / 0 字节、跳过 0" in out


def test_card_error_returns_1(tmp_path, capsys):
    targets = tmp_path / "t"; targets.mkdir()
    (targets / "bad.yaml").write_text("skill: bad\n")             # 缺 install
    rc = main(["collect", "--skill", "bad", "--projects-root", str(tmp_path),
               "--targets-dir", str(targets), "--data-dir", str(tmp_path / "d")])
    assert rc == 1 and "install" in capsys.readouterr().err


def test_duplicate_basename_workdirs_error_before_any_archive(tmp_path, capsys):
    # 两个不同路径同 basename：档位按目录名分档会静默合并、产物快照互相覆盖，必须事前拦截
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    wd1 = Path("/Users/tester/project/x/proj-a")
    wd2 = Path("/Users/tester/project/y/proj-a")
    make_session(projects, wd1, "sid00001")
    make_session(projects, wd2, "sid00002")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(wd1), "--workdir", str(wd2)])
    err = capsys.readouterr().err
    assert rc == 1 and "proj-a" in err
    assert not (data / "archive").exists()      # 拦截在任何归档之前


def test_declared_artifacts_missing_dir_skips(tmp_path, capsys):
    # 声明了 artifacts 但目录不存在：仍走 snapshot_artifacts 的"跳过: 不存在"
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets, artifacts=".pev")
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A)])
    out = capsys.readouterr().out
    assert rc == 0 and "跳过: 不存在" in out and ".pev" in out


def test_rsi_script_help_smoke():
    assert subprocess.run([str(REPO / "rsi"), "collect", "--help"],
                          capture_output=True).returncode == 0
