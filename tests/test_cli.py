import subprocess
from pathlib import Path

import pytest
from collector.cli import main
from conftest import write_card, make_session

REPO = Path(__file__).resolve().parent.parent
WD_A = Path("/Users/tester/project/proj-a")
WD_B = Path("/Users/tester/project/proj-b")


def run_collect(tmp_path, capsys, *extra):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    make_session(projects, WD_B, "sid00002")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data), *extra])
    out = capsys.readouterr().out
    return rc, out, data


def test_collect_then_rerun_all_skipped(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc == 0
    assert "新增 2 会话 / " in out and "、跳过 0" in out
    assert (data / "artifacts" / "proj-a").exists() is False       # 卡未声明 artifacts → 不做快照且不建目录
    assert "卡未声明产物目录" in out
    rc2, out2, _ = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc2 == 0 and "新增 0 会话 / 0 字节、跳过 2" in out2


def test_workdir_override_limits_scope(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A))
    assert rc == 0 and (data / "archive" / "proj-b").exists() is False


def test_since_override_excludes_old_sessions(tmp_path, capsys):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "old00001", first_ts="2020-01-01T00:00:00.000Z")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A), "--since", "T-1"])
    out = capsys.readouterr().out
    assert rc == 0 and "新增 0 会话 / 0 字节、跳过 0" in out


def test_card_error_returns_1(tmp_path, capsys):
    targets = tmp_path / "t"; targets.mkdir()
    (targets / "bad.yaml").write_text("install: /unused\n")
    rc = main(["collect", "--skill", "bad", "--projects-root", str(tmp_path),
               "--targets-dir", str(targets), "--data-dir", str(tmp_path / "d")])
    assert rc == 1 and "skill" in capsys.readouterr().err


def test_duplicate_basename_workdirs_error_before_any_archive(tmp_path, capsys):
    # 两个不同路径同 basename：档位按目录名分档会静默合并、产物快照互相覆盖，必须事前拦截
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    wd1 = Path("/Users/tester/project/x/proj-a")
    wd2 = Path("/Users/tester/project/y/proj-a")
    make_session(projects, wd1, "sid00001")
    make_session(projects, wd2, "sid00002")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(wd1), "--workdir", str(wd2)])
    err = capsys.readouterr().err
    assert rc == 1 and "proj-a" in err
    assert not (data / "archive").exists()      # 拦截在任何归档之前


def test_declared_artifacts_missing_dir_skips(tmp_path, capsys):
    # 声明了 artifacts 但目录不存在：仍走 snapshot_artifacts 的"跳过: 不存在"
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets, artifacts=".pev")
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A)])
    out = capsys.readouterr().out
    assert rc == 0 and "跳过: 不存在" in out and ".pev" in out


def test_rsi_script_help_smoke():
    assert subprocess.run([str(REPO / "rsi"), "collect", "--help"],
                          capture_output=True).returncode == 0


# ---- distill：根因调查报告 ----
import json as _json
import re
import sqlite3
from collector.llm import DeepSeekClient

WD = "/Users/tester/project/proj-a"
ANALYSIS = _json.dumps({"acknowledged": True, "is_defect": True, "severity": "high",
                        "summary": "s", "anchors": [], "verdict_quotes": []})
INJECTION = ("Base directory for this skill: /Users/tester/.claude/skills/test-skill\n\n"
             "# Test Skill\n\n规则：渲染前必须对照用户此前的拍板。")


def _line(o):
    return _json.dumps(o, ensure_ascii=False) + "\n"


def _rich_session(sid, correction="不需要过度防御！！", *, invoke=True, extra_typed=()):
    """一次完整形状的事故：skill 注入 → 用户首句 → 助手写脚本、执行、汇报 → 用户纠偏 → 助手认错。
    行号固定：L2 注入，L3 首句，L4 Write，L6 Bash，L8 汇报，L9 纠偏。"""
    lines = [{"type": "meta", "mode": "primary", "sessionId": sid},
             {"type": "user", "timestamp": "2026-11-28T10:55:00.000Z", "cwd": WD, "isMeta": True,
              "uuid": f"inj-{sid}", "message": {"role": "user", "content": [{"type": "text", "text": INJECTION}]}}
             if invoke else {"type": "system", "subtype": "noop"},
             {"type": "user", "timestamp": "2026-11-28T10:56:00.000Z", "cwd": WD, "uuid": f"u1-{sid}",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "开始设计"}}]
    for o in extra_typed:
        lines.append(o)
    lines += [
        {"type": "assistant", "timestamp": "2026-11-28T10:57:00.000Z", "uuid": f"a1-{sid}",
         "message": {"role": "assistant", "content": [
             {"type": "text", "text": "正在生成正式交付物"},
             {"type": "tool_use", "id": f"w1-{sid}", "name": "Write",
              "input": {"file_path": "/tmp/render.py", "content": "print('render')"}}]}},
        {"type": "user", "timestamp": "2026-11-28T10:57:30.000Z", "uuid": f"r1-{sid}",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"w1-{sid}",
                                                  "content": "File created successfully at: /tmp/render.py"}]}},
        {"type": "assistant", "timestamp": "2026-11-28T10:58:00.000Z", "uuid": f"a2-{sid}",
         "message": {"role": "assistant", "content": [
             {"type": "tool_use", "id": f"b1-{sid}", "name": "Bash",
              "input": {"command": "python3 -I /tmp/render.py"}}]}},
        {"type": "user", "timestamp": "2026-11-28T10:58:30.000Z", "uuid": f"r2-{sid}",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"b1-{sid}",
                                                  "content": "rendered 1 document"}]}},
        {"type": "assistant", "timestamp": "2026-11-28T10:59:00.000Z", "uuid": f"a3-{sid}",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "## 设计已完成"}]}},
        {"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": WD, "uuid": f"u2-{sid}",
         "origin": {"kind": "human"}, "message": {"role": "user", "content": correction}},
        {"type": "assistant", "timestamp": "2026-11-28T11:01:00.000Z", "uuid": f"a4-{sid}",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "你说得对"}]}},
    ]
    return lines


def _seed(data_dir, sessions, cfg=True):
    """sessions: {会话编号: [jsonl 行对象]}，全部落在 proj-a 档。"""
    arch = data_dir / "archive" / "proj-a"
    arch.mkdir(parents=True)
    for sid, lines in sessions.items():
        (arch / f"{sid}.jsonl").write_text("".join(_line(o) for o in lines), encoding="utf-8")
    if cfg:
        (data_dir.parent / "config.yaml").write_text(
            "llm:\n  api_key: test-key\n  model: deepseek-chat\n  daily_token_limit: 5000000\n")


def _entries(prompt, section):
    """提示词里某一侧证据目录的条目：[(编号, 种类)]。"""
    part = prompt.split(section, 1)[1].split("【", 1)[0]
    return re.findall(r"^\[(E-\w+)\] (\w+) ", part, re.M)


