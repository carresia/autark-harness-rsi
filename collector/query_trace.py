"""Offline experiment: follow a quoted question across local historical sources."""
import argparse
import json
import re
from pathlib import Path

from collector.evidence_collection import _session_blocks, _write_fields, WRITE_TOOLS


def normal(text):
    return re.sub(r"[\s`‘’“”]", "", text)


def trace(query, root):
    quote = re.search(r"[‘“](.+?)[’”]", query)
    phrase = normal(quote[1] if quote else query)
    names = re.findall(r"[A-Za-z_][A-Za-z_0-9]*", quote[1] if quote else query)
    investigation = Path.home() / ".claude/projects" / str(root).replace("/", "-")
    gaps, events, anchors = [], [], []

    def add(ts, path, line, kind, body):
        events.append((ts, str(path), line, kind, body))

    for path in sorted(investigation.glob("*.jsonl")):
        rows, blocks = _session_blocks(path, gaps)
        human = [b for b in blocks if b["data"].get("type") == "text"
                 and (rows[b["line_no"]-1].get("origin") or {}).get("kind") == "human"]
        for b in human:
            body = b["data"]["text"]
            if not normal(body).endswith(normal(query)):
                continue
            anchors.append((b["ts"], body))
            for h in human:
                if h["line_no"] >= b["line_no"]:
                    add(h["ts"], path, h["line_no"], "调查会话用户发言", h["data"]["text"])
            reply = next((h for h in blocks if h["line_no"] > b["line_no"]
                          and h["role"] == "assistant" and h["data"].get("type") == "text"
                          and (phrase in normal(h["data"]["text"]) or any(
                              k in h["data"]["text"] for k in names))), None)
            if reply:
                add(reply["ts"], path, reply["line_no"], "助手回复", reply["data"]["text"])
    if len(anchors) != 1:
        raise ValueError(f"expected one matching historical question, found {len(anchors)}")
    cutoff, entry = anchors[0]
    # Match a longer pasted passage where available, avoiding later reports about the question.
    pasted = [normal(s) for s in entry.splitlines() if phrase in normal(s) and normal(s) != normal(query)]
    for path in sorted((root / ".data/experiments").glob("*/*.md")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if any(s in normal(line) for s in pasted):
                add("", path, n, "文件逐字匹配，事件时间未知", line)

    for path in sorted((root / ".data/archive").glob("*/*.jsonl")):
        rows, blocks = _session_blocks(path, gaps)
        users = []
        matched_write = False
        for b in blocks:
            if not b["ts"] or b["ts"] > cutoff:
                continue
            n, d = b["line_no"], b["data"]
            origin = rows[n-1].get("origin") or {}
            report = origin.get("handbackReportText")
            if report and any(k in report for k in names):
                add(b["ts"], path, n, "评审或代理回信", report)
            if d.get("type") == "tool_use" and d.get("name") in WRITE_TOOLS:
                inp = d.get("input") or {}
                for field, body in _write_fields(d["name"], inp):
                    lines = body.splitlines()
                    keep = set()
                    for i, line in enumerate(lines):
                        if any(k in line for k in names):
                            keep.update(range(max(0, i-3), min(len(lines), i+4)))
                    if keep:
                        matched_write = True
                        excerpt = "\n".join(f"{i+1}| {lines[i]}" for i in sorted(keep))
                        add(b["ts"], path, n, f'{d["name"]} {inp.get("file_path")} {field}', excerpt)
            if d.get("type") == "text":
                body = d.get("text", "")
                if origin.get("kind") == "human":
                    users.append((b["ts"], str(path), n, "命中写入的会话内用户发言", body))
        if matched_write:
            events.extend(users)
    for ts, path, n, kind, body in sorted(set(events), key=lambda e: (not e[0], *e)):
        print(f'\n## {ts or "无时间"} · {kind}\n\n{path}:{n}\n\n{body}')
    if gaps:
        print("\n## 归档读取缺口\n", json.dumps(gaps, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    trace(parser.parse_args().query, Path.cwd())
