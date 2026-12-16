"""Collect candidate evidence from read-only project snapshots and session archives."""
import argparse
import json
import os
import re
import sys
import tempfile
from itertools import islice
from collections import Counter
from pathlib import Path

from collector.evidence import (ARCHIVE, SNAPSHOT, WRITE_TOOLS, _action_fields, _ask_item,
                                _dedupe, _inside, _item, _result_text, _evidence_id)
from collector.collection import _SECRET, _exclude
from collector.extract import parse_session_file
from collector.snapshots import iter_decisions
from collector.rules import _BASE_DIR_RE, _git, _injection_doc, _release_dir, authorized_install
from collector.scope import encode_workdir, _parse_ts, read_session_cwd, session_first_ts

CONTEXT = 3
TEXT_SUFFIXES = {".md", ".json", ".txt", ".yaml", ".yml", ".csv", ".tsv",
                 ".rst", ".xml", ".toml", ".sql", ".py", ".sh", ".js", ".ts"}


class RequestError(ValueError):
    pass


def _relative(value):
    if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
        raise RequestError(f"invalid relative path: {value!r}")
    return Path(value)


def search_key(query):
    """同一范围内的查找条件。无效请求不能借用有效请求的回执。"""
    if isinstance(query, dict) and isinstance(query.get("purpose"), str) and query["purpose"].strip():
        query = dict(query)
        del query["purpose"]
        terms = query.get("terms")
        if isinstance(terms, list) and terms and all(isinstance(t, str) and t for t in terms):
            query["terms"] = sorted(set(terms))
        return "valid:" + json.dumps(query, sort_keys=True, ensure_ascii=False)
    return "invalid:" + json.dumps(query, sort_keys=True, ensure_ascii=False)


def new_searches(queries, seen):
    result = []
    for query in queries:
        key = search_key(query)
        if key not in seen:
            seen.add(key)
            result.append(query)
    return result


def _matcher(spec):
    if "regex" in spec:
        if "terms" in spec or not isinstance(spec["regex"], str) or not spec["regex"]:
            raise RequestError("specify one nonempty regex or a nonempty list of terms")
        return re.compile(spec["regex"]).search
    terms = spec.get("terms")
    if not isinstance(terms, list) or not terms or any(not isinstance(t, str) or not t for t in terms):
        raise RequestError("terms must be a nonempty list of nonempty strings")
    return lambda row: any(term in row for term in terms)


def _marked(rows, line, context=CONTEXT):
    lo, hi = max(1, line - context), min(len(rows), line + context)
    return "\n".join(f"{'→ ' if i == line else '  '}{i:>4}| {rows[i - 1]}"
                     for i in range(lo, hi + 1))


def _anchor_path(project_root, artifact_dir, value, workdirs):
    path = Path(value)
    if path.is_absolute():
        paths = [path.relative_to(w) for w in workdirs if path.is_relative_to(w)]
        if len(paths) != 1:
            raise RequestError(f"outside card workdirs: {value}")
        path = paths[0]
    target = project_root / _relative(str(path))
    if not target.is_relative_to(artifact_dir) or not _inside(artifact_dir, target):
        raise RequestError(f"outside artifact root: {value}")
    return target


def _file_rows(path):
    return path.read_text(encoding="utf-8").splitlines()


def _session_files(archive_root, workdirs, time_range, gaps):
    files = {}
    dates = None
    if time_range is not None:
        try:
            start, end = (_parse_ts(time_range[key]) for key in ("start", "end"))
            if (not start or not end or start.tzinfo is None or end.tzinfo is None
                    or start > end or not time_range["basis"]):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise RequestError("time_range requires ordered start/end timestamps and basis") from exc
        dates = (start, end)
    for folder in sorted({archive_root / w.name for w in workdirs}):
        if folder.is_symlink() or not _inside(archive_root, folder) or not folder.is_dir():
            gaps.append({"reason": "archive_directory_unavailable", "path": folder.name})
            continue
        for path in sorted(folder.glob("*.jsonl")):
            rel = path.relative_to(archive_root).as_posix()
            if not path.is_file() or not _inside(folder, path) or path.is_symlink():
                gaps.append({"reason": "archive_file_out_of_scope", "path": rel})
                continue
            try:
                cwd = read_session_cwd(path)
                if cwd is None or Path(cwd) not in workdirs or Path(cwd).name != folder.name:
                    continue
                if dates:
                    date = session_first_ts(path)
                    if date is None or date.tzinfo is None:
                        gaps.append({"reason": "session_timestamp_unavailable", "path": rel})
                        continue
                    if not dates[0] <= date <= dates[1]:
                        continue
                if path.stem in files:
                    raise RequestError(f"ambiguous session ID: {path.stem}")
                files[path.stem] = path
            except (OSError, UnicodeError):
                gaps.append({"reason": "archive_file_unreadable", "path": rel})
    return files


def _archive_line_limits(files, time_range):
    if not time_range:
        return {}
    cutoff = _parse_ts(time_range["end"])
    limits = {}
    for sid, path in files.items():
        last = 0
        with path.open(encoding="utf-8", errors="replace") as stream:
            for n, line in enumerate(stream, 1):
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                stamp = _parse_ts(str(record.get("timestamp"))) if isinstance(record, dict) else None
                if stamp and stamp.tzinfo:
                    if stamp > cutoff:
                        break
                    last = n
        # Undated trailing records cannot establish that they preceded the cutoff.
        limits[sid] = last
    return limits


def _artifact_links(anchor, line, project_root, artifact_dir, selection, gaps):
    """Follow explicit rendered-document headers and evidence ledger references."""
    terms = []
    sources = {}
    links = selection["artifact_links"] = []
    seen = set()
    header_pattern = re.compile(r"^>\s*上游[：:]\s*`([^`]+)`(.*)")
    path = anchor
    while path not in seen:
        seen.add(path)
        rel = path.relative_to(project_root).as_posix()
        try:
            rows = [] if path.is_dir() else _file_rows(path)
        except (OSError, UnicodeError) as exc:
            gaps.append({"reason": "linked_artifact_unreadable", "path": rel, "detail": str(exc)})
            break
        header = next(((n, m) for n, row in enumerate(rows, 1)
                       if (m := header_pattern.match(row))), None)
        if path == anchor:
            text = rows[line - 1]
            refs = re.findall(r"(?<![\w-])evidence#([A-Za-z0-9_-]+)", text)
            terms.extend(refs)
            terms.extend(re.findall(r"`([A-Za-z_][A-Za-z0-9_.-]+)`", text))
        folders = _matching_rounds({path}, artifact_dir)
        origin = rel
        if header:
            n, match = header
            reference = match[1]
            iteration_match = re.search(r"迭代\s+(\d+)\b", match[2])
            iteration = iteration_match[1] if iteration_match else None
        else:
            # Stage metadata is a fallback only for its own rendered outputs.
            folder = next((f for f in folders if path.is_relative_to(f / "output")), None)
            if folder is None:
                break
            state = folder / "state.json"
            if not state.is_file() or not _inside(artifact_dir, state):
                break
            try:
                state_rows = _file_rows(state)
                metadata = json.loads("\n".join(state_rows))
            except (OSError, ValueError):
                gaps.append({"reason": "stage_metadata_unreadable", "path": str(state)})
                break
            if not isinstance(metadata, dict) or not isinstance(metadata.get("upstream_source"), str):
                break
            reference = metadata["upstream_source"]
            if not reference.strip():
                break
            origin = state.relative_to(project_root).as_posix()
            n = next((i for i, v in enumerate(state_rows, 1) if '"upstream_source"' in v), 1)
            iteration = metadata.get("iteration")
        for folder in folders:
            if iteration is None or not str(iteration).isdigit():
                continue
            ledger = folder / "iterations" / (str(iteration).zfill(2) + "-artifact.json")
            if not _inside(artifact_dir, ledger) or not ledger.is_file():
                continue
            ledger_rel = ledger.relative_to(project_root).as_posix()
            if path != anchor:
                sources[ledger.resolve()] = ledger_rel
                links.append({"from": origin, "line": n, "iteration_artifact": ledger_rel})
            else:
                try:
                    doc = json.loads(ledger.read_text())
                except (ValueError, OSError):
                    gaps.append({"reason": "ledger_unreadable", "path": ledger_rel})
                    continue
                for pos, record in enumerate(doc.get("evidence", []) if isinstance(doc, dict) else []):
                    if not isinstance(record, dict) or record.get("id") not in refs:
                        continue
                    claim = str(record.get("claim", ""))
                    basis = str(record.get("evidence") or "")
                    identifiers = re.findall(r"\b[A-Z][a-z]+(?:[A-Z][A-Za-z0-9]*)+\b|\b[a-z]+(?:_[a-z0-9]+)+\b", claim + "\n" + basis, re.ASCII)
                    # Short interface IDs are meaningful within this iteration, not across the archive.
                    local_refs = re.findall(r"(?<![A-Za-z0-9_])[A-Z]+[0-9]+(?![A-Za-z0-9_])", basis)
                    terms.extend(identifiers)
                    links.append({"from": rel, "line": line, "ledger": ledger_rel,
                                  "field": f"evidence/{pos}", "reference_id": record["id"],
                                  "claim": claim, "basis": record.get("evidence"), "terms": identifiers,
                                  "local_refs": list(dict.fromkeys(local_refs))})
        target = project_root / reference
        if not _inside(artifact_dir, target) or not (target.is_file() or
                (target.name == "output" and target.is_dir() and (target.parent / "state.json").is_file())):
            gaps.append({"reason": "upstream_outside_snapshot_or_missing", "from": origin, "line": n, "path": reference})
            break
        path = target.resolve()
        if path in seen:
            gaps.append({"reason": "upstream_cycle", "from": origin, "line": n, "path": reference})
            break
        sources[path] = path.relative_to(project_root.resolve()).as_posix()
        links.append({"from": origin, "line": n, "upstream": sources[path]})
    selection["anchor_terms"] = list(dict.fromkeys(terms))
    return sources


