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


# ---- Task 2: 用户信号 ----
from conftest import add_user_tool_result

D4_INPUT = {"questions": [{"header": "旧请求识别", "multiSelect": False,
    "question": "硬删除后，采用哪种方式识别并拒绝旧保存请求？",
    "options": [{"label": "仅保留请求键 (Recommended)"}, {"label": "完全不保留记录"},
                {"label": "使用全局保存代际"}]}]}
D4_ANSWER = ("你把最近删除/保存的内容的md5作为一条键放在缓存中10分钟，如果10分钟内，"
             "同一条键有相同的操作，则不处理，这保证了幂等性。\n"
             "删除后旧保存请求若再次到达，可能被当作新保存 - 我接受这样的代价(我之前想的简单了)。")
D4_RESULT = ('The user answered: "硬删除后，采用哪种方式识别并拒绝旧保存请求？"="' + D4_ANSWER +
             '". Read the answers carefully.')

def _ask_pair(p, tool_input, result, tool_id="tool-x1"):
    add_assistant(p, [{"type": "tool_use", "id": tool_id, "name": "AskUserQuestion",
                       "input": tool_input}])
    add_user_tool_result(p, tool_id, result)

def test_ask_answer_free_input_verbatim(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    _ask_pair(p, D4_INPUT, D4_RESULT)
    ask = [e for e in parse_session_file(p) if e["kind"] == "user.ask_answer"][0]
    q = "硬删除后，采用哪种方式识别并拒绝旧保存请求？"
    assert ask["payload"]["answers"][q] == D4_ANSWER                    # 逐字，含换行
    assert ask["payload"]["free_input"][q] is True                      # 3 选项全拒
    assert ask["payload"]["questions"][0]["options"] == [
        "仅保留请求键 (Recommended)", "完全不保留记录", "使用全局保存代际"]

def test_ask_answer_option_pick(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    _ask_pair(p, D4_INPUT,
              'Your questions have been answered: "硬删除后，采用哪种方式识别并拒绝旧保存请求？"='
              '"仅保留请求键 (Recommended)". You can now continue.', tool_id="tool-x2")
    ask = [e for e in parse_session_file(p) if e["kind"] == "user.ask_answer"][0]
    q = "硬删除后，采用哪种方式识别并拒绝旧保存请求？"
    assert ask["payload"]["free_input"][q] is False

D3_TEXT = ("如果硬删除，就需要删除所有元数据，不需要过度防御。不要：硬删除后仍保留少量非内容元数据，"
           "用于防止旧请求重新保存和 AI 晚到结果复活。这种功能，这会增加服务的复杂度！！")

def test_correction_severity_and_acceptance(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "你记录字节干啥？？愚蠢！！", ts="2026-11-28T11:30:00.000Z", line_uuid="stupid-1")
    add_user_typed(p, D3_TEXT, line_uuid="d3-1")
    add_user_typed(p, "什么叫“AI晚到结果复活”？？", ts="2026-11-28T12:00:00.000Z", line_uuid="q-1")
    add_user_typed(p, "done，继续独立评审", ts="2026-11-28T13:00:00.000Z", line_uuid="ok-1")
    add_user_typed(p, "很好，这样比较好", ts="2026-11-28T14:00:00.000Z", line_uuid="good-1")
    evs = parse_session_file(p)
    corr = {e["dedupe_key"]: e["payload"]["severity"] for e in evs if e["kind"] == "user.correction"}
    assert corr == {"stupid-1": "severe", "d3-1": "high", "q-1": "normal"}
    # done/继续 只表示验收通过，不等于夸赞；明确夸赞另记 positive_feedback，
    # 否则 P2 会把一句“很好”当成验收信号去用（FR-D3）
    assert [e["dedupe_key"] for e in evs if e["kind"] == "user.acceptance"] == ["ok-1"]
    assert [e["dedupe_key"] for e in evs if e["kind"] == "user.positive_feedback"] == ["good-1"]


def test_same_message_can_be_correction_and_praise(tmp_path):
    # 一句话里先夸后纠偏时两种信号都要留：事件按类型分开去重，不能互相顶掉
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "很好，但是为什么还保留了元数据？", line_uuid="mix-1")
    evs = parse_session_file(p)
    assert sorted(e["kind"] for e in evs if e["dedupe_key"] == "mix-1") == [
        "user.correction", "user.positive_feedback", "user.typed"]


# ---- Task 3: 工具事件 ----
def test_patch_applied_write_edit(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_assistant(p, [{"type": "tool_use", "id": "w-1", "name": "Write",
                       "input": {"file_path": "/x/state.json", "content": "{}"}}])
    add_assistant(p, [{"type": "tool_use", "id": "e-1", "name": "Edit",
                       "input": {"file_path": "/x/state.json", "old_string": "a", "new_string": "b"}}])
    add_assistant(p, [{"type": "tool_use", "id": "r-1", "name": "Read",
                       "input": {"file_path": "/x/state.json"}}])
    patches = {e["payload"]["tool"]: e["payload"] for e in parse_session_file(p)
               if e["kind"] == "patch.applied"}
    assert set(patches) == {"Write", "Edit"}
    assert patches["Write"]["content"] == "{}"
    assert patches["Edit"]["old_string"] == "a" and patches["Edit"]["new_string"] == "b"

def test_multiedit_and_skill_invoke_have_source_locators(tmp_path):
    # 根因报告要能指回归档里的具体位置：MultiEdit 写入的内容不能漏收，skill 注入要带真实行号
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "开始设计", line_uuid="t-1")
    add_user_typed(p, "Base directory for this skill: /x/module-design\n# Module Design\n规则正文",
                   is_meta=True, line_uuid="inj-2")
    edits = [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "d"}]
    add_assistant(p, [{"type": "tool_use", "id": "me-1", "name": "MultiEdit",
                       "input": {"file_path": "/x/state.json", "edits": edits}}])
    evs = parse_session_file(p)
    patches = [e["payload"] for e in evs if e["kind"] == "patch.applied"]
    assert len(patches) == 1
    assert patches[0]["tool"] == "MultiEdit"
    assert patches[0]["input"] == {"file_path": "/x/state.json", "edits": edits}
    inv = [e for e in evs if e["kind"] == "skill.invoke"][0]
    assert inv["payload"]["line_no"] == 4
    # 行号必须真的指到归档里那一行注入，不是一个碰巧相等的数
    assert "Base directory for this skill" in p.read_text().splitlines()[inv["payload"]["line_no"] - 1]


def test_validate_run_paired_result(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_assistant(p, [{"type": "tool_use", "id": "v-1", "name": "Bash",
                       "input": {"command": "python3 .pev/validate.py --all"}}])
    add_user_tool_result(p, "v-1", "依赖无环: true\nowner 唯一: true")
    runs = [e for e in parse_session_file(p) if e["kind"] == "validate.run"]
    assert len(runs) == 1
    assert runs[0]["payload"]["result_text"] == "依赖无环: true\nowner 唯一: true"

def test_validate_run_unpaired_not_emitted_and_appended_complete(tmp_path):
    # 评审 I-4：配对完成才发事件——tool_use 单独入库后再追加 result，载荷必须完整
    p = make_session(tmp_path, WD, "sid00001")
    add_assistant(p, [{"type": "tool_use", "id": "v-9", "name": "Bash",
                       "input": {"command": "python3 validate.py"}}])
    assert [e for e in parse_session_file(p) if e["kind"] == "validate.run"] == []
    add_user_tool_result(p, "v-9", "依赖无环: true")
    runs = [e for e in parse_session_file(p) if e["kind"] == "validate.run"]
    assert len(runs) == 1 and runs[0]["payload"]["result_text"] == "依赖无环: true"
