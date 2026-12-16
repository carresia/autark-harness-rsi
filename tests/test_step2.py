import json

import pytest

from collector.dossier import build_case
from collector.step2 import FrozenStep2, REVIEW, FIRST

PACK = """### E1｜设计稿
出处：快照 layout.md
L3|   播放 `queue`。
L4| 保留缩进  
### E2｜多条消息
出处：会话 abc 第 13 行；会话 abc 第 19 行
〔第 13 行〕
L1| 先预览。
〔第 19 行〕
L1| 再排版。
### E3｜报告
出处：会话 abc 第 21 行
L1| 已检查行距。
### E4｜原委派
出处：会话 abc 第 8 行
L1| 请查阅排版稿。
### E5｜第二轮报告
出处：会话 abc 第 39 行
L1| 修改后通过。
"""


def inputs(receipts=()):
    rounds = [{"stage": "layout", "report": "E3", "locator": "abc#L21", "prompt": "E4"},
              {"stage": "layout", "report": "E5", "locator": "abc#L39"}]
    catalog = [{"kind": "review", "locator": r['locator'], "call_locator": f"abc#L{8+i}/B1"}
               for i, r in enumerate(rounds)]
    return FrozenStep2(PACK, rounds, {"evidence": catalog + list(receipts)})


def judgment(statement, *coordinates):
    from collector.step2 import REFERENCE, legacy_coordinate
    return {'判断': statement, '引用': [legacy_coordinate(REFERENCE.fullmatch(c)) for c in coordinates]}


def test_coordinate_resolution_preserves_valid_claims_and_archive_identity(tmp_path):
    ctx = inputs()
    answer = ctx.template()
    field = next(iter(answer[FIRST]))
    answer[FIRST][field] = [judgment('设计如此', '【E1 L3-L4】'), judgment('需核实消息', '【E2 L1】'),
                            judgment('明确要求', '【E2 @19 L1】'), judgment('缺行', '【E1 L4-L6】')]
    result = ctx.finalize(json.dumps(answer))
    claims = result['answers'][FIRST][field]
    assert [l['text'] for l in claims[0]['references'][0]['lines']] == ['  播放 `queue`。', '保留缩进  ']
    assert claims[1]['issues'] and claims[3]['issues']
    ref = claims[2]['references'][0]
    assert ref['message_line'] == 19 and ref['lines'][0]['text'] == '再排版。'
    investigation = {'step2': result}
    folder = build_case('case-1','test',investigation,[],{},[],tmp_path)
    assert json.loads((folder/'case.json').read_text())['step2'] == result


def test_round_receipts_are_fixed_inputs_and_report_claims_require_the_matching_report():
    reads = [dict(kind='review_read', review_locator=f'abc#L{n}', delegation_locator=f'abc#L{8+i}/B1',
                  requested_path='layout.md', agent_id=f'agent-{i}', read_status=status,
                  returned_lines=lines, locator=f'child-{i}#L9', request_locator=f'child-{i}#L8')
             for i,(n,status,lines) in enumerate([(21,'partial',[3,4]),(39,'failed',None)])]
    a, b = inputs(), inputs(reads)
    assert a.rounds[0]['读取记录'] == [] and a.rounds[0]['读取缺口']
    assert b.rounds[0]['读取记录'][0]['returned_lines'] == [3,4]
    assert b.rounds[1]['读取记录'][0]['read_status'] == 'failed'
    assert '请查阅排版稿' in a.rounds[0]['委派原文']
    assert 'child-0#L9' in b.prompt('第一步回答','上下游说明')
    answer = b.template()
    assert '实际返回给评审的材料' not in str(answer)
    row = answer[REVIEW]['layout']['E3']
    row['报告发现'] = [judgment('发现行距问题', '【E5 L1】')]
    result = b.finalize(json.dumps(answer))
    assert result['answers'][REVIEW]['layout']['E3']['报告发现'][0]['issues']
    row['报告发现'] = [judgment('报告记载检查行距', '【E3 L1】')]
    result = b.finalize(json.dumps(answer))
    assert not result['answers'][REVIEW]['layout']['E3']['报告发现'][0]['issues']
    assert result['review_inputs'] == b.rounds


def test_timeline_cannot_attach_another_reports_receipts():
    import pytest
    with pytest.raises(ValueError, match='报告出处'):
        FrozenStep2(PACK, [{'stage':'layout', 'report':'E3', 'locator':'abc#L39'}])


