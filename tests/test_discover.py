import json
from pathlib import Path
from collector.discover import correction_tier, collect_packets, judge_packets
from collector.extract import parse_session_file
from collector.llm import AnalysisCache
from conftest import make_session, add_user_typed, add_assistant

WD = Path("/Users/tester/project/proj-a")

from test_llm import OK_JSON

def test_correction_tier_precedence():
    assert correction_tier("你记录字节干啥？？愚蠢！！") == "severe"     # severe 压过 normal/！！
    assert correction_tier("不需要过度防御！！") == "high"
    assert correction_tier("什么叫复活？？") == "normal"
    assert correction_tier("进行模块设计") is None

def test_collect_packets_window(tmp_path):
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "q1", "name": "AskUserQuestion",
                       "input": {"questions": [{"question": "怎么改？", "header": "h",
                                                "options": [{"label": "A"}, {"label": "B"}]}]}}])
    from conftest import add_user_tool_result
    add_user_tool_result(p, "q1", 'Your questions have been answered: "怎么改？"="A"')
    add_assistant(p, [{"type": "text", "text": "你说得对，是我扩写过宽"}])
    add_assistant(p, [{"type": "tool_use", "id": "rd1", "name": "Read",
                       "input": {"file_path": "/w/.pev/r1/module/output/M1/m.md"}}])
    add_user_typed(p, "继续", ts="2026-11-28T12:00:00.000Z", line_uuid="u2")   # 窗口右界
    add_assistant(p, [{"type": "text", "text": "窗口外的回应"}])
    pkts = collect_packets(parse_session_file(p), p)
    assert len(pkts) == 1
    assert pkts[0]["severity"] == "high"
    assert "你说得对" in pkts[0]["replies"][0]
    assert pkts[0]["files"] == ["/w/.pev/r1/module/output/M1/m.md"]
    assert len(pkts[0]["asks"]) == 1 and pkts[0]["asks"][0]["payload"]["answers"]["怎么改？"] == "A"
    assert all("窗口外" not in r for r in pkts[0]["replies"])

def test_judge_established_filter(tmp_path):
    packets = [{"hash": "a", "session_id": "s1", "severity": "high", "text": "x"},
               {"hash": "b", "session_id": "s1", "severity": "normal", "text": "y"}]
    answers = {"a": OK_JSON,
               "b": json.dumps({"acknowledged": True, "is_defect": False}, ensure_ascii=False)}
    class C:
        def chat(self, m):
            return answers["a" if "不需要" in str(m) or "x" in str(m) else "b"]
    # 简化：按包文本路由
    class Router:
        def chat(self, m):
            body = m[-1]["content"]
            return answers["a"] if "x" in body else answers["b"]
    props = judge_packets(packets, Router(), AnalysisCache(tmp_path))
    assert [p["established"] for p in props] == [True, False]

def test_judge_respects_daily_token_limit(tmp_path):
    from collector.llm import UsageTracker
    packets = [{"hash": "q1", "session_id": "s1", "severity": "high", "text": "a"},
               {"hash": "q2", "session_id": "s1", "severity": "high", "text": "b"}]
    class C:
        def __init__(self): self.calls = 0
        def chat(self, m):
            self.calls += 1
            return OK_JSON
    c = C()
    usage = UsageTracker(tmp_path)
    usage.record_tokens(5_000_000)                              # 已达当日上限
    props = judge_packets(packets, c, AnalysisCache(tmp_path),
                          usage=usage, token_limit=5_000_000)
    assert c.calls == 0                                          # 一律不再调用
    assert [p["established"] for p in props] == [False, False]
    assert "token" in str(props[0]["response"]) and "限额" in str(props[0]["response"])

def test_collect_packets_feeds_phase_outputs(tmp_path):
    # 会话提到 module 阶段路径；快照里有该阶段 output 文档 → 包内应带行号化内容
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！", line_uuid="u1")
    add_assistant(p, [{"type": "text", "text": "你说得对"}])
    with p.open("a") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": "2026-11-28T11:01:00.000Z",
                            "message": {"role": "assistant", "content": [
                                {"type": "text", "text": "见 .pev/r1/module/output/M1/m.md"}]}},
                           ensure_ascii=False) + "\n")
    art = tmp_path / "art" / "proj-a"
    doc = art / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("第1行\n第2行 错误产出\n第3行\n", encoding="utf-8")
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a")
    assert len(pkts) == 1
    fc = {x["path"]: x["content"] for x in pkts[0]["file_contents"]}
    assert ".pev/r1/module/output/M1/m.md" in fc
    assert "2|" in fc[".pev/r1/module/output/M1/m.md"]      # 带行号

def test_phase_outputs_prefer_frequent_key(tmp_path):
    # module 提 3 次、api 提 1 次；cap=1 时必须取 module 的文件（频次优先）
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！", line_uuid="u1")
    with p.open("a") as f:
        for _ in range(3):
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "改 .pev/r1/module/output/M1/m.md"}]}},
                               ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "也看 .pev/r1/api/output/C1/c.md"}]}},
                           ensure_ascii=False) + "\n")
    art = tmp_path / "art" / "proj-a"
    for rel in (".pev/r1/module/output/M1/m.md", ".pev/r1/api/output/C1/c.md"):
        d = art / rel; d.parent.mkdir(parents=True); d.write_text("x\n", encoding="utf-8")
    from collector.discover import _phase_outputs
    got = _phase_outputs(p, tmp_path / "art", "proj-a", max_files=1)
    assert [x["path"] for x in got] == [".pev/r1/module/output/M1/m.md"]

def test_phase_outputs_fallback_across_projects(tmp_path):
    # 本档（proj-b）无快照，回落到其他档找到同名阶段
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！", line_uuid="u1")
    with p.open("a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "审 .pev/r1/module/output/M1/m.md"}]}},
                           ensure_ascii=False) + "\n")
    d = tmp_path / "art" / "proj-a" / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    d.parent.mkdir(parents=True); d.write_text("第1行\n", encoding="utf-8")
    from collector.discover import _phase_outputs
    got = _phase_outputs(p, tmp_path / "art", "proj-b")          # proj-b 无快照
    assert [x["path"] for x in got] == [".pev/r1/module/output/M1/m.md"]
