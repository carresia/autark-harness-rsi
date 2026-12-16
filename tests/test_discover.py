import json
import os
import subprocess
import sys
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
            return answers["a"] if "\nx\n" in body else answers["b"]
    props = judge_packets(packets, Router(), AnalysisCache(tmp_path), legacy_cli=True)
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
    assert [p["entry"]["text"] for p in props] == ["a", "b"]
    assert all(p["tracking_status"] == "pending" for p in props)
    assert "token" in str(props[0]["response"]) and "限额" in str(props[0]["response"])

def test_collect_packets_literal_path_found_without_calling_model(tmp_path):
    # 用户原话里直接给了文件路径 → 确定性命中，不调用选材模型（candidate <= budget）
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！ .pev/r1/module/output/M1/m.md 这里写错了", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    doc = art / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("第1行\n第2行 错误产出\n第3行\n", encoding="utf-8")

    class ShouldNotBeCalled:
        def chat(self, messages):
            raise AssertionError("确定性命中时不应调用选材模型")

    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a", select_client=ShouldNotBeCalled())
    assert len(pkts) == 1
    fc = {x["path"]: x["content"] for x in pkts[0]["file_contents"]}
    assert ".pev/r1/module/output/M1/m.md" in fc
    assert "2|" in fc[".pev/r1/module/output/M1/m.md"]      # 带行号，未截断
    assert pkts[0]["evidence"]["status"] == "确定性"


def test_collect_packets_quote_locates_doc_line(tmp_path):
    # 用户原话用引号逐字引用文档某一行 → 按引文定位，记录命中行号
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, '用户说"这是用户明确接受的代价" - 错误！', line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    doc = art / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("第1行\n这是用户明确接受的代价\n第3行\n", encoding="utf-8")
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a")
    assert len(pkts) == 1
    ev = pkts[0]["evidence"]
    assert ev["status"] == "确定性"
    assert ev["quote_hits"][0]["path"] == ".pev/r1/module/output/M1/m.md"
    assert ev["quote_hits"][0]["line"] == 2


def test_collect_packets_product_id_locates_dir(tmp_path):
    # 用户原话点了产物编号 M1 → 命中该编号目录下的文档
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 这个设计很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    doc = art / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("第1行\n", encoding="utf-8")
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a")
    fc = {x["path"] for x in pkts[0]["file_contents"]}
    assert ".pev/r1/module/output/M1/m.md" in fc




def test_same_relative_path_in_two_projects_keeps_distinct_content(tmp_path):
    # 防倒退：跨档候选不能因相对路径相同而互相覆盖，否则会把别项目正文喂给本案。
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 这个设计很蠢！！", line_uuid="u1")
    art = tmp_path / "art"
    rel = ".pev/r1/module/output/M1/m.md"
    for project, body in (("proj-a", "当前项目正文"), ("proj-b", "其他项目正文")):
        doc = art / project / rel
        doc.parent.mkdir(parents=True)
        doc.write_text(body + "\n")
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=art, project="proj-a")
    contents = {x["path"]: x["content"] for x in pkts[0]["file_contents"]}
    assert contents[rel] == "1|当前项目正文"
    assert contents[f"proj-b/{rel}"] == "1|其他项目正文"

def test_product_ids_adjacent_to_chinese_are_extracted():
    # 防倒退：Unicode \b 把中文和 ASCII 字母都当字字符，"把M1改了"会漏掉 M1。
    from collector.discover import _extract_product_ids
    assert _extract_product_ids("把M1改了；这个M2设计很蠢；XM3 与 M4-C2") == ["M1", "M2", "M4"]

def test_collect_packets_over_budget_calls_select_model(tmp_path):
    # 确定性候选超过名额 → 调选材模型，只接受模型选中且在候选内的路径
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        d = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        d.parent.mkdir(parents=True)
        d.write_text(f"# {mid}\n正文\n", encoding="utf-8")

    class FakeSelect:
        def __init__(self):
            self.calls = 0
        def chat(self, messages):
            self.calls += 1
            return json.dumps({"selected": [".pev/r1/module/output/M2/m.md"],
                               "reason": "测试选材"}, ensure_ascii=False)

    sel = FakeSelect()
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a", doc_budget=2, select_client=sel)
    assert sel.calls == 1
    fc = {x["path"] for x in pkts[0]["file_contents"]}
    assert fc == {".pev/r1/module/output/M2/m.md"}
    ev = pkts[0]["evidence"]
    assert ev["status"] == "选材"
    assert ev["select_reason"] == "测试选材"
    assert ev["selected"] == [".pev/r1/module/output/M2/m.md"]
    assert set(ev["candidates"]) == {".pev/r1/module/output/M1/m.md",
                                     ".pev/r1/module/output/M2/m.md",
                                     ".pev/r1/module/output/M3/m.md"}
    assert set(ev["unselected"]) == {".pev/r1/module/output/M1/m.md",
                                     ".pev/r1/module/output/M3/m.md"}



