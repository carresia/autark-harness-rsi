"""收集范围解析：workdir 编码、会话列举、since 过滤 —— FR-C2。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

_SINCE_DAYS = {"T-1": 1, "T-7": 7, "T-30": 30}


def encode_workdir(workdir: Path) -> str:
    return str(Path(workdir).expanduser().absolute()).replace("/", "-")


def list_sessions(projects_root: Path, workdir: Path) -> List[Path]:
    d = Path(projects_root) / encode_workdir(workdir)
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.jsonl") if p.is_file())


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
