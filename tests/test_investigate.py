"""问题调查：跨会话并案（FR-D6、CON-6）与根因调查校验（FR-D2/D5/D7）。"""
import json
import re

from collector.investigate import group_same_problem
from collector.llm import AnalysisCache, UsageTracker

A, B, C = "sess-aaaa", "sess-bbbb", "sess-cccc"
M1_53 = "proj-a/.pev/r1/module/output/M1/module-design.md:53"
M3_57 = "proj-a/.pev/r1/module/output/M3/module-design.md:57"
OUT_M1, OUT_M3 = f"O-{M1_53}", f"O-{M3_57}"


def _h(sid, line):
    return f"{sid}#{line}"


A11, A12, A13, A14 = _h(A, 11), _h(A, 12), _h(A, 13), _h(A, 14)     # 纠偏编号 = 会话#行号
B8, B22, C33 = _h(B, 8), _h(B, 22), _h(C, 33)


def _v(h):
    return f"V-{h}"                                                   # 该纠偏的裁决证据编号
YES_M1 = {"same_problem": True, "evidence_ids": [OUT_M1], "reason": "同一行错误产出"}


# ---------------------------------------------------------------------------
# 并案
# ---------------------------------------------------------------------------

class FakeMerger:
    """按（甲方纠偏编号, 乙方纠偏编号）查表回答；表里没有的一律答“不是同一个问题”。"""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def chat(self, messages):
        prompt = messages[-1]["content"]
        a = re.search(r"【甲方证据目录】.*?\[(V-[^\]]+)\]", prompt, re.S).group(1)
        b = re.search(r"【乙方证据目录】.*?\[(V-[^\]]+)\]", prompt, re.S).group(1)
        self.calls.append(tuple(sorted((a, b))))
        answer = self.answers.get(tuple(sorted((a, b))),
                                   {"same_problem": False, "evidence_ids": [], "reason": "不同的错"})
        return json.dumps(answer, ensure_ascii=False)


def _world(rows, links=()):
    """rows: (会话, 行号, 是否立案[, 错误产出定位列表])；links: 候选关联边。"""
    proposals, evidence, sessions = [], {}, {}
    for row in rows:
        sid, line, established = row[:3]
        outputs = row[3] if len(row) > 3 else (M1_53,)     # 默认与 M1:53 这处错误产出有关
        h = _h(sid, line)
        proposals.append({"hash": h, "session_id": sid, "line_no": line, "established": established,
                          "ts": "2026-11-29T09:00:00Z", "text": f"纠偏 {h}"})
        evidence[h] = [{"id": _v(h), "kind": "user_verdict", "source": "归档会话", "locator": h,
                        "text": f"纠偏 {h}"}] + [
            {"id": f"O-{o}", "kind": "error_output", "source": "产物快照", "locator": o,
             "text": "错误产出"} for o in outputs]
        sessions[sid] = {"project": "proj-a", "first_ts": None, "pev_keys": [], "refs": []}
    graph = {"sessions": sessions,
             "edges": [{"a": x, "b": y, "signal": 3, "keys": [".pev/r1/module"]} for x, y in links]}
    return proposals, evidence, graph


def _group(tmp_path, world, merger, name="c", usage=None, limit=5_000_000, stats=None):
    proposals, evidence, graph = world
    return group_same_problem(proposals, [], graph, evidence, merger, AnalysisCache(tmp_path / name),
                              usage or UsageTracker(tmp_path / f"u-{name}"), limit,
                              {} if stats is None else stats)


def _hashes(groups):
    return sorted(g["proposal_hashes"] for g in groups)


def test_shared_documents_alone_do_not_merge(tmp_path):
    # 两个会话都碰了同一批产物文档：这只是候选信号，没有两侧证据确认就各立各的案
    world = _world([(A, 11, True), (B, 22, True)], links=[(A, B)])
    claims = [
        {"same_problem": False, "evidence_ids": [OUT_M1], "reason": "都提到 M1"},       # 模型自己也说不是
        {"same_problem": True, "evidence_ids": [], "reason": "都改了同一批文档"},       # 说是，但拿不出证据
        {"same_problem": True, "evidence_ids": [_v(A11)], "reason": "同批文档"},        # 证据只来自一侧
        {"same_problem": True, "evidence_ids": ["E-made-up"], "reason": "编的编号"},    # 编造的证据编号
    ]
    for n, claim in enumerate(claims):
        merger = FakeMerger({(_v(A11), _v(B22)): claim})
        groups = _group(tmp_path, world, merger, name=f"c{n}")
        assert _hashes(groups) == [[A11], [B22]], claim
        assert merger.calls == [(_v(A11), _v(B22))]      # 模型被问过，不是没看见这条候选


