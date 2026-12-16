import json

import pytest

from conftest import add_assistant, add_user_tool_result, add_user_typed, make_session


@pytest.fixture
def corpus(tmp_path):
    archive, artifacts = tmp_path / "archive", tmp_path / "artifacts"
    base = artifacts / "project"
    root = base / ".pev"
    root.mkdir(parents=True)
    (root / "spec.md").write_text("first\nneedle\nthird\nfourth\nfifth\nsixth\n")
    archive.mkdir()
    (archive / "project").mkdir()
    workdir = "/fixture/project"

    def session(sid, cwd=workdir):
        path = make_session(tmp_path / "sessions", tmp_path / "project", sid, cwd=cwd)
        dest = archive / "project" / path.name
        path.rename(dest)
        return dest

    entry = session("entry")
    add_user_typed(entry, "Can you explain this?", cwd=workdir)
    request = {
        "project": "project", "workdirs": [workdir], "skills": [],
        "artifact_root": ".pev", "entry": {"session_id": "entry", "line": 3},
        "candidate": {"name": "needle", "terms": ["needle"], "file": ".pev/spec.md", "line": 2},
        "timeline_sessions": [], "searches": [],
    }

    def collect(**limits):
        from collector.evidence_collection import collect_candidate_evidence
        return collect_candidate_evidence(request, archive, artifacts, **limits)

    return request, archive, artifacts, root, session, collect


def test_scope_anchor(corpus):
    _, _, artifacts, root, session, collect = corpus
    other = artifacts / "other" / ".pev"
    other.mkdir(parents=True)
    (other / "spec.md").write_text("needle outside project")
    (root / "escape.md").symlink_to(other / "spec.md")
    add_user_typed(session("outside", "/other/project"), "needle outside card")
    pack = collect()
    anchor = next(e for e in pack["evidence"] if e["kind"] == "anchor")
    assert anchor["line_no"] == 2
    assert "first" in anchor["text"] and "fifth" in anchor["text"]
    assert "sixth" not in anchor["text"]
    assert "outside" not in json.dumps(pack["evidence"])
    assert any("Can you explain this?" in e["text"] for e in pack["evidence"])


@pytest.mark.parametrize(("change", "reason"), [
    ({"regex": "["}, "invalid_regex"),
    ({"line": 99}, "anchor_line_out_of_range"),
    ({"file": ".pev/missing.md"}, "anchor_file_out_of_scope"),
    ({"terms": ["absent"]}, "anchor_not_matched"),
])
def test_scope_anchor_invalid(corpus, change, reason):
    request, _, artifacts, _, _, collect = corpus
    other = artifacts / "other" / ".pev"
    other.mkdir(parents=True)
    (other / "missing.md").write_text("needle")
    request["candidate"].update(change)
    if "regex" in change:
        del request["candidate"]["terms"]
    pack = collect()
    assert reason in [g["reason"] for g in pack["gaps"]]
    assert [e["kind"] for e in pack["evidence"]] == ["entry"]


def use(name, tool_id, **data):
    return {"type": "tool_use", "name": name, "id": tool_id, "input": data}


def test_writes_and_blocks(corpus):
    _, _, _, root, session, collect = corpus
    (root / "data.json").write_text('{"term":"needle json"}')
    path = session("writer")
    add_assistant(path, [
        use("Write", "one", file_path=".pev/spec.md", content="needle write"),
        use("Edit", "two", file_path=".pev/failed.md", new_string="needle edit"),
        use("MultiEdit", "three", file_path=".pev/spec.md",
            edits=[{"new_string": "needle multi"}]),
        use("Agent", "review", prompt="Review the design"),
        use("Bash", "script", command="python validate.py"),
        {"type": "thinking", "thinking": "needle thought"},
        {"type": "text", "text": "needle summary"},
        {"type": "text", "text": "needle second summary"},
    ])
    add_user_tool_result(path, "two", "failed")
    rows = path.read_text().splitlines()
    failure = json.loads(rows[-1])
    failure["message"]["content"][0]["is_error"] = True
    path.write_text("\n".join([*rows[:-1], json.dumps(failure)]) + "\n")
    add_user_tool_result(path, "one", "written one")
    add_user_tool_result(path, "three", "written three")
    add_user_tool_result(path, "review", "needle review")
    add_user_tool_result(path, "script", "validation output")
    pack = collect()
    evidence = pack["evidence"]
    writes = {e["tool_use_id"]: e for e in evidence if e["kind"] == "write"}
    assert set(writes) == {"one", "two", "three"}
    assert writes["one"]["proven_paths"] == [".pev/spec.md"]
    assert writes["two"]["proven_paths"] == []
    results = {e["tool_use_id"]: e["text"] for e in evidence if e["kind"] == "write_result"}
    assert results == {"one": "written one", "two": "failed", "three": "written three"}
    assert len({e["locator"] for e in evidence if e["kind"] == "assistant_text"}) == 2
    assert any(e["kind"] == "thinking" and e["text"] == "needle thought" for e in evidence)
    assert any(e["kind"] == "artifact" and "needle json" in e["text"] for e in evidence)
    assert any(e["kind"] == "review_prompt" and e["text"] == "Review the design" for e in evidence)
    [command] = [e for e in evidence if e["kind"] == "script"]
    [output] = [e for e in evidence if e["kind"] == "script_result"]
    assert command["text"] == "python validate.py" and output["text"] == "validation output"
    assert output["call_locator"] == command["locator"]


