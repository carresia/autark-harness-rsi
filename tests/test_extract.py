from pathlib import Path
from collector.extract import parse_session_file
from conftest import (make_session, add_user_typed, add_api_request, add_assistant,
                      _append)

WD = Path("/Users/tester/project/proj-a")


def test_session_start_fields(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_api_request(p)
    add_assistant(p, [{"type": "text", "text": "好"}])
    evs = {e["kind"]: e for e in parse_session_file(p)}
    s = evs["session.start"]
    assert s["session_id"] == "sid00001"
    assert s["payload"]["cwd"] == str(WD)
    assert s["payload"]["cli_version"] == "2.1.332"
    assert s["payload"]["model"] == "claude-x"


def test_skill_invoke_from_meta_line(tmp_path):
    p = make_session(tmp_path, WD, "sid00001", invoke_skill="module-design")
    inv = [e for e in parse_session_file(p) if e["kind"] == "skill.invoke"]
    assert len(inv) == 1
    assert inv[0]["payload"]["skill"] == "module-design"
    assert inv[0]["payload"]["release_id"] is None          # 老会话无标记


def test_skill_invoke_release_id_grepped(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "Base directory for this skill: /x/module-design\n<!-- pev-skill-release: r-abc.12 -->",
                   is_meta=True, line_uuid="inj-1")
    inv = [e for e in parse_session_file(p) if e["kind"] == "skill.invoke"][0]
    assert inv["payload"]["release_id"] == "r-abc.12"


def test_impostor_lines_excluded(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "<command-name>/clear</command-name>", line_uuid="c-1")   # 命令回显
    add_user_typed(p, "<local-command-caveat>…</local-command-caveat>", is_meta=True, line_uuid="c-2")
    add_user_typed(p, "Another Claude session sent a message:\n{\"verdict\":\"REVISE\"}",
                   origin="peer", line_uuid="c-3")                              # 子代理回帧
    add_user_typed(p, "进行模块设计", line_uuid="real-1")
    typed = [e for e in parse_session_file(p) if e["kind"] == "user.typed"]
    assert [e["payload"]["text"] for e in typed] == ["进行模块设计"]
    assert typed[0]["dedupe_key"] == "real-1"


def test_text_block_content_joined(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    _append(p, {"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": str(WD),
                "uuid": "tb-1", "origin": {"kind": "human"},
                "message": {"role": "user", "content": [{"type": "text", "text": "第一段"},
                                                        {"type": "text", "text": "第二段"}]}})
    typed = [e for e in parse_session_file(p) if e["kind"] == "user.typed"]
    assert typed[0]["payload"]["text"] == "第一段\n第二段"
