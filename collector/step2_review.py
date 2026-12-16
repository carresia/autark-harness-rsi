"""Offline exchange with an independent reviewer of step-two claims."""
import hashlib
import json
import logging

from jsonschema import Draft202012Validator


def review_request(result, *, legacy_kind=False, check_inferences=True, retained=()):
    items, repairs = [], list(result['issues'])
    def visit(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, [*path, key])
            return
        for i, claim in enumerate(value):
            claim_path = [*path, i]
            if any(problem['path'][:len(claim_path)] == claim_path for problem in repairs):
                continue
            items.append(dict(path=claim_path, statement=claim['statement'], references=claim['references']))

    visit(result['answers'], [])
    request = dict(instruction='独立逐项比较判断与各引用的原文及出处。多来源归因逐一核对。'
                   '材料不足时只可支持明确陈述的缺口。超出证据或错引的判断退回并说明原因。'
                   '按原路径逐项返回 path、supported（布尔值）、reason，保留 request_id。',
                   items=items, issues=repairs, review_inputs=result['review_inputs'],
                   response_sha256=result['response_sha256'])
    if 'review_context' in result:
        context = result['review_context']
        request.update(context)
        for question in context['requirements']:
            item = dict(path=[question], statement='本问全部适用内容均已调查')
            if legacy_kind:
                item['kind'] = '完整性'
            items.append(item)
        request['instruction'] += (
            '逐条主张判断所选原文是否支持。另对每个完整性路径，从完整冻结证据、轮次、'
            '调查要求与完整回答独立判断是否答全，指出具体漏答。supported 表示该项通过。'
            '证据足够时不得以缺证搪塞。缺证须写明缺什么及影响；不适用须有依据。'
            '只列委派不能证明实际读取；仅有分工不能断定唯一归属。每个决定给出可核对的理由。')
        if not legacy_kind:
            request['instruction'] += '仅含问题名的 path 表示检查整问是否答全。'
        if result.get('protocol_version', 0) >= 8:
            request['search_results'] = result['search_results']
            request['instruction'] += (
                '从冻结证据逐项列查用户疑问和纠正，核实回答中各自的调查结果。核对已识别前提和补查结果。'
                '具体缺口须交代范围、材料及影响。事实可独立于根因成立，根因或越权裁决退回。'
                '核对每项所指的角色、版本、事件先后和轮次，区分文档、实现、执行。'
                '退回理由逐项指出可保留部分及须修订部分。'
                '返回 JSON 对象 {"request_id":"复制本次ID","decisions":[{"path":["复制原路径"],'
                '"supported":true,"reason":"具体依据"}]}。判定列表必须命名 decisions，不能命名 items。')
        elif check_inferences and not legacy_kind:
            request['instruction'] += (
                '逐句拆分事实与推断，分别检查每一部分。引文须匹配作出决定的人、阶段、轮次及版本。'
                '认定甲促成乙，核对甲乙的时间顺序和把两者联系起来的当时记录；仅有先后或内容相似不足以归因。'
                '认定越权或扩大许可，核对当时有效的授权边界、适用条件、具体动作与授权原话；事后纠正不能单独证明越权。'
                '区分设计文档改动、程序实现与实际执行。任一实质推断缺依据，该条 supported 填 false，'
                'reason 分别指出应保留的事实、应退回的推断及缺少的依据。已有充分直接证据的判断应保留。')
        if result.get('protocol_version', 0) >= 9:
            from .step2 import REMAINS, SCOPE_FIELDS
            request['instruction'] += (
                '先从用户原话逐项列出疑问与纠正，再对照回答；每个“原话核对”路径单独判定，'
                'reason 逐项列出调查结果所在位置或已执行补查的范围、缺什么和影响。'
                '免审许可与规则缺口字段逐句比较性质和实际断言。材料记载只支持转述，'
                '若实际断言更强，即使自标材料记载或具体缺口也应退回。对已核实断言，'
                '另返回非空 counterexample 字符串：给出也符合原文的较弱解释，并说明哪项直接证据排除它；'
                '排除不了就退回该断言，保留较弱事实。')
            for item in items:
                path = item['path']
                if len(path) == 3 and path[1] in SCOPE_FIELDS:
                    claim = context['full_answer'][path[0]][path[1]][path[2]]
                    if isinstance(claim, dict) and claim.get('性质') == SCOPE_FIELDS[path[1]][0]:
                        item['requires_counterexample'] = True
            try:
                first = json.loads(context['first'])
            except (ValueError, TypeError):
                first = None
            timeline = first.get('时间线') if isinstance(first, dict) else None
            for i, event in enumerate(timeline if isinstance(timeline, list) else []):
                if isinstance(event, dict) and event.get('用户原话'):
                    items.append(dict(path=[REMAINS, '原话核对', str(i)], statement=event['用户原话'],
                                      source=event.get('位置')))
        if 'previous_repairs' in result:
            request['previous_repairs'] = result['previous_repairs']
            request['instruction'] += '逐条核对前次退回原因及关联结论；删除难证判断而没有回答原问题仍须退回。'
    if retained:
        paths = {tuple(row['path']) for row in retained}
        request['items'] = [row for row in items if tuple(row['path']) not in paths]
        request['retained'] = retained
        request['instruction'] += '核对修订对其他问题的影响。若已保留事实受影响，在所属整问路径退回并指明该事实路径。'
    request['request_id'] = hashlib.sha256(json.dumps(request, ensure_ascii=False,
                                                      sort_keys=True).encode()).hexdigest()
    return request