def test_related_sessions(corpus):
    request, _, artifacts, root, session, collect = corpus
    (root / "round").mkdir()
    (root / "round" / "output.md").write_text("needle context includes a distinct phrase")
    (root / "round" / "state.json").write_text('{"status":"approved"}')
    (root / "round" / "iterations").mkdir()
    (root / "round" / "iterations" / "v1.json").write_text(
        '{"decisions":[{"id":"d1","decision":"approved"}]}')
    (root / "other").mkdir()
    (root / "other" / "state.json").write_text('{"status":"decoy"}')
    (artifacts / "project" / "prd.md").write_text("requirements\nfull text")
    for sid in ("body", "literal", "quote", "snapshot", "unrelated"):
        p = session(sid)
        add_user_typed(p, "Keep this whole message")
        add_assistant(p, [use("Read", "read", file_path="/fixture/project/prd.md"),
                          use("AskUserQuestion", "ask", questions=[
                              {"question": "Continue?", "options": [{"label": "Yes"}, {"label": "No"}]}
                          ])])
        add_user_tool_result(p, "read", "1\trequirements")
        add_user_tool_result(p, "ask", '"Continue?"="Yes"')
        if sid == "body":
            add_assistant(p, [use("Write", "w", file_path=".pev/round/output.md", content="needle")])
        elif sid == "literal":
            add_user_typed(p, "why needle?")
        elif sid == "quote":
            add_user_typed(p, "I quote: context includes a distinct phrase")
        elif sid == "snapshot":
            add_assistant(p, [use("Write", "w", file_path=".pev/round/output.md", content="other content")])
            add_user_tool_result(p, "w", "written")
        else:
            add_assistant(p, [{"type": "thinking", "thinking": "needle"},
                              {"type": "text", "text": "needle"}])
    pack = collect()
    related = pack["selection"]["related_sessions"]
    assert set(related) == {"body", "literal", "quote", "snapshot"}
    evidence = pack["evidence"]
    for sid in related:
        own = [e for e in evidence if e.get("session_id") == sid]
        assert any(e["text"] == "Keep this whole message" for e in own)
        ask = next(e for e in own if e["kind"] == "user_verdict")
        assert ask["questions"][0]["options"] == ["Yes", "No"]
        assert ask["answers"] == {"Continue?": "Yes"}
    assert any(e["kind"] == "requirement" and "full text" in e["text"] for e in evidence)
    assert [e["path"] for e in evidence if e["kind"] == "state"] == [".pev/round/state.json"]
    assert [e["decision_id"] for e in evidence if e["kind"] == "decision"] == ["d1"]
    (artifacts / "project" / "prd.md").unlink()
    assert any(g["reason"] == "requirement_unavailable" for g in collect()["gaps"])


def inject(path, skill_root, text="", release=None):
    marker = f"\npev-skill-release: {release}" if release else ""
    add_user_typed(path, f"Base directory for this skill: {skill_root}\n\n{text}{marker}",
                   origin=None, is_meta=True)


def test_rule_sources(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    install = tmp_path / "design"
    old = tmp_path / "releases" / "v1" / "design"
    for target, value in ((install, "needle current condition"), (old, "needle historical condition")):
        (target / "schemas").mkdir(parents=True)
        (target / "SKILL.md").write_text("identical skill body")
        (target / "schemas" / "rule.json").write_text(json.dumps({"condition": value}))
        (target / "scripts").mkdir()
        (target / "scripts" / "excluded.json").write_text("needle script")
    request["skills"] = ["design"]
    p = session("known")
    inject(p, install, "identical skill body", "v1")
    p = session("unknown")
    inject(p, install, "identical skill body")
    add_assistant(p, [use("Read", "rule", file_path=str(install / "schemas/rule.json"))])
    add_user_tool_result(p, "rule", "2\tneedle logged condition")
    rules = [e for e in collect()["evidence"] if e.get("skill") == "design"]
    current = next(e for e in rules if "needle current condition" in e["text"])
    historical = next(e for e in rules if "needle historical condition" in e["text"])
    excerpt = next(e for e in rules if "needle logged condition" in e["text"])
    assert current["version"] == "事发版本未核实"
    assert historical["version"] == "v1" and historical["verified_scope"] == "file"
    assert excerpt["verified_scope"] == "excerpt" and excerpt["line_no"] == 5
    assert not any("excluded.json" in e.get("path", "") for e in rules)


def test_rule_selection(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    request["skills"] = ["card"]
    for name in ("card", "writer", "timeline", "unrelated", "missing"):
        path = session(name)
        install = tmp_path / name
        if name != "missing":
            install.mkdir()
            (install / "SKILL.md").write_text(f"{name} rule body")
        inject(path, install, "needle injection")
        if name == "writer":
            add_assistant(path, [use("Write", "w", file_path=".pev/spec.md", content="needle")])
            add_user_tool_result(path, "w", "written")
    assert {e["skill"] for e in collect()["evidence"] if "skill" in e} == {"card", "writer"}
    request["timeline_sessions"] = ["timeline", "missing"]
    rules = [e for e in collect()["evidence"] if "skill" in e]
    assert {e["skill"] for e in rules} == {"card", "writer", "timeline", "missing"}
    assert {e["verified_scope"] for e in rules if e["skill"] == "missing"} == {"excerpt"}


def test_scoped_search(corpus):
    request, _, artifacts, root, session, collect = corpus
    (root / "extra.md").write_text("before\nextra artifact\nafter")
    (artifacts / "project" / "prd.md").write_text("extra current requirement")
    p = session("source")
    add_user_typed(p, "needle")
    add_assistant(p, [use("Read", "r", file_path="prd.md"),
                      use("Agent", "a", prompt="review"),
                      {"type": "thinking", "thinking": "extra thinking"}])
    add_user_tool_result(p, "r", "1\textra requirement")
    add_user_tool_result(p, "a", "extra review")
    request["searches"] = [
        {"scope": scope, "terms": ["extra"], "purpose": scope, **options}
        for scope, options in [
            ("artifacts", {}), ("requirements", {}), ("reviews", {}),
            ("session", {"session_id": "source", "start_line": 4, "end_line": 4}),
            ("skill", {"skill": "missing"}),
        ]
    ] + [
        {"scope": "session", "session_id": "source", "start_line": 4, "end_line": 5,
         "purpose": "line types"},
        {"scope": "artifacts", "terms": ["absent"], "purpose": "zero"},
        {"scope": "sessions", "terms": ["extra thinking"], "purpose": "all sessions"},
    ]
    pack = collect()
    logs = pack["selection"]["searches"]
    assert [log["hit_count"] for log in logs] == [1, 2, 1, 1, None, 2, 0, 1]
    assert logs[4]["status"] == "unavailable" and logs[6]["status"] == "complete"
    items = {e["id"]: e for e in pack["evidence"]}
    assert any("/receipt/" in items[i]["locator"] and "extra requirement" in items[i]["text"]
               for i in logs[1]["evidence_ids"])
    assert "before" in items[logs[0]["evidence_ids"][0]]["text"]
    assert "extra thinking" in items[logs[3]["evidence_ids"][0]]["text"]
    assert [(items[i]["line_no"], items[i]["text"]) for i in logs[5]["evidence_ids"]] == [
        (4, "assistant"), (5, "user")]


def test_budget_repeat(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    request["skills"] = ["design"]
    install = tmp_path / "design"
    install.mkdir()
    (install / "SKILL.md").write_text(("unrelated rule line\n" * 100) + "needle rule")
    p = session("writer")
    inject(p, install, "rule body")
    add_assistant(p, [use("Write", "w", file_path=".pev/spec.md", content="needle write"),
                      {"type": "thinking", "thinking": "needle " + "x" * 80}])
    add_user_tool_result(p, "w", "written")
    pack = collect(max_chars=500, max_thinking_chars=12, rule_context=1)
    assert collect(max_chars=500, max_thinking_chars=12, rule_context=1) == pack
    assert any(e["kind"] == "write" for e in pack["evidence"])
    budget = pack["selection"]["budget"]
    assert budget["after_chars"] <= 500
    assert {item["reason"] for item in budget["changes"]} >= {"rule_context", "thinking_limit"}


def test_offline_entry(corpus, tmp_path):
    import subprocess
    import sys

    request, archive, artifacts, _, _, _ = corpus
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request))
    before = {p: p.read_bytes() for root in (archive, artifacts)
              for p in root.rglob("*") if p.is_file()}
    parts = [sys.executable, "-m", "collector.evidence_collection", "--request",
             str(request_file), "--archive-root", str(archive), "--artifacts-root", str(artifacts)]
    first, second = (tmp_path / name / "pack.json" for name in ("one", "two"))
    for path in (first, second):
        subprocess.run([*parts, "--output", str(path)], check=True)
    assert first.read_bytes() == second.read_bytes()
    assert all(p.read_bytes() == raw for p, raw in before.items())
    result = subprocess.run([*parts, "--output", str(next(iter(before)))], capture_output=True)
    assert result.returncode != 0
    assert all(p.read_bytes() == raw for p, raw in before.items())
    request["candidate"]["line"] = 999
    request_file.write_text(json.dumps(request))
    invalid = tmp_path / "invalid" / "pack.json"
    result = subprocess.run([*parts, "--output", str(invalid)], capture_output=True)
    assert result.returncode != 0
    assert "anchor_line_out_of_range" in invalid.read_text()


def test_rule_sources_only_explicit_commit_proves_other_files(corpus, tmp_path):
    from test_rules import _git, _head

    request, _, _, _, session, collect = corpus
    repo = tmp_path / "repo"
    install = repo / "design"
    (install / "schemas").mkdir(parents=True)
    (install / "SKILL.md").write_text("identical skill body")
    rule = install / "schemas" / "rule.json"
    rule.write_text('{"rule":"needle old"}')
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "old")
    commit = _head(repo)
    rule.write_text('{"rule":"needle new"}')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "new")
    request["skills"] = ["design"]
    inject(session("old"), install, f"identical skill body\npev-skill-commit: {commit}")
    inject(session("unknown"), install, "identical skill body")
    rules = {e["version"]: e for e in collect()["evidence"]
             if e["kind"] == "rule" and e["path"] == "schemas/rule.json"}
    assert "needle old" in rules[commit]["text"]
    assert "needle new" in rules["事发版本未核实"]["text"]


