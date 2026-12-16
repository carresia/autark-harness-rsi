"""问题调查：跨会话并案（FR-D6、CON-6）与根因调查校验（FR-D2/D5/D7）。

并案：两条纠偏的证据目录里有共有的、定位到行的同一处错误产出时，才作为候选送给模型确认；
模型确认并引用这处产出才并，否则不并。只各引一条用户裁决，或两边只是选中了同一份文档，
都不算“同一个问题”。代码不可能接受的对不发请求。
模型只判断和引用，不补写证据；并案结果按实际提示词指纹缓存，与选材、分析共用当日限额。
"""
import hashlib
import json
import re
from typing import Dict, List, Optional

from collector.evidence import is_behavior_candidate

MERGE_PREFIX = "merge"
# 能支持“同一个问题”的证据种类；验收与夸赞说明的是修正之后的事，不能拿来并案
MERGE_OUTPUTS = ("error_output", "quoted_reply")
MERGE_KINDS = ("user_verdict", *MERGE_OUTPUTS, "generation_action", "skill_step", "skill_rule")
# 并案提示词：每一对候选都要问一次模型，必须小。只看裁决、错误产出的位置和动作的概要。
_VIEW_ORDER = {"user_verdict": 0, "quoted_reply": 1, "error_output": 1, "skill_step": 2,
               "generation_action": 3, "skill_rule": 4}
_VIEW_TEXT_CAP = {"user_verdict": 1_200, "quoted_reply": 600, "error_output": 600, "skill_step": 300,
                  "generation_action": 300, "skill_rule": 150}
_VIEW_DEFAULT_CAP = 300
_LOCATED_LINE_RE = re.compile(r":\d+$")      # 错误产出的定位以 “:行号” 结尾 = 已定位到行
_VIEW_TOTAL_CAP = 4_000                   # 每一侧证据目录在并案提示词里的上限（字符）
# 调查提示词：要能读到规则原文和裁决原文。收纳优先级 = 超出总量时谁先被略去（规则排在前面）。
_INVEST_ORDER = {"user_verdict": 0, "skill_rule": 1, "error_output": 2,
                 "skill_step": 3, "generation_action": 4, "historical_read_hit": 3,
                 "quoted_reply": 4, "review": 4, "write": 5, "artifact_link": 2}

MERGE_PROMPT = """你是"个人 skill 进化平台"的并案审核员。下面是两条用户纠偏各自的证据目录，每条证据有编号、类型、定位和正文节选。请判断这两条纠偏是否指向同一个问题。

【判定规则】
- same_problem：两条纠偏针对同一个错误产出或同一个错误行为才为 true。只是出自同一个会话、触碰同一批文档、提到同一个模块，但说的不是同一个错，不算。
- evidence_ids：支持"同一个问题"的证据编号，必须逐字来自下面的目录。其中必须至少有一条是两边目录里都出现、并且定位到行的错误产出（文件的 error_output 或会话中被双方纠正的同一段 quoted_reply）——同一个编号在甲乙两边的目录里都有才算。只各引一条用户裁决，或者两边只是选中了同一份文档，都不算。拿不出这样的证据就不要并案。
- reason：一两句话说明依据。

【甲方证据目录】
{a}

【乙方证据目录】
{b}

【输出】只输出一个 JSON 对象，不要任何其他文字：
{{"same_problem": bool, "evidence_ids": ["E-…"], "reason": "…"}}"""


def _parse_json_object(raw) -> Optional[dict]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    try:
        obj = json.loads(text.strip())
    except (json.JSONDecodeError, ValueError, AttributeError):
        return None
    return obj if isinstance(obj, dict) else None


def _chat_json(prefix: str, prompt: str, client, cache, usage, token_limit: int,
               stats, stat: str) -> Optional[dict]:
    """一次带缓存的模型调用。缓存键 = 用途前缀 + 实际提示词指纹；缓存命中不计入、也不受当日限额拦截。
    返回 None 表示未发出请求（超限）或回答不是 JSON 对象——调用方按“没有结论”处理，不抛异常。"""
    key = f"{prefix}:{hashlib.md5(prompt.encode('utf-8')).hexdigest()}"
    cached = cache.get(key) if cache is not None else None
    if cached is not None:
        if stats is not None:
            stats[f"{stat}_cache_hits"] = stats.get(f"{stat}_cache_hits", 0) + 1
        return cached
    if usage is not None and usage.tokens_today() >= token_limit:
        return None
    if stats is not None:
        stats[f"{stat}_calls"] = stats.get(f"{stat}_calls", 0) + 1
    try:
        resp = _parse_json_object(client.chat([{"role": "user", "content": prompt}]))
    except Exception:  # noqa: BLE001  单次调用失败不致命，按没有结论处理
        resp = None
    if resp is not None and cache is not None:
        cache.put(key, resp)
    return resp


_CONTENT_EXCERPT = 1_200                 # 调查视图里 Write 入参 content 的节选长度


