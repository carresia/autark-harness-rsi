"""收集范围解析：workdir 编码、会话列举、since 过滤、注入检测与全量发现 —— FR-C2。"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Set

from collector.card import skill_names

_SINCE_DAYS = {"T-1": 1, "T-7": 7, "T-30": 30}


def encode_workdir(workdir: Path) -> str:
    return str(Path(workdir).expanduser().absolute()).replace("/", "-")


def list_sessions_in_encoded(encoded_dir: Path) -> List[Path]:
    return sorted(p for p in encoded_dir.glob("*.jsonl") if p.is_file())


def list_sessions(projects_root: Path, workdir: Path) -> List[Path]:
    d = Path(projects_root) / encode_workdir(workdir)
    if not d.is_dir():
        return []
    return list_sessions_in_encoded(d)


def _parse_ts(raw: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def session_first_ts(path: Path) -> Optional[datetime]:
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = o.get("timestamp") if isinstance(o, dict) else None
            if ts:
                parsed = _parse_ts(str(ts))
                if parsed:
                    return parsed
    return None


def since_cutoff(since: str, now: Optional[datetime] = None) -> datetime:
    ref = (now or datetime.now(timezone.utc)).astimezone()
    midnight = ref.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=_SINCE_DAYS[since])


def sessions_in_scope(projects_root: Path, workdir: Path,
                      cutoff: Optional[datetime]) -> List[Path]:
    sessions = list_sessions(projects_root, workdir)
    if cutoff is None:
        return sessions
    return [p for p in sessions
            if (ts := session_first_ts(p)) is None or ts >= cutoff]


_INJECT_MARKER = "Base directory for this skill"
_RE_FRONTMATTER_NAME = re.compile(r"^name:\s*(\S+)", re.MULTILINE)
_RE_COMMAND_NAME = re.compile(r"<command-name>\s*/?(?:[^/<>\s]+:)?([^<>\s/]+)\s*</command-name>")
_RE_BASE_DIR = re.compile(re.escape(_INJECT_MARKER) + r":\s*(\S+)")


def skill_name_from_injection(text: str) -> Optional[str]:
    m = _RE_FRONTMATTER_NAME.search(text)
    if m:
        return m.group(1)
    m = _RE_COMMAND_NAME.search(text)
    if m:
        return m.group(1)
    m = _RE_BASE_DIR.search(text)
    if m:
        return os.path.basename(m.group(1).rstrip("/"))
    return None


def _iter_injection_texts(path: Path):
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if _INJECT_MARKER not in line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not (isinstance(o, dict) and o.get("type") == "user" and o.get("isMeta")):
                continue
            content = (o.get("message") or {}).get("content")
            if isinstance(content, str):
                if _INJECT_MARKER in content:
                    yield content
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and isinstance(block.get("text"), str) \
                            and _INJECT_MARKER in block["text"]:
                        yield block["text"]


def skill_names_in_session(path: Path) -> Set[str]:
    names: Set[str] = set()
    for text in _iter_injection_texts(path):
        name = skill_name_from_injection(text)
        if name:
            names.add(name)
    return names


def read_session_cwd(path: Path) -> Optional[str]:
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            cwd = o.get("cwd") if isinstance(o, dict) else None
            if cwd:
                return str(cwd)
    return None


def discover_workdirs(projects_root: Path, skill: str) -> List[Path]:
    targets = set(skill_names(skill))
    found: List[Path] = []
    if not Path(projects_root).is_dir():
        return []
    for d in sorted(Path(projects_root).iterdir()):
        if not d.is_dir():
            continue
        hit = False
        for session in list_sessions_in_encoded(d):
            if targets & skill_names_in_session(session):
                hit = True
                break
        if not hit:
            continue
        for session in list_sessions_in_encoded(d):
            cwd = read_session_cwd(session)
            if cwd:
                found.append(Path(cwd))
                break
    return sorted(set(found))
