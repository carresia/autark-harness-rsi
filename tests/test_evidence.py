"""可核对的证据目录（FR-D4/D5、CON-4）：每条证据能指回归档行或快照文件，编号稳定不随遍历顺序变。"""
import json
from pathlib import Path

from collector.discover import collect_packets
from collector.evidence import (build_evidence_catalog, build_packet_evidence,
                                collect_behavior_events, read_snapshot_lines,
                                resolve_snapshot_anchor)
from collector.extract import parse_session_file
from conftest import (_append, make_session, add_user_typed, add_assistant,
                      add_user_tool_result)

WD = Path("/Users/tester/project/proj-a")
SID = "sid00001"
DOC = ".pev/r1/module/output/M1/m.md"
SCRIPT = ("import pathlib\n"
          "for mid in ('M1', 'M2'):\n"
          "    out = base / 'module' / 'output' / mid\n"
          "    (out / 'module-design.md').write_text(render(mid), encoding='utf-8')\n")
QUESTION = "硬删除后怎么识别旧保存请求？"
OPTIONS = ["只保留请求键", "不保留记录", "全局保存代际"]
FREE_INPUT = "把最近删除内容的 md5 当键缓存 10 分钟。\n删除后旧请求再到达，我接受这个代价。"
ASK_RESULT = ('The user answered: "' + QUESTION + '"="' + FREE_INPUT + '". Read the answers carefully.')
CORRECTION = 'M1 这里"不实现保存、删除、防重放"写错了！！'


def _incident_session(tmp_path):
    """真实形状的一次事故：助手写渲染脚本 → 执行 → 汇报 → 用户纠偏 → 提问 → 用户自由输入 → 验收。

    行号固定（测试里逐行断言）：L3 skill 注入，L4 用户首句，L5 助手文本，L6 Write，
    L7 结果，L8 Bash，L9 结果，L10 汇报，L11 纠偏，L12 回应，L13 提问，L14 回答，L15 done，L16 夸赞。
    """
    p = make_session(tmp_path, WD, SID, invoke_skill="module-design")
    add_user_typed(p, "进行模块设计", line_uuid="u1")
    add_assistant(p, [{"type": "text", "text": "我正在按统一模板生成正式交付物"}])
    add_assistant(p, [{"type": "tool_use", "id": "w1", "name": "Write",
                       "input": {"file_path": "/tmp/render.py", "content": SCRIPT}}])
    add_user_tool_result(p, "w1", "File created successfully at: /tmp/render.py")
    add_assistant(p, [{"type": "tool_use", "id": "b1", "name": "Bash",
                       "input": {"command": "python3 -I /tmp/render.py"}}])
    add_user_tool_result(p, "b1", "rendered 2 module documents and output/README.md")
    add_assistant(p, [{"type": "text", "text": "## 模块设计已完成\n正式交付物在 .pev/r1/module/output/README.md"}])
    add_user_typed(p, CORRECTION, line_uuid="u2")
    add_assistant(p, [{"type": "text", "text": "你说得对，是我扩写过宽"}])
    add_assistant(p, [{"type": "tool_use", "id": "q1", "name": "AskUserQuestion", "input": {"questions": [
        {"question": QUESTION, "header": "h", "options": [{"label": o} for o in OPTIONS]}]}}])
    add_user_tool_result(p, "q1", ASK_RESULT)
    add_user_typed(p, "done", ts="2026-11-28T12:00:00.000Z", line_uuid="u3")
    add_user_typed(p, "很好，这样比较好", ts="2026-11-28T13:00:00.000Z", line_uuid="u4")
    art = tmp_path / "art"
    base = art / "proj-a" / ".pev" / "r1" / "module" / "output"
    (base / "M1").mkdir(parents=True)
    (base / "M1" / "m.md").write_text(
        "# M1\n| 表头 |\n| --- |\n| M1-C2 全面禁令行：不实现保存、删除、防重放 |\n", encoding="utf-8")
    (base / "README.md").write_text("# 交付说明\n", encoding="utf-8")
    return p, art


def _rules(text="# Module Design\n\n旧规则"):
    return [{"path": "/skills/module-design/SKILL.md", "text": text,
             "source": "会话注入", "locator": f"{SID}#L3", "historical": True}]


