import json

import pytest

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


def test_usage_tracker_counts_tokens(tmp_path):
    from collector.llm import UsageTracker
    t = UsageTracker(tmp_path)
    assert t.tokens_today() == 0
    t.record_tokens(1200)
    t.record_tokens(300)
    assert t.tokens_today() == 1500
    assert UsageTracker(tmp_path).tokens_today() == 1500        # 落盘重载

def test_extract_usage_reads_total_tokens():
    from collector.llm import extract_usage
    assert extract_usage({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 23, "total_tokens": 123}}) == 123
    assert extract_usage({"choices": []}) is None  # 无用量不能视为免费


def test_cache_invalidates_when_packet_content_changes(tmp_path):
    # 拍板点 4：同一 hash，材料（file_contents/behavior_text 等）变了 → render_prompt
    # 产出的实际提示词变了 → 指纹不同 → 不命中旧缓存，必须重新调用
    cache = AnalysisCache(tmp_path)
    c1 = FakeClient(OK_JSON)
    pkt_v1 = {"hash": "h-same", "session_id": "s1", "text": "x", "file_contents": []}
    analyze_packet(pkt_v1, c1, cache)
    assert c1.calls == 1

    c2 = FakeClient(OK_JSON)
    pkt_v1_again = {"hash": "h-same", "session_id": "s1", "text": "x", "file_contents": []}
    analyze_packet(pkt_v1_again, c2, cache)
    assert c2.calls == 0                      # 材料没变 → 零调用

    c3 = FakeClient(OK_JSON)
    pkt_v2 = {"hash": "h-same", "session_id": "s1", "text": "x",
              "file_contents": [{"path": "M1/m.md", "content": "1|新内容"}]}
    analyze_packet(pkt_v2, c3, cache)
    assert c3.calls == 1                      # 同 hash 但材料变了 → 必须重新调用


def test_cache_get_without_prompt_uses_hash_only(tmp_path):
    # 选材等单哈希键缓存不传 prompt；分析缓存必须传 prompt 校验材料指纹
    cache = AnalysisCache(tmp_path)
    cache.put("h1", {"a": 1}, prompt="任意提示词")
    assert cache.get("h1") == {"a": 1}                    # 不传 prompt：按 hash 直接给出
    assert cache.get("h1", prompt="别的提示词") is None     # 传了 prompt 但指纹不符：不命中
    assert cache.get("h1", prompt="任意提示词") == {"a": 1}  # 指纹相符：命中


def test_analysis_cache_writes_prefixed_key_and_reloads(tmp_path):
    # 缓存键按用途加前缀：缺陷分析、并案、根因调查不会共用同一个键；换进程重载后仍命中
    from collector.llm import ANALYSIS_PREFIX
    cache = AnalysisCache(tmp_path)
    pkt = {"hash": "h9", "session_id": "s1", "text": "x"}
    analyze_packet(pkt, FakeClient(OK_JSON), cache)
    rows = [json.loads(line) for line in cache.path.read_text(encoding="utf-8").splitlines()]
    assert [row["hash"] for row in rows] == [f"{ANALYSIS_PREFIX}:h9"]
    assert analyze_packet(pkt, FakeClient(OK_JSON), AnalysisCache(tmp_path))["acknowledged"] is True


def test_analysis_cache_still_reads_legacy_unprefixed_rows(tmp_path):
    # 实施前写入的分析缓存行没有前缀：提示词指纹一致时照样命中，已有分析不必全部重跑
    from collector.discover import render_prompt
    pkt = {"hash": "h8", "session_id": "s1", "text": "x"}
    legacy = {"acknowledged": True, "is_defect": True, "legacy": True}
    (tmp_path / "analysis-cache.jsonl").write_text(json.dumps(
        {"hash": "h8", "prompt_fp": AnalysisCache.fingerprint(render_prompt(pkt)), "response": legacy}) + "\n")
    class ShouldNotBeCalled:
        def chat(self, messages):
            raise AssertionError("旧缓存行命中时不应调用模型")
    assert analyze_packet(pkt, ShouldNotBeCalled(), AnalysisCache(tmp_path))["legacy"] is True
    # 指纹不符的旧行不算命中
    (tmp_path / "analysis-cache.jsonl").write_text(json.dumps(
        {"hash": "h8", "prompt_fp": "stale", "response": legacy}) + "\n")
    assert "legacy" not in analyze_packet(pkt, FakeClient(OK_JSON), AnalysisCache(tmp_path))


