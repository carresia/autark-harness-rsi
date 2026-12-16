"""问题调查：跨会话并案（FR-D6、CON-6）与根因调查校验（FR-D2/D5/D7）。"""
import json
import re

import pytest

from collector.investigate import (_merge_view, group_same_problem, investigate_group,
                                  render_investigation_prompt, validate_investigation)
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
        first = lambda mark: re.search(mark + r".*?\[((?:V|E)-[^\]]+)\]", prompt, re.S).group(1)
        a, b = first("【甲方证据目录】"), first("【乙方证据目录】")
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
                          "severity": "severe" if line == 8 else "high",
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
    assert g["severities"] == ["high", "severe"]         # 组内最高严重度供通知使用


def test_shared_whole_document_candidate_is_not_merge_evidence(tmp_path):
    # 两边都“选中”了同一份文档、但都没定位到行：这只是触碰同一批文档，不能当并案依据（FR-D6）；
    # 引用的是同一处定位到行的错误产出，才算“错误产出证明是同一个问题”
    whole = "proj-a/.pev/r1/module/output/M1/module-design.md"
    for n, (locator, extra, expected) in enumerate(((whole, {"line": None}, 2), (whole + ":53", {"line": 53}, 1))):
        world = _world([(A, 11, True), (B, 22, True)], links=[(A, B)])
        proposals, evidence, graph = world
        shared = f"O-{locator}"
        for h in evidence:
            evidence[h] = [e for e in evidence[h] if e["kind"] != "error_output"] + [
                {"id": shared, "kind": "error_output", "source": "产物快照", "locator": locator,
                 "text": "错误产出", **extra}]
        merger = FakeMerger({(_v(A11), _v(B22)): {"same_problem": True, "evidence_ids": [shared],
                                                  "reason": "同一份文档"}})
        assert len(_group(tmp_path, world, merger, name=f"w{n}")) == expected, locator


def test_matching_theme_with_one_verdict_from_each_side_is_not_same_problem(tmp_path):
    # 模型觉得两条纠偏“说的是同一类事”，各引一条裁决：这不构成“同一个问题”的证明。
    # 2026-12-04 真实运行里模型就这样把 7 个会话的 19 条纠偏并成了一案（API 设计、PRD 验收、
    # 模块设计混在一起）。能证明是同一个问题的，只有两边共有、且定位到行的同一处错误产出
    world = _world([(A, 11, True, ()), (B, 22, True, ())], links=[(A, B)])
    merger = FakeMerger({(_v(A11), _v(B22)): {"same_problem": True,
                                              "evidence_ids": [_v(A11), _v(B22)],
                                              "reason": "两条纠偏都反对硬删除的过度防御"}})
    assert _hashes(_group(tmp_path, world, merger)) == [[A11], [B22]]

    # 各自定位到同一份文档的不同行：也不是同一处错误产出
    world = _world([(A, 11, True, (M1_53,)), (B, 22, True, (M1_53.replace(":53", ":62"),))], links=[(A, B)])
    proposals, evidence, graph = world
    both = [e["id"] for h in evidence for e in evidence[h] if e["kind"] == "error_output"]
    merger = FakeMerger({(_v(A11), _v(B22)): {"same_problem": True, "evidence_ids": both, "reason": "同一类"}})
    assert _hashes(_group(tmp_path, world, merger, name="lines")) == [[A11], [B22]]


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
    assert stats == {"merge_calls": 1, "merge_skipped": 0}

    again = FakeMerger({})
    second = _group(tmp_path, world, again, stats=stats)
    assert again.calls == [] and second == first
    assert stats == {"merge_calls": 1, "merge_cache_hits": 1, "merge_skipped": 0}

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


# ---------------------------------------------------------------------------
# 根因调查校验
# ---------------------------------------------------------------------------

S = "sess-aaaa"
FP_GIT = {"tier": 2, "value": "4c0b27ccfc04", "note": "skill 仓库 git commit"}
FP_MD5 = {"tier": 3, "value": "d41d8", "note": "当前文件态 md5，非事发时刻"}