def _packet(p, art, **kw):
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p, artifacts_root=art, project="proj-a", **kw)
    return events, pkt


def _group(pkt):
    return {"proposal_hashes": [pkt["hash"]], "session_ids": [SID]}


def _catalog(p, art, rules=None, **kw):
    events, pkt = _packet(p, art)
    rules = _rules() if rules is None else rules
    return pkt, build_evidence_catalog(_group(pkt), [pkt], events, rules, art, **kw)


def test_catalog_links_verdict_action_output_step_and_rule(tmp_path):
    # 根因链五环（裁决→错误产出→生成动作→skill 步骤→规则）每一环都要有能指回原位的证据
    p, art = _incident_session(tmp_path)
    events, pkt = _packet(p, art)
    pkt["anchors"] = [{"file": DOC, "line": 4, "note": "全面禁令"}]
    catalog = build_evidence_catalog(_group(pkt), [pkt], events, _rules(), art)
    assert {"user_verdict", "error_output", "generation_action", "skill_step", "skill_rule"} <= {
        item["kind"] for item in catalog}
    assert len({item["id"] for item in catalog}) == len(catalog)
    assert all({"id", "kind", "source", "locator", "text"} <= set(item) for item in catalog)
    assert all(item["text"] for item in catalog)          # 没有空正文的证据


def test_evidence_ids_stable_and_survive_merge(tmp_path):
    # 并案前后同一条证据编号不变，模型引用的编号才能跨步骤核对；编号不能取自遍历序号
    p, art = _incident_session(tmp_path)
    events, pkt = _packet(p, art)
    first = build_packet_evidence(pkt, events, _rules(), art)
    again = build_packet_evidence(pkt, events, _rules(), art)
    assert [x["id"] for x in first] == [x["id"] for x in again]
    merged = build_evidence_catalog(_group(pkt), [pkt], events, _rules(), art)
    assert {x["id"] for x in first} <= {x["id"] for x in merged}
    assert all(x["id"].startswith("E-") for x in merged)


def test_behavior_events_pair_tool_calls_with_results_by_id(tmp_path):
    # 工具调用和它的结果分在两行归档里，只能靠 tool_use_id 对上；正文不截断
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "开始", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "w1", "name": "Write",
                       "input": {"file_path": "/tmp/render.py", "content": SCRIPT}}])
    add_assistant(p, [{"type": "tool_use", "id": "e1", "name": "Edit",
                       "input": {"file_path": "/x/state.json", "old_string": "a", "new_string": "b"}}])
    add_assistant(p, [{"type": "tool_use", "id": "me1", "name": "MultiEdit",
                       "input": {"file_path": "/x/M2.md", "edits": [{"old_string": "c", "new_string": "d"}]}}])
    add_assistant(p, [{"type": "tool_use", "id": "b1", "name": "Bash",
                       "input": {"command": "python3 -I /tmp/render.py"}}])
    add_user_tool_result(p, "b1", "先返回的结果")
    add_user_tool_result(p, "w1", "File created successfully")
    add_user_tool_result(p, "e1", "has been updated")
    add_user_tool_result(p, "me1", "has been updated")
    add_user_typed(p, "不需要过度防御！！", line_uuid="u2")
    events = collect_behavior_events(p, [3, 12], 12)
    uses = {e["tool_use_id"]: e for e in events if e["kind"] == "tool_use"}
    results = {e["tool_use_id"]: e for e in events if e["kind"] == "tool_result"}
    assert {k: v["tool"] for k, v in uses.items()} == {"w1": "Write", "e1": "Edit", "me1": "MultiEdit", "b1": "Bash"}
    # 结果行与调用行错位（b1 的结果排在最前）也按 id 对应，不按出现顺序
    assert {k: v["line_no"] for k, v in results.items()} == {"b1": 8, "w1": 9, "e1": 10, "me1": 11}
    assert {k: v["line_no"] for k, v in uses.items()} == {"w1": 4, "e1": 5, "me1": 6, "b1": 7}
    assert uses["w1"]["input"]["content"] == SCRIPT
    assert uses["me1"]["input"]["edits"] == [{"old_string": "c", "new_string": "d"}]
    assert all(e["session_id"] == SID and e["ts"] for e in events)


