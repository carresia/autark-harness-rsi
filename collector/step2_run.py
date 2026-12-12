"""Run one approved offline case in fresh model sessions."""
import argparse
import hashlib
import json
import signal
import time
import urllib.request
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from .llm import load_llm_config
from .step2 import CURRENT_VERSION, FrozenStep2, QUESTIONS, RULE_REQUIREMENT, unique_fields
from .step2_review import apply_review, review_request


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def save(path, value):
    with path.open('x') as out:
        out.write(value if isinstance(value, str) else encode(value))


def at(value, path):
    for key in path:
        value = value[key]
    return value


def run(prepared, out, model, send, input_rate, output_rate, max_tokens):
    start = time.monotonic()
    out.mkdir(parents=True, exist_ok=False)
    state = dict(start=datetime.now().astimezone().isoformat(), model=model, calls=0,
                 passed=False, cost_upper_cny='0', valid=[], repairs=[], input_rate=str(input_rate),
                 output_rate=str(output_rate), max_tokens=max_tokens)
    def request(label, prompt):
        remaining = 2400 - (time.monotonic() - start)
        # Each UTF-8 byte is a conservative token bound for the byte-level tokenizer.
        bound = ((len(prompt.encode()) + 128) * input_rate + max_tokens * output_rate) / 10**6
        if remaining <= 0 or state['calls'] >= 4 or Decimal(state['cost_upper_cny']) + bound > 10:
            raise ValueError('剩余时间、次数或费用不足')
        save(out/(label + '-request.txt'), prompt)
        state['calls'] += 1
        state['pending_cost_upper_cny'] = str(bound)
        response = send(prompt, remaining, max_tokens)
        save(out/(label + '-receipt.json'), response)
        raw = response['choices'][0]['message']['content']
        save(out/(label + '-answer.txt'), raw)
        usage = response['usage']
        cost = (usage['prompt_tokens'] * input_rate + usage['completion_tokens'] * output_rate) / 10**6
        state['cost_upper_cny'] = str(Decimal(state['cost_upper_cny']) + cost)
        del state['pending_cost_upper_cny']
        if response['choices'][0]['finish_reason'] != 'stop' or time.monotonic() - start >= 2400:
            raise ValueError('响应未完整结束或已超时')
        return raw

    try:
        if min(input_rate, output_rate, max_tokens) <= 0:
            raise ValueError('计价与输出额度必须为正')
        frozen = json.loads((prepared/'frozen.json').read_text())
        ctx = FrozenStep2(frozen['evidence'], [])
        ctx.rounds = frozen['rounds']
        for row in ctx.rounds:
            ctx.stages.setdefault(row['阶段'], []).append(row['报告编号'])
        prompt = ctx.prompt(frozen['first'], frozen['relationship'])
        if (frozen['prompt_version'] != CURRENT_VERSION or prompt != (prepared/'prompt-2.txt').read_text()
                or hashlib.sha256(prompt.encode()).hexdigest() != frozen['prompt_sha256']
                or ctx.schema() != json.loads((prepared/'schema.json').read_text())):
            raise ValueError('冻结输入与当前版本不一致')
        save(out/'frozen.json', frozen)
        raw = request('generate', prompt)
        previous = None
        for label in ('initial', 'revised'):
            answer = json.loads(raw, object_pairs_hook=unique_fields)
            checked = ctx.finalize(raw)
            if previous is not None:
                for repair in state['repairs']:
                    if 'statement' in repair and isinstance(repair['path'][-1], int):
                        at(answer, repair['path'])  # A returned claim cannot disappear on revision.
                for item in state['valid']:
                    if item['path'] and isinstance(item['path'][-1], int):
                        if at(answer, item['path']) != at(previous, item['path']):
                            raise ValueError('修订改动了已成立的判断')
            checked.update(review_context=dict(requirements=QUESTIONS, rule_coverage=RULE_REQUIREMENT,
                           full_answer=answer, first=frozen['first'], evidence=ctx.evidence),
                           response_sha256=hashlib.sha256(raw.encode()).hexdigest())
            if previous is not None:
                checked['previous_repairs'] = state['repairs']
            save(out/(label+'-checked.json'), checked)
            review = review_request(checked)
            retained = []
            if previous is not None:
                affected = {issue['path'][0] for issue in state['repairs'] if issue['path']}
                if any(not issue['path'] for issue in state['repairs']):
                    affected = set(QUESTIONS)
                retained = [row for row in state['valid'] if isinstance(row['path'][-1], int)
                            and row['path'][0] not in affected]
                review = review_request(checked, retained=retained)
            verdict = json.loads(request(label+'-review', encode(review)), object_pairs_hook=unique_fields)
            result = apply_review(review, verdict)
            result['decisions'].extend(retained)
            save(out/(label+'-result.json'), result)
            state.update(passed=result['passed'], repairs=result['repairs'],
                         valid=[row for row in result['decisions'] if row['supported']])
            if result['passed'] or label == 'revised':
                break
            previous = answer
            raw = request('revision', encode(dict(
                instruction='返回完整修订回答。仅修复退回项。已成立主张保留原路径及原文，补答追加。不得删除难证内容逃避原问题。',
                original_request=prompt, previous_answer=answer, repairs=result['repairs'], search_results=checked['search_results'])))
    except Exception as exc:
        state.update(passed=False, stopped=str(exc))
    finally:
        state.update(end=datetime.now().astimezone().isoformat(), elapsed_seconds=time.monotonic()-start)
        if state['elapsed_seconds'] >= 2400:
            state.update(passed=False, stopped='达到时间上限')
        save(out/'result.json', state)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('prepared', 'out', 'config'):
        parser.add_argument('--'+key, type=Path, required=True)
    for key in ('input-rate', 'output-rate'):
        parser.add_argument('--'+key, type=Decimal, required=True, help='人民币元/百万 token，输入按未缓存上限')
    parser.add_argument('--model', required=True)
    parser.add_argument('--max-tokens', type=int, required=True)
    args = parser.parse_args()
    cfg = load_llm_config(args.config)
    if not cfg:
        parser.error('缺模型凭据')

    def deadline(signum, frame):
        raise TimeoutError('达到本案时间上限')

    def send(prompt, timeout, max_tokens):
        body = dict(model=args.model, messages=[dict(role='user', content=prompt)],
                    response_format=dict(type='json_object'), max_tokens=max_tokens)
        req = urllib.request.Request(cfg.base_url.rstrip('/')+'/chat/completions',
                                     data=encode(body).encode(), headers={
                                         'Authorization': 'Bearer '+cfg.api_key, 'Content-Type': 'application/json'})
        previous = signal.signal(signal.SIGALRM, deadline)
        signal.setitimer(signal.ITIMER_REAL, timeout)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.load(response)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    result = run(args.prepared, args.out, args.model, send, args.input_rate, args.output_rate, args.max_tokens)
    return int(not result['passed'])


if __name__ == '__main__':
    raise SystemExit(main())
