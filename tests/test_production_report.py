"""生产事实协议的验收反例。只读历史材料，不访问模型服务。"""
import json
from pathlib import Path

import pytest

from collector.production_report import (
    _fact_items, _normalize_answer, _numbered, audit_cause, audit_facts,
)


def claim(text):
    return dict(判断=text, 性质="事实", execution_stage="无关", 引用=[dict(证据编号="E1", 原会话消息行=None, 起始行=1, 结束行=1)])


def draft():
    source = _numbered(dict(id="e", locator="s#L2", text="甲\n乙"), 1)
    return dict(task=dict(subjects=[dict(entry="如何执行")], evidence=[source]), found=[],
                followup=dict(requests=[], results=[], added_evidence_ids=[]),
                answer=dict(answers={"执行": [claim("甲"), claim("乙")]}, timeline=[], verdicts=[],
                            decision_sources=[], entry_answers=[dict(question="如何执行", claims=[["执行", 0]])]))


def review(request, rejected=()):
    return dict(request_id=request["request_id"], decisions=[
        dict(path=r["path"], supported=r["path"] not in rejected, reason="核对引文")
        for r in request["items"]])


@pytest.mark.parametrize("second", ["补齐", "错版", "无进展"])
def test_resubmission_does_not_renumber_or_overwrite_an_accepted_patch(second):
    facts = draft()
    requests = []
    def ask(role, prompt):
        req = json.loads(prompt)
        if role != "facts-revision":
            return review(req, [] if requests else [["answers", "执行", 0], ["answers", "执行", 1]])
        requests.append(req)
        first = dict(repair_id=0, value=claim("修订甲"))
        other = dict(repair_id=1, value=claim("修订乙"))
        if len(requests) == 1:
            return dict(version=req["version"], patches=[other, first, first, dict(repair_id=1, value=claim("冲突"))])
        assert [r["repair_id"] for r in req["repairs"]] == [1]
        assert req["version"] == requests[0]["version"]
        return dict(version="旧版" if second == "错版" else req["version"],
                    patches=[] if second == "无进展" else [other, dict(repair_id=0, value=claim("越权"))])
    result = audit_facts(facts, facts["task"]["evidence"], ask)
    if second == "补齐":
        assert result["answer"]["answers"]["执行"] == [claim("修订甲"), claim("修订乙")]
    else:
        assert "stopped" in result and result["staged"] == [dict(repair_id=0, value=claim("修订甲"))]
        assert facts["answer"]["answers"]["执行"] == [claim("甲"), claim("乙")]


def test_new_counterevidence_invalidates_unmentioned_dependencies():
    facts = draft()
    requests = []
    def ask(role, prompt):
        req = json.loads(prompt)
        requests.append(req)
        result = review(req)
        if len(requests) == 1:
            result.update(searches=[dict(scope="session")], affected_paths=[["answers", "执行", 1]])
        return result
    def search(_):
        return [dict(id="extra", locator="s#L7", text="相反裁决")], [{"status": "complete"}]
    result = audit_facts(facts, facts["task"]["evidence"][:], ask, search)
    first, second = requests
    assert first["items"] == second["items"]
    assert second["task"]["evidence"][-1]["text"] == "相反裁决"
    assert result["version"] == result["accepted"][0]["reviewed_version"]


@pytest.mark.parametrize("error,path,reference,valid", [
    (None, "a.md", "E1", False), (True, "a.md", "E1", False),
    (False, "a.md", "E1#L2", True), (False, "a.md", "E1#L3", False),
    (False, "a", "E1", False),
])
def test_only_exact_successful_write_receipt_supports_change(error, path, reference, valid):
    facts = draft()
    ev = facts["task"]["evidence"]
    ev[0].update(source="归档会话", kind="generation_action", input=dict(file_path="a.md", content="正文"),
                 result=None if error is None else dict(line_no=3, is_error=error), proven_paths=["a.md"],
                 tool_use_id="call", session_id="s", line_no=2)
    row = facts["answer"]["answers"]["执行"][0]
    row["引用"][0]["结束行"] = 2
    row.update(execution_stage="内容变更", execution_evidence=[reference], changed_artifacts=[path])
    assert (not _fact_items(facts, ev)[1]) == valid