def collect_candidate_evidence(request, archive_root, artifacts_root, *, max_chars=None,
                               max_thinking_chars=None, quote_min=16, rule_context=3):
    """Return evidence, gaps and a reproducible record of the selection."""
    limits = {"max_chars": max_chars, "max_thinking_chars": max_thinking_chars,
              "quote_min": quote_min, "rule_context": rule_context}
    if any(type(value) is not int or value < (0 if key == "rule_context" else 1)
           for key, value in limits.items()
           if value is not None or key not in {"max_chars", "max_thinking_chars"}):
        raise RequestError("character limits and quote_min must be positive integers; rule_context can be zero")
    if not isinstance(request, dict):
        raise RequestError("request must be an object")
    project = _relative(request.get("project"))
    if len(project.parts) != 1:
        raise RequestError("project must be a single archive directory name")
    raw_workdirs = request.get("workdirs")
    if not isinstance(raw_workdirs, list) or not raw_workdirs or any(
            not isinstance(w, str) for w in raw_workdirs):
        raise RequestError("workdirs must be a nonempty list of absolute paths")
    workdirs = {Path(w).expanduser() for w in raw_workdirs}
    if any(not w.is_absolute() or ".." in w.parts for w in workdirs) or project.name not in {
            w.name for w in workdirs}:
        raise RequestError("workdirs must be absolute and include the selected project")
    if len({w.name for w in workdirs}) != len(workdirs):
        raise RequestError("workdirs with the same basename share one archive directory")
    archive_root, artifacts_root = Path(archive_root), Path(artifacts_root)
    project_root = artifacts_root / project
    entry, candidate = request.get("entry"), request.get("candidate")
    if not isinstance(entry, dict) or not isinstance(candidate, dict):
        raise RequestError("entry and candidate must be objects")

    historical = "write" in candidate
    artifact_dir = None if historical else project_root / _relative(request.get("artifact_root"))

    evidence, gaps = [], []
    selection = {"project": project.name, "workdirs": sorted(str(w) for w in workdirs),
                 "artifact_root": request.get("artifact_root"), "entry": entry,
                 "candidate": candidate, "time_range": request.get("time_range"), "thresholds": limits}
    pack = {"evidence": evidence, "gaps": gaps, "selection": selection}

    files = _session_files(archive_root, workdirs, request.get("time_range"), gaps)
    selection["sessions"] = {sid: p.relative_to(archive_root).as_posix()
                             for sid, p in sorted(files.items())}
    sid, line = entry.get("session_id"), entry.get("line")
    if (not isinstance(sid, str) or sid not in files or type(line) is not int
            or files[sid].parent.name != project.name):
        gaps.append({"reason": "entry_out_of_scope", "entry": entry})
        return pack
    limits_by_session = _archive_line_limits(files, request.get("time_range"))
    selection["archive_last_lines"] = limits_by_session
    events = {}
    for session_id, path in sorted(files.items()):
        if historical and session_id != sid:
            continue
        try:
            events[session_id] = parse_session_file(path, last_line=limits_by_session.get(session_id))
        except (OSError, UnicodeError, AttributeError, TypeError):
            gaps.append({"reason": "archive_file_unreadable", "path": selection["sessions"][session_id]})
    typed = next((e for e in events.get(sid, []) if e["kind"] == "user.typed"
                  and e["payload"]["line_no"] == line), None)
    if typed is None:
        gaps.append({"reason": "entry_not_human_message", "entry": entry})
        return pack
    evidence.append(_item("entry", ARCHIVE, f"{sid}#L{line}", typed["payload"]["text"],
                          session_id=sid, line_no=line, ts=typed["ts"]))

    if not isinstance(candidate.get("name"), str) or not candidate["name"].strip():
        gaps.append({"reason": "candidate_name_missing"})
        return pack
    try:
        match = _matcher(candidate)
    except (RequestError, re.error) as exc:
        gaps.append({"reason": "invalid_regex" if isinstance(exc, re.error) else "invalid_terms",
                     "detail": str(exc)})
        return pack
    if historical:
        _historical_reads(pack, files, candidate, typed, workdirs)
        _apply_budget(pack, limits, {}, match)
        return pack
    try:
        if (not isinstance(candidate.get("file"), str) or project_root.is_symlink()
                or not _inside(artifacts_root, project_root) or not _inside(project_root, artifact_dir)):
            raise RequestError("candidate file or artifact root outside project")
        anchor = _anchor_path(project_root, artifact_dir, candidate["file"],
                              {w for w in workdirs if w.name == project.name})
        if not anchor.is_file():
            raise RequestError("candidate file missing from selected project")
    except RequestError as exc:
        gaps.append({"reason": "anchor_file_out_of_scope", "file": candidate.get("file"),
                     "detail": str(exc)})
        return pack
    try:
        rows = _file_rows(anchor)
    except (OSError, UnicodeError) as exc:
        gaps.append({"reason": "anchor_file_unreadable", "file": candidate["file"], "detail": str(exc)})
        return pack
    line = candidate.get("line")
    if type(line) is not int or not 1 <= line <= len(rows):
        gaps.append({"reason": "anchor_line_out_of_range", "file": candidate["file"], "line": line})
        return pack
    if not match(rows[line - 1]):
        gaps.append({"reason": "anchor_not_matched", "file": candidate["file"], "line": line})
        return pack
    path = anchor.relative_to(artifacts_root).as_posix()
    evidence.append(_item("anchor", SNAPSHOT, f"{path}#L{line}", _marked(rows, line),
                          path=path, line_no=line, coordinate="file_line"))
    upstream = _artifact_links(anchor.resolve(), line, project_root.resolve(), artifact_dir.resolve(), selection, gaps)
    for link in selection["artifact_links"]:
        if "field" in link:
            locator = f"{project}/{link['ledger']}#/{link['field']}"
            evidence.append(_item("artifact_link", SNAPSHOT, locator,
                                  f"{link['reference_id']} {link['claim']}\n{link['basis']}", **link))
        elif "upstream" in link:
            locator = f"{project}/{link['from']}#L{link['line']}"
            evidence.append(_item("artifact_link", SNAPSHOT, locator, link["upstream"], **link))
    extra_terms = selection["anchor_terms"]
    initial_match = match
    if extra_terms:
        def match(text):
            return initial_match(text) or any(term in text for term in extra_terms)
    artifacts = {}
    for file in sorted(artifact_dir.rglob("*")):
        if file.suffix.lower() not in TEXT_SUFFIXES or not file.is_file() or not _inside(artifact_dir, file):
            continue
        path = file.relative_to(artifacts_root).as_posix()
        try:
            rows = _file_rows(file)
        except (OSError, UnicodeError) as exc:
            gaps.append({"reason": "artifact_unreadable", "path": path, "detail": str(exc)})
            continue
        artifacts[file] = rows
        for n, row in enumerate(rows, 1):
            if match(row) and (file, n) != (anchor, line):
                evidence.append(_item("artifact", SNAPSHOT, f"{path}#L{n}", _marked(rows, n),
                                      path=path, line_no=n, coordinate="file_line"))
    scans, reads, writers, requirements = _collect_sessions(
        pack, files, events, artifacts, anchor, project_root, artifact_dir, artifacts_root, match, quote_min, upstream)
    upstream_writers = {w["session_id"] for w in selection.get("upstream_writes", [])}
    rules = _collect_rules(pack, request, events, reads, writers | upstream_writers, match)
    _collect_searches(pack, request.get("searches", []), scans, artifacts, artifacts_root,
                      requirements, rules)
    _collect_review_reads(pack, files, scans, workdirs)
    _apply_budget(pack, limits, rules, match)
    return pack


def _numbered(rows):
    return "\n".join(f"{i:>4}| {row}" for i, row in enumerate(rows, 1))


def _session_blocks(path, gaps, last_line=None):
    rows, blocks = [], []
    with path.open(encoding="utf-8") as stream:
        lines = list(islice(stream, last_line))
    for line, raw in enumerate(lines, 1):
        try:
            row = json.loads(raw)
        except ValueError:
            row = None
        rows.append(row)
        if not isinstance(row, dict):
            gaps.append({"reason": "invalid_archive_line", "session_id": path.stem, "line": line})
            continue
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            continue
        for i, block in enumerate(content, 1):
            if isinstance(block, dict):
                blocks.append({"session_id": path.stem, "line_no": line, "block": i,
                               "ts": row.get("timestamp"), "role": row.get("type"), "data": block})
    return rows, blocks


def _log_item(kind, block, text, suffix="", **extra):
    sid, line, index = (block[k] for k in ("session_id", "line_no", "block"))
    tool_id = block["data"].get("id") or block["data"].get("tool_use_id")
    locator = f"{sid}#L{line}/B{index}{suffix}"
    return _item(kind, ARCHIVE, locator, text, session_id=sid, line_no=line, block=index,
                 tool_use_id=tool_id, ts=block["ts"], coordinate="jsonl_line", **extra)


def _write_fields(name, data):
    if name == "Write":
        yield "content", data.get("content", "")
    elif name == "Edit":
        yield "new_string", data.get("new_string", "")
    else:
        for i, edit in enumerate(data.get("edits") or []):
            if isinstance(edit, dict):
                yield f"edits/{i}/new_string", edit.get("new_string", "")


def _historical_reads(pack, files, candidate, entry, workdirs):
    """Follow one known write back to the Read results available to its writer."""
    spec = candidate["write"]
    terms = candidate.get("terms")
    if not terms or any(term not in entry["payload"]["text"] for term in terms):
        raise RequestError("historical read terms must occur literally in the user entry")
    if not isinstance(spec, dict) or not isinstance(spec.get("session_id"), str):
        raise RequestError("write requires session_id, line and block")
    sid = spec["session_id"]
    source = files.get(sid)
    if (not source or source.parent.name != pack["selection"]["project"]
            or any(type(spec.get(k)) is not int or spec[k] < 1 for k in ("line", "block"))):
        raise RequestError("write location outside selected project or invalid")
    rows, blocks = _session_blocks(source, pack["gaps"], pack["selection"]["archive_last_lines"].get(sid))
    writer = next((b for b in blocks if (b["line_no"], b["block"]) == (spec["line"], spec["block"])), None)
    if not writer or writer["role"] != "assistant" or writer["data"].get("name") not in WRITE_TOOLS:
        raise RequestError("write location does not identify a write call")
    entry_ref = pack["selection"]["entry"]
    if sid == entry_ref["session_id"]:
        before = writer["line_no"] < entry_ref["line"]
    else:
        wt, et = (_parse_ts(t or "") for t in (writer["ts"], entry["ts"]))
        before = wt and et and wt.tzinfo and et.tzinfo and wt < et
    if not before:
        raise RequestError("write must precede user entry")
    data = writer["data"]
    result = next((b for b in blocks if b["role"] == "user" and b["line_no"] > writer["line_no"]
                   and b["data"].get("tool_use_id") == data["id"]), None)
    if not result or result["data"].get("is_error"):
        raise RequestError("write has no successful result")
    cwd = next(w for w in workdirs if w.name == source.parent.name)
    refs, hits = _write_history(pack["evidence"], rows, blocks, writer, cwd, _matcher(candidate), terms)
    pack["selection"]["cited_ids"] = sorted(refs)
    if not hits:
        pack["gaps"].append({"reason": "no_matching_historical_read", "write": spec})