def test_default_pack_preserves_hits_larger_than_old_limits(corpus):
    _, _, _, _, session, collect = corpus
    text = "needle " + "x" * 250_000
    add_assistant(session("reviewer"), [{"type": "thinking", "thinking": text}])
    pack = collect()
    assert next(e["text"] for e in pack["evidence"] if e["kind"] == "thinking") == text
    budget = pack["selection"]["budget"]
    assert budget["before_chars"] == budget["after_chars"] and not budget["changes"]


def test_budget_repeat_exact_fit_and_one_item_over(corpus):
    _, _, _, _, session, collect = corpus
    p = session("verbose")
    add_assistant(p, [{"type": "text", "text": "needle summary"}])
    unpacked = collect()
    size = unpacked["selection"]["budget"]["after_chars"]
    assert collect(max_chars=size)["selection"]["budget"]["changes"] == []
    trimmed = collect(max_chars=size - 1)
    [change] = trimmed["selection"]["budget"]["changes"]
    summary = next(e for e in unpacked["evidence"] if e["kind"] == "assistant_text")
    assert change["id"] == summary["id"]
    assert {e["kind"] for e in trimmed["evidence"]} == {"entry", "anchor"}


def test_historical_reads_only_count_available_text_and_preserve_original_lines(corpus):
    request, _, _, _, session, collect = corpus
    path = session("writer")
    add_assistant(path, [use("Read", "good", file_path="docs/old.md"),
                         use("Read", "bad", file_path="docs/failed.md"),
                         use("Read", "external", file_path="/private/other.md")])
    add_user_tool_result(path, "good", "123\tC03 first\n226\tneedle\nC030 other ID\nneedle without number")
    add_user_tool_result(path, "external", "9\tneedle")
    add_user_tool_result(path, "bad", "8\tneedle")
    rows = path.read_text().splitlines()
    bad = json.loads(rows[-1])
    bad["message"]["content"][0]["is_error"] = True
    path.write_text("\n".join(rows[:-1] + [json.dumps(bad)]) + "\n")
    body = json.dumps({"evidence": [{"claim": "needle", "evidence": "PRD C03"}]})
    add_assistant(path, [use("Edit", "design", file_path="spec.json", new_string=body)])
    line = len(path.read_text().splitlines())
    add_user_tool_result(path, "design", "updated")
    add_assistant(path, [use("Read", "late", file_path="docs/later.md")])
    add_user_tool_result(path, "late", "333\tneedle")
    add_user_typed(path, "why needle?")
    request["entry"] = {"session_id": "writer", "line": len(path.read_text().splitlines())}
    request["candidate"] = {"name": "needle", "terms": ["needle"],
                            "write": {"session_id": "writer", "line": line, "block": 1}}
    pack = collect()
    hits = [e for e in pack["evidence"] if e["kind"] == "historical_read_hit"]
    assert {(e["document_line"], e["text"]) for e in hits} == {
        (123, "C03 first"), (226, "needle"), (None, "needle without number")}
    assert {e["path"] for e in hits} == {"docs/old.md"}
    assert pack["selection"]["cited_ids"] == ["C03"]
    request["candidate"]["terms"] = ["C03"]
    with pytest.raises(ValueError, match="user entry"):
        collect()