def test_duplicate_selected_paths_do_not_consume_budget(tmp_path):
    # 防倒退：["M2", "M2", "M1"] 在名额 2 下应选 M2+M1，而不是把 M2 喂两遍。
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        doc = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        doc.parent.mkdir(parents=True)
        doc.write_text(f"# {mid}\n")

    class DuplicateSelect:
        def chat(self, messages):
            return json.dumps({"selected": [
                ".pev/r1/module/output/M2/m.md", ".pev/r1/module/output/M2/m.md",
                ".pev/r1/module/output/M1/m.md"], "reason": "重复返回"})

    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                           project="proj-a", doc_budget=2, select_client=DuplicateSelect())
    assert [x["path"] for x in pkts[0]["file_contents"]] == [
        ".pev/r1/module/output/M2/m.md", ".pev/r1/module/output/M1/m.md"]

def test_collect_packets_select_rejects_path_outside_candidates(tmp_path):
    # 选材模型编造候选外的路径 → 丢弃并记录，不进入 file_contents
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        d = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        d.parent.mkdir(parents=True)
        d.write_text(f"# {mid}\n正文\n", encoding="utf-8")

    class FabricatingSelect:
        def chat(self, messages):
            return json.dumps({"selected": [".pev/r1/module/output/M9/fake.md"],
                               "reason": "编造"}, ensure_ascii=False)

    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a", doc_budget=2,
                                   select_client=FabricatingSelect())
    assert pkts[0]["file_contents"] == []
    assert pkts[0]["evidence"]["status"] == "关联不确定"
    assert pkts[0]["evidence"]["select_rejected"] == [".pev/r1/module/output/M9/fake.md"]



def test_non_string_selection_degrades_without_crashing_evidence_report(tmp_path):
    # 防倒退：模型返回 [null] 时不能进入 join() 让整次 distill 崩溃。
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        doc = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        doc.parent.mkdir(parents=True)
        doc.write_text(f"# {mid}\n")

    class BadSelect:
        def chat(self, messages):
            return json.dumps({"selected": [None], "reason": "bad"})

    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                           project="proj-a", doc_budget=2, select_client=BadSelect())
    evidence = pkts[0]["evidence"]
    assert evidence["status"] == "关联不确定"
    assert evidence["select_rejected"] == []
    from collector.dossier import _selection_lines
    assert "选材调用失败" in "\n".join(_selection_lines(evidence))

def test_collect_packets_no_candidate_marks_uncertain(tmp_path):
    # 用户原话无字面线索，会话也没提过任何 .pev 阶段 → 关联不确定，不调模型
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "这个怎么这么复杂？？", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    art.mkdir(parents=True)

    class ShouldNotBeCalled:
        def chat(self, messages):
            raise AssertionError("无候选时不应调用选材模型")

    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                                   project="proj-a", select_client=ShouldNotBeCalled())
    assert pkts[0]["file_contents"] == []
    assert pkts[0]["evidence"]["status"] == "关联不确定"