def test_generation_action_keeps_proven_and_claimed_paths_apart(tmp_path):
    # 工具记录证明写了哪个文件，和命令/汇报里“声称”生成了什么，是两件事，不能混成一个事实
    p, art = _incident_session(tmp_path)
    events, pkt = _packet(p, art)
    items = build_packet_evidence(pkt, events, [], art)
    actions = {i["tool"]: i for i in items if i["kind"] == "generation_action"}
    assert set(actions) == {"Write", "Bash"}
    assert actions["Write"]["proven_paths"] == ["/tmp/render.py"]
    assert actions["Write"]["claimed_paths"] == []
    assert actions["Write"]["locator"] == f"{SID}#L6"
    assert actions["Write"]["result"] == {"line_no": 7, "text": "File created successfully at: /tmp/render.py",
                                          "is_error": False}
    assert actions["Bash"]["proven_paths"] == []            # 执行一条命令不证明写了哪个文件
    assert actions["Bash"]["claimed_paths"] == ["/tmp/render.py", "output/README.md"]
    assert actions["Bash"]["result"]["line_no"] == 9


def test_failed_write_proves_nothing(tmp_path):
    # 工具报错的写入没有发生：不能记成“已写入”
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "开始", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "w9", "name": "Write",
                       "input": {"file_path": "/x/never.md", "content": "x"}}])
    _append(p, {"type": "user", "timestamp": "2026-11-28T11:06:00.000Z", "uuid": "r-w9",
                "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "w9", "is_error": True,
                     "content": "Error: No such file or directory"}]}})
    add_user_typed(p, "为什么写不进去？？", line_uuid="u2")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    (action,) = [i for i in build_packet_evidence(pkt, events, [], None)
                 if i["kind"] == "generation_action"]
    assert action["proven_paths"] == []
    assert action["result"]["is_error"] is True


def test_ask_answer_keeps_all_options_and_free_input(tmp_path):
    # 用户拒绝全部选项自己写答案：问题、全部选项、自由输入原文都要原样留档（d4 实例）
    p, art = _incident_session(tmp_path)
    _, catalog = _catalog(p, art)
    (ask,) = [i for i in catalog if i["kind"] == "user_verdict" and i["locator"] == f"{SID}#L14"]
    assert [q["options"] for q in ask["questions"]] == [OPTIONS]
    assert ask["answers"] == {QUESTION: FREE_INPUT}
    assert ask["free_input"] == {QUESTION: True}
    assert ask["raw_result"] == ASK_RESULT
    for option in OPTIONS:
        assert option in ask["text"]
    assert FREE_INPUT in ask["text"]
    (corr,) = [i for i in catalog if i["kind"] == "user_verdict" and i["locator"] == f"{SID}#L11"]
    assert corr["text"] == CORRECTION


def test_error_output_read_from_snapshot_with_verifiable_location(tmp_path):
    # 错误产出正文来自快照原文件并带行号上下文；越界行号、快照里没有的文件不产证据
    p, art = _incident_session(tmp_path)
    events, pkt = _packet(p, art)
    pkt["anchors"] = [{"file": DOC, "line": 4, "note": "全面禁令"},
                      {"file": DOC, "line": 99, "note": "越界行号"},
                      {"file": "M9/fake.md", "line": 1, "note": "快照里没有"}]
    items = build_packet_evidence(pkt, events, [], art)
    located = [i for i in items if i["kind"] == "error_output"]
    assert len(located) == 1                     # 模型锚点与用户引文命中同一行，合并成一条
    err = located[0]
    assert err["locator"] == f"proj-a/{DOC}:4"
    assert err["line"] == 4 and err["note"] == "全面禁令"
    assert err["text"].splitlines()[-1] == "→    4| | M1-C2 全面禁令行：不实现保存、删除、防重放 |"
    assert err["source"] == "产物快照"


def test_selected_doc_without_located_line_is_offered_whole(tmp_path):
    # 按产物编号选中了文档，但没人指出错在哪一行：整份原样给出并标明“未定位到行”，不让模型凭空补行号
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "M1 这个设计很蠢！！", line_uuid="u1")
    base = tmp_path / "art" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1"
    base.mkdir(parents=True)
    (base / "m.md").write_text("# M1\n| 表头 |\n| --- |\n| 全面禁令行 |\n")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p, artifacts_root=tmp_path / "art", project="proj-a")
    (err,) = [i for i in build_packet_evidence(pkt, events, [], tmp_path / "art")
              if i["kind"] == "error_output"]
    assert err["locator"] == "proj-a/.pev/r1/module/output/M1/m.md" and err.get("line") is None
    assert err["basis"] == "选中文档，尚未定位到行"
    assert err["text"] == "1|# M1\n2|| 表头 |\n3|| --- |\n4|| 全面禁令行 |"


