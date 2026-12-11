"""产物快照提取：.data/artifacts/<project>/ 下 iterations JSON → decision.recorded 事件（FR-D4）。"""
import json
from pathlib import Path
from typing import List


def iter_decisions(project_root: Path, *, direct=False) -> List[dict]:
    events: List[dict] = []
    files = (project_root.glob("iterations/*.json") if direct
             else project_root.rglob("iterations/*.json"))
    for f in sorted(files):
        if direct and not f.resolve().is_relative_to(project_root.resolve()):
            continue
        try:
            data = json.loads(f.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        decisions = data.get("decisions")
        if not isinstance(decisions, list):
            continue
        rel = f.relative_to(project_root)
        for index, d in enumerate(decisions):
            if not isinstance(d, dict) or "id" not in d:
                continue
            events.append({
                "kind": "decision.recorded", "session_id": project_root.name,
                "ts": None,
                **({"index": index, "record": d} if direct else {}), "dedupe_key": f"{rel}#{d.get('id')}",
                "payload": {"id": d.get("id"), "decision": d.get("decision", ""),
                            "context": d.get("context", ""), "source_file": str(rel)},
            })
    return events