def _catalog():
    """一条完整的根因链：规则(09:00) → 生成动作(09:30) → skill 步骤(09:31) → 早期裁决(09:50) → 后来的裁决(09:59)，
    外加一处错误产出（快照文档，没有时间戳）。"""
    return [
        {"id": "E-rule", "kind": "skill_rule", "source": "会话注入", "locator": f"{S}#L3",
         "text": "规则原文", "historical": True, "session_id": S, "line_no": 3, "ts": "2026-11-29T09:00:00Z"},
        {"id": "E-act", "kind": "generation_action", "source": "归档会话", "locator": f"{S}#L30",
         "text": "Bash python3 -I /tmp/render.py\n→ 结果：rendered 7 module documents",
         "session_id": S, "line_no": 30, "ts": "2026-11-29T09:30:00Z", "input": {"command": "python3 -I /tmp/render.py"}},
        {"id": "E-step", "kind": "skill_step", "source": "归档会话", "locator": f"{S}#L40",
         "text": "## 模块设计已通过独立评审", "session_id": S, "line_no": 40, "ts": "2026-11-29T09:31:00Z"},
        {"id": "E-earlier", "kind": "user_verdict", "source": "归档会话", "locator": f"{S}#L50",
         "text": "只报错，记入日志，但不作为新保存", "session_id": S, "line_no": 50,
         "ts": "2026-11-29T09:50:00Z"},
        {"id": "E-later", "kind": "user_verdict", "source": "归档会话", "locator": f"{S}#L60",
         "text": "把最近删除内容的 md5 当键缓存 10 分钟", "session_id": S, "line_no": 60,
         "ts": "2026-11-29T09:59:00Z"},
        {"id": "E-out", "kind": "error_output", "source": "产物快照",
         "locator": "proj-a/.pev/r1/module/output/M3/module-design.md:57",
         "path": "proj-a/.pev/r1/module/output/M3/module-design.md", "line": 57,
         "text": "→   57| M3-C7 以内容 MD5+操作类型为键做 10 分钟去重"},
        {"id": "E-acc", "kind": "acceptance", "source": "归档会话", "locator": f"{S}#L70", "text": "done",
         "session_id": S, "line_no": 70, "ts": "2026-11-29T10:10:00Z"},
    ]


def _located(**overrides):
    resp = {
        "title": "MD5 缓存机制被硬塞给 M3", "problem": "用户只说接受代价，skill 却把缓存写进 M3",
        "cause_category": "not_followed",
        "final_verdict_evidence_ids": ["E-later"],
        "superseded_verdicts": [{"evidence_id": "E-earlier", "superseded_by": "E-later"}],
        "root_cause": {"status": "located", "output_evidence_ids": ["E-out"],
                       "action_evidence_ids": ["E-act"], "step_evidence_id": "E-step",
                       "rule_evidence_ids": ["E-rule"], "explanation": "skill 在渲染步骤没有回查排除声明",
                       "missing_evidence": []},
        "inferred_adjustments": ["渲染前对照上一轮的排除声明"],
        "timeline_evidence_ids": ["E-later", "E-out", "E-act", "E-earlier", "E-rule", "E-step", "E-acc"],
    }
    for key, value in overrides.items():
        if key == "root_cause":
            resp["root_cause"].update(value)
        else:
            resp[key] = value
    return resp


def _validate(resp, catalog=None, fp=FP_GIT):
    return validate_investigation(resp, _catalog() if catalog is None else catalog, fp)


def test_complete_chain_is_located():
    result = _validate(_located())
    assert result["root_cause"]["status"] == "located"
    assert result["root_cause"]["missing_evidence"] == []
    assert result["cause_category"] == "not_followed"


def test_final_verdict_uses_later_reversal():
    # 后来的裁决推翻了早期决定：最终有效裁决只能指向后来那条，早期的保留为“被取代”
    result = _validate(_located())
    assert result["final_verdict_evidence_ids"] == ["E-later"]
    assert result["superseded_verdicts"] == [{"evidence_id": "E-earlier", "superseded_by": "E-later"}]
    assert result["title"] == "MD5 缓存机制被硬塞给 M3"
    assert result["inferred_adjustments"] == ["渲染前对照上一轮的排除声明"]


def test_superseded_verdict_dropped_from_final_and_superseder_added():
    # 模型把被取代的裁决也写进了“最终有效”，又漏了取代者：代码按取代关系修正
    result = _validate(_located(final_verdict_evidence_ids=["E-earlier", "E-later"]))
    assert result["final_verdict_evidence_ids"] == ["E-later"]
    result = _validate(_located(final_verdict_evidence_ids=[]))
    assert result["final_verdict_evidence_ids"] == ["E-later"]