def _ancestor_ids(rows, line):
    parent = rows[line - 1].get("parentUuid")
    ancestors = None
    if parent:
        ancestors = set()
        for row in reversed(rows[:line - 1]):
            if isinstance(row, dict) and row.get("uuid") == parent:
                ancestors.add(parent)
                parent = row.get("parentUuid")
                if not parent:
                    break
    return ancestors


def _write_history(evidence, rows, blocks, writer, cwd, match, terms):
    data = writer["data"]
    refs = set()
    for field, body in _write_fields(data["name"], data["input"]):
        if not isinstance(body, str):
            continue
        body_rows = body.splitlines()
        for n, row in enumerate(body_rows, 1):
            if match(row):
                evidence.append(_log_item("anchor", writer, _marked(body_rows, n), f"/{field}/L{n}",
                                          path=data["input"].get("file_path"), body_line=n))
                break
        try:
            doc = json.loads(body)
        except ValueError:
            continue
        claims = doc.get("evidence") if isinstance(doc, dict) else None
        for index, rec in enumerate(claims if isinstance(claims, list) else []):
            if not isinstance(rec, dict):
                continue
            claim, basis = rec.get("claim"), rec.get("evidence")
            if isinstance(claim, str) and isinstance(basis, str) and match(claim):
                refs.update(re.findall(r"(?<![A-Za-z0-9_])[A-Z]+[0-9]{2}(?![A-Za-z0-9_])", basis))
                evidence.append(_log_item("write", writer, claim + "\n" + basis,
                                          f"/{field}/evidence/{index}", claim=claim, basis=basis))
    if not any(e["kind"] == "anchor" for e in evidence):
        # A user may name a concept in Chinese while the known write is source code.
        evidence.append(_log_item("anchor", writer, str(data["input"].get("file_path", "")),
                                  path=data["input"].get("file_path")))

    calls = {}
    hits = 0
    adjacent = None
    ancestors = _ancestor_ids(rows, writer["line_no"])
    for b in blocks:
        if (b["line_no"], b["block"]) >= (writer["line_no"], writer["block"]):
            break
        x = b["data"]
        if (ancestors is None or b["line_no"] == writer["line_no"]
                or rows[b["line_no"] - 1].get("uuid") in ancestors):
            if b["role"] == "user" and x.get("type") == "text":
                adjacent = None
            if b["role"] == "assistant" and x.get("type") == "thinking" and x.get("thinking"):
                adjacent = b
        if b["role"] == "assistant" and x.get("type") == "tool_use" and x.get("name") == "Read":
            raw = x.get("input", {}).get("file_path")
            if isinstance(raw, str):
                path = Path(raw)
                if (".." not in path.parts and (not path.is_absolute() or path.is_relative_to(cwd))
                        and path.suffix.lower() in {".md", ".txt", ".rst", ".json", ".yaml", ".yml"}):
                    calls[x["id"]] = (raw, b)
        if b["role"] != "user" or x.get("type") != "tool_result" or x.get("is_error"):
            continue
        call = calls.get(x.get("tool_use_id"))
        if not call:
            continue
        for index, row in enumerate(_result_text(x).splitlines(), 1):
            numbered = re.match(r"^\s*(\d+)(?:\t|→)(.*)$", row)
            text = numbered[2] if numbered else row
            matches = [t for t in terms if t in text]
            matches.extend(r for r in sorted(refs) if re.search(
                rf"(?<![A-Za-z0-9_]){r}(?![A-Za-z0-9_])", text))
            if matches:
                hits += 1
                evidence.append(_log_item("historical_read_hit", b, text, f"/result/L{index}",
                                          path=call[0], document_line=int(numbered[1]) if numbered else None,
                                          result_line=index, read_line=call[1]["line_no"], matched=matches))
    if adjacent:
        evidence.append(_log_item("thinking", adjacent, adjacent["data"]["thinking"]))
    return refs, hits


def _forwarded_reviews(sid, rows, match):
    for line, row in enumerate(rows, 1):
        origin = row.get("origin") if isinstance(row, dict) else None
        if not isinstance(origin, dict):
            continue
        text = origin.get("handbackReportText")
        if isinstance(text, str) and match(text):
            yield _item("review", ARCHIVE, f"{sid}#L{line}/origin/handbackReportText", text,
                        session_id=sid, line_no=line, ts=row.get("timestamp"),
                        tool_use_id=origin.get("handbackToolUseId"), coordinate="jsonl_line")



def _forwarded_review_pairs(sid, rows, blocks, match):
    calls = {b["data"].get("id"): b for b in blocks if b["role"] == "assistant"
             and b["data"].get("name") in {"Agent", "Task"}}
    launches = {}
    for block in blocks:
        data = block["data"]
        if block["role"] != "user" or data.get("type") != "tool_result" or data.get("is_error"):
            continue
        call_id = data.get("tool_use_id")
        receipt = rows[block["line_no"] - 1].get("toolUseResult")
        if (call_id in calls and calls[call_id]["line_no"] < block["line_no"]
                and isinstance(receipt, dict) and receipt.get("isAsync") is True
                and isinstance(receipt.get("agentId"), str) and receipt["agentId"]):
            launches.setdefault(receipt["agentId"], []).append((block["line_no"], call_id))
    for review in _forwarded_reviews(sid, rows, match):
        task = rows[review["line_no"] - 1]["origin"].get("senderTaskId")
        call = None
        if task is None:
            call = calls.get(review["tool_use_id"])
        elif isinstance(task, str):
            ids = {cid for line, cid in launches.get(task, []) if line < review["line_no"]}
            if len(ids) == 1:
                call = calls[ids.pop()]
        prompt = None
        if call and call["line_no"] < review["line_no"]:
            prompt = _log_item("review_prompt", call, str((call["data"].get("input") or {}).get("prompt", "")))
            review["call_locator"] = prompt["locator"]
        yield review, prompt


