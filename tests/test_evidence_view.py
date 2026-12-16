"""缺口只说明原档范围，不能充当业务事实、裁决或执行依据。"""
from copy import deepcopy

from collector.production_report import _fact_items, _numbered, _writer_task, approved_context


def gap(n, **changes):
    row = dict(id=f"g{n}", kind="search_context", text="{}", project="p", collection_id="v",
               locator=f"s#L{n}/record", session_id="s", line_no=n)
    return _numbered(dict(row, **changes), n)


def test_empty_intervals_do_not_cross_a_project_version_or_reason():
    evidence = [gap(3), gap(2), gap(5), gap(6, gap_reason="已排除"), gap(7, project="q"),
                gap(8, collection_id="w"), gap(9, kind="artifact", note=None, tool_use_id=None,
                    status=None, input=dict(value=None, done=False, total=0, text="", rows=[]))]
    task = dict(evidence=evidence, answer_template=dict(superseded_by=None))
    original = deepcopy(task)
    view = _writer_task(task)
    assert view["空记录范围"] == [
        ["p", "s", "v", "未知", 2, 3], ["p", "s", "v", "未知", 5, 5],
        ["p", "s", "v", "已排除", 6, 6], ["q", "s", "v", "未知", 7, 7],
        ["p", "s", "w", "未知", 8, 8]]
    assert view["answer_template"] == original["answer_template"]
    assert view["evidence"] == [{k: v for k, v in evidence[-1].items() if k not in ("note", "tool_use_id")}]
    assert approved_context(task)["空记录范围"] == view["空记录范围"]
    assert task == original


def test_guessing_a_local_id_cannot_turn_a_gap_into_support():
    row = gap(2)
    claim = dict(判断="已获许可", 性质="事实", execution_stage="无关", 引用=[row["可选引用"]])
    action = dict(actor="用户", action="批准", evidence_id=row["id"])
    answer = dict(answers={"执行": [claim]}, timeline=[action], verdicts=[], decision_sources=[row["id"]])
    _, issues = _fact_items(dict(task=dict(evidence=[row]), answer=answer), [row])
    assert [i["path"] for i in issues] == [["answers", "执行", 0], ["timeline", 0], ["decision_sources", 0]]


def test_original_content_cannot_masquerade_as_generated_references():
    import json
    item = gap(2)
    source = dict(item, id="src", kind="skill_step", 证据编号="E1", text="正文")
    for field in ("正文同", "输入同"):
        block = dict(text="正文", **{field: "E1"})
        raw = json.dumps(dict(message=dict(content=[block])), ensure_ascii=False)
        view = _writer_task(dict(evidence=[source, dict(item, text=raw)]))
        assert view["evidence"][1]["text"] == raw
    block = dict(text="正文")
    raw = json.dumps(dict(message=dict(content=[block])), ensure_ascii=False)
    for other in [dict(source, project="q"), dict(source, collection_id="w"), dict(source, project=None)]:
        view = _writer_task(dict(evidence=[other, dict(item, text=raw)]))
        assert view["evidence"][1]["record"]["message"]["content"] == [block]


def test_historical_gap_keeps_version_and_collection_time():
    row = gap(9, locator="collections/v/s#L9/record", collected_at="2026-12-16T00:00:00Z")
    view = _writer_task(dict(evidence=[row]))
    assert view["空记录范围"] == [["p", "s", "v", "未知", 9, 9, row["collected_at"]]]


def test_tool_parameters_with_false_and_zero_are_distinct():
    action = dict(gap(4), kind="generation_action", tool_use_id="call", input={"value": False})
    error = dict(action, kind="error_output", id="e", 证据编号="E5", input={"value": 0})
    shown = _writer_task(dict(evidence=[action, error]))["evidence"]
    assert shown[0]["input"]["value"] is False
    assert type(shown[1]["input"]["value"]) is int