def test_command_behavior_without_markdown_is_still_error_evidence(tmp_path):
    # 用户质疑的是一条命令，没有任何产物文档：这条命令的行为本身就是“错误行为”证据
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "清理一下", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "rm -rf data"}}])
    add_user_tool_result(p, "b1", "removed 3 files")
    add_user_typed(p, "你为什么执行这个删除？？", line_uuid="u2")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    items = build_packet_evidence(pkt, events, [], None)
    (err,) = [i for i in items if i["kind"] == "error_output"]
    assert err["locator"] == f"{SID}#L4" and err["tool"] == "Bash"
    assert "rm -rf data" in err["text"] and "removed 3 files" in err["text"]
    assert err["basis"] == "质疑之前的生成动作（没有产物文档可定位）"


def test_no_declared_artifact_root_uses_only_behavior_evidence(tmp_path):
    # 说明书没写产物根目录、对象卡也没填：不去猜产物位置，只用日志里的行为证据并记下缺失
    from collector.rules import declared_artifact_root
    p, art = _incident_session(tmp_path)
    root = declared_artifact_root(None, _rules("# Module Design\n\n上游通常在 .pev/<轮次>/arch/output/"))
    assert root is None
    events, pkt = _packet(p, art, artifact_root=root)
    assert pkt["file_contents"] == []
    ev = pkt["evidence"]
    assert ev["status"] == "关联不确定"
    assert "产物根目录未声明" in ev["select_reason"]
    items = build_packet_evidence(pkt, events, [], art)
    kinds = [i["kind"] for i in items]
    assert "generation_action" in kinds and "skill_step" in kinds
    assert all(i["source"] != "产物快照" for i in items)     # 快照里明明有文档也不拿来当证据


def test_short_path_matching_two_projects_is_not_evidence(tmp_path):
    # 两个项目档里都有 M1/m.md：只给短路径就分不清是哪一份，不能随手挑一份当证据
    base = _two_project_docs(tmp_path)
    only = base / "proj-b" / ".pev" / "r1" / "module" / "output" / "M7" / "only.md"
    only.parent.mkdir()
    only.write_text("独有文档\n")
    assert resolve_snapshot_anchor(base, "M1/m.md") is None
    assert resolve_snapshot_anchor(base, ".pev/r1/module/output/M1/m.md") is None
    # 知道事发项目时取事发项目的；全库只有一份的路径照常解析
    assert resolve_snapshot_anchor(base, "M1/m.md", project="proj-a") == base / "proj-a" / ".pev/r1/module/output/M1/m.md"
    assert resolve_snapshot_anchor(base, "M1/m.md", project="proj-b") == base / "proj-b" / ".pev/r1/module/output/M1/m.md"
    assert resolve_snapshot_anchor(base, "M7/only.md") == only


def _two_project_docs(tmp_path):
    base = tmp_path / "art"
    for project in ("proj-a", "proj-b"):
        doc = base / project / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
        doc.parent.mkdir(parents=True)
        doc.write_text(f"{project} 正文\n", encoding="utf-8")
    return base


def test_ambiguous_anchor_produces_no_error_output(tmp_path):
    # 短路径在两个项目档都命中、又不知道事发项目：分不清是哪一份，宁可不产证据
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "开始", line_uuid="u1")
    add_assistant(p, [{"type": "text", "text": "已完成"}])
    add_user_typed(p, "这个设计太复杂了？？", line_uuid="u2")
    base = _two_project_docs(tmp_path)
    events = parse_session_file(p)
    anchor = [{"file": "M1/m.md", "line": 1, "note": "短路径"}]

    stranger = collect_packets(events, p, artifacts_root=base, project="proj-c")[0]
    stranger["anchors"] = anchor
    assert [i for i in build_packet_evidence(stranger, events, [], base)
            if i["kind"] == "error_output"] == []
    # 知道事发项目，就取事发项目那一份
    own = collect_packets(events, p, artifacts_root=base, project="proj-a")[0]
    own["anchors"] = anchor
    (err,) = [i for i in build_packet_evidence(own, events, [], base) if i["kind"] == "error_output"]
    assert err["locator"] == "proj-a/.pev/r1/module/output/M1/m.md:1"


