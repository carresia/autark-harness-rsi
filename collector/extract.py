"""归档 jsonl → 事件抽取（FR-D1）。单遍扫描，判定式以 SPEC CON-3 为准（2026-12-03 实证校准）。"""
import json
import re
from itertools import islice
from pathlib import Path
from typing import List, Optional

from collector.scope import skill_name_from_injection

RELEASE_RE = re.compile(r"pev-skill-release:\s*([\w.-]+)")
INJECTION_MARK = "Base directory for this skill"

SEVERE_WORDS = ["愚蠢", "傻逼", "离谱", "荒谬"]
HIGH_WORDS = ["错误", "不需要", "不要", "不许", "必须", "不行", "！！"]
NORMAL_WORDS = ["为什么", "为啥", "啥", "什么", "怎么", "？", "?"]
ACCEPTANCE_WORDS = ["done", "继续", "确认交付", "收货", "验收通过"]
PRAISE_WORDS = ["很好", "做得好", "做的好", "比较好", "不错"]

ANSWER_PAIR_RE = re.compile(r'"((?:[^"\\]|\\.)*)"\s*=\s*"((?:[^"\\]|\\.)*)"')


def correction_tier(text: str) -> Optional[str]:
    """severe > high > normal 依序判；无命中 → None。"""
    if any(w in text for w in SEVERE_WORDS):
        return "severe"
    if any(w in text for w in HIGH_WORDS):
        return "high"
    if any(w in text for w in NORMAL_WORDS):
        return "normal"
    return None


def is_acceptance(text: str) -> bool:
    lowered = text.lower()
    return any(w in lowered for w in ACCEPTANCE_WORDS)


def is_praise(text: str) -> bool:
    return any(w in text for w in PRAISE_WORDS)


def _parse_answers(raw_result: str, questions: List[dict]) -> tuple:
    """从结果文本解析 问→答 映射与自由输入标记；按问句文本对位，对不上按序号。"""
    answers, free_input = {}, {}
    labels = {q["question"]: [o for o in q["options"]] for q in questions}
    pairs = ANSWER_PAIR_RE.findall(raw_result or "")
    for idx, (q_text, a_text) in enumerate(pairs):
        q = q_text if q_text in labels else (questions[idx]["question"] if idx < len(questions) else q_text)
        answers[q] = a_text
        free_input[q] = bool(labels.get(q)) and a_text not in labels[q]
    return answers, free_input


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


def parse_session_file(path: Path, *, last_line: Optional[int] = None) -> List[dict]:
    events: List[dict] = []
    session_id = path.stem
    start_payload: dict = {}
    got_cli_version = got_model = False
    pending_asks: dict = {}          # tool_use_id -> questions
    open_validates: dict = {}        # tool_use_id -> (ts, command)，配对完成才发事件（评审 I-4）

    def _blocks(content):
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict):
                    yield b

    with path.open() as fh:
        for line_no, line in enumerate(islice(fh, last_line), 1):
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

            if o.get("type") == "assistant":
                for b in _blocks(o.get("message", {}).get("content")):
                    if b.get("type") != "tool_use":
                        continue
                    name, inp = b.get("name"), b.get("input", {}) or {}
                    if name == "AskUserQuestion":
                        qs = []
                        for q in b.get("input", {}).get("questions", []):
                            qs.append({
                                "question": q.get("question", ""),
                                "header": q.get("header", ""),
                                "options": [opt.get("label", "") for opt in q.get("options", [])],
                            })
                        pending_asks[b.get("id")] = qs
                    elif name in ("Write", "Edit", "MultiEdit"):
                        payload = {"tool": name, "file_path": inp.get("file_path"),
                                   "input": inp}
                        if name == "Write":
                            payload["content"] = inp.get("content")
                        else:
                            payload["old_string"] = inp.get("old_string")
                            payload["new_string"] = inp.get("new_string")
                        events.append({
                            "kind": "patch.applied", "session_id": session_id, "ts": ts,
                            "dedupe_key": b.get("id"), "payload": payload,
                        })
                    elif name == "Bash" and "validate.py" in str(inp.get("command", "")):
                        open_validates[b.get("id")] = (ts, inp.get("command"))
                continue

            if o.get("type") != "user":
                continue

            content = o.get("message", {}).get("content")
            text = _line_text(content)
            is_meta = bool(o.get("isMeta"))
            origin_kind = (o.get("origin") or {}).get("kind")

            for b in _blocks(content):
                if b.get("type") != "tool_result":
                    continue
                if b.get("tool_use_id") in open_validates:
                    raw = b.get("content", "")
                    if isinstance(raw, list):
                        raw = "\n".join(x.get("text", "") for x in raw if isinstance(x, dict))
                    vts, vcmd = open_validates.pop(b.get("tool_use_id"))
                    events.append({
                        "kind": "validate.run", "session_id": session_id, "ts": vts,
                        "dedupe_key": b.get("tool_use_id"),
                        "payload": {"command": vcmd, "result_text": raw},
                    })
                if b.get("tool_use_id") in pending_asks:
                    qs = pending_asks.pop(b.get("tool_use_id"))
                    raw = b.get("content", "")
                    if isinstance(raw, list):
                        raw = "\n".join(x.get("text", "") for x in raw if isinstance(x, dict))
                    answers, free_input = _parse_answers(raw, qs)
                    events.append({
                        "kind": "user.ask_answer", "session_id": session_id, "ts": ts,
                        "dedupe_key": b.get("tool_use_id"),
                        "payload": {"questions": qs, "answers": answers,
                                    "free_input": free_input, "raw_result": raw,
                                    "line_no": line_no},
                    })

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
                        "line_no": line_no,
                    },
                })
                continue

            if (origin_kind == "human" and not is_meta and text
                    and not text.startswith("<command-name>")):
                dedupe_key = o.get("uuid") or f"typed-L{line_no}"
                events.append({
                    "kind": "user.typed", "session_id": session_id, "ts": ts,
                    "dedupe_key": dedupe_key,
                    "payload": {"text": text, "line_no": line_no},
                })
                tier = correction_tier(text)
                if tier is not None:
                    events.append({
                        "kind": "user.correction", "session_id": session_id, "ts": ts,
                        "dedupe_key": dedupe_key,
                        "payload": {"text": text, "severity": tier, "line_no": line_no},
                    })
                if is_acceptance(text):
                    events.append({
                        "kind": "user.acceptance", "session_id": session_id, "ts": ts,
                        "dedupe_key": dedupe_key,
                        "payload": {"text": text, "line_no": line_no},
                    })
                if is_praise(text):
                    events.append({
                        "kind": "user.positive_feedback", "session_id": session_id, "ts": ts,
                        "dedupe_key": dedupe_key,
                        "payload": {"text": text, "line_no": line_no},
                    })

    events.insert(0, {
        "kind": "session.start", "session_id": session_id, "ts": start_payload.get("first_ts"),
        "dedupe_key": "session", "payload": start_payload,
    })
    return events