def test_same_error_output_merges_unacknowledged_audit_material(tmp_path):
    # 审计会话的纠偏没被判成立，但它和已立案的纠偏指向同一处错误产出：凭这条证据可以并入
    world = _world([(A, 11, True), (B, 8, False)], links=[(A, B)])
    merger = FakeMerger({(_v(A11), _v(B8)): YES_M1})
    (g,) = _group(tmp_path, world, merger)
    assert g["seed_hash"] == A11
    assert g["proposal_hashes"] == [A11, B8]
    assert g["session_ids"] == [A, B]
    assert [(e["a"], e["b"], e["evidence_ids"]) for e in g["edges"]] == [(A11, B8, [OUT_M1])]
    assert g["edges"][0]["reason"] == "同一行错误产出"
    assert g["merge_evidence_ids"] == [OUT_M1]


def test_unacknowledged_material_alone_never_opens_a_case(tmp_path):
    # 没认账的纠偏只能并入已有的案，自己不立案
    world = _world([(B, 8, False)])
    assert _group(tmp_path, world, FakeMerger({})) == []


def test_next_hop_candidate_needs_its_own_confirmation(tmp_path):
    # A↔B 确认并案后，B 的候选 C 不会自动跟进：C 这条边要单独确认
    world = _world([(A, 11, True), (B, 22, True), (C, 33, True)], links=[(A, B), (B, C)])
    merger = FakeMerger({(_v(A11), _v(B22)): YES_M1})
    assert _hashes(_group(tmp_path, world, merger, name="c1")) == [[A11, B22], [C33]]
    assert (_v(A11), _v(C33)) in merger.calls and (_v(B22), _v(C33)) in merger.calls

    # C 与组内成员确认之后才进组：三条纠偏、两条各自确认过的边
    merger = FakeMerger({(_v(A11), _v(B22)): YES_M1,
                         (_v(B22), _v(C33)): {"same_problem": True, "evidence_ids": [OUT_M1],
                                              "reason": "同一处"}})
    (g,) = _group(tmp_path, world, merger, name="c2")
    assert g["proposal_hashes"] == [A11, B22, C33]
    assert sorted((e["a"], e["b"]) for e in g["edges"]) == [(A11, B22), (B22, C33)]
    assert g["session_ids"] == [A, B, C]


def test_unrelated_corrections_in_same_session_stay_out(tmp_path):
    # 同一会话的四条纠偏：前两条是同一个问题，后两条说的是另一处产出，不进前两条这一组
    world = _world([(A, 11, True, (M1_53,)), (A, 12, True, (M1_53,)),
                    (A, 13, True, (M3_57,)), (A, 14, False, (M3_57,))])
    merger = FakeMerger({(_v(A11), _v(A12)): YES_M1})
    groups = _group(tmp_path, world, merger)
    assert _hashes(groups) == [[A11, A12], [A13]]
    assert all(A14 not in g["proposal_hashes"] for g in groups)


def test_groups_cover_every_established_proposal_exactly_once(tmp_path):
    # 每条已立案纠偏恰好属于一个组；没有证据的纠偏照样自己成案
    proposals, evidence, graph = _world([(A, 11, True), (B, 22, True), (C, 33, True)])
    evidence.pop(C33)
    groups = _group(tmp_path, (proposals, evidence, graph), FakeMerger({}))
    assert _hashes(groups) == [[A11], [B22], [C33]]
    assert all({"proposal_hashes", "session_ids", "edges", "merge_evidence_ids"} <= set(g) for g in groups)


def test_merge_answers_cached_and_limit_respected(tmp_path):
    # 并案结果按实际提示词指纹缓存：材料不变不重复调用；当日限额只拦真请求，不拦缓存命中
    world = _world([(A, 11, True), (B, 22, True)], links=[(A, B)])
    merger, stats = FakeMerger({(_v(A11), _v(B22)): YES_M1}), {}
    first = _group(tmp_path, world, merger, stats=stats)
    assert len(first) == 1 and len(merger.calls) == 1
    assert stats == {"merge_calls": 1}

    again = FakeMerger({})
    second = _group(tmp_path, world, again, stats=stats)
    assert again.calls == [] and second == first
    assert stats == {"merge_calls": 1, "merge_cache_hits": 1}

    # 没有缓存又已超当日限额：发不出请求，就不并案，也不报错
    usage = UsageTracker(tmp_path / "u-limited")
    usage.record_tokens(5_000_000)
    blocked = FakeMerger({})
    groups = _group(tmp_path, world, blocked, name="limited", usage=usage, stats=stats)
    assert blocked.calls == [] and _hashes(groups) == [[A11], [B22]]

    # 缓存命中不受限额拦截
    cached = FakeMerger({})
    assert len(_group(tmp_path, world, cached, usage=usage, stats=stats)) == 1
    assert cached.calls == []
