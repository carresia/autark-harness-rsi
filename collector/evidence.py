"""可核对的证据目录（FR-D4/D5、CON-4）：归档行为、用户信号、产物快照、事发规则 → 带定位的证据。

- 每条证据固定含 id / kind / source / locator / text。正文读自原始归档或快照，不用截断过的提示词文本。
- 编号由 (kind, source, locator) 稳定算出，不用随机数或遍历序号；同一份材料重算编号不变。
- 产物只在快照内解析：越出快照、行号越界、跨项目分不清是哪一份的，一律不产证据。
"""
import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

ARCHIVE = "归档会话"
SNAPSHOT = "产物快照"
GENERATION_TOOLS = ("Write", "Edit", "MultiEdit", "Bash")
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
CONTEXT_LINES = 2                 # 锚点上下各带几行
MAX_FEEDBACK_ITEMS = 3            # 纠偏之后每类反馈（验收/夸赞）最多收几条

# 路径字面量：可选的 / 、./ 或 ../ 开头，若干目录段，文件名 + 常见文本扩展名
_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?:/|\.{1,2}/)?(?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*"
    r"\.(?:md|json|ya?ml|py|txt|sh|js|ts|html|csv|sql|toml|xml)(?![A-Za-z0-9_])")
_ARGUMENTS_RE = re.compile(r"ARGUMENTS:\s*(.*)$", re.S)
_RULE_LOCATOR_RE = re.compile(r"^(?P<sid>[^#]+)#L(?P<line>\d+)$")   # 规则文档定位里的 会话编号 与 行号


# ---------------------------------------------------------------------------
# 1. 质疑之前的行为（结构化）
# ---------------------------------------------------------------------------

def _blocks(content):
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                yield b


def _result_text(block: dict) -> str:
    raw = block.get("content", "")
    if isinstance(raw, list):
        raw = "\n".join(x.get("text", "") for x in raw if isinstance(x, dict))
    return str(raw)


def _round_has_tool_use(lines_by_no: Dict[int, dict], lo: int, hi: int) -> bool:
    for ln in range(lo, hi):
        o = lines_by_no.get(ln)
        if not (isinstance(o, dict) and o.get("type") == "assistant"):
            continue
        for b in _blocks(o.get("message", {}).get("content")):
            if b.get("type") == "tool_use":
                return True
    return False


def collect_behavior_events(session_path: Path, typed_lines: List[int], corr_line: Optional[int]) -> List[dict]:
    """质疑之前助手做了什么：结构化事件，带归档行号，正文不截断。

    回看范围：从紧邻的上一回合起往前，直到看到有工具调用的回合或到达会话开头。
    每个事件含 kind（text / tool_use / tool_result）、round（所在回合的首行，即上一条用户发言行号）、
    line_no、ts；tool_use 另带 tool / tool_use_id / input，tool_result 另带 tool_use_id / is_error / text。
    corr_line 是会话第一条发言时返回空表。
    """
    earlier = sorted(t for t in typed_lines if corr_line is None or t < corr_line)
    if not earlier:
        return []
    lines_by_no: Dict[int, dict] = {}
    with session_path.open(encoding="utf-8", errors="replace") as fh:
        for i, raw in enumerate(fh, 1):
            if corr_line is not None and i > corr_line:
                break
            try:
                lines_by_no[i] = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                lines_by_no[i] = None

    bounds = earlier + [corr_line or len(lines_by_no) + 1]       # 回合 = (上一条用户发言行号, 下一条用户发言或 corr_line]
    start_idx = len(bounds) - 2
    while start_idx >= 0:
        if _round_has_tool_use(lines_by_no, bounds[start_idx], bounds[start_idx + 1]) or start_idx == 0:
            break
        start_idx -= 1

    sid = session_path.stem
    events: List[dict] = []
    for i in range(start_idx, len(bounds) - 1):
        lo, hi = bounds[i], bounds[i + 1]
        for ln in range(lo, hi):
            o = lines_by_no.get(ln)
            if not isinstance(o, dict):
                continue
            base = {"session_id": sid, "round": lo, "line_no": ln, "ts": o.get("timestamp")}
            if o.get("type") == "assistant":
                for b in _blocks(o.get("message", {}).get("content")):
                    if b.get("type") == "text" and b.get("text", "").strip():
                        events.append({**base, "kind": "text", "text": b["text"]})
                    elif b.get("type") == "tool_use":
                        events.append({**base, "kind": "tool_use", "tool": b.get("name"),
                                       "tool_use_id": b.get("id"), "input": b.get("input") or {}})
            elif o.get("type") == "user":
                for b in _blocks(o.get("message", {}).get("content")):
                    if b.get("type") == "tool_result":
                        events.append({**base, "kind": "tool_result", "tool_use_id": b.get("tool_use_id"),
                                       "is_error": bool(b.get("is_error")), "text": _result_text(b)})
    return events


