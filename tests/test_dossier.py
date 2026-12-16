"""问题案卷：单篇报告、机器状态与问题总目录出自同一份调查结果（FR-D5，CON-4）。"""
import json
import re

from collector.discover import collect_packets
from collector.dossier import build_case, p2_eligible_cases, write_case_index, write_severe_notices
from collector.evidence import build_evidence_catalog, build_packet_evidence
from collector.extract import parse_session_file
from collector.investigate import group_same_problem, investigate_group, validate_investigation
from collector.llm import AnalysisCache, UsageTracker
from conftest import add_user_typed, make_session
from test_investigate import FP_GIT, FakeInvestigator, FakeMerger, _catalog, _located

S, B, E = "sess-aaaa", "sess-bbbb", "sess-eeee"
SECTIONS = ["# ", "## 问题是什么", "## 调查起因", "## 调查经过", "## 根因定位", "## 调整方向",
            "## 证据", "## 补证清单"]          # SPEC CON-4 规定的八个章节，依次出现
SELECTION = [{
    "hash": "h1", "session_id": "sess-aaaa", "line_no": 60, "status": "确定性",
    "candidates": [".pev/r1/module/output/M3/module-design.md"],
    "selected": [".pev/r1/module/output/M3/module-design.md"], "unselected": [],
    "select_rejected": [".pev/M9/fake.md"], "read_failed": [], "select_reason": None,
    "quote_hits": [], "behavior_note": "第 612 行起的 3 个回合（超长，省略前 2400 字符，保留末尾）",
}]


def _case_catalog():
    """证据目录里有两个经确认并案的会话（事发会话 + 审计会话）。"""
    return _catalog() + [
        {"id": "E-vb", "kind": "user_verdict", "source": "归档会话", "locator": f"{B}#L8",
         "text": "审计会话的质疑原话", "session_id": B, "line_no": 8, "ts": "2026-12-01T01:32:24Z"}]


def _investigation(catalog, response=None):
    resp = response or _located(timeline_evidence_ids=["E-later", "E-out", "E-act", "E-vb"])
    result = validate_investigation(resp, catalog, FP_GIT)
    result["severity"] = "severe"
    result["session_ids"] = [S, B]
    return result


def _partial_response():
    return _located(root_cause={"step_evidence_id": "E-ghost"})


def _build(tmp_path, investigation=None, case_id="case-001", project="proj-a", catalog=None,
           target_skill=None):
    catalog = _case_catalog() if catalog is None else catalog
    inv = investigation or _investigation(catalog)
    root = inv["root_cause"]
    from collector.production_report import _fact_items, _numbered, _normalize_answer, _version
    from collector.step2 import CURRENT_VERSION, questions_for
    verdict = next(e for e in catalog if e["kind"] == "user_verdict" and
                   e["id"] in inv["final_verdict_evidence_ids"]) if inv["final_verdict_evidence_ids"] else None
    if verdict and verdict.get("id") == "E-later":
        evidence = [_numbered(e, i) for i, e in enumerate(catalog, 1)]
        selected = next(e for e in evidence if e["id"] == verdict["id"])
        questions = questions_for(CURRENT_VERSION)
        claim = {"判断": verdict["text"], "引用": [selected["可选引用"]], "性质": "事实", "execution_stage": "无关"}
        answer = dict(answers={q: [claim] for q in questions},
                      timeline=[dict(evidence_id=verdict["id"], actor="用户", action="确认方案")],
                      verdicts=[dict(evidence_id=verdict["id"], quote=verdict["text"], state="有效",
                                     superseded_by=None, change="方案", requirement=verdict["text"])],
                      decision_sources=[verdict["id"]],
                      entry_answers=[dict(question=verdict["text"], claims=[[next(iter(questions)), 0]])])
        _normalize_answer(answer, evidence)
        items, issues = _fact_items(dict(task=dict(evidence=evidence, subjects=[dict(entry=verdict["text"])]),
                                         answer=answer), catalog)
        assert not issues
        inv.update(entry=dict(project=project, session_id=S, line_no=60, text=verdict["text"]),
                   timeline=[dict(answer["timeline"][0], timestamp=verdict["ts"], locator=verdict["locator"])],
                   verdicts=[dict(answer["verdicts"][0], locator=verdict["locator"])],
                   final_decision_ids=[answer["verdicts"][0]["decision_id"]], decision_sources=[verdict],
                   step2=dict(answer=answer, evidence=evidence,
                              accepted=[dict(i, supported=True, reason="逐项核对原话") for i in items]),
                   cause_review={"decisions": [dict(path=["root_cause", "explanation"],
                       supported=True, statement=root["explanation"], reason="因果关系与原文一致",
                       references={k: v for k, v in root.items() if "evidence_id" in k})]})
        inv["step2"]["version"] = inv["cause_review"]["fact_version"] = _version([answer, evidence])
        inv["cause_review"]["decisions"].extend(
            dict(path=[k], statement=inv[k], supported=True, reason="依据相符")
            for k in ("title", "problem", "cause_category") if inv.get(k))
    out = build_case(case_id, project, inv, catalog, FP_GIT, SELECTION, tmp_path / "cases",
                     target_skill=target_skill)
    return out, json.loads((out / "case.json").read_text(encoding="utf-8")), \
        (out / "report.md").read_text(encoding="utf-8")


