"""问题调查：跨会话并案（FR-D6、CON-6）与根因调查校验（FR-D2/D5/D7）。

并案：候选关联（显式引用会话编号、共享产物阶段路径）和“同一个会话”只负责召回；
每一条边都由模型对照两边的证据目录确认，代码核对所引证据编号确实来自两侧，否则不并。
模型只判断和引用，不补写证据；并案结果按实际提示词指纹缓存，与选材、分析共用当日限额。
"""
import hashlib
import json
import re
from typing import Dict, List, Optional

from collector.stitch import candidate_edges

MERGE_PREFIX = "merge"
# 能支持“同一个问题”的证据种类；验收与夸赞说明的是修正之后的事，不能拿来并案
MERGE_KINDS = ("user_verdict", "error_output", "generation_action", "skill_step", "skill_rule")
_VIEW_ORDER = {"user_verdict": 0, "error_output": 1, "skill_step": 2,
               "generation_action": 3, "skill_rule": 4}
_VIEW_TEXT_CAP = {"skill_rule": 300}      # 规则正文只留开头：并案看的是裁决与错误产出
_VIEW_DEFAULT_CAP = 1_200
_VIEW_TOTAL_CAP = 16_000                  # 每一侧证据目录在提示词里的上限（字符）

MERGE_PROMPT = """你是"个人 skill 进化平台"的并案审核员。下面是两条用户纠偏各自的证据目录，每条证据有编号、类型、定位和正文节选。请判断这两条纠偏是否指向同一个问题。

【判定规则】
- same_problem：两条纠偏针对同一个错误产出或同一个错误行为才为 true。只是出自同一个会话、触碰同一批文档、提到同一个模块，但说的不是同一个错，不算。
- evidence_ids：支持"同一个问题"的证据编号，必须逐字来自下面的目录。至少一条来自甲方，至少一条来自乙方；同一个编号两边都出现时，两边都算。拿不出这样的证据就不要并案。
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


def _merge_view(items: List[dict]) -> str:
    """并案提示词里的证据目录：编号、类型、定位、正文节选。

    按类型排优先级（裁决、错误产出在前），总量超过上限时略去排在后面的。
    同一行的“生成动作”和“错误行为候选”正文相同，只列一次。
    """
    ordered = sorted(enumerate(items or []),
                     key=lambda t: (_VIEW_ORDER.get(t[1].get("kind"), 99), t[0]))
    lines, used, seen_locators = [], 0, set()
    for _, item in ordered:
        kind = item.get("kind")
        locator = item.get("locator")
        if kind not in MERGE_KINDS:
            continue
        if kind == "generation_action" and locator in seen_locators:
            continue
        seen_locators.add(locator)
        text = (item.get("text") or "").strip()
        cap = _VIEW_TEXT_CAP.get(kind, _VIEW_DEFAULT_CAP)
        if len(text) > cap:
            text = text[:cap] + f"…（节选，全文 {len(text)} 字符）"
        block = f"[{item.get('id')}] {kind} {locator}\n{text}\n"
        if lines and used + len(block) > _VIEW_TOTAL_CAP:
            continue
        lines.append(block)
        used += len(block)
    return "\n".join(lines) or "（无证据）"


def _merge_prompt(view_a: str, view_b: str) -> str:
    return MERGE_PROMPT.format(a=view_a, b=view_b)


def _accepted_ids(resp: Optional[dict], ids_a: set, ids_b: set, kinds: Dict[str, str]) -> Optional[List[str]]:
    """模型说“同一个问题”时，核对它引的证据：编号必须存在、种类能支持并案、且两侧各有至少一条。"""
    if not isinstance(resp, dict) or resp.get("same_problem") is not True:
        return None
    asked = resp.get("evidence_ids") or []
    valid = [i for i in dict.fromkeys(asked) if isinstance(i, str)
             and (i in ids_a or i in ids_b) and kinds.get(i) in MERGE_KINDS]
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
    - 候选来自 candidate_edges（显式引用会话编号、共享产物阶段路径）和同一个会话，只负责召回。
    - 每一对候选都要模型确认并引用两侧的证据；确认过的成员可以继续带出下一跳候选，但下一跳单独确认。
      候选边之间不自动传递。
    每组返回 seed_hash、proposal_hashes、session_ids、edges、merge_evidence_ids。
    """
    info = {p.get("hash"): p for p in packets or []}
    order = sorted(proposals or [], key=lambda p: _order_key(p, info))
    views = {h: _merge_view(items) for h, items in (evidence_by_hash or {}).items()}
    kinds: Dict[str, str] = {}
    ids_by_hash: Dict[str, set] = {}
    for h, items in (evidence_by_hash or {}).items():
        ids_by_hash[h] = {item.get("id") for item in items}
        for item in items:
            kinds[item.get("id")] = item.get("kind")

    def confirm(h1: str, h2: str) -> Optional[dict]:
        a, b = sorted((h1, h2))
        resp = _chat_json(MERGE_PREFIX, _merge_prompt(views[a], views[b]), client, cache,
                          usage, token_limit, stats, MERGE_PREFIX)
        ids = _accepted_ids(resp, ids_by_hash[a], ids_by_hash[b], kinds)
        if ids is None:
            return None
        return {"a": a, "b": b, "evidence_ids": ids, "reason": str(resp.get("reason") or "")}

    groups: List[dict] = []
    owner: Dict[str, dict] = {}
    for seed in [p for p in order if p.get("established")]:
        if seed["hash"] in owner:
            continue
        group = {"seed_hash": seed["hash"], "proposal_hashes": [seed["hash"]],
                 "session_ids": [seed["session_id"]], "edges": [], "merge_evidence_ids": []}
        groups.append(group)
        owner[seed["hash"]] = group
        todo = [seed]
        while todo:
            cur = todo.pop(0)
            linked = {cur["session_id"]}
            for e in candidate_edges([cur["session_id"]], graph):
                linked.update((e["a"], e["b"]))
            for cand in order:
                h = cand["hash"]
                if h == cur["hash"] or h in owner or cand["session_id"] not in linked:
                    continue
                if not views.get(h) or views[h] == "（无证据）":
                    continue                       # 没有证据就没法确认，不并
                for member in list(group["proposal_hashes"]):
                    edge = confirm(member, h)
                    if edge is None:
                        continue
                    group["proposal_hashes"].append(h)
                    if cand["session_id"] not in group["session_ids"]:
                        group["session_ids"].append(cand["session_id"])
                    group["edges"].append(edge)
                    for i in edge["evidence_ids"]:
                        if i not in group["merge_evidence_ids"]:
                            group["merge_evidence_ids"].append(i)
                    owner[h] = group
                    todo.append(cand)
                    break
    return groups
