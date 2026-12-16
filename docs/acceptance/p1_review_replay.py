"""只读硬删除历史回包。输出汇总，不打印用户原文，不实例化模型客户端。"""
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from collector.production_report import (
    _fact_items, _normalize_answer, _separate_drafts, _shared_prompt, _version, _writer_task,
    audit_facts, compare_cases, review_items,
)


ROOT = Path(__file__).resolve().parents[2] / ".data/acceptance/rsi-authorized-8ambmwmu/retry"


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ": ")).encode())


def references(answer):
    return {ref["证据编号"] for rows in answer["answers"].values() for row in rows for ref in row["引用"]}


def prompt_bytes(task):
    return len(json.dumps(_writer_task(task), ensure_ascii=False).encode())


def replay():
    log, = ROOT.glob("runs/*/requests.jsonl")
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 20
    for stage, numbers in [("筛查", [1]), ("分析", [2, 4, 6, 8]), ("判断", [3, 5, 7, 9]), ("撰写", range(10, 21))]:
        totals = Counter()
        for number in numbers:
            call = calls[number - 1]
            usage = call["response"]["usage"]
            body = {k: v for k, v in call["request"].items() if k != "max_tokens"}
            totals.update(input=usage["prompt_tokens"], output=usage["completion_tokens"],
                          reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
                          cached=usage["prompt_cache_hit_tokens"], reserve=len(json.dumps(body, ensure_ascii=False).encode()) + 256,
                          prompt=len(body["messages"][-1]["content"].encode()),
                          seconds=(datetime.fromisoformat(call["ended"]) - datetime.fromisoformat(call["started"])).total_seconds())
        print(stage, dict(totals))

    seen = set()
    totals = Counter()
    tasks = {}
    for number, call in enumerate(calls[9:], 10):
        task = json.loads(call["request"]["messages"][-1]["content"])
        tasks[number] = task
        answer = json.loads(call["response"]["choices"][0]["message"]["content"])
        evidence = task["evidence"]
        old = [e for e in evidence if (call["case_id"], e["id"]) in seen]
        seen.update((call["case_id"], e["id"]) for e in evidence)
        totals.update(evidence=sum(map(size, evidence)), repeated=sum(map(size, old)),
                      previous=size(task.get("previous_answer")), results=size(task.get("search_results")),
                      rebuilt=prompt_bytes(task))
        print("Q", number, "证据/已发/新编号直接引用", len(evidence), len(old),
              len(references(answer) - {e["证据编号"] for e in old}))
    print("撰写", dict(totals))

    # 仅对获准的同一归档模拟共用首轮材料。两份旧答不构成一次联合撰写的回包。
    left, right = tasks[17], tasks[20]
    assert {k: v for k, v in left.items() if k != "subjects"} == {k: v for k, v in right.items() if k != "subjects"}
    joint = dict(left, subjects=left["subjects"] + right["subjects"])
    for i, original in enumerate((left, right)):
        assert dict(joint, subjects=[joint["subjects"][i]]) == original
    print("H857 两份首轮/共享首轮", prompt_bytes(left) + prompt_bytes(right), prompt_bytes(joint))

    entries = [s["entry"] for s in joint["subjects"]]
    shared = _shared_prompt(left, entries)
    assert json.loads(shared)["evidence"] == _writer_task(left)["evidence"]
    replies = [json.loads(calls[n - 1]["response"]["choices"][0]["message"]["content"]) for n in (17, 20)]
    routed = _separate_drafts({"drafts": replies[::-1]}, entries)
    # Q17 的入口回答引用了完整纠偏和另一句要求，不能冒充符合新协议的单项回答。
    assert entries[0] not in routed and routed[entries[1]] == replies[1]
    print("含完整模板的共享提示/旧答可唯一匹配", len(shared.encode()), len(routed))

    # 只量输入。历史初稿未经正式审核，也没有后续根因，不能据此判断模型质量。
    original = next(e["text"] for e in left["evidence"] if e.get("line_no") == 857 and e["kind"] == "user_verdict")
    examples = []
    for number, entry, reply in zip((17, 20), entries, replies):
        evidence = tasks[number]["evidence"]
        _normalize_answer(reply, evidence)
        examples.append((calls[number - 1]["case_id"], dict(entry=dict(focus=entry, text=original), root_cause={},
                         step2=dict(version=_version([reply, evidence]), answer=reply))))

    def inspect(role, prompt):
        assert role == "consistency-review"
        request = json.loads(prompt)
        assert [side["focus"] for side in request["cases"]] == entries
        for side, (_, case) in zip(request["cases"], examples):
            answer = case["step2"]["answer"]
            assert side["verdicts"] == answer["verdicts"] and side["timeline"] == answer["timeline"]
            assert side["questions"] == answer["entry_answers"]
            assert side["claims"] == {q: [[r["性质"], r["判断"]] for r in rows]
                                      for q, rows in answer["answers"].items()}
        base = len(shared.encode()) + len(prompt.encode())
        print("H857 初稿交叉核对/共享加核对/再加单侧重取", len(prompt.encode()), base, base + prompt_bytes(left))

    assert "stopped" in compare_cases(examples, inspect)

    paths = Counter()
    statuses = Counter()
    kinds = Counter()
    sources = {}
    for path in sorted(ROOT.glob("tracking/*/*-report.json")):
        facts = json.loads(path.read_text())
        evidence = facts["task"]["evidence"]
        by_id = {e["id"]: e for e in evidence}
        followup = facts["followup"]
        known = set(by_id) - set(followup["added_evidence_ids"])
        cited = references(facts["answer"]) if "answer" in facts else set()
        print(path.name[:6], "初始/累计/空记录/直接引用", len(known), len(evidence),
              sum(e["text"] == "{}" for e in evidence), len(cited))
        for i, receipt in enumerate(followup["results"], 1):
            added = set(receipt["evidence_ids"]) - known
            known.update(added)
            statuses[receipt["status"], bool(receipt["evidence_ids"])] += 1
            print("查询", i, receipt["status"], "新增/末稿直接引用", len(added),
                  len({by_id[k]["证据编号"] for k in added} & cited) if "answer" in facts else "未出稿")
        if "answer" not in facts:
            continue
        for e in evidence:
            source = (e["locator"], e["text"])
            assert sources.setdefault(e["id"], source) == source
        items, issues = _fact_items(facts, evidence)
        pending = facts["audit"]["pending"]
        old_paths = {tuple(r["path"]) for r in pending}
        added = [r["path"] for r in items if tuple(r["path"]) not in old_paths]
        assert added in ([], [["answers", "具体决定的来源与沿用", 7]])
        assert [r["path"] for r in items if tuple(r["path"]) in old_paths] == [r["path"] for r in pending]
        pending = items
        paths.update((r["path"][0], len(r["path"])) for r in pending)
        stopped = audit_facts(facts, evidence[:], lambda role, prompt: None)
        assert stopped["precheck_issues"] == issues and stopped["pending"] == items
        print("待审/预检", len(items), len(issues))

        def measure(role, prompt):
            if "\n" in prompt:
                return
            view = json.loads(prompt)
            rows = view["task"]["evidence"]
            for row in rows:
                kinds[row.get("kind")] += size(row)
            body = dict(model=calls[9]["request"]["model"], messages=[dict(role="user", content=prompt)],
                        response_format=dict(type="json_object"))
            print("审核/预留/证据", len(prompt.encode()), len(json.dumps(body, ensure_ascii=False).encode()) + 256,
                  size(rows), {k: size(view[k]) for k in ("full_answer", "items", "search_results")})

        review_items(dict(role="独立事实审核", task=facts["task"], full_answer=facts["answer"],
                          search_results=followup, retained=[],
                          requirements="独立核对受影响范围。如遗漏受影响的已通过主张，在所属整问指出其路径并退回。"),
                     pending, measure, "fact-review", lambda queries: False)
    print("不同编号", len(sources), paths, statuses, kinds)
    archive, = ROOT.glob("archive/*/*.jsonl")
    lines = archive.read_text().splitlines()
    print("原档行数/空行/文件字节", len(lines), sum(json.loads(line) == {} for line in lines),
          [p.stat().st_size for p in [archive, *sorted((ROOT / "artifacts").rglob("*.json"))]])


if __name__ == "__main__":
    replay()
