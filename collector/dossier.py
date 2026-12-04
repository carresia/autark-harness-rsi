"""五件套案卷组装：proposal + 归档证据 → intent/behavior/discovery/verdict/scenario（FR-D5，CON-4）。"""
from datetime import datetime
from pathlib import Path
from typing import List, Optional

_SEV_ORDER = {"severe": 0, "high": 1, "normal": 2}


def _parse_ts(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _seed_events(events: List[dict], seed: str) -> List[dict]:
    """裁决/意图取种子（事发）会话的用户信号——纠偏与拍板发生在那里。"""
    return [e for e in events if e.get("session_id") == seed]


def _project_decisions(events: List[dict], project: str) -> List[dict]:
    return [e for e in events if e["kind"] == "decision.recorded"
            and e.get("session_id") == project]


def _validated_quotes(proposal: dict, seed_events: List[dict]) -> tuple:
    """引文防幻觉：必须逐字出现在种子会话 user 信号原文中。返回 (保留, 丢弃数)。"""
    corpus = []
    for e in seed_events:
        if e["kind"] in ("user.typed", "user.correction", "user.acceptance"):
            corpus.append(e["payload"].get("text", ""))
        elif e["kind"] == "user.ask_answer":
            corpus.extend(str(v) for v in e["payload"].get("answers", {}).values())
    quotes = (proposal.get("response") or {}).get("verdict_quotes") or []
    kept = [q for q in quotes if any(q in c for c in corpus if c)]
    return kept, len(quotes) - len(kept)


def build_case(proposal: dict, case_id: str, project: str, events: List[dict],
               cluster: dict, graph: dict, artifacts_project_root: Path,
               fingerprint: dict, out_root: Path) -> Path:
    case_dir = out_root / project / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    seed = proposal["session_id"]
    sev = _seed_events(events, seed)
    quotes, dropped = _validated_quotes(proposal, sev)

    _write_intent(case_dir, sev, seed)
    _write_behavior(case_dir, proposal, _project_decisions(events, project),
                    quotes, fingerprint, artifacts_project_root)
    _write_discovery(case_dir, proposal, sev, cluster, graph, seed)
    _write_verdict(case_dir, sev, quotes, dropped)
    _write_scenario(case_dir, quotes)
    _maybe_notify_severe(proposal, case_id, out_root)
    return case_dir


def _sorted_sessions(cluster: dict, graph: dict):
    sids = cluster.get("sessions", [])
    def key(sid):
        meta = graph["sessions"].get(sid, {})
        return (meta.get("first_ts") or "9999", sid)
    return sorted(sids, key=key)


def _write_intent(case_dir, cev, seed) -> None:
    lines = ["# 意图（用户当时想干什么）", ""]
    typed = [e for e in cev if e["kind"] == "user.typed" and e["session_id"] == seed and e.get("ts")]
    first = min(typed, key=lambda e: e["payload"].get("line_no", 0), default=None)  # 评审 I-3：按行号
    if first:
        lines += [f"种子会话首条指令（{first.get('ts')}，{first['payload'].get('line_no')} 行）：",
                  "", "> " + first["payload"]["text"].replace("\n", "\n> "), ""]
    asks = sorted((e for e in cev if e["kind"] == "user.ask_answer"),
                  key=lambda e: e["payload"].get("line_no", 0))
    lines.append(f"## 选项问答（{len(asks)} 组）")
    for e in asks:
        p = e["payload"]
        lines.append(f"- 会话 {e['session_id']} {e.get('ts')}：")
        for q in p.get("questions", []):
            ans = p.get("answers", {}).get(q["question"], "（未答）")
            free = "【自由输入，拒绝全部选项】" if p.get("free_input", {}).get(q["question"]) else ""
            lines.append(f"  - 问：{q['question']}")
            lines.append(f"    选项：{' / '.join(q.get('options', []))}")
            lines.append(f"    答：{ans} {free}")
    acc = [e for e in cev if e["kind"] == "user.acceptance"]
    lines += ["", f"## 正向反馈（{len(acc)} 条，P2 黄金基线题原料）"]
    for e in acc:
        lines.append(f"- {e.get('ts')}：{e['payload'].get('text')}")
    (case_dir / "intent.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _resolve_anchor(artifacts_base: Path, rel: str) -> Optional[Path]:
    """锚点解析三原则（评审 I-1/I-2/I-5）：只在快照内、跨档搜索、字面路径。

    - 绝对路径：含 /.pev/ 的剥前缀落回快照；不含的一律判缺失，**绝不读快照外文件**
    - 通配元字符（*?[]）：按字面处理，不做 glob 匹配（防 ValueError/误配）
    - 解析顺序：各档原样相对路径 → 各档全库路径字面后缀匹配
    """
    if not rel:
        return None
    if rel.startswith("/") or "\\\\" in rel[:3]:
        idx = rel.find("/.pev/")
        if idx == -1:
            return None
        rel = ".pev/" + rel[idx + len("/.pev/"):]
    rel = rel.lstrip("/")
    projs = sorted(p for p in artifacts_base.iterdir() if p.is_dir()) \
        if artifacts_base.is_dir() else []
    for proj in projs:
        cand = proj / rel
        if cand.is_file():
            return cand
    needle = "/" + rel
    for proj in projs:
        for f in proj.rglob("*"):
            if f.is_file() and str(f).endswith(needle):
                return f
    return None


def _write_behavior(case_dir, proposal, decisions, quotes, fingerprint, artifacts_root) -> None:
    lines = ["# 行为（skill 交出了什么）", "",
             f"## 版本指纹", f"- tier {fingerprint['tier']}：`{fingerprint['value']}`（{fingerprint['note']}）", ""]
    anchors = (proposal.get("response") or {}).get("anchors") or []
    lines.append(f"## 错误产出锚点（{len(anchors)} 个）")
    for a in anchors:
        rel, ln = a.get("file", ""), a.get("line", 0)
        f = _resolve_anchor(artifacts_root, rel)
        shown = rel
        if f is not None:                       # 解析成功 → 标题显示快照相对路径
            try:
                shown = str(f.relative_to(artifacts_root))
            except ValueError:
                shown = str(f)
        lines += ["", f"### {shown}:{ln} —— {a.get('note', '')}"]
        if f is None or not f.is_file():
            lines.append("> 文件缺失（快照中无此文件）")
            continue
        rows = f.read_text(encoding="utf-8", errors="replace").splitlines()
        if not (1 <= ln <= len(rows)):
            lines.append(f"> 锚点越界（文件共 {len(rows)} 行）")
            continue
        lo, hi = max(1, ln - 2), min(len(rows), ln + 2)
        for i in range(lo, hi + 1):
            mark = "→ " if i == ln else "  "
            lines.append(f"{mark}{i:>4}| {rows[i - 1]}")
    lines += ["", "## skill 落档的 decision（与裁决对照）"]
    matched = 0
    for e in decisions:
        p = e["payload"]
        if any(q in p.get("decision", "") or q in p.get("context", "") for q in quotes):
            matched += 1
            lines += ["", f"- **{p['id']}**（{p['source_file']}）",
                      f"  decision：{p['decision']}", f"  context：{p['context']}"]
    if not matched:
        lines.append("（案内无引文命中的 decision）")
    lines += _evidence_section(proposal.get("evidence"))
    (case_dir / "behavior.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _evidence_section(evidence: Optional[dict]) -> List[str]:
    """证据来源与选取记录（2026-12-04 证据挑选修订）：
    这条纠偏的产出证据是怎么选出来的——确定性命中/选材调用挑的/关联不确定，
    选中了什么、没选什么、读取失败了什么，供人工核对取舍是否合理。"""
    lines = ["", "## 证据来源与选取记录"]
    if not evidence:
        lines.append("（无选材记录——未声明产物快照根目录）")
        return lines
    status = evidence.get("status", "未知")
    lines.append(f"- 定位结果：{status}")
    lines.append(f"- 候选目录：{'、'.join(evidence.get('candidates') or []) or '无'}")
    lines.append(f"- 选中文档：{'、'.join(evidence.get('selected') or []) or '无'}")
    for h in evidence.get("quote_hits") or []:
        lines.append(f"  - 引文命中 {h['path']}:{h['line']}：「{h['quote']}」")
    for path, reason in (evidence.get("direct_reason") or {}).items():
        lines.append(f"  - 确定性命中 {path}：{reason}")
    if evidence.get("select_reason"):
        lines.append(f"- 选材调用理由：{evidence['select_reason']}")
    if evidence.get("select_rejected"):
        lines.append(f"- 选材返回但候选目录里没有的路径（已丢弃）：{', '.join(evidence['select_rejected'])}")
    if evidence.get("unselected"):
        lines.append(f"- 候选但未选中：{', '.join(evidence['unselected'])}")
    if evidence.get("read_failed"):
        lines.append(f"- 读取失败：{', '.join(evidence['read_failed'])}")
    if status == "关联不确定":
        lines.append("- 本条纠偏的产出关联未能确定，上方若存在 anchors 需额外人工核对")
    return lines


def _write_discovery(case_dir, proposal, cev, cluster, graph, seed) -> None:
    resp = proposal.get("response") or {}
    lines = ["# 发现过程", "", f"**问题摘要（LLM）**：{resp.get('summary', '（无）')}", "",
             "## 会话时间线", "", "| 会话 | 项目 | 首行时间 | 入案信号 |", "|---|---|---|---|"]
    for sid in _sorted_sessions(cluster, graph):
        meta = graph["sessions"].get(sid, {})
        sigs = []
        for e in cluster.get("edges", []):
            if sid in (e["a"], e["b"]):
                other = e["b"] if e["a"] == sid else e["a"]
                keys = f"（{'、'.join(e.get('keys', []))}）" if e.get("keys") else ""
                sigs.append(f"{'①' if e['signal'] == 1 else '③'}↔{other[:8]}{keys}")
        role = "种子" if sid == seed else ""
        lines.append(f"| {sid[:8]}{role} | {meta.get('project', '?')} | "
                     f"{meta.get('first_ts') or '?'} | {'；'.join(sigs) or '—'} |")
    corr_ts = [ _parse_ts(e.get("ts")) for e in cev
                if e["kind"] == "user.correction" and e["session_id"] == seed ]
    last_corr = max([t for t in corr_ts if t], default=None)
    if last_corr:
        lines += ["", "## 滞后"]
        for sid in _sorted_sessions(cluster, graph):
            if sid == seed:
                continue
            ft = _parse_ts(graph["sessions"].get(sid, {}).get("first_ts"))
            if ft and ft > last_corr:            # 评审 M-2：早于纠偏的会话不输出谎报行
                lines.append(f"- {sid[:8]} 首行时间晚于纠偏 {(ft - last_corr).days} 天")
    (case_dir / "discovery.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_verdict(case_dir, cev, quotes, dropped) -> None:
    lines = ["# 裁决（用户拍板原话 = 考题标准答案）", ""]
    corrs = sorted((e for e in cev if e["kind"] == "user.correction"),
                   key=lambda e: (_SEV_ORDER.get(e["payload"].get("severity"), 9),
                                  e["payload"].get("line_no", 0)))
    lines.append(f"## 纠偏（{len(corrs)} 条，severe→high→normal）")
    for e in corrs:
        p = e["payload"]
        lines += ["", f"- **[{p['severity']}]** {e.get('ts')}，{e['session_id'][:8]} 第 {p['line_no']} 行：",
                  "", "  > " + p["text"].replace("\n", "\n  > ")]
    asks = [e for e in cev if e["kind"] == "user.ask_answer"]
    free_asks = [e for e in asks if any(e["payload"].get("free_input", {}).values())]
    if free_asks:
        lines += ["", f"## 自由输入裁决（拒绝全部选项，{len(free_asks)} 组）"]
        for e in free_asks:
            p = e["payload"]
            for q, ans in p.get("answers", {}).items():
                lines += ["", f"- 问：{q}", "  答：", "  > " + str(ans).replace("\n", "\n  > ")]
    if quotes:
        lines += ["", "## 裁决核心句（经防幻觉校验，逐字来自归档）"]
        lines += [f"{i+1}. 「{q}」" for i, q in enumerate(quotes)]
    if dropped:
        lines += ["", f"（已丢弃 {dropped} 条模型引文——不在归档原文中）"]
    (case_dir / "verdict.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_scenario(case_dir, quotes) -> None:
    lines = ["# 考题（P1 存根）", "",
             "可执行考题与判分标准由 P2 固化；标准答案即 verdict 中的裁决原话。"]
    for q in quotes:
        lines.append(f"- 断言素材：「{q}」")
    (case_dir / "scenario.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _maybe_notify_severe(proposal, case_id, out_root) -> None:
    resp = proposal.get("response") or {}
    if resp.get("severity") == "severe" or proposal.get("severity") == "severe":
        notices = out_root.parent / "notices"     # out_root=<data>/cases → <data>/notices
        notices.mkdir(parents=True, exist_ok=True)
        with (notices / "severe.md").open("a") as f:
            f.write(f"- {datetime.now().isoformat(timespec='seconds')} {case_id} "
                    f"{resp.get('summary', proposal.get('hash', ''))}\n")