def _ids(text):
    return set(re.findall(r"E-[A-Za-z0-9]+", text))


def test_partial_case_has_two_files_lists_gaps_and_separates_requirements(tmp_path):
    out, case, report = _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    assert sorted(p.name for p in out.iterdir()) == ["case.json", "report.md"]
    assert case["final_verdict_evidence_ids"] == ["E-later"]
    assert case["root_cause"]["status"] == "partial"
    assert "## 补证清单" in report
    assert "用户明确要求" in report and "模型推断" in report
    assert "skill 执行步骤" in report.split("## 补证清单")[1]       # 缺哪一环写哪一环


def test_located_report_has_no_missing_evidence_section(tmp_path):
    out, case, report = _build(tmp_path)
    assert case["root_cause"]["status"] == "located"
    assert "补证清单" not in report
    assert case["root_cause"]["missing_evidence"] == []


def test_report_sections_in_prescribed_order(tmp_path):
    # SPEC CON-4：标题与状态、问题是什么、调查起因、调查经过、根因定位、调整方向、证据、补证清单
    _, _, report = _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    positions = [report.index(x) for x in SECTIONS]
    assert positions == sorted(positions)
    assert report.startswith("# MD5 缓存机制被硬塞给 M3")
    assert "**部分定位**" in report and "严重（愤怒档）" in report
    assert "tier 2" in report and "4c0b27ccfc04" in report


def test_adjustment_direction_quotes_final_verdict_verbatim(tmp_path):
    # 用户明确要求 = 最终有效裁决原文；被取代的早期决定标明已被取代，不当成当前要求
    _, _, report = _build(tmp_path)
    req = report[report.index("### 用户明确要求"):report.index("### 模型推断")]
    assert "把最近删除内容的 md5 当键缓存 10 分钟" in req
    assert "只报错，记入日志，但不作为新保存" not in req
    # 被取代的早期决定留在“调查经过”里并标明已被取代
    assert "只报错，记入日志，但不作为新保存" in report
    assert "已被后来的裁决 `E-later` 取代" in report
    infer = report[report.index("### 模型推断"):report.index("## 证据")]
    assert "渲染前对照上一轮的排除声明" in infer


def test_case_json_carries_con4_fields_and_selection_record(tmp_path):
    _, case, _ = _build(tmp_path)
    assert case["case_id"] == "case-001" and case["project"] == "proj-a" and case["title"]
    assert case["skill_version"]["tier"] == 2 and case["skill_version"]["value"] == "4c0b27ccfc04"
    assert case["skill_version"]["rule_sources"] == [
        {"source": "会话注入", "locator": f"{S}#L3", "path": None, "historical": True}]
    assert all({"id", "kind", "source", "locator"} <= set(e) for e in case["evidence"])
    assert {"user_verdict", "error_output", "generation_action", "skill_step", "skill_rule"} <= {
        e["kind"] for e in case["evidence"]}
    rc = case["root_cause"]
    assert {"status", "step_evidence_id", "rule_evidence_ids", "explanation", "missing_evidence",
            "output_evidence_ids", "action_evidence_ids"} <= set(rc)
    assert rc["step_evidence_id"] == "E-step" and rc["rule_evidence_ids"] == ["E-rule"]
    sel, = case["selection"]
    assert {"candidates", "selected", "unselected", "select_rejected", "read_failed"} <= set(sel)
    assert sel["select_rejected"] == [".pev/M9/fake.md"]
    assert "超长，省略前 2400 字符" in sel["behavior_note"]
    assert case["severity"] == "severe" and case["cause_category"] == "not_followed"
    assert "input" not in case["evidence"][1]            # 工具入参全文留在归档里，不重复落盘