def test_offline_entry_freezes_input_before_response_is_checked(tmp_path):
    from collector.step2 import main
    pack = tmp_path/'pack.md'
    pack.write_text(PACK)
    rounds = tmp_path/'rounds.json'
    rounds.write_text('[]')
    prior = tmp_path/'first.json'
    prior.write_text('{}')
    out = tmp_path/'run'
    main(['prepare', '--evidence', str(pack), '--rounds', str(rounds), '--first', str(prior),
          '--relationship', '上游提供排版稿', '--out', str(out)])
    answer = FrozenStep2(PACK, []).template()
    for fields in answer.values():
        if isinstance(fields, dict):
            for field in fields:
                fields[field] = [judgment('证据不足：缺历史规则，因此无法判断当时的要求。')]
                if field in ('规则缺口', '免审许可'):
                    fields[field][0]['性质'] = '具体缺口'
    field = next(iter(answer[FIRST]))
    answer[FIRST][field] = [judgment('原稿要求', '【E1 L3-L4】')]
    response = tmp_path/'response.txt'
    response.write_text(json.dumps(answer))
    pack.write_text('changed after prepare')
    assert main(['finalize', '--run', str(out), '--response', str(response)]) == 0
    result = json.loads((out/'step2.json').read_text())
    assert not result['issues']
    assert result['answers'][FIRST][field][0]['references'][0]['lines'][1]['text'] == '保留缩进  '


def test_report_input_fields_cannot_be_overwritten_by_the_model():
    ctx = inputs()
    answer = ctx.template()
    row = answer[REVIEW]['layout']['E3']
    row['实际返回给评审的材料'] = '全文已交付【E1 L3】'
    row['报告发现'] = [judgment('全文已交付', '【E1 L3】')]
    checked = ctx.finalize(json.dumps(answer))
    assert checked['review_inputs'][0]['读取缺口']
    assert any(i['path'] == [REVIEW, 'layout', 'E3'] for i in checked['issues'])
    claim = checked['answers'][REVIEW]['layout']['E3']['报告发现'][0]
    assert claim['issues'] and not checked['review_inputs'][0]['读取记录']


def test_failed_read_is_preserved_without_promoting_it_to_success():
    read = dict(kind='review_read', review_locator='abc#L21', delegation_locator='abc#L8/B1',
                requested_path='layout.md', read_status='failed',
                agent_id='alpha', returned_lines=None, locator='a#L3', request_locator='a#L2')
    ctx = inputs([read, dict(read, delegation_locator='abc#L9/B1', read_status='full', returned_lines=[1,99])])
    assert ctx.rounds[0]['读取记录'][0]['read_status'] == 'failed'
    assert len(ctx.rounds[0]['读取记录']) == 1
    assert ctx.rounds[0]['读取缺口']


def test_prompt_offers_only_contiguous_ranges_in_each_message():
    evidence = PACK.replace('L1| 先预览。', 'L1| 先预览。\nL3| 已定稿。')
    ctx = FrozenStep2(evidence, [])
    prompt = ctx.prompt('{}', '合成关系', version=5)
    assert all(ref in prompt for ref in ['【E1 L3-L4】', '【E2 @13 L1】', '【E2 @13 L3】',
                                        '【E2 @19 L1】', '【E3 出处】'])
    assert '【E2 @13 L1-L3】' not in prompt
    assert ctx.claims('引用【E2 @第13行 L1】')[0]['references'][0]['message_line'] == 13
    assert ctx.claims('缺行【E2 @第13行 L1-L3】')[0]['issues']


def test_source_coordinate_returns_frozen_metadata_and_cannot_prove_report_content():
    ctx = inputs()
    for ref in ('【E3 出处】', '【E3 来源行首】'):
        claim = ctx.claims('定位报告' + ref)[0]
        assert not claim['issues']
        assert claim['references'][0]['source'] == '会话 abc 第 21 行'
        assert claim['references'][0]['kind'] == 'source'
        assert ctx.claims('报告处理了此事' + ref, required_report='E3')[0]['issues']
    assert FrozenStep2('### E1｜没有出处\nL1| 正文', []).claims('位置【E1 出处】')[0]['issues']


def test_readable_adjacent_line_is_still_pending_semantic_review():
    ctx = inputs()
    claim = ctx.claims('已经核准了颜色【E1 L3】')[0]
    assert not claim['issues']
    assert claim['references'][0]['lines'][0]['text'] == '  播放 `queue`。'
    assert claim['semantic_review'] == '待核对判断与原文'