def test_phase_docs_order_is_stable_across_processes(tmp_path):
    # 防倒退：set 遍历顺序若进入选材缓存键，相同材料跨进程会重复调用模型。
    p = make_session(tmp_path, WD, "sid00001")
    add_assistant(p, [{"type": "text", "text": "先看 .pev/r1/module/output/M1/m.md"}])
    add_assistant(p, [{"type": "text", "text": "再看 .pev/r1/arch/output/A1/a.md"}],
                  ts="2026-11-28T11:06:00.000Z")
    art = tmp_path / "art"
    for rel in (".pev/r1/module/output/M1/m.md", ".pev/r1/arch/output/A1/a.md"):
        doc = art / "proj-a" / rel
        doc.parent.mkdir(parents=True)
        doc.write_text("正文\n")

    script = """
import json, sys
from pathlib import Path
from collector.discover import _session_phase_docs
root = Path(sys.argv[2])
docs = _session_phase_docs(Path(sys.argv[1]), root, "proj-a")
print(json.dumps([str(d.relative_to(root / "proj-a")) for d in docs]))
"""
    outputs = []
    for seed in ("1", "2"):
        env = os.environ.copy()
        env["PYTHONHASHSEED"] = seed
        run = subprocess.run([sys.executable, "-c", script, str(p), str(art)],
                             cwd=Path(__file__).resolve().parent.parent,
                             env=env, capture_output=True, text=True, check=True)
        outputs.append(json.loads(run.stdout))
    expected = [[".pev/r1/arch/output/A1/a.md", ".pev/r1/module/output/M1/m.md"]]
    assert outputs == expected * 2

def test_prior_behavior_skips_back_to_round_with_tool_use(tmp_path):
    # 紧邻的上一回合只有纯文本、无工具调用 → 往前回看，取到有 Write 的那个回合
    from collector.discover import _prior_behavior
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "第一句", ts="2026-11-28T11:00:00.000Z", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "w1", "name": "Write",
                       "input": {"file_path": "/tmp/render.py"}}],
                 ts="2026-11-28T11:01:00.000Z")
    add_user_typed(p, "继续", ts="2026-11-28T11:02:00.000Z", line_uuid="u2")
    add_assistant(p, [{"type": "text", "text": "纯文本回应，无工具调用"}],
                 ts="2026-11-28T11:03:00.000Z")
    add_user_typed(p, "不需要过度防御！！", ts="2026-11-28T11:04:00.000Z", line_uuid="u3")
    events = parse_session_file(p)
    typed_lines = sorted(e["payload"]["line_no"] for e in events if e["kind"] == "user.typed")
    corr_line = next(e["payload"]["line_no"] for e in events if e["kind"] == "user.correction")
    text, note = _prior_behavior(p, typed_lines, corr_line)
    assert "Write /tmp/render.py" in text
    assert "纯文本回应" in text


def test_prior_behavior_empty_when_first_message(tmp_path):
    # 纠偏是会话第一条发言 → 行为记录为空，不报错
    from collector.discover import _prior_behavior
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "不需要过度防御！！", ts="2026-11-28T11:00:00.000Z", line_uuid="u1")
    events = parse_session_file(p)
    typed_lines = sorted(e["payload"]["line_no"] for e in events if e["kind"] == "user.typed")
    corr_line = next(e["payload"]["line_no"] for e in events if e["kind"] == "user.correction")
    text, note = _prior_behavior(p, typed_lines, corr_line)
    assert text == "" and "首条发言" in note


def test_select_call_blocked_by_daily_token_limit(tmp_path):
    # 选材调用遵守与分析调用相同的当日限额：已超限时不发请求，标"关联不确定"并记录原因
    from collector.llm import UsageTracker
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        d = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        d.parent.mkdir(parents=True)
        d.write_text(f"# {mid}\n正文\n", encoding="utf-8")

    class ShouldNotBeCalled:
        def chat(self, messages):
            raise AssertionError("已超当日限额时不应调用选材模型")

    usage = UsageTracker(tmp_path / "usage-dir")
    usage.record_tokens(5_000_000)
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                           project="proj-a", doc_budget=2,
                           select_client=ShouldNotBeCalled(),
                           usage=usage, token_limit=5_000_000)
    assert pkts[0]["file_contents"] == []
    ev = pkts[0]["evidence"]
    assert ev["status"] == "关联不确定"
    assert "限额" in ev["select_reason"]