def _paths(*texts: str) -> List[str]:
    out: List[str] = []
    for text in texts:
        for m in _PATH_TOKEN_RE.finditer(text or ""):
            if m.group(0) not in out:
                out.append(m.group(0))
    return out


# ---------------------------------------------------------------------------
# 2. 锚点解析：只在快照内、允许跨档、字面路径
# ---------------------------------------------------------------------------

def _pick(cands: List[tuple], project: Optional[str]) -> Optional[Path]:
    """cands = [(档名, 文件)]。事发项目恰有一份取它；全库恰有一份取它；其余分不清，返回 None。"""
    if not cands:
        return None
    if project:
        own = [f for name, f in cands if name == project]
        if own:
            return own[0] if len(own) == 1 else None
    return cands[0][1] if len(cands) == 1 else None


def _inside(artifacts_base: Path, f: Path) -> bool:
    """解析后的真实路径仍在快照根目录之内（快照里的软链指向外部时为 False）。"""
    try:
        return f.resolve().is_relative_to(Path(artifacts_base).resolve())
    except OSError:
        return False


def resolve_snapshot_anchor(artifacts_base: Path, rel: str,
                            project: Optional[str] = None, authorized_projects=None) -> Optional[Path]:
    """把一个路径字面量解析成快照内的文件；解析不出或分不清返回 None，绝不读快照外文件。

    三原则（评审 I-1/I-2/I-5）：
    - 只在快照内：含 /.pev/ 的绝对路径剥前缀落回快照；其余绝对路径、带 .. 的路径一律判缺失
    - 允许跨档：本档没有时按全库路径字面后缀匹配
    - 字面路径：通配元字符（*?[]）不做 glob 匹配
    同一短路径在多个项目档都命中时，只有知道事发项目才取事发项目那一份，否则不产证据。
    """
    if not rel or ".." in Path(rel).parts:
        return None
    if rel.startswith("/") or "\\\\" in rel[:3]:
        idx = rel.find("/.pev/")
        if idx == -1:
            return None
        rel = ".pev/" + rel[idx + len("/.pev/"):]
    rel = rel.lstrip("/")
    base = Path(artifacts_base)
    if not base.is_dir():
        return None
    projs = sorted(p for p in base.iterdir() if p.is_dir())
    if authorized_projects is not None:
        projs = [p for p in projs if p.name in authorized_projects and not p.is_symlink()]
    hit = _pick([(p.name, p / rel) for p in projs
                 if (p / rel).is_file() and _inside(p, p / rel)], project)
    if hit or any((p / rel).is_file() for p in projs):
        return hit
    needle = "/" + rel
    suffixed = []
    for p in projs:
        suffixed += [(p.name, f) for f in p.rglob("*")
                     if f.is_file() and str(f).endswith(needle) and _inside(p, f)]
    return _pick(suffixed, project)


def _display_path(artifacts_base: Path, f: Path) -> str:
    try:
        return f.relative_to(artifacts_base).as_posix()
    except ValueError:
        return str(f)