class FakeModel:
    """按提示词里的角色回答：分析员 / 选材员 / 并案审核员 / 根因调查员。记录每次调用。"""

    def __init__(self, merge_same_problem=True, investigation=None, analysis=ANALYSIS):
        self.calls, self.merge_same_problem = [], merge_same_problem
        self.investigation, self.analysis = investigation, analysis

    def chat(self, messages):
        prompt = messages[-1]["content"]
        self.calls.append(prompt)
        if prompt.startswith('{"role": "入口筛查"'):
            return _json.dumps({"decisions": [dict(line=t["line"], kind="纠偏" if "恢复原" in t["text"]
                else "确认", reason="核对上下文") for t in _json.loads(prompt)["turns"]]})
        if prompt.startswith('{"role": "用户决定复核"'):
            req = _json.loads(prompt)
            return _json.dumps(dict(request_id=req["request_id"], decisions=[
                dict(review_id=r["review_id"], supported=True, reason="后文改变同一要求", counterexample="已核对其他义务")
                for r in req["items"]]))
        if prompt.startswith(('{"role": "独立事实审核"', '{"role": "独立因果审核"')):
            request = _json.loads(prompt)
            return _json.dumps({"request_id": request["request_id"], "decisions": [
                {"path": i["path"], "supported": True, "reason": "引文支持"} for i in request["items"]]})
        if prompt.startswith("根据追踪材料判断入口"):
            data = _json.loads(prompt.split("\n", 1)[1])
            return _json.dumps({"decision": "defect", "reason": "原文记录了行为与要求",
                                "refs": [data["records"][0]["id"]]})
        if "事故分析员" in prompt:
            return self.analysis
        if "的选材员" in prompt:
            return _json.dumps({"selected": [".pev/r1/module/output/M2/m.md"], "reason": "与质疑直接相关"},
                               ensure_ascii=False)
        if "并案审核员" in prompt:
            a = dict(_entries(prompt, "【甲方证据目录】"))
            b = dict(_entries(prompt, "【乙方证据目录】"))
            shared = [i for i, k in a.items() if k == "error_output" and b.get(i) == "error_output"]
            return _json.dumps({"same_problem": bool(shared and self.merge_same_problem),
                                "evidence_ids": shared[:1], "reason": "同一处错误产出"}, ensure_ascii=False)
        if prompt.startswith('{"instruction": "联合撰写'):
            return _json.dumps(self.facts(prompt))
        if "【已有定位】" in prompt:
            return _json.dumps({"searches": [], "reason": "当前材料足够作答"})
        assert "根因调查员" in prompt, prompt[:60]
        if self.investigation is not None:
            return self.investigation
        entries = re.findall(r"^\[(E-\w+)\] (\w+) ", prompt, re.M)
        ids = lambda kind: [i for i, k in entries if k == kind]
        verdicts, outputs, actions = ids("user_verdict"), ids("error_output"), ids("generation_action")
        steps, rules = ids("skill_step"), ids("skill_rule")
        complete = bool(verdicts and outputs and actions and steps and rules)
        return _json.dumps({
            "title": "把用户没要求的内容写进了产出", "problem": "skill 扩写了用户的意图",
            "cause_category": "not_followed", "final_verdict_evidence_ids": verdicts[:1],
            "superseded_verdicts": [],
            "root_cause": {"status": "located" if complete else "partial",
                           "output_evidence_ids": outputs[:1], "action_evidence_ids": actions[:1],
                           "step_evidence_id": steps[0] if steps else None, "rule_evidence_ids": rules[:1],
                           "explanation": (f"渲染步骤 {steps[0]} 没有对照规则" if steps else ""),
                           "missing_evidence": []},
            "inferred_adjustments": ["渲染前对照用户此前的拍板"],
            "timeline_evidence_ids": [i for i, _ in entries]}, ensure_ascii=False)

    def facts(self, prompt):
        task, _ = _json.JSONDecoder().raw_decode(prompt)
        evidence = task["evidence"][0]
        ref = dict(evidence["可选引用"], 结束行=1)
        return {"entry_answers": [dict(question=sub["entry"], claims=[[next(iter(task["questions"])), 0]]) for sub in task["subjects"]],
                "answers": {q: [{"判断": evidence["text"], "引用": [ref], "性质": "事实", "execution_stage": "无关"}]
                            for q in task["questions"]},
                "timeline": [dict(evidence_id=evidence["id"], actor="用户", action="提出问题")],
                "verdicts": [dict(evidence_id=evidence["id"], change="方案", requirement=evidence["text"], quote=evidence["text"], state="有效",
                                  superseded_by=None)],
                "decision_sources": [evidence["id"]], "searches": []}


def _distill_args(targets, data, cfg_file, *extra):
    return ["distill", "--skill", "test-skill", "--targets-dir", str(targets),
            "--data-dir", str(data), "--config", str(cfg_file), *extra]


def _run(tmp_path, model, *extra, capsys=None, sessions=None):
    targets, data, cfg_file = tmp_path / "t", tmp_path / "d", tmp_path / "config.yaml"
    if not (targets / "test-skill.yaml").exists():
        write_card(targets, workdirs=[WD], artifacts=".pev")
    if sessions is not None:
        _seed(data, sessions)
    capsys = capsys or _NullCapture()
    monkey = pytest.MonkeyPatch()
    monkey.setattr(DeepSeekClient, "chat", lambda self, msgs: model.chat(msgs))
    try:
        rc = main(_distill_args(targets, data, cfg_file, *extra))
    finally:
        monkey.undo()
    return rc, capsys.readouterr().out, data


class _NullCapture:
    def readouterr(self):
        class Out:
            out = ""
        return Out()


def _all_bytes(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_distill_writes_report_case_and_index_then_idempotent(tmp_path, capsys):
    # 首次：每个问题两份文件（report.md、case.json）加一份总目录；重跑：事件新增 0、模型调用 0、字节不变
    model = FakeModel()
    rc, out, data = _run(tmp_path, model, capsys=capsys, sessions={"s1": _rich_session("s1")})
    assert rc == 0 and "立案 1 案" in out
    assert "流程尝试 7 次（选材 0 次，分析 1 次，并案 0 次，根因调查 4 次" in out
    assert "本批已结算 0 token" in out
    cases = data / "cases"
    assert sorted(p.name for p in cases.iterdir()) == ["index.md", "proj-a"]
    (case_dir,) = (cases / "proj-a").iterdir()
    assert sorted(p.name for p in case_dir.iterdir()) == ["case.json", "report.md"]
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["root_cause"]["status"] == "located"
    assert case["target_skill"] == "test-skill" and case["skills"] == ["test-skill"]
    assert "可进入 P2 1 案" in out and "问题总目录 →" in out
    assert not (data / "notices").exists()                     # 不是严重档：不生成通知

    rc2, out2, _ = _run(tmp_path, FakeModel(), capsys=capsys)
    assert rc2 == 0 and "LLM 调用 0 次" in out2 and "事件新增 0" in out2
    assert "缓存命中：选材 0 次，分析 1 次，并案 0 次，根因调查 4 次" in out2
    assert _all_bytes(cases) == _all_bytes(data / "cases")
    before = _all_bytes(cases)
    _run(tmp_path, FakeModel(), capsys=capsys)
    assert _all_bytes(cases) == before


def test_distill_changed_material_reanalyses_and_rewrites_report(tmp_path, capsys):
    # 同一份产出文档的正文变了：缺陷要重新分析，新内容必须出现在报告里，而不是沿用旧案卷
    text = "不需要过度防御！！ .pev/r1/module/output/M1/m.md 这里写错了"
    model = FakeModel()
    write_card(tmp_path / "t", workdirs=[WD], artifacts=".pev")
    _seed(tmp_path / "d", {"s1": _rich_session("s1", correction=text)})
    data = tmp_path / "d"
    doc = data / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n旧正文\n")

    rc, out, data = _run(tmp_path, model, capsys=capsys)
    assert rc == 0
    (report,) = (data / "cases" / "proj-a").glob("*/report.md")
    assert "旧正文" in report.read_text(encoding="utf-8")

    doc.write_text("# M1\n新正文——必须重新分析\n")
    rc2, out2, _ = _run(tmp_path, model, capsys=capsys)
    assert rc2 == 0 and "流程尝试 6 次（选材 0 次，分析 1 次，并案 0 次，根因调查 4 次" in out2
    text_now = report.read_text(encoding="utf-8")
    assert "新正文——必须重新分析" in text_now and "旧正文" not in text_now


def test_distill_no_defect_no_case(tmp_path, capsys):
    # 只有验收和夸赞、没有缺陷：逐条筛查后不启动调查
    lines = [{"type": "meta", "mode": "primary", "sessionId": "s1"},
             {"type": "user", "timestamp": "2026-11-28T10:56:00.000Z", "cwd": WD, "uuid": "u1",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "开始设计"}},
             {"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": WD, "uuid": "u2",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "done"}},
             {"type": "user", "timestamp": "2026-11-28T11:10:00.000Z", "cwd": WD, "uuid": "u3",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "很好，这样比较好"}}]
    rc, out, data = _run(tmp_path, FakeModel(), capsys=capsys, sessions={"s1": lines})
    assert rc == 0 and "立案 0 案" in out and "流程尝试 1 次" in out
    assert "共 0 案" in (data / "cases" / "index.md").read_text(encoding="utf-8")
    assert not (data / "cases" / "proj-a").exists()