def test_plain_question_finds_quoted_phrase_and_design_without_known_write(corpus):
    from collector.evidence_collection import collect_query
    _, archive, _, _, session, _ = corpus
    path = session("history")
    add_assistant(path, [use("Write", "w", file_path="design.md", content="Foo stores 无内容引用")])
    with path.open("a") as f:
        f.write(json.dumps({"type": "attachment", "attachment": {
            "type": "queued_command", "origin": {"kind": "human"}, "prompt": "请解释无内容引用的 `Foo`"}}) + "\n")
    pack = collect_query("‘无内容引用的 `Foo`’是什么意思？", archive / "project")
    assert {e["kind"] for e in pack["evidence"]} == {"user_message", "write"}
    assert any("/attachment/prompt/" in e["locator"] for e in pack["evidence"])


def test_query_follows_event_time_across_sessions_and_places_undated_hits_last(corpus):
    from collector.evidence_collection import collect_query
    _, archive, _, _, session, _ = corpus
    late = session("a")
    add_assistant(late, [{"type": "text", "text": "needle undated"}], ts=None)
    add_assistant(late, [{"type": "text", "text": "needle later"}], ts="2026-12-01T02:00:00Z")
    early = session("z")
    add_assistant(early, [use("Write", "w", file_path="plan.md", content="needle earlier")],
                  ts="2026-12-01T09:00:00+08:00")
    hits = collect_query("needle", archive / "project")["evidence"]
    assert [hit["text"] for hit in hits] == ["needle earlier", "needle later", "needle undated"]


def test_quoted_question_links_only_earlier_evidence(tmp_path):
    from collector.evidence_collection import collect_quoted_context

    workdir = tmp_path / "project"
    workdir.mkdir()
    (workdir / "note.md").write_text("before\nfirst source line\nsecond source line\n")
    log = make_session(tmp_path / "logs", workdir, "session")
    answer = [{"type": "text", "text": "需要**同时提交**。见 `note.md:2-3`"}]
    add_assistant(log, answer)
    add_user_typed(log, "```需要同时提交``` 为什么？", cwd=str(workdir))
    add_assistant(log, answer)
    pack = collect_quoted_context("为什么？", log.parent, workdir)
    question, reply, current = pack["evidence"]
    assert reply["line_no"] < question["line_no"]
    assert current["kind"] == "current_file"
    assert "first source line" in current["text"] and "second source line" in current["text"]
    assert [(link["source"], link["target"]) for link in pack["links"]] == [
        (question["id"], reply["id"]), (reply["id"], current["id"])]
    assert pack["gaps"] == []


def test_ambiguous_source_does_not_establish_provenance(tmp_path):
    from collector.evidence_collection import collect_quoted_context

    log = make_session(tmp_path, tmp_path, "session")
    for path in ("one.md", "two.md"):
        add_assistant(log, [{"type": "text", "text": f"按需清理，见 `{path}:1`"}])
    add_user_typed(log, "“按需清理”是什么意思？", cwd=str(tmp_path))
    pack = collect_quoted_context("是什么意思？", log.parent, tmp_path)
    assert pack["links"] == []
    assert len(pack["gaps"][0]["candidates"]) == 2


def test_matching_receipt_preserves_the_readers_historical_version(tmp_path):
    from collector.evidence_collection import collect_quoted_context

    log = make_session(tmp_path, tmp_path, "session")
    doc = tmp_path / "spec.md"
    doc.write_text("new version")
    add_assistant(log, [{"type": "tool_use", "name": "Read", "id": "r",
                         "input": {"file_path": str(doc)}}])
    add_user_tool_result(log, "r", "8\t旧版本中的一句话")
    add_user_typed(log, "“旧版本中的一句话” 为什么？", cwd=str(tmp_path))
    pack = collect_quoted_context("为什么？", log.parent, tmp_path)
    hit = pack["evidence"][1]
    assert hit["text"] == "旧版本中的一句话"
    assert (hit["document_line"], hit["read_line"]) == (8, 3)
    assert pack["links"][0]["relation"] == "same_text_in_prior_read"


def test_uncited_reply_preserves_prompt_and_only_pre_reply_successful_reads(tmp_path):
    from collector.evidence_collection import collect_quoted_context

    log = make_session(tmp_path, tmp_path, "session")
    doc = tmp_path / "old.md"  # Historical receipts remain usable after the file disappears.
    def read(call_id, text, failed=False):
        add_assistant(log, [use("Read", call_id, file_path=str(doc))])
        with log.open("a") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": call_id, "content": text,
                 "is_error": failed}]}}) + "\n")

    read("old", "8\t旧约定允许重复。")
    read("failed", "9\t旧约定允许重复。", failed=True)
    add_user_typed(log, '"旧约定允许重复" 什么意思？', cwd=str(tmp_path))
    add_assistant(log, [{"type": "text", "text": "可以再提交一次。"}])
    read("late", "10\t旧约定允许重复。")
    add_user_typed(log, "“可以再提交一次” 为什么？", cwd=str(tmp_path))
    pack = collect_quoted_context("为什么？", log.parent, tmp_path)
    assert pack["gaps"] == []
    items = {item["kind"]: item for item in pack["evidence"]}
    hits = [item for item in pack["evidence"] if item["kind"] == "historical_read_hit"]
    assert [(hit["tool_use_id"], hit["document_line"]) for hit in hits] == [("old", 8)]
    assert any(edge["source"] == items["prior_user_message"]["id"] and
               edge["target"] == hits[0]["id"] for edge in pack["links"])