def _collect_review_reads(pack, files, scans, workdirs):
    """Follow only selected reports, within their original delegation and handback window."""
    for review in _dedupe([e for e in pack["evidence"] if e["kind"] == "review"]):
        sid = review["session_id"]
        rows, blocks = scans[sid]
        report = rows[review["line_no"] - 1]
        origin = report.get("origin") or {}
        receipt = report.get("toolUseResult") or {}
        if isinstance(receipt, dict) and receipt.get("isAsync") is True:
            continue  # A launch receipt precedes the agent's report.
        agent = origin.get("senderTaskId") or (receipt.get("agentId") if isinstance(receipt, dict) else None)
        def gap(reason):
            pack["gaps"].append({"reason": "review_read_" + reason, "review_locator": review["locator"]})
        if not isinstance(agent, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", agent):
            gap("identity_unavailable")
            continue
        calls = [b for b in blocks if b["role"] == "assistant" and b["data"].get("name") in {"Task", "Agent"}
                 and _log_item("review_prompt", b, "")["locator"] == review.get("call_locator")]
        if len(calls) != 1:
            gap("delegation_unresolved")
            continue
        call = calls[0]
        parent = files[sid]
        child = parent.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
        start, end = (_parse_ts(t or "") for t in (call["ts"], review["ts"]))
        if not (start and start.tzinfo and end and end.tzinfo):
            gap("time_unavailable")
            continue
        if not child.is_file() or child.resolve() != parent.parent.resolve() / sid / "subagents" / child.name:
            gap("log_unavailable")
            continue
        try:
            records, child_blocks = _session_blocks(child, pack["gaps"])
        except (OSError, UnicodeError):
            gap("log_unavailable")
            continue
        requests = {}
        results = {}
        for b in child_blocks:
            stamp = _parse_ts(b["ts"] or "")
            if not stamp or not stamp.tzinfo or not start <= stamp <= end:
                continue
            if records[b["line_no"] - 1].get("agentId") != agent:
                continue
            data = b["data"]
            if b["role"] == "assistant" and data.get("type") == "tool_use" and data.get("name") == "Read":
                requests.setdefault(data.get("id"), []).append(b)
            if b["role"] == "user" and data.get("type") == "tool_result":
                results.setdefault(data.get("tool_use_id"), []).append(b)
        children = []
        for key, reads in requests.items():
            if not key or len(reads) != 1 or len(results.get(key, [])) != 1:
                gap("result_unresolved")
                continue
            read, result = reads[0], results[key][0]
            if result["line_no"] <= read["line_no"] or _parse_ts(result["ts"]) < _parse_ts(read["ts"]):
                gap("result_unresolved")
                continue
            params = read["data"].get("input") or {}
            raw = params.get("file_path")
            if not isinstance(raw, str) or not raw or ".." in Path(raw).parts:
                gap("path_unresolved")
                continue
            cwd = records[read["line_no"] - 1].get("cwd") or rows[call["line_no"] - 1].get("cwd")
            target = Path(raw) if Path(raw).is_absolute() else Path(cwd or "") / raw
            if not any(target.is_relative_to(w) for w in workdirs):
                gap("path_out_of_scope")
                continue
            text = _result_text(result["data"])
            nums = [int(n) for n in re.findall(r"^\s*(\d+)(?:\t|→)", text, re.M)]
            meta = records[result["line_no"] - 1].get("toolUseResult")
            file = meta.get("file") if isinstance(meta, dict) else None
            total = file.get("totalLines") if isinstance(file, dict) and file.get("filePath") == raw else None
            continuous = bool(nums) and nums == list(range(nums[0], nums[0] + len(nums)))
            status = "partial" if continuous else "extent_unknown"
            if continuous and nums[0] == 1 and nums[-1] == total:
                status = "full"
            if result["data"].get("is_error"):
                status = "failed"
            prefix = f"{sid}/subagents/{child.name}"
            item = _item("review_read", ARCHIVE, f"{prefix}#L{result['line_no']}/B{result['block']}", text,
                         session_id=sid, agent_id=agent, read_status=status, requested_path=raw,
                         requested_offset=params.get("offset"), requested_limit=params.get("limit"),
                         returned_lines=[nums[0], nums[-1]] if continuous and status != "failed" else None,
                         tool_use_id=key, request_locator=f"{prefix}#L{read['line_no']}/B{read['block']}",
                         review_locator=review["locator"], delegation_locator=review["call_locator"])
            children.append(item)
        pack["evidence"].extend(children)
        for search in pack["selection"].get("searches", []):
            if review["id"] in search.get("evidence_ids", []):
                search["evidence_ids"].extend(e["id"] for e in children)


def _project_path(project_root, cwd, raw):
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    if path.is_absolute():
        if not path.is_relative_to(cwd):
            return None
        path = path.relative_to(cwd)
    if ".." in path.parts:
        return None
    result = project_root / path
    return result if _inside(project_root, result) else None


def _before_entry(record, entry):
    if record["session_id"] == entry["session_id"]:
        return record["line_no"] < entry["line_no"]
    stamp = _parse_ts(record.get("ts") or "")
    cutoff = _parse_ts(entry.get("ts") or "")
    return bool(stamp and cutoff and stamp.tzinfo and cutoff.tzinfo and stamp < cutoff)


def _collect_sessions(pack, files, events, artifacts, anchor, project_root, artifact_dir,
                      artifacts_root, match, quote_min, upstream):
    evidence, gaps, selection = (pack[k] for k in ("evidence", "gaps", "selection"))
    entry = next(e for e in evidence if e["kind"] == "entry")
    related, writers, scans, reads = {}, set(), {}, []
    rounds = _matching_rounds({anchor}, artifact_dir)
    fragments = set()
    matched_files = set()
    for file, rows in artifacts.items():
        for row in rows:
            if match(row):
                matched_files.add(file.resolve())
                fragments.update(row[i:i + quote_min] for i in range(len(row) - quote_min + 1)
                                 if row[i:i + quote_min].strip() == row[i:i + quote_min])

    local_refs = {ref for link in selection.get("artifact_links", []) for ref in link.get("local_refs", [])}
    ref_pattern = (re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, sorted(local_refs)))
                              + r")(?![A-Za-z0-9_])") if local_refs else None)

    for sid, path in sorted(files.items()):
        if sid not in events:
            continue
        try:
            rows, blocks = _session_blocks(path, gaps, selection["archive_last_lines"].get(sid))
        except (OSError, UnicodeError) as exc:
            gaps.append({"reason": "archive_file_unreadable", "path": str(path), "detail": str(exc)})
            continue
        for review, prompt in _forwarded_review_pairs(sid, rows, blocks, match):
            if prompt:
                evidence.append(prompt)
            evidence.append(review)
        scans[sid] = (rows, blocks)
        cwd = Path(next(row["cwd"] for row in rows if isinstance(row, dict) and row.get("cwd")))
        own_root = artifacts_root / cwd.name
        root_in_scope = not own_root.is_symlink() and _inside(artifacts_root, own_root)
        linked_names = sorted({name for path, name in upstream.items()
                               if root_in_scope and (own_root / name).resolve() == path}, key=len, reverse=True)
        citation = (re.compile(r"(?<![\w./-])(?:" + re.escape(str(cwd) + "/") + r"|\./)?("
                               + "|".join(map(re.escape, linked_names)) + r")(?![\w./-])")
                    if linked_names else None)
        users = {e["payload"]["line_no"]: e for e in events[sid] if e["kind"] == "user.typed"}
        results = {b["data"]["tool_use_id"]: b for b in blocks if b["role"] == "user"
                   and b["data"].get("type") == "tool_result" and b["data"].get("tool_use_id")}
        reasons, targets, scripts, session_reads = set(), set(), [], []
        response_thoughts = {}
        for block in blocks:
            data = block["data"]
            block_type = data.get("type")
            if block["role"] != "assistant":
                continue
            message_id = rows[block["line_no"] - 1]["message"].get("id") or block["line_no"]
            if block_type == "thinking" and isinstance(data.get("thinking"), str):
                response_thoughts[message_id] = block
            if block_type in ("thinking", "text"):
                text = data.get(block_type, "")
                if not isinstance(text, str):
                    continue
                linked = (citation.findall(text) if citation and block_type == "text"
                          and _before_entry(block, entry) else [])
                if linked:
                    reasons.add("cites_declared_upstream")
                if linked or match(text):
                    kind = "thinking" if block_type == "thinking" else "assistant_text"
                    evidence.append(_log_item(kind, block, text, **({"cited_paths": sorted(set(linked))} if linked else {})))
                continue
            if block_type != "tool_use":
                continue
            tool, inp = data.get("name"), data.get("input") or {}
            if not isinstance(inp, dict):
                continue
            result = results.get(data.get("id"))
            result_text = _result_text(result["data"]) if result else ""
            failed = bool(result and result["data"].get("is_error"))
            target = _project_path(own_root, cwd, inp.get("file_path")) if root_in_scope else None
            if tool in WRITE_TOOLS:
                upstream_write = (target is not None and target.resolve() in upstream and result is not None
                                  and not failed and _before_entry(result, entry))
                matched = []
                for field, text in _write_fields(tool, inp):
                    if not isinstance(text, str):
                        continue
                    body = text.splitlines()
                    for n, row in enumerate(body, 1):
                        if match(row) or (upstream_write and ref_pattern and ref_pattern.search(row)):
                            matched.append((field, n, _marked(body, n)))
                            fragments.update(row[i:i + quote_min] for i in range(len(row) - quote_min + 1)
                                             if row[i:i + quote_min].strip() == row[i:i + quote_min])
                if matched:
                    reasons.add("write_body_match")
                    if target is not None:
                        targets.add(target)
                if target is not None and result and not failed:
                    if upstream_write:
                        reasons.add("wrote_declared_upstream")
                        selection.setdefault("upstream_writes", []).append({
                            "path": upstream[target.resolve()], "session_id": sid,
                            "call": _log_item("write", block, "")["locator"],
                            "result": _log_item("write_result", result, "")["locator"]})
                        targets.add(target)
                    if target.resolve() == anchor.resolve():
                        writers.add(sid)
                        if matched:
                            _write_history(evidence, rows, blocks, block, cwd, match,
                                           selection["candidate"].get("terms", []))
                    if target.resolve() in matched_files:
                        reasons.add("wrote_matching_snapshot")
                        targets.add(target)
                if upstream_write or matched or (target is not None and target.resolve() in matched_files and result and not failed):
                    action = _action_fields(
                        {"tool": tool, "input": inp, "tool_use_id": data.get("id")},
                        {"is_error": failed, "text": result_text} if result else None, sid)
                    action_fields = {k: action[k] for k in ("tool", "proven_paths", "claimed_paths")}
                    if upstream_write:
                        thought = response_thoughts.get(message_id)
                        if thought:
                            evidence.append(_log_item("thinking", thought, thought["data"]["thinking"]))
                        # The successful write itself establishes relevance even when its wording changed.
                        for field, body in _write_fields(tool, inp):
                            if isinstance(body, str) and body:
                                evidence.append(_log_item("write", block, _numbered(body.splitlines()),
                                                          f"/{field}", field=field, path=inp.get("file_path"),
                                                          **action_fields))
                    for field, n, text in matched or [("file_path", 1, inp.get("file_path", ""))]:
                        evidence.append(_log_item("write", block, text, f"/{field}/L{n}",
                                                  field=field, body_line=n, path=inp.get("file_path"),
                                                  **action_fields))
                    if result:
                        evidence.append(_log_item("write_result", result, result_text, is_error=failed,
                                                  call_locator=_log_item("write", block, "")["locator"]))
                    else:
                        gaps.append({"reason": "write_result_unavailable", "session_id": sid,
                                     "tool_use_id": data.get("id"), "line": block["line_no"]})
            elif tool in {"Agent", "Task"}:
                prompt = str(inp.get("prompt", ""))
                linked = citation.findall(prompt) if citation and _before_entry(block, entry) else []
                if linked or (result and match(result_text)):
                    item = _log_item("review_prompt", block, prompt)
                    if linked:
                        item["cited_paths"] = sorted(set(linked))
                        reasons.add("cites_declared_upstream")
                    evidence.append(item)
                    if result:
                        evidence.append(_log_item("review", result, result_text, call_locator=item["locator"]))
            elif tool == "Bash":
                scripts.append((block, str(inp.get("command", "")), result, result_text, failed))
            elif tool == "Read" and result and not failed and isinstance(inp.get("file_path"), str):
                session_reads.append((own_root, cwd, target, inp["file_path"], block, result, result_text))
        for user in users.values():
            if match(user["payload"]["text"]):
                reasons.add("user_match")
        related[sid] = (reasons, targets, scripts, session_reads)

    requirement_reads = []
    selected = {}
    for sid, (reasons, targets, scripts, session_reads) in related.items():
        users = [e for e in events[sid] if e["kind"] == "user.typed"]
        if any(text[i:i + quote_min] in fragments for user in users
               for text in [user["payload"]["text"]]
               for i in range(len(text) - quote_min + 1)):
            reasons.add("user_quotes_matching_line")
        if not reasons:
            continue
        selected[sid] = sorted(reasons)
        for user in users:
            line = user["payload"]["line_no"]
            if (sid, line) != (selection["entry"]["session_id"], selection["entry"]["line"]):
                evidence.append(_item("user_message", ARCHIVE, f"{sid}#L{line}", user["payload"]["text"],
                                      session_id=sid, line_no=line, ts=user["ts"], coordinate="jsonl_line"))
        _collect_questions(evidence, events[sid], scans[sid][1])
        for block, command, result, result_text, failed in scripts:
            evidence.append(_log_item("script", block, command))
            if result:
                evidence.append(_log_item("script_result", result, result_text, is_error=failed,
                                          call_locator=_log_item("script", block, "")["locator"]))
        for _, _, target, _, _, _, _ in session_reads:
            if target and (target.resolve() in matched_files or target.name == "state.json"):
                targets.add(target)
        rounds.update(_matching_rounds(targets, artifact_dir))
        requirement_reads.extend(session_reads)
    for sid, (_, _, _, batch) in related.items():
        reads.extend(batch)
    selection["related_sessions"] = selected
    selection["anchor_writers"] = sorted(writers)
    _collect_rounds(evidence, gaps, rounds, project_root, artifacts_root)
    requirements = _collect_requirements(evidence, gaps, requirement_reads)
    return scans, reads, writers, requirements



def _collect_questions(evidence, events, blocks):
    answered = {e["dedupe_key"]: e for e in events if e["kind"] == "user.ask_answer"}
    responses = {b["data"].get("tool_use_id"): b for b in blocks if b["role"] == "user"
                 and b["data"].get("type") == "tool_result"}
    for block in blocks:
        data = block["data"]
        if block["role"] != "assistant" or data.get("type") != "tool_use" or data.get("name") != "AskUserQuestion":
            continue
        questions = (data.get("input") or {}).get("questions", [])
        answer = answered.get(data.get("id"))
        result = responses.get(data.get("id"))
        call = _log_item("user_question", block, json.dumps(questions, ensure_ascii=False),
                         questions=questions)
        evidence.append(call)
        if answer and result:
            item = _ask_item(answer)
            evidence.append(_log_item("user_verdict", result, item["text"], call_locator=call["locator"],
                                      **{k: item[k] for k in ("questions", "answers", "raw_result", "free_input")}))