def test_select_call_cache_hit_ignores_token_limit(tmp_path):
    # 选材结果已缓存过 → 即使当日已超限也直接读缓存，不算"未命中"、不拦截
    from collector.llm import AnalysisCache, UsageTracker
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 M2 M3 都很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    for mid in ("M1", "M2", "M3"):
        d = art / ".pev" / "r1" / "module" / "output" / mid / "m.md"
        d.parent.mkdir(parents=True)
        d.write_text(f"# {mid}\n正文\n", encoding="utf-8")

    select_cache = AnalysisCache(tmp_path, filename="select-cache.jsonl")
    # 先用未超限的 usage 跑一次，把选材结果写入缓存
    class FakeSelect:
        def chat(self, messages):
            return json.dumps({"selected": [".pev/r1/module/output/M2/m.md"],
                               "reason": "测试选材"}, ensure_ascii=False)
    collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                    project="proj-a", doc_budget=2, select_client=FakeSelect(),
                    select_cache=select_cache)

    # 再用已超限的 usage 跑一次，同样材料应该直接读缓存，不报错不拦截
    class ShouldNotBeCalled:
        def chat(self, messages):
            raise AssertionError("缓存命中时不应再次调用")
    usage = UsageTracker(tmp_path / "usage-dir-2")
    usage.record_tokens(5_000_000)
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                           project="proj-a", doc_budget=2,
                           select_client=ShouldNotBeCalled(), select_cache=select_cache,
                           usage=usage, token_limit=5_000_000)
    fc = {x["path"] for x in pkts[0]["file_contents"]}
    assert fc == {".pev/r1/module/output/M2/m.md"}
    assert pkts[0]["evidence"]["status"] == "选材"


def test_analysis_cache_invalidates_when_prompt_content_changes(tmp_path):
    # 拍板点 4：缓存键含实际提示词指纹——材料变了自动失效，材料不变零调用
    from collector.llm import AnalysisCache
    cache = AnalysisCache(tmp_path)
    cache.put("h1", {"acknowledged": True}, prompt="旧材料")
    assert cache.get("h1", prompt="旧材料") == {"acknowledged": True}
    assert cache.get("h1", prompt="新材料——文档选取变了") is None   # 材料变化 → 未命中


def test_candidate_docs_come_only_from_declared_artifact_root(tmp_path):
    # 产物候选范围取自根目录声明（对象卡 artifacts 或 skill 说明书）：声明 docs 就只在 docs 之下找，
    # 不再写死 .pev
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "M1 这个设计很蠢！！", line_uuid="u1")
    art = tmp_path / "art" / "proj-a"
    under = art / "docs" / "r1" / "module" / "output" / "M1" / "m.md"
    under.parent.mkdir(parents=True)
    under.write_text("声明根目录下的正文\n")
    stray = art / ".pev" / "r1" / "module" / "output" / "M1" / "m.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("声明之外的正文\n")
    pkts = collect_packets(parse_session_file(p), p, artifacts_root=tmp_path / "art",
                           project="proj-a", artifact_root="docs/")
    assert [x["content"] for x in pkts[0]["file_contents"]] == ["1|声明根目录下的正文"]
    assert pkts[0]["artifact_root"] == "docs"


def test_long_behavior_keeps_only_the_tail_as_evidence(tmp_path):
    # 质疑之前的行为超过 12,000 字符：提示词只留末尾，证据目录也只收保留下来的那一段（离质疑最近的
    # 行为），并在说明里记下省略量——一次上百个工具调用的回合不能把案卷和后续提示词撑爆
    from conftest import add_user_tool_result
    from collector.evidence import build_packet_evidence
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "开始", line_uuid="u1")
    for n in range(80):
        ts = f"2026-11-28T11:{n // 60:02d}:{n % 60:02d}.000Z"
        add_assistant(p, [{"type": "tool_use", "id": f"b{n}", "name": "Bash",
                           "input": {"command": f"step {n} " + "x" * 200}}], ts=ts)
        add_user_tool_result(p, f"b{n}", f"result {n} " + "y" * 150, ts=ts)
    add_user_typed(p, "为什么这么复杂？？", line_uuid="u2")
    events = parse_session_file(p)
    (pkt,) = collect_packets(events, p)
    uses = [e for e in pkt["behavior_events"] if e["kind"] == "tool_use"]
    assert 0 < len(uses) < 80
    assert "省略前" in pkt["behavior_note"]
    assert uses[-1]["input"]["command"].startswith("step 79")     # 保留的是离质疑最近的那一段
    assert len(pkt["behavior_text"]) <= 12_000
    items = build_packet_evidence(pkt, events, [], None)
    assert len([i for i in items if i["kind"] == "generation_action"]) == len(uses)


