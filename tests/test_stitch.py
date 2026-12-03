import json
from pathlib import Path
from collector.stitch import pev_key, build_graph, cluster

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

def test_signal1_and_3_and_cluster(tmp_path):
    arch = tmp_path / "archive"
    incident = _mk(arch, "proj-a", "13d2408b-0000-0000-0000-000000000001",
                   typed="继续，参考 .pev/prd-2026-11-28/module/state.json")
    audit    = _mk(arch, "proj-a", "d2ce7a04-0000-0000-0000-000000000002",
                   typed="查 .pev/prd-2026-11-28/module/output/M1/module-design.md")
    inquiry  = _mk(arch, "proj-b", "ed3b3db5-0000-0000-0000-000000000003",
                   typed="审计会话 d2ce7a04-0000-0000-0000-000000000002 说的矛盾是啥")
    other    = _mk(arch, "proj-a", "aaaaaaaa-0000-0000-0000-000000000004",
                   typed="无关会话，只提 .pev/other-round/api")
    g = build_graph(arch)
    e13 = any(e["signal"] == 3 for e in g["edges"]
              if {e["a"], e["b"]} == {"13d2408b-0000-0000-0000-000000000001",
                                      "d2ce7a04-0000-0000-0000-000000000002"})
    e1i = any(e["signal"] == 1 for e in g["edges"]
              if {e["a"], e["b"]} == {"d2ce7a04-0000-0000-0000-000000000002",
                                      "ed3b3db5-0000-0000-0000-000000000003"})
    assert e13 and e1i                                    # ③:审计↔事故；①:质询→审计
    c = cluster(["13d2408b-0000-0000-0000-000000000001"], g)
    assert set(c["sessions"]) == {"13d2408b-0000-0000-0000-000000000001",
                                  "d2ce7a04-0000-0000-0000-000000000002",
                                  "ed3b3db5-0000-0000-0000-000000000003"}
    assert "aaaaaaaa-0000-0000-0000-000000000004" not in c["sessions"]  # 他轮次不链入

def test_cluster_unknown_seed_empty(tmp_path):
    assert cluster(["nope"], build_graph(tmp_path))["sessions"] == []

def test_pev_key_rejects_template_junk():
    assert pev_key("模板文本 .pev/&lt;轮次&gt;/x") is None      # HTML 转义模板
    assert pev_key("通配 .pev/*/state.json") is None
    assert pev_key("代码 .pev/`prd`/module") is None
    assert pev_key("放 .pev/里 了") is None                    # 中文口语
    assert pev_key("真实 .pev/prd-2026-11-28/module/x.md") == ".pev/prd-2026-11-28/module"