def test_timeline_sorted_by_time_and_covers_the_chain():
    # 时间线由代码按时间戳、同会话行号排序，不采信模型给的顺序；被取代的裁决和根因链上的
    # 生成动作、执行步骤、错误产出由代码补进时间线。规则不是事件，不进时间线。
    result = _validate(_located(timeline_evidence_ids=["E-later", "E-rule", "E-out", "E-act"]))
    assert result["timeline_evidence_ids"] == ["E-act", "E-step", "E-earlier", "E-later", "E-out"]   # 规则被剔除


def test_current_fingerprint_without_historical_rules_cannot_be_located():
    # 只有当前文件指纹、规则也不是事发版本的：链条看着齐全也只能算部分定位（CON-5）
    current = [dict(item, historical=False) if item["id"] == "E-rule" else item for item in _catalog()]
    result = _validate(_located(), catalog=current, fp=FP_MD5)
    assert result["root_cause"]["status"] == "partial"
    assert any("事发版本" in x for x in result["root_cause"]["missing_evidence"])
    # 事发版本的规则内容来自会话注入时，即使版本指纹只有当前 md5，规则证据仍然可用
    assert _validate(_located(), fp=FP_MD5)["root_cause"]["status"] == "located"


@pytest.mark.parametrize("kind,expected", [
    ("user_verdict", "unresolved"),        # 连裁决都核对不上
    ("error_output", "partial"),           # 后面的链条有了，缺错误产出这一环
    ("generation_action", "partial"),
    ("skill_step", "partial"),
    ("skill_rule", "partial"),
])
def test_missing_link_blocks_located(kind, expected):
    # 删除根因证据链中任一必需证据：案卷还在（结果照常产出），但状态不能再是 located
    catalog = [item for item in _catalog() if item["kind"] != kind]
    result = _validate(_located(), catalog=catalog)
    assert result["root_cause"]["status"] == expected
    assert result["root_cause"]["missing_evidence"]            # 缺哪一环写哪一环


def test_only_verdict_and_error_behavior_confirmable_is_unresolved():
    # 只能确认用户裁决和错误行为：未定位
    catalog = [item for item in _catalog() if item["kind"] in ("user_verdict", "error_output")]
    assert _validate(_located(), catalog=catalog)["root_cause"]["status"] == "unresolved"


@pytest.mark.parametrize("overrides", [
    {"action_evidence_ids": ["E-act", "E-ghost"]},      # 编造的编号
    {"step_evidence_id": "E-ghost"},
    {"output_evidence_ids": ["E-act"]},                 # 种类不符：拿生成动作当错误产出
    {"rule_evidence_ids": ["E-acc"]},
])
def test_unknown_or_wrong_kind_references_block_located(overrides):
    result = _validate(_located(root_cause=overrides))
    assert result["root_cause"]["status"] == "partial"
    assert any("无效证据编号" in x for x in result["root_cause"]["missing_evidence"])


def test_reversed_supersession_order_is_rejected():
    # 取代者必须晚于被取代者：顺序写反了就不采信这条取代关系，也不能保持 located
    result = _validate(_located(final_verdict_evidence_ids=["E-earlier"],
                                superseded_verdicts=[{"evidence_id": "E-later", "superseded_by": "E-earlier"}]))
    assert result["superseded_verdicts"] == []
    assert result["final_verdict_evidence_ids"] == ["E-earlier"]
    assert result["root_cause"]["status"] == "partial"


def test_model_partial_is_never_raised_by_code():
    # 根因状态由模型判断：模型说没定位全，代码链条检查通过也不替它升级
    assert _validate(_located(root_cause={"status": "partial"}))["root_cause"]["status"] == "partial"
    assert _validate(_located(root_cause={"status": "unresolved"}))["root_cause"]["status"] == "unresolved"
    # 模型没给状态：不能默认当成已定位
    assert _validate(_located(root_cause={"status": "很确定"}))["root_cause"]["status"] == "partial"