def _view(items: List[dict], caps: Dict[str, int], total_cap: int, merge: bool = False) -> str:
    """提示词里的证据目录：每条一行“[编号] 类型 定位”，下面是正文节选。

    merge=True（并案用）：按类型排优先级（裁决、错误产出在前），只留能支持并案的种类，
    不收还没核实的“行为候选”；同一行的“生成动作”和“错误行为候选”正文相同，只列一次。
    merge=False（调查用）：保持目录顺序，所有种类都列；生成动作另带工具入参 content 节选。
    总量超上限时按优先级略去（裁决、规则最优先；生成动作从离质疑最近的往前收）。
    """
    order = _VIEW_ORDER if merge else _INVEST_ORDER
    seq = [(n, item) for n, item in enumerate(items or [])
           if not merge or (item.get("kind") in MERGE_KINDS and not is_behavior_candidate(item))]
    # 第一遍按优先级决定收哪些（生成动作从离质疑最近的往前收），第二遍按显示顺序渲染
    def location(item):
        locator = item.get("locator")
        if item.get("kind") == "historical_read_hit" and item.get("path"):
            return f"{locator} · {item['path']}（文档行 {item.get('document_line') or '未知'}）"
        return locator

    included, used = [], 0
    for n, item in sorted(seq, key=lambda t: (order.get(t[1].get("kind"), 99),
                                              -t[0] if t[1].get("kind") == "generation_action" else t[0])):
        text = (item.get("text") or "").strip()
        size = len(text[:caps.get(item.get("kind"), _VIEW_DEFAULT_CAP)])
        if not merge and item.get("kind") == "generation_action":
            content = (item.get("input") or {}).get("content")
            size += _CONTENT_EXCERPT if isinstance(content, str) and content.strip() else 0
        if included and used + size + len(str(location(item))) + 60 > total_cap:
            continue
        included.append((n, item))
        used += size + len(str(location(item))) + 60
    if merge:
        included.sort(key=lambda t: (order.get(t[1].get("kind"), 99), t[0]))
    # “正文相同”只存在于行为候选（error_output）和它同一行的生成动作之间。同一行的助手文本
    # （skill 步骤）与工具调用正文并不相同，不能当成重复项丢掉或改写。
    lines, candidates = [], {}
    for _, item in included:              # 收哪些已在第一遍定好，这里不再按总量截断
        kind, locator = item.get("kind"), location(item)
        text = (item.get("text") or "").strip()
        if is_behavior_candidate(item):
            candidates[locator] = item.get("id")
        elif kind == "generation_action" and locator in candidates:
            text = f"（正文与 {candidates[locator]} 相同）"
        cap = caps.get(kind, _VIEW_DEFAULT_CAP)
        if len(text) > cap:
            text = text[:cap] + f"…（节选，全文 {len(text)} 字符）"
        extra = ""
        if not merge and kind == "generation_action":
            content = (item.get("input") or {}).get("content")
            if isinstance(content, str) and content.strip():
                extra = "工具入参 content 节选：" + (
                    content if len(content) <= _CONTENT_EXCERPT
                    else content[:_CONTENT_EXCERPT] + f"…（全文 {len(content)} 字符）") + "\n"
        lines.append(f"[{item.get('id')}] {kind} {locator}\n{text}\n{extra}")
    return "\n".join(lines) or "（无证据）"


def _merge_view(items: List[dict]) -> str:
    return _view(items, _VIEW_TEXT_CAP, _VIEW_TOTAL_CAP, merge=True)


def _merge_prompt(view_a: str, view_b: str) -> str:
    return MERGE_PROMPT.format(a=view_a, b=view_b)


def _accepted_ids(resp: Optional[dict], ids_a: set, ids_b: set, kinds: Dict[str, str],
                  unlocated: set) -> Optional[List[str]]:
    """模型说“同一个问题”时，核对它引的证据：编号必须存在、种类能支持并案。

    能证明“同一个问题”的只有一种：两边目录里都有、并且定位到行的同一处错误产出（同一个编号）。
    - 没定位到行的“错误产出”不算：它只是一份被选中的候选文档，或一个还没核实的行为候选，
      两边都有它只说明触碰了同一批文档（FR-D6）。
    - 只各引一条用户裁决也不算：那是模型对主题相近的判断。2026-12-04 真实运行里，模型凭这种
      理由把 7 个会话的 19 条纠偏并成了一案。
    """
    if not isinstance(resp, dict) or resp.get("same_problem") is not True:
        return None
    asked = resp.get("evidence_ids")
    asked = [i for i in asked if isinstance(i, str)] if isinstance(asked, list) else []
    valid = [i for i in dict.fromkeys(asked)
             if (i in ids_a or i in ids_b) and kinds.get(i) in MERGE_KINDS and i not in unlocated]
    if not any(kinds.get(i) in MERGE_OUTPUTS and i in ids_a and i in ids_b for i in valid):
        return None
    if not (set(valid) & ids_a and set(valid) & ids_b):
        return None
    return valid


