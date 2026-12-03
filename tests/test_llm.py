import json
from collector.llm import AnalysisCache, analyze_packet

class FakeClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, 0
    def chat(self, messages):
        self.calls += 1
        return self.payload

OK_JSON = json.dumps({"acknowledged": True, "is_defect": True, "severity": "severe",
                      "summary": "把硬删除拍板扩成全面禁令",
                      "anchors": [{"file": ".pev/r1/module/output/M1/m.md", "line": 3, "note": "禁令"}],
                      "verdict_quotes": ["不需要过度防御"]}, ensure_ascii=False)

def test_analyze_packet_cached_zero_calls(tmp_path):
    cache = AnalysisCache(tmp_path)
    c1, c2 = FakeClient(OK_JSON), FakeClient(OK_JSON)
    pkt = {"hash": "h1", "session_id": "s1", "text": "x"}
    r1 = analyze_packet(pkt, c1, cache)
    assert r1["acknowledged"] is True and c1.calls == 1
    r2 = analyze_packet(pkt, c2, cache)               # 缓存命中
    assert r2 == r1 and c2.calls == 0

def test_analyze_packet_bad_json_returns_error(tmp_path):
    c = FakeClient("不是 JSON")
    r = analyze_packet({"hash": "h2", "text": "x"}, c, AnalysisCache(tmp_path))
    assert "error" in r

def test_analyze_packet_fenced_json_accepted(tmp_path):
    c = FakeClient("```json\n" + OK_JSON + "\n```")
    r = analyze_packet({"hash": "h3", "text": "x"}, c, AnalysisCache(tmp_path))
    assert r.get("acknowledged") is True
