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
    assert "LLM 调用 3 次（选材 0 次，分析 1 次，并案 0 次，根因调查 2 次" in out
    assert "当日已用 0/5000000" in out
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
    assert "缓存命中：选材 0 次，分析 1 次，并案 0 次，根因调查 2 次" in out2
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
    assert rc2 == 0 and "LLM 调用 3 次（选材 0 次，分析 1 次，并案 0 次，根因调查 2 次" in out2
    text_now = report.read_text(encoding="utf-8")
    assert "新正文——必须重新分析" in text_now and "旧正文" not in text_now


def test_distill_no_defect_no_case(tmp_path, capsys):
    # 只有验收和夸赞、没有缺陷：不建立问题案，也不调用模型
    lines = [{"type": "meta", "mode": "primary", "sessionId": "s1"},
             {"type": "user", "timestamp": "2026-11-28T10:56:00.000Z", "cwd": WD, "uuid": "u1",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "开始设计"}},
             {"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": WD, "uuid": "u2",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "done"}},
             {"type": "user", "timestamp": "2026-11-28T11:10:00.000Z", "cwd": WD, "uuid": "u3",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "很好，这样比较好"}}]
    rc, out, data = _run(tmp_path, FakeModel(), capsys=capsys, sessions={"s1": lines})
    assert rc == 0 and "立案 0 案" in out and "LLM 调用 0 次" in out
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
    assert rc == 0 and "LLM 调用 0 次" in out and "根因调查 2 次" in out.split("缓存命中")[1]
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    assert _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))["root_cause"]["status"] == "located"


def test_distill_investigation_blocked_by_limit_leaves_unresolved_case(tmp_path, capsys):
    # 没有调查缓存又超当日限额：案卷照常保留，状态未定位，补证清单写明原因
    sessions = {"s1": _rich_session("s1")}
    rc, out, data = _run(tmp_path, FakeModel(investigation="不是 JSON"), capsys=capsys, sessions=sessions)
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    from collector.llm import UsageTracker
    UsageTracker(tmp_path / "d").record_tokens(5_000_000)
    rc2, out2, _ = _run(tmp_path, FakeModel(), capsys=capsys)
    assert rc2 == 0 and "LLM 调用 0 次" in out2
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["root_cause"]["status"] == "unresolved"
    assert "根因调查没有执行" in (case_dir / "report.md").read_text(encoding="utf-8")


def _with_doc(base, sessions):
    write_card(base / "t", workdirs=[WD], artifacts=".pev")
    _seed(base / "d", sessions)
    doc = base / "d" / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n| 全面禁令行 |\n")


ANCHORED = _json.dumps({"acknowledged": True, "is_defect": True, "severity": "high", "summary": "s",
                        "anchors": [{"file": ".pev/r1/module/output/M1/m.md", "line": 2, "note": "全面禁令行"}],
                        "verdict_quotes": []})


def test_distill_merges_same_problem_across_sessions_with_evidence(tmp_path, capsys):
    # 两个会话质疑同一处错误产出（都定位到同一行）、且都提到同一产物阶段：
    # 模型凭两侧共有的这处错误产出确认后才并成一案
    text = "M1 这里写错了！！ .pev/r1/module/output/M1/m.md"
    sessions = {"s1": _rich_session("s1", correction=text), "s2": _rich_session("s2", correction=text)}
    _with_doc(tmp_path, sessions)
    model = FakeModel(analysis=ANCHORED)
    rc, out, data = _run(tmp_path, model, capsys=capsys)
    assert rc == 0 and "并案 1 次" in out and "立案 1 案" in out
    (case_dir,) = (data / "cases" / "proj-a").iterdir()
    case = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["sessions"] == ["s1", "s2"] and len(case["merge_evidence_ids"]) == 1

    # 模型拿不出两侧共有的证据：候选信号不能单独决定并案，各自成案
    other = tmp_path / "again"
    _with_doc(other, sessions)
    rc, out, _ = _run(other, FakeModel(merge_same_problem=False, analysis=ANCHORED), capsys=capsys)
    assert rc == 0 and "立案 2 案" in out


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
    assert rc == 0 and "LLM 调用 4 次（选材 1 次，分析 1 次，并案 0 次，根因调查 2 次" in out
    rc, out, _ = _run(tmp_path, model, capsys=capsys)
    assert "LLM 调用 0 次" in out and "缓存命中：选材 1 次，分析 1 次，并案 0 次，根因调查 2 次" in out
    rc, out, _ = _run(tmp_path, model, "--reanalyze", capsys=capsys)
    assert rc == 0 and "LLM 调用 3 次（选材 0 次，分析 1 次，并案 0 次，根因调查 2 次" in out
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
    assert case["root_cause"]["status"] == "located" and "可进入 P2 0 案" in out
    assert "未标定" in (case_dir / "report.md").read_text(encoding="utf-8")


def test_group_rules_and_fingerprint_come_from_the_same_session():
    # 事发会话没有规则、改用组内别的会话的规则时，版本指纹也必须是那个会话的，不能两个会话各取一半
    from collector.cli import _group_rules
    seed_fp, other_fp = {"tier": 3, "value": "seed"}, {"tier": 2, "value": "other"}
    group = {"session_ids": ["a", "b"]}
    assert _group_rules(group, {"a": ["R"], "b": ["S"]}, {"a": seed_fp, "b": other_fp}) == (["R"], seed_fp)
    assert _group_rules(group, {"a": [], "b": ["S"]}, {"a": seed_fp, "b": other_fp}) == (["S"], other_fp)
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
    card = Card(skill="test-skill")
    other = {"kind": "skill.invoke", "session_id": "other", "payload": {
        "skill": card.skill, "text": f"Base directory for this skill: {repo}\n\n其他会话规则"}}
    start = {"kind": "session.start", "payload": {"first_ts": "2026-12-01T00:00:00Z"}}

    fp, rules = _session_rules(card, [start], [other])
    assert fp["tier"] == 2 and [r["path"] for r in rules] == ["SKILL.md"]     # 安装目录本身是仓库根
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
            if needs_validation and "【已有定位】" in prompt and "上一份回答缺少" not in prompt:
                self.calls.append(prompt)
                return _json.dumps({"root_cause": {"status": "partial", "missing_evidence": ["上游字段待查"]}})
            if "【已有定位】" in prompt:
                self.calls.append(prompt)
                return _json.dumps({"searches": [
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
