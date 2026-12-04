import subprocess
from pathlib import Path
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
    (targets / "bad.yaml").write_text("skill: bad\n")             # 缺 install
    rc = main(["collect", "--skill", "bad", "--projects-root", str(tmp_path),
               "--targets-dir", str(targets), "--data-dir", str(tmp_path / "d")])
    assert rc == 1 and "install" in capsys.readouterr().err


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


# ---- Task 9: distill ----
import json as _json
from collector.llm import DeepSeekClient

OK_JSON = _json.dumps({"acknowledged": True, "is_defect": True, "severity": "high",
                       "summary": "s", "anchors": [], "verdict_quotes": []})

def _seed(data_dir, cfg=True, text="不需要过度防御！！"):
    arch = data_dir / "archive" / "proj-a"; arch.mkdir(parents=True)
    (arch / "s1.jsonl").write_text("".join(_json.dumps(l, ensure_ascii=False) + "\n" for l in [
        {"type": "meta", "mode": "primary", "sessionId": "s1"},
        {"type": "user", "timestamp": "2026-11-28T10:00:00.000Z",
         "cwd": "/Users/tester/project/proj-a", "uuid": "u1", "origin": {"kind": "human"},
         "message": {"role": "user", "content": text}}]))
    art = data_dir / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "iterations"
    art.mkdir(parents=True)
    (art / "01-artifact.json").write_text(_json.dumps({"decisions": []}))
    if cfg:
        (data_dir.parent / "config.yaml").write_text(
            "llm:\n  api_key: test-key\n  model: deepseek-chat\n  daily_token_limit: 5000000\n")

def test_distill_writes_dossier_and_idempotent(tmp_path, capsys, monkeypatch):
    targets, data, cfg_file = tmp_path / "t", tmp_path / "d", tmp_path / "config.yaml"
    write_card(targets, workdirs=["/Users/tester/project/proj-a"])
    _seed(data)
    calls = {"n": 0}
    def fake_chat(self, msgs):
        calls["n"] += 1
        return OK_JSON
    monkeypatch.setattr(DeepSeekClient, "chat", fake_chat)
    rc = main(["distill", "--skill", "test-skill", "--targets-dir", str(targets),
               "--data-dir", str(data), "--config", str(cfg_file)])
    out = capsys.readouterr().out
    assert rc == 0 and "立案 1" in out and "LLM 调用 1 次" in out
    assert "当日已用 0/5000000" in out
    cases_dir = data / "cases" / "proj-a"
    (case_dir,) = list(cases_dir.iterdir())
    assert sorted(x.name for x in case_dir.iterdir()) == [
        "behavior.md", "discovery.md", "intent.md", "scenario.md", "verdict.md"]
    before = {p.name: p.read_bytes() for p in case_dir.iterdir()}
    rc2 = main(["distill", "--skill", "test-skill", "--targets-dir", str(targets),
                "--data-dir", str(data), "--config", str(cfg_file)])
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "LLM 调用 0 次" in out2 and "事件新增 0" in out2
    assert {p.name: p.read_bytes() for p in case_dir.iterdir()} == before


def _distill_args(targets, data, cfg_file, *extra):
    return ["distill", "--skill", "test-skill", "--targets-dir", str(targets),
            "--data-dir", str(data), "--config", str(cfg_file), *extra]


def test_distill_selects_documents_and_reuses_both_caches(tmp_path, capsys, monkeypatch):
    # 防倒退：CLI 若不传选材客户端/缓存，或 --reanalyze 误清选材缓存，这里会多发请求。
    targets, data, cfg_file = tmp_path / "t", tmp_path / "d", tmp_path / "config.yaml"
    write_card(targets, workdirs=["/Users/tester/project/proj-a"])
    _seed(data, text="M1 M2 M3 M4 都很蠢！！")
    for mid in ("M1", "M2", "M3", "M4"):
        doc = data / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        doc.parent.mkdir(parents=True)
        doc.write_text(f"# {mid}\n正文\n")

    prompts = []
    def fake_chat(self, msgs):
        prompt = msgs[-1]["content"]
        prompts.append(prompt)
        if "的选材员" in prompt:
            return _json.dumps({"selected": [".pev/r1/module/output/M2/m.md"],
                                "reason": "与质疑直接相关"}, ensure_ascii=False)
        return OK_JSON
    monkeypatch.setattr(DeepSeekClient, "chat", fake_chat)

    rc = main(_distill_args(targets, data, cfg_file))
    out = capsys.readouterr().out
    assert rc == 0
    assert "LLM 调用 2 次（选材 1 次，分析 1 次" in out
    assert len(prompts) == 2
    case_dir = next((data / "cases" / "proj-a").iterdir())
    behavior = (case_dir / "behavior.md").read_text()
    assert "定位结果：选材" in behavior and "与质疑直接相关" in behavior

    rc = main(_distill_args(targets, data, cfg_file))
    out = capsys.readouterr().out
    assert rc == 0 and "LLM 调用 0 次" in out
    assert "缓存命中：选材 1 次，分析 1 次" in out
    assert len(prompts) == 2

    rc = main(_distill_args(targets, data, cfg_file, "--reanalyze"))
    out = capsys.readouterr().out
    assert rc == 0 and "LLM 调用 1 次（选材 0 次，分析 1 次" in out
    assert "缓存命中：选材 1 次，分析 0 次" in out
    assert len(prompts) == 3


def test_distill_reports_new_analysis_when_selected_content_changes(tmp_path, capsys, monkeypatch):
    # 防倒退：同一条纠偏的文档正文变了，不能仅因 packet hash 不变就报告缓存命中。
    targets, data, cfg_file = tmp_path / "t", tmp_path / "d", tmp_path / "config.yaml"
    write_card(targets, workdirs=["/Users/tester/project/proj-a"])
    _seed(data, text="不需要过度防御！！ .pev/r1/module/output/M1/m.md 这里写错了")
    doc = data / "artifacts" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# M1\n旧正文\n")

    calls = {"n": 0}
    def fake_chat(self, msgs):
        calls["n"] += 1
        return OK_JSON
    monkeypatch.setattr(DeepSeekClient, "chat", fake_chat)

    assert main(_distill_args(targets, data, cfg_file)) == 0
    capsys.readouterr()
    doc.write_text("# M1\n新正文——必须重新分析\n")
    assert main(_distill_args(targets, data, cfg_file)) == 0
    out = capsys.readouterr().out
    assert calls["n"] == 2
    assert "LLM 调用 1 次（选材 0 次，分析 1 次" in out
    assert "缓存命中：选材 0 次，分析 0 次" in out

def test_distill_without_llm_config_fails(tmp_path, capsys):
    targets, data = tmp_path / "t", tmp_path / "d"
    write_card(targets, workdirs=["/Users/tester/project/proj-a"])
    _seed(data, cfg=False)
    rc = main(["distill", "--skill", "test-skill", "--targets-dir", str(targets),
               "--data-dir", str(data), "--config", str(tmp_path / "config.yaml")])
    assert rc == 1 and "DEEPSEEK_API_KEY" in capsys.readouterr().err