def test_anchor_absolute_path_never_escapes_snapshot(tmp_path):
    # 模型照抄会话里的绝对路径：含 /.pev/ 的落回快照；其余绝对路径和 .. 一律不读快照外文件
    outside = tmp_path / "live-repo" / "secret.md"
    outside.parent.mkdir()
    outside.write_text("线上文件内容（绝不允许出现在证据里）", encoding="utf-8")
    (tmp_path / "secret.md").write_text("上一级文件\n")
    base = tmp_path / "art"
    doc = base / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("正文\n")
    inside_abs = str(tmp_path / "live-repo" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md")
    assert resolve_snapshot_anchor(base, inside_abs) == doc
    assert resolve_snapshot_anchor(base, str(outside)) is None
    assert resolve_snapshot_anchor(base, "../../secret.md") is None
    assert resolve_snapshot_anchor(base, "/tmp/live-repo/outside.md") is None


def test_anchor_glob_chars_are_literal(tmp_path):
    # 含 ** / [ ] 的路径按字面处理：不崩、不通配误配
    base = tmp_path / "art"
    doc = base / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("正文\n")
    assert resolve_snapshot_anchor(base, ".pev/**/M1/m.md") is None
    assert resolve_snapshot_anchor(base, "M1/[m].md") is None


def test_anchor_cross_project_resolved_and_out_of_range_blocked(tmp_path):
    # 事发项目 proj-b 没有快照，锚点文件在 proj-a 档：允许跨档后缀命中；行号越界不产证据
    base = tmp_path / "art"
    doc = base / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 表头 |\n| --- |\n| 全面禁令行 |\n", encoding="utf-8")
    hit = resolve_snapshot_anchor(base, "M1/m.md", project="proj-b")
    assert hit == doc
    assert read_snapshot_lines(base, "M1/m.md", 99, project="proj-b") is None
    assert read_snapshot_lines(base, "M1/m.md", 0, project="proj-b") is None
    got = read_snapshot_lines(base, "M1/m.md", 4, project="proj-b")
    assert got["line"] == 4 and got["path"] == "proj-a/.pev/r1/module/output/M1/m.md"
    assert got["text"] == "     2| | 表头 |\n     3| | --- |\n→    4| | 全面禁令行 |"
    assert read_snapshot_lines(base, "M9/none.md", 1, project="proj-b") is None


def test_acceptance_and_praise_after_correction_recorded(tmp_path):
    # 纠偏之后的验收与夸赞分开记（验收通过 ≠ 夸赞）；纠偏之前的验收与本案无关，不收
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "开始", line_uuid="u1")
    add_assistant(p, [{"type": "text", "text": "第一版完成"}])
    add_user_typed(p, "done", ts="2026-11-28T11:10:00.000Z", line_uuid="a1")
    add_assistant(p, [{"type": "text", "text": "继续改进"}], ts="2026-11-28T11:11:00.000Z")
    add_user_typed(p, "为什么这么复杂？？", ts="2026-11-28T11:12:00.000Z", line_uuid="u2")
    add_user_typed(p, "很好", ts="2026-11-28T11:20:00.000Z", line_uuid="a2")
    add_user_typed(p, "继续", ts="2026-11-28T11:30:00.000Z", line_uuid="a3")
    add_user_typed(p, "很好，这样比较好", ts="2026-11-28T11:40:00.000Z", line_uuid="a4")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    items = build_packet_evidence(pkt, events, [], None)
    by_kind = {}
    for item in items:
        by_kind.setdefault(item["kind"], []).append((item["locator"], item["text"]))
    assert by_kind["acceptance"] == [(f"{SID}#L9", "继续")]
    assert by_kind["positive_feedback"] == [(f"{SID}#L8", "很好"), (f"{SID}#L10", "很好，这样比较好")]