def _order_key(prop: dict, info: Dict[str, dict]):
    pkt = info.get(prop.get("hash")) or {}
    return (str(prop.get("ts") or pkt.get("ts") or ""), str(prop.get("session_id") or ""),
            prop.get("line_no") or pkt.get("line_no") or 0, str(prop.get("hash")))


def group_same_problem(proposals: List[dict], packets: List[dict], graph: dict,
                       evidence_by_hash: Dict[str, List[dict]], client, cache, usage,
                       token_limit: int = 5_000_000, stats=None) -> List[dict]:
    """把纠偏按“是不是同一个问题”分组（FR-D6）。

    - 只有 established（acknowledged ∧ is_defect）的纠偏各自立为一组的种子；没立案的纠偏只能并入已有的组。
    - 候选：两条纠偏的证据目录里有共有的、定位到行的同一处错误产出。代码只接受这一种“同一个问题”的
      证明，所以没有共有产出的对根本不问模型（stats["merge_skipped"] 记录这种对数）。
    - 每一对候选都要模型确认并引用这处产出才并；确认过的成员可以继续带出新的候选，但下一跳单独确认。
    - 被否决的一对只问一次。
    graph（显式引用会话编号、共享产物阶段路径的候选图）保留在签名里：在这种证明规则下它不改变结果。
    每组返回 seed_hash、proposal_hashes、session_ids、severities、edges、merge_evidence_ids。
    """
    info = {p.get("hash"): p for p in packets or []}
    order = sorted(proposals or [], key=lambda p: _order_key(p, info))
    # 上下文里出现过同一段话不足以并案。两条纠偏都须用它作为立案依据。
    cited = {p["hash"]: {e["id"] for e in p.get("tracking_basis", [])} for p in order}
    entries = {p["hash"]: p.get("entry") or p for p in order}
    views = {}
    kinds: Dict[str, str] = {}
    unlocated: set = set()
    ids_by_hash: Dict[str, set] = {}
    located_outputs: Dict[str, set] = {}
    for h, items in (evidence_by_hash or {}).items():
        entry = entries.get(h, {})
        # 并案只判断当时纠正的错误。后续同意、修订和执行仍保留在完整调查目录。
        if entry.get("session_id") and type(entry.get("line_no")) is int:
            items = [e for e in items if not (
                e.get("session_id") == entry["session_id"] and type(e.get("line_no")) is int
                and e["line_no"] > entry["line_no"])]
        items = [e for e in items if e.get("kind") != "quoted_reply" or (
            e.get("id") in cited.get(h, set()) and e.get("session_id")
            and type(e.get("line_no")) is int and e["line_no"] > 0 and e.get("text"))]
        views[h] = _merge_view(items)
        ids_by_hash[h] = {item.get("id") for item in items if f"[{item.get('id')}]" in views[h]}
        for item in items:
            kinds[item.get("id")] = item.get("kind")
            if (item.get("kind") == "error_output" and item.get("line") is None
                    and not _LOCATED_LINE_RE.search(str(item.get("locator") or ""))):
                unlocated.add(item.get("id"))
        located_outputs[h] = {i for i in ids_by_hash[h]
                              if kinds.get(i) in MERGE_OUTPUTS and i not in unlocated}

    def shares(h1: str, h2: str) -> bool:
        # 不用整句共享的证据重新合并已经拆开的独立问题。
        if info.get(h1, {}).get("focus") or info.get(h2, {}).get("focus"):
            return False
        return bool(located_outputs.get(h1) and located_outputs.get(h2)
                    and located_outputs[h1] & located_outputs[h2])

    def confirm(h1: str, h2: str) -> Optional[dict]:
        a, b = sorted((h1, h2))
        resp = _chat_json(MERGE_PREFIX, _merge_prompt(views[a], views[b]), client, cache,
                          usage, token_limit, stats, MERGE_PREFIX)
        ids = _accepted_ids(resp, ids_by_hash[a], ids_by_hash[b], kinds, unlocated)
        if ids is None:
            return None
        return {"a": a, "b": b, "evidence_ids": ids, "reason": str(resp.get("reason") or "")}

    groups: List[dict] = []
    owner: Dict[str, dict] = {}
    tried: set = set()                    # 问过模型的（成员, 候选）对，按排序后的编号记
    skipped: set = set()                  # 没有共有定位产出、没问就跳过的候选对
    for seed in [p for p in order if p.get("established")]:
        if seed["hash"] in owner:
            continue
        group = {"seed_hash": seed["hash"], "proposal_hashes": [seed["hash"]],
                 "session_ids": [seed["session_id"]], "severities": [seed.get("severity")],
                 "edges": [], "merge_evidence_ids": []}
        groups.append(group)
        owner[seed["hash"]] = group
        todo = [seed]
        while todo:
            cur = todo.pop(0)
            for cand in order:
                h = cand["hash"]
                if h == cur["hash"] or h in owner:
                    continue
                if not shares(cur["hash"], h):
                    skipped.add(tuple(sorted((cur["hash"], h))))
                    continue
                for member in list(group["proposal_hashes"]):
                    pair = tuple(sorted((member, h)))
                    if pair in tried or not shares(member, h):
                        continue
                    tried.add(pair)
                    edge = confirm(member, h)
                    if edge is None:
                        continue
                    group["proposal_hashes"].append(h)
                    if cand["session_id"] not in group["session_ids"]:
                        group["session_ids"].append(cand["session_id"])
                    group["severities"].append(cand.get("severity"))
                    group["edges"].append(edge)
                    for i in edge["evidence_ids"]:
                        if i not in group["merge_evidence_ids"]:
                            group["merge_evidence_ids"].append(i)
                    owner[h] = group
                    todo.append(cand)
                    break
    if stats is not None:
        stats["merge_skipped"] = len(skipped)
    return groups