def read_snapshot_lines(artifacts_base: Path, rel: str, line,
                        project: Optional[str] = None, authorized_projects=None) -> Optional[dict]:
    """读快照里某个锚点行的上下文。文件解析不出或行号越界返回 None。

    返回 {"path": 快照内相对路径（含档名）, "file": Path, "line": 行号, "text": 带行号上下文, "total_lines"}。
    """
    try:
        line = int(line)
    except (TypeError, ValueError):
        return None
    if isinstance(line, bool):
        return None
    f = resolve_snapshot_anchor(artifacts_base, rel, project, authorized_projects)
    if f is None:
        return None
    try:
        rows = f.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not (1 <= line <= len(rows)):
        return None
    lo, hi = max(1, line - CONTEXT_LINES), min(len(rows), line + CONTEXT_LINES)
    text = "\n".join(f"{'→ ' if i == line else '  '}{i:>4}| {rows[i - 1]}" for i in range(lo, hi + 1))
    return {"path": _display_path(artifacts_base, f), "file": f, "line": line,
            "text": text, "total_lines": len(rows)}


def _doc_file(artifacts_base: Path, rel: str, project: Optional[str]) -> Optional[Path]:
    """选材记录里的相对路径 → 快照文件：本档路径优先，其次带档名的全库路径。

    只接受快照内的相对路径：绝对路径、带 .. 的路径、解析后落在快照外的（软链）一律不给。
    """
    if not rel or ".." in Path(rel).parts or Path(rel).is_absolute() or not project:
        return None
    cands = [Path(artifacts_base) / project / rel, Path(artifacts_base) / rel]
    for c in cands:
        if c.is_file() and _inside(artifacts_base, c):
            return c
    return None


def is_behavior_candidate(item: dict) -> bool:
    """“错误行为候选”：没有产物文档可定位时，把质疑之前的生成动作列为错误产出（error_output）。

    它与同一行的生成动作（generation_action）正文相同、编号不同，互为孪生。别的种类（例如同一行的
    助手文本）与它没有任何关系。
    """
    return item.get("kind") == "error_output" and item.get("source") == ARCHIVE


def _generation_actions(events: List[dict], sid: str) -> List[tuple]:
    """质疑之前的生成动作及其定位，[(事件, 定位), …]。

    一行归档里并行发了多个写文件/命令调用时，第二个起在定位后加 a1、a2…——否则它们定位相同、
    编号相同，会互相顶掉。
    """
    seen: Dict[object, int] = {}
    out: List[tuple] = []
    for ev in events or []:
        if ev.get("kind") != "tool_use" or ev.get("tool") not in GENERATION_TOOLS:
            continue
        n = seen.get(ev.get("line_no"), 0)
        seen[ev.get("line_no")] = n + 1
        out.append((ev, f"{sid}#L{ev.get('line_no')}" + (f"a{n}" if n else "")))
    return out


# ---------------------------------------------------------------------------
# 3. 证据目录
# ---------------------------------------------------------------------------

def _evidence_id(kind: str, source: str, locator: str) -> str:
    return "E-" + hashlib.md5(f"{kind}\0{source}\0{locator}".encode("utf-8")).hexdigest()[:12]


def _item(kind: str, source: str, locator: str, text: str, **extra) -> dict:
    item = {"id": _evidence_id(kind, source, locator), "kind": kind, "source": source,
            "locator": locator, "text": text}
    item.update(extra)
    return item


def _dedupe(items: List[dict]) -> List[dict]:
    seen, out = set(), []
    for item in items:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
    return out


def _ask_item(ask: dict) -> dict:
    p = ask.get("payload") or {}
    line = p.get("line_no")
    lines = []
    for q in p.get("questions") or []:
        question = q.get("question", "")
        lines.append(f"问：{question}")
        for n, opt in enumerate(q.get("options") or [], 1):
            lines.append(f"  选项 {n}：{opt}")
        answer = (p.get("answers") or {}).get(question, "（未答）")
        free = (p.get("free_input") or {}).get(question)
        lines.append(f"  答：{answer}" + ("【自由输入，未选任何选项】" if free else ""))
    return _item("user_verdict", ARCHIVE, f"{ask.get('session_id')}#L{line}", "\n".join(lines),
                 signal="ask_answer", session_id=ask.get("session_id"), line_no=line, ts=ask.get("ts"),
                 questions=p.get("questions") or [], answers=p.get("answers") or {},
                 free_input=p.get("free_input") or {}, raw_result=p.get("raw_result") or "")


