"""归档 jsonl → 事件抽取（FR-D1）。单遍扫描，判定式以 SPEC CON-3 为准（2026-12-03 实证校准）。"""
import json
import re
from pathlib import Path
from typing import List, Optional

from collector.scope import skill_name_from_injection

RELEASE_RE = re.compile(r"pev-skill-release:\s*([\w.-]+)")
INJECTION_MARK = "Base directory for this skill"


def _line_text(content) -> Optional[str]:
    """user 行内容 → 纯文本：str 原样；list 取 text 块拼接；其余 None。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        if parts:
            return "\n".join(parts)
    return None


def parse_session_file(path: Path) -> List[dict]:
    events: List[dict] = []
    session_id = path.stem
    start_payload: dict = {}
    got_cli_version = got_model = False

    with path.open() as fh:
        for line_no, line in enumerate(fh, 1):
            try:
                o = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(o, dict):
                continue
            ts = o.get("timestamp")

            if o.get("type") == "api-request" and not got_cli_version:
                start_payload["cli_version"] = o.get("version")
                got_cli_version = True

            if o.get("type") == "assistant" and not got_model:
                start_payload["model"] = o.get("requestedModel")
                got_model = True

            if "cwd" in o and "cwd" not in start_payload:
                start_payload["cwd"] = o.get("cwd")
            if "gitBranch" in o and "gitBranch" not in start_payload:
                start_payload["gitBranch"] = o.get("gitBranch")
            if ts is not None and "first_ts" not in start_payload:
                start_payload["first_ts"] = ts

            if o.get("type") != "user":
                continue

            content = o.get("message", {}).get("content")
            text = _line_text(content)
            is_meta = bool(o.get("isMeta"))
            origin_kind = (o.get("origin") or {}).get("kind")

            if is_meta and text and INJECTION_MARK in text:
                m = RELEASE_RE.search(text)
                events.append({
                    "kind": "skill.invoke", "session_id": session_id, "ts": ts,
                    "dedupe_key": o.get("uuid") or f"injection-L{line_no}",
                    "payload": {
                        "skill": skill_name_from_injection(text),
                        "text": text,
                        "release_id": m.group(1) if m else None,
                        "is_sidechain": bool(o.get("isSidechain")),
                    },
                })
                continue

            if (origin_kind == "human" and not is_meta and text
                    and not text.startswith("<command-name>")):
                events.append({
                    "kind": "user.typed", "session_id": session_id, "ts": ts,
                    "dedupe_key": o.get("uuid") or f"typed-L{line_no}",
                    "payload": {"text": text, "line_no": line_no},
                })

    events.insert(0, {
        "kind": "session.start", "session_id": session_id, "ts": start_payload.get("first_ts"),
        "dedupe_key": "session", "payload": start_payload,
    })
    return events