# ---------------------------------------------------------------------------
# 根因调查
# ---------------------------------------------------------------------------

INVESTIGATION_PREFIX = "investigation"
STATUSES = ("located", "partial", "unresolved")
_STATUS_RANK = {"unresolved": 0, "partial": 1, "located": 2}
_SEVERITY_ORDER = {"severe": 0, "high": 1, "normal": 2}
CAUSE_CATEGORIES = ("wrong_rule", "conflicting_or_ambiguous_rule", "missing_constraint", "not_followed")
# 根因链的四个环节：(root_cause 字段, 要求的证据种类, 缺这一环时补证清单里写什么)
_CHAIN = (
    ("output_evidence_ids", "error_output",
     "缺少错误产出或错误行为的证据（产物没有定位到行，或快照里没有对应文件）"),
    ("action_evidence_ids", "generation_action",
     "缺少生成动作证据（质疑之前没有找到写文件或执行命令的记录）"),
    ("step_evidence_id", "skill_step", "缺少 skill 执行步骤证据"),
    ("rule_evidence_ids", "skill_rule", "缺少事发版本 skill 规则证据"),
)
_INVEST_TEXT_CAP = {"user_verdict": 4_000, "error_output": 3_000, "generation_action": 800,
                    "skill_step": 1_500, "skill_rule": 40_000,
                    "acceptance": 500, "positive_feedback": 500}
_INVEST_TOTAL_CAP = 150_000

INVESTIGATION_PROMPT = """你是"个人 skill 进化平台"的根因调查员。下面是一个问题的证据目录，每条证据有编号、类型、定位和正文。请沿“最终有效的用户裁决 → 错误产出或行为 → 生成动作 → skill 执行步骤 → 当时版本的具体规则或缺失的约束”逐环引用证据编号，写出根因调查结果。

【规则】
- 只引用下面给出的证据编号。不要自己写用户引文、文件路径或行号——要指出位置就引用对应的证据编号。
- final_verdict_evidence_ids：最终仍然有效的用户裁决（类型 user_verdict）。被用户后来的裁决推翻的早期决定不要放进来。
- superseded_verdicts：被推翻的裁决。每一项 {{"evidence_id": 被取代的裁决, "superseded_by": 取代它的裁决}}，两者都必须是 user_verdict，且取代者晚于被取代者。
- cause_category 四选一：wrong_rule（规则本身错误）、conflicting_or_ambiguous_rule（规则冲突或歧义）、missing_constraint（缺少必要约束）、not_followed（规则正确但没有执行）。
- root_cause.status：located（根因证据链每一环都有可核对引用，因果说明与证据一致）、partial（链条不完整）、unresolved（只能确认用户裁决和错误产出或行为）。拿不准就往低里报。
- 认定 missing_constraint 时：必须引用检查过的规则（rule_evidence_ids）和执行步骤（step_evidence_id），并在 explanation 或 missing_evidence 里用证据编号写明本应覆盖该约束的步骤。
- 没有证据的环节写进 missing_evidence，不要推测补齐。
- 标着“质疑之前的生成动作（没有产物文档可定位）”的错误产出只是候选：它是不是错误行为由你判断，不是就不要引用。
- timeline_evidence_ids：调查经过里要列的事件（关键行为、产出、用户裁决和后续回应）。规则不是事件，不要放进来。
- 调整方向：用户明确要求以最终有效裁决原文为准，不用你改写；你只写 inferred_adjustments（模型推断出的调整建议）。

【证据目录】
{catalog}

【输出】只输出一个 JSON 对象，不要任何其他文字：
{{"title": "…", "problem": "…", "cause_category": "wrong_rule",
 "final_verdict_evidence_ids": ["E-…"],
 "superseded_verdicts": [{{"evidence_id": "E-…", "superseded_by": "E-…"}}],
 "root_cause": {{"status": "located", "output_evidence_ids": ["E-…"], "action_evidence_ids": ["E-…"],
                 "step_evidence_id": "E-…", "rule_evidence_ids": ["E-…"], "explanation": "…", "missing_evidence": ["…"]}},
 "inferred_adjustments": ["…"],
 "timeline_evidence_ids": ["E-…"]}}"""