def test_skill_step_and_rule_point_back_to_their_lines(tmp_path):
    # skill 步骤 = 助手自述 + skill 调用；规则证据保留来源与定位，并带注入时刻
    p, art = _incident_session(tmp_path)
    _, catalog = _catalog(p, art)
    steps = [i for i in catalog if i["kind"] == "skill_step"]
    assert [i["locator"] for i in steps] == [f"{SID}#L3", f"{SID}#L5", f"{SID}#L10"]
    assert "module-design" in steps[0]["text"] and "测试参数" in steps[0]["text"]
    assert steps[1]["text"] == "我正在按统一模板生成正式交付物"
    # 助手汇报里明确给出的产出路径只算“声称”，不算工具证明
    assert steps[2]["claimed_paths"] == [".pev/r1/module/output/README.md"]
    (rule,) = [i for i in catalog if i["kind"] == "skill_rule"]
    assert rule["locator"] == f"{SID}#L3" and rule["historical"] is True
    assert rule["ts"] == "2026-11-28T10:55:00.735Z" and rule["text"].endswith("旧规则")


# ---------------------------------------------------------------------------
# 整体评审（2026-12-04）复现出来的问题
# ---------------------------------------------------------------------------

def test_all_anchors_and_quote_hits_of_one_document_are_kept(tmp_path):
    # 同一份文档里的多条锚点、引文命中都要留下。此前按“文件”去重，每个纠偏包每份文档只留第一条：
    # 真实数据里 27 个纠偏包共丢了 29 条定位行（例如 M3/module-design.md 的 :39、:65 被 :56 挡掉）
    p, art = _incident_session(tmp_path)
    events, pkt = _packet(p, art)
    pkt["anchors"] = [{"file": DOC, "line": 1, "note": "标题"}, {"file": DOC, "line": 3, "note": "表头分隔"}]
    items = build_packet_evidence(pkt, events, [], art)
    located = [i for i in items if i["kind"] == "error_output" and i.get("line") is not None]
    assert [(i["line"], i["note"]) for i in located] == [
        (1, "标题"), (3, "表头分隔"), (4, "不实现保存、删除、防重放")]     # 第 4 行来自用户引文命中
    assert len({i["id"] for i in located}) == 3
    # 这份文档已经有定位行，就不再整份重复给出
    assert not [i for i in items if i["kind"] == "error_output" and i.get("line") is None]


def test_evidence_never_reads_outside_the_snapshot(tmp_path):
    # 绝对路径、快照里指向外部的软链，都不能把快照外的文件当证据读出来
    from collector.evidence import _doc_file
    base = tmp_path / "art"
    outside = tmp_path / "live-repo" / "secret.md"
    outside.parent.mkdir()
    outside.write_text("快照外内容", encoding="utf-8")
    doc = base / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("快照内内容", encoding="utf-8")
    (base / "proj-a" / ".pev" / "r1" / "link.md").symlink_to(outside)
    assert _doc_file(base, str(outside), "proj-a") is None
    assert _doc_file(base, "../../live-repo/secret.md", "proj-a") is None
    assert resolve_snapshot_anchor(base, ".pev/r1/link.md") is None
    assert resolve_snapshot_anchor(base, str(outside)) is None
    assert resolve_snapshot_anchor(base, ".pev/r1/module/output/M1/m.md") == doc
    assert _doc_file(base, ".pev/r1/module/output/M1/m.md", "proj-a") == doc


def test_rule_item_keeps_its_own_session_when_another_session_has_an_invoke_on_that_line(tmp_path):
    # 多会话并案时规则文档来自事发会话。当前包所在的会话恰好在同一行也有 skill 调用时，
    # 不能把它的会话编号和时间挂到这条规则上
    p, art = _incident_session(tmp_path)                 # 会话 SID 的注入在第 3 行
    events = parse_session_file(p)
    other = {"kind": "skill.invoke", "session_id": "sess-other", "dedupe_key": "x",
             "ts": "2026-12-01T00:00:00Z",
             "payload": {"skill": "module-design", "line_no": 3, "text": "另一个会话同一行的注入"}}
    rules = [{"path": "/skills/module-design/SKILL.md", "text": "事发会话的规则", "source": "会话注入",
              "locator": f"{SID}#L3", "historical": True}]
    pkt = {"hash": "h", "session_id": "sess-other", "line_no": 9, "text": "纠偏",
           "behavior_events": [], "evidence": {}}
    (rule,) = [i for i in build_packet_evidence(pkt, events + [other], rules, None)
               if i["kind"] == "skill_rule"]
    assert rule["session_id"] == SID and rule["ts"] == "2026-11-28T10:55:00.735Z"


