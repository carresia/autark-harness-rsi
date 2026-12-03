import pytest
from pathlib import Path
from collector.card import load_card, CardError
from conftest import write_card


def test_load_full_card(tmp_path):
    p = write_card(tmp_path, workdirs=["~/project/a", "/tmp/b"], since="T-7",
                   replay_runs=5, artifacts=".custom")
    card = load_card(p)
    assert card.skill == "test-skill"
    assert card.install == Path("~/.claude/skills/test-skill").expanduser()
    assert card.workdirs == [Path("~/project/a").expanduser(), Path("/tmp/b")]
    assert card.since == "T-7" and card.replay_runs == 5 and card.artifacts == ".custom"


def test_defaults_on_minimal_card(tmp_path):
    card = load_card(write_card(tmp_path))
    assert card.workdirs is None and card.since is None
    assert card.replay_runs == 3 and card.artifacts == ".pev" and card.problems == []


@pytest.mark.parametrize("missing", ["skill", "install"])
def test_missing_required_field_raises(tmp_path, missing):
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
