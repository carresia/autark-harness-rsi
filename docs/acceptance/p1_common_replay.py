"""按历史请求顺序核对原回包与停点。只输出摘要及路径，不加载模型配置。"""
import json
from collections import Counter
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlsplit
from unittest.mock import patch
from collector import production_report

from collector.cli import _case_searches
from collector.production_report import _normalize_answer, _version, audit_facts, draft_facts
from docs.acceptance.p1_review_replay import ROOT


def catalog(task):
    return [{k: v for k, v in e.items() if k not in ("证据编号", "可选引用")} for e in task["evidence"]]


def mark_project(evidence, added=()):
    archive, = ROOT.glob("archive/*/*.jsonl")
    for row in evidence:
        if row["id"] not in added and row.get("session_id") == archive.stem and not row.get("collection_id"):
            row.setdefault("project", archive.parent.name)


def reserve(body):
    return len(json.dumps(body, ensure_ascii=False).encode()) + 256


def replay():
    if not __debug__:
        raise RuntimeError("回放需要启用断言")
    log, = ROOT.glob("runs/*/requests.jsonl")
    reports = sorted(ROOT.glob("tracking/*/*-report.json"))
    manifest = ROOT / "inputs.sha256"
    files = [log, manifest, ROOT / "ledger-approved.json", *ROOT.glob("archive/*/*.jsonl"),
             *ROOT.glob("artifacts/**/*.json"), *reports]
    digest = _version({str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in files})
    assert digest == "d09100261cc255534795ed2ddeb27d690cc90f06af036a62e5176da0702872a9"
    for line in manifest.read_text().splitlines():
        expected, name = line.split("  ")
        base = ROOT / "frozen" if name.startswith("collector/") else ROOT.parents[3]
        assert sha256((base / name).read_bytes()).hexdigest() == expected, name
    print("历史材料摘要", digest)

    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 20
    tasks, replies, previous = {}, {}, {}
    print("Q 输入 缓存命中 输出 其中推理 输入预留 输出上限 秒 请求摘要 回包摘要")
    for n, call in enumerate(calls, 1):
        request = dict(call["request"])
        limit = request.pop("max_tokens")
        usage = call["response"]["usage"]
        assert request["model"] == "deepseek-flash" and urlsplit(call["service"]).hostname == "api.deepseek.com"
        assert usage["prompt_tokens"] + usage["completion_tokens"] == call["tokens"]
        elapsed = datetime.fromisoformat(call["ended"]) - datetime.fromisoformat(call["started"])
        print(n, usage["prompt_tokens"], usage["prompt_cache_hit_tokens"], usage["completion_tokens"],
              usage["completion_tokens_details"]["reasoning_tokens"], reserve(request), limit,
              elapsed.total_seconds(), _version(call["request"]), _version(call["response"]))
        if n >= 10:
            task = tasks[n] = json.loads(request["messages"][-1]["content"])
            reply = replies[n] = json.loads(call["response"]["choices"][0]["message"]["content"])
            assert task.get("previous_answer") == previous.get(call["case_id"])
            _normalize_answer(reply, task["evidence"])
            previous[call["case_id"]] = reply
    print("已结算", sum(c["tokens"] for c in calls))
    left, right = tasks[17], tasks[20]
    assert dict(left, subjects=right["subjects"]) == right
    subjects = left["subjects"] + right["subjects"]
    for label, group, options in [
            ("独立甲", left["subjects"], {}), ("独立乙", right["subjects"], {}),
            ("双初稿", left["subjects"], {"pair": ([s["entry"] for s in subjects], {})}),
            ("共同事实", subjects, {"common": True})]:
        prompts = []
        base_catalog = catalog(left)
        mark_project(base_catalog)
        draft_facts(group, base_catalog, lambda role, prompt: prompts.append(prompt), None, **options)
        prompt = prompts[0]
        view = json.loads(prompt)
        assert view["subjects"] == (subjects if options else group)
        if options.get("common"):
            assert view["common_questions"] == [s["entry"] for s in subjects]
            assert [row["question"] for row in view["answer_template"]["entry_answers"]] == view["common_questions"]
        body = dict(model=request["model"], messages=[dict(role="user", content=prompt)],
                    response_format=dict(type="json_object"))
        print(label, "首轮字节/输入预留/提示摘要", len(prompt.encode()), reserve(body), _version(prompt))

    historical = {}
    issues, receipts, cache = {}, Counter(), {}
    count = 0
    for path in reports:
        facts = json.loads(path.read_text())
        key = path.name[:6]
        for i, old in enumerate(facts["followup"]["results"], 1):
            scope = dict(project="mechunit-memory", workdirs=old["workdirs"], entry=old["entry"], artifact_root=".pev")
            _, logs = _case_searches([dict(collector_scope=scope, evidence={})], ROOT / "archive",
                                     ROOT / "artifacts", [old["request"]], cache)
            current, = logs
            assert {k: v for k, v in current.items() if k != "reused"} == old
            receipts[old["status"], bool(old["evidence_ids"])] += 1
            print(key, "回执", i, old["status"], len(old["evidence_ids"]), _version(old))
        if "answer" not in facts:
            assert key == "9755c9" and facts["stopped"]
            print(key, "未出稿", facts["stopped"])
            continue
        n = {"39171b": 13, "54802d": 19, "5ac062": 16}[key]
        assert facts["answer"] == replies[n]
        assert facts["task"]["evidence"] == tasks[n]["evidence"]
        prompts = []
        stopped = audit_facts(facts, catalog(facts["task"]), lambda role, prompt: prompts.append(prompt),
                              search_archive=lambda queries: ([], []))
        check = production_report._check_execution
        def legacy_check(claim, cited, references, problems):
            check(claim, [e for e in cited if e.get("kind") != "search_context"], references, problems)
        with patch.object(production_report, "_check_execution", legacy_check):
            before, historical[key] = production_report._fact_items(facts, catalog(facts["task"]))
        assert before == facts["audit"]["pending"] and not stopped["accepted"]
        extra = [r["path"] for r in stopped["pending"] if r not in before]
        assert extra == ([["answers", "具体决定的来源与沿用", 7]] if key == "39171b" else [])
        assert [r for r in stopped["pending"] if r["path"] not in extra] == before
        expected = [r for r in historical[key] if r["path"] not in extra]
        if key == "39171b":
            expected = [dict(r, error=["声称变更的产物缺少对应快照或执行回执"])
                        if r["path"] == ["answers", "具体决定的来源与沿用", 8] else r for r in expected]
        assert expected == stopped["precheck_issues"]
        review = json.loads(prompts[0])
        assert [item["path"] for item in review["items"]] == [item["path"] for item in stopped["pending"]]
        assert review["search_results"]["results"] == facts["followup"]["results"]
        original = facts["task"]["evidence"]
        assert [r["id"] for r in review["task"]["evidence"]] == [
            r["id"] for r in original if not (r["kind"] == "search_context" and r["text"] == "{}")]
        gaps = [(project, sid, version, line)
                for project, sid, version, reason, start, end in review["task"]["空记录范围"]
                for line in range(start, end + 1) if reason == "未知"]
        assert Counter(gaps) == Counter((r.get("project"), r["session_id"], r.get("collection_id"), r["line_no"])
                                        for r in original if r["kind"] == "search_context" and r["text"] == "{}")
        issues[key] = stopped["precheck_issues"]
        count += len(stopped["pending"])
        body = dict(model=request["model"], messages=[dict(role="user", content=prompts[0])],
                    response_format=dict(type="json_object"))
        old_size = len(prompts[0].encode())
        prompts = []
        mark_project(original, set(facts["followup"]["added_evidence_ids"]))
        projected = audit_facts(facts, catalog(facts["task"]), lambda role, prompt: prompts.append(prompt),
                                search_archive=lambda queries: ([], []))
        assert [r["path"] for r in projected["pending"]] == [r["path"] for r in stopped["pending"]]
        assert projected["precheck_issues"] == issues[key]
        body["messages"][0]["content"] = prompts[0]
        print(key, "历史目录审核字节/补项目后字节/输入预留/待审/预检", old_size, len(prompts[0].encode()), reserve(body),
              len(stopped["pending"]), len(issues[key]))
        for state, rows in [("待独立审核", stopped["pending"]), ("预检退回", issues[key])]:
            for i, row in enumerate(rows):
                print(key, state, i, row["path"], _version(row))
    assert _version(historical) == "668ab7a4a942b143a32b81b08a963ba6428586b0a1bd63f34aad846ec9e6062e"
    assert (count, sum(map(len, issues.values())), sum(receipts.values())) == (250, 47, 28)
    print("待审/预检/回执", count, sum(map(len, issues.values())), receipts)


if __name__ == "__main__":
    replay()