def test_parallel_tool_calls_and_text_blocks_on_one_line_get_distinct_ids(tmp_path):
    # 一行归档里并行发了两个 Write、还有两段文本：不能因为行号相同就互相顶掉（编号由定位算出）
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "开始", line_uuid="u1")
    add_assistant(p, [{"type": "text", "text": "先写脚本"}, {"type": "text", "text": "再写配置"},
                      {"type": "tool_use", "id": "w1", "name": "Write",
                       "input": {"file_path": "/tmp/a.py", "content": "a"}},
                      {"type": "tool_use", "id": "w2", "name": "Write",
                       "input": {"file_path": "/tmp/b.py", "content": "b"}}])
    add_user_tool_result(p, "w1", "ok a")
    add_user_tool_result(p, "w2", "ok b")
    add_user_typed(p, "为什么写两个文件？？", line_uuid="u2")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    items = build_packet_evidence(pkt, events, [], None)
    actions = [i for i in items if i["kind"] == "generation_action"]
    assert [(i["locator"], i["result"]["text"]) for i in actions] == [
        (f"{SID}#L4", "ok a"), (f"{SID}#L4a1", "ok b")]
    assert [(i["text"], i["locator"]) for i in items if i["kind"] == "skill_step"] == [
        ("先写脚本", f"{SID}#L4"), ("再写配置", f"{SID}#L4t1")]
    # 没有产物文档时，每个动作各有一条“行为候选”，定位与各自的动作相同
    assert [i["locator"] for i in items if i["kind"] == "error_output"] == [f"{SID}#L4", f"{SID}#L4a1"]
    assert len({i["id"] for i in items}) == len(items)


def test_ask_answers_before_the_correction_enter_the_catalog(tmp_path):
    # 用户在流程中途先通过选项问答拍过板、skill 的产出后来违背了它：这份早期问答必须进证据目录，
    # 调查才能判断它有没有被后来的裁决取代。它单独存放，缺陷分析的提示词不变
    from collector.discover import render_prompt
    p = make_session(tmp_path, WD, SID)
    add_user_typed(p, "进行设计", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "q0", "name": "AskUserQuestion", "input": {"questions": [
        {"question": "设计深度？", "header": "h", "options": [{"label": "详细"}, {"label": "概要"}]}]}}])
    add_user_tool_result(p, "q0", 'The user answered: "设计深度？"="概要"')
    add_assistant(p, [{"type": "text", "text": "已按概要完成设计"}])
    add_user_typed(p, "为什么写成了详细设计？？", line_uuid="u2")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    assert [a["payload"]["answers"] for a in pkt["earlier_asks"]] == [{"设计深度？": "概要"}]
    without = {k: v for k, v in pkt.items() if k != "earlier_asks"}
    assert pkt["asks"] == [] and render_prompt(pkt) == render_prompt(without)     # 分析提示词一字不差
    verdicts = [i for i in build_packet_evidence(pkt, events, [], None) if i["kind"] == "user_verdict"]
    assert [i["signal"] for i in verdicts] == ["ask_answer", "correction"]     # 早期问答排在纠偏前面
    assert verdicts[0]["questions"][0]["options"] == ["详细", "概要"]
    assert verdicts[0]["locator"] == f"{SID}#L5"


def test_rule_read_after_the_fact_is_carried_with_its_warning(tmp_path):
    # 会话没运行过 skill 时事后读到的规则：原样进目录，但带着“不是事发版本”的标记和说明
    p, art = _incident_session(tmp_path)
    events = parse_session_file(p)
    _, pkt = _packet(p, art)
    rules = [{"path": "x/SKILL.md", "text": "事后提交里的规则", "source": "git abc123",
              "locator": "abc123:x/SKILL.md", "historical": False, "note": "会话没有运行对象卡 skill"}]
    (rule,) = [i for i in build_packet_evidence(pkt, events, rules, art) if i["kind"] == "skill_rule"]
    assert rule["historical"] is False and rule["note"] == "会话没有运行对象卡 skill"
    assert rule["text"] == "事后提交里的规则"