def test_three_files_agree_on_title_status_and_evidence_ids(tmp_path):
    # 报告、case.json、总目录三处的标题、状态、证据编号一致
    out, case, report = _build(tmp_path)
    index_path = write_case_index([case], tmp_path / "cases")
    index = index_path.read_text(encoding="utf-8")
    assert report.splitlines()[0] == f"# {case['title']}"
    assert case["title"] in index and "已定位" in index
    assert _ids(index) == set(case["final_verdict_evidence_ids"])
    assert _ids(index) <= _ids(report) == {e["id"] for e in case["evidence"]}
    assert case["root_cause"]["status"] == "located" and "已定位" in report


def test_index_groups_by_project_and_status_with_openable_links(tmp_path):
    cases = []
    for case_id, project, resp, title in (
            ("c1", "proj-a", None, "已定位的案子"),
            ("c2", "proj-b", _partial_response(), "部分定位的案子"),
            ("c3", "proj-a", "unresolved", "未定位的案子"),
            ("c0", "proj-a", _partial_response(), "另一件待补证的案子")):
        if resp == "unresolved":
            catalog = [x for x in _case_catalog() if x["kind"] in ("user_verdict", "error_output")]
            inv = _investigation(catalog, _located(title=title))
        else:
            catalog = _case_catalog()
            inv = _investigation(catalog, _located(title=title) if resp is None
                                 else _located(title=title, **{"root_cause": resp["root_cause"]}))
        inv["severity"] = "normal"
        cases.append(_build(tmp_path, investigation=inv, case_id=case_id, project=project)[1])
    index_path = write_case_index(cases, tmp_path / "cases")
    text = index_path.read_text(encoding="utf-8")
    at = 0                                   # 逐个往后找：后面的标记必须出现在前面的标记之后
    for marker in ["## proj-a", "### 已定位", "已定位的案子", "### 部分定位", "另一件待补证的案子",
                   "### 未定位", "未定位的案子", "## proj-b", "### 部分定位", "部分定位的案子"]:
        at = text.index(marker, at) + len(marker)
    assert "共 4 案：已定位 1、部分定位 2、未定位 1" in text
    links = re.findall(r"\]\(([^)]+report\.md)\)", text)
    assert len(links) == 4
    assert all((index_path.parent / link).is_file() for link in links)


def test_p2_entry_returns_only_located_with_verifiable_chain(tmp_path):
    # P2 素材包只收 located：状态字段被手改成 located、但必需证据引用对不上的，也不放行
    cases = []
    for case_id, resp in (("c-located", None), ("c-partial", _partial_response())):
        catalog = _case_catalog()
        inv = _investigation(catalog, _located() if resp is None else resp)
        cases.append(_build(tmp_path, investigation=inv, case_id=case_id)[1])
    thin = [x for x in _case_catalog() if x["kind"] in ("user_verdict", "error_output")]
    cases.append(_build(tmp_path, investigation=_investigation(thin, _located()), case_id="c-unresolved")[1])
    root = tmp_path / "cases"
    write_case_index(cases, root)
    assert [c["case_id"] for c in p2_eligible_cases(root)] == ["c-located"]

    path = root / "proj-a" / "c-located" / "case.json"
    original = path.read_text(encoding="utf-8")
    for field, value in (("step_evidence_id", "E-ghost"), ("rule_evidence_ids", []),
                         ("action_evidence_ids", [])):
        tampered = json.loads(original)
        tampered["root_cause"][field] = value                   # 证据链被删掉一环，状态字段还写着 located
        path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        assert p2_eligible_cases(root) == []
    tampered = json.loads(original)
    del tampered["final_verdict_evidence_ids"]
    path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    assert p2_eligible_cases(root) == []

    path.write_text(original, encoding="utf-8")                 # 补齐证据并复核后才恢复
    assert [c["case_id"] for c in p2_eligible_cases(root)] == ["c-located"]

    # 规则证据不是事发版本的（手工把 historical 改成 false、状态仍写着 located）：不放行
    tampered = json.loads(original)
    for e in tampered["evidence"]:
        if e["kind"] == "skill_rule":
            e["historical"] = False
    path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    assert p2_eligible_cases(root) == []
    path.write_text(original, encoding="utf-8")

    # 上一次运行留下的旧案卷目录（已经不在总目录里）：case.json 还写着 located 也不放行
    stale = json.loads(original)
    stale["case_id"] = "c-stale"
    stale_dir = root / "proj-a" / "c-stale"
    stale_dir.mkdir()
    (stale_dir / "case.json").write_text(json.dumps(stale, ensure_ascii=False), encoding="utf-8")
    assert [c["case_id"] for c in p2_eligible_cases(root)] == ["c-located"]