def test_earlier_ask_answers_are_kept_apart_from_the_analysis_prompt(tmp_path):
    # 纠偏之前的选项问答存进 earlier_asks：缺陷分析的材料不变（缓存不失效），证据目录能用上它
    from conftest import add_user_tool_result
    from collector.discover import render_prompt
    p = make_session(tmp_path, WD, "sid00001")
    add_user_typed(p, "进行设计", line_uuid="u1")
    add_assistant(p, [{"type": "tool_use", "id": "q0", "name": "AskUserQuestion", "input": {"questions": [
        {"question": "设计深度？", "header": "h", "options": [{"label": "详细"}, {"label": "概要"}]}]}}])
    add_user_tool_result(p, "q0", 'The user answered: "设计深度？"="概要"')
    add_assistant(p, [{"type": "text", "text": "已按概要完成设计"}])
    add_user_typed(p, "为什么写成了详细设计？？", line_uuid="u2")
    (pkt,) = collect_packets(parse_session_file(p), p)
    assert [a["payload"]["answers"] for a in pkt["earlier_asks"]] == [{"设计深度？": "概要"}]
    without = {k: v for k, v in pkt.items() if k != "earlier_asks"}
    assert pkt["asks"] == [] and render_prompt(pkt) == render_prompt(without)     # 分析提示词一字不差


def test_ordinary_question_enters_candidate_analysis(tmp_path):
    question = "请问 .pev/notes.md 中的两种颜色各表示哪一类记录"
    path = make_session(tmp_path, WD, "question")
    add_user_typed(path, question, line_uuid="entry")
    events = parse_session_file(path)
    assert [e["payload"]["text"] for e in events if e["kind"] == "user.typed"] == [question]
    assert correction_tier(question) is None
    packet, = collect_packets(events, path)
    assert packet["text"] == question
    from test_llm import FakeClient
    client = FakeClient("{}")
    proposal, = judge_packets([packet], client, AnalysisCache(tmp_path))
    assert proposal["hash"] == packet["hash"] and client.calls == 1


import pytest


def candidate_packet(tmp_path, reply="是我把颜色写反了"):
    path = make_session(tmp_path, WD, "question")
    add_user_typed(path, "请问 .pev/notes.md 中的两种颜色各表示哪一类记录", line_uuid="entry")
    if reply:
        add_assistant(path, [{"type": "text", "text": reply}])
    doc = tmp_path / "art" / "proj-a" / ".pev" / "notes.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("蓝色标签\n绿色标签\n")
    packet, = collect_packets(parse_session_file(path), path, artifacts_root=tmp_path / "art",
                              project="proj-a")
    return packet


BLUE = {"name": "蓝色", "terms": ["蓝色标签"], "file": ".pev/notes.md", "line": 1}
GREEN = {"name": "绿色", "regex": "绿.标签", "file": ".pev/notes.md", "line": 2}


@pytest.mark.parametrize("change,reason", [
    ({}, None), ({"file": "other.md"}, "未选中"), ({"line": 8}, "越界"),
    ({"line": 1}, "未命中"), ({"regex": "["}, "非法正则")])
def test_things_keep_each_candidate_or_its_failure(tmp_path, change, reason):
    from test_llm import FakeClient
    packet = candidate_packet(tmp_path)
    other = dict(GREEN, **change)
    client = FakeClient(json.dumps({"things": [BLUE, other]}))
    proposal, = judge_packets([packet], client, AnalysisCache(tmp_path))
    assert client.calls == 1
    assert proposal["things"] == ([BLUE] if reason else [BLUE, GREEN])
    assert proposal["entry"]["text"] == packet["text"]
    if reason:
        assert proposal["thing_errors"] == [{"thing": other, "reason": reason}]


@pytest.mark.parametrize("reply", ["是我写反了", "我的记录正确", None])
@pytest.mark.parametrize("verdict,body", [
    ("defect", "要求蓝色表示完成，产物将蓝色标为未开始"),
    ("explained", "要求蓝色表示完成，产物也将蓝色标为完成"),
    ("pending", "产物标为完成，需求中缺少颜色定义")])
def test_tracking_decision_uses_supplied_evidence(tmp_path, reply, verdict, body):
    packet = candidate_packet(tmp_path, reply)
    evidence = [{"id": "record", "text": body}]
    class Model:
        def chat(self, messages):
            prompt = messages[-1]["content"]
            if body in prompt:
                return json.dumps({"decision": verdict, "refs": ["record"]})
            return json.dumps({"things": [BLUE], "acknowledged": reply == "是我写反了"})
    result, = judge_packets([packet], Model(), AnalysisCache(tmp_path),
                            tracking_evidence={packet["hash"]: evidence})
    assert result["tracking_status"] == verdict
    assert result["established"] is (verdict == "defect")
    assert result["tracking_basis"] == evidence