def render_archive_context(items):
    return _view(items, _INVEST_TEXT_CAP, _VIEW_TOTAL_CAP)


def render_investigation_prompt(catalog: List[dict]) -> str:
    return INVESTIGATION_PROMPT.format(
        catalog=_view(catalog, _INVEST_TEXT_CAP, _INVEST_TOTAL_CAP))


def _time_key(item: dict):
    return (str(item.get("ts") or ""), str(item.get("session_id") or ""), item.get("line_no") or 0)


def _refs(raw, kind: Optional[str], by_id: Dict[str, dict], problems: List[str], label: str,
          twin: Optional[Dict[str, str]] = None) -> List[str]:
    """模型引用的证据编号 → 目录里真实存在、种类相符的编号；其余丢弃并记下原因。

    twin：同一次工具调用在目录里有两个编号（“行为候选”和“生成动作”，定位相同）。模型引了其中
    一个而字段要的是另一个时，按同一定位的那个算——它们指的是同一次调用，不是引错了证据。
    """
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raw = []
    kept: List[str] = []
    for i in raw:
        item = by_id.get(i) if isinstance(i, str) else None
        if item is not None and kind is not None and item.get("kind") != kind and twin:
            other = twin.get(i)
            if other in by_id and by_id[other].get("kind") == kind:
                item, i = by_id[other], other
        if item is not None and (kind is None or item.get("kind") == kind):
            if i not in kept:
                kept.append(i)
        else:
            shown = i if isinstance(i, str) else type(i).__name__
            problems.append(f"{label}引用了无效证据编号 {shown}（目录里没有，或种类不符）")
    return kept


def _strings(raw) -> List[str]:
    if isinstance(raw, str):
        return [raw]
    return [x for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []


def verified_rule_correspondence(pair, by_id, rule_ids):
    """回读两处引文；两处是否证明同一致错条件由独立因果审核判断。"""
    if not isinstance(pair, dict) or not isinstance(pair.get("condition"), str) or not pair["condition"].strip():
        return None
    for key in ("incident", "current"):
        ref = pair.get(key)
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str):
            return None
        item = by_id.get(ref["id"])
        if not item or not isinstance(ref.get("quote"), str) or not ref["quote"].strip():
            return None
        if key == "current":
            if ref["id"] not in rule_ids or item.get("source") != "现行规则" or not item.get("path"):
                return None
        elif item.get("source") != "归档会话" or not item.get("session_id") or not item.get("line_no"):
            return None
        rows = item["text"].splitlines()
        n = ref.get("line")
        if type(n) is not int or not 1 <= n <= len(rows) or ref["quote"] not in rows[n-1]:
            return None
    return pair