def _matching_rounds(targets, artifact_dir):
    rounds = set()
    for target in targets:
        if not target.is_relative_to(artifact_dir):
            continue
        for parent in target.parents:
            if not parent.is_relative_to(artifact_dir):
                break
            if (parent / "state.json").is_file() or (parent / "iterations").is_dir():
                rounds.add(parent)
                break
    return rounds


def _collect_rounds(evidence, gaps, rounds, project_root, artifacts_root):
    for folder in sorted(rounds):
        path = folder / "state.json"
        if path.is_file() and _inside(folder, path):
            try:
                rows = _file_rows(path)
            except (OSError, UnicodeError):
                gaps.append({"reason": "state_unreadable", "path": str(path)})
            else:
                evidence.append(_item("state", SNAPSHOT, path.relative_to(artifacts_root).as_posix(),
                                      _numbered(rows), path=path.relative_to(project_root).as_posix()))
        for event in iter_decisions(folder, direct=True):
            payload = event["payload"]
            source = folder / payload["source_file"]
            evidence.append(_item("decision", SNAPSHOT,
                                  f"{source.relative_to(artifacts_root)}#decisions/{event['index']}",
                                  json.dumps(event["record"], ensure_ascii=False),
                                  decision_id=payload["id"], path=source.relative_to(project_root).as_posix()))


def _collect_requirements(evidence, gaps, reads):
    documents = {}
    for root, cwd, path, raw, block, result, text in reads:
        if Path(raw).suffix.lower() not in {".md", ".txt", ".rst", ".json", ".yaml", ".yml"}:
            continue
        if Path(raw).is_absolute() and not Path(raw).is_relative_to(cwd):
            continue
        if set(Path(raw).parts) & {"iterations", "output", "outputs"} or Path(raw).name == "state.json":
            continue
        call = _log_item("requirement_read", block, raw)["locator"]
        evidence.append(_log_item("requirement_excerpt", result, text, path=raw, call_locator=call))
        try:
            rows = _file_rows(path) if path else None
        except (OSError, UnicodeError):
            rows = None
        if rows is None:
            gaps.append({"reason": "requirement_unavailable", "file": raw,
                         "session_id": block["session_id"], "line": block["line_no"]})
            continue
        rel = f"{root.name}/{path.relative_to(root).as_posix()}"
        documents[rel] = rows
        evidence.append(_item("requirement", SNAPSHOT, f"{rel}#L1-L{len(rows)}", _numbered(rows),
                              path=rel, coordinate="file_line", read_locator=call,
                              snapshot_version="快照全文，事发版本未核实"))
    return documents


RULE_DIRS = {"agents", "playbooks", "rubrics", "redlines", "templates", "references", "schemas"}


def _rule_file(path):
    return (path == Path("SKILL.md") or
            (len(path.parts) > 1 and path.parts[0] in RULE_DIRS and
             not set(path.parts) & {"scripts", "tests"} and
             path.suffix.lower() in TEXT_SUFFIXES - {".py", ".sh", ".js", ".ts", ".sql"}))


def _rule_tree(root):
    for file in sorted(root.rglob("*")):
        relative = file.relative_to(root)
        if _rule_file(relative) and file.is_file() and not file.is_symlink() and _inside(root, file):
            yield relative, file


def _commit_tree(install, commit):
    top = (_git(install, "rev-parse", "--show-toplevel") or "").strip()
    if not top or not install.resolve().is_relative_to(Path(top)):
        return
    repo = Path(top)
    prefix = install.resolve().relative_to(repo)
    listing = _git(repo, "ls-tree", "-r", commit, "--", prefix.as_posix())
    if listing is None:
        return
    for record in listing.splitlines():
        fields, sep, name = record.partition("\t")
        if not sep or not fields.startswith(("100644 blob ", "100755 blob ")):
            continue
        path = Path(name)
        if not path.is_relative_to(prefix) or not _rule_file(path.relative_to(prefix)):
            continue
        locator = f"{commit}:{path.as_posix()}"
        text = _git(repo, "show", locator)
        if text is not None:
            yield path.relative_to(prefix), f"{repo}:{locator}", text.splitlines()


def _collect_rules(pack, request, events, reads, writers, match):
    evidence, gaps, selection = (pack[k] for k in ("evidence", "gaps", "selection"))
    skills = request.get("skills", [])
    timeline = request.get("timeline_sessions", [])
    installs = {} if request.get("collection_id") else request.get("skill_installs", {})
    authorized = request.get("authorized_workdirs", request.get("workdirs", []))
    for key, entries in (("skills", skills), ("timeline_sessions", timeline)):
        if not isinstance(entries, list) or any(not isinstance(x, str) or not x for x in entries):
            raise RequestError(f"{key} must be a list of nonempty strings")
    if not isinstance(installs, dict) or any(k not in skills or not isinstance(v, str)
                                             for k, v in installs.items()):
        raise RequestError("skill_installs must map card skills to installation paths")
    for sid in sorted(set(timeline) - set(events)):
        gaps.append({"reason": "timeline_session_out_of_scope", "session_id": sid})

    counts, locations, collections = Counter(), {}, {}
    for sid, batch in sorted(events.items()):
        for event in batch:
            if event["kind"] != "skill.invoke" or event["payload"].get("is_sidechain"):
                continue
            payload = event["payload"]
            skill = payload["skill"]
            if not skill:
                continue
            if sid in timeline:
                counts[skill] += 1
            if skill not in skills and sid not in writers and sid not in timeline:
                continue
            doc = _injection_doc(event)
            original = payload["text"]
            directory = _BASE_DIR_RE.search(original)
            install = Path(directory.group(1)).expanduser() if directory else None
            if request.get("collection_id") and install:
                install = authorized_install(install, authorized)
                if not install:
                    gaps.append({"reason": "skill_install_not_authorized", "skill": skill, "session_id": sid})
            if install and install.is_absolute():
                release = payload.get("release_id")
                commit = re.search(r"^pev-skill-commit:[ \t]*([0-9a-f]{40,64})$", original, re.M)
                marker = (release, commit.group(1) if commit else None)
                collections.setdefault((skill, install, marker), []).append(doc["locator"])
                locations.setdefault((sid, skill), set()).add(install)
            else:
                install = None
            kwargs = {"skill": skill, "path": doc["path"], "session_id": sid,
                      "line_no": payload["line_no"], "version": "归档注入",
                      "basis": doc["locator"], "coordinate": "jsonl_line"}
            rows = original.splitlines()
            if request.get("collection_id") or (install and install.is_dir()):
                evidence.append(_item("rule_injection", ARCHIVE, doc["locator"], _numbered(rows),
                                      **kwargs, verified_scope="injection"))
            else:
                for n, row in enumerate(rows, 1):
                    if match(row):
                        evidence.append(_item("rule_injection", ARCHIVE, f"{doc['locator']}/L{n}",
                                              _marked(rows, n, context=0), **kwargs, verified_scope="excerpt"))
    selected = {skill for skill, _, _ in collections}
    for skill in sorted(set(skills) - selected):
        install = Path(installs[skill]).expanduser() if skill in installs else None
        if install and install.is_absolute():
            collections[(skill, install, (None, None))] = ["对象卡安装路径"]
        else:
            gaps.append({"reason": "skill_install_unavailable", "skill": skill})

    documents = {}
    for (skill, install, (release, commit)), bases in sorted(
            collections.items(), key=lambda pair: str(pair[0])):
        release_dir = _release_dir(install, release, skill) if release else None
        if request.get("collection_id") and release_dir:
            release_dir = authorized_install(release_dir, authorized)
        dated = []
        historical_version = None
        if release_dir and _inside(release_dir.parent, release_dir):
            historical_version = release
            for relative, file in _rule_tree(release_dir):
                try:
                    dated.append((relative, str(file), _file_rows(file)))
                except (OSError, UnicodeError):
                    gaps.append({"reason": "rule_file_unreadable", "path": str(file), "skill": skill})
        if not dated and commit:
            historical_version = commit
            dated = list(_commit_tree(install, commit))
        version = historical_version if dated else "事发版本未核实"
        if (release or commit) and not dated:
            gaps.append({"reason": "historical_rules_unavailable", "skill": skill,
                         "version": release or commit, "basis": bases})
        if not dated and (install / "SKILL.md").is_file() and _inside(install, install / "SKILL.md"):
            for relative, file in _rule_tree(install):
                try:
                    dated.append((relative, str(file), _file_rows(file)))
                except (OSError, UnicodeError):
                    gaps.append({"reason": "rule_file_unreadable", "path": str(file), "skill": skill})
        if not dated:
            gaps.append({"reason": "rule_tree_unavailable", "skill": skill, "path": str(install),
                         "basis": bases})
        for relative, source, rows in dated:
            if any(_exclude(Path(part)) for part in relative.parts) or _SECRET.search("\n".join(rows).encode()):
                gaps.append({"reason": "rule_file_unreadable", "path": str(relative),
                             "detail": "sensitive_or_excluded", "skill": skill})
                continue
            locator = f"{skill}@{version}:{source}"
            item = _item("rule", "规则文件", locator, _numbered(rows), skill=skill,
                         path=str(relative), file_source=source, version=version, basis=bases,
                         verified_scope="file" if version != "事发版本未核实" else "current_file",
                         coordinate="file_line")
            documents[locator] = (item, rows)
    evidence.extend(item for item, _ in documents.values())

    for _, _, _, raw, block, result, text in reads:
        path = Path(raw)
        for (sid, skill), directories in locations.items():
            if sid != block["session_id"]:
                continue
            for install in sorted(directories):
                if path.is_absolute() and path.is_relative_to(install) and _rule_file(path.relative_to(install)):
                    evidence.append(_log_item("rule_read", result, text, skill=skill, path=raw,
                                              verified_scope="excerpt", version="归档 Read 返回",
                                              basis=_log_item("rule_read", block, "")["locator"]))
    selection["rules"] = {"skills": sorted({k[0] for k in collections}),
                          "timeline_occurrences": dict(sorted(counts.items()))}
    return documents


def _search_file_rows(source, locator, rows, match):
    for n, row in enumerate(rows, 1):
        if match(row):
            yield _item("search_hit", source, f"{locator}#L{n}", _marked(rows, n), path=locator,
                        coordinate="file_line", line_no=n)


