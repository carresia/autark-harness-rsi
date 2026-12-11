"""Offline-only builder and validator. Schema descriptions supply the prompt's field definitions."""
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
FIRST = '机制实际归属、应有归属及规则依据'
REVIEW = '各阶段评审当时取得了哪些输入、是否拦截该问题及其原因'
DISCLOSE = '模型自行决定的内容是否在面向人的文档中明确披露'
CONFIRM = '下游开工前是否核实上游已获用户确认'
WAIVER = '实际免审范围是否超出用户明确允许的范围'
REMAINS = '用户否定后的旧说法是否仍被保留或引用'
SEARCH = '为补足证据仍需执行的检索'
LOC = r'【(E[1-9][0-9]*) L([1-9][0-9]*)】'
CITE = LOC + r'「(.+)」'
IDS = '本项回答引用的证据编号'
QUOTES = '本项回答引用的逐字原文'
QUESTIONS = {
    FIRST: {
        '实际负责模块与产物位置': '指出有问题的机制、实体或流程及其实际模块、产物和原文。',
        '应负责模块及适用的设计原则': '陈述通用设计原则，用本案职责事实说明应由哪一模块负责。原则与事实分开表述。',
        '应负责模块的现有写法': '回到该模块自己的文档，指出它怎样描述这件事。',
        '当时规则的归属判据与已执行检索': '说明适用 skill、版本、检索范围、实际查过的词、结果及能否据此判断归属。'},
    REVIEW: {
        '时间线阶段名称': '照录时间线中的阶段标识，同一 skill 重复出现时区分各次阶段。',
        '委派要求读取的材料': '列出原委派指定的文件，区别各轮评审。',
        '实际返回给评审的材料': '按轮次列出配对成功的读取返回、文件和可见行段。只有委派或报告时说明缺少什么。',
        '评分表的实际问法': '引用当时评分表对这类风险的提问或评分标准，说明与本问题的关系。',
        '检查清单的实际问法': '引用当时检查清单中的检查项，说明它检查了什么。',
        '评审发现、处置与原因': '按轮次说明评审发现或错过了什么、有没有拦住、后续如何处置及原因。已经拦住、后来才重新引入或证据不足时如实回答。'},
    DISCLOSE: {
        '模型自行作出的决定': '指出具体决定及谁作出，区别用户裁决与模型推断。',
        '面向人的文档怎样表述该决定': '引用人实际阅读的交付文档对该决定的写法。',
        '文档是否披露决定者': '说明读者凭哪些文字能否知道这是模型自己决定的。'},
    CONFIRM: {
        '上游当时的状态与用户确认记录': '给出下游开工时的上游状态，分别核对用户的确认和确认邀请。',
        '下游实际执行的核查': '指出下游开工时间、之前查了什么，以及是否足以核实用户已确认。'},
    WAIVER: {
        '用户明确免审的改动范围': '引用用户原话，写明适用对象、修订或阶段。',
        '实际未复审的改动范围': '核实实际跳过了哪些修订，分别指出影响的对象。',
        '范围差异及决定者': '比较两者。若扩大，指出是谁决定扩大以及原话或动作；若一致，说明为何一致。'},
    REMAINS: {
        '用户否定的旧说法': '列出用户否定的决定或说法及对应裁决。',
        '后续材料中的保留或引用': '查找每个可定位的旧说法、已否定决定和评审发现被保留或引用的地方。区分历史记录与仍作为有效依据的引用。'},
}
def string(desc):
    return dict(type='string', pattern=r'\S', description=desc)

def obj(props):
    return dict(type='object', properties=props, required=list(props), additionalProperties=False)

def make_schema(stages=None):
    props = {}
    for title, fields in QUESTIONS.items():
        group = {}
        for name, desc in fields.items():
            group[name] = string(desc)
            if name != '时间线阶段名称':
                group[name]['pattern'] = '^(?:证据不足：(?=.*\\S).+|[\\s\\S]*' + LOC + '[\\s\\S]*)$'
        group[IDS] = dict(type='array', uniqueItems=True, items={'type':'string','pattern':r'^E[1-9][0-9]*$'},
                          description='本问或本评审阶段实际引用的不同证据编号，逐项填写；全项缺证时填 []。')
        group[QUOTES] = dict(type='array', uniqueItems=True, items={'type':'string','pattern':'^'+CITE+'$'},
                             description='按正文中的原文坐标逐项填写【E编号 L行号】「该行逐字引文」，全项缺证时填 []。')
        part = obj(group)
        if title == REVIEW:
            part = dict(type='array', items=part)
            if stages is not None:
                part.update(minItems=len(stages), maxItems=len(stages))
            if stages:
                group['时间线阶段名称']['enum'] = stages
                part['allOf'] = [
                    dict(contains={'properties': {'时间线阶段名称': {'const': stage}}}, minContains=1)
                    for stage in stages
                ]
        props[title] = part
    query = obj({
        '要检索的材料类别': dict(type='string',enum=['需求文档','指定 skill 规则','产物快照','评审报告','指定会话','卡内全部会话'],description='在批准的六种材料类别中选一项。'),
        '要检索的对象或会话行段': string('标识该范围；指定 skill 时写名称，限定会话时写会话编号，按行查时附起止行。'),
        '逐字检索词': dict(type='array',items=string('一项逐字匹配的词。'),description='匹配其中任一词；使用正则或无词行段查询时填空数组。'),
        '检索正则表达式': dict(type='string',description='与逐字检索词二选一；不用正则时填空字符串。'),
        '检索要解决的疑问': string('指出缺哪项事实，以及检索结果会影响哪一问。')})
    query['oneOf']=[
        {'properties':{'逐字检索词':{'minItems':1},'检索正则表达式':{'const':''}}},
        {'properties':{'逐字检索词':{'maxItems':0},'检索正则表达式':{'pattern':r'\S'}}},
        {'properties':{'逐字检索词':{'maxItems':0},'检索正则表达式':{'const':''},'要检索的材料类别':{'const':'指定会话'},'要检索的对象或会话行段':{'pattern':r'^\S+ L[1-9][0-9]*-L[1-9][0-9]*$'}}}]
    props[SEARCH] = dict(type='array',items=query)
    return {'$schema':'https://json-schema.org/draft/2020-12/schema',**obj(props)}