def validate_investigation(response, catalog: List[dict], fingerprint: dict) -> dict:
    """把模型的调查结果规范化成固定结构，并由代码限定 root_cause.status（FR-D7）。

    模型负责判断根因和起草；代码负责：
    - 核对每个证据编号（存在、种类相符），无效的丢弃并记进补证清单；同一行的孪生编号按字段要求的种类解析；
    - 核对裁决取代关系（取代者必须晚于被取代者），被取代的裁决不进入最终有效裁决；
    - 按时间戳和同会话行号排时间线；
    - 检查根因链是否每一环都有可核对引用、规则是否事发版本、缺少约束是否有步骤和检查范围。
    模型可以把状态往低里报，代码不会替它升级；代码发现缺环或引用错误时一律降级。模型报“已定位”却
    同时列出缺失的证据时，也按部分定位算。
    约定：只有 status == located 的案卷 missing_evidence 一定为空——报告、总目录和 P2 入口据此保持一致。
    """
    by_id = {item.get("id"): item for item in catalog or []}
    resp = response if isinstance(response, dict) else {}
    root = resp.get("root_cause") if isinstance(resp.get("root_cause"), dict) else {}
    fp = fingerprint if isinstance(fingerprint, dict) else {}
    problems: List[str] = []          # 引用错误
    gaps: List[str] = []              # 缺环

    # 同一行的“行为候选”（error_output）与“生成动作”（generation_action）互为孪生编号
    action_at = {item.get("locator"): item.get("id") for item in catalog or []
                 if item.get("kind") == "generation_action"}
    twin: Dict[str, str] = {}
    for item in catalog or []:
        if is_behavior_candidate(item) and item.get("locator") in action_at:
            twin[item.get("id")] = action_at[item.get("locator")]
            twin[action_at[item.get("locator")]] = item.get("id")

    # 1. 用户裁决与取代关系
    final = _refs(resp.get("final_verdict_evidence_ids"), "user_verdict", by_id, problems, "最终裁决")
    superseded, bad = [], []
    raw_pairs = resp.get("superseded_verdicts")
    for entry in (raw_pairs if isinstance(raw_pairs, list) else []):
        pair = entry if isinstance(entry, dict) else {}
        e, s = pair.get("evidence_id"), pair.get("superseded_by")
        ok = (isinstance(e, str) and isinstance(s, str) and e in by_id and s in by_id and e != s
              and by_id[e].get("kind") == "user_verdict" and by_id[s].get("kind") == "user_verdict"
              and _time_key(by_id[e]) < _time_key(by_id[s]))
        if ok:
            if {"evidence_id": e, "superseded_by": s} not in superseded:
                superseded.append({"evidence_id": e, "superseded_by": s})
        else:
            bad.append(entry)
    if bad:
        problems.append("裁决取代关系无效（编号不是用户裁决，或取代者不晚于被取代者）："
                        + json.dumps(bad, ensure_ascii=False, default=str)[:300])
    superseded_ids = {p["evidence_id"] for p in superseded}
    final = [i for i in final if i not in superseded_ids]
    for p in superseded:
        if p["superseded_by"] not in final and p["superseded_by"] not in superseded_ids:
            final.append(p["superseded_by"])

    # 2. 根因链四环的引用
    chain: Dict[str, object] = {}
    for field, kind, gap_text in _CHAIN:
        kept = _refs(root.get(field), kind, by_id, problems, "根因链", twin)
        chain[field] = (kept[0] if kept else None) if field == "step_evidence_id" else kept
        if not kept:
            gaps.append(gap_text)
    step = chain["step_evidence_id"]
    historical_rules = [i for i in chain["rule_evidence_ids"]
                        if by_id[i].get("historical") is True]
    correspondence = verified_rule_correspondence(root.get("rule_correspondence"), by_id, chain["rule_evidence_ids"])
    verified = set(historical_rules)
    if correspondence:
        verified.add(correspondence["current"]["id"])
    if set(chain["rule_evidence_ids"]) - verified:
        gaps.append("规则证据不是事发版本的内容，不能用来定位根因"
                    + ("（只有当前文件指纹，拿不到事发版本的规则内容）" if fp.get("tier") == 3 else ""))

    # 3. 根因类别、“缺少约束”的额外要求、模型列出的缺失项
    category = resp.get("cause_category") if resp.get("cause_category") in CAUSE_CATEGORIES else None
    if category is None:
        gaps.append("根因类别缺失，或不在四类之内（规则本身错误 / 规则冲突或歧义 / 缺少必要约束 / 规则正确但没有执行）")
    explanation = root.get("explanation") if isinstance(root.get("explanation"), str) else ""
    model_missing = _strings(root.get("missing_evidence"))
    # 认定“缺少约束”时，允许在 missing_evidence 里用步骤编号记下“本应覆盖该约束的步骤”——那是对缺失
    # 约束的记录，不是缺环：并入因果说明，不留在补证清单里。
    step_notes = [x for x in model_missing
                  if category == "missing_constraint" and step and step in x]
    blocking_missing = [x for x in model_missing if x not in step_notes]
    if step_notes:
        explanation = (explanation + "\n" if explanation else "") + "\n".join(step_notes)
    if category == "missing_constraint" and step and step not in explanation:
        gaps.append(f"认定缺少约束，但没有用证据编号写明本应覆盖该约束的步骤（应引用 {step}）")
    model = root.get("status") if root.get("status") in STATUSES else None
    notes: List[str] = []
    if blocking_missing and model == "located":
        # 列出了缺失项就说明链条不完整：模型报了已定位也按部分定位，并说明是降过级的。
        # 模型如实报低档时只留它列出的缺项，不多加一句。
        notes.append("模型报了已定位，但同时又列出缺失的证据；按部分定位处理。它列出的缺失项：")

    # 4. 时间线：先核对编号再定状态——时间线里的无效引用同样要让状态降级
    timeline = [i for i in _refs(resp.get("timeline_evidence_ids"), None, by_id, problems, "时间线")
                if by_id[i].get("kind") != "skill_rule"]

    # 5. 状态：代码按链条完整度封顶，再与模型给出的状态取低者
    complete = (bool(final) and all(chain[field] for field, _, _ in _CHAIN)
                and bool(historical_rules or correspondence) and not gaps and not blocking_missing)
    if not final or not (chain["action_evidence_ids"] or step or chain["rule_evidence_ids"]):
        code = "unresolved"           # 只能确认用户裁决（和错误产出或行为）
    else:
        code = "located" if complete and not problems else "partial"
    cap = _STATUS_RANK[model] if model else _STATUS_RANK["partial"]     # 模型没报状态不等于已定位
    status = next(name for name, rank in _STATUS_RANK.items()
                  if rank == min(_STATUS_RANK[code], cap))

    # 6. 时间线补全与排序：调查经过必须覆盖根因链上的事件和全部用户裁决（含被取代的）。
    #    规则不是事件，不进时间线；没有时间戳的（快照文档）排在后面。
    chain_events = (final + [p["evidence_id"] for p in superseded]
                    + chain["output_evidence_ids"] + chain["action_evidence_ids"]
                    + ([step] if step else []))
    for i in chain_events:
        if i not in timeline:
            timeline.append(i)
    position = {item.get("id"): n for n, item in enumerate(catalog or [])}
    timeline.sort(key=lambda i: (0, _time_key(by_id[i]), i) if by_id[i].get("ts")
                  else (1, position.get(i, 0), i))

    missing: List[str] = []
    for text in notes + blocking_missing + problems + gaps:
        if text not in missing:
            missing.append(text)
    return {
        "title": resp.get("title") if isinstance(resp.get("title"), str) else "",
        "problem": resp.get("problem") if isinstance(resp.get("problem"), str) else "",
        "cause_category": category,
        "final_verdict_evidence_ids": final,
        "superseded_verdicts": superseded,
        "timeline_evidence_ids": timeline,
        "root_cause": {
            "status": status,
            "output_evidence_ids": chain["output_evidence_ids"],
            "action_evidence_ids": chain["action_evidence_ids"],
            "step_evidence_id": step,
            "rule_evidence_ids": chain["rule_evidence_ids"],
            **({"rule_correspondence": correspondence, "historical_note": "事发版本未核实"} if correspondence else {}),
            "explanation": explanation,
            "missing_evidence": missing,
        },
        "inferred_adjustments": _strings(resp.get("inferred_adjustments")),
        "status_sources": {"model": model, "code": code},
    }


