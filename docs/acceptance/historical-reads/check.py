"""Independently compare collector output with the two original Read responses."""
import json
import sys
from pathlib import Path

folder = Path(sys.argv[1])
requests = Path(__file__).parent
archive = Path(".data/archive/mechunit-memory")
for case, read_line, filename, required in [
    ("content-type", 30, "first-closed-loop.md",
     {123: "- 内容类型筛选；", 226: "- 按时间和内容类型缩小范围；"}),
    ("version", 48, "product-requirements.md",
     {101: "C03 删除确认前仍存在", 102: "C04 在至少两条 AI 记忆存在时"}),
]:
    request = json.loads((requests / (case + ".json")).read_text())
    pack = json.loads((folder / (case + ".json")).read_text())
    write = request["candidate"]["write"]
    records = [json.loads(line) for line in (archive / (write["session_id"] + ".jsonl")).read_text().splitlines()]
    hits = [e for e in pack["evidence"] if e["kind"] == "historical_read_hit"]
    expected = {}
    for hit in hits:
        assert hit["session_id"] == write["session_id"]
        assert hit["read_line"] < hit["line_no"] < write["line"]
        result = records[hit["line_no"] - 1]["message"]["content"][hit["block"] - 1]
        calls = records[hit["read_line"] - 1]["message"]["content"]
        assert any(c.get("name") == "Read" and c["id"] == result["tool_use_id"]
                   and c["input"]["file_path"] == hit["path"] for c in calls)
        assert result["type"] == "tool_result" and not result.get("is_error")
        raw = result["content"].splitlines()[hit["result_line"] - 1]
        assert raw == f"{hit['document_line']}\t{hit['text']}"
        if hit["line_no"] == read_line and Path(hit["path"]).name == filename:
            expected[hit["document_line"]] = hit["text"]
    for n, quote in required.items():
        assert n in expected and quote in expected[n], (case, n, quote)
        print(f"{case}  归档 L{read_line}  {filename}:{n}  {expected[n]}")
    if case == "content-type":
        assert set(expected) == set(required)
    else:
        assert {"C03", "C04"}.issubset(pack["selection"]["cited_ids"])
        assert any("C03" in e.get("basis", "") and "C04" in e["basis"] for e in pack["evidence"])

pack = json.loads((folder / "forwarded-reviews.json").read_text())
sid = "03662a37-7137-497e-b48b-c6a7a870ed69"
rows = (archive / (sid + ".jsonl")).read_text().splitlines()
for n in (392, 693, 904):
    locator = f"{sid}#L{n}/origin/handbackReportText"
    expected = json.loads(rows[n - 1])["origin"]["handbackReportText"]
    assert any(e["locator"] == locator and e["text"] == expected for e in pack["evidence"])
    print(f"forwarded-reviews 归档 L{n} 评审全文一致")
budget = pack["selection"]["budget"]
assert budget["before_chars"] == budget["after_chars"] and not budget["changes"]