def test_shared_prompt_uses_only_the_current_cases_inputs(tmp_path):
    from pathlib import Path
    from string import Template
    from collector.step2 import main, prompt_template

    template = prompt_template()
    saved = Path(__file__).parents[1] / 'docs/acceptance/p1-step2-json-review/generic-prompt.txt'
    assert saved.read_text() == template + '\n'
    pack = tmp_path/'notes.md'
    pack.write_text('### E1｜录音校对\n出处：会话 audio 第 2 行\nL1| 校对停顿。')
    rounds = tmp_path/'rounds.json'
    rounds.write_text('[]')
    first = tmp_path/'first.json'
    first.write_text('{"会话": "audio", "备注": "${evidence}"}')
    out = tmp_path/'run'
    assert main(['prepare', '--evidence', str(pack), '--rounds', str(rounds),
                 '--first', str(first), '--out', str(out)]) == 0
    rendered = (out/'prompt-2.txt').read_text()
    assert all(word not in template and word not in rendered
               for word in ('architecture-design', 'module-design', 'PRD'))
    ctx = FrozenStep2(pack.read_text(), [])
    assert rendered == Template(template).substitute(
        evidence=pack.read_text(), first=first.read_text(), relationship='未提供',
        rounds='[]', coordinates=ctx.coordinate_menu(),
        answer_template=json.dumps(ctx.template(), ensure_ascii=False, indent=2))
    assert first.read_text() in rendered
    assert inputs().prompt('{}', '排版交付印刷') != rendered


def test_prepared_request_assigns_read_gaps_to_code(tmp_path):
    from collector.step2 import main
    (tmp_path/'evidence').write_text(PACK)
    (tmp_path/'rounds').write_text(json.dumps([
        {'stage': 'layout', 'report': 'E3', 'locator': 'abc#L21'}]))
    (tmp_path/'first').write_text('{}')
    out = tmp_path/'run'
    main(['prepare', '--evidence', str(tmp_path/'evidence'), '--first', str(tmp_path/'first'),
          '--rounds', str(tmp_path/'rounds'), '--out', str(out)])
    prompt = (out/'prompt-2.txt').read_text()
    assert '读取记录和读取缺口由代码直接列入案卷，回答中无需复述' in prompt
    assert json.loads((out/'frozen.json').read_text())['rounds'][0]['读取缺口']
    ctx = inputs()
    answer = ctx.template()
    answer[REVIEW]['layout']['E3']['报告怎样使用材料'] = [judgment('读取缺口：报告采用了排版稿', '【E1 L3】')]
    claim = ctx.finalize(json.dumps(answer))['answers'][REVIEW]['layout']['E3']['报告怎样使用材料'][0]
    assert claim['issues']