def test_missing_constraint_needs_step_and_checked_rules():
    # 认定“缺少约束”：必须引用执行步骤和检查过的规则，并用编号写明本该覆盖它的步骤
    base = {"status": "located", "cause_category": "missing_constraint"}
    cited = _validate(_located(**base, root_cause={
        "explanation": "渲染步骤 E-step 本应对照上一轮的排除声明，但规则 E-rule 里没有这条约束"}))
    assert cited["root_cause"]["status"] == "located"
    silent = _validate(_located(**base, root_cause={"explanation": "规则里没有写"}))
    assert silent["root_cause"]["status"] == "partial"
    assert any("本应覆盖" in x for x in silent["root_cause"]["missing_evidence"])
    noted = _validate(_located(**base, root_cause={
        "explanation": "", "missing_evidence": ["步骤 E-step 本应覆盖该约束"]}))
    assert noted["root_cause"]["status"] == "located"
    # 这条记录并入因果说明，不留在补证清单里：已定位案卷的补证清单恒为空，P2 入口才放得行
    assert noted["root_cause"]["missing_evidence"] == []
    assert "步骤 E-step 本应覆盖该约束" in noted["root_cause"]["explanation"]
    no_rules = _validate(_located(**base, root_cause={"rule_evidence_ids": [],
                                                      "explanation": "步骤 E-step 本应覆盖"}))
    assert no_rules["root_cause"]["status"] == "partial"


def test_located_with_a_missing_evidence_list_is_downgraded():
    # 模型一边报“已定位”，一边又列出缺的证据：自相矛盾时按低的算——补证清单只在根因未完全定位时
    # 出现，报告状态和 P2 入口必须一致（真实运行里出现过“已定位 1 案、可进入 P2 0 案”）
    result = _validate(_located(root_cause={"missing_evidence": ["没有证据显示原图曾被实际读取"]}))
    assert result["root_cause"]["status"] == "partial"
    assert "没有证据显示原图曾被实际读取" in result["root_cause"]["missing_evidence"]
    assert result["status_sources"] == {"model": "located", "code": "partial"}


def _with_candidate_twin():
    """真实数据的形状：同一行工具调用在目录里有两条证据——“行为候选”（error_output，没有产物文档
    可定位时的候选）和“生成动作”（generation_action），正文相同、编号不同。"""
    catalog = _catalog()
    cand = dict(catalog[1], id="E-cand", kind="error_output", source="归档会话", line=None,
                basis="质疑之前的生成动作（没有产物文档可定位）")
    return catalog[:1] + [cand] + catalog[1:]          # 候选排在生成动作前面（与真实目录顺序一致）


def test_twin_id_cited_for_an_action_resolves_to_the_generation_action():
    # 2026-12-04 真实运行：模型把“行为候选”的编号填进了 action_evidence_ids（同一行的调用在目录里
    # 有两个编号），代码按种类不符丢弃，报告里“实际生成动作”成了“（缺）”。同一行的两个编号指的是
    # 同一次调用，引了另一个就按另一个算
    result = _validate(_located(root_cause={"action_evidence_ids": ["E-cand"]}), catalog=_with_candidate_twin())
    assert result["root_cause"]["action_evidence_ids"] == ["E-act"]
    assert result["root_cause"]["status"] == "located"
    assert result["root_cause"]["missing_evidence"] == []

    # 没有产物文档时反过来也一样：模型把生成动作的编号填进了 output_evidence_ids
    only_candidate = [item for item in _with_candidate_twin() if item["id"] != "E-out"]
    result = _validate(_located(root_cause={"output_evidence_ids": ["E-act"]},
                                timeline_evidence_ids=["E-later", "E-act", "E-cand"]),
                       catalog=only_candidate)
    assert result["root_cause"]["output_evidence_ids"] == ["E-cand"]
    assert result["root_cause"]["status"] == "located"

    # 不是同一行的编号仍然不能互换：拿 skill 步骤当生成动作照样算无效引用
    result = _validate(_located(root_cause={"action_evidence_ids": ["E-step"]}), catalog=_with_candidate_twin())
    assert result["root_cause"]["action_evidence_ids"] == []
    assert result["root_cause"]["status"] == "partial"


def test_unknown_cause_category_cannot_be_located():
    result = _validate(_located(cause_category="模型自创的类别"))
    assert result["cause_category"] is None and result["root_cause"]["status"] == "partial"


def test_garbage_response_degrades_without_raising():
    # 模型回答不是预期结构（或根本没调用成）：照常产出结果，状态未定位，补证清单说明原因
    for resp in (None, "不是字典", {"root_cause": "x", "final_verdict_evidence_ids": "E-later"}):
        result = validate_investigation(resp, _catalog(), FP_GIT)
        assert result["root_cause"]["status"] == "unresolved"
        assert result["root_cause"]["missing_evidence"]