def test_distill_rewrites_existing_case_after_evidence_deleted(tmp_path, capsys):
    # 归档里规则证据没了（事件库里旧行还在）：案卷要重写成部分定位并进补证清单，不能因为目录已存在就跳过
    lines = _rich_session("s1")
    model = FakeModel()
    rc, out, data = _run(tmp_path, model, capsys=capsys, sessions={"s1": lines})
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    assert _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))["root_cause"]["status"] == "located"

    without_rule = list(lines)
    without_rule[1] = {"type": "system", "subtype": "noop"}      # 行数不变：注入那一行换成无关行
    (data / "archive" / "proj-a" / "s1.jsonl").write_text("".join(_line(o) for o in without_rule))
    db = sqlite3.connect(data / "events.db")
    assert db.execute("SELECT COUNT(*) FROM events WHERE kind = 'skill.invoke'").fetchone()[0] == 1   # 旧行没删
    db.close()

    rc2, out2, _ = _run(tmp_path, model, capsys=capsys)
    assert rc2 == 0 and "立案 1 案（已定位 0、部分定位 1" in out2
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["root_cause"]["status"] == "partial"
    assert "## 补证清单" in (case_dir / "report.md").read_text(encoding="utf-8")
    assert "部分定位" in (data / "cases" / "index.md").read_text(encoding="utf-8")


def test_distill_investigation_cache_hit_ignores_daily_limit(tmp_path, capsys):
    # 调查结果已缓存：当日限额满了也照常出案卷（缓存命中不消耗、不受限额拦截）
    sessions = {"s1": _rich_session("s1")}
    _run(tmp_path, FakeModel(), capsys=capsys, sessions=sessions)
    from collector.llm import UsageTracker
    UsageTracker(tmp_path / "d").record_tokens(5_000_000)
    rc, out, data = _run(tmp_path, FakeModel(), capsys=capsys)
    assert rc == 0 and "LLM 调用 0 次" in out and "根因调查 4 次" in out.split("缓存命中")[1]
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    assert _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))["root_cause"]["status"] == "located"


def test_invalid_root_response_and_exhausted_budget_preserve_process_failure(tmp_path, capsys):
    sessions = {"s1": _rich_session("s1")}
    rc, _, data = _run(tmp_path, FakeModel(investigation="不是 JSON"), capsys=capsys, sessions=sessions)
    assert rc == 0 and not list((data / "cases").rglob("case.json"))
    from collector.llm import UsageTracker
    UsageTracker(data).record_tokens(5_000_000)
    model = FakeModel()
    rc, _, _ = _run(tmp_path, model, capsys=capsys)
    assert rc == 0 and not model.calls
    record, = (data / "tracking").rglob("*-report.json")
    assert "根因撰写" in _json.loads(record.read_text())["stopped"]


def _with_doc(base, sessions):
    write_card(base / "t", workdirs=[WD], artifacts=".pev")
    _seed(base / "d", sessions)
    doc = base / "d" / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 全面禁令行 |\n")


ANCHORED = _json.dumps({"acknowledged": True, "is_defect": True, "severity": "high", "summary": "s",
                        "anchors": [{"file": ".pev/r1/module/output/M1/m.md", "line": 2, "note": "全面禁令行"}],
                        "verdict_quotes": []})


def test_shared_error_is_one_problem_with_both_entries(tmp_path, capsys):
    questions = {"s1": "M1 为什么写错了？", "s2": "M1 为什么没有修改？"}
    sessions = {sid: _rich_session(sid, correction=text + " .pev/r1/module/output/M1/m.md")
                for sid, text in questions.items()}
    _with_doc(tmp_path, sessions)
    model = FakeModel(analysis=ANCHORED)
    rc, _, data = _run(tmp_path, model, capsys=capsys)
    assert rc == 0
    reports = list((data / "cases").rglob("report.md"))
    report, = reports
    case = _json.loads(report.with_name("case.json").read_text())
    assert set(case["sessions"]) == set(questions)
    assert all(text in report.read_text() for text in questions.values())
    assert case["merge_evidence_ids"] and len(case["entries"]) == 2
    assert any(e.get("line") == 2 and "全面禁令行" in e["text"] for e in case["evidence"])


def test_distill_reanalyze_forces_analysis_and_investigation_not_selection(tmp_path, capsys):
    # 候选超过名额要调选材模型；--reanalyze 强制缺陷分析与根因调查，材料没变的选材结果仍复用
    sessions = {"s1": _rich_session("s1", correction="M1 M2 M3 M4 都很蠢！！")}
    model = FakeModel()
    rc, out, data = _run(tmp_path, model, capsys=capsys, sessions=sessions)
    for mid in ("M1", "M2", "M3", "M4"):
        d = data / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        d.parent.mkdir(parents=True)
        d.write_text(f"# {mid}\n正文\n")
    rc, out, _ = _run(tmp_path, model, capsys=capsys)
    assert rc == 0 and "流程尝试 7 次（选材 1 次，分析 1 次，并案 0 次，根因调查 4 次" in out
    rc, out, _ = _run(tmp_path, model, capsys=capsys)
    assert "LLM 调用 0 次" in out and "缓存命中：选材 1 次，分析 1 次，并案 0 次，根因调查 4 次" in out
    rc, out, _ = _run(tmp_path, model, "--reanalyze", capsys=capsys)
    assert rc == 0 and "流程尝试 7 次（选材 0 次，分析 1 次，并案 0 次，根因调查 4 次" in out
    assert "缓存命中：选材 1 次，分析 0 次，并案 0 次，根因调查 0 次" in out


def test_distill_severe_case_writes_notice(tmp_path, capsys):
    rc, out, data = _run(tmp_path, FakeModel(), capsys=capsys,
                         sessions={"s1": _rich_session("s1", correction="这个设计很愚蠢！！")})
    assert rc == 0 and "severe 通知 →" in out
    notice = (data / "notices" / "severe.md").read_text(encoding="utf-8")
    assert "s1-000000" not in notice and "把用户没要求的内容写进了产出" in notice


def test_distill_verifies_model_anchors_against_the_snapshot(tmp_path, capsys):
    # 缺陷分析真的给出锚点时（2026-12-04 真实验收第一次运行就崩在这里——测试里的假回答一直是空锚点）：
    # 能在快照里核对出行的进入证据目录；越界的、快照里没有文件的丢弃，并记进选材记录
    anchored = _json.dumps({"acknowledged": True, "is_defect": True, "severity": "high", "summary": "s",
                            "anchors": [
                                {"file": ".pev/r1/module/output/M1/m.md", "line": 2, "note": "全面禁令"},
                                {"file": ".pev/r1/module/output/M1/m.md", "line": 99, "note": "越界"},
                                {"file": "M9/fake.md", "line": 1, "note": "快照里没有"},
                                "不是字典的锚点"],
                            "verdict_quotes": []})
    text = "不需要过度防御！！ .pev/r1/module/output/M1/m.md 这里写错了"
    write_card(tmp_path / "t", workdirs=[WD], artifacts=".pev")
    _seed(tmp_path / "d", {"s1": _rich_session("s1", correction=text)})
    doc = tmp_path / "d" / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 全面禁令行 |\n", encoding="utf-8")

    rc, out, data = _run(tmp_path, FakeModel(analysis=anchored), capsys=capsys)
    assert rc == 0 and "立案 1 案" in out
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    located = [e for e in case["evidence"] if e["kind"] == "error_output" and e.get("line") is not None]
    assert [(e["path"], e["line"], e["note"]) for e in located] == [
        ("proj-a/.pev/r1/module/output/M1/m.md", 2, "全面禁令")]
    record, = case["selection"]
    assert record["anchors_dropped"] == [{"file": ".pev/r1/module/output/M1/m.md", "line": 99, "note": "越界"},
                                         {"file": "M9/fake.md", "line": 1, "note": "快照里没有"},
                                         "不是字典的锚点"]
    report = (case_dir / "report.md").read_text(encoding="utf-8")
    assert "核对不上（已丢弃）：.pev/r1/module/output/M1/m.md:99、M9/fake.md:1、不是字典的锚点" in report