def _search_log_rows(scans, search, match, reviews=False):
    sid = search.get("session_id")
    if search["scope"] == "session" and (not isinstance(sid, str) or sid not in scans):
        raise RequestError(f"session unavailable: {sid!r}")
    ids = [sid] if search["scope"] == "session" else sorted(scans)
    if match is None and search["scope"] != "session":
        raise RequestError("only a specific session line range supports an omitted matcher")
    for sid in ids:
        rows, blocks = scans[sid]
        lo, hi = search.get("start_line", 1), search.get("end_line", len(rows))
        if match is None and not {"start_line", "end_line"} <= search.keys():
            raise RequestError("a line type request requires start_line and end_line")
        if type(lo) is not int or type(hi) is not int or not 1 <= lo <= hi <= len(rows):
            raise RequestError(f"invalid line range for {sid}: {lo!r}–{hi!r}")
        if match is None:
            for n in range(lo, hi + 1):
                row = rows[n - 1]
                kind = str(row.get("type", "unknown")) if isinstance(row, dict) else "invalid_json"
                yield _item("search_line_type", ARCHIVE, f"{sid}#L{n}/type", kind,
                            session_id=sid, line_no=n, coordinate="jsonl_line")
            continue
        if reviews:
            for review, prompt in _forwarded_review_pairs(sid, rows, blocks, match):
                if lo <= review["line_no"] <= hi:
                    yield review
                    if prompt:
                        yield prompt
                    body = review["text"].splitlines()
                    for n, row in enumerate(body, 1):
                        if match(row):
                            yield _item("search_hit", ARCHIVE, f"{review['locator']}/L{n}", _marked(body, n),
                                        session_id=sid, line_no=review["line_no"], body_line=n,
                                        tool_use_id=review["tool_use_id"], coordinate="jsonl_line")
        context_lines = set()
        agents = {b["data"].get("id"): b for b in blocks if b["role"] == "assistant"
                  and b["data"].get("type") == "tool_use" and b["data"].get("name") in {"Agent", "Task"}}
        for block in blocks:
            n, data = block["line_no"], block["data"]
            if not lo <= n <= hi:
                continue
            kind = data.get("type")
            if reviews and (kind != "tool_result" or data.get("tool_use_id") not in agents):
                continue
            if kind == "tool_result":
                text = _result_text(data)
            elif kind == "tool_use":
                text = json.dumps(data.get("input"), ensure_ascii=False, sort_keys=True)
            else:
                text = data.get(kind, "") if kind in ("text", "thinking") else ""
            if not isinstance(text, str):
                continue
            body = text.splitlines()
            for j, row in enumerate(body, 1):
                if match(row):
                    yield _log_item("search_hit", block, _marked(body, j), f"/body/L{j}",
                                    body_line=j, block_type=kind)
                    if reviews:
                        call = agents[data["tool_use_id"]]
                        prompt = (call["data"].get("input") or {}).get("prompt", "")
                        delegation = _log_item("review_prompt", call, str(prompt))
                        yield delegation
                        yield _log_item("review", block, text, call_locator=delegation["locator"])
                    elif search["scope"] in ("session", "sessions"):
                        context_lines.update(range(max(lo, n - CONTEXT), min(hi, n + CONTEXT) + 1))
        for n in sorted(context_lines):
            row = rows[n - 1]
            yield _item("search_context", ARCHIVE, f"{sid}#L{n}/record",
                        json.dumps(row, ensure_ascii=False), session_id=sid, line_no=n,
                        coordinate="jsonl_line")


def _collect_searches(pack, searches, scans, artifacts, artifacts_root, requirements, rules):
    if not isinstance(searches, list):
        raise RequestError("searches must be a list")
    logs = []
    pack["selection"]["searches"] = logs
    for search in searches:
        if not isinstance(search, dict):
            logs.append({"request": search, "status": "unavailable", "detail": "search must be an object"})
            continue
        scope = search.get("scope")
        log = {"request": search, "status": "complete", "evidence_ids": [], "hit_count": None}
        logs.append(log)
        try:
            if not isinstance(search.get("purpose"), str) or not search["purpose"].strip():
                raise RequestError("purpose is required")
            match = _matcher(search) if {"terms", "regex"} & search.keys() else None
            if scope in ("sessions", "session", "reviews"):
                matches = list(_search_log_rows(scans, search, match, reviews=scope == "reviews"))
                log["actual_scope"] = ([search.get("session_id")] if scope == "session" else sorted(scans))
                gaps = [g for g in pack["gaps"] if g["reason"] in {
                    "archive_file_unreadable", "archive_directory_unavailable", "invalid_archive_line"}]
                if scope == "session":
                    gaps = [g for g in gaps if g.get("session_id") == search["session_id"]
                            or g.get("path") == pack["selection"]["sessions"].get(search["session_id"])]
                if not log["actual_scope"]:
                    raise RequestError("no readable archive sessions")
            else:
                if match is None:
                    raise RequestError("a file search requires terms or regex")
                if scope == "artifacts":
                    docs = {p.relative_to(artifacts_root).as_posix(): rows for p, rows in artifacts.items()}
                    source, missing = SNAPSHOT, {"artifact_unreadable"}
                elif scope == "requirements":
                    docs = requirements
                    source, missing = SNAPSHOT, {"requirement_unavailable"}
                elif scope == "skill":
                    skill = search.get("skill")
                    docs = {loc: rows for loc, (item, rows) in rules.items() if item["skill"] == skill}
                    source, missing = "规则文件", {"rule_tree_unavailable", "rule_file_unreadable",
                                                     "historical_rules_unavailable", "skill_install_not_authorized"}
                else:
                    raise RequestError(f"unknown search scope: {scope!r}")
                log["actual_scope"] = sorted(docs)
                gaps = [g for g in pack["gaps"] if g["reason"] in missing
                        and (scope != "skill" or g.get("skill") == search.get("skill"))]
                matches = [item for loc, rows in sorted(docs.items())
                           for item in _search_file_rows(source, loc, rows, match)]
                if scope in {"requirements", "skill"}:
                    for receipt in pack["evidence"]:
                        if scope == "requirements" and receipt["kind"] != "requirement_excerpt":
                            continue
                        if scope == "skill" and (receipt["kind"] != "rule_read" or
                                                 receipt["skill"] != skill):
                            continue
                        loc = receipt["locator"]
                        log["actual_scope"].append(loc)
                        rows = receipt["text"].splitlines()
                        for n, row in enumerate(rows, 1):
                            if match(row):
                                matches.append(_item("search_hit", ARCHIVE, f"{loc}/receipt/L{n}",
                                                     _marked(rows, n), path=receipt["path"],
                                                     session_id=receipt["session_id"], line_no=receipt["line_no"],
                                                     block=receipt["block"], result_line=n, coordinate="jsonl_line"))
                if not log["actual_scope"]:
                    raise RequestError(f"no readable documents for {scope}")
            if gaps:
                log["status"] = "partial"
                log["read_gaps"] = gaps
            log["hit_count"] = sum(e["kind"] == "search_hit" for e in matches) if match else len(matches)
            log["evidence_ids"] = list(dict.fromkeys(e["id"] for e in matches))
            pack["evidence"].extend(matches)
        except (RequestError, re.error, TypeError) as exc:
            log["status"] = "unavailable"
            log["detail"] = str(exc)


def _history_search(query, request, archive_root):
    from collector.collection import historical_collections

    items, logs = [], []
    batch = archive_root.parent
    try:
        if not request.get("collection_id") or request["collection_id"] != batch.name:
            raise RequestError("当前归档未绑定采集版本")
        if query.get("scope") not in ("session", "sessions", "reviews", "artifacts"):
            raise RequestError("历史查档只支持会话、评审和产物")
        cwd, = request["workdirs"]
        if Path(cwd).name != request["project"]:
            raise RequestError("项目与授权目录不符")
        current = dict(query)
        current.pop("history")
        for prior in historical_collections(batch, cwd):
            manifest = json.loads((prior / "manifest.json").read_bytes())
            evidence, receipts = collect_followup_searches(
                [current], dict(request, candidate=None, collection_id=prior.name),
                prior / "archive", prior / "artifacts")
            version = dict(collection_id=prior.name, collected_at=manifest["collected_at"])
            mapping = {}
            for row in evidence:
                locator = f"collections/{prior.name}/{row['locator']}"
                eid = _evidence_id(row["kind"], row["source"], locator)
                mapping[row["id"]] = eid
                items.append(dict(row, id=eid, locator=locator, **version))
            for receipt in receipts:
                logs.append(dict(receipt, request=query, **version,
                                 evidence_ids=[mapping[e] for e in receipt.get("evidence_ids", [])]))
        if not logs:
            raise RequestError("本目录无可用历史版本")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logs.append(dict(request=query, status="unavailable", detail=str(exc), evidence_ids=[]))
    return items, logs