def render_search_plan_prompt(subjects, catalog):
    """Show the investigator the question, verified leads and available archive scopes."""
    groups = {}
    for item in catalog:
        groups.setdefault(item["kind"], []).append(item)
    kinds = ("entry", "user_verdict", "anchor", "artifact_link", "error_output", "generation_action",
             "historical_read_hit", "review", "skill_step", "skill_rule", "rule")
    preview = "\n".join(_view(groups[k], {k: 650}, 1800) for k in kinds if k in groups)
    scope = {"sessions": sorted({e["session_id"] for e in catalog if e.get("session_id")}),
             "skills": sorted({e["skill"] for e in catalog if e.get("skill")})}
    return """你负责 P1 归档调查的查档计划。本次只决定下一步查什么，调查结论由下一次调用给出。
以用户原话及候选所指的具体决定为范围。区分用户提问、助手解释、实际写入、评审意见和后来生效的裁决。
检查关键链条：当时的上游要求、发生分歧的决定、谁作出或确认、哪个动作写入、适用哪版规则。
下列材料是目录节选。缺少引文不能证明归档里没有；认定某项要求缺失，需先在适用范围查过。
对每个影响判断的缺口，选能区分两种具体解释的检索。purpose 写明待核事实，以及哪种结果会改变判断。
沿现有证据里的产物引用、字段名、用户措辞或评审用语取词。E- 开头的证据编号只供引用，
不得放入检索词或正则。已知会话时选 session 和具体行段；查规则时用列出的 skill 名。
terms 是“任一词命中”。不要用“skill”“写入”等通用词搜全归档，不要排列同一查询的近义变体。
范围只选 requirements、artifacts、reviews、skill、session、sessions。仅线索确实跨会话时用 sessions。
每项给 scope、purpose、basis_ids，另给 terms 或 regex；指定会话行段时可省检索词。
scope 为 session 时给 session_id；为 skill 时给 skill。依据只引用下方真实编号。
artifacts、session、sessions、reviews 可加 history=true 检索授权目录历史采集版本，快照仅证明采集时内容。
只输出一个 JSON 对象，有待查项时形如 {"searches":[{"scope":"…","terms":["…"],"purpose":"…","basis_ids":["…"]}]}。
已有充分证据，或缺口无法用现有归档解决时，输出 {"searches":[],"reason":"给出已有证据编号或指出无法取得的材料"}。
这里不输出 root_cause、时间线或最终报告。
【本案入口与调查对象】\n""" + json.dumps(subjects, ensure_ascii=False) + "\n【已有定位】\n" + json.dumps(
        scope, ensure_ascii=False) + "\n【证据节选】\n" + preview


