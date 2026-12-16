"""问题案卷：单篇报告、机器状态与问题总目录出自同一份调查结果（FR-D5，CON-4）。

- report.md 供人阅读与复核，case.json 供程序路由与 P2 读取；二者由同一份数据生成。
- 报告里的“用户明确要求”直接渲染最终有效裁决的证据原文；模型只负责“模型推断”一段。
- 所有输出按稳定顺序写出，不含生成时刻：材料不变时重跑，文件字节不变。
- P2 入口只认 root_cause.status 和必需证据引用，不认额外的布尔字段。
"""
from hashlib import sha256
from tempfile import NamedTemporaryFile
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from collector.evidence import is_behavior_candidate

# 归档行定位：<会话编号>#L<行号>；同一行里第二个起的现象/调用带 t1、a1 这类后缀
_SID_LINE_RE = re.compile(r"^(?P<sid>[^#]+)#L(?P<line>\d+)(?:[at]\d+)?$")
STATUS_LABEL = {"located": "已定位", "partial": "部分定位", "unresolved": "未定位"}
_INDEX_LINK_RE = re.compile(r"\]\(([^/\\)]+/[^/\\)]+)/report\.md\)")   # 总目录里的链接：(项目/案卷号)/report.md
_STATUS_ORDER = ("located", "partial", "unresolved")
_STATUS_HINT = {"located": "收件资格见问题总目录各案", "partial": "留在 P1 补证", "unresolved": "留在 P1 补证"}
_KIND_LABEL = {"user_verdict": "用户裁决", "error_output": "错误产出或行为",
               "generation_action": "生成动作", "skill_step": "skill 步骤", "skill_rule": "skill 规则",
               "acceptance": "验收通过", "positive_feedback": "明确夸赞"}
_SOURCE_LABEL = {"归档会话": "归档会话", "产物快照": "产物快照"}
_CAUSE_LABEL = {"wrong_rule": "规则本身错误", "conflicting_or_ambiguous_rule": "规则冲突或歧义",
                "missing_constraint": "缺少必要约束", "not_followed": "规则正确但没有执行"}
_SEVERITY_LABEL = {"severe": "严重（愤怒档）", "high": "高", "normal": "一般"}
_CHAIN_LABEL = (("final_verdict_evidence_ids", "最终有效用户裁决"),
                ("output_evidence_ids", "错误产出或行为"),
                ("action_evidence_ids", "生成动作"),
                ("step_evidence_id", "skill 执行步骤"),
                ("rule_evidence_ids", "当时版本的规则（或缺失约束的检查范围）"))
_TIMELINE_EXCERPT = 400                 # 时间线里每条证据的正文节选上限
_CITED_TEXT_CAP = {"user_verdict": 6_000, "skill_rule": 20_000, "error_output": 4_000}
_EVIDENCE_EXCERPT = 1_500               # 其余被引用的证据（生成动作、skill 步骤、验收）在报告里的正文上限
_COMPACT_EXCERPT = 160                  # 没被引用的证据在报告里只列这么长；全文在 case.json