def test_session_that_ran_another_skill_is_not_labelled_with_the_card_skill_version(tmp_path, capsys):
    # 会话里只调用了别的 skill：不能拿对象卡 skill 的版本指纹给它标版本（真实数据里 PRD 会话被标成了
    # module-design 的 git commit）；它的案卷即使证据链齐全，也不进入对象卡 skill 的 P2
    other = _rich_session("s1")
    other[1] = {"type": "user", "timestamp": "2026-11-28T10:55:00.000Z", "cwd": WD, "isMeta": True,
                "uuid": "inj-s1", "message": {"role": "user", "content": [{"type": "text", "text":
                    INJECTION.replace("test-skill", "other-skill").replace("# Test Skill", "# Other Skill")}]}}
    rc, out, data = _run(tmp_path, FakeModel(), capsys=capsys, sessions={"s1": other})
    assert rc == 0 and "立案 1 案" in out
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["skills"] == ["other-skill"] and case["target_skill"] == "test-skill"
    assert case["skill_version"]["tier"] is None and "other-skill" in case["skill_version"]["note"]
    assert case["root_cause"]["status"] == "located" and "可进入 P2 1 案" in out
    assert "未标定" in (case_dir / "report.md").read_text(encoding="utf-8")


def test_group_rules_and_fingerprint_come_from_the_same_session():
    # 事发会话没有规则、改用组内别的会话的规则时，版本指纹也必须是那个会话的，不能两个会话各取一半
    from collector.cli import _group_rules
    seed_fp, other_fp = {"tier": 3, "value": "seed"}, {"tier": 2, "value": "other"}
    group = {"session_ids": ["a", "b"]}
    r = dict(locator="a#L1", source="注入", historical=True)
    other = dict(locator="b#L1", source="注入", historical=True)
    rules, fp = _group_rules(group, {"a": [r], "b": [other]}, {"a": seed_fp, "b": other_fp})
    assert {row["locator"] for row in rules} == {"a#L1", "b#L1"} and fp["tier"] is None
    assert _group_rules(group, {"a": [], "b": [other]}, {"a": seed_fp, "b": other_fp}) == ([other], other_fp)
    assert _group_rules(group, {}, {"a": seed_fp}) == ([], seed_fp)


def test_distill_without_llm_config_fails(tmp_path, capsys):
    targets, data = tmp_path / "t", tmp_path / "d"
    write_card(targets, workdirs=[WD])
    _seed(data, {"s1": _rich_session("s1")}, cfg=False)
    rc = main(["distill", "--skill", "test-skill", "--targets-dir", str(targets),
               "--data-dir", str(data), "--config", str(tmp_path / "config.yaml")])
    assert rc == 1 and "DEEPSEEK_API_KEY" in capsys.readouterr().err


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def test_rules_read_for_a_session_that_never_ran_the_skill_are_not_the_incident_version(tmp_path):
    # 审计、质询会话没有运行对象卡 skill：按版本指纹替它读到的规则是“事后”的（提交在该会话之前，
    # 但不一定是产出错误文档时生效的版本）。真实数据里质询会话的案卷会读到 11-30 的提交，
    # 而错误文档是 11-28 的版本产出的。这种规则不能被当成事发版本把根因标成已定位
    from collector.card import Card
    from collector.cli import _session_rules
    repo = tmp_path / "skills-repo" / "test-skill"
    repo.mkdir(parents=True)
    (repo / "SKILL.md").write_text("# Test Skill\n\n事后提交里的规则\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "-m", "c1"], check=True, capture_output=True,
                   env={"GIT_AUTHOR_DATE": "2026-11-01T00:00:00Z",                 # 提交时间固定，不依赖运行测试的日期
                        "GIT_COMMITTER_DATE": "2026-11-01T00:00:00Z", "PATH": "/usr/bin:/bin"})
    card = Card(skill="test-skill", workdirs=[repo])
    other = {"kind": "skill.invoke", "session_id": "other", "payload": {
        "skill": card.skill, "text": f"Base directory for this skill: {repo}\n\n其他会话规则"}}
    start = {"kind": "session.start", "payload": {"first_ts": "2026-12-01T00:00:00Z"}}

    fp, rules = _session_rules(card, [start], [other])
    assert fp["tier"] == 2 and [r["path"] for r in rules if r["source"] != "现行规则"] == ["SKILL.md"]     # 安装目录本身是仓库根
    assert rules[0]["historical"] is False
    assert "没有运行对象卡 skill" in rules[0]["note"]

    # 会话自己运行过对象卡 skill：注入全文就是事发时实际生效的规则
    invoke = {"kind": "skill.invoke", "payload": {
        "skill": "test-skill", "line_no": 3,
        "text": "Base directory for this skill: /x/test-skill\n\n# Test Skill\n\n当时规则"}}
    fp, rules = _session_rules(card, [start, invoke])
    assert rules[0]["historical"] is True and "note" not in rules[0]


def test_distill_delivers_archived_context_to_investigation_and_p2(tmp_path, capsys):
    from collector.dossier import p2_eligible_cases

    path = ".pev/r1/module/output/M1/design.json"
    term = "删除栅栏"
    lines = _rich_session("writer", correction=f"不需要过度防御！！为什么加入“{term}”？")
    # The requirement uses a different term. Only the claim's C03 reference links them.
    body = _json.dumps({"evidence": [{"claim": term, "evidence": "采用需求 C03"}]}, ensure_ascii=False)
    lines[3]["message"]["content"][1]["input"] = {"file_path": path, "content": body}
    lines[3:3] = [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read",
         "id": "read", "input": {"file_path": "prd.md"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "read",
         "content": "37\tC03 删除须再次确认"}]}},
        {"type": "user", "isMeta": True, "origin": {"handbackReportText": term + "的评审原文"},
         "message": {"content": "评审已转发"}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "写入前的相邻记录"}]}},
    ]
    write_card(tmp_path / "t", workdirs=[WD], artifacts=".pev")
    _seed(tmp_path / "d", {"writer": lines})
    doc = tmp_path / "d" / "artifacts" / "proj-a" / path
    doc.parent.mkdir(parents=True)
    doc.write_text(body)
    model = FakeModel(analysis=_json.dumps({"acknowledged": True, "is_defect": True,
        "severity": "high", "summary": "s", "anchors": [{"file": path, "line": 1, "note": term}]}))
    rc, _, data = _run(tmp_path, model, capsys=capsys)
    assert rc == 0
    [case] = p2_eligible_cases(data / "cases")
    evidence = case["evidence"]
    run = case["selection"][0]["collector_runs"][0]
    assert set(run["evidence_ids"]) <= {item["id"] for item in evidence}
    assert any(e["kind"] == "anchor" for e in evidence if e["id"] in run["evidence_ids"])
    assert any(e.get("claim") == term and "C03" in e["basis"] for e in evidence)
    assert any(e.get("document_line") == 37 and e["text"] == "C03 删除须再次确认" for e in evidence)
    assert any(e["kind"] == "thinking" and e["text"] == "写入前的相邻记录" for e in evidence)
    assert any(e["locator"].endswith("/origin/handbackReportText") for e in evidence)
    assert any("事故分析员" in p and "的评审原文" in p for p in model.calls)
    assert any("根因调查员" in p and "C03 删除须再次确认" in p for p in model.calls)