def _action_fields(ev: dict, result: Optional[dict], sid: str) -> dict:
    """生成动作的公共字段：工具证明写了什么、哪里只是声称，分开存。"""
    tool, inp = ev.get("tool"), ev.get("input") or {}
    ok = result is not None and not result.get("is_error")
    file_path = inp.get("file_path") if tool in WRITE_TOOLS else None
    proven = [file_path] if ok and file_path else []       # 工具报错的写入没有发生，不算证明
    claimed = _paths(str(inp.get("command", ""))) if tool == "Bash" else []
    if result is not None:
        claimed += _paths(result.get("text") or "")
    return {"tool": tool, "tool_use_id": ev.get("tool_use_id"), "session_id": sid,
            "line_no": ev.get("line_no"), "ts": ev.get("ts"),
            "proven_paths": proven,
            "claimed_paths": [p for p in dict.fromkeys(claimed) if p not in proven]}


def _action_text(ev: dict, result: Optional[dict]) -> str:
    inp = ev.get("input") or {}
    target = inp.get("file_path") if ev.get("tool") in WRITE_TOOLS else inp.get("command", "")
    if result is None:
        return f"{ev.get('tool')} {target}\n→ 结果：归档里没有这条调用的结果"
    failed = "，工具报错" if result.get("is_error") else ""
    return f"{ev.get('tool')} {target}\n→ 结果（第 {result.get('line_no')} 行{failed}）：{result.get('text', '')}"


def _error_output_items(packet: dict, base: Optional[Path], project: Optional[str]) -> List[dict]:
    """错误产出或行为。文档证据优先（锚点、用户引文命中、选中文档）；一份文档都没有时，
    质疑之前的生成动作本身就是被质疑的行为，作为错误行为候选。"""
    items: List[dict] = []
    located_lines = set()               # 已定位到行的 (快照路径, 行号)：同一份文档的每一行都单独算
    located_files = set()               # 有定位行的快照路径：这些文档不再整份给出
    sid = packet.get("session_id")

    def add_line(rel, line, note, basis) -> None:
        got = read_snapshot_lines(base, rel, line, project=project, authorized_projects=packet.get("authorized_projects")) if base is not None else None
        if got is None or (got["path"], got["line"]) in located_lines:
            return
        located_lines.add((got["path"], got["line"]))
        located_files.add(got["path"])
        items.append(_item("error_output", SNAPSHOT, f"{got['path']}:{got['line']}", got["text"],
                           path=got["path"], line=got["line"], note=note, basis=basis,
                           anchor_file=rel, total_lines=got["total_lines"]))

    for a in packet.get("anchors") or []:
        add_line(a.get("file"), a.get("line"), a.get("note") or "", "模型给出的锚点，已在快照核对")
    for hit in (packet.get("evidence") or {}).get("quote_hits") or []:
        add_line(hit.get("path"), hit.get("line"), hit.get("quote") or "", "用户原话引文逐字命中")
    for doc in packet.get("file_contents") or []:
        f = _doc_file(base, doc.get("path"), project) if base is not None else None
        if f is None or _display_path(base, f) in located_files:
            continue
        try:
            rows = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        shown = _display_path(base, f)
        located_files.add(shown)
        items.append(_item("error_output", SNAPSHOT, shown,
                           "\n".join(f"{i}|{row}" for i, row in enumerate(rows, 1)),
                           path=shown, line=None, note="", basis="选中文档，尚未定位到行",
                           total_lines=len(rows)))
    if items:
        return items
    results = {e.get("tool_use_id"): e for e in packet.get("behavior_events") or []
               if e.get("kind") == "tool_result"}
    for ev, locator in _generation_actions(packet.get("behavior_events"), sid):
        result = results.get(ev.get("tool_use_id"))
        items.append(_item("error_output", ARCHIVE, locator,
                           _action_text(ev, result), basis="质疑之前的生成动作（没有产物文档可定位）",
                           **_action_fields(ev, result, sid),
                           result=_result_field(result)))
    return items


