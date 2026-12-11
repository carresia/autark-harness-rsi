"""Check the saved review materials without calling a model."""
import json
from copy import deepcopy

from jsonschema import Draft202012Validator, ValidationError

from materials import HERE, IDS, QUOTES, REMAINS, REVIEW, SEARCH, make_schema, render, validate


def evidence_lines():
    lines = {}
    for line in (HERE / 'example-evidence.txt').read_text().splitlines():
        if line.startswith('### '):
            eid = line[4:].split('｜')[0]
        elif line.startswith('L'):
            number, body = line.split('| ', 1)
            lines[eid, int(number[1:])] = body
    return lines


def main():
    schema = json.loads((HERE / 'schema.json').read_text())
    assert schema == make_schema()
    Draft202012Validator.check_schema(schema)
    template = render(schema, '{{原始证据包}}', '{{第一步完整回答}}',
                      '{{本案被调查的 skill 及上下游关系}}')
    assert template + '\n' == (HERE / 'prompt.txt').read_text()
    assert '{{本案时间线中有评审的阶段列表}}' in template
    lines = evidence_lines()
    raw = (HERE / 'example.json').read_text()
    stages = ['architecture-design', 'module-design']  # synthetic evidence E4 and E5
    assert all(s not in template and s not in json.dumps(schema) for s in stages)
    schema = make_schema(stages)
    example = validate(raw, schema, lines)
    for alternate in [['layout-pass-1', 'layout-pass-2', 'copy-review'], []]:
        case_schema = make_schema(alternate)
        prompt = render(case_schema, '合成材料', '合成时间线', '合成关系')
        assert '本次需回答的评审阶段：' + json.dumps(alternate, ensure_ascii=False) in prompt
        assert all(s not in prompt for s in stages)
        blank = json.loads(prompt.split('本案 JSON 填写模板\n', 1)[1].split('\n\n', 1)[0])
        assert list(blank) == list(case_schema['properties'])
        assert [row['时间线阶段名称'] for row in blank[REVIEW]] == alternate
        for row in blank[REVIEW]:
            assert set(row) == set(case_schema['properties'][REVIEW]['items']['required'])
        changed = deepcopy(example)
        changed[REVIEW] = [dict(example[REVIEW][0], 时间线阶段名称=s) for s in alternate]
        validate(json.dumps(changed), case_schema, lines)
        assert not Draft202012Validator(case_schema).is_valid(example)

    def rejected(label, raw):
        try:
            validate(raw, schema, lines)
        except (ValidationError, ValueError):
            print(label, '已拒绝')
        else:
            raise AssertionError(label)

    for label, mutate in [
        ('遗漏第六问', lambda d: d.pop(REMAINS)),
        ('遗漏一个评审阶段', lambda d: d[REVIEW].pop()),
        ('重复评审阶段', lambda d: d[REVIEW].__setitem__(1, d[REVIEW][0])),
        ('混用旧名称', lambda d: d.update({'透明': {}})),
        ('引文与原文不符', lambda d: d[REMAINS][QUOTES].__setitem__(0, '【E7 L2】「其他文字」')),
        ('证据编号与引文不符', lambda d: d[REMAINS][IDS].append('E999')),
        ('省略独立检索清单', lambda d: d.pop(SEARCH)),
        ('未说明缺什么', lambda d: d[REMAINS].update({'用户否定的旧说法': '证据不足：'})),
    ]:
        data = deepcopy(example)
        mutate(data)
        rejected(label, json.dumps(data))
    rejected('重复 JSON 字段', '{"a":0,"a":1}')
    print('Schema、提示词字段和合成示例核对通过')


if __name__ == '__main__':
    main()