@pytest.mark.parametrize("needs_validation", [False, True])
def test_distill_returns_scoped_search_receipts_to_model_and_case(tmp_path, capsys, needs_validation):
    class SearchingModel(FakeModel):
        def chat(self, messages):
            prompt = messages[-1]["content"]
            if needs_validation and prompt.startswith('{"instruction": "联合撰写') and "上一份回答缺少" not in prompt:
                self.calls.append(prompt)
                return _json.dumps({"root_cause": {"status": "partial", "missing_evidence": ["上游字段待查"]}})
            if prompt.startswith('{"instruction": "联合撰写'):
                self.calls.append(prompt)
                return _json.dumps({**self.facts(prompt), "searches": [
                    {"scope": "artifacts", "terms": ["TransitKey"], "purpose": "查上游字段"},
                    {"scope": "artifacts", "terms": ["UnseenIdentifier"], "purpose": "核对零命中"},
                    {"scope": "session", "session_id": "../other", "terms": ["x"], "purpose": "未知会话"}]})
            return super().chat(messages)

    write_card(tmp_path / "t", workdirs=[WD], artifacts=".pev")
    _seed(tmp_path / "d", {"writer": _rich_session("writer")})
    folder = tmp_path / "d/artifacts/proj-a/.pev"
    folder.mkdir(parents=True)
    (folder / "trace.md").write_text("书面依据 TransitKey#910")
    model = SearchingModel()
    rc, _, data = _run(tmp_path, model, capsys=capsys)
    assert rc == 0
    case = _json.loads(next((data / "cases").rglob("case.json")).read_text())
    followup = case["selection"][0]["followup"]
    hit, empty, invalid = followup["results"]
    assert hit["status"] == "complete" and hit["hit_count"] == 1
    assert empty["status"] == "complete" and empty["hit_count"] == 0
    assert invalid["status"] == "unavailable"
    assert set(followup["added_evidence_ids"]) == set(hit["evidence_ids"])
    assert any("【补查执行结果】" in p and "书面依据 TransitKey#910" in p for p in model.calls)
    assert any(e["id"] in hit["evidence_ids"] and "trace.md" in e["locator"] for e in case["evidence"])
    again = SearchingModel()
    _run(tmp_path, again, capsys=capsys)
    assert not again.calls


def test_collect_discovery_requires_directory_selection(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys)
    assert str(WD_A) in out and "--workdir" in out
    assert rc != 0 and not (data / "archive").exists()


def test_distill_without_directory_authorization_stops(tmp_path, capsys):
    targets, data = tmp_path / "t", tmp_path / "d"
    write_card(targets)
    _seed(data, {"s1": _rich_session("s1")})
    rc = main(_distill_args(targets, data, tmp_path / "config.yaml"))
    assert rc != 0 and "目录" in capsys.readouterr().err
    assert not (data / "events.db").exists()


def test_same_session_name_in_two_selected_directories(tmp_path):
    data = tmp_path / "d"
    write_card(tmp_path / "t", workdirs=[WD_A, WD_B])
    sid = "shared"
    _seed(data, {sid: _rich_session(sid, correction="甲项目为什么这样设计？")})
    other = data / "archive" / WD_B.name
    other.mkdir()
    rows = _rich_session(sid, correction="乙项目为什么这样设计？")
    for row in rows:
        if "cwd" in row:
            row["cwd"] = str(WD_B)
    (other / f"{sid}.jsonl").write_text("".join(map(_line, rows)))
    rc, _, _ = _run(tmp_path, FakeModel())
    assert rc == 0
    for wd, marker in [(WD_A, "甲项目"), (WD_B, "乙项目")]:
        case_file, = (data / "cases" / wd.name).glob("*/case.json")
        case = _json.loads(case_file.read_text())
        entry, = [e for e in case["evidence"] if e.get("signal") == "correction"]
        original = (data / "archive" / case["project"] / (entry["session_id"] + ".jsonl")).read_text().splitlines()
        assert marker in entry["text"] == _json.loads(original[entry["line_no"] - 1])["message"]["content"]
    with sqlite3.connect(data / "events.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='session.start'").fetchone() == (2,)


def test_case_id_stays_with_entry_when_evidence_changes(tmp_path):
    text = "为什么要这样做？ .pev/r1/module/output/M1/m.md"
    _with_doc(tmp_path, {"s1": _rich_session("s1", correction=text)})
    _run(tmp_path, FakeModel(analysis=ANCHORED))
    case_file, = (tmp_path / "d/cases").rglob("case.json")
    before = _json.loads(case_file.read_text())
    assert before["entry"]["text"] == text
    doc = tmp_path / "d/artifacts/proj-a/.pev/r1/module/output/M1/m.md"
    doc.write_text(doc.read_text() + "后续证据\n")
    _run(tmp_path, FakeModel(analysis=ANCHORED))
    after_file, = (tmp_path / "d/cases").rglob("case.json")
    after = _json.loads(after_file.read_text())
    assert after_file == case_file and after["case_id"] == before["case_id"]
    assert after["entry"] == before["entry"]


def test_joint_request_reads_later_user_ruling(tmp_path):
    lines = _rich_session("s1")
    lines.append({"type": "user", "cwd": WD, "timestamp": "2026-11-28T11:09:00.000Z",
                  "origin": {"kind": "human"}, "uuid": "later",
                  "message": {"role": "user", "content": "最后按十分钟的方案执行。"}})
    model = FakeModel()
    _run(tmp_path, model, sessions={"s1": lines})
    joint, = [p for p in model.calls if p.startswith('{"instruction": "联合撰写')]
    assert "最后按十分钟的方案执行。" in joint and "后续决定" in joint
    assert not any("【已有定位】" in p for p in model.calls)


def test_screening_then_investigation_and_disk_only_delivery(tmp_path):
    model = FakeModel()
    rc, _, data = _run(tmp_path, model, sessions={"s1": _rich_session("s1")})
    assert rc == 0
    screen, candidate, track, joint, review, cause, audit = model.calls
    assert _json.loads(screen)["role"] == "入口筛查"
    assert "事故分析员" in candidate and track.startswith("根据追踪材料判断入口")
    assert _json.loads(joint)["instruction"].startswith("联合撰写")
    assert _json.loads(review)["role"] == "独立事实审核"
    assert "【已审核事实及依据】" in cause and _json.loads(audit)["role"] == "独立因果审核"
    case = _json.loads(next((data / "cases").rglob("case.json")).read_text())
    event, = case["timeline"]
    src = data / "archive" / case["project"] / (event["session_id"] + ".jsonl")
    row = _json.loads(src.read_text().splitlines()[event["line"] - 1])
    assert row["timestamp"] == event["timestamp"] and row["message"]["content"] == event["quote"]
    assert case["verdicts"][0]["effective"] and case["cause_review"]["decisions"]


def test_empty_batch_budget_leaves_reason_without_model_calls(tmp_path):
    model = FakeModel()
    rc, _, data = _run(tmp_path, model, "--batch-token-limit", "0", sessions={"s1": _rich_session("s1")})
    assert rc == 0 and not model.calls
    record = _json.loads(next((data / "tracking").rglob("*.json")).read_text())
    assert record["tracking_status"] == "pending" and "限额" in record["tracking_reason"]


@pytest.mark.parametrize("gap,cause_status,outcome,eligible", [
    (False, "located", "事实与根因已查明", True),
    (False, "partial", "事实已查明但根因未定位", False),
    (True, "partial", "事实仍不确定", False),
])
def test_delivery_is_independent_of_root_location(tmp_path, gap, cause_status, outcome, eligible):
    from collector.dossier import p2_eligible_cases

    class DeliveryModel(FakeModel):
        def facts(self, prompt):
            result = super().facts(prompt)
            if gap:
                for claims in result["answers"].values():
                    claims[0].update(性质="具体缺口", 判断="已查入口原话，缺少写入回执，无法核实是否执行。")
            return result

        def chat(self, messages):
            response = super().chat(messages)
            if messages[-1]["content"].startswith("你是") and "根因调查员" in messages[-1]["content"]:
                row = _json.loads(response)
                row["root_cause"]["status"] = cause_status
                response = _json.dumps(row)
            return response

    rc, _, data = _run(tmp_path, DeliveryModel(), sessions={"s1": _rich_session("s1")})
    assert rc == 0
    path, = (data / "cases").rglob("case.json")
    case = _json.loads(path.read_text())
    assert case["delivery"]["outcome"] == outcome
    assert outcome in path.with_name("report.md").read_text()
    assert outcome in (data / "cases/index.md").read_text()
    assert bool(p2_eligible_cases(data / "cases")) == eligible