def test_calls_share_daily_limit_and_unknown_usage_blocks_retry(tmp_path, monkeypatch):
    from io import BytesIO
    from collector.llm import DeepSeekClient, LLMConfig, LLMError, UsageTracker
    calls = []
    def send(req, timeout):
        calls.append(json.loads(req.data))
        reply = {"choices": [{"message": {"content": "{}"}}]}
        if len(calls) == 1:
            reply["usage"] = {"total_tokens": 700}
        return BytesIO(json.dumps(reply).encode())
    monkeypatch.setattr("urllib.request.urlopen", send)
    def client(name, limit):
        c = DeepSeekClient(LLMConfig("local-fixture", daily_token_limit=limit), UsageTracker(tmp_path / name))
        c.daily_dir = tmp_path / "shared"
        return c
    a = client("a", 1000)
    a.batch_limit = 900
    msgs = [{"role": "user", "content": "调查"}]
    assert a.chat(msgs) == "{}" and 0 < calls[0]["max_tokens"] < 900
    with pytest.raises(LLMError, match="额度"):
        client("b", 1000).chat(msgs)
    with pytest.raises(LLMError, match="用量"):
        client("c", 2000).chat(msgs)
    with pytest.raises(LLMError, match="用量未知"):
        client("d", 2000).chat(msgs)
    assert len(calls) == 2
    assert "local-fixture" not in (a.run / "requests.jsonl").read_text()


def test_cache_scope_never_reuses_other_model_or_authorization(tmp_path):
    AnalysisCache(tmp_path, scope="A").put("same", {"ok": True})
    assert AnalysisCache(tmp_path, scope="B").get("same") is None
    assert AnalysisCache(tmp_path, scope="A").get("same") == {"ok": True}


def test_truncated_answer_is_billed_but_never_accepted_as_a_complete_object(tmp_path, monkeypatch):
    from io import BytesIO
    from collector.llm import DeepSeekClient, LLMConfig, LLMError, UsageTracker
    def send(req, timeout):
        request = json.loads(req.data)
        assert request["response_format"]["type"] == "json_object"
        assert request["max_tokens"] == 65536
        return BytesIO(json.dumps({"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}],
                                   "usage": {"total_tokens": 46707}}).encode())
    monkeypatch.setattr("urllib.request.urlopen", send)
    c = DeepSeekClient(LLMConfig("offline-key"), UsageTracker(tmp_path))
    with pytest.raises(LLMError, match="回包不完整"):
        c.chat([{"role": "user", "content": "请输出 JSON"}])
    assert c.spent == 46707 == UsageTracker(tmp_path).tokens_today()


def test_approved_reserve_reduces_capacity_without_inflating_billed_usage(tmp_path, monkeypatch):
    from datetime import date
    from io import BytesIO
    from collector.llm import DeepSeekClient, LLMConfig, LLMError, UsageTracker
    ledger = tmp_path / f"usage-{date.today()}.json"
    ledger.write_text(json.dumps({"used": 173156, "reservations": {"unknown": 70000}}))
    def send(req, timeout):
        assert 0 < json.loads(req.data)["max_tokens"] < 1000
        return BytesIO(b'{"usage":{"total_tokens":800},"choices":[{"message":{"content":"{}"}}]}')
    monkeypatch.setattr("urllib.request.urlopen", send)
    c = DeepSeekClient(LLMConfig("offline-key", daily_token_limit=244156), UsageTracker(tmp_path))
    messages = [{"role": "user", "content": "screen"}]
    assert c.chat(messages) == "{}"
    with pytest.raises(LLMError, match="额度"):
        c.chat(messages)
    assert c.sent == 1
    assert json.loads(ledger.read_text()) == {"used": 173956, "reservations": {"unknown": 70000}}


def test_large_request_reports_preflight_cost_without_blocking_a_smaller_case(tmp_path, monkeypatch):
    from io import BytesIO
    from collector.llm import DeepSeekClient, LLMConfig, LLMError, UsageTracker
    client = DeepSeekClient(LLMConfig("offline-key"), UsageTracker(tmp_path))
    client.batch_limit = 2000
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: BytesIO(
        b'{"usage":{"total_tokens":200},"choices":[{"message":{"content":"{}"}}]}'))
    with pytest.raises(LLMError, match="未发送"):
        client.chat([dict(role="user", content="原文" * 1000)])
    assert client.sent == client.spent == 0 and "2000" in client.blocked
    assert client.chat([dict(role="user", content="小案")]) == "{}"
    assert client.sent == 1 and client.blocked is None