def _result_field(result: Optional[dict]) -> Optional[dict]:
    if result is None:
        return None
    return {"line_no": result.get("line_no"), "text": result.get("text", ""),
            "is_error": bool(result.get("is_error"))}


def _behavior_items(packet: dict, mine: List[dict]) -> List[dict]:
    """skill 执行步骤（skill 调用 + 助手自述）与生成动作（写文件/命令及其结果）。"""
    sid = packet.get("session_id")
    corr_line = packet.get("line_no") or 0
    items: List[dict] = []
    for e in mine:
        if e.get("kind") != "skill.invoke" or (e["payload"].get("line_no") or 0) >= corr_line:
            continue
        text = f"调用 skill：{e['payload'].get('skill')}"
        m = _ARGUMENTS_RE.search(e["payload"].get("text") or "")
        if m and m.group(1).strip():
            text += f"\n参数：{m.group(1).strip()}"
        items.append(_item("skill_step", ARCHIVE, f"{sid}#L{e['payload'].get('line_no')}", text,
                           signal="skill.invoke", session_id=sid, line_no=e["payload"].get("line_no"),
                           ts=e.get("ts"), skill=e["payload"].get("skill")))
    results = {e.get("tool_use_id"): e for e in packet.get("behavior_events") or []
               if e.get("kind") == "tool_result"}
    # 同一行里第二段起的助手文本在定位后加 t1、t2…，与第一段、与同一行的工具调用互不顶替
    actions = {id(ev): locator for ev, locator in
               _generation_actions(packet.get("behavior_events") or [], sid)}
    text_seen: Dict[object, int] = {}
    for ev in packet.get("behavior_events") or []:
        if ev.get("kind") == "text":
            n = text_seen.get(ev.get("line_no"), 0)
            text_seen[ev.get("line_no")] = n + 1
            locator = f"{sid}#L{ev.get('line_no')}" + (f"t{n}" if n else "")
            items.append(_item("skill_step", ARCHIVE, locator, ev.get("text", ""),
                               signal="assistant_text", session_id=sid, line_no=ev.get("line_no"),
                               ts=ev.get("ts"), claimed_paths=_paths(ev.get("text", ""))))
        elif id(ev) in actions:
            result = results.get(ev.get("tool_use_id"))
            items.append(_item("generation_action", ARCHIVE, actions[id(ev)],
                               _action_text(ev, result), input=ev.get("input") or {},
                               **_action_fields(ev, result, sid), result=_result_field(result)))
    return items


def _feedback_items(mine: List[dict], corr_line: int) -> List[dict]:
    """纠偏之后、下一条纠偏之前的验收与夸赞（对本次修正的回应）；再往后的与本案无关。"""
    next_corr = min((e["payload"].get("line_no", 0) for e in mine
                     if e.get("kind") == "user.correction" and e["payload"].get("line_no", 0) > corr_line),
                    default=None)
    out, counts = [], {}
    for e in mine:
        kind = {"user.acceptance": "acceptance",
                "user.positive_feedback": "positive_feedback"}.get(e.get("kind"))
        line = (e.get("payload") or {}).get("line_no", 0)
        if not kind or not (corr_line < line and (next_corr is None or line < next_corr)):
            continue
        if counts.get(kind, 0) >= MAX_FEEDBACK_ITEMS:
            continue
        counts[kind] = counts.get(kind, 0) + 1
        out.append(_item(kind, ARCHIVE, f"{e.get('session_id')}#L{line}", e["payload"].get("text", ""),
                         session_id=e.get("session_id"), line_no=line, ts=e.get("ts")))
    return out


