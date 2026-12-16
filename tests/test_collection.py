"""采集必须在调查之前证明目录归属、版本和可回读性。"""
import json
from pathlib import Path

import pytest

from collector.cli import main
from collector.collection import open_collection
from collector.extract import parse_session_file
from conftest import make_session, add_user_typed, write_card


def collect(tmp_path, wd, skill="sample", *args):
    return main(["collect", "--skill", skill, "--workdir", str(wd), "--data-dir", str(tmp_path / "runs"),
                 "--targets-dir", str(tmp_path / "cards"), "--projects-root", str(tmp_path / "projects"),
                 "--codex-root", str(tmp_path / "codex"), *args])


def current(tmp_path, skill="sample"):
    runs = tmp_path / "runs"
    pointer = json.loads((runs / "collect-scope" / (skill + ".json")).read_text())
    batch, _ = open_collection(runs, pointer, skill)
    return batch, json.loads((batch / "manifest.json").read_text())


def test_unconfigured_target_preserves_source_lines_and_excludes_other_turns(tmp_path):
    wd = tmp_path / "target"
    wd.mkdir()
    source = tmp_path / "codex/2026/12/rollout.jsonl"
    source.parent.mkdir(parents=True)
    rows = [("session_meta", {"cwd": str(wd)}),
            ("event_msg", {"type": "user_message", "message": "恢复原版"}),
            ("response_item", {"type": "function_call", "name": "exec_command", "call_id": "c1",
                               "arguments": '{"cmd":"echo abc"}'}),
            ("response_item", {"type": "function_call_output", "call_id": "c1", "output": "abc"}),
            ("turn_context", {"cwd": str(tmp_path / "another/target")}),
            ("event_msg", {"type": "user_message", "message": "OUTSIDE"})]
    source.write_text("".join(json.dumps(dict(type=t, payload=p)) + "\n" for t, p in rows))
    claude = make_session(tmp_path / "projects", wd, "rollout", first_ts="2010-01-01T00:00:00Z")
    add_user_typed(claude, "修改了我的要求", cwd=str(wd), ts="2099-01-01T00:00:00Z")
    add_user_typed(claude, "OUTSIDE", cwd=str(tmp_path / "other"))
    assert collect(tmp_path, wd) == 0
    batch, manifest = current(tmp_path)
    assert {row["source"] for row in manifest["sources"].values()} == {"claude", "codex"}
    sid = batch / "archive/target/codex-rollout.jsonl"
    typed, = [e for e in parse_session_file(sid) if e["kind"] == "user.typed"]
    assert typed["payload"] == {"text": "恢复原版", "line_no": 2}
    call, result = [json.loads(line)["message"]["content"][0] for line in sid.read_text().splitlines()[2:4]]
    assert call["id"] == result["tool_use_id"] == "c1"
    assert all(b"OUTSIDE" not in (batch / name).read_bytes() for name in manifest["files"])
    assert collect(tmp_path, wd, "sample", "--since", "T-1") == 0
    assert "修改了我的要求" in (current(tmp_path)[0] / "archive/target/rollout.jsonl").read_text()


def test_old_card_window_cannot_exclude_early_decision(tmp_path):
    wd = tmp_path / "target"
    wd.mkdir()
    write_card(tmp_path / "cards", name="sample", since="T-1")
    make_session(tmp_path / "projects", wd, "old", first_ts="2010-01-01T00:00:00Z")
    assert collect(tmp_path, wd) == 0
    assert (current(tmp_path)[0] / "archive/target/old.jsonl").is_file()


def test_no_outside_or_scoring_data_and_reject_tampering(tmp_path):
    wd = tmp_path / "target"
    wd.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE")
    (wd / "linked.txt").symlink_to(outside)
    (wd / "alias").symlink_to(tmp_path)
    (wd / "blind-notes.md").write_text("SCORING")
    (wd / "secret.json").write_text('{"api_key":"SENSITIVE"}')
    (wd / "graph.json").write_text('{"node": 42}')
    assert collect(tmp_path, wd) == 0
    batch, manifest = current(tmp_path)
    assert list(manifest["files"]) == ["artifacts/target/graph.json"]
    (batch / "artifacts/target/graph.json").write_text("changed")
    with pytest.raises(ValueError, match="不匹配"):
        current(tmp_path)