def test_merged_session_recorded_with_its_merge_evidence_and_unrelated_session_left_out(tmp_path):
    # 三个会话都质疑同一份文档的同一行：审计会话凭这处错误产出并入，无关会话不并——报告和案卷里都没有它
    from pathlib import Path
    wd = Path("/Users/tester/project/proj-a")
    art = tmp_path / "art"
    doc = art / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 全面禁令行 |\n")
    texts = {S: "M1 这里写错了！！", B: "M1 这一行还是不对！！", E: "M1 这个设计很蠢！！"}
    packets, events = [], []
    for sid, text in texts.items():
        p = make_session(tmp_path, wd, sid)
        add_user_typed(p, text, line_uuid=f"u-{sid}")
        evs = parse_session_file(p)
        events += evs
        packets += collect_packets(evs, p, artifacts_root=art, project="proj-a")
        packets[-1]["anchors"] = [{"file": ".pev/r1/module/output/M1/m.md", "line": 1, "note": "全面禁令行"}]
    evidence = {pkt["hash"]: build_packet_evidence(pkt, events, [], art) for pkt in packets}
    by_hash = {pkt["hash"]: pkt for pkt in packets}
    sid_of = {pkt["hash"]: pkt["session_id"] for pkt in packets}
    verdict = {h: next(i["id"] for i in items if i["kind"] == "user_verdict") for h, items in evidence.items()}
    (h_seed, h_audit, h_other) = (next(h for h, s in sid_of.items() if s == sid) for sid in (S, B, E))
    shared = next(i["id"] for i in evidence[h_seed]                 # 定位到行的同一处错误产出
                  if i["kind"] == "error_output" and i.get("line") == 1)
    graph = {"sessions": {}, "edges": [{"a": x, "b": y, "signal": 3, "keys": [".pev/r1/module"]}
                                       for x, y in ((S, B), (S, E))]}
    merger = FakeMerger({tuple(sorted((verdict[h_seed], verdict[h_audit]))):
                         {"same_problem": True, "evidence_ids": [shared], "reason": "同一处错误产出"}})
    cache, usage, stats = AnalysisCache(tmp_path / "c"), UsageTracker(tmp_path / "u"), {}
    groups = group_same_problem(
        [{"hash": h, "session_id": by_hash[h]["session_id"], "established": True,
          "severity": "high", "line_no": by_hash[h]["line_no"]} for h in (h_seed, h_audit, h_other)],
        packets, graph, evidence, merger, cache, usage, 5_000_000, stats)
    assert [g["proposal_hashes"] for g in groups] == [[h_seed, h_audit], [h_other]]   # 无关会话自己一案
    group = groups[0]
    catalog = build_evidence_catalog(group, packets, events, [], art)
    answer = _located(final_verdict_evidence_ids=[verdict[h_seed]],
                      timeline_evidence_ids=[verdict[h_seed], verdict[h_audit]],
                      root_cause={"status": "partial", "output_evidence_ids": [shared],
                                  "action_evidence_ids": [], "step_evidence_id": None,
                                  "rule_evidence_ids": []})
    investigation = investigate_group(group, catalog, FP_GIT, FakeInvestigator(answer),
                                      AnalysisCache(tmp_path / "i"), usage, 5_000_000, {})
    out, case, report = _build(tmp_path, investigation=investigation, case_id="case-m", catalog=catalog)

    assert case["sessions"] == [S, B]
    assert [(e["a"], e["b"]) for e in case["edges"]] == [(h_seed, h_audit)]   # 审计会话入案有对应的并案证据
    assert case["merge_evidence_ids"] == [shared]
    assert texts[B] in report and B in report                     # 经证据确认并入的审计会话在报告里
    assert texts[E] not in report and E not in report             # 只触碰同批文档的无关会话不出现
    assert all(not i["locator"].startswith(E) for i in case["evidence"])
    assert [i for i in case["timeline_evidence_ids"] if i == verdict[h_other]] == []