def test_unrelated_reads_do_not_close_an_uncited_reply_gap(tmp_path):
    from collector.evidence_collection import collect_quoted_context

    log = make_session(tmp_path, tmp_path, "session")
    add_assistant(log, [use("Read", "r", file_path=str(tmp_path / "source.md"))])
    add_user_tool_result(log, "r", "1\t这是另一件事。")
    add_user_typed(log, "解释一下。", cwd=str(tmp_path))
    add_assistant(log, [{"type": "text", "text": "允许重试。"}])
    add_user_typed(log, "“允许重试”依据是什么？", cwd=str(tmp_path))
    pack = collect_quoted_context("依据是什么？", log.parent, tmp_path)
    assert pack["gaps"][0]["historical_read_search"] == "no_literal_match_before_reply"
    assert not any(item["kind"] == "historical_read_hit" for item in pack["evidence"])


@pytest.mark.parametrize("use_state", [False, True])
def test_entry_links_find_upstream_writer_without_preset_names(corpus, use_state):
    request, _, _, root, session, collect = corpus
    stage = root / "alpha"
    previous = root / "beta"
    for folder in (stage, previous):
        (folder / "iterations").mkdir(parents=True)
    anchor = stage / "output" / "result.md"
    anchor.parent.mkdir()
    anchor.write_text("> 上游：`.pev/beta/input.md` · 迭代 2\nneedle evidence#REF-17")
    if use_state:
        anchor.write_text("title\nneedle evidence#REF-17")
        (stage / "state.json").write_text(json.dumps({"upstream_source": ".pev/beta/input.md", "iteration": 2}))
    (stage / "iterations/02-artifact.json").write_text(json.dumps({"evidence": [
        {"id": "REF-17", "claim": "TraceHandle", "evidence": "original reason Q42 BasisHandle"}]}))
    (previous / "input.md").write_text("> 上游：`.pev/alpha/output/result.md` · 迭代 3")
    (previous / "iterations/03-artifact.json").write_text("{}")
    request["candidate"]["file"] = ".pev/alpha/output/result.md"
    for sid, ts in [("prior", "2000-01-01T01:00:00Z"), ("later", "2099-01-01T01:00:00Z")]:
        path = session(sid)
        add_assistant(path, [use("Write", "w", file_path=".pev/beta/iterations/03-artifact.json",
                                 content="unrelated literal")], ts=ts)
        add_user_tool_result(path, "w", "written", ts=ts)
        add_assistant(path, [{"type": "text", "text": "Completed [report](.pev/beta/input.md)."}], ts=ts)
    pack = collect()
    assert pack["selection"]["anchor_terms"] == ["REF-17", "TraceHandle", "BasisHandle"]
    assert any(link.get("local_refs") == ["Q42"] for link in pack["selection"]["artifact_links"])
    assert any(e["kind"] == "write" and "unrelated literal" in e["text"] for e in pack["evidence"])
    assert {e["session_id"] for e in pack["evidence"] if e.get("cited_paths")} == {"prior"}
    assert {w["session_id"] for w in pack["selection"]["upstream_writes"]} == {"prior"}
    assert any(e["kind"] == "artifact_link" and "original reason" in e["text"] for e in pack["evidence"])
    assert any(g["reason"] == "upstream_cycle" for g in pack["gaps"])


@pytest.mark.parametrize("mode", ["sync", "async", "wrong_task"])
def test_review_report_keeps_only_original_delegation(corpus, mode):
    request, _, _, _, session, collect = corpus
    path = session("reviewer")
    prompt = "检查颜色说明的首段和末段"
    report = "第一段\nneedle\n最后一段"
    add_assistant(path, [use("Agent", "D", prompt=prompt),
                         use("Agent", "H", prompt="另一项评审")])
    if mode == "sync":
        add_user_tool_result(path, "D", report)
    else:
        for call, task in [("D", "T"), ("H", "other")]:
            row = {"type": "user", "toolUseResult": {"isAsync": True, "agentId": task},
                   "message": {"content": [{"type": "tool_result", "tool_use_id": call,
                                            "content": "started"}]}}
            with path.open("a") as out:
                print(json.dumps(row), file=out)
        origin = {"handbackReportText": report, "handbackToolUseId": "H",
                  "senderTaskId": "T" if mode == "async" else "unknown"}
        with path.open("a") as out:
            print(json.dumps({"type": "user", "isMeta": True, "origin": origin,
                              "message": {"content": "已交回"}}), file=out)
    evidence = collect()["evidence"]
    review, = [e for e in evidence if e["kind"] == "review"]
    assert review["text"] == report
    prompts = [e for e in evidence if e["kind"] == "review_prompt"]
    if mode == "wrong_task":
        assert prompts == [] and "call_locator" not in review
    else:
        original, = prompts
        assert (original["text"], original["tool_use_id"]) == (prompt, "D")
        assert review["call_locator"] == original["locator"]

    # A report discovered only during follow-up still needs its original delegation.
    request["candidate"].update(terms=["first"], line=1)
    request["searches"] = [{"scope": "reviews", "terms": ["needle"], "purpose": "review context"}]
    pack = collect()
    [log] = pack["selection"]["searches"]
    assert log["hit_count"] == 1
    found = [e for e in pack["evidence"] if e["id"] in log["evidence_ids"]]
    [full_report] = [e for e in found if e["kind"] == "review"]
    assert full_report["text"] == report
    assert [e["text"] for e in found if e["kind"] == "review_prompt"] == (
        [] if mode == "wrong_task" else [prompt])