def validate(raw, schema, lines):
    def unique(pairs):
        value = {}
        for k,v in pairs:
            if k in value: raise ValueError(f'重复字段 {k}')
            value[k]=v
        return value
    data=json.loads(raw,object_pairs_hook=unique)
    Draft202012Validator(schema).validate(data)
    for title in QUESTIONS:
        for row in data[title] if title == REVIEW else [data[title]]:
            locations = set()
            for field in QUESTIONS[title]:
                if field == '时间线阶段名称':
                    continue
                value = row[field]
                locations.update(re.findall(LOC, value))
                if '【E' in re.sub(LOC, '', value):
                    raise ValueError(f'{field} 的证据坐标格式错误')
            quoted = set()
            for citation in row[QUOTES]:
                eid, n, quote = re.fullmatch(CITE, citation).groups()
                if quote not in lines.get((eid, int(n)), ''):
                    raise ValueError(f'引文与原文不符：{eid} L{n}')
                quoted.add((eid, n))
            if locations != quoted or {eid for eid, n in locations} != set(row[IDS]):
                raise ValueError('回答中的坐标、证据编号和逐字原文不一致')
    for q in data[SEARCH]:
        if q['检索正则表达式']: re.compile(q['检索正则表达式'])
        elif not q['逐字检索词']:
            lo,hi=map(int,re.findall(r'L(\d+)',q['要检索的对象或会话行段'].split()[-1]))
            if lo>hi: raise ValueError('检索行段倒置')
    return data

def render(schema, evidence, timeline, relationship):
    review = schema['properties'][REVIEW]
    stage_text = '{{本案时间线中有评审的阶段列表}}'
    if 'minItems' in review:
        stages = review['items']['properties']['时间线阶段名称'].get('enum', [])
        stage_text = json.dumps(stages, ensure_ascii=False)
    lines=['你是 skill 缺陷调查员。只输出第二步的一个合法 JSON 对象。调查本案具体问题，逐个回答六问，最后单列待执行的检索。第一步回答只提供线索，事实回到原始证据核对。产物里的职责划分不能充当判定自身正确的标准。',
           '被调查的 skill 及上下游关系：'+relationship,
           '事实陈述后写原文坐标【E编号 L行号】。在本问或本评审阶段的专用列表填写证据编号和逐字原文。多条事实分别引用。L 是证据段中标出的原文行号；文件和会话身份见段头。通用设计原则要明说，并为应用该原则的案件事实提供引用。',
           '材料不足的字段写“证据不足：缺什么，因此无法判断什么”，已知部分仍附原文坐标。不适用时写“不适用：具体原因”并引用支持原因的材料。未看到记录不能推出动作未发生。判断规则缺失须交代当时适用版本、实际检索范围、词及结果，并指出缺少约束后哪一步出了错；尚未执行的检索只列入末项。',
           '使用下面的精确字段名。每个调查子问题只填一段文字；证据编号与逐字原文分别填数组。不要另建“依据”子对象；不要重复字段。每个有评审的时间线阶段填写一个评审对象；阶段内不同轮次逐轮交代。若输入没有有评审的阶段，评审数组填 []。没有待查项时检索数组填 []。',
           '本次需回答的评审阶段：'+stage_text]
    for name,part in schema['properties'].items():
        lines.append(name+'（'+('对象数组' if 'items' in part else '对象')+'）')
        for field,rule in part.get('items',part)['properties'].items():
            lines.append('  '+field+'：'+rule['description']+(' 可选 '+ '、'.join(rule['enum']) if rule.get('enum') and field != '时间线阶段名称' else ''))
    blank = {}
    for title, part in schema['properties'].items():
        if title == SEARCH:
            blank[title] = []
            continue
        fields = part.get('items', part)['properties']
        row = {field: [] if rule['type'] == 'array' else '' for field, rule in fields.items()}
        if title == REVIEW:
            names = review['items']['properties']['时间线阶段名称'].get('enum', [])
            if 'minItems' not in review:
                names = ['{{每个有评审的阶段在此展开一次}}']
            blank[title] = [dict(row, 时间线阶段名称=name) for name in names]
        else:
            blank[title] = row
    lines+=['无词查询只允许指定会话，行段写作“会话编号 L起行-L止行”，返回各行类型。不要把计划中的查询写成已完成。','原始证据包',evidence,'第一步回答',timeline,
            '填写下面的 JSON。阶段名已经填好，保持原样。在同一对象的相应文字字段内按“第1轮……第2轮……”分别回答。把所有空白回答补全，并按需要填写检索清单。',
            '写完每条事实就在该句末尾填【E编号 L行号】，再将该坐标和这一行的连续原文抄入逐字原文列表。跨两行的事实要分别列两个坐标、两条引文。保留原文的标点和反引号。',
            '本案 JSON 填写模板\n'+json.dumps(blank, ensure_ascii=False, indent=2)]
    return '\n\n'.join(lines)