def test_severe_notice_uses_case_time_and_is_not_duplicated(tmp_path):
    # 通知里写的是案卷时间，不是“现在”；重复写出整份重写，不追加重复行
    _, severe, _ = _build(tmp_path)
    _, calm, _ = _build(tmp_path, case_id="case-002", project="proj-b",
                        investigation=dict(_investigation(_case_catalog()), severity="normal"))
    path = write_severe_notices([severe, calm], tmp_path / "data")
    first = path.read_text(encoding="utf-8")
    assert path == tmp_path / "data" / "notices" / "severe.md"
    again = write_severe_notices([severe, calm], tmp_path / "data").read_text(encoding="utf-8")
    assert again == first and first.count("case-001") == 1
    assert "2026-11-29T09:50:00Z" in first and "case-002" not in first
    # 案卷不再严重时，旧通知不能留着
    calm_too = dict(severe, severity="normal")
    assert "case-001" not in write_severe_notices([calm_too, calm], tmp_path / "data").read_text(encoding="utf-8")


def test_rebuild_is_byte_identical_and_changed_material_rewrites(tmp_path):
    # 材料不变重跑：两个文件字节不变；调查结果变了（补上了证据）：目录已存在也要重写
    out, _, partial = _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    out2, _, _ = _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    assert {p.name: p.read_bytes() for p in out2.iterdir()} == before
    assert "补证清单" in partial
    out3, case, report = _build(tmp_path)
    assert out3 == out and "补证清单" not in report and case["root_cause"]["status"] == "located"


def test_root_cause_section_lists_each_link_with_its_evidence(tmp_path):
    # 根因定位要逐环给出证据编号：裁决、错误产出、生成动作、执行步骤、规则，一环都不能显示成“缺”
    _, _, report = _build(tmp_path)
    rc = report[report.index("## 根因定位"):report.index("## 调整方向")]
    assert "最终有效用户裁决：`E-later`" in rc
    assert "错误产出或行为：`E-out`" in rc and "生成动作：`E-act`" in rc
    assert "skill 执行步骤：`E-step`" in rc and "当时版本的规则（或缺失约束的检查范围）：`E-rule`" in rc
    assert "（缺）" not in rc
    # 调查起因里被取代的早期决定要标明，不能读起来像仍然有效的要求
    origin = report[report.index("## 调查起因"):report.index("## 调查经过")]
    assert "已被后来的裁决 `E-later` 取代" in origin


def test_report_shows_cited_evidence_in_full_and_the_rest_compactly(tmp_path):
    # 根因链引用到的证据给全文；没引用的只列编号和出处——一次回合里几十个工具调用不能把报告撑到没法读。
    # 全文仍在 case.json 里。
    noise = [{"id": f"E-noise{n}", "kind": "generation_action", "source": "归档会话",
              "locator": f"{S}#L{900 + n}", "text": "Bash " + "z" * 3_000,
              "session_id": S, "line_no": 900 + n} for n in range(30)]
    catalog = _case_catalog() + noise
    out, case, report = _build(tmp_path, catalog=catalog)
    cited = report[report.index("## 证据"):report.index("### 选材记录")]
    assert "把最近删除内容的 md5 当键缓存 10 分钟" in cited          # 被引用的裁决：全文
    assert "z" * 3_000 not in cited
    assert cited.count("E-noise") == 30 and len(cited) < 14_000
    stored = {e["id"]: e["text"] for e in case["evidence"]}
    assert stored["E-noise0"] == "Bash " + "z" * 3_000


