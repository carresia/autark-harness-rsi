from collector.dossier import build_case

def _events():
    return [
        {"kind": "session.start", "session_id": "s1", "dedupe_key": "session", "ts": "2026-11-28T10:00:00+00:00", "payload": {}},
        {"kind": "user.typed", "session_id": "s1", "dedupe_key": "u1", "ts": "2026-11-28T10:01:00+00:00", "payload": {"text": "进行模块设计", "line_no": 8}},
        {"kind": "user.correction", "session_id": "s1", "dedupe_key": "u2", "ts": "2026-11-29T09:00:00+00:00",
         "payload": {"text": "不需要过度防御！！", "line_no": 696, "severity": "high"}},
    ]

def _graph():
    return {"sessions": {
                "s1": {"project": "proj-a", "first_ts": "2026-11-28T10:00:00+00:00", "pev_keys": []},
                "s2": {"project": "proj-a", "first_ts": "2026-12-01T10:00:00+00:00", "pev_keys": []}},
            "edges": [{"a": "s1", "b": "s2", "signal": 3, "keys": [".pev/r1/module"]}]}

def _proposal(quotes):
    return {"hash": "h1", "session_id": "s1", "severity": "high",
            "response": {"acknowledged": True, "is_defect": True, "severity": "high",
                          "summary": "全面禁令扩写",
                          "anchors": [{"file": ".pev/r1/module/output/M1/m.md", "line": 3, "note": "禁令"}],
                          "verdict_quotes": quotes}}

def _art(tmp_path):
    doc = tmp_path / "art" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 表头 |\n| --- |\n| M1-C2 全面禁令行：不实现保存、删除、防重放 |\n", encoding="utf-8")
    return tmp_path / "art"            # 评审 I-1/I-2：传快照总根，解析跨档、不出根