def test_deletion_rulings_keep_each_requirement_separate(tmp_path):
    source = REPO / ".data/archive/mechunit-memory/13d2408b-f972-4288-a7ac-1851c959e014.jsonl"
    if not source.exists():
        pytest.skip("本机缺少硬删除案原始归档")
    originals = source.read_text().splitlines()
    session = [{"type": "system"} for _ in range(898)]
    for n in (699, 857, 862, 864, 897, 898):
        session[n-1] = _json.loads(originals[n-1])
    write_card(tmp_path / "t", workdirs=[session[698]["cwd"]])
    data = tmp_path / "d"
    _seed(data, {source.stem: session})
    (data / "archive/proj-a").rename(data / "archive/mechunit-memory")

    class RecordedDecisions(FakeModel):
        def facts(self, prompt):
            result = super().facts(prompt)
            task, _ = _json.JSONDecoder().raw_decode(prompt)
            records = {e["line_no"]: e for e in task["evidence"] if e["kind"] in ("user_verdict", "user_statement")}
            def row(line, requirement, quote, state, successor=None):
                return dict(evidence_id=records[line]["id"], change="保存和删除", requirement=requirement,
                            quote=quote, state=state, superseded_by=records[successor]["id"] if successor else None)
            result["verdicts"] = [
                row(699, "d3 删除修改免审", "删除后不要再次审核了", "有效"),
                row(857, "一概禁止新保存", "不作为新保存", "已取代", 864),
                row(857, "报错和日志", "只报错，记入日志", "未确定"),
                row(864, "d4 十分钟方案", "作为一条键放在缓存中10分钟", "有效")]
            return result

    model = RecordedDecisions()
    rc, _, _ = _run(tmp_path, model)
    assert rc == 0
    cases = [_json.loads(p.read_text()) for p in (data / "cases").rglob("case.json")]
    assert cases
    for case in cases:
        verdicts = case["verdicts"]
        assert [(r["line"], r["effective"]) for r in verdicts] == [(699, True), (857, False), (857, None), (864, True)]
        assert verdicts[1]["superseded_by"] == verdicts[-1]["evidence_id"]
        for row in verdicts:
            assert row["quote"] in str(_json.loads(originals[row["line"]-1])["message"]["content"])
        assert all("d4 免审" not in r["requirement"] for r in verdicts)


def test_p2_return_reads_both_sources_before_resubmission(tmp_path):
    from collector.dossier import p2_eligible_cases, return_case_to_p1
    _, _, data = _run(tmp_path, FakeModel(), sessions={"s1": _rich_session("s1")})
    root = data / "cases"
    case, = p2_eligible_cases(root)
    tasks = [dict(scope="session", session_id="s1", start_line=n, end_line=n, terms=[text],
                  purpose="核对冲突原话") for n, text in [(3, "开始设计"), (9, "不需要过度防御")]]
    key = return_case_to_p1(root, case["project"], case["case_id"], "适用要求", "早先要求还有效吗？", tasks)
    assert not p2_eligible_cases(root)

    class Returned(FakeModel):
        resolved = False
        def facts(self, prompt):
            result = super().facts(prompt)
            task, _ = _json.JSONDecoder().raw_decode(prompt)
            dispute = task["subjects"][0]["returns"][key]
            assert all(any(r["hit_count"] and r["request"] == q for r in dispute["receipts"]) for q in tasks)
            result["affected_paths"] = [["answers", next(iter(task["questions"])), 0]]
            result["resolved_returns"] = {key: self.resolved}
            return result

    model = Returned()
    _run(tmp_path, model)
    assert not p2_eligible_cases(root)
    model.resolved = True
    _run(tmp_path, model, "--reanalyze")
    restored, = p2_eligible_cases(root)
    assert restored["case_id"] == case["case_id"] and restored["resolved_returns"] == [key]
    reviews = [_json.loads(p) for p in model.calls if p.startswith('{"role": "独立事实审核"')]
    # 首次补查扩大证据范围，模型未点名的判断也可能受影响。相同证据再审时才可复用。
    initial, repeated = reviews
    assert not initial["retained"]
    assert initial["task"]["evidence"] == repeated["task"]["evidence"]
    assert len([r for r in repeated["items"] if r["path"][0] == "answers" and len(r["path"]) == 3]) == 1
    assert repeated["retained"]


def test_return_interrupted_by_budget_keeps_report_and_suspends_receipt(tmp_path):
    from collector.dossier import p2_eligible_cases, return_case_to_p1
    _, _, data = _run(tmp_path, FakeModel(), sessions={"s1": _rich_session("s1"), "s2": _rich_session("s2")})
    root = data / "cases"
    first, other = p2_eligible_cases(root)
    folder = root / first["project"] / first["case_id"]
    before = (folder / "report.md").read_bytes()
    sid = first["entry"]["session_id"]
    sources = [dict(scope="session", session_id=sid, start_line=n, end_line=n, terms=[text],
                    purpose="对照用户原话") for n, text in [(3, "开始设计"), (9, "不需要过度防御")]]
    return_case_to_p1(root, first["project"], first["case_id"], "授权范围", "是否发生变化", sources)
    model = FakeModel()
    _run(tmp_path, model, "--batch-token-limit", "0")
    assert not model.calls and (folder / "report.md").read_bytes() == before
    index = (root / "index.md").read_text()
    assert first["case_id"] in index and other["case_id"] in index and "暂停" in index
    assert [c["case_id"] for c in p2_eligible_cases(root)] == [other["case_id"]]


def test_collect_selection_limits_same_named_archive_and_all_model_requests(tmp_path, monkeypatch):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets, artifacts=".pev")
    for wd, marker in [(WD_A, "本批材料"), (WD_B, "旧批私有材料")]:
        source = make_session(projects, wd, "shared")
        rows = _rich_session("shared", correction=f"为什么写错了？{marker}")
        for row in rows:
            if "cwd" in row:
                row["cwd"] = str(wd)
        source.write_text("".join(map(_line, rows)))
    base = ["collect", "--skill", "test-skill", "--projects-root", str(projects),
            "--data-dir", str(data), "--targets-dir", str(targets)]
    assert main([*base, "--workdir", str(WD_B)]) == 0
    assert main([*base, "--workdir", str(WD_A)]) == 0
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text("llm: {api_key: fake}")
    model = FakeModel()
    monkeypatch.setattr(DeepSeekClient, "chat", lambda self, msgs: model.chat(msgs))
    assert main(_distill_args(targets, data, cfg)) == 0
    report, = (data / "cases").rglob("report.md")
    assert WD_A.name == report.parent.parent.name and "本批材料" in report.read_text()
    assert len(model.calls) == 7 and all("旧批私有材料" not in p for p in model.calls)


def test_reviewer_can_read_new_archive_evidence_before_deciding(tmp_path):
    lines = _rich_session("writer")
    external = _rich_session("other")
    external[2]["message"]["content"] = "唯一追查标记，原始授权限定在第一轮。"
    class Checking(FakeModel):
        queried = False
        def chat(self, messages):
            prompt = messages[-1]["content"]
            if prompt.startswith('{"role": "独立事实审核"') and not self.queried:
                self.queried = True
                request = _json.loads(prompt)
                path = next(i["path"] for i in request["items"] if len(i["path"]) == 3)
                self.calls.append(prompt)
                return _json.dumps(dict(request_id=request["request_id"], decisions=[],
                    affected_paths=[path], searches=[dict(scope="session", session_id="other",
                    terms=["唯一追查标记"], purpose="复核跨会话授权范围")]))
            return super().chat(messages)
    # 第二份会话提供材料，无须另设问题入口。
    model = Checking()
    rc, _, data = _run(tmp_path, model, sessions={"writer": lines, "other": external[:3]})
    assert rc == 0
    reviews = [_json.loads(p) for p in model.calls if p.startswith('{"role": "独立事实审核"')]
    assert len(reviews) == 2
    assert any(e["kind"] == "search_hit" and e["session_id"] == "other" and e["line_no"] == 3
               and external[2]["message"]["content"] in e["text"] for e in reviews[1]["task"]["evidence"])
    case, = (data / "cases").rglob("case.json")
    saved = _json.loads(case.read_text())
    receipt = saved["selection"][0]["followup"]["results"][0]
    assert receipt["hit_count"] > 0
    # 重开案卷时，即使正文不变，改写查档范围也不能沿用旧审核。
    from collector.dossier import _facts_intact
    by_id = {e["id"]: e for e in saved["evidence"]}
    assert _facts_intact(saved, by_id)
    receipt["actual_scope"] = ["未审核的会话"]
    assert not _facts_intact(saved, by_id)