def investigate_group(group: dict, catalog: List[dict], fingerprint: dict, client, cache, usage,
                      token_limit: int = 5_000_000, stats=None, search_archive=None, subjects=(), fact_context=None) -> dict:
    """对一个问题的证据目录做一次根因调查并校验。结果另含组内最高 severity，供严重问题通知使用。

    调用没发出去（超当日限额）或失败时，返回未定位的调查结果，补证清单里写明原因，不抛异常。
    """
    receipts, found = [], []
    followup = None
    if search_archive:
        plan_prompt = render_search_plan_prompt(subjects, catalog)
        plan = _chat_json("investigation-search", plan_prompt, client, cache, usage, token_limit, stats,
                          INVESTIGATION_PREFIX)
        if plan is not None and not isinstance(plan.get("searches"), list):
            plan = _chat_json("investigation-search", plan_prompt +
                              "\n上一份回答缺少 searches 数组。本次只返回查档计划，材料不足时说明要查的范围与原词。",
                              client, cache, usage, token_limit, stats, INVESTIGATION_PREFIX)
        searches = (plan or {}).get("searches")
        if isinstance(searches, list) and searches:
            found, receipts = search_archive(searches)
        prior = {e["id"] for e in catalog}
        added = [e for e in found if e["id"] not in prior]
        catalog.extend(added)
        followup = {"requests": searches, "results": receipts, "added_evidence_ids": [e["id"] for e in added],
                    "reason": (plan or {}).get("reason") or
                              ("未收到有效查档计划" if not isinstance(searches, list) else "")}
    if fact_context is None:
        prompt = render_investigation_prompt(catalog)
    else:
        from .production_report import approved_context, _empty_context
        prompt = """你是根因调查员。基于已审单项裁决和事实，对照错误产出或行为、生成动作、执行步骤及事发规则，核实因果与其他可能解释。
只用证据目录原 id 引用根因链。不得把同一原话中已取代或未确定的要求当作授权。逐条核对规则版本。无法定位时说明具体缺环。
cause_category 从 wrong_rule、conflicting_or_ambiguous_rule、missing_constraint、not_followed 中选择，无法确定填 null。
只返回一个 JSON 对象。status 取 located、partial、unresolved。explanation 说明原因和替代解释的排查依据。模板如下
{"title":"…","problem":"…","cause_category":null,"root_cause":{"status":"unresolved","output_evidence_ids":[],"action_evidence_ids":[],"step_evidence_id":null,"rule_evidence_ids":[],"explanation":"","missing_evidence":[]},"new_facts":[]}
【证据目录】
""" + "\n".join(f"[{e['id']}] {e['kind']} {e['证据编号']}" for e in fact_context["audit"]["evidence"] if not _empty_context(e))
    if subjects:
        prompt += "\n【本案入口与调查对象】\n" + json.dumps(subjects, ensure_ascii=False)
    if followup is not None:
        summaries = [{k: v for k, v in log.items() if k != "evidence_ids"} for log in receipts]
        prompt += ("\n【补查执行结果】\n" + json.dumps({"reason": followup["reason"], "queries": summaries},
                    ensure_ascii=False) + "\n【补查命中原文】\n" + render_archive_context(found) +
                   "\n现在给最终调查结果。逐项说明哪些出处支持判断。用户问句不能直接当作已生效裁决；"
                   "零命中只适用于实际完整读取的范围。部分读取、范围不可用、版本未核实，须保留相应缺口。")
    if fact_context is not None:
        prompt += ("\n新增事实须列在 new_facts 数组，每项用 判断、引用、性质 和联合撰写相同的坐标，供独立事实审核。每条标注 execution_stage（无关、意图、尝试、成功、内容变更）。成功或内容变更须用 execution_evidence 给出所引用的成功回执短编号，内容变更须另列 changed_artifacts 精确路径及正文依据。事发版本未核实时，可提供 root_cause.rule_correspondence。condition 解释致错条件"
                   "与因果关系，incident 和 current 分别引用事发日志和现行规则，各给 id、正文行 line、原话 quote。")
        prompt += "\n【已审核事实及依据】\n" + json.dumps(approved_context(fact_context["audit"]), ensure_ascii=False)
        prompt += "\n【补查执行结果】\n" + json.dumps(fact_context["followup"], ensure_ascii=False)
    resp = _chat_json(INVESTIGATION_PREFIX, prompt, client, cache, usage, token_limit, stats, INVESTIGATION_PREFIX)
    if fact_context is not None and (resp is None or not isinstance(resp.get("root_cause"), dict)):
        return {"stopped": "根因撰写未取得有效回包或额度已耗尽"}
    if fact_context is not None and resp is not None:
        approved = fact_context["audit"]["answer"]
        effective = {r["evidence_id"] for r in approved["verdicts"] if r["state"] == "有效"}
        # 只有独立审核通过的用户陈述才用作有效裁决。逐项取代关系另存于案卷。
        for item in catalog:
            if item["id"] in effective and item["kind"] == "user_statement":
                item["kind"] = "user_verdict"
        resp = dict(resp, final_verdict_evidence_ids=sorted(effective), superseded_verdicts=[],
                    timeline_evidence_ids=[r["evidence_id"] for r in approved["timeline"]])
    result = validate_investigation(resp, catalog, fingerprint)
    if fact_context is not None:
        result["final_decision_ids"] = [r["decision_id"] for r in approved["verdicts"] if r["state"] == "有效"]
    if resp and "new_facts" in resp:
        result["new_facts"] = resp["new_facts"]
    if followup is not None:
        result["followup"] = followup
    known = [s for s in (group.get("severities") if isinstance(group, dict) else None) or []
             if s in _SEVERITY_ORDER]
    result["severity"] = min(known, key=_SEVERITY_ORDER.get, default="normal")
    for key in ("session_ids", "proposal_hashes", "edges", "merge_evidence_ids"):
        result[key] = list((group.get(key) if isinstance(group, dict) else None) or [])
    if resp is None:
        result["root_cause"]["missing_evidence"].insert(
            0, "根因调查没有执行（当日限额已满，或模型调用失败、回答不是 JSON）")
    return result
