"""检索上下文中的原始回执也可核实执行，命令回执不能代替具体文件变更。"""
import json
from pathlib import Path

import pytest

from collector.production_report import _check_execution


def check(call, receipt, *, changes=None, **metadata):
    records = []
    for i, (role, block) in enumerate([("assistant", call), ("user", receipt)], 1):
        raw = dict(type=role, message=dict(role=role, content=[block]))
        records.append(dict(source="归档会话", kind="search_context", session_id="s", project="p",
                            collection_id="v", line_no=i, 证据编号=f"E{i}", text=json.dumps(raw)))
    records[1].update(metadata)
    claim = dict(execution_stage="成功", execution_evidence=["E2"])
    if changes is not None:
        claim.update(execution_stage="内容变更", changed_artifacts=changes)
    issues = []
    _check_execution(claim, records, [dict(evidence_id=f"E{i}", lines=[dict(number=1)]) for i in (1, 2)], issues)
    return issues


def test_only_the_same_call_and_version_can_prove_the_cited_change():
    call = dict(type="tool_use", id="a", name="Edit", input=dict(file_path="/x", old_string="1", new_string="2"))
    receipt = dict(type="tool_result", tool_use_id="a", content="The file /x has been updated successfully.")
    assert not check(call, receipt, changes=["/x"])
    for meta in (dict(project="q"), dict(session_id="s2"), dict(collection_id="b"), dict(line_no=1)):
        assert check(call, receipt, changes=["/x"], **meta)
    for bad in (dict(tool_use_id="b"), dict(is_error=True), dict(is_error=0), dict(content=""),
                dict(content="The file /x2 has been updated successfully.")):
        assert check(call, dict(receipt, **bad), changes=["/x"])
    assert check(dict(call, input=dict(file_path="/x")), receipt, changes=["/x"])
    assert check(call, receipt, changes=["/x2"])


def test_bash_result_does_not_prove_a_file_changed():
    call = dict(type="tool_use", id="a", name="Bash", input=dict(command="echo /x"))
    receipt = dict(type="tool_result", tool_use_id="a", content="ok")
    assert check(call, receipt)
    assert not check(call, dict(receipt, is_error=False))
    assert check(call, dict(receipt, is_error=False), changes=["/x"])


def test_archived_direct_writes_are_verifiable_even_when_the_full_claim_overstates_them():
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/p1-common-1216-live"
    path = root / "runs/99462b322d9349b89e1e8796d31c32b6/requests.jsonl"
    if not path.is_file():
        pytest.skip("本机未保留脱敏回包")
    draft, review = [json.loads(line) for line in path.read_text().splitlines()[12:14]]
    answer = json.loads(draft["response"]["choices"][0]["message"]["content"])
    request = json.loads(review["request"]["messages"][-1]["content"])
    archive = (root / "archive/mechunit-memory/hard-delete.jsonl").read_text().splitlines()
    rows = {r["证据编号"]: r for r in request["task"]["evidence"]}
    claims = answer["answers"]["具体决定的来源与沿用"]
    for left, right in [("E57", "E64"), ("E75", "E79"), ("E83", "E85")]:
        claim, = [c for c in claims if right in c.get("execution_evidence", [])]
        assert left in [ref["证据编号"] for ref in claim["引用"]]
        call, receipt = [json.loads(archive[rows[i]["line_no"] - 1])["message"]["content"][0] for i in (left, right)]
        assert not check(call, receipt, changes=[call["input"]["file_path"]])
        assert check(call, receipt, changes=claim["changed_artifacts"])


def test_old_case_moves_one_verified_edit_to_independent_review():
    """通过执行预检只允许送审，不赋予判断审核通过的状态。"""
    from collector.production_report import _fact_items

    root = Path(__file__).resolve().parents[1] / ".data/acceptance/rsi-authorized-8ambmwmu/retry"
    if not root.is_dir():
        pytest.skip("本机没有旧案")
    extra = []
    counts = {}
    for path in root.glob("tracking/*/*-report.json"):
        facts = json.loads(path.read_text())
        if "answer" not in facts:
            continue
        items, issues = _fact_items(facts, facts["task"]["evidence"])
        original = {tuple(row["path"]) for row in facts["audit"]["pending"]}
        current = {tuple(row["path"]) for row in items}
        assert original <= current
        extra.extend((path.name[:6], p) for p in current - original)
        counts[path.name[:6]] = (len(items), len(issues))
    assert extra == [("39171b", ("answers", "具体决定的来源与沿用", 7))]
    assert counts == {"39171b": (80, 11), "54802d": (76, 14), "5ac062": (94, 22)}
