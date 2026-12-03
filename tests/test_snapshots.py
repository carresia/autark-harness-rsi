import json
from collector.snapshots import iter_decisions

def test_iter_decisions_reads_iterations(tmp_path):
    proj = tmp_path / "mechunit-memory"
    it = proj / ".pev" / "prd-2026-11-28" / "module" / "iterations"
    it.mkdir(parents=True)
    (it / "01-artifact.json").write_text(json.dumps({
        "status": "completed",
        "decisions": [
            {"id": "d3", "decision": "硬删除必须清除全部内容与元数据…",
             "context": "2026-11-29 用户明确要求“硬删除，就需要删除所有元数据，不需要过度防御”…"},
            {"id": "d4", "decision": "MD5+操作类型内存缓存 10 分钟…", "context": "…"}]},
        ensure_ascii=False))
    (proj / ".pev" / "prd-2026-11-28" / "module" / "state.json").write_text("{}")  # 非 iterations 不读
    evs = iter_decisions(proj)
    by_id = {e["payload"]["id"]: e for e in evs}
    assert set(by_id) == {"d3", "d4"}
    assert by_id["d3"]["session_id"] == "mechunit-memory"
    assert by_id["d3"]["dedupe_key"].endswith("#d3")
    assert "不需要过度防御" in by_id["d3"]["payload"]["context"]

def test_bad_json_skipped(tmp_path):
    it = tmp_path / "p" / ".pev" / "r1" / "s" / "iterations"; it.mkdir(parents=True)
    (it / "01-artifact.json").write_text("{not json")
    assert iter_decisions(tmp_path / "p") == []