def test_report_keeps_action_text_when_an_assistant_text_shares_the_line(tmp_path):
    # 同一行归档里既有助手文本（skill 步骤，文本块在前）又有工具调用（生成动作）：两者正文并不相同。
    # 报告里的生成动作要给出实际执行的命令，不能写成“正文与某条文本相同”
    text_first = [_case_catalog()[0], {
        "id": "E-text30", "kind": "skill_step", "source": "归档会话", "locator": f"{S}#L30",
        "text": "我正在生成正式交付物", "session_id": S, "line_no": 30,
        "ts": "2026-11-29T09:29:00Z"}] + _case_catalog()[1:]
    inv = validate_investigation(_located(timeline_evidence_ids=["E-later", "E-text30"]),
                                 text_first, FP_GIT)
    inv["severity"], inv["session_ids"] = "normal", [S]
    _, _, report = _build(tmp_path, investigation=inv, catalog=text_first)
    cited = report[report.index("## 证据"):report.index("### 选材记录")]
    assert "我正在生成正式交付物" in cited                 # 同一行的助手文本也在报告里
    assert "Bash python3 -I /tmp/render.py" in cited
    assert "正文与 `E-text30` 相同" not in cited


def test_located_missing_constraint_case_is_p2_eligible_and_shows_the_step_note(tmp_path):
    # 认定“缺少约束”的已定位案卷：步骤记录在报告里看得到，补证清单为空，P2 入口放行——
    # 四处口径一致（此前调查结果允许它 located，P2 入口却因为它带补证条目而拒收）
    catalog = _case_catalog()
    inv = _investigation(catalog, _located(
        cause_category="missing_constraint",
        root_cause={"explanation": "", "missing_evidence": ["步骤 E-step 本应覆盖该约束"]}))
    out, case, report = _build(tmp_path, investigation=inv, catalog=catalog)
    assert case["root_cause"]["status"] == "located" and case["root_cause"]["missing_evidence"] == []
    assert "步骤 E-step 本应覆盖该约束" in report and "补证清单" not in report
    write_case_index([case], tmp_path / "cases")
    assert [c["case_id"] for c in p2_eligible_cases(tmp_path / "cases")] == ["case-001"]


def test_case_involving_another_skill_keeps_scope_visible_and_reaches_p2(tmp_path):
    # 其他技能参与调查时，报告保留技能名，收件仍按相同证据条件判断。
    catalog = _case_catalog() + [
        {"id": "E-inv-other", "kind": "skill_step", "source": "归档会话", "locator": f"{B}#L3",
         "text": "调用 skill：product-manager", "session_id": B, "line_no": 3,
         "ts": "2026-12-01T01:00:00Z", "signal": "skill.invoke", "skill": "product-manager"}]
    out, case, report = _build(tmp_path, catalog=catalog, target_skill="test-skill")
    assert case["target_skill"] == "test-skill" and case["skills"] == ["product-manager"]
    index_path = write_case_index([case], tmp_path / "cases")
    assert "涉及其他 skill：product-manager" in index_path.read_text(encoding="utf-8")
    assert "可进入 P2 的 1 案" in index_path.read_text(encoding="utf-8")
    assert [c["case_id"] for c in p2_eligible_cases(tmp_path / "cases")] == ["case-001"]
    assert "product-manager" in report and "不进入 P2" not in report
    # 只调用了对象卡 skill 的案卷照常放行
    _, own, _ = _build(tmp_path, case_id="case-own", catalog=_case_catalog(), target_skill="test-skill")
    assert own["skills"] == []                       # 这个目录里没有记录 skill 调用
    write_case_index([own], tmp_path / "cases")
    assert [c["case_id"] for c in p2_eligible_cases(tmp_path / "cases")] == ["case-own"]


def test_located_case_reaches_p2_across_skill_boundary(tmp_path):
    # 已有完整根因链时，多涉及一个 skill 不能让案卷从 P2 消失。
    catalog = _case_catalog() + [
        {"id": "E-peer", "kind": "skill_step", "source": "归档会话",
         "locator": f"{B}#L3", "text": "调用 skill：peer", "session_id": B,
         "line_no": 3, "ts": "2026-12-01T01:00:00Z", "signal": "skill.invoke",
         "skill": "peer"}]
    _, case, _ = _build(tmp_path, catalog=catalog, target_skill="test-skill")
    assert case["root_cause"]["status"] == "located"
    write_case_index([case], tmp_path / "cases")
    assert [item["case_id"] for item in p2_eligible_cases(tmp_path / "cases")] == [case["case_id"]]
    catalog.append(dict(catalog[-1], id="E-own", skill="test-skill", locator=f"{B}#L4"))
    _, case, _ = _build(tmp_path, catalog=catalog, target_skill="test-skill")
    write_case_index([case], tmp_path / "cases")
    assert set(p2_eligible_cases(tmp_path / "cases")[0]["skills"]) == {"test-skill", "peer"}