def test_unflagged_rejection_and_interrupted_rerun_are_visible(tmp_path):
    # 用户没有说“错误”，也没有问号，仍然要能从原话找到本次调查。
    text = "我没同意这个改动，恢复原版。"
    _, _, data = _run(tmp_path, FakeModel(), sessions={"s1": _rich_session("s1", correction=text)})
    first, = (data / "runs").glob("*/result.json")
    result = _json.loads(first.read_text())
    entry, = [e for e in result["entries"] if e["status"] == "已交付"]
    report = data / entry["report"]
    assert text in report.read_text() and result["eligible"] == 1
    before = report.read_bytes()
    _run(tmp_path, FakeModel(investigation="无效回答"), "--reanalyze")
    assert report.read_bytes() == before
    assert "调查未完成" in (data / "latest.md").read_text()
    from collector.dossier import p2_eligible_cases
    assert not p2_eligible_cases(data / "cases")


def test_distinct_errors_on_same_output_are_not_merged_by_path(tmp_path):
    sessions = {sid: _rich_session(sid, correction=text + " .pev/r1/module/output/M1/m.md")
                for sid, text in [("s1", "为何误删？"), ("s2", "为何漏记日志？")]}
    _with_doc(tmp_path, sessions)
    _, _, data = _run(tmp_path, FakeModel(merge_same_problem=False, analysis=ANCHORED))
    assert len(list((data / "cases").rglob("case.json"))) == 2


def test_one_turn_two_independent_problems_keep_the_same_original(tmp_path):
    class Split(FakeModel):
        def chat(self, messages):
            response = super().chat(messages)
            if messages[-1]["content"].startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), issues=["写错版本", "漏记日志"]))
            return response
    text = "为什么写错版本？为什么漏记日志？"
    _, _, data = _run(tmp_path, Split(), sessions={"s1": _rich_session("s1", correction=text)})
    cases = [_json.loads(p.read_text()) for p in (data / "cases").rglob("case.json")]
    assert {c["entry"]["focus"] for c in cases} == {"写错版本", "漏记日志"}
    assert all(c["entry"]["text"] == text for c in cases)
    assert all(c["step2"]["answer"]["entry_answers"][0]["question"] == c["entry"]["focus"] for c in cases)


def test_unconfigured_two_source_project_switches_skill_without_overwriting(tmp_path, monkeypatch):
    """从 collect 开始，沿用同一目录，切换调查对象不能改写第一次的证据或结果。"""
    from collector.scope import encode_workdir
    from collector.dossier import indexed_cases, published_report
    wd = tmp_path / "work"
    wd.mkdir()
    projects = tmp_path / "projects"
    project = projects / encode_workdir(wd)
    project.mkdir(parents=True)
    rows = _rich_session("original")
    (project / "original.jsonl").write_text("".join(map(_line, rows)).replace(WD, str(wd)))
    codex = tmp_path / "codex"
    codex.mkdir()
    (codex / "followup.jsonl").write_text(_line(dict(type="session_meta", payload=dict(cwd=str(wd)))) +
        _line(dict(type="event_msg", payload=dict(type="user_message", message="为什么保留过期记录？"))))
    data = tmp_path / "data"
    model = FakeModel()
    monkeypatch.setattr(DeepSeekClient, "chat", lambda self, msgs: model.chat(msgs))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    for skill in ("first", "second"):
        args = ["--skill", skill, "--data-dir", str(data), "--targets-dir", str(tmp_path / "cards")]
        assert main(["collect", *args, "--workdir", str(wd), "--projects-root", str(projects),
                     "--codex-root", str(codex)]) == 0
        assert main(["distill", *args, "--config", str(tmp_path / "config")]) == 0
        cases = indexed_cases(data / "cases")
        current = [c for c in cases if c["target_skill"] == skill]
        assert {c["entry"]["session_id"] for c in current} == {"original", "codex-followup"}
        assert all(c["collection_id"] and c["workdir"] == str(wd) for c in current)
        if skill == "first":
            before = {data / published_report(c): (data / published_report(c)).read_bytes() for c in current}
    assert len({c["case_id"] for c in cases}) == 4
    assert all(p.read_bytes() == text for p, text in before.items())


def test_reclassified_entry_suspends_only_old_receipt(tmp_path):
    from collector.dossier import p2_eligible_cases, indexed_cases
    _, _, data = _run(tmp_path, FakeModel(), sessions={"s1": _rich_session("s1")})
    assert p2_eligible_cases(data / "cases")
    class Recheck(FakeModel):
        def chat(self, messages):
            response = super().chat(messages)
            if messages[-1]["content"].startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), decision="explained", reason="反证推翻原结论"))
            return response
    _run(tmp_path, Recheck(), "--reanalyze")
    assert not p2_eligible_cases(data / "cases")
    assert indexed_cases(data / "cases")
    assert "反证推翻原结论" in (data / "latest.md").read_text()


def test_http_failure_counts_only_sent_requests_and_keeps_unsettled_usage(tmp_path, monkeypatch, capsys):
    from io import BytesIO
    from urllib.error import HTTPError
    import json
    monkeypatch.setattr("collector.cli.REPO_ROOT", tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-test-key")
    sent = []
    def fail(req, timeout):
        sent.append(json.loads(req.data))
        raise HTTPError(req.full_url, 400, "bad", {}, BytesIO(
            b'{"error":{"code":"invalid","message":"JSON missing offline-test-key password=private"}}'))
    monkeypatch.setattr("urllib.request.urlopen", fail)
    targets, data = tmp_path / "t", tmp_path / "d"
    write_card(targets, workdirs=[WD], artifacts=".pev")
    _seed(data, {"s1": _rich_session("s1")})
    main(_distill_args(targets, data, tmp_path / "config.yaml"))
    out = capsys.readouterr().out
    assert "LLM 调用 1 次" in out and "另有一笔用量未知" in out
    assert len(sent) == 1 and "json" in json.dumps(sent[0]["messages"]).lower()
    log, = data.glob("runs/*/requests.jsonl")
    row = json.loads(log.read_text())
    assert row["http_status"] == 400 and row["diagnostic"]["code"] == "invalid"
    assert "offline-test-key" not in log.read_text() and "private" not in row["diagnostic"]["message"]
    assert "HTTP 400" in (data / "latest.md").read_text()
    ledger, = (tmp_path / ".data").glob("usage-*.json")
    assert 65536 < json.loads(ledger.read_text())["pending"]["reserved"] < 100000


@pytest.mark.parametrize("missing,comparison", [(False, "通过"), (True, "通过"), (False, "冲突"),
                                                 (False, "缺审"), (False, "错版"), (False, "另一案失败")])
def test_shared_first_draft_keeps_separate_cases_and_retries_only_missing(tmp_path, missing, comparison):
    """共用首轮证据不改变问题边界，乱序回包和单侧漏答也不能交换案号。"""
    class Split(FakeModel):
        def chat(self, messages):
            prompt = messages[-1]["content"]
            if prompt.startswith('{"role": "跨问题一致性审核"'):
                assert not list((tmp_path / "d/cases").rglob("case.json"))
                self.calls.append(prompt)
                request = _json.loads(prompt)
                assert {row["focus"] for row in request["cases"]} == {"写错版本", "漏记日志"}
                assert all(row["verdicts"] and row["claims"] and row["explanation"] for row in request["cases"])
                return _json.dumps(dict(request_id="旧版" if comparison == "错版" else request["request_id"],
                    decisions=[] if comparison == "缺审" else [
                        dict(path=["consistent"], supported=comparison != "冲突", reason="核对两轮许可")]))
            if comparison == "另一案失败" and prompt.startswith('{"role": "独立事实审核"'):
                if any(p.startswith('{"role": "独立事实审核"') for p in self.calls):
                    return "{}"
            if prompt.startswith('{"instruction": "联合撰写'):
                task = _json.loads(prompt)
                if len(task["subjects"]) == 2:
                    self.calls.append(prompt)
                    drafts = [self.facts(_json.dumps(dict(task, subjects=[subject])))
                              for subject in reversed(task["subjects"])]
                    return _json.dumps(dict(drafts=drafts[:1] if missing else drafts))
            response = super().chat(messages)
            if prompt.startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), issues=["写错版本", "漏记日志"]))
            return response

    model = Split()
    text = "为什么写错版本？为什么漏记日志？"
    _, _, data = _run(tmp_path, model, "--shared-drafts", sessions={"s1": _rich_session("s1", correction=text)})
    tasks = [_json.loads(p) for p in model.calls if p.startswith('{"instruction": "联合撰写')]
    assert [[s["entry"] for s in t["subjects"]] for t in tasks] == (
        [["写错版本", "漏记日志"]] + ([["写错版本"]] if missing else []))
    cases = [_json.loads(p.read_text()) for p in (data / "cases").rglob("case.json")]
    if comparison != "通过":
        assert not cases
        stops = [_json.loads(p.read_text()) for p in (data / "tracking").rglob("*-report.json")]
        assert len(stops) == 2
        assert sum("跨问题" in r["stopped"] for r in stops) == (1 if comparison == "另一案失败" else 2)
        assert not list((data / "cases").rglob("report.md"))
        return
    from collector.dossier import _chain_intact
    assert len([p for p in model.calls if p.startswith('{"role": "跨问题一致性审核"')]) == 1
    for case in cases:
        assert _chain_intact(case)
        record = case["step2"].pop("comparison")
        assert not _chain_intact(case)
        case["step2"]["comparison"] = record
        record["cases"][0]["version"] = "其他版本"
        assert not _chain_intact(case)
    assert {c["entry"]["focus"] for c in cases} == {"写错版本", "漏记日志"}
    for case in cases:
        assert case["step2"]["answer"]["entry_answers"][0]["question"] == case["entry"]["focus"]
    assert len([p for p in model.calls if p.startswith('{"role": "独立事实审核"')]) == 2


