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


from collector.scope import skill_names_in_session, skill_name_from_injection, \
    read_session_cwd, discover_workdirs
from conftest import DEFAULT_INVOKE


def test_skill_name_three_sources():
    old = DEFAULT_INVOKE.format(home="/Users/tester", skill="module-design", title="Module Design")
    assert skill_name_from_injection(old) == "module-design"                # 老格式：路径 basename
    assert skill_name_from_injection("---\nname: api-design\n---\nBase directory for this skill: /x/y\n") == "api-design"
    assert skill_name_from_injection("<command-name>/superpowers:writing-plans</command-name>") == "writing-plans"


def test_session_skill_names_and_cwd(tmp_path):
    p = make_session(tmp_path, WD, "inv00001", invoke_skill="module-design")
    assert skill_names_in_session(p) == {"module-design"}
    assert read_session_cwd(p) == str(WD)


def test_discovery_ignores_plain_mentions(tmp_path):
    # 目录 A：真实注入（isMeta 行）→ 入选；目录 B：只在普通 user 正文里提及 → 不入选
    make_session(tmp_path, WD, "aaa00001", invoke_skill="module-design")
    wd_b = Path("/Users/tester/project/proj-b")
    p = make_session(tmp_path, wd_b, "bbb00001", first_ts="2026-11-28T10:00:00.000Z")
    with p.open("a") as f:
        f.write('{"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": "%s", '
                '"message": {"role": "user", "content": "我们去查 module-design 的日志吧"}}\n' % wd_b)
    assert discover_workdirs(tmp_path, "module-design") == [WD]


def test_discovery_uses_any_card_skill_and_ignores_legacy_install(tmp_path):
    from collector.card import load_card
    from conftest import write_card
    projects = tmp_path / "projects"
    make_session(projects, WD, "second", invoke_skill="beta")
    make_session(projects, tmp_path / "outside", "third", invoke_skill="gamma")
    for names in ("beta", "alpha;beta", "alpha  ;  beta"):
        card = load_card(write_card(tmp_path, skill=names, install=str(tmp_path / "absent")))
        assert discover_workdirs(projects, card.skill) == [WD]
