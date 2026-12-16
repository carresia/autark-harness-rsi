"""新增前提不能借用已审结论。程序恢复编号，新增语义必须完整送审。"""
import copy
import json
from pathlib import Path

import pytest

from collector.production_report import _numbered, audit_cause


@pytest.mark.parametrize("failure", ["错版", "错号", "越权", "缺项", "无进展", "拒审", None])
def test_only_invalid_premises_are_repaired_once_then_all_are_reviewed(failure):
    evidence = [_numbered(dict(id="E-123abc", kind="user_statement", text="稍后再定", locator="s#L1"), 1)]
    facts = dict(evidence=evidence, version="审核版本")
    valid = dict(判断="用户尚未决定", 性质="事实", execution_stage="意图",
                 引用=[dict(evidence[0]["可选引用"], 证据编号="E-123abc")])
    invalid = dict(valid, 引用=[dict(valid["引用"][0], 证据编号="E-unknown")])
    original = [valid, invalid]
    investigation = dict(title="决定", new_facts=copy.deepcopy(original),
                         root_cause=dict(status="partial", missing_evidence=[], explanation=""))
    calls = []
    def ask(role, prompt):
        request = json.loads(prompt)
        calls.append(role)
        if role == "new-fact-revision":
            assert [r["path"] for r in request["repairs"]] == [["answers", "新增事实", 1]]
            patch = dict(repair_id=1 if failure == "错号" else 0, value=invalid if failure == "无进展" else valid)
            if failure == "越权":
                patch["path"] = ["answers", "新增事实", 0]
            return dict(version="过期" if failure == "错版" else request["version"],
                        patches=[] if failure == "缺项" else [patch])
        if role == "new-fact-review":
            assert len(request["items"]) == 3
            assert all(row["引用"][0]["证据编号"] == "E1"
                       for row in request["full_answer"]["answers"]["新增事实"])
        return dict(request_id=request["request_id"], decisions=[
            dict(path=item["path"], supported=failure != "拒审", reason="检查原话") for item in request["items"]])

    result = audit_cause(investigation, facts, evidence, ask)
    assert calls.count("new-fact-revision") == 1
    if failure:
        assert "stopped" in result and "cause-review" not in calls
        assert result["original_new_facts"] == original and result["precheck_issues"]
    else:
        assert calls == ["new-fact-revision", "new-fact-review", "cause-review"]
        assert investigation["new_facts_review"]["original_new_facts"] == original


@pytest.mark.parametrize("line, prefix, unresolved", [(5, "54802d", [1, 4]), (6, "9755c9", [2, 4])])
def test_live_new_premises_keep_unproven_writes_and_uncited_claims_pending(line, prefix, unresolved):
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/p1-common-1216-live/runs/3ad1a37ecd6e4afeac110d22af6ebcb6"
    if not root.exists():
        pytest.skip("本机未保存候选组回包")
    row = json.loads((root / "requests.jsonl").read_text().splitlines()[line-1])
    investigation = json.loads(row["response"]["choices"][0]["message"]["content"])
    original = copy.deepcopy(investigation["new_facts"])
    report, = root.glob(f"mechunit-memory/{prefix}*-report.json")
    facts = json.loads(report.read_text())["facts"]["audit"]
    requests = []
    result = audit_cause(investigation, facts, facts["evidence"], lambda role, p: requests.append(json.loads(p)))
    request, = requests
    assert [r["path"][2] for r in request["repairs"]] == unresolved
    assert result["original_new_facts"] == original
    claims = request["full_answer"]["answers"]["新增事实"]
    if line == 5:
        basis, = original[2]["changed_artifacts"]
        assert basis["basis"] in claims[2]["判断"] and claims[2]["changed_artifacts"] == [basis["path"]]
    else:
        assert claims[0]["引用"][0]["证据编号"] == "E53"
