"""共同事实能复用依据，不能靠数组顺序分配问题或沿用过期审核。"""
import json
from pathlib import Path

import pytest

from collector.production_report import (
    _fact_items, _fact_version, _normalize_answer, approved_context, audit_cause, audit_facts, draft_facts,
)

QUESTIONS = ["能否保存", "能否保存旧请求", "是否写日志"]


def write(ask=None, fetch=None):
    subjects = [dict(entry=q, session_id="s", line=1) for q in QUESTIONS]
    catalog = [dict(id="raw", locator="s#L1", text="不保存", kind="user_statement"),
               dict(id="counter", locator="s#L2", text="后续取舍", kind="user_statement")]
    return draft_facts(subjects, catalog, ask or writer, fetch, common=True), catalog


def writer(role, prompt):
    assert role == "facts"
    answer = json.loads(prompt)["answer_template"]
    answer["verdicts"][0]["quote"] = "不保存"
    answer["entry_answers"].reverse()
    return answer


def accept(req):
    return dict(request_id=req["request_id"], decisions=[
        dict(path=item["path"], supported=True, reason="已核对") for item in req["items"]])


def test_each_focus_uses_one_review_even_when_the_questions_overlap_and_are_reordered():
    requests = []
    def ask(role, prompt):
        req = json.loads(prompt)
        requests.append(req)
        assert req["task"]["evidence"][1]["id"] == "counter"
        return accept(req)
    facts, catalog = write()
    audit = audit_facts(facts, catalog, ask)
    assert len(requests) == 1
    rows = [r for r in audit["accepted"] if "question_id" in r]
    assert [r["subject_index"] for r in rows] == [2, 1, 0]
    assert len(set(r["question_id"] for r in rows)) == 3
    assert audit["version"] != _fact_version(audit["answer"], audit["evidence"], [], QUESTIONS[::-1])
    assert audit["version"] != _fact_version(audit["answer"], audit["evidence"], [{"hits": 0}], QUESTIONS)
    investigation = dict(title="保存", root_cause=dict(explanation="", status="partial", missing_evidence=[]))
    for focus in QUESTIONS:
        scoped = dict(audit, focus=focus)
        view = approved_context(scoped)
        assert view["focus"] == focus
        assert "entry_answers" not in view["answer"] and "answers" not in view["answer"]
        assert view["answer"]["claims"] and view["evidence"][1]["id"] == "counter"
        result = audit_cause(investigation, scoped, catalog, lambda role, p: accept(json.loads(p)))
        assert result["focus"] == focus and result["fact_version"] == audit["version"]
    assert "stopped" in audit_cause(investigation, dict(audit, focus="其他问题"), catalog, None)


@pytest.mark.parametrize("replacement", [None, "保存", QUESTIONS[0]])
def test_missing_ambiguous_or_repeated_answers_never_count_as_full_coverage(replacement):
    facts, catalog = write()
    rows = facts["answer"]["entry_answers"]
    if replacement is None:
        rows.pop(1)
    else:
        rows[1]["question"] = replacement
    assert _fact_items(facts, catalog)[1]


def test_zero_hit_receipt_goes_back_to_writer_but_repeated_search_cannot_be_published():
    prompts = []
    def ask(role, prompt):
        prompts.append(json.loads(prompt))
        answer = writer(role, prompt)
        answer["searches"] = [dict(scope="sessions", purpose=p, terms=["许可"]) for p in QUESTIONS]
        return answer
    def fetch(queries):
        assert len(queries) == 1
        return [], [dict(status="complete", hit_count=0)]
    facts, _ = write(ask, fetch)
    assert prompts[1]["search_results"]["results"][0]["hit_count"] == 0
    assert "stopped" in facts and len(prompts) == 2
    assert [r["purpose"] for r in facts["followup"]["requests"]] == QUESTIONS


def test_changing_one_claim_reopens_the_whole_review_including_sibling_questions():
    facts, catalog = write()
    reviews = []
    def ask(role, prompt):
        req = json.loads(prompt)
        if role == "facts-revision":
            claim = next(iter(req["full_answer"]["answers"].values()))[0]
            return dict(version=req["version"], patches=[dict(repair_id=0, value=dict(claim, 判断="改后"))])
        reviews.append(req["items"])
        result = accept(req)
        if len(reviews) == 1:
            result["decisions"][1]["supported"] = False
        return result
    audit = audit_facts(facts, catalog, ask)
    assert len(reviews) == 2 and reviews[0] == reviews[1]
    assert all(r["reviewed_version"] == audit["version"] for r in audit["accepted"])