def test_rule_selection_reads_each_runs_files(corpus, tmp_path):
    from pathlib import Path

    request, archive, _, _, session, collect = corpus
    request["skills"] = ["alpha"]
    for sid, skill in (("start", "alpha"), ("written", "beta"), ("later", "gamma"),
                       ("decoy", "beta")):
        path = session(sid)
        install = tmp_path / sid / skill
        rules = install / "references"
        rules.mkdir(parents=True)
        (install / "SKILL.md").write_text("shared body")
        for filename in ("guide.md", "limits.json", "helper.py"):
            (rules / filename).write_text(f"{sid} {filename}")
        (rules / "tests").mkdir()
        (rules / "tests" / "guide.md").write_text("irrelevant")
        inject(path, install, "shared body")
        if sid == "written":
            add_assistant(path, [use("Write", "w", file_path=".pev/spec.md", content="needle")])
            add_user_tool_result(path, "w", "ok")
        if sid == "decoy":
            add_assistant(path, [{"type": "thinking", "thinking": "needle only"}])

    for timeline, expected in (([], {"alpha": "start", "beta": "written"}),
                               (["later"], {"alpha": "start", "beta": "written", "gamma": "later"})):
        request["timeline_sessions"] = timeline
        pack = collect()
        rules = [e for e in pack["evidence"] if e["kind"] == "rule"]
        assert {(e["skill"], e["path"]) for e in rules} == {
            (skill, name) for skill in expected
            for name in ("SKILL.md", "references/guide.md", "references/limits.json")}
        for e in rules:
            sid = expected[e["skill"]]
            source = Path(e["file_source"])
            assert source == tmp_path / sid / e["skill"] / e["path"]
            assert source.read_text() == e["text"].split("| ", 1)[1]
            assert e["version"] == "事发版本未核实"
            [basis] = e["basis"]
            origin, line = basis.split("#L")
            assert origin == sid
            log = archive / pack["selection"]["sessions"][origin]
            assert str(tmp_path / sid / e["skill"]) in log.read_text().splitlines()[int(line) - 1]


@pytest.mark.parametrize("cut", range(8))
def test_budget_keeps_each_higher_priority_class(corpus, tmp_path, cut):
    request, _, artifacts, root, session, collect = corpus
    classes = [
        {"anchor", "entry"}, {"user_message"}, {"write", "write_result"},
        {"review", "review_prompt"}, {"rule", "rule_injection"},
        {"requirement", "requirement_excerpt"}, {"state"}, {"thinking"}, {"assistant_text"},
    ]
    (root / "state.json").write_text('{"status":"pending"}')
    (artifacts / "project" / "prd.md").write_text("specification")
    install = tmp_path / "stage"
    install.mkdir()
    (install / "SKILL.md").write_text("needle")
    p = session("writer")
    inject(p, install, "instruction")
    add_user_typed(p, "needle decision")
    add_assistant(p, [use("Write", "w", file_path=".pev/spec.md", content="needle"),
                      use("Read", "r", file_path="prd.md"), use("Agent", "a", prompt="check"),
                      {"type": "thinking", "thinking": "needle thought"},
                      {"type": "text", "text": "needle summary"}])
    for key, value in (("w", "ok"), ("r", "specification"), ("a", "needle review")):
        add_user_tool_result(p, key, value)
    all_items = collect()["evidence"]
    assert {e["kind"] for e in all_items} == set.union(*classes)
    keep = [e for e in all_items if e["kind"] in set.union(*classes[:cut + 1])]
    limited = collect(max_chars=sum(len(e["text"]) for e in keep))
    assert {e["id"] for e in limited["evidence"]} == {e["id"] for e in keep}


