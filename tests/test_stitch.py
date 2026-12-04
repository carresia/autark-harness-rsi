import json
from pathlib import Path
from collector.stitch import pev_key, build_graph, candidate_edges

WD = Path("/Users/tester/project/proj-a")

def test_pev_key_two_segments():
    assert pev_key("读 .pev/prd-2026-11-28/module/output/M1/x.md 结束") == ".pev/prd-2026-11-28/module"
    assert pev_key("看 .pev/prd-2026-11-28/state.json") == ".pev/prd-2026-11-28"
    assert pev_key("没有路径") is None

def _mk(archive, proj, sid, typed=None):
    d = archive / proj; d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    lines = [{"type": "meta", "mode": "primary", "sessionId": sid}]
    if typed:
        lines.append({"type": "user", "timestamp": "2026-11-28T11:00:00.000Z",
                      "cwd": str(WD), "uuid": f"u-{sid[:4]}", "origin": {"kind": "human"},
                      "message": {"role": "user", "content": typed}})
    p.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines))
    return p

INCIDENT = "13d2408b-0000-0000-0000-000000000001"
AUDIT    = "d2ce7a04-0000-0000-0000-000000000002"
INQUIRY  = "ed3b3db5-0000-0000-0000-000000000003"
OTHER    = "aaaaaaaa-0000-0000-0000-000000000004"

def test_signal1_and_3_and_candidates_only(tmp_path):
    arch = tmp_path / "archive"
    _mk(arch, "proj-a", INCIDENT, typed="继续，参考 .pev/prd-2026-11-28/module/state.json")
    _mk(arch, "proj-a", AUDIT, typed="查 .pev/prd-2026-11-28/module/output/M1/module-design.md")
    _mk(arch, "proj-b", INQUIRY, typed=f"审计会话 {AUDIT} 说的矛盾是啥")
    _mk(arch, "proj-a", OTHER, typed="无关会话，只提 .pev/other-round/api")
    g = build_graph(arch)
    e13 = any(e["signal"] == 3 for e in g["edges"] if {e["a"], e["b"]} == {INCIDENT, AUDIT})
    e1i = any(e["signal"] == 1 for e in g["edges"] if {e["a"], e["b"]} == {AUDIT, INQUIRY})
    assert e13 and e1i                                    # ③:审计↔事故；①:质询→审计

def test_candidate_edges_do_not_travel(tmp_path):
    # 候选边只给与给定会话直接相连的那些，不沿边扩散：质询会话隔了一跳，要等审计这一跳
    # 被证据确认之后，才会作为新的候选被单独确认（FR-D6）
    arch = tmp_path / "archive"
    _mk(arch, "proj-a", INCIDENT, typed="继续，参考 .pev/prd-2026-11-28/module/state.json")
    _mk(arch, "proj-a", AUDIT, typed="查 .pev/prd-2026-11-28/module/output/M1/module-design.md")
    _mk(arch, "proj-b", INQUIRY, typed=f"审计会话 {AUDIT} 说的矛盾是啥")
    _mk(arch, "proj-a", OTHER, typed="无关会话，只提 .pev/other-round/api")
    g = build_graph(arch)
    first = candidate_edges([INCIDENT], g)
    assert [(e["a"], e["b"]) for e in first] == [(INCIDENT, AUDIT)]
    assert first[0]["signal"] == 3 and first[0]["keys"] == [".pev/prd-2026-11-28/module"]
    nxt = candidate_edges([AUDIT], g)
    assert {tuple(sorted((e["a"], e["b"]))) for e in nxt} == {(INCIDENT, AUDIT), (AUDIT, INQUIRY)}

def test_candidate_edges_unknown_seed_empty(tmp_path):
    assert candidate_edges(["nope"], build_graph(tmp_path)) == []

def test_pev_key_rejects_template_junk():
    assert pev_key("模板文本 .pev/&lt;轮次&gt;/x") is None      # HTML 转义模板
    assert pev_key("通配 .pev/*/state.json") is None
    assert pev_key("代码 .pev/`prd`/module") is None
    assert pev_key("放 .pev/里 了") is None                    # 中文口语
    assert pev_key("真实 .pev/prd-2026-11-28/module/x.md") == ".pev/prd-2026-11-28/module"