def apply_review(request, verdict):
    decision = {'type': 'object', 'required': ['path', 'supported', 'reason'],
                'properties': {
                    'path': {'type': 'array', 'items': {'type': ['string', 'integer']}},
                    'supported': {'type': 'boolean'}, 'reason': {'type': 'string', 'pattern': r'\S'}}}
    Draft202012Validator({'type': 'object', 'required': ['request_id', 'decisions'],
                          'properties': {
                              'request_id': {'const': request['request_id']},
                              'decisions': {'type': 'array'}}}).validate(verdict)
    expected = {tuple(item['path']): item for item in request['items']}
    repairs = list(request['issues'])
    logger = logging.getLogger(__name__)
    for field in verdict.keys() - {'request_id', 'decisions'}:
        logger.warning('复核回复忽略额外字段 %s', field)
    validator = Draft202012Validator(decision)
    received = {}
    conflicts = set()
    for index, row in enumerate(verdict['decisions']):
        if not validator.is_valid(row) or any(type(k) not in (int, str) for k in row['path']):
            continue
        path = tuple(row['path'])
        item = expected.get(path)
        if item is None:
            continue
        for field in row.keys() - decision['properties'].keys() - {'counterexample'}:
            logger.warning('复核回复忽略额外字段 decisions[%d].%s', index, field)
        normalized = {key: row[key] for key in decision['properties']}
        if item.get('requires_counterexample'):
            alternative = row.get('counterexample')
            if not isinstance(alternative, str) or not alternative.strip():
                continue
            normalized['counterexample'] = alternative
        if path in received and received[path] != normalized:
            conflicts.add(path)
        else:
            received[path] = normalized
    decisions, pending = [], []
    for path, item in expected.items():
        if path in conflicts or path not in received:
            pending.append(item)
            continue
        row = received[path]
        decisions.append(row)
        if not row['supported']:
            repairs.append(dict(**item, error=row['reason']))
    return dict(request_id=request['request_id'], decisions=decisions, pending=pending,
                repairs=repairs, passed=not repairs and not pending)


def score_controls(items, thresholds):
    """Score a labelled trial set. True denotes a decision to retain the claim."""
    Draft202012Validator({
        'type': 'array', 'items': {'type': 'object', 'required': ['expected', 'actual'],
                                   'properties': {k: {'type': 'boolean'} for k in ('expected', 'actual')}}
    }).validate(items)
    metrics = {}
    for name, expected in [('rejection', False), ('retention', True)]:
        threshold = thresholds[f'min_{name}_rate_pct']
        if type(threshold) not in (int, float) or not 0 <= threshold <= 100:
            raise ValueError(f'{name} 阈值须为 0 到 100 的百分数')
        labelled = [item for item in items if item['expected'] == expected]
        correct = sum(item['actual'] == expected for item in labelled)
        total = len(labelled)
        metrics[name] = dict(correct=correct, total=total, rate_pct=100 * correct / total if total else None,
                             min_pct=threshold, meets=100 * correct >= threshold * total if total else None)
    if any(metric['total'] == 0 for metric in metrics.values()):
        status = '未检验'
    else:
        status = '通过' if all(metric['meets'] for metric in metrics.values()) else '未通过'
    return dict(status=status, metrics=metrics)