@pytest.mark.parametrize("things", [{}, {"things": []}])
def test_established_entry_survives_old_cache_and_empty_things(tmp_path, things):
    packet = candidate_packet(tmp_path)
    cache = AnalysisCache(tmp_path)
    from collector.discover import render_prompt
    prompt = render_prompt(packet)
    old_prompt = "\n".join(line for line in prompt.split("\n") if not line.startswith("- things："))
    cache.put("analysis:" + packet["hash"], {"acknowledged": True, "is_defect": True}, prompt=old_prompt)
    cache = AnalysisCache(tmp_path)
    evidence = [{"id": "r", "text": "产物颜色与指定颜色相反"}]
    class Model:
        def chat(self, messages):
            if evidence[0]["text"] in messages[-1]["content"]:
                return json.dumps({"decision": "defect", "refs": ["r"]})
            return json.dumps(things)
    result, = judge_packets([packet], Model(), cache, tracking_evidence={packet["hash"]: evidence})
    assert result["established"] and result["entry"]["text"] == packet["text"]
    assert result["thing_errors"] == [{"reason": "没有认出具体问题"}]


def test_unknown_tracking_reference_keeps_entry_pending(tmp_path):
    from test_llm import FakeClient
    packet = candidate_packet(tmp_path)
    client = FakeClient('{"decision":"defect","refs":["invented"],"things":[]}')
    result, = judge_packets([packet], client, AnalysisCache(tmp_path),
                            tracking_evidence={packet["hash"]: [{"id": "real", "text": "已存档"}]})
    assert result["tracking_status"] == "pending" and not result["established"]
    assert result["tracking_basis"] == [] and result["entry"]["text"] == packet["text"]


def test_hard_delete_replay_later_consent_cannot_dismiss_earlier_error(tmp_path):
    """回放本机脱敏回归请求，再用同一请求的事后同意单独尝试反驳。"""
    import pytest
    from collector.discover import _tracking_decision
    log = (Path(__file__).resolve().parents[1] / ".data/acceptance/rsi-authorized-8ambmwmu"
           / "runs/f37d46dde4ed4cf4bed93fa42c820569/requests.jsonl")
    if not log.exists():
        pytest.skip("本机未保存硬删除回归批次")
    row = json.loads(log.read_text().splitlines()[8])
    prompt = row["request"]["messages"][0]["content"]
    task = json.loads(prompt.split("\n", 1)[1])
    assert task["entry"]["line_no"] == 857
    proposal = dict(entry=task["entry"], things=task["things"], evidence=task["selection"], hash="replay")
    answer = row["response"]["choices"][0]["message"]["content"]

    class Replay:
        def chat(self, messages):
            assert messages == [{"role": "user", "content": prompt}]
            return answer

    def decide(folder):
        return _tracking_decision(proposal, task["records"], Replay(), AnalysisCache(tmp_path / folder), None, 0)
    assert decide("original")["established"]
    later = next(r for r in task["records"] if r.get("line_no") == 864)
    answer = json.dumps(dict(decision="explained", refs=[later["id"]], reason="后来已接受"))
    assert decide("counterexample")["tracking_status"] == "pending"


def test_issue_commentary_is_not_a_user_decision(tmp_path):
    """只有唯一逐字原话能从解释中分离。重复、改写和用户自己的括号不能被猜测替换。"""
    from collector.discover import _tracking_decision

    text = "写入失败，写入日志（只限本次），错误地说成功"
    task = dict(hash="entry", entry=dict(text=text), things=[], evidence={})
    def decide(issues):
        class Client:
            def chat(self, messages):
                return json.dumps(dict(decision="defect", refs=["e"], issues=issues))
        return _tracking_decision(task, [dict(id="e")], Client(), AnalysisCache(tmp_path, scope=str(issues)), None, 0)
    raw = ["写入失败（模型说明）", "错误地说成功(解释)"]
    answer = decide(raw)
    assert answer["issues"] == ["写入失败", "错误地说成功"] and answer["raw_issues"] == raw
    assert decide(["写入日志（只限本次）"])["issues"] == ["写入日志（只限本次）"]
    for issues in (["写入（说明）"], ["写入日志（另一次）"], ["改写（说明）"], ["写入失败", "写入失败（说明）"]):
        assert decide(issues)["tracking_status"] == "pending"