def collect_followup_searches(searches, request, archive_root, artifacts_root, *, scan_cache=None):
    """Execute a model's searches within the same request scope as the first pass."""
    if any(isinstance(q, dict) and q.get("history") is True for q in searches):
        items, logs = [], []
        for q in searches:
            if isinstance(q, dict) and q.get("history") is True:
                found, receipts = _history_search(q, request, archive_root)
            else:
                found, receipts = collect_followup_searches([q], request, archive_root, artifacts_root)
            items.extend(found)
            logs.extend(receipts)
        return items, logs
    if request.get("candidate"):
        pack = collect_candidate_evidence(dict(request, searches=searches), archive_root, artifacts_root)
    else:
        # A case without a snapshot anchor still has its authorised archive sessions.
        pack = {"selection": {}, "evidence": [], "gaps": []}
        # 无锚点查询只读同一批快照，入口行和查找词不改变可读取的材料。
        key = (archive_root, artifacts_root, json.dumps(
            {k: v for k, v in request.items() if k != "entry"}, sort_keys=True))
        cached = scan_cache.get(key) if scan_cache is not None else None
        if cached is None:
            files = _session_files(archive_root, {Path(w) for w in request["workdirs"]}, request.get("time_range"), pack["gaps"])
            limits = _archive_line_limits(files, request.get("time_range"))
            scans = {}
            for sid, path in files.items():
                try:
                    scans[sid] = _session_blocks(path, pack["gaps"], limits.get(sid))
                except (OSError, UnicodeError) as exc:
                    pack["gaps"].append(dict(reason="archive_file_unreadable", session_id=sid, path=str(path),
                                             detail=str(exc)))
            artifacts = {}
            root = request.get("artifact_root")
            project = artifacts_root / request["project"]
            if root:
                folder = project / _relative(root)
                if _inside(project, folder) and _inside(artifacts_root, project):
                    for path in sorted(folder.rglob("*")):
                        if path.suffix.lower() in TEXT_SUFFIXES and path.is_file() and _inside(folder, path):
                            try:
                                artifacts[path] = _file_rows(path)
                            except (OSError, UnicodeError):
                                pack["gaps"].append({"reason": "artifact_unreadable", "path": str(path)})
            if scan_cache is not None:
                scan_cache[key] = files, scans, artifacts, list(pack["gaps"])
        else:
            files, scans, artifacts, gaps = cached
            pack["gaps"].extend(gaps)
        pack["selection"]["sessions"] = {sid: str(path) for sid, path in files.items()}
        _collect_searches(pack, searches, scans, artifacts, artifacts_root, {}, {})
        _collect_review_reads(pack, files, scans, {Path(w) for w in request["workdirs"]})
    logs = pack["selection"].get("searches")
    if logs is None:
        logs = [{"request": q, "status": "unavailable", "read_gaps": pack["gaps"]} for q in searches]
    if request.get("collection_id") and request["collection_id"] == archive_root.parent.name:
        manifest = json.loads((archive_root.parent / "manifest.json").read_bytes())
        for log in logs:
            query = log.get("request")
            if not isinstance(query, dict):
                continue
            log.update(collection_id=manifest["collection"], collected_at=manifest["collected_at"])
            is_file = query.get("scope") in ("artifacts", "requirements")
            reasons = {"sensitive_file", "unreadable_text", "workdir_unavailable"} if is_file else {
                "invalid_row", "sensitive_row", "outside_time_range"}
            exclusions = [gap for gap in manifest["gaps"] if gap["reason"] in reasons
                          and gap.get("workdir", request["workdirs"][0]) in request["workdirs"]
                          and (not query.get("session_id") or Path(gap.get("file", "")).stem in {
                              query["session_id"], str(query["session_id"]).removeprefix("codex-")})]
            if query.get("scope") == "session" and log["status"] == "complete":
                exclusions = [g for g in exclusions if "line" not in g or
                              query.get("start_line", 1) <= g["line"] <= query.get("end_line", sys.maxsize)]
            if exclusions and log["status"] == "complete":
                log["status"] = "partial"
                log["read_gaps"] = exclusions
    ids = {i for log in logs for i in log.get("evidence_ids", [])}
    return [e for e in pack["evidence"] if e["id"] in ids], logs


PRIORITY = {
    "anchor": 0, "entry": 0, "artifact_link": 1, "user_message": 1, "user_verdict": 1, "user_question": 1,
    "historical_read_hit": 1, "artifact": 2, "write": 2, "write_result": 2, "script": 2, "script_result": 2,
    "review": 3, "review_prompt": 3, "review_read": 3, "search_hit": 3, "search_line_type": 3, "search_context": 7,
    "rule": 4, "rule_injection": 4, "rule_read": 4, "requirement": 5,
    "requirement_excerpt": 5, "state": 6, "decision": 6, "thinking": 7, "assistant_text": 8,
}


def _apply_budget(pack, limits, rules, match):
    items = _dedupe(pack["evidence"])
    changes = []
    total = before = sum(len(item["text"]) for item in items)
    cap = before if limits["max_chars"] is None else limits["max_chars"]
    limit = limits["max_thinking_chars"]
    for item in items:
        text = item["text"]
        if limit is not None and item["kind"] == "thinking" and len(text) > limit:
            item["text"] = text[:limit]
            total -= len(text) - limit
            changes.append({"id": item["id"], "locator": item["locator"], "reason": "thinking_limit",
                            "before_chars": len(text), "after_chars": limit})
    ordered = sorted(items, key=lambda e: (PRIORITY[e["kind"]], e["source"], e["locator"]))
    dropped = set()

    def drop(item):
        size = len(item["text"])
        dropped.add(item["id"])
        changes.append({"id": item["id"], "locator": item["locator"], "reason": "character_budget",
                        "before_chars": size, "after_chars": 0})
        return size

    for item in reversed(ordered):
        if total <= cap or PRIORITY[item["kind"]] <= PRIORITY["rule"]:
            break
        total -= drop(item)
    counts = pack["selection"].get("rules", {}).get("timeline_occurrences", {})
    for skill in sorted({e["skill"] for e in items if "skill" in e},
                        key=lambda name: (counts.get(name, 0), name)):
        if total <= cap:
            break
        for item in (e for e in ordered if e["kind"] == "rule" and e["skill"] == skill):
            _, rows = rules[item["locator"]]
            hits = {n for n, row in enumerate(rows, 1) if match(row)}
            context = limits["rule_context"]
            keep = sorted({i for n in hits for i in range(max(1, n - context),
                                                         min(len(rows), n + context) + 1)})
            text = "\n".join(f"{'→ ' if i in hits else '  '}{i:>4}| {rows[i - 1]}" for i in keep)
            original = len(item["text"])
            if len(text) >= original:
                continue
            changes.append({"id": item["id"], "locator": item["locator"], "reason": "rule_context",
                            "before_chars": original, "after_chars": len(text)})
            total -= original - len(text)
            if text:
                item["text"] = text
                item["verified_scope"] += "_excerpt"
            else:
                dropped.add(item["id"])
    for item in reversed(ordered):
        if total <= cap:
            break
        if item["id"] in dropped or item["kind"] in ("entry", "anchor"):
            continue
        total -= drop(item)
    if total > cap:
        pack["gaps"].append({"reason": "required_anchor_and_entry_exceed_budget",
                             "minimum_chars": total, "max_chars": cap})
    pack["evidence"] = [item for item in ordered if item["id"] not in dropped]
    pack["selection"]["budget"] = {"unit": "evidence_text_characters", "before_chars": before,
                                   "after_chars": total, "changes": changes}
    for log in pack["selection"].get("searches", []):
        log["omitted_evidence_ids"] = [i for i in log["evidence_ids"] if i in dropped]


def _chronological_key(item):
    raw = item.get("ts")
    stamp = _parse_ts(raw) if isinstance(raw, str) else None
    known = stamp is not None and stamp.tzinfo is not None
    return (not known, stamp if known else None, item["session_id"],
            item["line_no"], item.get("block", 0))


def collect_query(query, folder):
    """Search one archived project from a user-supplied sentence, without known locations."""
    if not query.strip() or not folder.is_dir():
        raise RequestError("query and a project archive directory are required")
    phrases = re.findall(r"[‘“]([^’”]+)[’”]", query)
    phrases = [part.replace("`", "").strip() for part in phrases] or [query.strip()]
    identifiers = re.findall(r"`([A-Za-z_]\w*)`", query)
    grams = {part[i:i+3] for phrase in phrases for part in re.findall(r"[\u4e00-\u9fff]+", phrase)
             for i in range(len(part)-2)}
    ranked = {}
    gaps = []

    def consider(kind, block, body, path=None, field="text"):
        for n, line in enumerate(body.splitlines(), 1):
            clean = line.replace("`", "")
            exact = any(p in clean for p in phrases)
            if not exact and not any(word in line for word in identifiers):
                continue
            overlap = sum(g in line for g in grams)
            if not exact and grams and not overlap:
                continue
            score = (query in line, exact, overlap)
            pos = next((line.find(word) for word in identifiers if word in line), 0)
            snippet = line[max(0, pos-140):max(0, pos-140)+450]
            group = ranked.setdefault(kind, {})
            if snippet not in group or score > group[snippet][0]:
                if field in {"attachment/prompt", "origin/handbackReportText"}:
                    sid, line_no = block["session_id"], block["line_no"]
                    item = _item(kind, ARCHIVE, f"{sid}#L{line_no}/{field}/L{n}", snippet,
                                 session_id=sid, line_no=line_no, ts=block["ts"], coordinate="jsonl_line")
                else:
                    item = _log_item(kind, block, snippet, f"/{field}/L{n}", path=path)
                group[snippet] = (score, item)

    for path in sorted(folder.glob("*.jsonl")):
        if path.is_symlink() or not path.is_file():
            continue
        rows, blocks = _session_blocks(path, gaps)
        for n, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                continue
            att = row.get("attachment") or {}
            if (row.get("type") == "attachment" and att.get("type") == "queued_command"
                    and (att.get("origin") or {}).get("kind") == "human" and isinstance(att.get("prompt"), str)):
                block = dict(session_id=path.stem, line_no=n, block=1, ts=row.get("timestamp"), data={})
                consider("user_message", block, att["prompt"], field="attachment/prompt")
        for review in _forwarded_reviews(path.stem, rows, lambda text: True):
            consider("review", review, review["text"], field="origin/handbackReportText")
        reads = {}
        for block in blocks:
            data = block["data"]
            typ = data.get("type")
            if block["role"] == "assistant" and typ == "tool_use":
                inp = data.get("input") or {}
                if data.get("name") == "Read":
                    reads[data.get("id")] = inp.get("file_path")
                elif data.get("name") in WRITE_TOOLS:
                    for field, body in _write_fields(data["name"], inp):
                        if isinstance(body, str):
                            consider("write", block, body, inp.get("file_path"), field)
            elif block["role"] == "user" and typ == "tool_result" and not data.get("is_error"):
                target = reads.get(data.get("tool_use_id"))
                if target:
                    consider("read_result", block, _result_text(data), target, "content")
            elif typ == "text" and block["role"] in {"assistant", "user"}:
                row = rows[block["line_no"]-1]
                if block["role"] == "user" and (row.get("isMeta") or (row.get("origin") or {}).get("kind") != "human"):
                    continue
                consider("assistant_text" if block["role"] == "assistant" else "user_message",
                         block, data.get("text", ""))
    evidence = []
    for kind, group in ranked.items():
        best = sorted(group.values(), key=lambda hit: hit[0], reverse=True)
        evidence.extend(item for _, item in best[:4])
    evidence.sort(key=_chronological_key)
    return dict(query=query, phrases=phrases, identifiers=identifiers, evidence=evidence, gaps=gaps)


def _quote_text(text):
    return re.sub(r"[\s*`]", "", text)


def _quoted_passages(text):
    return [next(part for part in match if part) for match in re.findall(
        r'```(.+?)```|“([^”]+)”|‘([^’]+)’|"([^"\n]+)"', text, re.S)]