def test_history_is_scoped_by_canonical_directory_even_when_target_changes(tmp_path):
    first, second = tmp_path / "a/proj", tmp_path / "b/proj"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    doc = first / "product.txt"
    doc.write_text("before")
    assert collect(tmp_path, first) == 0
    old, _ = current(tmp_path)
    assert collect(tmp_path, second) == 0
    assert not current(tmp_path)[1]["files"]
    doc.write_text("after")
    assert collect(tmp_path, first, "other") == 0
    new, manifest = current(tmp_path, "other")
    assert manifest["previous"][str(first)] == old.name
    path = "artifacts/proj/product.txt"
    assert manifest["changes"][path] == "modified"
    doc.unlink()
    assert collect(tmp_path, first, "other") == 0
    assert current(tmp_path, "other")[1]["changes"][path] == "deleted"
    assert (old / path).read_text() == "before" and (new / path).read_text() == "after"


def test_unreadable_file_does_not_publish_a_false_deletion(tmp_path, monkeypatch):
    wd = tmp_path / "target"
    wd.mkdir()
    doc = wd / "product.txt"
    doc.write_text("before")
    assert collect(tmp_path, wd) == 0
    old, _ = current(tmp_path)
    original = Path.read_bytes

    def fail_read(path):
        if path == doc:
            raise PermissionError("unreadable")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", fail_read)
    assert collect(tmp_path, wd) == 1
    assert current(tmp_path)[0] == old


def test_legacy_snapshot_cannot_turn_a_link_into_outside_evidence(tmp_path):
    from collector.artifacts import snapshot_artifacts
    src = tmp_path / "project/.pev"
    src.mkdir(parents=True)
    outside = tmp_path / "private.md"
    outside.write_text("OUTSIDE")
    (src / "innocent.md").symlink_to(outside)
    snapshot_artifacts(src.parent, ".pev", tmp_path / "dest")
    assert not (tmp_path / "dest/project/.pev/innocent.md").exists()


def test_followup_history_is_read_only_bound_to_current_scope_and_verified(tmp_path):
    from collector.cli import _case_searches
    first, second = tmp_path / "a/proj", tmp_path / "b/proj"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "doc.txt").write_text("original: first")
    (second / "doc.txt").write_text("original: second")
    assert collect(tmp_path, first) == 0
    old, _ = current(tmp_path)
    assert collect(tmp_path, second) == 0
    (first / "doc.txt").unlink()
    assert collect(tmp_path, first, "other") == 0
    new, _ = current(tmp_path, "other")
    request = dict(workdirs=[str(first)], project="proj", artifact_root=".", collection_id=new.name,
                   entry={"session_id": "s", "line": 1})
    packet = dict(collector_scope=request, evidence={})
    search = dict(history=True, scope="artifacts", purpose="读取早期版本", terms=["original"])

    def read():
        return _case_searches([packet], new / "archive", new / "artifacts", [search])

    items, logs = read()
    assert len(items) == 1 and "original: first" in items[0]["text"]
    assert logs[0]["collection_id"] == old.name and logs[0]["evidence_ids"] == [items[0]["id"]]
    assert old.name in items[0]["locator"] and logs[0]["status"] == "complete"
    (old / "artifacts/proj/doc.txt").write_text("original: replaced")
    items, logs = read()
    assert not items and logs[0]["status"] == "unavailable"


@pytest.mark.parametrize("output,kind,error", [
    ("Process exited with code 0\nOutput:\ntext", "tool_result", False),
    ("Process exited with code 1\nOutput:\nProcess exited with code 0", "tool_result", True),
    ("Process running with session ID 991\nOutput:\nwait", "unverified_result", None),
    ("some text", "unverified_result", None),
    ('{"output":"failed","metadata":{"exit_code":2}}', "tool_result", True),
])
def test_codex_output_requires_a_real_completion_receipt(tmp_path, output, kind, error):
    from collector.collection import _codex_event
    event = _codex_event(dict(type="response_item", payload=dict(
        type="function_call_output", call_id="c1", output=output)), tmp_path)
    block, = event["message"]["content"]
    assert block["type"] == kind and block.get("is_error") is error


def test_masked_session_row_only_limits_receipts_that_cover_it(tmp_path):
    from collector.cli import _case_searches
    wd = tmp_path / "target"
    wd.mkdir()
    source = make_session(tmp_path / "projects", wd, "source")
    add_user_typed(source, "password=never-disclose", cwd=str(wd))
    add_user_typed(source, "恢复原版", cwd=str(wd))
    assert collect(tmp_path, wd) == 0
    batch, _ = current(tmp_path)
    scope = dict(workdirs=[str(wd)], project="target", artifact_root=".", collection_id=batch.name,
                 entry={"session_id": "source", "line": 4})
    queries = [dict(scope="session", session_id="source", purpose="核对要求", terms=["恢复"],
                    start_line=start, end_line=4) for start in (3, 4)]
    found, logs = _case_searches([dict(collector_scope=scope, evidence={})],
                                batch / "archive", batch / "artifacts", queries)
    assert [r["status"] for r in logs] == ["partial", "complete"]
    assert found and "never-disclose" not in str(found)