def _rule_items(rules: List[dict], events: List[dict]) -> List[dict]:
    """规则文档的证据条目。来自会话注入的规则，按定位里的（会话编号, 行号）在全部事件里找它自己的
    skill 调用——多会话并案时规则可能来自另一个会话，不能只按行号在当前会话里找。"""
    invokes = {(e.get("session_id"), (e.get("payload") or {}).get("line_no")): e
               for e in events or [] if e.get("kind") == "skill.invoke"}
    items = []
    for doc in rules or []:
        m = _RULE_LOCATOR_RE.match(doc.get("locator") or "")
        inv = invokes.get((m.group("sid"), int(m.group("line")))) if m else None
        items.append(_item("skill_rule", doc.get("source") or "", doc.get("locator") or "",
                           doc.get("text") or "", path=doc.get("path"),
                           historical=bool(doc.get("historical")), note=doc.get("note"),
                           session_id=inv.get("session_id") if inv else None,
                           line_no=inv["payload"].get("line_no") if inv else None,
                           ts=inv.get("ts") if inv else None))
    return items


def build_packet_evidence(packet: dict, events: List[dict], rules: List[dict],
                          artifacts_root: Path) -> List[dict]:
    """一条纠偏的证据目录（并案前用）。events 是归档事件，按本条纠偏所在会话筛过再用。

    packet 由 collect_packets 产出；可选的 packet["anchors"]（file/line/note，缺陷分析给出的锚点）
    解析不出或在快照里越界的直接丢弃，不由模型补写证据。
    """
    sid = packet.get("session_id")
    mine = [e for e in events or [] if e.get("session_id") == sid]
    corr_line = packet.get("line_no")
    base = Path(artifacts_root) if artifacts_root is not None else None
    # 纠偏之前的选项问答是用户更早的拍板：排在纠偏前面进入目录，调查才能判断它有没有被后来的裁决取代
    items = [_ask_item(ask) for ask in packet.get("earlier_asks") or []]
    items.append(_item("user_verdict", ARCHIVE, f"{sid}#L{corr_line}", packet.get("text") or "",
                       signal="correction", session_id=sid, line_no=corr_line, ts=packet.get("ts"),
                       severity=packet.get("severity")))
    items += [_ask_item(ask) for ask in packet.get("asks") or []]
    items += _error_output_items(packet, base, packet.get("project"))
    items += _behavior_items(packet, mine)
    if packet.get("response_events"):
        # 纠偏后的答复与操作是核查修改结果的依据，不得当作事前已有的授权。
        response = dict(packet, behavior_events=packet["response_events"])
        items.extend(dict(e, after_entry=True) for e in _behavior_items(response, []))
    if "authorized_projects" in packet and packet["authorized_projects"] is not None:
        for ev in mine:
            source = ev["payload"]
            if ev["kind"] == "user.ask_answer" and source["line_no"] > corr_line:
                items.append(_ask_item(ev))
            if ev["kind"] == "user.typed" and source["line_no"] != corr_line:
                line = source["line_no"]
                items.append(_item("user_statement", ARCHIVE, f"{sid}#L{line}", source["text"],
                                   session_id=sid, line_no=line, ts=ev.get("ts")))
    items += _feedback_items(mine, corr_line)
    items += _rule_items(rules, events)
    items.extend(packet.get("collector_evidence", []))
    return _dedupe(items)


def other_session_statements(events, session_id):
    """同一授权目录的其他会话只提供用户原话，由审核者判断与本案的关系。"""
    for event in events:
        sid = event["session_id"]
        if sid == session_id:
            continue
        if event["kind"] == "user.ask_answer":
            yield _ask_item(event)
        elif event["kind"] == "user.typed":
            line = event["payload"]["line_no"]
            yield _item("user_statement", ARCHIVE, f"{sid}#L{line}", event["payload"]["text"],
                        session_id=sid, line_no=line, ts=event.get("ts"))


def build_evidence_catalog(group: dict, packets: List[dict], events: List[dict], rules: List[dict],
                           artifacts_root: Path) -> List[dict]:
    """一个问题的证据目录：按组内纠偏顺序合并各包证据并去重（种子在前）。单包里的编号在这里不变。"""
    by_hash = {p.get("hash"): p for p in packets or []}
    items: List[dict] = []
    for h in group.get("proposal_hashes") or []:
        pkt = by_hash.get(h)
        if pkt is not None:
            items += build_packet_evidence(pkt, events, rules, artifacts_root)
    return _dedupe(items)