def test_investigation_prompt_offers_numbered_evidence_only():
    prompt = render_investigation_prompt(_catalog())
    assert "[E-out] error_output proj-a/.pev/r1/module/output/M3/module-design.md:57" in prompt
    assert "M3-C7 以内容 MD5" in prompt and "规则原文" in prompt
    assert "只报错，记入日志" in prompt                       # 裁决原文给到，模型只需引用编号
    assert prompt.count("[E-") == 7


class FakeInvestigator:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def chat(self, messages):
        self.calls.append(messages[-1]["content"])
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)


def _investigate(tmp_path, group, answer, name="i", usage=None):
    model = FakeInvestigator(answer)
    result = investigate_group(group, _catalog(), FP_GIT, model, AnalysisCache(tmp_path / name),
                               usage or UsageTracker(tmp_path / f"u-{name}"), 5_000_000, stats)
    return result, model


stats = {}


def test_investigate_group_validates_and_reports_highest_severity(tmp_path):
    result, model = _investigate(tmp_path, {"severities": ["high", "severe", "normal"]}, _located(), name="a")
    assert model.calls and "E-step" in model.calls[0]
    assert result["root_cause"]["status"] == "located"
    assert result["severity"] == "severe"
    assert _investigate(tmp_path, {}, _located(), name="b")[0]["severity"] == "normal"


def test_investigate_group_cached_by_prompt(tmp_path):
    group = {"severities": ["high"]}
    first, m1 = _investigate(tmp_path, group, _located(), name="c")
    second, m2 = _investigate(tmp_path, group, "不该被调用", name="c")
    assert m2.calls == [] and second == first


def test_investigate_group_failure_or_limit_is_unresolved(tmp_path):
    # 调用失败 / 超当日限额：不抛异常，案卷照常产出且为未定位
    class Boom:
        def chat(self, messages):
            raise RuntimeError("网络错误")

    result = investigate_group({}, _catalog(), FP_GIT, Boom(), AnalysisCache(tmp_path / "d"),
                               UsageTracker(tmp_path / "ud"), 5_000_000, {})
    assert result["root_cause"]["status"] == "unresolved"
    assert any("没有执行" in x for x in result["root_cause"]["missing_evidence"])

    usage = UsageTracker(tmp_path / "ul")
    usage.record_tokens(5_000_000)
    result = investigate_group({}, _catalog(), FP_GIT, FakeInvestigator(_located()),
                               AnalysisCache(tmp_path / "e"), usage, 5_000_000, {})
    assert result["root_cause"]["status"] == "unresolved"


def test_investigation_view_keeps_rules_when_actions_fill_the_budget():
    # 一个回合里有上百个工具调用时，规则证据排在目录末尾，不能因为超长被挤掉——它是定位根因必需的一环
    catalog = [{"id": f"E-act{n}", "kind": "generation_action", "source": "归档会话",
                "locator": f"s#L{n}", "text": "x" * 3_000, "input": {"content": "c" * 5_000}}
               for n in range(80)]
    catalog.append({"id": "E-rule", "kind": "skill_rule", "source": "会话注入",
                    "locator": "s#L1", "text": "规则原文"})
    prompt = render_investigation_prompt(catalog)
    assert "[E-rule] skill_rule s#L1\n规则原文" in prompt
    assert "[E-act79]" in prompt                       # 离质疑最近的动作在
    assert len(prompt) < 200_000


def test_merge_view_is_compact_and_skips_behavior_candidates():
    # 并案只看裁决和错误产出的位置：没核实的“行为候选”不进并案提示词，长正文截短——每一对候选都要
    # 问一次模型，提示词必须小
    items = [
        {"id": "E-v", "kind": "user_verdict", "source": "归档会话", "locator": "s#L9", "text": "裁" * 5_000},
        {"id": "E-b", "kind": "error_output", "source": "归档会话", "locator": "s#L5", "text": "Bash rm -rf data"},
        {"id": "E-act", "kind": "generation_action", "source": "归档会话", "locator": "s#L5", "text": "a" * 3_000},
        {"id": "E-doc", "kind": "error_output", "source": "产物快照", "locator": "p/m.md:53",
         "text": "d" * 3_000},
        {"id": "E-acc", "kind": "acceptance", "source": "归档会话", "locator": "s#L20", "text": "done"},
    ]
    view = _merge_view(items)
    assert "[E-b]" not in view and "[E-acc]" not in view
    assert "[E-v]" in view and "[E-doc]" in view and "[E-act]" in view
    assert len(view) <= 4_200