def test_rejected_cause_cannot_survive_in_a_title():
    investigation = dict(title="责任归因", problem="归因", cause_category="wrong_rule",
                         root_cause=dict(status="located", explanation="未经证明", missing_evidence=[]))
    result = audit_cause(investigation, {}, [], lambda role, prompt:
                         review(json.loads(prompt), [["root_cause", "explanation"]]))
    assert result["decisions"] and not investigation["title"] and not investigation["cause_category"]
    assert not investigation["root_cause"]["explanation"]


def test_history_preserves_distinct_rulings_and_rejects_out_of_range_citations():
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/p1-live-L0jS7v"
    cache = root / "analysis-cache.jsonl"
    if not cache.exists():
        pytest.skip("本机缺少历史回包")
    raw = [json.loads(line)["response"] for line in cache.read_text().splitlines()[14:17]]
    facts = json.loads(next(root.glob("tracking/*/3f491d28*-report.json")).read_text())
    catalog = facts["task"]["evidence"]
    facts["task"]["evidence"] = [_numbered(e, i) for i, e in enumerate(catalog, 1)]
    facts["answer"] = raw[0]
    rows = [r for r in raw[0]["verdicts"] if r["evidence_id"] == "E42"]
    _normalize_answer(facts["answer"], facts["task"]["evidence"])
    assert {r["state"] for r in rows} == {"有效", "已取代", "未确定"}
    assert len({r["decision_id"] for r in rows}) == len(rows)
    _, issues = _fact_items(facts, catalog)
    assert any("E33" in str(issue) and "缺少所选行" in str(issue) for issue in issues)
    assert all("path" in patch for patch in raw[2]["patches"])


@pytest.mark.parametrize("second", ["为什么执行", "如何执行"])
def test_one_answer_cannot_silently_cover_another_entry(second):
    facts = draft()
    facts["task"]["subjects"].append(dict(entry=second))
    catalog = facts["task"]["evidence"]
    assert _fact_items(facts, catalog)[1][0]["path"] == ["entry_answers"]
    facts["answer"]["entry_answers"].append(dict(question=second, claims=[["执行", 1]]))
    rows, issues = _fact_items(facts, catalog)
    assert not issues
    assert [row["subject_index"] for row in rows if "subject_index" in row] == [0, 1]


def test_replacement_requires_demonstrable_order_across_sessions():
    from collector.production_report import _later_decision
    before = dict(session_id="s", line_no=2, ts="2026-12-14T22:00:00Z")
    assert not _later_decision(before, dict(session_id="other", ts="2026-12-15T05:00:00+08:00"))
    assert not _later_decision(before, dict(session_id="other", line_no=99))
    assert _later_decision(before, dict(session_id="s", line_no=3))


def test_new_search_result_reaches_writer_before_review_and_does_not_loop():
    from collector.production_report import draft_facts
    requests, searches = [], []
    def write(role, prompt):
        req = json.loads(prompt)
        requests.append(req)
        answer = req["answer_template"]
        answer["searches"] = [dict(scope="sessions", terms=["反证"])]
        return answer
    def search(queries):
        searches.append(queries)
        return [dict(id="extra", locator="s#L7", text="相反裁决")], [{"status": "complete"}]
    result = draft_facts([dict(entry="问题")], [dict(id="base", locator="s#L1", text="首条")], write, search)
    assert len(requests) == 2 and len(searches) == 1
    assert requests[1]["evidence"][-1]["text"] == "相反裁决"
    assert requests[1]["search_results"]["results"] == [{"status": "complete"}]
    assert result["followup"]["added_evidence_ids"] == ["extra"]


def test_missing_execution_stage_is_not_implicitly_an_ordinary_fact():
    facts = draft()
    del facts["answer"]["answers"]["执行"][0]["execution_stage"]
    issues = _fact_items(facts, facts["task"]["evidence"])[1]
    assert "执行阶段无效" in issues[0]["error"]