def test_legacy_case_with_complete_chain_requires_review_before_p2(tmp_path):
    out, case, _ = _build(tmp_path)
    del case["cause_review"]
    (out / "case.json").write_text(json.dumps(case))
    write_case_index([case], tmp_path / "cases")
    assert p2_eligible_cases(tmp_path / "cases") == []


def test_current_rule_pair_needs_its_own_independent_review_to_reach_p2(tmp_path):
    catalog = _case_catalog()
    rule = next(e for e in catalog if e["id"] == "E-rule")
    rule.update(historical=False, source="现行规则", path="rules.md", text="审批超时则自动发布")
    incident = next(e for e in catalog if e["id"] == "E-step")
    incident["text"] = "审批超时，自动发布了草案"
    pair = dict(condition="超时触发发布", incident=dict(id="E-step", line=1, quote="自动发布了草案"),
                current=dict(id="E-rule", line=1, quote="审批超时则自动发布"))
    inv = _investigation(catalog, _located(root_cause={"rule_correspondence": pair}))
    folder, case, _ = _build(tmp_path, investigation=inv, catalog=catalog)
    assert case["root_cause"]["historical_note"] == "事发版本未核实"
    root = tmp_path / "cases"
    write_case_index([case], root)
    assert not p2_eligible_cases(root)
    case["cause_review"]["decisions"].append(dict(path=["root_cause", "rule_correspondence"],
                                                 supported=True, statement=pair, reason="同一致错条件"))
    # 复审决定和因果解释须在同一次发布中出现，不能手改已发布记录。
    inv["cause_review"] = case["cause_review"]
    build_case(case["case_id"], case["project"], inv, catalog, FP_GIT, SELECTION, root)
    write_case_index([case], root)
    assert [c["case_id"] for c in p2_eligible_cases(root)] == [case["case_id"]]
    case["cause_review"]["decisions"][-1]["supported"] = False
    (folder / "case.json").write_text(json.dumps(case))
    assert not p2_eligible_cases(root)


def test_published_version_survives_interruption_and_detects_poisoned_index(tmp_path):
    # 新报告和案卷已经写完但未切换总目录，用户仍能完整读取上一版。收件不能混读。
    from collector.dossier import indexed_cases, published_report
    root = tmp_path / "cases"
    _, original, report = _build(tmp_path)
    index = write_case_index([original], root)
    path = tmp_path / published_report(original)
    _, changed, _ = _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    assert indexed_cases(root) == [original] and path.read_text() == report
    assert not p2_eligible_cases(root)
    write_case_index([changed], root)
    assert indexed_cases(root) == [changed] and path.read_text() == report
    assert (tmp_path / published_report(changed)).is_file()
    write_case_index([_build(tmp_path)[1]], root)
    assert p2_eligible_cases(root)
    index.write_text(index.read_text().replace("已定位", "未定位"))
    assert not p2_eligible_cases(root)


def test_receipt_requires_complete_reviews_and_every_rule(tmp_path):
    from copy import deepcopy
    from collector.dossier import _chain_intact
    _, original, _ = _build(tmp_path)
    assert _chain_intact(original)
    for mutate in (lambda c: c.pop("delivery"),
                   lambda c: c["step2"].update(accepted=[{"path": ["完整性"]}]),
                   lambda c: c["step2"]["accepted"][0].update(supported=False),
                   lambda c: c["step2"]["accepted"].pop(),
                   lambda c: c["step2"]["evidence"][0].update(text="新版本"),
                   lambda c: c["cause_review"].update(fact_version="另一版"),
                   lambda c: c["cause_review"]["decisions"].pop(),
                   lambda c: c.update(verdicts=[]),
                   lambda c: c.update(final_decision_ids=[]),
                   lambda c: c.update(decision_sources=[{"id": "不存在"}])):
        case = deepcopy(original)
        mutate(case)
        assert not _chain_intact(case)
    # 历史规则不能为另一条未核实的现行规则作担保。因果审核引用清单也同步纳入该规则。
    case = deepcopy(original)
    case["evidence"].append(dict(case["evidence"][0], id="current", historical=False))
    case["root_cause"]["rule_evidence_ids"].append("current")
    case["cause_review"]["decisions"][0]["references"]["rule_evidence_ids"].append("current")
    assert not _chain_intact(case)