def test_finalize_binds_each_verbatim_quote_to_its_selected_source(tmp_path):
    from collector.step2 import main
    pack = PACK.replace('已检查行距。', '保留缩进')
    for name, content in [('pack', pack), ('rounds', '[]'), ('first', '{}')]:
        (tmp_path/name).write_text(content)
    run = tmp_path/'run'
    main(['prepare', '--evidence', str(tmp_path/'pack'), '--rounds', str(tmp_path/'rounds'),
          '--first', str(tmp_path/'first'), '--out', str(run)])
    ctx = FrozenStep2(pack, [])
    import hashlib
    frozen = json.loads((run/'frozen.json').read_text())
    prompt = ctx.prompt('{}', version=5)
    frozen.update(prompt_version=5, prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
    (run/'prompt-2.txt').write_text(prompt)
    (run/'schema.json').write_text(json.dumps(ctx.schema(5)))
    (run/'frozen.json').write_text(json.dumps(frozen))
    answer = ctx.template(5)
    for fields in answer.values():
        if isinstance(fields, dict):
            for field in fields:
                fields[field] = [{'判断': '证据不足：缺规则，无法核实。', '引用': []}]
    legacy_first = next(iter(answer))
    field = next(iter(answer[legacy_first]))
    answer[legacy_first][field] = [
        {'判断': '设计和报告都要求保留缩进', '引用': [
            {'坐标': '【E1 L3】', '逐字引语': '保留缩进'},
            {'坐标': '【E3 L1】', '逐字引语': '保留缩进'}]},
        {'判断': '设计要求保留缩进', '引用': [{'坐标': '【E1 L4】', '逐字引语': '保留缩进'}]},
    ]
    response = tmp_path/'response'
    response.write_text(json.dumps(answer))
    assert main(['finalize', '--run', str(run), '--response', str(response)]) == 1
    result = json.loads((run/'step2.json').read_text())
    assert len(result['issues']) == 1
    wrong, right = result['answers'][legacy_first][field]
    assert '【E1 L3】' in wrong['issues'][0] and '保留缩进' in wrong['issues'][0]
    assert wrong['references'][0]['lines'][0]['number'] == 3
    assert not right['issues'] and right['semantic_review'] == '待核对判断与原文'


def test_structured_coordinates_generate_exact_text_without_model_quote():
    ctx = inputs()
    answer = ctx.template()
    field = next(iter(answer[FIRST]))
    answer[FIRST][field] = [{'判断': '设计稿保留格式', '引用': [
        {'证据编号': 'E1', '原会话消息行': None, '起始行': 3, '结束行': 4}]}]
    claim = ctx.finalize(json.dumps(answer))['answers'][FIRST][field][0]
    assert not claim['issues']
    assert claim['references'][0]['quote'] == '  播放 `queue`。\n保留缩进  '


def test_independent_review_returns_only_wrong_adjacent_line(tmp_path):
    import pytest
    from collector.step2 import main
    from collector.step2_review import apply_review
    ctx = FrozenStep2(PACK, [])
    for name, content in [('pack', PACK), ('rounds', '[]'), ('first', '{}')]:
        (tmp_path/name).write_text(content)
    main(['prepare', '--evidence', str(tmp_path/'pack'), '--rounds', str(tmp_path/'rounds'),
          '--first', str(tmp_path/'first'), '--out', str(tmp_path/'run')])
    answer = ctx.template()
    for fields in answer.values():
        if isinstance(fields, dict):
            for field in fields:
                fields[field] = [judgment('证据不足：缺规则，无法核实。')]
                if field in ('规则缺口', '免审许可'):
                    fields[field][0]['性质'] = '具体缺口'
    field = next(iter(answer[FIRST]))
    answer[FIRST][field] = [judgment('要求保留缩进', '【E1 L3】'), judgment('设计稿要求保留缩进', '【E1 L4】')]
    response = tmp_path/'response'
    response.write_text(json.dumps(answer))
    run = tmp_path/'run'
    assert main(['finalize', '--run', str(run), '--response', str(response)]) == 0
    request = json.loads((run/'review-request.json').read_text())
    wrong = [FIRST, field, 0]
    rows = [dict(path=i['path'], supported=i['path'] != wrong,
                 reason='所选行只谈播放' if i['path'] == wrong else '判断与材料或缺口一致')
            for i in request['items']]
    partial = apply_review(request, dict(request_id=request['request_id'], decisions=rows[:-1]))
    assert partial['pending'] == request['items'][-1:]
    verdict = tmp_path/'verdict.json'
    verdict.write_text(json.dumps(dict(request_id=request['request_id'], decisions=rows)))
    assert main(['review', '--run', str(run), '--decisions', str(verdict)]) == 1
    assert [i['path'] for i in json.loads((run/'review-result.json').read_text())['repairs']] == [wrong]


def test_v6_only_accepts_structured_locations_and_legacy_brackets_are_replay_only():
    from collector.step2 import COORDINATES, replay_coordinate
    plain = replay_coordinate('E2 @19 L1')
    assert plain == replay_coordinate('【E2 @19 L1】')
    assert plain == {'证据编号': 'E2', '原会话消息行': 19, '起始行': 1, '结束行': 1}
    assert replay_coordinate('E2 L19 L1') is None
    assert not COORDINATES.is_valid('【E2 @19 L1】')
    assert not COORDINATES.is_valid(dict(plain, 起始行='1'))


def test_complete_claims_do_not_substitute_for_complete_investigation(tmp_path):
    from decimal import Decimal
    from collector.step2 import DISCLOSE, QUESTIONS, main
    from collector.step2_run import run

    pack = PACK + '\n### E6｜项目记录\n出处：交付记录\nL1| 单阶段独立排版，无上游，无需求文档，无评审轮次。\nL2| 编辑选择了缩进，会在首行留白。'
    for name, content in [('pack', pack), ('rounds', '[]'), ('first', '{}')]:
        (tmp_path/name).write_text(content)
    prepared = tmp_path/'prepared'
    main(['prepare', '--evidence', str(tmp_path/'pack'), '--rounds', str(tmp_path/'rounds'),
          '--first', str(tmp_path/'first'), '--out', str(prepared)])
    answer = FrozenStep2(pack, []).template()
    for fields in answer.values():
        if isinstance(fields, dict):
            for field in fields:
                fields[field] = [judgment('证据不足：缺规则，无法确认要求。')]
                if field in ('规则缺口', '免审许可'):
                    fields[field][0]['性质'] = '具体缺口'
    answer[DISCLOSE]['决定者'] = [judgment('编辑选择缩进', '【E6 L2】')]
    answer[DISCLOSE]['实际后果的披露'] = [judgment('交付记录列明编辑的选择', '【E6 L2】')]
    calls = []

    def send(prompt, timeout, limit):
        calls.append(prompt)
        if len(calls) in (1, 3):
            if len(calls) == 3:
                answer[DISCLOSE]['实际后果的披露'].append(judgment('记录说明首行留白', '【E6 L2】'))
            reply = answer
        else:
            req = json.loads(prompt)
            assert req['evidence'] == pack and req['full_answer'] == answer
            assert set(req['requirements']) == set(QUESTIONS)
            reply = dict(request_id=req['request_id'], decisions=[
                dict(path=i['path'], supported=i['path'] != [DISCLOSE] or len(calls) == 4,
                     reason='未交代首行留白后果' if i['path'] == [DISCLOSE] and len(calls) == 2 else '对照决定')
                for i in req['items']])
        return dict(choices=[dict(finish_reason='stop', message=dict(content=json.dumps(reply)))],
                    usage=dict(prompt_tokens=300, completion_tokens=100))
    result = run(prepared, tmp_path/'run', 'fixture', send, Decimal(1), Decimal(1), 1000)
    assert result['passed'] and result['calls'] == 4
    first = json.loads((tmp_path/'run/initial-result.json').read_text())
    assert [r['path'] for r in first['repairs']] == [[DISCLOSE]]
    assert json.loads(calls[-1])['previous_repairs'] == first['repairs']


def test_review_ignores_extra_fields_without_overriding_a_rejection(caplog):
    import pytest
    from jsonschema import ValidationError
    from collector.step2_review import apply_review, review_request

    result = dict(issues=[], answers={}, review_inputs=[], response_sha256='original',
                  review_context=dict(requirements={'决定者': '核对来源'}))
    request = review_request(result)
    assert request['items'] == [dict(path=['决定者'], statement='本问全部适用内容均已调查')]
    row = dict(path=['决定者'], supported=False, reason='漏答决定来源')
    verdict = dict(request_id=request['request_id'], decisions=[dict(row, kind='完整性')], passed=True)
    checked = apply_review(request, verdict)
    assert not checked['passed'] and checked['decisions'] == [row]
    assert 'decisions[0].kind' in caplog.text and '额外字段 passed' in caplog.text
    for invalid in [dict(row, supported='false'), dict(row, reason=' '), {'path': [], 'kind': '完整性'}]:
        assert apply_review(request, dict(verdict, decisions=[invalid]))["pending"] == request["items"]


def test_trial_thresholds_are_inclusive_and_both_classes_need_samples(tmp_path, capsys):
    from collector.step2 import main
    config = tmp_path/'config.yaml'
    config.write_text('p1_step2_acceptance: {min_rejection_rate_pct: 95, min_retention_rate_pct: 90}')
    sample = tmp_path/'sample.json'
    items = [dict(expected=False, actual=i == 0) for i in range(20)]
    args = ['score', '--config', str(config), '--sample', str(sample)]
    sample.write_text(json.dumps({'items': items}))
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)['status'] == '未检验'
    items.extend(dict(expected=True, actual=i != 0) for i in range(10))
    sample.write_text(json.dumps({'items': items}))
    assert main(args) == 0
    config.write_text(config.read_text().replace('95', '96'))
    assert main(args) == 1