def test_fact_review_sends_source_once_but_keeps_pending_quotes():
    from collector.production_report import review_items
    evidence = {"id": "raw", "证据编号": "E1", "text": "唯一证据原文"}
    task = dict(evidence=[evidence], previous_answer={"old": True})
    items = [dict(path=["answers", "问题", 0], statement="甲", references=[
        dict(evidence_id="E1", lines=[dict(number=1, text=evidence["text"])], quote=evidence["text"]), evidence])]
    def ask(role, prompt):
        assert prompt.count("唯一证据原文") == 1
        body = json.loads(prompt.split("\n")[0])
        assert body["items"] == [{"path": ["answers", "问题", 0], "review_id": 1}]
        assert body["full_answer"]["answers"]["问题"][0]["引用"] == [["E1", None, 1, 1]]
        assert body["task"]["evidence"] == [evidence]
        assert "previous_answer" not in body["task"]
    _, pending = review_items(dict(role="独立事实审核", task=task, full_answer={"answers": {"问题": [claim("甲")]}}), items, ask, "fact-review")
    assert pending[0]["references"][0]["quote"] == "唯一证据原文"


def test_same_search_wording_changes_do_not_restart_drafting_or_review():
    from collector.production_report import draft_facts, review_items
    queries, prompts = [], []
    query = dict(scope="session", session_id="s", purpose="核对", terms=["甲", "乙"])
    again = dict(query, purpose="再次核对", terms=["乙", "甲", "甲"])
    def ask(role, prompt):
        task = json.loads(prompt)
        prompts.append(task)
        answer = task["answer_template"]
        answer["searches"] = [query, again] if len(prompts) == 1 else [again]
        return answer
    def search(requests):
        queries.extend(requests)
        return [dict(id="added", text="乙", locator="s#L3")], [dict(status="partial", request=query)]
    facts = draft_facts([], [dict(id="one", text="甲", locator="s#L1")], ask, search)
    assert len(prompts) == 2 and queries == [query]
    assert facts["followup"]["results"][0]["status"] == "partial"
    def audit(role, prompt):
        req = json.loads(prompt.split("\n")[0])
        return dict(review(req), searches=[again], affected_paths=[["answers", "问题"]])
    accepted, pending = review_items(dict(search_results=facts["followup"]),
        [dict(path=["answers", "问题"])], audit, "fact-review", lambda q: pytest.fail("不应重复读取"))
    assert not accepted and pending


def test_review_does_not_replace_a_different_tool_input_or_collection():
    from collector.production_report import _model_evidence
    tool = dict(id="call", type="tool_use", input={"value": "原文"})
    source = dict(session_id="s", line_no=9, collection_id="a", project="p")
    record = dict(id="r", 证据编号="E1", kind="search_context", locator="s#L9/record",
                  text=json.dumps(dict(message=dict(content=[tool])), ensure_ascii=False), **source)
    hit = dict(id="h", 证据编号="E2", kind="search_hit", block_type="tool_use", tool_use_id="call",
               locator="s#L9/B1/body/L1", block=1, text='→    1| {"value": "原文"}', **source)
    assert _model_evidence([record, hit])[1]["工具输入原文"] == ["E1", 1]
    for changed in [dict(hit, collection_id="b"), dict(hit, text=hit["text"]+"!"), dict(hit, tool_use_id="other")]:
        assert _model_evidence([record, changed])[1]["text"] == changed["text"]