def test_duplicate_and_stale_return_cannot_be_resolved_by_hits(tmp_path):
    import pytest
    from collector.dossier import pending_returns, return_case_to_p1, resolved_return_keys
    folder, case, _ = _build(tmp_path)
    root = tmp_path / "cases"
    write_case_index([case], root)
    one = dict(scope="session", session_id=S, terms=["原话"], purpose="争议前")
    two = dict(one, terms=["新意见"], purpose="争议后")
    args = (root, case["project"], case["case_id"], "授权", "是否同意？")
    with pytest.raises(ValueError):
        return_case_to_p1(*args, [one, dict(one, purpose="重复一侧")])
    key = return_case_to_p1(*args, [one, two])
    assert not p2_eligible_cases(root)
    assert "退回问题尚未复核" in (root / "index.md").read_text()
    task = pending_returns(folder)[key]
    receipts = [dict(request=q, evidence_ids=["E-earlier"], hit_count=1, status="complete") for q in (one, two)]
    audit = dict(accepted=[dict(path=["resolved_returns", key], supported=True, references=receipts,
                                statement=dict(question=args[-1], resolved=True))])
    task["receipts"] = receipts
    assert not resolved_return_keys({key: task}, audit, case["evidence"])
    receipts[1]["evidence_ids"] = ["E-later"]
    assert resolved_return_keys({key: task}, audit, case["evidence"]) == [key]
    _build(tmp_path, investigation=_investigation(_case_catalog(), _partial_response()))
    stale = pending_returns(folder)[key]
    assert not stale["version_matches"]
    assert not resolved_return_keys({key: dict(stale, receipts=receipts)}, audit, case["evidence"])


def test_new_causal_premise_survives_reopen_and_is_required_for_receipt(tmp_path):
    from collector.dossier import _chain_intact
    from collector.production_report import audit_cause
    catalog = _case_catalog()
    inv = _investigation(catalog)
    _build(tmp_path, investigation=inv, catalog=catalog)
    inv["new_facts"] = [dict(判断="归档记录了规则原文", 性质="事实", execution_stage="无关",
                             引用=[inv["step2"]["evidence"][0]["可选引用"]])]

    def approve(role, prompt):
        request = json.loads(prompt)
        return dict(request_id=request["request_id"], decisions=[
            dict(path=item["path"], reason="归档原文支持", supported=True) for item in request["items"]])

    inv["cause_review"] = audit_cause(inv, inv["step2"], catalog, approve)
    folder = build_case("case-001", "proj-a", inv, catalog, FP_GIT, SELECTION, tmp_path / "cases")
    reopened = json.loads((folder / "case.json").read_text())
    assert "归档记录了规则原文" in (folder / "report.md").read_text()
    assert _chain_intact(reopened)
    del reopened["new_facts_review"]
    assert not _chain_intact(reopened)


def test_collection_bound_case_cannot_outlive_or_switch_its_evidence(tmp_path):
    from hashlib import sha256
    from collector.dossier import published_report
    folder = tmp_path / "collections" / ("1" * 32)
    session = folder / "archive" / "proj-a" / (S + ".jsonl")
    session.parent.mkdir(parents=True)
    text = next(row["text"] for row in _case_catalog() if row["id"] == "E-later")
    session.write_text("{}\n" * 59 + json.dumps(dict(type="user", origin=dict(kind="human"),
                                                   message=dict(role="user", content=text))))
    manifest = dict(collection=folder.name, skill="test", workdirs=["/authorized/proj-a"],
                    files={session.relative_to(folder).as_posix(): sha256(session.read_bytes()).hexdigest()})
    (folder / "manifest.json").write_text(json.dumps(manifest))
    catalog = _case_catalog()
    investigation = _investigation(catalog)
    _build(tmp_path, investigation=investigation, catalog=catalog)
    investigation.update(workdir=manifest["workdirs"][0], collection_id=folder.name,
                         entries=[investigation["entry"]])
    root = tmp_path / "cases"
    out = build_case("bound", "proj-a", investigation, catalog, FP_GIT, SELECTION, root)
    case = json.loads((out / "case.json").read_text())
    write_case_index([case], root)
    assert p2_eligible_cases(root) == [case]
    session.write_text("替换内容")
    assert not p2_eligible_cases(root)
    assert (tmp_path / published_report(case)).is_file()