def test_injected_skill_directory_needs_authorization_before_disk_reads(tmp_path):
    from collector.evidence_collection import _collect_rules
    root = tmp_path / "skill"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text("LOCAL_RULE")
    (root / "references/unsafe.json").write_text('{"api_key":"PRIVATE"}')
    (root / "references/oracle.md").write_text("SCORING")
    event = dict(kind="skill.invoke", session_id="s", payload=dict(
        skill="sample", line_no=1, text=f"Base directory for this skill: {root}\nORIGINAL"))
    request = dict(skills=["sample"], collection_id="active")

    def rules():
        pack = dict(evidence=[], gaps=[], selection={})
        _collect_rules(pack, request, {"s": [event]}, [], set(), lambda row: True)
        return "\n".join(e["text"] for e in pack["evidence"])

    text = rules()
    assert "ORIGINAL" in text and "LOCAL_RULE" not in text
    request["skill_installs"] = {"sample": str(root)}
    assert "LOCAL_RULE" not in rules()
    request["authorized_workdirs"] = [str(tmp_path)]
    text = rules()
    assert "LOCAL_RULE" in text and "PRIVATE" not in text and "SCORING" not in text


def test_followup_reuses_snapshot_but_keeps_scope_and_receipts(tmp_path, monkeypatch):
    from collector import evidence_collection as ec
    from collector.cli import _case_searches
    archive, artifacts = tmp_path / "archive", tmp_path / "artifacts"
    path = archive / "proj" / "source.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(dict(cwd="/work/proj", type="user",
                    message=dict(role="user", content=value))) + "\n" for value in ["first", "second"]))
    def packet(line):
        return dict(evidence={}, collector_scope=dict(workdirs=["/work/proj"], project="proj",
                    entry=dict(session_id="source", line=line)))
    scans = []
    read = ec._session_blocks
    def count(*args):
        scans.append(args[0])
        return read(*args)
    monkeypatch.setattr(ec, "_session_blocks", count)
    cache = {}
    first = dict(scope="session", session_id="source", terms=["first", "second"], purpose="初查")
    other = dict(first, purpose="查反证", terms=["second", "first", "second"])
    def lookup(q, line=1):
        evidence, logs = _case_searches([packet(line)], archive, artifacts, [q], cache)
        return evidence, logs[0]
    a, original = lookup(first)
    b, replay = lookup(other, 2)
    assert a and a == b and original["hit_count"] == replay["hit_count"] == 2
    assert replay["reused"] and replay["request"] == other and replay["entry"]["line"] == 2
    assert original["request"] == first and not original["reused"]
    _, narrow = lookup(dict(first, start_line=2, end_line=2))
    assert not narrow["reused"] and narrow["hit_count"] == 1
    _, invalid = lookup({k: v for k, v in first.items() if k != "purpose"})
    assert invalid["status"] == "unavailable" and not invalid["reused"]
    assert scans == [path]
    _, history = lookup(dict(first, history=True))
    assert not history["reused"] and history["status"] == "unavailable"


def test_real_followup_replay_keeps_each_scope_and_hit_without_rereading_archive(monkeypatch):
    from collector import evidence_collection as ec
    from collector.cli import _case_searches
    root = Path(__file__).resolve().parents[1] / ".data/acceptance/rsi-authorized-8ambmwmu/retry"
    reports = sorted(root.glob("tracking/*/*-report.json"))
    if not reports:
        pytest.skip("本机未保存硬删除案补查记录")
    cache, reads, checked = {}, [], 0
    scan = ec._session_blocks
    def count(*args):
        reads.append(args[0])
        return scan(*args)
    monkeypatch.setattr(ec, "_session_blocks", count)
    for report in reports:
        for old in json.loads(report.read_text())["followup"]["results"]:
            scope = dict(project="mechunit-memory", workdirs=old["workdirs"], entry=old["entry"], artifact_root=".pev")
            _, logs = _case_searches([dict(collector_scope=scope, evidence={})], root / "archive",
                                     root / "artifacts", [old["request"]], cache)
            assert len(logs) == 1
            assert {k: v for k, v in logs[0].items() if k != "reused"} == old
            checked += 1
    assert checked == 28 and len(reads) == 1
    print("queries", checked, "archive reads", len(reads))