def _clip(text, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"…（节选，全文 {len(text)} 字符，见 case.json）"


def _quote(text: str, indent: str = "") -> List[str]:
    return [f"{indent}> {row}" if row else f"{indent}>" for row in str(text or "").splitlines()] or [f"{indent}>"]


def _where(locator) -> str:
    """定位的人读形式：会话短号 + 行号；快照路径与规则定位原样给出。"""
    m = _SID_LINE_RE.match(str(locator or ""))
    if m:
        return f"会话 {m.group('sid')[:8]} 第 {m.group('line')} 行"
    return f"`{locator}`" if locator else "（无定位）"


def _by_id(catalog: List[dict]) -> Dict[str, dict]:
    return {item.get("id"): item for item in catalog or []}


def _chain_lines(case: dict, by_id: Dict[str, dict]) -> List[str]:
    root = case["root_cause"]
    lines = []
    for field, label in _CHAIN_LABEL:
        raw = case.get(field) if field == "final_verdict_evidence_ids" else root.get(field)
        ids = [raw] if isinstance(raw, str) else list(raw or [])
        if not ids:
            lines.append(f"  - {label}：（缺）")
            continue
        shown = [f"`{i}`（{_where(by_id.get(i, {}).get('locator'))}）" for i in ids]
        lines.append(f"  - {label}：" + "、".join(shown))
    return lines


def _selection_lines(record: dict) -> List[str]:
    """一条纠偏的选材记录：候选、选中、未选、候选外路径、读取失败、理由、行为记录截断说明。"""
    def join(key):
        return "、".join(str(x) for x in (record.get(key) or [])) or "无"

    where = _where(f"{record.get('session_id') or ''}#L{record.get('line_no') or 0}")
    lines = [f"纠偏 {where}：",
             f"- 定位结果：{record.get('status') or '未知'}",
             f"- 候选目录：{join('candidates')}",
             f"- 选中文档：{join('selected')}"]
    for path, reason in (record.get("direct_reason") or {}).items():
        lines.append(f"  - 确定性命中 {path}：{reason}")
    for hit in record.get("quote_hits") or []:
        lines.append(f"  - 引文命中 {hit.get('path')}:{hit.get('line')}：「{hit.get('quote')}」")
    if record.get("select_reason"):
        lines.append(f"- 选材理由：{record['select_reason']}")
    if record.get("select_rejected"):
        lines.append(f"- 候选外路径（选材模型给出、已丢弃）：{join('select_rejected')}")
    if record.get("unselected"):
        lines.append(f"- 候选但未选中：{join('unselected')}")
    if record.get("read_failed"):
        lines.append(f"- 读取失败：{join('read_failed')}")
    if record.get("behavior_note"):
        lines.append(f"- 质疑之前的行为记录：{record['behavior_note']}")
    for receipt in [*record.get("tracking_searches", []), *(record.get("followup") or {}).get("results", [])]:
        query = receipt.get("request") or {}
        if not isinstance(query, dict):
            continue
        covered = "、".join(map(str, receipt.get("actual_scope", [])))
        terms = query.get("terms") or [query.get("regex") or ""]
        detail = receipt.get("detail") or receipt.get("read_gaps") or ""
        hits = receipt.get("hit_count")
        result = f"命中 {hits} 处" if isinstance(hits, int) else "未取得命中数"
        lines.append(f"- 补查 {query.get('purpose', '')}　范围 {covered or '不可用'}　"
                     f"查询 {'、'.join(map(str, terms))}　{receipt.get('status')}　{result}　{detail}")
    dropped = record.get("anchors_dropped") or []
    if dropped:
        shown = "、".join(f"{a.get('file')}:{a.get('line')}" if isinstance(a, dict) else str(a) for a in dropped)
        lines.append(f"- 缺陷分析给出的锚点在快照里核对不上（已丢弃）：{shown}")
    return lines


def _cited_ids(case: dict) -> set:
    """调查结果引用到的证据编号：裁决、取代关系、时间线、根因链、并案依据。"""
    root = case["root_cause"]
    ids = set(case["final_verdict_evidence_ids"]) | set(case["timeline_evidence_ids"])
    ids |= set(case.get("merge_evidence_ids") or [])
    for pair in case.get("superseded_verdicts") or []:
        ids |= {pair.get("evidence_id"), pair.get("superseded_by")}
    for field in ("output_evidence_ids", "action_evidence_ids", "rule_evidence_ids"):
        ids |= set(root.get(field) or [])
    ids.discard(None)
    if root.get("step_evidence_id"):
        ids.add(root["step_evidence_id"])
    return ids


def _version_line(version: dict) -> str:
    if version.get("tier") is None:
        return f"- 当时 skill 版本：未标定（{version.get('note')}）"
    return f"- 当时 skill 版本：tier {version.get('tier')}：`{version.get('value')}`（{version.get('note')}）"


def other_skills(case: dict) -> List[str]:
    """本案涉及的、不是对象卡 skill 的那些 skill（按名称排序）。"""
    from collector.card import skill_names
    targets = set(skill_names(case.get("target_skill") or ""))
    return sorted({s for s in case.get("skills") or [] if s and s not in targets})


def _skills_line(case: dict) -> str:
    skills = sorted({s for s in case.get("skills") or [] if s})
    if not skills:
        return ""
    return f"- 涉及的 skill：{'、'.join(skills)}"


def _common_page(case):
    audit = case["step2"]
    entry = case["entry"]
    lines = ["# 共同事实调查", "", f"事实版本 `{audit['version']}`",
             f"采集版本 `{case.get('collection_id') or '未标记'}`",
             f"原问题　{entry['session_id']} 第 {entry['line_no']} 行", "", *_quote(entry["text"]),
             "", "## 时间线", ""]
    for row in case["timeline"]:
        lines.append(f"- {row['timestamp']}　{row['actor']}　{row['action']}　{row['locator']}　{row['evidence_id']}")
    lines += ["", "## 逐项裁决", ""]
    for row in case["verdicts"]:
        lines.append(f"- {row['timestamp']}　{row['locator']}　{row['change']}　{row['requirement']}（{row['state']}）")
        lines += _quote(row["quote"], "  ")
        if row["superseded_by"]:
            lines.append(f"  取代依据　{row['superseded_by']}")
    approved = {tuple(r["path"]): r for r in audit["accepted"]}
    for row in audit["answer"]["entry_answers"]:
        lines += ["", "## " + row["question"], ""]
        for q, i in row["claims"]:
            lines.append(f"- {q} · {i + 1}　{approved['answers', q, i]['statement']}")
    lines += ["", "## 六问与审核依据", ""]
    for path, row in approved.items():
        if path[0] == "answers" and len(path) == 3:
            lines += [f"### {path[1]} · {path[2] + 1}", "", row["statement"], "", "审核意见　" + row["reason"]]
            for ref in row["references"]:
                lines.append(f"{ref['source']}　{ref['evidence_id']}")
                lines += _quote(ref["quote"])
            lines.append("")
    lines += ["## 补查回执", ""]
    if not any((r.get("followup") or {}).get("results") for r in case["selection"]):
        lines.append("本次事实调查没有补查回执。")
    for record in case["selection"]:
        for receipt in (record.get("followup") or {}).get("results", []):
            lines += _quote(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    return ("\n".join(lines) + "\n").encode()


def _delivery_rows(audit):
    rows = audit["answer"]["entry_answers"]
    if "common_questions" in audit:
        return [r for r in rows if r["question"] == audit["focus"]]
    return rows


def _render_report(case: dict, catalog: List[dict]) -> str:
    by_id = _by_id(catalog)
    root = case["root_cause"]
    status = root.get("status")
    version = case["skill_version"]
    header = [f"- 案卷：`{case['case_id']}`　项目：`{case['project']}`",
              f"- 根因状态：**{STATUS_LABEL.get(status, status)}**（`{status}`，{_STATUS_HINT.get(status, '')}）",
              f"- 严重度：{_SEVERITY_LABEL.get(case['severity'], case['severity'])}",
              f"- 根因类别：{_CAUSE_LABEL.get(case['cause_category'], '（未判定）')}",
              _version_line(version)]
    header += [line for line in (_skills_line(case),) if line]
    lines = [f"# {case['title'] or '（无标题）'}", ""] + header + [""]

    if case.get("common_page"):
        lines += [f"[共同事实调查与审核依据](../../common-facts/{case['common_page']}.md)", ""]
    for entry in case.get("entries", []):
        lines.append(f"原问题　{entry['session_id']} 第 {entry['line_no']} 行")
        lines += _quote(entry["text"]) + [""]
        if entry.get("focus"):
            lines += ["本案调查的疑问"] + _quote(entry["focus"]) + [""]
    if case.get("delivery"):
        lines += [case["delivery"]["outcome"], ""]
        approved = {tuple(r["path"]): r for r in case["step2"]["accepted"]}
        for entry in case["delivery"]["questions"]:
            lines += [f"## {entry['question']}", ""]
            for q, i in entry["claims"]:
                row = approved[("answers", q, i)]
                lines.append(row["statement"])
                for ref in row["references"]:
                    lines.append(f"{ref['source']}　{ref['evidence_id']}")
                    lines += _quote(ref["quote"], "  ")
            lines.append("")
    lines += ["## 问题是什么", ""]
    lines += _quote(case["problem"]) if case["problem"] else ["（模型没有给出问题描述）"]
    lines.append("")

    if case.get("step2", {}).get("accepted") and not case.get("common_page"):
        lines += ["## 对原问题的回答", ""]
        for row in case["step2"]["accepted"]:
            path = row["path"]
            if path[:1] == ["answers"] and len(path) == 3:
                lines.append(f"- {path[1]}：{row['statement']}")
                for ref in row["references"]:
                    lines.append(f"  {ref['source']}　{ref['evidence_id']}")
                    lines += _quote(ref["quote"], "  ")
        lines.append("")

    if not case.get("common_page"):
        lines += ["## 调查起因", ""]
        corrections = [item for item in catalog or [] if item.get("kind") == "user_verdict"
                       and item.get("signal") != "ask_answer"]      # 选项问答的回答不算“质疑”
        replaced = {pair["evidence_id"]: pair["superseded_by"] for pair in case.get("superseded_verdicts") or []}
        for n, item in enumerate(corrections):
            role = "启动调查的质疑" if n == 0 else "并入本问题的质疑（经证据确认）"
            note = f"　已被后来的裁决 `{replaced[item['id']]}` 取代" if item.get("id") in replaced else ""
            lines.append(f"- {role}：{item.get('ts') or '（无时间）'}　{_where(item.get('locator'))}　"
                         f"`{item.get('id')}`{note}")
            lines += _quote(item.get("text"), "  ")
        for edge in case.get("edges") or []:
            ids = "、".join(f"`{i}`" for i in edge.get("evidence_ids") or [])
            lines.append(f"- 并案依据：{edge.get('reason') or '（模型没有给出理由）'}（证据 {ids}）")
        lines.append("")

        lines += ["## 调查经过", ""]
        for row in case.get("timeline", []):
            lines.append(f"- {row['timestamp']}　{row['actor']}　{row['action']}　{row['locator']}　{row['evidence_id']}")

        timeline = [] if case.get("timeline") else [by_id[i] for i in case["timeline_evidence_ids"] if i in by_id]
        if not timeline and not case.get("timeline"):
            lines.append("（没有可列出的事件）")
        replaced = {pair.get("evidence_id"): pair.get("superseded_by") for pair in case.get("superseded_verdicts") or []}
        for n, item in enumerate(timeline, 1):
            kind = _KIND_LABEL.get(item.get("kind"), item.get("kind"))
            note = f"　已被后来的裁决 `{replaced[item['id']]}` 取代" if item.get("id") in replaced else ""
            lines.append(f"{n}. {item.get('ts') or '（无时间戳）'}　{_where(item.get('locator'))}　"
                         f"{kind}　`{item.get('id')}`{note}")
            lines += _quote(_clip(item.get("text"), _TIMELINE_EXCERPT), "   ")
        lines.append("")

    lines += ["## 根因定位", "", _version_line(version)]
    if root.get("historical_note"):
        lines.append(root["historical_note"])
    if root.get("rule_correspondence"):
        pair = root["rule_correspondence"]
        lines.append(pair["condition"])
        for role in ("incident", "current"):
            ref = pair[role]
            lines.append(f"- {by_id[ref['id']]['locator']}　L{ref['line']}　{ref['quote']}")
    for src in version.get("rule_sources") or []:
        lines.append(f"- 当时规则内容来源：{src.get('source')}　`{src.get('locator')}`"
                     + ("" if src.get("historical") else "（不是事发版本的内容）"))
    lines.append(f"- 根因类别：{_CAUSE_LABEL.get(case['cause_category'], '（未判定）')}")
    lines.append("- 证据链（逐环）：")
    lines += _chain_lines(case, by_id)
    for row in case.get("new_facts_review", {}).get("items", []):
        if len(row["path"]) == 3:
            lines.append(f"- 新核实的因果前提：{row['statement']}")
            for ref in row["references"]:
                lines.append(f"  {ref['source']}　{ref['evidence_id']}")
                lines += _quote(ref["quote"], "  ")
    lines += ["- 因果说明："] + (_quote(root.get("explanation"), "  ") if root.get("explanation")
                              else ["  （模型没有给出因果说明）"])
    lines.append("")

    if not case.get("common_page"):
        lines += ["## 调整方向", "", "### 用户明确要求", "",
                  "用户裁决及其依据如下。", ""]
        for row in case.get("verdicts", []):
            lines.append(f"- {row['change']}　{row['requirement']}（{row['state']}）　{row['locator']}")
            lines += _quote(row["quote"], "  ")
            if row["superseded_by"]:
                lines.append(f"  取代依据：{row['superseded_by']}")
        for i in ([] if case.get("verdicts") else case["final_verdict_evidence_ids"]):
            item = by_id.get(i)
            if item is not None:
                lines.append(f"{_where(item.get('locator'))}　`{i}`")
                lines += _quote(item.get("text"), "  ")
                lines.append("")
        superseded = case.get("superseded_verdicts") or []
        if superseded:
            lines.append(f"（另有 {len(superseded)} 条早期决定已被后来的裁决取代，见“调查经过”，不作为当前要求）")
            lines.append("")
        lines += ["### 模型推断", ""]
        adjustments = case.get("inferred_adjustments") or []
        lines += [f"- {text}" for text in adjustments] or ["（无）"]
        lines.append("")

    # 证据段：调查结果引用到的证据给正文（规则、裁决、错误产出给得更长），没引用到的只列编号、出处
    # 和开头一小段。一次回合里几十个工具调用都是候选，全展开会让报告没法读；全文都在 case.json 里。
    lines += ["## 证据", ""]
    # “正文相同”只存在于行为候选和它同一行的生成动作之间；同一行的助手文本不是重复项
    cited, candidates = _cited_ids(case), {}
    for item in catalog or []:
        if case.get("common_page") and item.get("kind") == "search_context" and item.get("text") == "{}":
            continue
        kind = _KIND_LABEL.get(item.get("kind"), item.get("kind"))
        detail = item.get("basis") or item.get("note")        # 证据的依据；规则文档则是它的版本说明
        basis = f"　依据：{detail}" if detail else ""
        note = "" if item.get("id") in cited else "　（本案调查结果没有引用，只列开头）"
        lines.append(f"- **{item.get('id')}**　{kind}　来源：{item.get('source')}　"
                     f"定位：`{item.get('locator')}`{basis}{note}")
        text = (item.get("text") or "").strip()
        locator = item.get("locator")
        if item.get("id") not in cited:
            lines.append("  " + _clip(text, _COMPACT_EXCERPT))
        elif kind == "生成动作" and locator in candidates:
            lines.append(f"  （正文与 `{candidates[locator]}` 相同）")
        else:
            lines += _quote(_clip(text, _CITED_TEXT_CAP.get(item.get("kind"), _EVIDENCE_EXCERPT)), "  ")
            if is_behavior_candidate(item):
                candidates[locator] = item.get("id")
    if case.get("selection"):
        lines += ["", "### 选材记录", ""]
        for record in case["selection"]:
            lines += _selection_lines(record)
            lines.append("")

    if status != "located":
        lines += ["## 补证清单", "", "根因证据链还缺下面这些证据。补齐并复核之后，根因状态才能变成已定位。", ""]
        missing = root.get("missing_evidence") or []
        lines += [f"{n}. {text}" for n, text in enumerate(missing, 1)] or ["（模型和代码都没有列出缺项）"]
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def build_case(case_id: str, project: str, investigation: dict, catalog: List[dict], fingerprint: dict,
               selection_records: List[dict], out_root: Path,
               target_skill: Optional[str] = None) -> Path:
    """由同一份调查结果写出 <out_root>/<project>/<case_id>/{report.md, case.json}，返回案卷目录。

    investigation 是 investigate_group 的结果；catalog 是 build_evidence_catalog 的结果；
    selection_records 是组内每条纠偏的选材记录（含行为记录截断说明）。
    target_skill 是对象卡上的 skill：本案涉及的会话还调用过别的 skill 时，案卷会标出来。
    证据里的工具入参全文（input）不重复落盘，需要时按定位回归档取。
    """
    catalog = catalog or []
    by_id = _by_id(catalog)
    root = dict(investigation.get("root_cause") or {})
    verdicts = [item for item in catalog if item.get("kind") == "user_verdict"]
    sessions = investigation.get("session_ids") or sorted(
        {item.get("session_id") for item in verdicts if item.get("session_id")})
    rules = [item for item in catalog if item.get("kind") == "skill_rule"]
    fp = fingerprint or {}
    case = {
        "case_id": case_id,
        "project": project,
        "title": investigation.get("title") or "",
        "problem": investigation.get("problem") or "",
        "severity": investigation.get("severity") or "normal",
        "cause_category": investigation.get("cause_category"),
        "target_skill": target_skill,
        # 本案入案会话里调用过的 skill（来自证据目录里的 skill 调用记录），按名称排序
        "skills": sorted({item.get("skill") for item in catalog
                          if item.get("signal") == "skill.invoke" and item.get("skill")}),
        "skill_version": {
            "tier": fp.get("tier"), "value": fp.get("value"), "note": fp.get("note"),
            "rule_sources": [{"source": r.get("source"), "locator": r.get("locator"),
                              "path": r.get("path"), "historical": r.get("historical")} for r in rules],
        },
        "sessions": list(sessions),
        "proposal_hashes": list(investigation.get("proposal_hashes") or []),
        "edges": list(investigation.get("edges") or []),
        "merge_evidence_ids": list(investigation.get("merge_evidence_ids") or []),
        "final_verdict_evidence_ids": list(investigation.get("final_verdict_evidence_ids") or []),
        "superseded_verdicts": list(investigation.get("superseded_verdicts") or []),
        "timeline_evidence_ids": list(investigation.get("timeline_evidence_ids") or []),
        "evidence": [{k: v for k, v in item.items() if k != "input"} for item in catalog],
        "root_cause": {
            "status": root.get("status"),
            "step_evidence_id": root.get("step_evidence_id"),
            "rule_evidence_ids": list(root.get("rule_evidence_ids") or []),
            "output_evidence_ids": list(root.get("output_evidence_ids") or []),
            "action_evidence_ids": list(root.get("action_evidence_ids") or []),
            **{k: root[k] for k in ("rule_correspondence", "historical_note") if k in root},
            "explanation": root.get("explanation") or "",
            "missing_evidence": list(root.get("missing_evidence") or []),
        },
        "inferred_adjustments": list(investigation.get("inferred_adjustments") or []),
        "selection": sorted(selection_records or [],
                            key=lambda r: (str(r.get("session_id")), r.get("line_no") or 0,
                                           str(r.get("hash")))),
    }
    for field in ("entries", "workdir", "collection_id", "new_facts_review", "final_decision_ids", "return_tasks", "common_returns"):
        if field in investigation:
            case[field] = investigation[field]
    if "cause_review" in investigation:
        case["cause_review"] = investigation["cause_review"]
    if "entry" in investigation:
        case["entry"] = investigation["entry"]
        case["resolved_returns"] = investigation.get("resolved_returns", [])
        case["timeline"] = investigation["timeline"]
        case["verdicts"] = investigation["verdicts"]
        case["decision_sources"] = investigation.get("decision_sources", [])
    if "step2" in investigation:
        case["step2"] = investigation["step2"]
        answer = case["step2"].get("answer", {})
        if answer.get("entry_answers"):
            entries = []
            uncertain = False
            for row in _delivery_rows(case["step2"]):
                claims = [answer["answers"][q][i] for q, i in row["claims"]]
                has_gap = any(c["性质"] == "具体缺口" for c in claims)
                uncertain |= has_gap
                entries.append(dict(row, uncertain=has_gap))
            outcome = ("事实仍不确定" if uncertain else "事实与根因已查明"
                       if root["status"] == "located" else "事实已查明但根因未定位")
            case["delivery"] = dict(outcome=outcome, questions=entries)
    if case.get("collection_id"):
        key = case["collection_id"]
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("无效采集版本")
        manifest = Path(out_root).parent / "collections" / key / "manifest.json"
        case["collection_digest"] = sha256(manifest.read_bytes()).hexdigest()
    case_dir = Path(out_root) / project / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    if "common_questions" in case.get("step2", {}):
        page = _common_page(case)
        case["common_page"] = sha256(page).hexdigest()
        # 版本目录与当前案卷目录深度不同。两个相对链接均按同一内容摘要定位。
        for base in (Path(out_root).parent, Path(out_root)):
            path = base / "common-facts" / (case["common_page"] + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                _replace(path, page)
            if path.read_bytes() != page:
                raise ValueError("共同事实页与审核结果不一致")
    report = _render_report(case, case["evidence"]).encode()
    encoded = _encoded(case)
    version = _snapshot(Path(out_root), encoded, report)
    for name in ("report.md", "case.json"):
        _replace(case_dir / name, (version / name).read_bytes())
    (case_dir / "paused.txt").unlink(missing_ok=True)
    return case_dir


def _encoded(case):
    return (json.dumps(case, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _replace(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
    Path(temp.name).replace(path)


def _digest(encoded, report):
    return sha256(encoded + b"\0" + report).hexdigest()


def published_report(case):
    """本批结果使用与正式索引相同的不可变报告地址。"""
    version = _digest(_encoded(case), _render_report(case, case["evidence"]).encode())
    return f"case-versions/{version}/report.md"


def _snapshot(root, encoded, report):
    # 正式索引只链接按内容寻址的版本。替换索引前，读者仍打开上一份完整案卷。
    version = root.parent / "case-versions" / _digest(encoded, report)
    version.mkdir(parents=True, exist_ok=True)
    for name, data in (("report.md", report), ("case.json", encoded)):
        path = version / name
        if not path.exists():
            _replace(path, data)
        if path.read_bytes() != data:
            raise ValueError("已发布案卷内容与摘要不符")
    return version


def pause_case(case_dir, reason):
    if (case_dir / "case.json").is_file():
        _replace(case_dir / "paused.txt", reason.encode())


def _case_key(case: dict):
    return (str(case.get("project")), str(case.get("case_id")))


def write_case_index(cases: List[dict], out_root: Path) -> Path:
    """问题总目录 index.md：按项目、再按三档根因状态分组，每条链到对应 report.md。"""
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    cases = sorted(cases or [], key=_case_key)
    counts = {status: 0 for status in _STATUS_ORDER}
    for case in cases:
        status = (case.get("root_cause") or {}).get("status")
        if status in counts:
            counts[status] += 1
    versions = {}
    reasons = {}
    collections = {}
    for case in cases:
        key = _case_key(case)
        versions[key] = _snapshot(out_root, _encoded(case), _render_report(case, case["evidence"]).encode()).name
        reasons[key] = _rejection(out_root, case, collections)
    eligible = sum(not reason for reason in reasons.values())
    lines = ["# 问题总目录", "",
             f"共 {len(cases)} 案：已定位 {counts['located']}、部分定位 {counts['partial']}、"
             f"未定位 {counts['unresolved']}。其中可进入 P2 的 {eligible} 案——只有已定位、证据链每一环"
             f"都能在本案证据里核对的案卷才放行。"]
    lines[2:2] = ["[本次调查结果与停止原因](../latest.md)", ""]
    for project in sorted({str(case.get("project")) for case in cases}):
        lines += ["", f"## {project}"]
        for status in _STATUS_ORDER:
            lines += ["", f"### {STATUS_LABEL[status]}（{_STATUS_HINT[status]}）", ""]
            group = [case for case in cases
                     if str(case.get("project")) == project
                     and (case.get("root_cause") or {}).get("status") == status]
            if not group:
                lines.append("（暂无）")
            for case in group:
                verdicts = "、".join(f"`{i}`" for i in case.get("final_verdict_evidence_ids") or [])
                lines.append(
                    f"- [{case.get('title') or '（无标题）'}](../case-versions/{versions[_case_key(case)]}/report.md)"
                    f"　`{case.get('case_id')}`　{_SEVERITY_LABEL.get(case.get('severity'), case.get('severity'))}"
                    f"　{_CAUSE_LABEL.get(case.get('cause_category'), '（未判定）')}"
                    + (f"　{case['delivery']['outcome']}" if case.get("delivery") else "")
                    + (f"　P2 暂停收件，{reasons[_case_key(case)]}" if reasons[_case_key(case)] else "　P2 可收件")
                    + (f"　最终裁决：{verdicts}" if verdicts else "")
                    + (f"　涉及其他 skill：{'、'.join(other_skills(case))}"
                       if other_skills(case) else ""))
    path = out_root / "index.md"
    body = ("\n".join(lines) + "\n").encode()
    manifest = json.dumps(sorted(versions.values())).encode()
    digest = sha256(body + manifest).hexdigest()
    _replace(path, body + b"<!-- case-versions " + manifest + f" {digest} -->\n".encode())
    return path


def _reviewed(items, decisions, *, include_items=True):
    accepted = {tuple(r["path"]): r for r in decisions if r.get("supported") is True
                and isinstance(r.get("reason"), str) and r["reason"].strip()}
    return len(accepted) == len(items) == len(decisions) and all(
        tuple(item["path"]) in accepted and (not include_items or all(
            accepted[tuple(item["path"])].get(k) == v for k, v in item.items())) for item in items)


def _facts_intact(case, by_id):
    from .production_report import _fact_items, _fact_version, _version, comparison_intact, supersession_items
    from .step2 import CURRENT_VERSION, questions_for
    audit = case.get("step2") or {}
    answer = audit.get("answer") or {}
    evidence = audit.get("evidence") or []
    receipts = [r for item in case.get("selection", []) for r in (item.get("followup") or {}).get("results", [])]
    common = audit.get("common_questions")
    if common is not None:
        focus = case["entry"]["focus"]
        if (not isinstance(common, list) or len(set(common)) != len(common) or len(common) < 2
                or any(r.get("reviewed_version") != audit.get("version") for r in audit["accepted"])
                or focus not in common or case["entries"] != [{k: v for k, v in case["entry"].items() if k != "project"}]
                or any(q not in case["entry"]["text"] for q in common)
                or any(case[k].get("focus") != focus for k in ("step2", "cause_review", "new_facts_review") if k in case)
                or case.get("common_page") != sha256(_common_page(case)).hexdigest()):
            return False
    elif "common_page" in case or "focus" in audit or "focus" in case["cause_review"]:
        return False
    version = _fact_version(answer, evidence, receipts, common)
    if (not comparison_intact(case) or audit.get("version") != version or case.get("cause_review", {}).get("fact_version") != version
            or case.get("delivery", {}).get("outcome") != "事实与根因已查明"
            or set(answer.get("answers", {})) != set(questions_for(CURRENT_VERSION))
            or not all(answer.get(k) for k in ("entry_answers", "timeline", "verdicts", "decision_sources"))
            or not evidence or len(by_id) != len(case["evidence"])
            or (not common and any(c["性质"] != "事实" for rows in answer["answers"].values() for c in rows))):
        return False
    rows = _delivery_rows(audit)
    if (not rows or any(answer["answers"][q][i]["性质"] != "事实" for row in rows for q, i in row["claims"])
            or case["delivery"]["questions"] != [dict(row, uncertain=False) for row in rows]):
        return False
    catalog = []
    for i, e in enumerate(evidence, 1):
        original = by_id.get(e["id"])
        if not original or e["证据编号"] != f"E{i}" or any(
                original.get(k) != e.get(k) for k in ("locator", "text", "source", "session_id", "line_no")):
            return False
        catalog.append(dict(original, **({"input": e["input"]} if "input" in e else {})))
    entries = case.get("entries") or [case["entry"]]
    if any(e.get("focus") and e["focus"] not in e["text"] for e in entries):
        return False
    subjects = [{"entry": e.get("focus", e["text"])} for e in entries]
    subjects[0]["returns"] = case.get("return_tasks", {})
    task = {"subjects": subjects, "evidence": evidence}
    if common:
        task.update(subjects=[{"entry": q} for q in common], common_questions=common)
        disputes = case.get("common_returns", {})
        if (set(disputes) != set(resolved_return_keys(disputes, audit, catalog))
                or case.get("return_tasks") != {k: t for k, t in disputes.items() if t["case_id"] == case["case_id"]}
                or any(r not in receipts for t in disputes.values() for r in t["receipts"])):
            return False
        task["subjects"][0]["returns"] = disputes
    # 归因阶段会将生效的用户陈述转为裁决。事实审核保留转换前的种类。
    originals = []
    for item, numbered in zip(catalog, evidence):
        if item["kind"] != numbered["kind"]:
            if (item["kind"] != "user_verdict" or numbered["kind"] != "user_statement"
                    or item["id"] not in case["final_verdict_evidence_ids"]):
                return False
            item = dict(item, kind="user_statement")
        originals.append(item)
    items, issues = _fact_items({"task": task, "answer": answer}, originals)
    if issues or not _reviewed(items, audit["accepted"]):
        return False
    if changes := supersession_items(answer):
        last = audit["decision_reviews"][-1]
        if (last["version"] != version or not _reviewed(changes, last["decisions"], include_items=False)
                or any(not isinstance(d.get("counterexample"), str) or not d["counterexample"].strip()
                       for d in last["decisions"])):
            return False
    effective = [r for r in answer["verdicts"] if r["state"] == "有效"]
    if (not effective or any(row["decision_id"] != _version({k: row.get(k) for k in (
            "evidence_id", "change", "requirement", "quote")}) for row in answer["verdicts"])
            or case.get("final_decision_ids") != [r["decision_id"] for r in effective]
            or set(case["final_verdict_evidence_ids"]) != {r["evidence_id"] for r in effective}
            or case.get("decision_sources") != [next(e for e in catalog if e["id"] == i)
                                                for i in answer["decision_sources"]]):
        return False
    for key in ("verdicts", "timeline"):
        if len(case[key]) != len(answer[key]) or not all(
                any(all(row.get(k) == v for k, v in expected.items()) for row in case[key])
                for expected in answer[key]):
            return False
    if ("new_facts_review" in case) != ("new_facts_version" in case["cause_review"]):
        return False
    if "new_facts_review" in case:
        new = case["new_facts_review"]
        if (case["cause_review"]["new_facts_version"] != _version(new)
                or any(c.get("性质") != "事实" for c in new["claims"])):
            return False
        more = dict(answers={"新增事实": new["claims"]}, timeline=[], verdicts=[], decision_sources=[])
        items, issues = _fact_items({"task": {"evidence": evidence}, "answer": more}, catalog)
        if issues or new.get("fact_version") != version or not new["claims"] or items != new["items"] or not _reviewed(
                items, new["decisions"], include_items=False):
            return False
    return True


def _chain_intact(case: dict) -> bool:
    """located 之外，还要求每一环的引用都在本案证据里、种类相符，规则是事发版本的，且没有待补项。

    卡内、卡外及共同改动沿用相同的根因和证据核对。
    """
    by_id = {item.get("id"): item for item in case.get("evidence") or [] if isinstance(item, dict)}

    def refs(raw, kind):
        ids = raw if isinstance(raw, list) else ([] if raw is None else [raw])
        return bool(ids) and all(i in by_id and by_id[i].get("kind") == kind for i in ids)

    root = case.get("root_cause") or {}
    if root.get("status") != "located" or root.get("missing_evidence"):
        return False
    try:
        if not _facts_intact(case, by_id):
            return False
    except (KeyError, TypeError, AttributeError, ValueError, IndexError, StopIteration):
        return False
    explanation = root.get("explanation")
    decisions = (case.get("cause_review") or {}).get("decisions", [])
    for key in ("title", "problem", "cause_category"):
        if case.get(key) and not any(r.get("path") == [key] and r.get("supported") is True
                                     and r.get("statement") == case[key] and r.get("reason") for r in decisions):
            return False
    if not any(r.get("path") == ["root_cause", "explanation"] and r.get("supported") is True
               and r.get("statement") == explanation and explanation and r.get("reason")
               and r.get("references") == {k: v for k, v in root.items() if "evidence_id" in k}
               for r in (case.get("cause_review") or {}).get("decisions", [])):
        return False
    if not refs(case.get("final_verdict_evidence_ids"), "user_verdict"):
        return False
    if not refs(root.get("output_evidence_ids"), "error_output"):
        return False
    if not refs(root.get("action_evidence_ids"), "generation_action"):
        return False
    if not refs(root.get("step_evidence_id"), "skill_step"):
        return False
    rules = root.get("rule_evidence_ids")
    if not refs(rules, "skill_rule"):
        return False
    current = {i for i in rules if by_id[i].get("historical") is not True}
    if not current:
        return True
    from collector.investigate import verified_rule_correspondence
    pair = verified_rule_correspondence(root.get("rule_correspondence"), by_id, rules)
    return bool(pair and current == {pair["current"]["id"]} and any(r.get("path") == ["root_cause", "rule_correspondence"]
                             and r.get("supported") is True and r.get("statement") == pair
                             for r in case["cause_review"]["decisions"]))


def indexed_cases(cases_root: Path) -> List[dict]:
    """只读已列入总目录的案卷，保留其他批次的正式报告。"""
    root = Path(cases_root)
    if not (root / "index.md").is_file():
        return []
    out = {}
    data = (root / "index.md").read_bytes()
    body, marker, tail = data.rpartition(b"<!-- case-versions ")
    if marker:
        manifest, _, digest = tail.rpartition(b"] ")
        manifest += b"]"
        if digest != f"{sha256(body + manifest).hexdigest()} -->\n".encode():
            raise ValueError("案卷索引摘要不符，请恢复上次发布的索引")
        for version in json.loads(manifest):
            if not re.fullmatch("[a-f0-9]{64}", version):
                raise ValueError("案卷版本无效")
            folder = root.parent / "case-versions" / version
            encoded = (folder / "case.json").read_bytes()
            report = (folder / "report.md").read_bytes()
            if _digest(encoded, report) != version:
                raise ValueError("案卷或报告摘要不符")
            case = json.loads(encoded)
            out[_case_key(case)] = case
        return [out[key] for key in sorted(out)]
    if b"../case-versions/" in data:
        raise ValueError("缺少案卷清单")
    # 只为迁移读取原版目录。旧版本没有可核对的发布摘要。
    for match in _INDEX_LINK_RE.finditer((root / "index.md").read_text()):
        path = root / match.group(1) / "case.json"
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            case = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(case, dict) and _case_key(case) == (path.parent.parent.name, path.parent.name):
            out[_case_key(case)] = case
    return [out[key] for key in sorted(out)]


def pending_returns(case_dir):
    paths = sorted((case_dir / "returns").glob("*.json"))
    if not paths:
        return {}
    data = (case_dir / "case.json").read_bytes()
    case = json.loads(data)
    tasks = {}
    for path in paths:
        raw = path.read_bytes()
        task = json.loads(raw)
        key = path.stem
        prior = case.get("return_tasks", {}).get(key, {})
        # 上次补查未解决时沿用已核对的原任务。其他版本不得借用这次退回。
        linked = (task["reviewed_version"] == sha256(data).hexdigest()
                  or (prior.get("version_matches") is True and all(prior.get(k) == v for k, v in task.items())))
        tasks[key] = dict(task, version_matches=linked and task["case_id"] == case["case_id"]
                          and sha256(raw).hexdigest() == key)
    return tasks


def resolved_return_keys(tasks, audit, catalog):
    known = {e["id"]: e["locator"] for e in catalog if e.get("text")}
    resolved = []
    for key, task in tasks.items():
        if task.get("version_matches") is not True or not any(
                row["path"] == ["resolved_returns", key] and row.get("supported") is True
                and row.get("statement") == {"question": task["question"], "resolved": True}
                and row.get("references") == task["receipts"] for row in audit["accepted"]):
            continue
        sides = []
        for source in task["sources"]:
            sides.append({known[i] for log in task["receipts"] if log.get("request") == source
                          and log.get("status") == "complete" and log.get("hit_count")
                          for i in log.get("evidence_ids", []) if i in known})
        if len(sides) >= 2 and all(sides) and sides[0] - sides[1] and sides[1] - sides[0]:
            resolved.append(key)
    return resolved


def _rejection(root, case, collections):
    folder = Path(root) / case["project"] / case["case_id"]
    try:
        if (folder / "paused.txt").exists():
            return (folder / "paused.txt").read_text() or "有新材料待复核"
        if ((folder / "case.json").read_bytes() != _encoded(case)
                or (folder / "report.md").read_text() != _render_report(case, case["evidence"])):
            return "案卷与正式报告版本不一致"
        if case.get("common_page"):
            page = _common_page(case)
            if (case["common_page"] != sha256(page).hexdigest() or any(
                    (base / "common-facts" / (case["common_page"] + ".md")).read_bytes() != page
                    for base in (Path(root).parent, Path(root)))):
                return "共同事实页与审核版本不一致"
        if case.get("collection_id"):
            from .collection import open_collection
            key = (case["collection_id"], case["collection_digest"])
            if key not in collections:
                pointer = dict(collection=key[0], digest=key[1])
                try:
                    collections[key] = open_collection(Path(root).parent, pointer, None)
                except (OSError, ValueError):
                    collections[key] = None
            if not collections[key]:
                return "采集文件缺失或已改变"
            batch, authorized = collections[key]
            if case["workdir"] not in authorized or Path(case["workdir"]).name != case["project"]:
                return "采集授权与本案不符"
            from .extract import parse_session_file
            for entry in case["entries"]:
                sid = entry["session_id"]
                if Path(sid).name != sid:
                    return "原会话标识越界"
                path = batch / "archive" / case["project"] / (sid + ".jsonl")
                if path not in collections:
                    collections[path] = {
                        (e["payload"]["line_no"], e["payload"].get("text") or e["payload"].get("raw_result"))
                        for e in parse_session_file(path) if e["kind"] in ("user.typed", "user.ask_answer")}
                if (entry["line_no"], entry["text"]) not in collections[path]:
                    return "原问题与归档发言不符"
        pending = pending_returns(folder)
        tasks = case.get("return_tasks", {})
        if (set(pending) != set(tasks) or any(not task["version_matches"] or
                any(tasks[k].get(field) != v for field, v in task.items()) for k, task in pending.items())
                or set(pending) != set(case.get("resolved_returns", []))
                or set(pending) != set(resolved_return_keys(tasks, case["step2"], case["evidence"]))):
            return "退回问题尚未复核"
        if not _chain_intact(case):
            if case.get("delivery", {}).get("outcome") != "事实与根因已查明":
                return case.get("delivery", {}).get("outcome") or "缺少原问题交付结论"
            return "事实、根因或审核依据不完整"
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OSError, StopIteration):
        return "报告或审核记录缺失或不可读"
    return ""


def p2_eligible_cases(cases_root: Path) -> List[dict]:
    try:
        cases = indexed_cases(cases_root)
    except (ValueError, OSError):
        return []
    collections = {}
    return [case for case in cases if not _rejection(cases_root, case, collections)]


def _case_time(case: dict) -> str:
    times = [item.get("ts") for item in case.get("evidence") or []
             if isinstance(item, dict) and item.get("kind") == "user_verdict" and item.get("ts")]
    return min(times) if times else ""


def write_severe_notices(cases: List[dict], data_dir: Path) -> Path:
    """严重（愤怒档）问题通知落 <data_dir>/notices/severe.md。

    每行写案卷时间（最早的入案裁决时间），不写生成时刻；每次整份重写，重复执行不追加重复行。
    已经没有严重案卷时，把已有的通知文件改写成“没有”，避免旧通知留着。
    """
    path = Path(data_dir) / "notices" / "severe.md"
    severe = sorted((case for case in cases or [] if case.get("severity") == "severe"), key=_case_key)
    if not severe and not path.exists():
        return path
    lines = ["# 严重问题通知（愤怒档）", ""]
    if severe:
        lines += [f"- {_case_time(case) or '（无时间）'}　`{case.get('case_id')}`　"
                  f"{case.get('project')}　{case.get('title') or ''}" for case in severe]
    else:
        lines.append("（当前没有严重问题的案卷）")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def return_case_to_p1(cases_root, project, case_id, affected, question, sources):
    """把本案争议和双方查档任务持久化；收件入口按退回记录暂停该案。"""
    if any(not isinstance(s, str) or not s.strip() for s in (project, case_id, affected, question)):
        raise ValueError("须给出项目、案号、受影响判断和待查问题")
    if any(Path(s).name != s or s in (".", "..") for s in (project, case_id)):
        raise ValueError("项目和案号必须是单个路径分量")
    folder = Path(cases_root) / project / case_id
    if not folder.resolve().is_relative_to(Path(cases_root).resolve()):
        raise ValueError("案卷目录超出范围")
    case = json.loads((folder / "case.json").read_text())
    if (case.get("project"), case.get("case_id")) != (project, case_id):
        raise ValueError("案卷编号与路径不符")
    if not any(c == case for c in indexed_cases(cases_root)):
        raise ValueError("退回对象不是当前已发布案卷")
    if not isinstance(sources, list) or len(sources) < 2 or not all(
            isinstance(s, dict) and isinstance(s.get("purpose"), str) and s["purpose"].strip()
            and s.get("scope") in ("session", "artifacts", "skill", "requirements", "reviews")
            for s in sources):
        raise ValueError("须给出冲突双方的定向查档任务")
    if len({json.dumps({k: v for k, v in src.items() if k != "purpose"}, sort_keys=True)
            for src in sources}) != len(sources):
        raise ValueError("冲突双方不能重复同一查询")
    task = dict(case_id=case_id, affected=affected, question=question, sources=sources,
                reviewed_version=sha256((folder / "case.json").read_bytes()).hexdigest())
    encoded = json.dumps(task, ensure_ascii=False, sort_keys=True).encode()
    key = sha256(encoded).hexdigest()
    folder = folder / "returns"
    folder.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=folder, delete=False) as temp:
        temp.write(encoded)
    Path(temp.name).replace(folder / (key + ".json"))
    current = indexed_cases(cases_root)
    if case.get("common_page"):
        for sibling in current:
            if sibling.get("common_page") == case["common_page"] and sibling["target_skill"] == case["target_skill"]:
                pause_case(Path(cases_root) / sibling["project"] / sibling["case_id"], "共同事实已退回，等待整案复核")
    write_case_index(current, cases_root)
    return key
