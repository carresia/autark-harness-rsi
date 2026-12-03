"""自动发现：纠偏/愤怒捞取 → 上下文包 → LLM 判断（FR-D3/D5，拍板点 2 修订版）。"""
import hashlib
import json
from pathlib import Path
from typing import List

from collector.extract import correction_tier  # noqa: F401  单一词表来源，re-export

PROMPT_TEMPLATE = """你是"个人 skill 进化平台"的事故分析员。下面材料来自一次真实对话的归档：用户对 AI 助手（正在执行某个 skill）说了一句话（可能是纠偏/质疑/愤怒），随后助手做了回应。

【判定规则】
- acknowledged（bool）：助手回应中承认用户指出的错误，或按用户的要求改正了做法。只是敷衍道歉但没认错不算。
- is_defect（bool）：问题源于 skill 的产出或行为（写错文档、过度扩写、放错位置、忽略要求等），而不是用户在提出一个全新需求。
- severity："severe"（用户用了骂人/强烈不满词）或 "normal"。
- summary（一句话，中文）：这是什么问题。
- anchors：错误产出所在的文件与行号——**行号从【产物文件内容】的行号前缀里数**，内容里没有的不要编。
- verdict_quotes：用户原话中最能代表最终裁决的句子（1~3 条，必须逐字摘自用户原话，不许改写）。

【材料】
用户原话（愤怒级别：{severity}）：
{text}

模型回应（截选）：
{replies}

涉事文件（对话中被读取/搜索的路径）：
{files}

{file_contents}

选项问答（如有）：
{asks}

【输出】只输出一个 JSON 对象，不要任何其他文字：
{{"acknowledged": bool, "is_defect": bool, "severity": "normal"|"severe", "summary": "…", "anchors": [{{"file": "…", "line": 0, "note": "…"}}], "verdict_quotes": ["…"]}}"""


def render_prompt(packet: dict) -> str:
    replies = "\n---\n".join(packet.get("replies") or []) or "（无回应记录）"
    files = "\n".join(packet.get("files") or []) or "（无）"
    fc = packet.get("file_contents") or []
    if fc:
        body = "\n\n".join(f"### {x['path']}\n{x['content']}" for x in fc)
        files_section = f"【产物文件内容（带行号 `N|`，截选；anchors 的行号以此为准）】\n{body}"
    else:
        files_section = "【产物文件内容】\n（快照中未找到相关产物文件）"
    asks = "\n".join(
        json.dumps(a.get("payload", {}), ensure_ascii=False) for a in packet.get("asks") or []
    ) or "（无）"
    return PROMPT_TEMPLATE.format(severity=packet.get("severity", "normal"),
                                  text=packet.get("text", ""), replies=replies,
                                  files=files, file_contents=files_section, asks=asks)


def collect_packets(events: List[dict], session_path: Path,
                    artifacts_root: Path = None, project: str = None) -> List[dict]:
    typed_lines = sorted(e["payload"].get("line_no", 0) for e in events
                         if e["kind"] == "user.typed")
    corrections = [e for e in events if e["kind"] == "user.correction"]
    raw_windows = {}      # line_no -> (replies, files)
    for corr in corrections:
        ln = corr["payload"]["line_no"]
        nxt = next((t for t in typed_lines if t > ln), None)
        raw_windows[ln] = _scan_window(session_path, ln, nxt)

    file_contents = (_phase_outputs(session_path, artifacts_root,
                                    project or session_path.parent.name)
                     if artifacts_root is not None else [])

    packets = []
    for corr in corrections:
        p = corr["payload"]
        replies, files = raw_windows[p["line_no"]]
        ln, nxt = p["line_no"], next((t for t in typed_lines if t > p["line_no"]), None)
        asks = [e for e in events if e["kind"] == "user.ask_answer"
                and ln < (e["payload"].get("line_no") or 0) and (nxt is None or e["payload"]["line_no"] < nxt)]
        h = hashlib.md5(f"{corr['session_id']}\0{ln}\0{p['text']}".encode("utf-8")).hexdigest()
        packets.append({"hash": h, "session_id": corr["session_id"], "line_no": ln,
                        "ts": corr.get("ts"), "severity": p["severity"], "text": p["text"],
                        "replies": replies, "files": files, "asks": asks,
                        "file_contents": file_contents})
    return packets