def _matching_read_lines(blocks, workdir, archive_file, passages):
    """Yield literal matches from successful Read receipts in the supplied history."""
    literals = {p: _quote_text(p) for p in passages if _quote_text(p)}
    reads = {}
    for block in blocks:
        data = block["data"]
        if block["role"] == "assistant" and data.get("type") == "tool_use" and data.get("name") == "Read":
            target = _project_path(workdir, workdir, data.get("input", {}).get("file_path"))
            if target and data.get("id"):
                reads[data["id"]] = (block, target)
        if block["role"] != "user" or data.get("type") != "tool_result" or data.get("is_error"):
            continue
        call = reads.get(data.get("tool_use_id"))
        if not call:
            continue
        for index, line in enumerate(_result_text(data).splitlines(), 1):
            numbered = re.match(r"^\s*(\d+)(?:\t|→)(.*)$", line)
            body = numbered[2] if numbered else line
            clean = _quote_text(body)
            matched = [p for p, literal in literals.items() if literal in clean]
            if matched:
                yield _log_item("historical_read_hit", block, body, f"/result/L{index}",
                                archive_file=str(archive_file), path=str(call[1]),
                                read_line=call[0]["line_no"], result_line=index,
                                document_line=int(numbered[1]) if numbered else None), matched


def collect_quoted_context(query, folder, workdir):
    """Resolve an explicit quotation using only earlier replies from the question's session."""
    gaps, entries = [], []
    needle = _quote_text(query)
    if not needle or not folder.is_dir() or not workdir.is_dir():
        raise RequestError("query, session directory and workdir must exist")
    for path in sorted(folder.glob("*.jsonl")):
        if path.is_symlink() or read_session_cwd(path) != str(workdir):
            continue
        rows, blocks = _session_blocks(path, gaps)
        for block in blocks:
            data = block["data"]
            row = rows[block["line_no"] - 1]
            if (block["role"] == "user" and not row.get("isMeta")
                    and (row.get("origin") or {}).get("kind") == "human"
                    and data.get("type") == "text" and _quote_text(data["text"]).endswith(needle)):
                entries.append((block, path, rows, blocks))

    evidence = []
    pack = dict(query=query, evidence=evidence, gaps=gaps, workdir=str(workdir),
                sessions_dir=str(folder), links=[])
    if len(entries) != 1:
        gaps.append(dict(reason="question_missing_or_ambiguous", candidates=[
            f"{p}#L{b['line_no']}" for b, p, _, _ in entries]))
        return pack
    entry, path, rows, blocks = entries[0]
    return _quoted_entry_context(pack, entry, path, rows, blocks, workdir, current_files=True)


def collect_packet_context(packets, session_file):
    """Resolve the known archive entry once per packet, sharing the parsed session."""
    if not packets:
        return
    gaps = []
    rows, blocks = _session_blocks(session_file, gaps)
    cwd = read_session_cwd(session_file)
    entries = {b["line_no"]: b for b in blocks if b["role"] == "user"
               and b["data"].get("type") == "text"
               and not rows[b["line_no"] - 1].get("isMeta")
               and (rows[b["line_no"] - 1].get("origin") or {}).get("kind") == "human"}
    for packet in packets:
        entry = entries.get(packet["line_no"])
        pack = {"evidence": [], "links": [], "gaps": list(gaps)}
        if entry and cwd:
            _quoted_entry_context(pack, entry, session_file, rows, blocks, Path(cwd), current_files=False)
        else:
            pack["gaps"].append({"reason": "entry_context_unavailable"})
        packet["collector_evidence"] = pack["evidence"]
        packet["evidence"]["entry_context"] = {"links": pack["links"], "gaps": pack["gaps"]}


def _quoted_entry_context(pack, entry, path, rows, blocks, workdir, *, current_files):
    evidence, gaps = pack["evidence"], pack["gaps"]
    body = entry["data"]["text"]
    question = _log_item("entry", entry, body, archive_file=str(path))
    evidence.append(question)
    quotes = _quoted_passages(body)
    if not quotes and current_files:
        gaps.append(dict(reason="no_explicit_quote", entry=question["id"]))
    # Follow the recorded parent chain when present, so sibling branches cannot supply a reply.
    ancestors = _ancestor_ids(rows, entry["line_no"])
    earlier = [b for b in blocks if b["line_no"] < entry["line_no"] and
               (ancestors is None or rows[b["line_no"] - 1].get("uuid") in ancestors)]
    if not current_files:
        # 用户常直接粘贴旧交付的一句，前面只有“不要”等引导语，没有引号。
        # 只把唯一连续原文作为回查线索。是否构成错误交给审核者判断。
        if not quotes:
            replies = [_quote_text(b["data"]["text"]) for b in earlier
                       if b["role"] == "assistant" and b["data"].get("type") == "text"]
            for segment in re.split(r"[。！？：，；\n]", body):
                literal = _quote_text(segment)
                if len(literal) >= 10 and sum(literal in text for text in replies) == 1:
                    quotes.append(segment)
        terms = quotes or [body]
        for review in _forwarded_reviews(entry["session_id"], rows[:entry["line_no"] - 1],
                                         lambda text: any(t and t in text for t in terms)):
            if ancestors is None or rows[review["line_no"] - 1].get("uuid") in ancestors:
                evidence.append(review)
    for quote in quotes:
        literal = _quote_text(quote)
        if not literal:
            continue
        replies = [b for b in earlier if b["role"] == "assistant" and b["data"].get("type") == "text"
                   and literal in _quote_text(b["data"]["text"])]
        if not replies:
            found = False
            for item, _ in _matching_read_lines(earlier, workdir, path, [quote]):
                evidence.append(item)
                pack["links"].append(dict(source=question["id"], target=item["id"],
                                          quote=quote, relation="same_text_in_prior_read"))
                found = True
            if found:
                continue
        if len(replies) != 1:
            gaps.append(dict(reason="quote_missing_or_ambiguous", quote=quote, candidates=[
                f"{path}#L{b['line_no']}/B{b['block']}" for b in replies]))
            continue
        reply = replies[0]
        text = reply["data"]["text"]
        source = _log_item("quoted_reply", reply, text, archive_file=str(path))
        evidence.append(source)
        pack["links"].append(dict(source=question["id"], target=source["id"], quote=quote))
        refs = re.findall(r"`([^`\n]+?):([1-9]\d*)(?:[-–]([1-9]\d*))?`", text)
        if not refs or not current_files:
            history = [b for b in earlier if b["line_no"] < reply["line_no"]]
            prompt = next((b for b in reversed(history) if b["role"] == "user"
                           and b["data"].get("type") == "text"
                           and not rows[b["line_no"] - 1].get("isMeta")
                           and (rows[b["line_no"] - 1].get("origin") or {}).get("kind") == "human"), None)
            prompt_text = prompt["data"]["text"] if prompt else ""
            prompt_quotes = _quoted_passages(prompt_text)
            if prompt_text.strip():
                prompt_quotes.append(prompt_text.strip())
            found = False
            for item, matches in _matching_read_lines(history, workdir, path, [quote, *prompt_quotes]):
                evidence.append(item)
                for passage in matches:
                    basis = source
                    if passage in prompt_quotes:
                        basis = _log_item("prior_user_message", prompt, prompt_text, archive_file=str(path))
                        evidence.append(basis)
                        edge = dict(source=source["id"], target=basis["id"], relation="preceding_user_message")
                        if edge not in pack["links"]:
                            pack["links"].append(edge)
                    pack["links"].append(dict(source=basis["id"], target=item["id"],
                                              quote=passage, relation="same_text_in_prior_read"))
                found = True
            if not found:
                gaps.append(dict(reason="prior_read_not_matched" if refs else "reply_has_no_file_line_reference", reply=source["id"],
                                 historical_read_search="no_literal_match_before_reply"))
        if not current_files:
            continue
        for raw, number, last in dict.fromkeys(refs):
            target = _project_path(workdir, workdir, raw)
            n, end = int(number), int(last or number)
            reference = f"{raw}:{number}" + (f"-{last}" if last else "")
            try:
                if not target or target.suffix.lower() not in TEXT_SUFFIXES or not target.is_file():
                    raise ValueError("outside workdir, missing or unsupported")
                lines = _file_rows(target)
                if not n <= end <= len(lines):
                    raise ValueError("line out of range")
            except (OSError, UnicodeError, ValueError) as exc:
                gaps.append(dict(reason="citation_unavailable", reply=source["id"],
                                 reference=reference, detail=str(exc)))
                continue
            excerpt = (_marked(lines, n) if n == end else
                       "\n".join(f"{i:>4}| {lines[i - 1]}" for i in range(n, end + 1)))
            locator = f"{target}#L{n}" + (f"-L{end}" if last else "")
            item = _item("current_file", "当前工作目录", locator, excerpt,
                         path=str(target), line_no=n, coordinate="file_line")
            evidence.append(item)
            pack["links"].append(dict(source=source["id"], target=item["id"], reference=reference))
    pack["evidence"] = _dedupe(evidence)
    return pack


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--request", type=Path)
    source.add_argument("--query", help="search a user sentence in one project archive directory")
    parser.add_argument("--artifacts-root", type=Path)
    parser.add_argument("--archive-root", type=Path)
    parser.add_argument("--workdir", type=Path, help="trace a quoted question in this project")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.workdir and args.request:
            parser.error("--workdir requires --query")
        if args.workdir:
            args.workdir = args.workdir.expanduser().resolve()
            if args.archive_root is None:
                args.archive_root = Path.home() / ".claude/projects" / encode_workdir(args.workdir)
        if args.archive_root is None:
            parser.error("--archive-root is required without --workdir")
        output = args.output.resolve()
        if any(root and output.is_relative_to(root.resolve()) for root in (args.archive_root, args.artifacts_root)):
            raise RequestError("output must be outside the archive and artifact roots")
        if args.output.exists() or args.output.is_symlink():
            raise RequestError(f"output already exists: {args.output}")
        if args.workdir:
            pack = collect_quoted_context(args.query, args.archive_root, args.workdir)
        elif args.query is not None:
            pack = collect_query(args.query, args.archive_root)
        else:
            if args.artifacts_root is None:
                parser.error("--request requires --artifacts-root")
            request = json.loads(args.request.read_text(encoding="utf-8"))
            pack = collect_candidate_evidence(request, args.archive_root, args.artifacts_root)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=args.output.parent) as handle:
            json.dump(pack, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.link(handle.name, args.output)
        if not pack["evidence"] or (args.workdir and pack["gaps"]) or (args.request and not any(e["kind"] == "anchor" for e in pack["evidence"])):
            print(f"证据收集未完成，原因见 {args.output}", file=sys.stderr)
            return 1
    except (OSError, ValueError, UnicodeError, RuntimeError) as exc:
        print(f"证据收集失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
