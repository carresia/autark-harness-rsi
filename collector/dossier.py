"""问题案卷：单篇报告、机器状态与问题总目录出自同一份调查结果（FR-D5，CON-4）。

- report.md 供人阅读与复核，case.json 供程序路由与 P2 读取；二者由同一份数据生成。
- 报告里的“用户明确要求”直接渲染最终有效裁决的证据原文；模型只负责“模型推断”一段。
- 所有输出按稳定顺序写出，不含生成时刻：材料不变时重跑，文件字节不变。
- P2 入口只认 root_cause.status 和必需证据引用，不认额外的布尔字段。
"""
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
_STATUS_HINT = {"located": "允许进入 P2", "partial": "留在 P1 补证", "unresolved": "留在 P1 补证"}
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
    return sorted({s for s in case.get("skills") or [] if s and s != case.get("target_skill")})


def _skills_line(case: dict) -> str:
    skills = sorted({s for s in case.get("skills") or [] if s})
    if not skills:
        return ""
    others = other_skills(case)
    if not others:
        return f"- 涉及的 skill：{'、'.join(skills)}"
    return (f"- 涉及的 skill：{'、'.join(skills)}。其中 {'、'.join(others)} 不是对象卡 skill"
            f"（{case.get('target_skill')}）的问题，本案不进入 P2")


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

    lines += ["## 问题是什么", ""]
    lines += _quote(case["problem"]) if case["problem"] else ["（模型没有给出问题描述）"]
    lines.append("")

    lines += ["## 调查起因", ""]
    corrections = [item for item in catalog or [] if item.get("kind") == "user_verdict"
                   and item.get("signal") != "ask_answer"]      # 选项问答的回答不算“质疑”
    replaced = {pair.get("evidence_id") for pair in case.get("superseded_verdicts") or []}
    for n, item in enumerate(corrections):
        role = "启动调查的质疑" if n == 0 else "并入本问题的质疑（经证据确认）"
        note = "　已被后来的裁决取代" if item.get("id") in replaced else ""
        lines.append(f"- {role}：{item.get('ts') or '（无时间）'}　{_where(item.get('locator'))}　"
                     f"`{item.get('id')}`{note}")
        lines += _quote(item.get("text"), "  ")
    for edge in case.get("edges") or []:
        ids = "、".join(f"`{i}`" for i in edge.get("evidence_ids") or [])
        lines.append(f"- 并案依据：{edge.get('reason') or '（模型没有给出理由）'}（证据 {ids}）")
    lines.append("")

    lines += ["## 调查经过", ""]
    timeline = [by_id[i] for i in case["timeline_evidence_ids"] if i in by_id]
    if not timeline:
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
    for src in version.get("rule_sources") or []:
        lines.append(f"- 当时规则内容来源：{src.get('source')}　`{src.get('locator')}`"
                     + ("" if src.get("historical") else "（不是事发版本的内容）"))
    lines.append(f"- 根因类别：{_CAUSE_LABEL.get(case['cause_category'], '（未判定）')}")
    lines.append("- 证据链（逐环）：")
    lines += _chain_lines(case, by_id)
    lines += ["- 因果说明："] + (_quote(root.get("explanation"), "  ") if root.get("explanation")
                              else ["  （模型没有给出因果说明）"])
    lines.append("")

    lines += ["## 调整方向", "", "### 用户明确要求", "",
              "以下是最终仍然有效的用户裁决原文，逐字取自归档；调整方向以它为准。", ""]
    for i in case["final_verdict_evidence_ids"]:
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
    target_skill 是对象卡上的 skill：本案涉及的会话还调用过别的 skill 时，案卷会标出来，并且不进入 P2。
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
            "explanation": root.get("explanation") or "",
            "missing_evidence": list(root.get("missing_evidence") or []),
        },
        "inferred_adjustments": list(investigation.get("inferred_adjustments") or []),
        "selection": sorted(selection_records or [],
                            key=lambda r: (str(r.get("session_id")), r.get("line_no") or 0,
                                           str(r.get("hash")))),
    }
    if "step2" in investigation:
        case["step2"] = investigation["step2"]
    case_dir = Path(out_root) / project / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "report.md").write_text(_render_report(case, catalog), encoding="utf-8")
    (case_dir / "case.json").write_text(
        json.dumps(case, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return case_dir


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
    eligible = sum(1 for case in cases if _chain_intact(case))
    lines = ["# 问题总目录", "",
             f"共 {len(cases)} 案：已定位 {counts['located']}、部分定位 {counts['partial']}、"
             f"未定位 {counts['unresolved']}。其中可进入 P2 的 {eligible} 案——只有已定位、证据链每一环"
             f"都能在本案证据里核对、并且只涉及对象卡 skill 的案卷才放行。"]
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
                    f"- [{case.get('title') or '（无标题）'}]({project}/{case.get('case_id')}/report.md)"
                    f"　`{case.get('case_id')}`　{_SEVERITY_LABEL.get(case.get('severity'), case.get('severity'))}"
                    f"　{_CAUSE_LABEL.get(case.get('cause_category'), '（未判定）')}"
                    + (f"　最终裁决：{verdicts}" if verdicts else "")
                    + (f"　涉及其他 skill（不进入 P2）：{'、'.join(other_skills(case))}"
                       if other_skills(case) else ""))
    path = out_root / "index.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _chain_intact(case: dict) -> bool:
    """located 之外，还要求每一环的引用都在本案证据里、种类相符，规则是事发版本的，且没有待补项。

    案卷涉及的会话还调用过对象卡 skill 以外的 skill 时不放行：P2 只进化对象卡上的 skill。
    """
    by_id = {item.get("id"): item for item in case.get("evidence") or [] if isinstance(item, dict)}
    if other_skills(case):
        return False

    def refs(raw, kind):
        ids = raw if isinstance(raw, list) else ([] if raw is None else [raw])
        return bool(ids) and all(i in by_id and by_id[i].get("kind") == kind for i in ids)

    root = case.get("root_cause") or {}
    if root.get("status") != "located" or root.get("missing_evidence"):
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
    return any(by_id[i].get("historical") is True for i in rules)


def p2_eligible_cases(cases_root: Path) -> List[dict]:
    """P2 素材包的唯一案卷入口：只返回根因已定位、且证据链每一环都能在本案证据里核对到的案卷。

    只认 root_cause.status 和必需证据引用，不认额外的布尔字段。
    只看最近一次 distill 写进 index.md 的案卷：材料变化后已经不在总目录里的旧案卷目录，
    即使 case.json 还写着 located，也不放行。
    """
    out = []
    try:
        index = (Path(cases_root) / "index.md").read_text(encoding="utf-8")
    except OSError:
        return out
    for match in _INDEX_LINK_RE.finditer(index):
        path = Path(cases_root) / match.group(1) / "case.json"
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if isinstance(case, dict) and _chain_intact(case):
            out.append(case)
    return sorted(out, key=_case_key)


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