def test_live_review_replay_preserves_each_original_and_affected_path():
    """离线读取旧案，不调用模型。逐字重建每条原文和完整答案，拒绝以漏证换体积。"""
    from collector.production_report import review_items
    import copy
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/rsi-authorized-8ambmwmu/retry"
    baseline = root / "review-replay.log"
    if not baseline.is_file():
        pytest.skip("本机没有硬删除案审核快照")
    for line in baseline.read_text().splitlines():
        filename, old_bytes, count, total = line.split()
        facts = json.loads((root / "tracking/mechunit-memory" / filename).read_text())
        items = facts["audit"]["pending"]
        def ask(role, prompt):
            if "\n" in prompt:
                return
            req = json.loads(prompt)
            assert len(prompt.encode()) < int(old_bytes)
            assert [r["path"] for r in req["items"]] == [r["path"] for r in items]
            task = req["task"]
            records = {r["证据编号"]: r for r in task["evidence"]}
            # 空行不向模型发编号。按来源和物理区间回查案卷中的完整编号映射。
            empty = {(e.get("project"), e["session_id"], e.get("collection_id"), e["line_no"]): e
                     for e in facts["task"]["evidence"] if e["kind"] == "search_context" and e["text"] == "{}"}
            for project, session, version, reason, start, end in task.get("空记录范围", []):
                assert reason == "未知"
                for line in range(start, end + 1):
                    row = empty.pop((project, session, version, line))
                    assert row["证据编号"] not in records
                    records[row["证据编号"]] = row
            assert not empty
            assert len(records) == int(total) and len(items) == int(count)
            for original in facts["task"]["evidence"]:
                row = records[original["证据编号"]]
                if "同一动作" in row:
                    row = dict(records[row["同一动作"]], **row)
                assert row["id"] == original["id"] and row["locator"] == original["locator"]
                if "record" in row:
                    record = row["record"]
                    blocks = record["message"]["content"]
                    for b in blocks if isinstance(blocks, list) else []:
                        if "正文同" in b:
                            b["text"] = records[b.pop("正文同")]["text"]
                        if "输入同" in b:
                            b["input"] = records[b.pop("输入同")]["input"]
                    assert record == json.loads(original["text"])
                    row["text"] = json.dumps(record, ensure_ascii=False)
                if "工具输入原文" in row:
                    num, block = row["工具输入原文"]
                    obj = records[num]["record"]["message"]["content"][block-1]
                    raw = records[obj["输入同"]]["input"] if "输入同" in obj else obj["input"]
                    row["text"] = "→    1| " + json.dumps(raw, ensure_ascii=False, sort_keys=True)
                assert row["text"] == original["text"]
            answer = copy.deepcopy(req["full_answer"])
            for group in answer["answers"].values():
                for claim in group:
                    for i, ref in enumerate(claim["引用"]):
                        if isinstance(ref, list):
                            claim["引用"][i] = dict(zip(("证据编号", "原会话消息行", "起始行", "结束行"), ref))
            assert answer == facts["answer"]
            assert req["search_results"]["results"] == facts["followup"]["results"]
            print(filename[:6], old_bytes, len(prompt.encode()), count, total)
        _, pending = review_items(dict(role="独立事实审核", task=facts["task"], full_answer=facts["answer"],
                search_results=facts["followup"], retained=[],
                requirements="独立核对受影响范围。如遗漏受影响的已通过主张，在所属整问指出其路径并退回。"),
                items, ask, "fact-review", lambda q: False)
        assert pending == items


def test_zero_hits_change_the_scope_of_unmentioned_claims():
    """扩大查档范围可能改变缺口的含义，不能沿用先前未点名的通过项。"""
    facts = draft()
    requests = []
    query = dict(scope="session", session_id="s", start_line=8, purpose="查后续撤回", terms=["撤回"])
    receipt = dict(request=query, status="complete", actual_scope=["s"], hit_count=0, evidence_ids=[])

    def ask(role, prompt):
        req = json.loads(prompt)
        requests.append(req)
        result = review(req)
        if len(requests) == 1:
            result.update(searches=[query], affected_paths=[["answers", "执行", 1]])
        return result

    result = audit_facts(facts, [], ask, lambda queries: ([], [receipt]))
    first, second = requests
    assert first["items"] == second["items"]
    assert second["search_results"]["results"] == [receipt]
    assert result["version"] != audit_facts(draft(), [], lambda role, p: review(json.loads(p)))["version"]


def test_interrupted_review_keeps_precheck_errors_separate_from_pending():
    """审核没有回包时，缺证的主张也需要能从停案记录找回。"""
    facts = draft()
    facts["answer"]["answers"]["执行"][0]["引用"] = []
    result = audit_facts(facts, [], lambda role, prompt: None)
    assert [row["path"] for row in result["precheck_issues"]] == [["answers", "执行", 0]]
    assert ["answers", "执行", 1] in [row["path"] for row in result["pending"]]
    assert result["issues"] == result["precheck_issues"]


def test_shared_answers_cannot_be_assigned_by_order_or_ambiguous_question():
    from collector.production_report import _separate_drafts
    entries = ["写错版本", "漏记日志"]
    first, second = [dict(entry_answers=[dict(question=q)]) for q in entries]
    mixed = dict(entry_answers=first["entry_answers"] + second["entry_answers"])
    replies = dict(drafts=[second, first, mixed, dict(first, answers={"冲突": []})])
    assert _separate_drafts(replies, entries) == {"写错版本": None, "漏记日志": second}