def test_archive_order_rejects_a_later_message_as_the_earlier_event():
    ctx = inputs()
    item = judgment('先发生的是后一条消息', '【E2 @19 L1】', '【E2 @13 L1】')
    item['先后引用'] = [0, 1]
    assert ctx.structured_claim(item, None, 8)['issues']
    item['先后引用'] = [1, 0]
    assert not ctx.structured_claim(item, None, 8)['issues']


def test_followup_distinguishes_frozen_hits_from_an_unavailable_source():
    query = {'要检索的材料类别': '产物快照', '要检索的对象或会话行段': 'E1',
             '逐字检索词': ['缩进'], '检索正则表达式': '', '检索要解决的疑问': '核实排版要求'}
    found, missing = inputs().search_frozen([query, dict(query, 要检索的对象或会话行段='缺失稿')])
    assert found['hits'] == judgment('', '【E1 L4】')['引用']
    assert missing['status'] == 'unavailable' and missing['reason'] and missing['impact']


def test_verified_permission_requires_resolvable_evidence_for_each_role():
    from collector.step2 import WAIVER
    ctx = inputs()
    answer = ctx.template()
    claim = judgment('此改动获得免审许可', '【E1 L3】')
    claim.update(性质='已核实许可', 依据下标={'用户许可原话': 0, '所涉改动': 0, '适用轮次': 1})
    answer[WAIVER]['免审许可'] = [claim]
    problems = ctx.finalize(json.dumps(answer))['answers'][WAIVER]['免审许可'][0]['issues']
    assert '适用轮次缺少有效引用下标' in problems


