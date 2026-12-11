"""Offline exchange with an independent reviewer of step-two claims."""
import hashlib
import json
import logging

from jsonschema import Draft202012Validator


def review_request(result, *, legacy_kind=False, check_inferences=True):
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
        if check_inferences and not legacy_kind:
            request['instruction'] += (
                '逐句拆分事实与推断，分别检查每一部分。引文须匹配作出决定的人、阶段、轮次及版本。'
                '认定甲促成乙，核对甲乙的时间顺序和把两者联系起来的当时记录；仅有先后或内容相似不足以归因。'
                '认定越权或扩大许可，核对当时有效的授权边界、适用条件、具体动作与授权原话；事后纠正不能单独证明越权。'
                '区分设计文档改动、程序实现与实际执行。任一实质推断缺依据，该条 supported 填 false，'
                'reason 分别指出应保留的事实、应退回的推断及缺少的依据。已有充分直接证据的判断应保留。')
        if 'previous_repairs' in result:
            request['previous_repairs'] = result['previous_repairs']
            request['instruction'] += '逐条核对前次退回原因及关联结论；删除难证判断而没有回答原问题仍须退回。'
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
                              'decisions': {'type': 'array', 'items': decision}}}).validate(verdict)
    expected = {tuple(item['path']): item for item in request['items']}
    repairs = list(request['issues'])
    logger = logging.getLogger(__name__)
    for field in verdict.keys() - {'request_id', 'decisions'}:
        logger.warning('复核回复忽略额外字段 %s', field)
    decisions = []
    for index, row in enumerate(verdict['decisions']):
        for field in row.keys() - decision['properties'].keys():
            logger.warning('复核回复忽略额外字段 decisions[%d].%s', index, field)
        decisions.append({field: row[field] for field in decision['properties']})
        item = expected.pop(tuple(row['path']), None)
        if item is None:
            raise ValueError('复核路径重复或不属于本次请求')
        if not row['supported']:
            repairs.append(dict(**item, error=row['reason']))
    if expected:
        raise ValueError('缺少判断的复核结果')
    return dict(request_id=request['request_id'], decisions=decisions,
                repairs=repairs, passed=not repairs)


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