def _phase_outputs(session_path: Path, artifacts_root: Path, project: str, *,
                   max_files: int = 12, max_lines: int = 200) -> List[dict]:
    """种子会话触碰过的 .pev 阶段 → 快照里该阶段 output/ 的文档（带行号截选）。

    - 阶段按**提及频次**排序（提得最多的阶段最相关，防字典序把名额让给无关阶段）
    - 本档快照无该阶段 → 回落其他档（跨项目质询/审计会话引用客户产物是常态）
    - 错误产出常是脚本渲染出来的（会话从没 Read 过），只有把 output 文档内容给到，
      LLM 才指得出真实行号。
    """
    from collections import Counter
    from collector.stitch import pev_key
    cnt = Counter()
    for line in session_path.open():
        k = pev_key(line)
        if k:
            cnt[k] += 1
    if not cnt:
        return []
    base = Path(artifacts_root)
    roots = [base / project]
    if base.is_dir():
        roots += [d for d in sorted(base.iterdir()) if d.is_dir() and d.name != project]
    picked: List[Path] = []
    for key, _ in cnt.most_common():
        for root in roots:
            phase_dir = root / key
            if not phase_dir.is_dir():
                continue
            for f in sorted(phase_dir.rglob("output/**/*.md")):
                if f not in picked:
                    picked.append(f)
            break                                   # 本档命中该阶段即不回落他档
    out = []
    for f in picked[:max_files]:
        try:
            rows = f.read_text(encoding="utf-8", errors="replace").splitlines()[:max_lines]
        except OSError:
            continue
        content = "\n".join(f"{i}|{row}" for i, row in enumerate(rows, 1))
        out.append({"path": _rel_from_artifacts(f, base), "content": content})
    return out


def _rel_from_artifacts(f: Path, base: Path) -> str:
    """文件相对其所属档位根的路径（含档位内结构，如 .pev/r1/module/output/M1/m.md）。"""
    for parent in f.parents:
        if parent.parent == base:
            return str(f.relative_to(parent))
    return f.name


def _scan_window(session_path: Path, start_line: int, end_line) -> tuple:
    replies, files = [], []
    with session_path.open() as fh:
        for line_no, line in enumerate(fh, 1):
            if line_no <= start_line:
                continue
            if end_line is not None and line_no >= end_line:
                break
            try:
                o = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(o, dict) or o.get("type") != "assistant":
                continue
            content = o.get("message", {}).get("content")
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text", "").strip():
                    if len(replies) < 3:
                        replies.append(b["text"][:4000])
                elif b.get("type") == "tool_use" and b.get("name") in ("Read", "Grep"):
                    inp = b.get("input", {}) or {}
                    target = inp.get("file_path") or inp.get("pattern")
                    if target and target not in files:
                        files.append(target)
    return replies, files


def judge_packets(packets: List[dict], client, cache, usage=None,
                  token_limit: int = 5_000_000) -> List[dict]:
    """逐包判断；usage 提供时遵守每日 token 限额（缓存命中不消耗）。"""
    from collector.llm import analyze_packet
    proposals = []
    for pkt in packets:
        cached = cache.get(pkt["hash"]) is not None
        if not cached and usage is not None and usage.tokens_today() >= token_limit:
            proposals.append({"hash": pkt["hash"], "session_id": pkt["session_id"],
                              "severity": pkt["severity"],
                              "response": {"error": f"超出当日 token 限额（已用 {usage.tokens_today()}/{token_limit}），"
                                                     "明日再析或调大 config.yaml 的 daily_token_limit"},
                              "established": False})
            continue
        response = analyze_packet(pkt, client, cache)
        established = (isinstance(response, dict)
                       and response.get("acknowledged") is True
                       and response.get("is_defect") is True)
        proposals.append({"hash": pkt["hash"], "session_id": pkt["session_id"],
                          "severity": pkt["severity"], "response": response,
                          "established": established})
    return proposals