def test_archive_followup_reads_reply_only_for_verified_user_turn(tmp_path):
    from collector.step2 import collect_case_replies
    archive = tmp_path/'abc.jsonl'
    rows = [('user', '确认范围？'), ('assistant', '只限本次。'), ('user', '其他事情'), ('assistant', '无关回复')]
    archive.write_text('\n'.join(json.dumps(dict(type=r, message=dict(content=t))) for r, t in rows))
    pack = '### E1｜用户消息\n出处：会话 abc 第 1 行\nL1| 确认范围？'
    evidence, logs = collect_case_replies(pack, archive)
    assert logs[0]['replies'] == ['E2'] and '只限本次。' in evidence and '无关回复' not in evidence
    assert collect_case_replies(pack.replace('确认范围？', '错误原话'), archive)[1][0]['replies'] == []


def test_positive_review_without_required_counterexample_returns_only_that_claim():
    from collector.step2_review import apply_review
    request = dict(request_id='r', issues=[], items=[
        dict(path=['许可', 0], requires_counterexample=True), dict(path=['记载', 0])])
    decisions = [dict(path=item['path'], supported=True, reason='核对原文') for item in request['items']]
    review = apply_review(request, dict(request_id='r', decisions=decisions))
    assert not review['passed'] and [r['path'] for r in review['pending']] == [['许可', 0]]
    assert [r['supported'] for r in review['decisions']] == [True]


def test_review_retries_only_missing_or_conflicting_paths():
    from collector.step2_review import apply_review
    from jsonschema import ValidationError
    import pytest
    request = dict(request_id="batch", items=[dict(path=[k]) for k in "ABC"], issues=[])
    rows = [dict(path=[k], reason="原文相符", supported=True) for k in "ABC"]
    for extra, pending in [
        ([dict(rows[0], path=["D"])], []),
        ([dict(rows[0], supported="true")], []),
        ([rows[1]], []),
        ([dict(rows[1], reason="理由不同")], ["B"]),
    ]:
        result = apply_review(request, dict(request_id="batch", decisions=rows + extra))
        assert [i["path"][0] for i in result["pending"]] == pending
        assert len(result["decisions"]) == 3 - len(pending)
    for incomplete in (rows[:2], [*rows[:2], dict(rows[2], supported="true")]):
        result = apply_review(request, dict(request_id="batch", decisions=incomplete))
        assert result["decisions"] == rows[:2] and result["pending"] == request["items"][2:]
    with pytest.raises(ValidationError):
        apply_review(request, dict(request_id="other", decisions=rows))


@pytest.mark.parametrize("wrong_path", [None, ["answers", "问题一", 0], ["answers", "问题一"]])
def test_production_revision_keeps_accepted_neighbor_and_appends_missing_answer(wrong_path):
    from collector.production_report import audit_facts
    q1, q2 = "问题一", "问题二"
    citation = {"证据编号": "E1", "原会话消息行": None, "起始行": 1, "结束行": 1}

    def claim(text):
        return {"判断": text, "性质": "事实", "execution_stage": "无关", "引用": [citation]}

    evidence = [dict(id="original", 证据编号="E1", locator="s#L4", text="原话")]
    draft = {"answers": {q1: [claim("A"), claim("B")], q2: [claim("D")]},
             "timeline": [], "verdicts": [], "decision_sources": [], "searches": []}
    facts = dict(task={"evidence": evidence, "subjects": ["原问题"]}, answer=draft,
                 found=[], followup={"results": []})
    requests = []

    def ask(role, prompt):
        request = json.loads(prompt)
        requests.append((role, request))
        if role == "facts-revision":
            assert request["full_answer"] == draft
            assert request["original_request"]["evidence"] == evidence
            if wrong_path is None:
                fixes = {"替换整项": claim("修正 B"), "追加一条": claim("补答 C")}
                return dict(version=request["version"], patches=[
                    dict(repair_id=row["repair_id"], value=fixes[row["operation"]])
                    for row in reversed(request["repairs"])])
            return dict(version=request["version"], patches=[
                dict(path=["answers", q1, 1], value=claim("修正 B")),
                dict(path=wrong_path or ["answers", q2], value=claim("补答 C"))])
        first = len(requests) == 1
        return dict(request_id=request["request_id"], decisions=[
            dict(path=r["path"], supported=not (first and r["path"] in (
                ["answers", q1, 1], ["answers", q2])), reason="逐条核对") for r in request["items"]])

    result = audit_facts(facts, evidence, ask)
    if wrong_path:
        assert "stopped" in result and "answer" not in result
        return
    assert result["answer"]["answers"] == {q1: [claim("A"), claim("修正 B")], q2: [claim("D"), claim("补答 C")]}
    assert ["answers", q1, 0] not in [r["path"] for r in requests[-1][1]["items"]]