# ---------------------------------------------------------------------------
# 整体评审（2026-12-04）复现出来的问题
# ---------------------------------------------------------------------------

def test_action_text_is_not_hidden_by_an_assistant_text_on_the_same_line():
    # 同一行归档里既有助手文本（skill 步骤）又有工具调用（生成动作）时，两者正文并不相同：
    # 不能把生成动作的正文换成“正文与某条文本相同”，也不能在并案视图里把它丢掉
    catalog = _catalog() + [{"id": "E-text30", "kind": "skill_step", "source": "归档会话",
                             "locator": f"{S}#L30", "text": "我正在生成正式交付物",
                             "session_id": S, "line_no": 30, "ts": "2026-11-29T09:29:00Z"}]
    prompt = render_investigation_prompt(catalog)
    assert "[E-act] generation_action" in prompt and "Bash python3 -I /tmp/render.py" in prompt
    assert "正文与 E-text30 相同" not in prompt
    assert "[E-act]" in _merge_view(catalog) and "Bash python3 -I /tmp/render.py" in _merge_view(catalog)


def test_unknown_timeline_id_blocks_located():
    # 时间线里的无效编号同样要让状态降级，和 P2 入口一致。评审复现过：状态 located、补证清单非空、P2 拒收
    result = _validate(_located(timeline_evidence_ids=["E-act", "E-ghost"]))
    assert result["root_cause"]["status"] == "partial"
    assert result["root_cause"]["missing_evidence"] == ["时间线引用了无效证据编号 E-ghost（目录里没有，或种类不符）"]


def test_honest_partial_answer_is_not_told_it_claimed_located():
    # 模型如实报 partial 并列出缺项：不能写“模型报了已定位”。只有模型报 located 又列缺项时才写
    # 降级说明，并且排在它列出的缺项前面
    result = _validate(_located(root_cause={"status": "partial", "missing_evidence": ["缺 A", "缺 B"]}))
    assert result["root_cause"]["missing_evidence"] == ["缺 A", "缺 B"]
    result = _validate(_located(root_cause={"status": "located", "missing_evidence": ["缺 A"]}))
    assert result["root_cause"]["status"] == "partial"
    assert result["root_cause"]["missing_evidence"][0].startswith("模型报了已定位")
    assert result["root_cause"]["missing_evidence"][1] == "缺 A"


@pytest.mark.parametrize("value", [[{"id": "E-1"}], "E-1", 5, {"E-1": 1}])
def test_merge_answer_with_malformed_evidence_ids_is_rejected_without_raising(tmp_path, value):
    world = _world([(A, 11, True), (B, 22, True)], links=[(A, B)])
    merger = FakeMerger({(_v(A11), _v(B22)): {"same_problem": True, "evidence_ids": value,
                                              "reason": "x"}})
    assert _hashes(_group(tmp_path, world, merger)) == [[A11], [B22]]


@pytest.mark.parametrize("bad", [
    {"superseded_verdicts": 123},
    {"superseded_verdicts": {"E-earlier": "E-later"}},
    {"superseded_verdicts": [{"evidence_id": ["E-earlier"], "superseded_by": "E-later"}]},
    {"superseded_verdicts": [None, "E-earlier"]},
    {"final_verdict_evidence_ids": {"E-later": 1}, "timeline_evidence_ids": {"E-act": 1},
     "root_cause": {"status": "located", "step_evidence_id": {"a": 1},
                    "output_evidence_ids": [None, ["E-out"]], "missing_evidence": "缺 A"}},
])
def test_investigation_answer_with_malformed_fields_does_not_raise(bad):
    result = validate_investigation(_located(**bad), _catalog(), FP_GIT)
    assert isinstance(result, dict) and result["root_cause"]["status"] in ("located", "partial", "unresolved")
    if "superseded_verdicts" in bad:
        assert result["superseded_verdicts"] == [] and result["final_verdict_evidence_ids"] == ["E-later"]


def test_pairs_without_a_shared_located_output_are_not_asked(tmp_path):
    # 代码不可能接受的对（两边没有共有的、定位到行的错误产出）不发请求。真实数据里 220 对一跳候选
    # 有 211 对属于这种情况，此前每一对都白发了一次付费请求
    world = _world([(A, 11, True, (M1_53,)), (B, 22, True, (M3_57,))], links=[(A, B)])
    merger = FakeMerger({(_v(A11), _v(B22)): YES_M1})
    stats = {}
    assert _hashes(_group(tmp_path, world, merger, stats=stats)) == [[A11], [B22]]
    assert merger.calls == [] and stats == {"merge_skipped": 1}