def test_build_case_five_files_and_quote_kept(tmp_path):
    out = build_case(_proposal(["不需要过度防御！！"]), "case-001", "proj-a", _events(),
                     {"sessions": ["s1", "s2"], "edges": _graph()["edges"]}, _graph(),
                     _art(tmp_path), {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    assert sorted(x.name for x in out.iterdir()) == [
        "behavior.md", "discovery.md", "intent.md", "scenario.md", "verdict.md"]
    v = (out / "verdict.md").read_text(encoding="utf-8")
    assert "不需要过度防御！！" in v and "已丢弃 0 条" not in v
    b = (out / "behavior.md").read_text(encoding="utf-8")
    assert "不实现保存、删除、防重放" in b and "→" in b and "tier 3" in b
    assert "2 天" in (out / "discovery.md").read_text(encoding="utf-8")   # 11-29 → 12-01

def test_fabricated_quote_dropped(tmp_path):
    out = build_case(_proposal(["模型编造的引文"]), "case-002", "proj-a", _events(),
                     {"sessions": ["s1"], "edges": []}, _graph(), _art(tmp_path),
                     {"tier": 3, "value": "0" * 32, "note": "n"}, tmp_path / "cases")
    v = (out / "verdict.md").read_text(encoding="utf-8")
    assert "模型编造的引文" not in v and "已丢弃 1 条模型引文" in v

def test_anchor_out_of_range_noted(tmp_path):
    prop = _proposal(["不需要过度防御！！"])
    prop["response"]["anchors"] = [{"file": ".pev/r1/module/output/M1/m.md", "line": 99, "note": "x"}]
    out = build_case(prop, "case-003", "proj-a", _events(), {"sessions": ["s1"], "edges": []},
                     _graph(), _art(tmp_path), {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    assert "锚点越界" in (out / "behavior.md").read_text(encoding="utf-8")

def test_severe_notice_written_under_data(tmp_path):
    prop = _proposal(["不需要过度防御！！"])
    prop["severity"] = "severe"
    prop["response"]["severity"] = "severe"
    out_root = tmp_path / "data" / "cases"                     # 模拟 .data/cases
    build_case(prop, "case-sev", "proj-a", _events(), {"sessions": ["s1"], "edges": []},
               _graph(), _art(tmp_path), {"tier": 3, "value": "0" * 32, "note": "n"}, out_root)
    notice = tmp_path / "data" / "notices" / "severe.md"       # 必须落 .data/notices
    assert notice.is_file() and "case-sev" in notice.read_text(encoding="utf-8")

def test_anchor_short_path_resolved(tmp_path):
    # LLM 给短路径 M1/m.md（不带 .pev 前缀）→ 后缀匹配快照真文件
    prop = _proposal(["不需要过度防御！！"])
    prop["response"]["anchors"] = [{"file": "M1/m.md", "line": 3, "note": "禁令"}]
    out = build_case(prop, "case-sp", "proj-a", _events(), {"sessions": ["s1"], "edges": []},
                     _graph(), _art(tmp_path), {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    assert "不实现保存、删除、防重放" in (out / "behavior.md").read_text(encoding="utf-8")


def test_anchor_absolute_path_never_escapes_snapshot(tmp_path):
    # LLM 照抄会话里的绝对路径：含 /.pev/ 的要落回快照；不含的必须"文件缺失"，绝不读外部真文件
    outside = tmp_path / "live-repo" / "secret.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("线上文件内容（绝不允许出现在卷宗）", encoding="utf-8")
    base = _art(tmp_path)
    prop = _proposal(["不需要过度防御！！"])
    prop["response"]["anchors"] = [
        {"file": str(tmp_path / "live-repo" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"),
         "line": 3, "note": "含 .pev 的绝对路径→剥前缀回快照"},
        {"file": str(outside), "line": 1, "note": "不含 .pev 的绝对路径→缺失"}]
    out = build_case(prop, "case-abs", "proj-a", _events(), {"sessions": ["s1"], "edges": []},
                     _graph(), base, {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    b = (out / "behavior.md").read_text(encoding="utf-8")
    assert "不实现保存、删除、防重放" in b          # 绝对路径剥 .pev 后命中快照
    assert "线上文件内容" not in b                  # 绝不读快照外
    assert "文件缺失" in b
    assert "### proj-a/.pev/r1/module/output/M1/m.md:3" in b   # 解析成功的标题=快照相对路径(含档名)

def test_anchor_cross_project_resolved(tmp_path):
    # 种子档 proj-b 无快照，锚点文件在 proj-a 档 → 跨档后缀命中（评审 I-2）
    base = _art(tmp_path)
    prop = _proposal(["不需要过度防御！！"])
    prop["response"]["anchors"] = [{"file": "M1/m.md", "line": 3, "note": "短路径"}]
    out = build_case(prop, "case-xp", "proj-b", _events(), {"sessions": ["s1"], "edges": []},
                     _graph(), base, {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    assert "不实现保存、删除、防重放" in (out / "behavior.md").read_text(encoding="utf-8")

def test_anchor_glob_chars_no_crash_no_wrong_match(tmp_path):
    # LLM 给含 **/* 的路径：不崩、不通配误配（评审 I-5）
    prop = _proposal(["不需要过度防御！！"])
    prop["response"]["anchors"] = [{"file": ".pev/**/M1/m.md", "line": 3, "note": "x"}]
    out = build_case(prop, "case-glob", "proj-a", _events(), {"sessions": ["s1"], "edges": []},
                     _graph(), _art(tmp_path), {"tier": 3, "value": "0" * 32, "note": "n"},
                     tmp_path / "cases")
    assert "文件缺失" in (out / "behavior.md").read_text(encoding="utf-8")

def test_intent_first_typed_is_min_line_no(tmp_path):
    # 评审 I-3：首条指令按行号取最小，不受 uuid 排序影响
    evs = _events() + [
        {"kind": "user.typed", "session_id": "s1", "dedupe_key": "aaa-uuid-排序靠前",
         "ts": "2026-11-28T10:09:00+00:00", "payload": {"text": "这是后发的消息", "line_no": 900}},
        {"kind": "user.typed", "session_id": "s1", "dedupe_key": "zzz-uuid",
         "ts": "2026-11-28T10:00:30+00:00", "payload": {"text": "真正的首条指令", "line_no": 3}}]
    out = build_case(_proposal(["不需要过度防御！！"]), "case-intent", "proj-a", evs,
                     {"sessions": ["s1"], "edges": []}, _graph(), _art(tmp_path),
                     {"tier": 3, "value": "0" * 32, "note": "n"}, tmp_path / "cases")
    i = (out / "intent.md").read_text(encoding="utf-8")
    assert "真正的首条指令" in i and "这是后发的消息" not in i

def test_lag_negative_filtered(tmp_path):
    # 评审 M-2：早于纠偏的会话不输出"-N 天"谎报行
    g = _graph()
    g["sessions"]["s2"]["first_ts"] = "2026-11-28T10:00:00+00:00"   # 早于纠偏(11-29)
    out = build_case(_proposal(["不需要过度防御！！"]), "case-lag", "proj-a", _events(),
                     {"sessions": ["s1", "s2"], "edges": g["edges"]}, g, _art(tmp_path),
                     {"tier": 3, "value": "0" * 32, "note": "n"}, tmp_path / "cases")
    d = (out / "discovery.md").read_text(encoding="utf-8")
    assert "晚于纠编" not in d and "晚于纠偏 -" not in d and "晚于纠偏" not in d
