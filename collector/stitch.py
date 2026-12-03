"""跨会话拼接：信号①（human 行显式引用 session ID）+ 信号③（.pev 轮次/阶段键共享），种子 BFS 闭包（FR-D6）。

任一信号命中即连边（2026-12-03 用户拍板：不分配对）；discovery 里照实记录每条边命中的信号。
"""
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from collector.scope import session_first_ts

SID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PEV_PATH_RE = re.compile(r"\.pev/[^\s\"'<>）)，。；;,)！？?]+")
# 真实键段：ASCII 路径字符（字母数字._-）。模板/通配/反引号/中文口语全是伪键
SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def pev_key(path_text: str) -> Optional[str]:
    m = PEV_PATH_RE.search(path_text)
    if not m:
        return None
    parts = m.group(0).split("/")
    rest = parts[1:]
    # 带扩展名的段是文件（state.json 等）不算阶段；段不像真路径（&lt/*//`/中文）整个键作废
    if not rest or not all(SEG_RE.match(s) for s in rest):
        return None
    if len(rest) >= 2 and "." not in rest[1]:
        return f".pev/{rest[0]}/{rest[1]}"
    return f".pev/{rest[0]}"


def _human_lines(path: Path):
    with path.open() as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(o, dict) or o.get("type") != "user":
                continue
            if bool(o.get("isMeta")) or (o.get("origin") or {}).get("kind") != "human":
                continue
            content = o.get("message", {}).get("content")
            text = content if isinstance(content, str) else json.dumps(
                [b.get("text", "") for b in content if isinstance(b, dict)]
                if isinstance(content, list) else content, ensure_ascii=False)
            yield text


def build_graph(archive_root: Path) -> dict:
    sessions: Dict[str, dict] = {}
    for proj_dir in sorted(p for p in archive_root.iterdir() if p.is_dir()):
        for f in sorted(proj_dir.glob("*.jsonl")):
            sid = f.stem
            keys = {k for k in (pev_key(line) for line in f.open()) if k}
            refs = set()
            for text in _human_lines(f):
                refs.update(SID_RE.findall(text))
            ts = session_first_ts(f)
            sessions[sid] = {"project": proj_dir.name, "first_ts": ts.isoformat() if ts else None,
                             "pev_keys": sorted(keys), "refs": sorted(refs)}

    edges: List[dict] = []
    sids = sorted(sessions)
    for i, a in enumerate(sids):
        for b in sids[i + 1:]:
            # 信号①：a 或 b 的 human 行显式引用对方
            if b in sessions[a]["refs"] or a in sessions[b]["refs"]:
                edges.append({"a": a, "b": b, "signal": 1, "keys": []})
                continue
            # 信号③：.pev 轮次/阶段键交集
            shared = set(sessions[a]["pev_keys"]) & set(sessions[b]["pev_keys"])
            if shared:
                edges.append({"a": a, "b": b, "signal": 3, "keys": sorted(shared)})
    return {"sessions": sessions, "edges": edges}


def cluster(seed_sids: List[str], graph: dict) -> dict:
    sessions = graph["sessions"]
    todo = [s for s in seed_sids if s in sessions]
    seen, used_edges = set(todo), []
    while todo:
        cur = todo.pop()
        for e in graph["edges"]:
            if e["a"] != cur and e["b"] != cur:
                continue
            if e not in used_edges:
                used_edges.append(e)
            other = e["b"] if e["a"] == cur else e["a"]
            if other not in seen:
                seen.add(other)
                todo.append(other)
    return {"sessions": sorted(seen), "edges": used_edges}