def test_sessions_sharing_a_located_output_are_candidates_without_a_graph_edge(tmp_path):
    # 两条纠偏定位到同一处错误产出：候选图里没有边也要送给模型确认（召回不再只靠候选图）
    world = _world([(A, 11, True), (B, 22, True)], links=[])          # 默认都指向 M1:53 这处产出
    merger = FakeMerger({(_v(A11), _v(B22)): YES_M1})
    (g,) = _group(tmp_path, world, merger)
    assert g["proposal_hashes"] == [A11, B22] and merger.calls == [(_v(A11), _v(B22))]


def test_a_rejected_pair_is_asked_only_once(tmp_path):
    # 被否决的一对只问一次：组里后来加入的成员再扫到同一个候选时，不重复调用（哪怕只是缓存命中）
    world = _world([(A, 11, True), (A, 12, True), (B, 22, True)], links=[(A, B)])
    merger = FakeMerger({(_v(A11), _v(A12)): YES_M1})                 # B22 被 A11、A12 各否决一次
    groups = _group(tmp_path, world, merger)
    assert _hashes(groups) == [[A11, A12], [B22]]
    assert sorted(merger.calls) == sorted([(_v(A11), _v(A12)), (_v(A11), _v(B22)), (_v(A12), _v(B22))])


def test_current_rule_requires_incident_condition_and_readable_quotes():
    catalog = _catalog()
    rule = next(e for e in catalog if e["id"] == "E-rule")
    rule.update(historical=False, source="现行规则", path="rules.md", text="审批超时则自动发布")
    incident = next(e for e in catalog if e["id"] == "E-step")
    incident["text"] = "审批超时，自动发布了草案"
    pair = dict(condition="超时触发了发布", incident=dict(id="E-step", line=1, quote="自动发布了草案"),
                current=dict(id="E-rule", line=1, quote="审批超时则自动发布"))
    resp = _located(root_cause={"rule_correspondence": pair})
    root = _validate(resp, catalog=catalog)["root_cause"]
    assert root["status"] == "located" and root["historical_note"] == "事发版本未核实"
    for missing in ("E-rule", "E-step"):
        assert _validate(resp, catalog=[e for e in catalog if e["id"] != missing])["root_cause"]["status"] != "located"
    rule["text"] = "审批通过则自动发布"
    assert _validate(resp, catalog=catalog)["root_cause"]["status"] != "located"


def test_shared_quoted_reply_requires_both_tracking_decisions_and_merge_review(tmp_path):
    world = _world([(A, 11, True, []), (A, 12, True, [])])
    proposals, catalog, _ = world
    reply = dict(id="E-reply", kind="quoted_reply", session_id=A, line_no=9,
                 locator=f"{A}#L9/B1", text="删除后仍保留元数据")
    for items in catalog.values():
        items.append(reply)
    proposals[0]["tracking_basis"] = [reply]
    yes = FakeMerger({(_v(A11), _v(A12)): dict(same_problem=True, evidence_ids=["E-reply"])})
    assert len(_group(tmp_path, world, yes, name="context")) == 2 and not yes.calls
    proposals[1]["tracking_basis"] = [reply]
    assert len(_group(tmp_path, world, FakeMerger({}), name="different")) == 2
    assert len(_group(tmp_path, world, yes, name="same")) == 1 and len(yes.calls) == 1
    reply["line_no"] = None
    assert len(_group(tmp_path, world, yes, name="missing")) == 2 and len(yes.calls) == 1


def test_merge_review_cannot_use_later_consent_as_original_verdict(tmp_path):
    world = _world([(A, 11, True), (A, 12, True)])
    later = dict(id="E-later", session_id=A, line_no=19, kind="user_verdict",
                 locator=f"{A}#L19", text="我后来同意了")
    for items in world[1].values():
        items.append(later)
    class Reviewer:
        def chat(self, messages):
            assert "我后来同意了" not in messages[-1]["content"]
            return json.dumps(dict(YES_M1, evidence_ids=[OUT_M1, "E-later"]))
    group, = _group(tmp_path, world, Reviewer())
    assert group["merge_evidence_ids"] == [OUT_M1]
    assert later in world[1][A11]
