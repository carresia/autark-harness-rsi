import pytest
from pathlib import Path
from collector.card import load_card, CardError
from conftest import write_card


def test_load_full_card(tmp_path):
    p = write_card(tmp_path, workdirs=["~/project/a", "/tmp/b"], since="T-7",
                   replay_runs=5, artifacts=".custom")
    card = load_card(p)
    assert card.skill == "test-skill"
    assert not hasattr(card, "install")
    assert card.workdirs == [Path("~/project/a").expanduser(), Path("/tmp/b")]
    assert card.since == "T-7" and card.replay_runs == 5 and card.artifacts == ".custom"


def test_defaults_on_minimal_card(tmp_path):
    card = load_card(write_card(tmp_path))
    assert card.workdirs is None and card.since is None
    assert card.replay_runs == 3 and card.artifacts is None and card.problems == []


def test_missing_required_field_raises(tmp_path):
    missing = "skill"
    full = {"skill": "test-skill", "install": "~/.claude/skills/test-skill"}
    full.pop(missing)
    p = tmp_path / "test-skill.yaml"
    p.write_text("".join(f"{k}: {v}\n" for k, v in full.items()))
    with pytest.raises(CardError, match=missing):
        load_card(p)


def test_bad_since_enum_raises(tmp_path):
    with pytest.raises(CardError, match="T-3"):
        load_card(write_card(tmp_path, since="T-3"))


def test_missing_card_file_raises(tmp_path):
    with pytest.raises(CardError, match="no-such"):
        load_card(tmp_path / "no-such.yaml")


def _raw_card(tmp_path, body: str) -> Path:
    p = tmp_path / "test-skill.yaml"
    p.write_text("skill: test-skill\ninstall: ~/.claude/skills/test-skill\n" + body)
    return p


def test_non_list_workdirs_raises(tmp_path):
    # 手写卡漏了 "-"：字符串被逐字符迭代 → 15 个垃圾路径静默空转，必须拦下
    with pytest.raises(CardError, match="workdirs"):
        load_card(_raw_card(tmp_path, "workdirs: ~/project/a\n"))


def test_non_list_problems_raises(tmp_path):
    with pytest.raises(CardError, match="problems"):
        load_card(_raw_card(tmp_path, "problems: oops\n"))


def test_non_numeric_replay_runs_raises(tmp_path):
    with pytest.raises(CardError, match="replay_runs"):
        load_card(_raw_card(tmp_path, "replay_runs: abc\n"))


def test_empty_artifacts_raises(tmp_path):
    # 空串会让快照目标变成整个工作目录（Path(wd) / "" == wd），必须拦下
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, 'artifacts: ""\n'))


def test_non_string_artifacts_raises(tmp_path):
    # list/bool 会被 str() 强转成垃圾路径，静默误抄
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, "artifacts: [a, b]\n"))


def test_dot_or_dotdot_artifacts_raises(tmp_path):
    # "." 会让快照目标变成整个工作目录（Path(wd)/"." == wd），".." 越出一级——与空串同类灾难
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, "artifacts: .\n"))
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, "artifacts: ..\n"))


def test_absolute_artifacts_raises(tmp_path):
    # 绝对路径拼 Path 会整体替换：dest==src，rmtree 先删的就是源产物目录
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, "artifacts: /abs/.pev\n"))


def test_archive_injection_supplies_install_location(tmp_path):
    # 不知道当前安装路径时也能立案，历史路径由归档里的注入记录提供。
    path = tmp_path / "target.yaml"
    path.write_text("skill: design\n", encoding="utf-8")
    assert load_card(path).skill == "design"