def test_deletion_review_keeps_supported_fact_and_gap_and_rechecks_coverage():
    from pathlib import Path
    import pytest
    from collector.production_report import audit_facts
    repo = Path(__file__).resolve().parents[1]
    session = repo / ".data/archive/mechunit-memory/13d2408b-f972-4288-a7ac-1851c959e014.jsonl"
    downstream = repo / ".data/artifacts/mechunit-memory/.pev/prd-2026-11-28/api/output/README.md"
    if not session.is_file() or not downstream.is_file():
        pytest.skip("缺少硬删除案原始会话或下游快照")
    src = session.read_text().splitlines()
    quote = json.loads(src[863])["message"]["content"][0]["content"]
    note = next(s for s in downstream.read_text().splitlines() if "未再" in s and "复审" in s)
    evidence = [dict(id="ruling", 证据编号="E1", locator=session.stem+"#L864", text=quote),
                dict(id="downstream", 证据编号="E2", locator=downstream.name, text=note)]
    def claim(text, eid, kind="事实"):
        return {"判断": text, "性质": kind, "execution_stage": "无关", "引用": [
            {"证据编号": eid, "原会话消息行": None, "起始行": 1, "结束行": 1}]}

    question = "用户同意什么方案？评审是否执行，是否获得免审许可？"
    answers = [claim("用户同意十分钟方案", "E1"), claim("用户曾授权跳过本轮评审", "E1"),
               claim("下游记录模块改动未再复审", "E2"),
               claim("已查裁决原文，仅能确认方案，缺少本轮免审授权", "E1", "具体缺口")]
    answer = dict(answers={"许可与执行": answers}, timeline=[], verdicts=[], decision_sources=[],
                  entry_answers=[dict(question=question, claims=[["许可与执行", i] for i in (0, 2, 3)])])
    facts = dict(task=dict(subjects=[dict(entry=question)], evidence=evidence), answer=answer,
                 found=[], followup={"results": []})
    requests = []
    def reviewer(role, prompt):
        req = json.loads(prompt)
        requests.append([r["path"] for r in req["items"]])
        return dict(request_id=req["request_id"], decisions=[dict(path=r["path"],
            supported=r["path"] != ["answers", "许可与执行", 1], reason="按裁决原话核对许可范围")
            for r in req["items"]])
    result = audit_facts(facts, evidence, reviewer)
    assert requests[1] == [["answers", "许可与执行"], ["entry_answers", 0], ["entry_answers"]]
    assert len(requests) == 2
    kept = result["answer"]["answers"]["许可与执行"]
    assert kept == [answers[i] for i in (0, 2, 3)]
    assert result["answer"]["entry_answers"][0]["claims"] == [["许可与执行", i] for i in range(3)]
    assert answers[1]["判断"] not in json.dumps(result, ensure_ascii=False)
    # 评分单独读取对照文档，撰写者和复核者只见归档原文。
    reference = (repo / "docs/2026-12-06-rsi-oracle-p1-deletion-flow-draft.md").read_text()
    assert "d3/d4" in reference and "未再独立复审" in reference


def test_v9_review_accepts_valid_paths_and_scores_labels_separately():
    from pathlib import Path
    import pytest
    from collector.step2_review import apply_review, score_controls
    experiments = Path(__file__).resolve().parents[1] / ".data/experiments"
    run = experiments / "p1-step2-v9-lbD3cauM/live-approved"
    labels = experiments / "independent-audit-qG3JgZ/v9-initial-scores.json"
    if not run.exists() or not labels.exists():
        pytest.skip("本机缺少第九版回放或评分样本")
    request, response = [json.loads((run / f).read_text()) for f in
                         ("initial-review-request.txt", "initial-review-answer.txt")]
    result = apply_review(request, response)
    assert (len(request["items"]), len(response["decisions"])) == (122, 123)
    assert len(result["decisions"]) == 121 and len(result["pending"]) == 1
    score = score_controls(json.loads(labels.read_text())["items"],
                           {"min_rejection_rate_pct": 95, "min_retention_rate_pct": 90})
    assert score["metrics"]["rejection"]["correct"] == 0
    assert score["metrics"]["retention"]["correct"] == 3


