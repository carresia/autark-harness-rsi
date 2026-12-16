"""版本指纹三级回退：release 标记 > skill 仓库 git commit > 文件 md5（FR-D2，CON-5）。"""
import hashlib
import re
import subprocess
from pathlib import Path
from typing import List, Optional

_RELEASE_RE = re.compile(r"pev-skill-release:\s*([\w.-]+)")


def _tier2_git(install: Path, before_ts: Optional[str]) -> Optional[str]:
    repo = install.resolve()
    cmd = ["git", "-C", str(repo), "log", "-1", "--format=%H"]
    if before_ts:
        cmd[-1:-1] = ["--before", before_ts]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    value = r.stdout.strip()
    return value or None


def _tier3_md5(install: Path) -> str:
    parts = []
    from collector.rules import current_rules
    for doc in current_rules(install):
        f = Path(doc["path"])
        digest = hashlib.md5(doc["text"].encode()).hexdigest()
        parts.append(f"{f.relative_to(install)}\0{digest}")
    return hashlib.md5("\n".join(parts).encode("utf-8")).hexdigest()


def resolve_fingerprint(install: Path, invoke_texts: List[str],
                        before_ts: Optional[str]) -> dict:
    for text in invoke_texts:
        m = _RELEASE_RE.search(text or "")
        if m:
            return {"tier": 1, "value": m.group(1), "note": "部署快照标记"}
    commit = _tier2_git(install, before_ts)
    if commit:
        return {"tier": 2, "value": commit, "note": "skill 仓库 git commit"}
    return {"tier": 3, "value": _tier3_md5(install), "note": "当前文件态 md5，非事发时刻"}