def test_h857_original_single_answers_do_not_satisfy_the_new_joint_contract():
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/rsi-authorized-8ambmwmu/retry"
    if not root.exists():
        pytest.skip("本机未保存脱敏档案")
    log, = root.glob("runs/*/requests.jsonl")
    calls = [json.loads(log.read_text().splitlines()[n-1]) for n in (17, 20)]
    tasks = [json.loads(c["request"]["messages"][-1]["content"]) for c in calls]
    assert tasks[0]["evidence"] == tasks[1]["evidence"]
    subjects = [t["subjects"][0] for t in tasks]
    for call in calls:
        answer = json.loads(call["response"]["choices"][0]["message"]["content"])
        catalog = tasks[0]["evidence"].copy()
        _normalize_answer(answer, catalog)
        facts = dict(task=dict(subjects=subjects, common_questions=[s["entry"] for s in subjects],
                               evidence=catalog), answer=answer)
        assert any(r["path"] == ["entry_answers"] for r in _fact_items(facts, catalog)[1])


def test_gap_must_belong_to_an_answer_before_any_sibling_is_released():
    facts, catalog = write()
    rows = next(iter(facts["answer"]["answers"].values()))
    rows.append(dict(rows[0], 性质="具体缺口"))
    assert any("未归属" in issue["error"] for issue in _fact_items(facts, catalog)[1])


def test_writer_and_auditor_share_the_limit_even_for_new_queries_with_zero_hits():
    searches = []
    def fetch(queries):
        searches.extend(queries)
        return [], [dict(status="complete", hit_count=0, request=queries[0])]
    def ask(role, prompt):
        query = dict(scope="sessions", purpose="核对授权", terms=[str(len(searches))])
        if role == "facts":
            return dict(writer(role, prompt), searches=[query] if len(searches) < 3 else [])
        return dict(accept(json.loads(prompt)), searches=[query])
    facts, catalog = write(ask, fetch)
    audit = audit_facts(facts, catalog, ask, fetch)
    assert "达到上限" in audit["stopped"] and len(searches) == 5
    assert facts["followup"]["pending_searches"][0]["terms"] == ["5"]
    assert len(facts["followup"]["results"]) == 5


def test_review_id_keeps_whole_question_distinct_from_child_when_retrying():
    from collector.production_report import review_items
    items = [dict(path=["answers", "甲", 0]), dict(path=["answers", "甲"])]
    seen = []
    def ask(role, prompt):
        q = json.loads(prompt)
        seen.append([r["review_id"] for r in q["items"]])
        rows = [dict(review_id=1, supported=True, reason="子项通过"),
                dict(review_id=2, supported=False, reason="整问漏答")]
        if len(seen) == 1:
            rows[1]["path"] = items[0]["path"]
        return dict(request_id=q["request_id"], decisions=rows)
    result, missing = review_items(dict(role="独立事实审核", task={}), items, ask, "fact-review")
    assert not missing and seen == [[1, 2], [2]]
    assert [(r["path"], r["supported"]) for r in result] == [(items[0]["path"], True), (items[1]["path"], False)]


def test_later_consent_cannot_erase_an_earlier_denial_or_unrelated_duties():
    facts, catalog = write()
    row = facts["answer"]["verdicts"][0]
    for i, item in enumerate(catalog, 1):
        item.update(session_id="s", line_no=i)
        facts["task"]["evidence"][i - 1].update(item)
    row.update(state="已取代", superseded_by="counter")
    calls = []
    def ask(role, prompt):
        req = json.loads(prompt)
        calls.append(role)
        if role == "decision-review":
            assert "full_answer" not in req and "retained" not in req
            assert [s["id"] for s in req["statements"]] == ["raw", "counter"]
            return dict(request_id=req["request_id"], decisions=[
                dict(review_id=1, supported=False, counterexample="未明确改变原要求", reason="后文未表明早先已接受")])
        if role == "facts-revision":
            return dict(version=req["version"], patches=[dict(repair_id=0,
                value=dict(row, state="未确定", superseded_by=None))])
        return accept(req)
    result = audit_facts(facts, catalog, ask)
    assert calls == ["fact-review", "decision-review", "facts-revision", "fact-review"]
    assert result["answer"]["verdicts"][0]["state"] == "未确定"
    assert result["decision_reviews"][0]["decisions"][0]["supported"] is False


def test_real_counterarguments_may_reject_but_cannot_approve_without_separate_evidence():
    from collector.production_report import review_items
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/p1-common-1216-live"
    path = root / "runs/8f3cc65ec2ad4f8394d731c7c73256ef/requests.jsonl"
    if not path.exists():
        pytest.skip("本机未保留本批取代复核回包")
    raw = json.loads(path.read_text().splitlines()[0])
    prompt = raw["request"]["messages"][-1]["content"]
    req = json.loads(prompt)
    context = {k: v for k, v in req.items() if k not in ("items", "issues", "instruction", "request_id")}
    items = [{k: v for k, v in r.items() if k != "review_id"} for r in req["items"]]
    answer = json.loads(raw["response"]["choices"][0]["message"]["content"])
    def ask(role, current):
        assert current.splitlines()[0] == prompt
        return answer
    decisions, pending = review_items(context, items, ask, "decision-review")
    assert not pending and len(decisions) == 2 and not any(r["supported"] for r in decisions)
    for row in answer["decisions"]:
        row["supported"] = True
    decisions, pending = review_items(context, items, ask, "decision-review")
    assert not decisions and pending == items