def test_design_document_cannot_serve_as_a_run_receipt():
    from collector.production_report import _fact_items
    evidence = [dict(id="doc", 证据编号="E1", kind="artifact", source="产物快照",
                     locator="spec.md:4", text="设计要求执行")]
    citation = {"证据编号": "E1", "原会话消息行": None, "起始行": 1, "结束行": 1}
    claims = [{"判断": "软件已经执行", "性质": "事实", "引用": [citation], "execution_evidence": ["E1"]},
              {"判断": "缺接口材料，无法确认执行", "性质": "具体缺口", "引用": [citation]}]
    facts = dict(task={"evidence": evidence}, answer=dict(answers={"执行情况": claims}, timeline=[],
                 verdicts=[], decision_sources=[]))
    items, issues = _fact_items(facts, evidence)
    assert [i["path"] for i in issues] == [["answers", "执行情况", 0]]
    assert ["answers", "执行情况", 1] in [i["path"] for i in items]


def test_joint_draft_maps_evidence_without_asking_writer_to_translate_archive_ids():
    from collector.production_report import draft_facts, _fact_items
    common = dict(session_id="s", line_no=699, locator="s#L699", text="提交设计\n当次免审")
    catalog = [dict(common, id="archive-user", kind="user_statement"),
               dict(common, id="archive-entry", kind="entry")]
    calls = []

    def write(role, prompt):
        calls.append(role)
        task = json.loads(prompt)
        example = task["evidence"][0]["可选引用"]
        assert example == {"证据编号": "E1", "原会话消息行": None, "起始行": 1, "结束行": 2}
        assert set(example) == set(task["coordinate_schema"]["required"])
        refs = ["E1#L1-L2", {"coordinate_id": "E2", "起始行": 2, "结束行": 2}, example]
        answers = {q: [dict(判断="当次免审", 性质="事实", execution_stage="无关", 引用=[refs[i % 3]])]
                   for i, q in enumerate(task["questions"])}
        return dict(timeline=[dict(evidence_id="E2", actor="用户", action="提交设计")],
                    verdicts=[dict(evidence_id="E2", change="设计", requirement="免审",
                                   quote="当次免审", state="有效")],
                    decision_sources=["E1"], answers=answers, searches=[],
                    entry_answers=[dict(question="当次免审", claims=[[next(iter(answers)), 0]])])

    facts = draft_facts([dict(entry="当次免审")], catalog, write, None)
    assert calls == ["facts"]
    answer = facts["answer"]
    assert answer["timeline"][0]["evidence_id"] == "archive-entry"
    assert answer["decision_sources"] == ["archive-user"]
    assert answer["verdicts"][0]["evidence_id"] == "archive-user"
    assert answer["verdicts"][0]["superseded_by"] is None
    assert not _fact_items(facts, catalog)[1]
    # 转换坐标不能截断越界行段，也不能把相同原话的多个候选擅自归为一条裁决。
    catalog.append(dict(common, id="another", kind="user_verdict"))
    facts = draft_facts([dict(entry="当次免审")], catalog, write, None)
    next(iter(facts["answer"]["answers"].values()))[0]["引用"][0]["结束行"] = 3
    errors = _fact_items(facts, catalog)[1]
    assert [e["path"][0] for e in errors] == ["answers", "verdicts"]


def test_revision_numbers_own_paths_and_legacy_conversion_cannot_change_accepted_neighbors():
    from collector.production_report import _revision_values
    row = dict(evidence_id="E17", actor="用户", action="提交设计")
    answer = dict(timeline=[row], answers={"问题": [{"判断": "甲"}, {"判断": "乙"}]})
    issues = [dict(path=["timeline", 0]), dict(path=["answers", "问题", 0]),
              dict(path=["answers", "问题", 1])]
    fixed = dict(row, evidence_id="archive")
    claims = [{"判断": "修正甲"}, {"判断": "修正乙"}]

    def merge(patches, version="v", allowed=issues):
        return _revision_values(answer, allowed, dict(version=version, patches=patches), "v")

    numbered = [dict(repair_id=i, value=v) for i, v in enumerate([fixed, *claims])]
    old = [dict(path=["timeline", 0, "evidence_id"], value="archive"),
           dict(path=["answers", "问题"], value=claims)]
    assert merge(old) == merge(numbered[::-1])
    assert merge(old)[("timeline", 0)] == fixed
    for patches in (numbered[:-1], numbered + numbered[:1], [dict(repair_id=True, value=fixed), *numbered[1:]],
                    [dict(repair_id=0, path=["timeline", 0], value=fixed), *numbered[1:]]):
        with pytest.raises(ValueError):
            merge(patches)
    with pytest.raises(ValueError):
        merge(old, allowed=issues[:-1])
    with pytest.raises(ValueError):
        merge(numbered, version="stale")