@pytest.mark.parametrize("failure", ["无", "单案归因", "单案缺口", "共同审核"])
def test_common_facts_independent_delivery(tmp_path, failure):
    """同一句里的三个问题只查一次。反序回答、单侧缺证和归因失败均不能交换或阻塞其他问题。"""
    from collector.dossier import _chain_intact, indexed_cases, p2_eligible_cases

    issues = ["写错版本", "漏记日志", "误报成功"]

    class Joint(FakeModel):
        def facts(self, prompt):
            answer = super().facts(prompt)
            answer["entry_answers"].reverse()
            if failure == "单案缺口":
                q = next(iter(answer["answers"]))
                answer["answers"][q].append(dict(answer["answers"][q][0], 性质="具体缺口",
                    判断="已查入口原话，缺少写入回执，无法核实是否成功。"))
                answer["entry_answers"][0]["claims"] = [[q, 1]]
            return answer

        def chat(self, messages):
            prompt = messages[-1]["content"]
            if failure == "共同审核" and prompt.startswith('{"role": "独立事实审核"'):
                self.calls.append(prompt)
                return "{}"
            if failure == "单案归因" and prompt.startswith("你是根因调查员") and '"focus": "写错版本"' in prompt:
                self.calls.append(prompt)
                return "{}"
            response = super().chat(messages)
            if prompt.startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), issues=issues))
            return response

    model = Joint()
    text = "为什么写错版本？为什么漏记日志？为什么误报成功？"
    _, _, data = _run(tmp_path, model, "--common-facts", sessions={"s1": _rich_session("s1", correction=text)})
    root = data / "cases"
    cases = indexed_cases(root)
    assert len([p for p in model.calls if p.startswith('{"instruction": "联合撰写')]) == 1
    if failure == "共同审核":
        assert not cases and not list(root.rglob("report.md"))
        assert len(list((data / "tracking").rglob("*-report.json"))) == 3
        return
    assert len([p for p in model.calls if p.startswith('{"role": "独立事实审核"')]) == 1
    assert len([p for p in model.calls if p.startswith("你是根因调查员")]) == 3
    assert {c["entry"]["focus"] for c in cases} == set(issues[1:] if failure == "单案归因" else issues)
    assert len({c["common_page"] for c in cases}) == 1
    assert len({c["step2"]["version"] for c in cases}) == 1
    eligible = {c["entry"]["focus"] for c in p2_eligible_cases(root)}
    assert eligible == {c["entry"]["focus"] for c in cases} - ({"误报成功"} if failure == "单案缺口" else set())
    for case in cases:
        focus = case["entry"]["focus"]
        assert [r["question"] for r in case["delivery"]["questions"]] == [focus]
        if failure == "单案缺口" and focus == "误报成功":
            assert case["root_cause"]["status"] == "partial"
        assert case["cause_review"]["focus"] == focus
        case["cause_review"]["focus"] = "另一问题"
        assert not _chain_intact(case)
    page, = (data / "common-facts").glob("*.md")
    assert all(q in page.read_text() for q in issues)
    page.write_text("被覆盖的事实页")
    assert not p2_eligible_cases(root)


def test_common_return_reopens_every_dependent_question(tmp_path):
    """共同依据受到质疑时，不能靠未被点名的案号沿用旧判断。两侧新证据通过整案审核后方可恢复。"""
    from collector.dossier import _chain_intact, p2_eligible_cases, return_case_to_p1

    class Dispute(FakeModel):
        resolved = False

        def facts(self, prompt):
            answer = super().facts(prompt)
            subjects = _json.loads(prompt)["subjects"]
            answer["resolved_returns"] = {k: self.resolved for s in subjects for k in s.get("returns", {})}
            return answer

        def chat(self, messages):
            response = super().chat(messages)
            if messages[-1]["content"].startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), issues=["写错版本", "漏记日志"]))
            return response

    model = Dispute()
    _, _, data = _run(tmp_path, model, "--common-facts",
                      sessions={"s1": _rich_session("s1", correction="为什么写错版本？为什么漏记日志？")})
    root = data / "cases"
    first, second = p2_eligible_cases(root)
    second["step2"]["accepted"][0]["reviewed_version"] = "旧版本"
    assert not _chain_intact(second)
    original = data / "common-facts" / (first["common_page"] + ".md")
    before = original.read_bytes()
    sources = [dict(scope="session", session_id="s1", start_line=n, end_line=n, terms=[term],
                    purpose="核对冲突原话") for n, term in [(3, "开始设计"), (9, "写错版本")]]
    key = return_case_to_p1(root, first["project"], first["case_id"], "许可", "是否适用", sources)
    assert not p2_eligible_cases(root)
    _run(tmp_path, model, "--common-facts")
    assert not p2_eligible_cases(root)
    model.resolved = True
    _run(tmp_path, model, "--common-facts", "--reanalyze")
    reopened = p2_eligible_cases(root)
    assert len(reopened) == 2
    assert all(key in c["common_returns"] and c["common_page"] != first["common_page"] for c in reopened)
    assert original.read_bytes() == before


def test_other_session_denial_reaches_common_reviewer_without_author_citation(tmp_path):
    """作者没引用的跨会话否定仍要到达独立审核。同目录的其他发言不自动成为本案裁决。"""
    class Multiple(FakeModel):
        def chat(self, messages):
            response = super().chat(messages)
            if messages[-1]["content"].startswith("根据追踪材料判断入口"):
                return _json.dumps(dict(_json.loads(response), issues=["写错版本", "漏记日志"]))
            return response

    model = Multiple()
    denial = "我没有允许把旧规则扩展到下次修改"
    later = _rich_session("s2", invoke=False)[2]
    later["message"]["content"] = denial
    later["timestamp"] = "2026-12-01T12:00:00Z"
    sessions = {"s1": _rich_session("s1", correction="为什么写错版本又漏记日志？"), "s2": [later]}
    _run(tmp_path, model, "--common-facts", sessions=sessions)
    review, = [_json.loads(p) for p in model.calls if p.startswith('{"role": "独立事实审核"')]
    extra, = [e for e in review["task"]["evidence"] if e.get("text") == denial]
    assert extra["kind"] == "user_statement" and extra["locator"] == "s2#L1"
    assert denial not in _json.dumps(review["full_answer"], ensure_ascii=False)