def test_rule_selection_missing_tree_keeps_only_matching_lines(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    request["skills"] = ["temporary"]
    inject(session("temporary"), tmp_path / "temporary", "before\nneedle condition\nafter")
    [excerpt] = [e for e in collect()["evidence"] if e["kind"] == "rule_injection"]
    assert excerpt["text"].splitlines() == ["→    4| needle condition"]


@pytest.mark.parametrize("hit", [1, 6, 12])
def test_writes_and_blocks_reopen_exact_context(corpus, hit):
    request, _, _, root, session, collect = corpus
    rows = [f"row {i}" for i in range(1, 13)]
    rows[hit - 1] += " needle"
    body = "\n".join(rows)
    request["candidate"]["line"] = hit
    for name in ("spec.md", "copy.json"):
        (root / name).write_text(body)
    p = session("writer")
    add_assistant(p, [use("Write", "w", file_path=".pev/spec.md", content=body),
                      use("Edit", "e", file_path=".pev/copy.json", new_string=body),
                      use("MultiEdit", "m", file_path=".pev/copy.json", edits=[{"new_string": body}])])
    for tool_id in ("m", "w", "e"):
        add_user_tool_result(p, tool_id, tool_id)
    items = [e for e in collect()["evidence"] if e["kind"] in {"write", "anchor", "artifact"}]
    assert len(items) == 6  # The archived writer also supplies a historical anchor.
    for item in items:
        if "block" in item:
            log = json.loads(p.read_text().splitlines()[item["line_no"] - 1])
            call = log["message"]["content"][item["block"] - 1]
            assert call["id"] == item["tool_use_id"]
            value = call["input"]
            for key in item.get("field", "content").split("/"):
                value = value[int(key)] if key.isdigit() else value[key]
            original = value.splitlines()
            assert item["body_line"] == hit
        else:
            original = (root.parent.parent / item["path"]).read_text().splitlines()
            assert item["line_no"] == hit
        assert item["text"].splitlines() == [
            f"{'→ ' if i == hit else '  '}{i:>4}| {original[i - 1]}"
            for i in range(max(1, hit - 3), min(len(original), hit + 3) + 1)]


def test_scoped_search_can_reopen_archived_skill_excerpt(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    request["skills"] = ["temporary"]
    path = session("used")
    install = tmp_path / "temporary"
    inject(path, install, "needle")
    add_assistant(path, [use("Read", "r", file_path=str(install / "references/guide.md"))])
    add_user_tool_result(path, "r", "7\tbefore\n8\tspecial detail\n9\tafter")
    request["searches"] = [{"scope": "skill", "skill": "temporary", "terms": ["special"],
                            "purpose": "inspect archived excerpt"}]
    pack = collect()
    [log] = pack["selection"]["searches"]
    assert log["status"] == "partial" and log["hit_count"] == 1
    [hit] = [e for e in pack["evidence"] if e["id"] in log["evidence_ids"]]
    assert hit["session_id"] == "used" and hit["line_no"] == 5 and hit["block"] == 1
    assert [row.split("| ", 1)[1] for row in hit["text"].splitlines()] == [
        "7\tbefore", "8\tspecial detail", "9\tafter"]


def test_budget_shortens_less_frequent_card_skill_first(corpus, tmp_path):
    request, _, _, _, session, collect = corpus
    request["skills"] = ["card"]
    request["timeline_sessions"] = ["history"]
    for sid, skill in (("card", "card"), ("history", "other")):
        install = tmp_path / skill
        install.mkdir()
        (install / "SKILL.md").write_text("padding\n" * 12 + "needle")
        inject(session(sid), install, "rule body")
    full = collect()
    limited = collect(max_chars=full["selection"]["budget"]["after_chars"] - 1)
    rules = {e["skill"]: e for e in limited["evidence"] if e["kind"] == "rule"}
    assert rules["card"]["verified_scope"] == "current_file_excerpt"
    assert rules["other"]["verified_scope"] == "current_file"
    assert rules["other"]["text"] == next(e["text"] for e in full["evidence"]
                                          if e["kind"] == "rule" and e["skill"] == "other")


def test_rule_sources_unavailable_release_falls_back_to_actual_commit(corpus, tmp_path):
    from test_rules import _git, _head

    request, _, _, _, session, collect = corpus
    request["skills"] = ["design"]
    repo = tmp_path / "repo"
    install = repo / "design"
    install.mkdir(parents=True)
    (install / "SKILL.md").write_text("archived condition")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial")
    commit = _head(repo)
    inject(session("deployed"), install, f"pev-skill-commit: {commit}", release="missing")
    [rule] = [e for e in collect()["evidence"] if e["kind"] == "rule"]
    assert rule["version"] == commit
    assert rule["file_source"] == f"{repo}:{commit}:design/SKILL.md"
    assert rule["basis"] == ["deployed#L3"]
    import subprocess
    original = subprocess.check_output(["git", "-C", str(repo), "show", f"{commit}:design/SKILL.md"],
                                       text=True)
    assert rule["text"].split("| ", 1)[1] == original


@pytest.mark.parametrize("link", ["body", "literal", "quote", "snapshot", "thinking", "summary", "review"])
def test_related_sessions_only_collect_the_referenced_round(corpus, link):
    _, _, artifacts, root, session, collect = corpus
    folder = root / "stage"
    (folder / "iterations").mkdir(parents=True)
    (folder / "output.md").write_text("needle unique phrase in the output")
    (folder / "state.json").write_text('{"status":"pending"}')
    (folder / "iterations" / "v1.json").write_text('{"decisions":[{"id":"d1","decision":"wait"}]}')
    prd = artifacts / "project" / "input.md"
    prd.write_text("original\nsecond line")
    p = session("source")
    add_user_typed(p, "Keep the attachments")
    add_assistant(p, [use("Read", "s", file_path=".pev/stage/state.json"),
                      use("Read", "r", file_path="input.md")])
    add_user_tool_result(p, "s", "pending")
    add_user_tool_result(p, "r", "original")
    if link in ("body", "snapshot"):
        target = "other.md" if link == "body" else ".pev/stage/output.md"
        add_assistant(p, [use("Write", "w", file_path=target,
                              content="needle" if link == "body" else "different")])
        add_user_tool_result(p, "w", "ok")
    elif link in ("literal", "quote"):
        add_user_typed(p, "needle" if link == "literal" else "unique phrase in the output")
    elif link == "review":
        add_assistant(p, [use("Agent", "a", prompt="read it")])
        add_user_tool_result(p, "a", "needle")
    else:
        kind = "thinking" if link == "thinking" else "text"
        add_assistant(p, [{"type": kind, kind: "needle"}])
    pack = collect()
    related = link in ("body", "literal", "quote", "snapshot")
    assert ("source" in pack["selection"]["related_sessions"]) == related
    for kind in ("user_message", "requirement", "state", "decision"):
        assert any(e["kind"] == kind for e in pack["evidence"]) == related


def test_scoped_search_same_term_returns_only_requested_sources(corpus, tmp_path):
    request, _, artifacts, root, session, collect = corpus
    request["skills"] = ["chosen", "decoy"]
    def body(label):
        return "\n".join(f"{label} {n}" + (" shared" if n == 5 else "") for n in range(1, 10))

    for skill in request["skills"]:
        install = tmp_path / skill
        install.mkdir()
        (install / "SKILL.md").write_text(body(skill))
        inject(session(skill), install, "instructions")
    (root / "extra.md").write_text(body("artifact"))
    (artifacts / "project" / "input.md").write_text(body("requirement"))
    p = session("source")
    add_user_typed(p, "needle")
    add_assistant(p, [use("Read", "r", file_path="input.md"), use("Agent", "a", prompt="review")])
    add_user_tool_result(p, "r", "read")
    add_user_tool_result(p, "a", body("review"))
    add_assistant(p, [{"type": "thinking", "thinking": body("thought")}])
    add_assistant(session("other"), [{"type": "text", "text": body("outside range")}])
    scopes = [("requirements", {}, ["requirement"]), ("skill", {"skill": "chosen"}, ["chosen"]),
              ("artifacts", {}, ["artifact"]), ("reviews", {}, ["review"]),
              ("session", {"session_id": "source", "start_line": 7, "end_line": 7}, ["thought"]),
              ("sessions", {}, ["review", "thought", "outside range"])]
    request["searches"] = [dict(scope=scope, terms=["shared"], purpose=scope, **options)
                           for scope, options, _ in scopes]
    pack = collect()
    by_id = {e["id"]: e for e in pack["evidence"]}
    for log, (_, _, labels) in zip(pack["selection"]["searches"], scopes):
        assert log["status"] == "complete" and log["hit_count"] == len(labels)
        hits = [by_id[i] for i in log["evidence_ids"] if by_id[i]["kind"] == "search_hit"]
        assert {e["text"] for e in hits} == {
            "\n".join(f"{'→ ' if n == 5 else '  '}{n:>4}| {row}"
                      for n, row in enumerate(body(label).splitlines(), 1) if 2 <= n <= 8)
            for label in labels}
    limited = collect(max_chars=120)
    retained = {e["id"] for e in limited["evidence"]}
    for log in limited["selection"]["searches"]:
        assert set(log["omitted_evidence_ids"]) == set(log["evidence_ids"]) - retained
    assert limited["selection"]["budget"]["after_chars"] <= 120


def test_collection_range_ends_inside_an_active_session(corpus):
    request, _, _, _, session, collect = corpus
    request["time_range"] = {"start": "2020-01-01T00:00:00Z", "end": "2027-01-01T00:00:00Z",
                             "basis": "freeze at the final incident question"}
    p = session("continuing")
    add_user_typed(p, "needle original")
    add_assistant(p, [use("Write", "later", file_path=".pev/spec.md",
                          content="needle withheld text")], ts="2028-01-01T00:00:00Z")
    add_user_typed(p, "needle withheld reply", ts="2028-01-01T00:00:01Z")
    add_user_tool_result(p, "later", "withheld receipt", ts="2028-01-01T00:00:02Z")
    request["searches"] = [{"scope": "sessions", "terms": ["withheld"], "purpose": "boundary"}]
    pack = collect()
    assert any(e["text"] == "needle original" for e in pack["evidence"])
    assert all("withheld" not in e["text"] for e in pack["evidence"])
    assert pack["selection"]["searches"][0]["hit_count"] == 0
    assert "continuing" not in pack["selection"]["anchor_writers"]


def test_directory_upstream_recovers_original_write_and_its_reasoning(corpus):
    request, _, _, root, session, collect = corpus
    anchor = root / "final.md"
    anchor.write_text("> 上游：`.pev/middle/output/`\nneedle")
    request["candidate"]["file"] = ".pev/final.md"
    middle = root / "middle"
    (middle / "output").mkdir(parents=True)
    (middle / "state.json").write_text(json.dumps({"upstream_source": ".pev/early/design.md"}))
    early = root / "early"
    (early / "iterations").mkdir(parents=True)
    (early / "design.md").write_text("> 上游：`.pev/source.md` · 迭代 1")
    (early / "iterations/01-artifact.json").write_text("{}")
    (root / "source.md").write_text("source")
    p = session("author")
    ts = "2020-01-01T00:00:00Z"
    add_assistant(p, [{"type": "thinking", "thinking": "another decision"}], ts=ts)
    add_assistant(p, [{"type": "thinking", "thinking": "reason for the first draft"}], ts=ts)
    add_assistant(p, [use("Write", "w", file_path=".pev/early/iterations/01-artifact.json",
                          content="first draft wording")], ts=ts)
    rows = [json.loads(row) for row in p.read_text().splitlines()]
    for row in rows[-2:]:
        row["message"]["id"] = "shared-response"
    p.write_text("".join(json.dumps(row) + "\n" for row in rows))
    add_user_tool_result(p, "w", "created", ts=ts)
    pack = collect()
    writes = [e for e in pack["evidence"] if e["kind"] == "write" and "first draft wording" in e["text"]]
    assert writes and writes[0]["tool_use_id"] == "w"
    thoughts = [e for e in pack["evidence"] if e["kind"] == "thinking"]
    assert [(e["text"], e["line_no"]) for e in thoughts] == [("reason for the first draft", 4)]
    assert any(link.get("from") == ".pev/middle/state.json" for link in pack["selection"]["artifact_links"])


@pytest.mark.parametrize("case", ["full", "partial", "failed", "missing", "ambiguous", "late", "escape"])
def test_review_reads_follow_only_the_paired_agent(corpus, case):
    request, _, _, _, session, collect = corpus
    parent = session("parent")
    folder = parent.with_suffix("") / "subagents"
    folder.mkdir(parents=True)
    for agent in ("selected", "other"):
        call = "delegate-" + agent
        add_assistant(parent, [use("Agent", call, prompt="Inspect the document")])
        receipt = {"isAsync": True, "agentId": "selected" if case == "ambiguous" else agent}
        with parent.open("a") as stream:
            print(json.dumps({"type": "user", "timestamp": "2026-11-28T11:05:01Z",
                              "toolUseResult": receipt, "message": {"content": [
                                  {"type": "tool_result", "tool_use_id": call, "content": "started"}]}}), file=stream)
        path = folder / f"agent-{agent}.jsonl"
        if case == "missing" and agent == "selected":
            continue
        if case == "escape" and agent == "selected":
            path.symlink_to(parent.parent / "unrelated.jsonl")
        path.touch()
        add_assistant(path, [use("Read", "r", file_path="/fixture/project/input.md", offset=2)], agentId=agent)
        line = "2\t" + agent if case == "partial" else "1\tfirst\n2\t" + agent
        with path.open("a") as stream:
            print(json.dumps({"type": "user", "agentId": agent,
                              "timestamp": "2026-11-28T11:09:00Z" if case == "late" else "2026-11-28T11:06:00Z",
                              "toolUseResult": {"file": {"filePath": "/fixture/project/input.md", "totalLines": 2}},
                              "message": {"content": [{"type": "tool_result", "tool_use_id": "r",
                                                       "is_error": case == "failed", "content": line}]}}), file=stream)
    with parent.open("a") as stream:
        print(json.dumps({"type": "user", "timestamp": "2026-11-28T11:07:00Z",
                          "origin": {"handbackReportText": "needle", "senderTaskId": "selected"},
                          "message": {"content": "done"}}), file=stream)
    pack = collect()
    reads = [e for e in pack["evidence"] if e["kind"] == "review_read"]
    if case in {"full", "partial", "failed"}:
        [item] = reads
        assert item["read_status"] == case and item["agent_id"] == "selected"
        assert item["request_locator"].endswith("#L1/B1")
        assert item["locator"].endswith("#L2/B1") and "other" not in item["text"]
        assert item["requested_path"] == "/fixture/project/input.md"
        if case != "failed":
            assert item["returned_lines"] == ([2, 2] if case == "partial" else [1, 2])
    else:
        assert not reads
        assert any(g["reason"].startswith("review_read_") for g in pack["gaps"])


def test_pasted_requirement_without_quotes_finds_original_delivery_before_explanation(tmp_path):
    from collector.evidence_collection import collect_packet_context
    path = make_session(tmp_path / "projects", tmp_path / "target", "s")
    add_assistant(path, [dict(type="text", text="已交付。清空后仍保留少量**索引信息**，防止重放。")])
    add_user_typed(path, "为什么有这个功能？")
    add_assistant(path, [dict(type="text", text="这是在解释之前的选择。")])
    add_user_typed(path, "不要：清空后仍保留少量索引信息，这个功能太复杂。")
    pkt = dict(line_no=6, evidence={})
    collect_packet_context([pkt], path)
    assert any(e["kind"] == "quoted_reply" and e["line_no"] == 3 for e in pkt["collector_evidence"])
