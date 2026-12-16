"""Prepare and check step two against the exact evidence supplied to the model."""
import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from string import Template

from jsonschema import Draft202012Validator

FIRST = '机制实际归属、应有归属及规则依据'
REVIEW = '各阶段评审当时取得了哪些输入、是否拦截该问题及其原因'
DISCLOSE = '模型自行决定的内容是否在面向人的文档中明确披露'
CONFIRM = '下游开工前是否核实上游已获用户确认'
WAIVER = '实际免审范围是否超出用户明确允许的范围'
REMAINS = '用户否定后的旧说法是否仍被保留或引用'
SEARCH = '为补足证据仍需执行的检索'
LEGACY_QUESTIONS = {
    FIRST: {
        '实际负责模块与产物位置': '指出有问题的机制、实体或流程及其实际模块、产物和原文。',
        '应负责模块及适用的设计原则': '陈述通用设计原则，用本案职责事实说明应由哪一模块负责。原则与事实分开表述。',
        '应负责模块的现有写法': '回到该模块自己的文档，指出它怎样描述这件事。',
        '当时规则的归属判据与已执行检索': '说明适用 skill、版本、检索范围、实际查过的词、结果及能否据此判断归属。'},
    REVIEW: {
        '报告怎样使用材料': '指出该轮报告实际引用或使用了哪项材料，选择报告原文行段。无法核实时写明缺口。',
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

LEGACY_REVIEW = REVIEW
FIRST, REVIEW, DISCLOSE, CONFIRM, WAIVER, REMAINS = (
    '具体决定的来源与沿用', '评审规则和各轮实际评审', '决定者和向用户的披露',
    '下游承接上游的依据', '本次改动的评审要求与执行', '用户纠偏及影响')
V7_QUESTIONS = {
    FIRST: {'首次定位与当时约束': '从用户指出的结果上溯具体决定，定位最早材料和当时约束。',
            '后续沿用与改动': '定位后续产物怎样沿用或改变决定。',
            '职责与规则缺口': '涉及职责才追查归属。约束允许多种方案时留作设计决定。已查实的规则缺口写明版本、核查范围和具体决定，交给 P2。缺口与因果分别取证。'},
    REVIEW: {'报告怎样使用材料': '逐轮区分委派、实际返回和报告采用。判断报告采用了材料须引用本轮报告。',
             '评审发现、处置与原因': '引用本轮报告，调查发现、后续处置及再次出现。未提及只能说明报告未提及。'},
    DISCLOSE: {'决定者': '定位谁作出决定。', '向用户的披露': '引用当时交付文档或消息，分别说明决定来源和实际后果怎样向用户解释。'},
    CONFIRM: {'规则、交付与确认': '分别核对规则要求、实际收到的材料、用户确认范围及关键需求是否传到下游。',
              '冲突及处置': '核对当时可见的冲突、规则要求及实际处理。区分后来才出现的信息。'},
    WAIVER: {'要求与执行': '先查是否应评审、是否实际评审。仅缺记录写无法确认是否评审。',
             '跳过依据与授权': '查实跳过应做的评审后，核对跳过依据、授权原话和适用范围。其余情形说明依据。'},
    REMAINS: {'纠正的具体决定': '引用用户原话，区分疑问与裁决。没有纠偏时说明依据。',
              '上下游影响与后续决定': '逐项追踪受影响产物和决定。区分修订历史、内容不一致和实际沿用旧决定。'}
}
QUESTIONS = {
    FIRST: {'最早决定': '从用户指出的结果向前定位最早能查到的材料。',
            '当时需求与规则': '分别引用用户原话和适用条款，核对适用条件。',
            '实际分工': '定位记录所载的职责分配。',
            '后续沿用与改动': '查后续版本和决定。分别定位设计修改、程序实现、实际执行。',
            '规则缺口': '查实缺口时列事发版本、核查范围和缺少指引的具体决定，交 P2。'},
    REVIEW: {'报告怎样使用材料': '逐轮对照委派要求与配对的实际返回，查报告怎样使用材料。',
             '报告发现': '只引用本轮发现。报告未提及只能记本轮报告未提及。',
             '后续处置': '另取后续记录核对发现怎样处置，注明所涉轮次。'},
    DISCLOSE: {'决定者': '定位谁作出决定。', '决定来源的披露': '引用当时给用户的消息或文档。',
               '实际后果的披露': '交付时怎样解释实际后果？后来的解释单独列出。'},
    CONFIRM: {'应取得的输入': '引用适用的输入规则。', '实际取得的输入': '定位交付内容及版本。',
              '用户确认范围': '对照用户原话和所回应的材料。', '关键需求的传递': '追踪具体需求到了哪里。',
              '冲突与处置': '对照双方原文、当时可见材料、规则要求与实际处理。'},
    WAIVER: {'改动与评审要求': '查规则对具体改动是否适用。', '实际评审': '定位覆盖该改动的执行记录。仅缺记录时写无法确认是否评审。',
             '免审许可': '仅在查实跳过应做的评审时核对许可原话、对象和轮次。其他情形说明依据。'},
    REMAINS: {'用户疑问与纠正': '逐项区分询问、否定和新要求。', '产物版本': '对应每项疑问或纠正，核对修订历史与当前内容。',
              '后续决定': '逐项定位后续实际采用的版本或具体缺口。文档不一致本身不能证明沿用。'}
}


def questions_for(version):
    if version >= 8:
        return QUESTIONS
    return V7_QUESTIONS if version == 7 else LEGACY_QUESTIONS


RULE_COVERAGE = '评审规则覆盖范围'
RULE_REQUIREMENT = '检查事发规则、评分表与清单能否覆盖本案风险。即使没有已知轮次也要调查，并区分不适用与缺记录。'


def string(desc):
    return dict(type='string', pattern=r'\S', description=desc)

def obj(props):
    return dict(type='object', properties=props, required=list(props), additionalProperties=False)


def search_schema():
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
    return dict(type='array', items=query)


# @ denotes the original session message line, not an offset into the evidence pack.
REFERENCE = re.compile(
    r'【(?P<eid>E[1-9]\d*) (?:'
    r'(?P<source>出处|来源行首)|'
    r'(?:@(?:(?P<message>[1-9]\d*)|第(?P<labelled_message>[1-9]\d*)行) )?'
    r'L(?P<start>[1-9]\d*)(?:-L(?P<end>[1-9]\d*))?)】'
)


def index_pack(text):
    sections = {}
    section = None
    message = None
    for line in text.splitlines():
        header = re.fullmatch(r'### (E[1-9]\d*)｜(.*)', line)
        if header:
            eid, title = header.groups()
            if eid in sections:
                raise ValueError(f'重复证据编号 {eid}')
            section = sections[eid] = dict(title=title, source='', lines=defaultdict(dict))
            message = None
        elif section is not None:
            if line.startswith('出处：'):
                section['source'] = line[3:]
            elif marker := re.fullmatch(r'〔第 (\d+) 行〕', line):
                message = int(marker[1])
            elif numbered := re.fullmatch(r'L(\d+)\| ?(.*)', line):
                n = int(numbered[1])
                rows = section['lines'][message]
                if n in rows:
                    raise ValueError(f'{eid} 同一消息内行号重复：{n}')
                rows[n] = numbered[2]
    return sections


def matches_session_source(source, locator):
    archive = re.fullmatch(r'([^/#]+)#L(\d+)(?:/.*)?', locator or '')
    original = re.match(r'^会话 ([^ ]+) 第 (\d+) 行(?:[（；]|$)', source)
    return bool(archive and original and archive[1].startswith(original[1]) and archive[2] == original[2])


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'重复字段 {key}')
        result[key] = value
    return result


CURRENT_VERSION = 9


def coordinate(eid, message, start, end):
    return {'证据编号': eid, '原会话消息行': message, '起始行': start, '结束行': end}


def legacy_coordinate(match):
    marker = match['message'] or match['labelled_message']
    return coordinate(match['eid'], int(marker) if marker else None,
                      int(match['start']) if match['start'] else None,
                      int(match['end'] or match['start']) if match['start'] else None)


def replay_coordinate(code):
    match = REFERENCE.fullmatch(code) or REFERENCE.fullmatch(f'【{code}】')
    return legacy_coordinate(match) if match else None


def coordinate_schema():
    number = {'type': ['integer', 'null'], 'minimum': 1}
    schema = obj(coordinate({'type': 'string', 'pattern': '^E[1-9][0-9]*$'}, number, number, number))
    schema['oneOf'] = [
        {'properties': {key: {'type': 'null'} for key in ('原会话消息行', '起始行', '结束行')}},
        {'properties': {key: {'type': 'integer'} for key in ('起始行', '结束行')}}]
    return schema


COORDINATES = Draft202012Validator(coordinate_schema())


# Each positive assertion must point to the material that supports its scope.
SCOPE_FIELDS = {
    '免审许可': ('已核实许可', ('用户许可原话', '所涉改动', '适用轮次')),
    '规则缺口': ('已核实规则缺口', ('事发版本', '已核查范围', '缺指引的决定')),
}


COORDINATE_INSTRUCTION = (
    '各字段逐项填写判断，每个判断附自己的引用数组。引用只填写证据编号、原会话消息行、'
    '起始行和结束行。后两项是摘录内部的正整数行号。多条消息须指定归档消息行，'
    '单条消息填 null。只引用出处时三个行号均填 null。代码取回原文，另行逐项复核。')


def prompt_template(version=CURRENT_VERSION):
    if version not in (1, 2, 3, 4, 5, 6, 7, 8, 9):
        raise ValueError('未知的提示词版本')
    parts = [
        '调查本案具体问题，逐项回答六问。第一步回答提供线索，事实回到本包核实。'
        '说明通用设计原则及它在本案如何适用。规则缺失须写当时版本、实际检索范围、词、结果和受影响的动作。',
        ('被调查的 skill 及上下游关系：${relationship}' if version < 3 else
         '按本案证据核实涉及的 skill、职责与先后关系。单阶段或缺少上游时，按证据说明不适用或缺口。'),
        '每个事实判断单独一行，紧跟【E编号 L起行-L止行】或【E编号 L行号】，可列多个。'
        '一条证据含多条独立编号的消息时，使用【E编号 @归档消息行 L起行-L止行】。代码取回原文。'
        '证据不足时写“证据不足：缺什么，影响什么判断”。不适用时说明原因并给出坐标。',
        '各阶段内按报告编号逐轮回答。委派及读取范围以代码列出的本轮记录为准。'
        '读取成功只证明内容已返回。关于报告的发现、处置或采用了哪条需求，须引用本轮报告。'
        '产物引用文件不能证明评审读过文件。'
        + ('缺读取返回时保留缺口。' if version < 4 else
           '读取记录和读取缺口由代码直接列入案卷，回答中无需复述。'
           '在“报告怎样使用材料”中只分析本轮报告。报告原文不足以判断材料用途时，说明所缺证据及影响。'),
        '原始证据包\n${evidence}', '第一步回答\n${first}',
        '各轮评审的委派与读取记录\n${rounds}',
        '各字段的调查要求\n' + json.dumps(questions_for(version), ensure_ascii=False),
        '独立检索清单的格式\n' + json.dumps(search_schema(), ensure_ascii=False).replace('$', '$$'),
        '只输出 JSON，按模板填写\n${answer_template}']
    if version >= 3:
        parts.insert(parts.index('原始证据包\n${evidence}'),
                     '案件输入：关系线索（如有，须回到证据核实）\n${relationship}')
    if version >= 2:
        parts.insert(-1, '可选坐标（按证据、消息和连续行段列出）\n${coordinates}'
                     + '\n每条判断紧跟坐标。请从对应消息选择实际支持该判断的行，长行段可缩小。'
                     '出处、会话位置及其所载时间可引用【E编号 出处】。报告采用了什么材料须引用报告正文。'
                     '若相邻两行分别说明不同决定，分别选择支持各项判断的行。')
    if version >= 5:
        parts[2] = ('各回答字段填写判断数组，每项只写一个可独立核对的判断。引用数组只列该判断的依据。'
                    '每条引用只填一个完整坐标。逐字转述时把所引原话填入同条引用的“逐字引语”，'
                    '判断栏用自己的话解释。概括或推断的“逐字引语”填空字符串。'
                    '代码只在该坐标选中的原文中核对引语。证据不足时写“证据不足：缺什么，影响什么判断”，'
                    '可用空引用数组。不适用时说明原因并给出坐标。')
    if version >= 6:
        parts[2] = COORDINATE_INSTRUCTION + '缺证时写“证据不足：缺什么，影响什么判断”，可填空引用数组。'
        parts[-2] = '本包可选坐标如下。可缩小连续行段。\n${coordinates}'
    if version >= 7:
        parts.insert(1, RULE_REQUIREMENT)
    if version >= 8:
        parts[0] = ('只调查事实和具体缺口。对每个关键疑问、纠正及已识别的关键前提给出调查结果。'
                    '理由须按出处转述。根因、越权裁决交第三步，架构选择交 P2。'
                    '每条事实须能在另一种根因解释下独立成立。缺口写已查范围、缺哪份材料、妨碍哪个判断。'
                    '仅提交影响已识别前提的检索，对象优先填写冻结包证据编号。'
                    '陈述事件先后时在该条判断附“先后引用”，依时间顺序填写两个引用数组下标（从0开始）。')
    if version >= 9:
        parts.append('免审许可、规则缺口字段的每项须填“性质”：材料记载、具体缺口、不适用，'
                     '或分别填已核实许可、已核实规则缺口。每条许可逐一对应具体改动与轮次。'
                     '已核实许可须附“依据下标”对象，键为用户许可原话、所涉改动、适用轮次；'
                     '已核实规则缺口的键为事发版本、已核查范围、缺指引的决定。值为本条引用的零起算整数下标。'
                     '若材料只记载当事人说法、处置或局部条文，只能按出处转述。具体缺口写查过哪里、缺什么和妨碍哪个判断。')
    return '\n\n'.join(parts)


class FrozenStep2:
    def __init__(self, evidence, timeline_rounds, collection=None):
        self.evidence = evidence
        self.sections = index_pack(evidence)
        self.rounds = []
        self.stages = {}
        collection = collection or {}
        catalog = collection.get('evidence', [])
        seen = set()
        for spec in timeline_rounds:
            stage, eid, locator = spec['stage'], spec['report'], spec['locator']
            section = self.sections[eid]
            if not matches_session_source(section['source'], locator):
                raise ValueError(f'{eid} 的报告出处与时间线位置不符')
            if eid in seen or not stage or not locator:
                raise ValueError('评审阶段和报告必须唯一定位')
            seen.add(eid)
            self.stages.setdefault(stage, []).append(eid)
            reports = [e for e in catalog if e['kind'] == 'review' and e['locator'] == locator]
            call = reports[0].get('call_locator') if len(reports) == 1 else None
            prompts = [e for e in catalog if call and e['kind'] == 'review_prompt' and e['locator'] == call]
            prompt_section = self.sections[spec['prompt']] if spec.get('prompt') else None
            if call and prompt_section and not matches_session_source(prompt_section['source'], call):
                raise ValueError(f'{eid} 的委派出处与配对记录不符')
            prompt_text = prompts[0]['text'] if len(prompts) == 1 else ''
            if not prompt_text and prompt_section:
                prompt_text = '\n'.join(text for rows in prompt_section['lines'].values() for text in rows.values())
            reads = []
            for e in catalog:
                if (e['kind'] == 'review_read' and call and e.get('review_locator') == locator
                        and e.get('delegation_locator') == call):
                    reads.append({k: e.get(k) for k in (
                        'agent_id', 'requested_path', 'requested_offset', 'requested_limit', 'read_status',
                        'returned_lines', 'tool_use_id', 'request_locator', 'locator')})
            gaps = [g['reason'] for g in collection.get('gaps', []) if g.get('review_locator') == locator]
            if not reads:
                gaps.append('无法核实：本次输入缺少该轮可配对的读取返回')
            elif all(e['read_status'] == 'failed' for e in reads):
                gaps.append('本轮已配对的读取均失败，无法核实成功返回的行段')
            self.rounds.append({'阶段': stage, '报告编号': eid, '报告位置': locator, '报告出处': section['source'],
                                '委派位置': call or (prompt_section['source'] if prompt_section else None),
                                '委派原文': prompt_text, '读取记录': reads, '读取缺口': gaps})

    def template(self, version=CURRENT_VERSION):
        questions = questions_for(version)
        review = REVIEW if version >= 7 else LEGACY_REVIEW
        def fields(title):
            if version < 5:
                return dict.fromkeys(questions[title], '')
            reference = coordinate('', None, None, None) if version >= 6 else {'坐标': '', '逐字引语': ''}
            return {key: [{'判断': '', '引用': [reference.copy()]}]
                    for key in questions[title]}
        blank = {title: fields(title) for title in questions}
        blank[review] = {stage: {eid: fields(review) for eid in reports}
                         for stage, reports in self.stages.items()}
        if version >= 7:
            blank[review][RULE_COVERAGE] = [{'判断': '', '引用': []}]
        if version >= 9:
            for title, field in ((FIRST, '规则缺口'), (WAIVER, '免审许可')):
                blank[title][field][0]['性质'] = '材料记载'
        blank[SEARCH] = []
        return blank

    def schema(self, version=CURRENT_VERSION):
        questions = questions_for(version)
        review = REVIEW if version >= 7 else LEGACY_REVIEW
        def fields(title):
            if version >= 5:
                reference = obj({'坐标': string('本次输入中的单个坐标'), '逐字引语': {'type': 'string'}})
                if version >= 6:
                    reference = coordinate_schema()
                claim = obj({'判断': string('单项判断或缺证说明'),
                             '引用': {'type': 'array', 'items': reference}})
                if version >= 8:
                    claim['properties']['先后引用'] = dict(type='array', minItems=2, maxItems=2,
                                                     uniqueItems=True, items=dict(type='integer', minimum=0))
                return obj({key: dict(type='array', minItems=1, items=claim, description=description)
                            for key, description in questions[title].items()})
            return obj({key: string(description) for key, description in questions[title].items()})
        props = {title: fields(title) for title in questions}
        props[review] = obj({stage: obj({eid: fields(review) for eid in reports})
                             for stage, reports in self.stages.items()})
        if version >= 7:
            coverage = fields(review)['properties']['报告怎样使用材料'].copy()
            coverage['description'] = RULE_REQUIREMENT
            props[review]['properties'][RULE_COVERAGE] = coverage
            props[review]['required'].append(RULE_COVERAGE)
        if version >= 9:
            for title, field in ((FIRST, '规则缺口'), (WAIVER, '免审许可')):
                claim = props[title]['properties'][field]['items'].copy()
                props[title]['properties'][field]['items'] = claim
                positive, roles = SCOPE_FIELDS[field]
                claim['properties'] = dict(claim['properties'], 性质={'enum': [
                    '材料记载', '具体缺口', '不适用', positive]},
                    依据下标=obj({role: dict(type='integer', minimum=0) for role in roles}))
                claim['required'] = [*claim['required'], '性质']
                claim['if'] = {'properties': {'性质': {'const': positive}}}
                claim['then'] = {'required': ['依据下标']}
        props[SEARCH] = search_schema()
        return {'$schema': 'https://json-schema.org/draft/2020-12/schema', **obj(props)}

    def coordinate_menu(self, version=CURRENT_VERSION):
        menu = []
        for eid, section in self.sections.items():
            choices = [f'【{eid} 出处】'] if section['source'] else []
            for message, rows in section['lines'].items():
                prefix = eid if message is None else f'{eid} @{message}'
                numbers = sorted(rows)
                for i, n in enumerate(numbers):
                    if i == 0 or n != numbers[i - 1] + 1:
                        start = n
                    if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
                        span = f'L{start}' if start == n else f'L{start}-L{n}'
                        choices.append(f'【{prefix} {span}】')
                        if message is not None and 0 < n - start <= 5:
                            choices.extend(f'【{prefix} L{k}】' for k in range(start, n + 1))
            if version >= 6:
                options = [legacy_coordinate(REFERENCE.fullmatch(choice)) for choice in choices]
                menu.append(json.dumps(options, ensure_ascii=False))
            else:
                menu.append(' '.join(choices))
        return '\n'.join(menu)

    def prompt(self, timeline, relationship='', version=CURRENT_VERSION):
        return Template(prompt_template(version)).substitute(
            evidence=self.evidence, first=timeline,
            relationship=(relationship or '未提供') if version >= 3 else relationship,
            rounds=json.dumps(self.rounds, ensure_ascii=False),
            coordinates=self.coordinate_menu(version) if version >= 2 else '',
            answer_template=json.dumps(self.template(version), ensure_ascii=False, indent=2))

    def resolve(self, match):
        return self.resolve_coordinate(legacy_coordinate(match))

    def resolve_coordinate(self, location):
        eid = location['证据编号']
        section = self.sections.get(eid)
        message, start, end = (location[key] for key in ('原会话消息行', '起始行', '结束行'))
        if start is None:
            if not section or not section['source']:
                raise ValueError('当前证据缺少出处')
            return dict(evidence_id=eid, kind='source', source=section['source'], lines=[])
        if not section or end < start:
            raise ValueError('证据不存在或行段倒置')
        sources = section['lines']
        if message is None and len(sources) == 1:
            message = next(iter(sources))
        if message is None and len(sources) > 1:
            raise ValueError('须指定具体消息的归档行')
        start, end = int(start), int(end)
        rows = sources.get(message, {})
        if end - start + 1 > len(rows) or any(n not in rows for n in range(start, end + 1)):
            raise ValueError('当前证据或指定消息缺少所选行')
        return dict(evidence_id=eid, source=section['source'] or section['title'], message_line=message,
                    lines=[dict(number=n, text=rows[n]) for n in range(start, end + 1)])

    def claims(self, text, required_report=None):
        claims = []
        for line in text.splitlines():
            if not line.strip():
                continue
            refs, issues = [], []
            for match in REFERENCE.finditer(line):
                try:
                    refs.append(self.resolve(match))
                except ValueError as exc:
                    issues.append(f'{match[0]} {exc}')
            statement = REFERENCE.sub('', line).strip()
            lacking = statement.startswith('证据不足：') and bool(statement[5:].strip())
            if '【' in statement or '】' in statement:
                issues.append('引用格式错误')
            if not statement or (not refs and not issues and not lacking):
                issues.append('须给出判断和可定位证据，或说明缺少什么')
            if required_report and not lacking and not any(r['evidence_id'] == required_report and r['lines'] for r in refs):
                issues.append(f'此项判断须引用本轮报告 {required_report}')
            claims.append(dict(statement=statement, references=refs, issues=issues,
                               semantic_review='待核对判断与原文'))
        return claims

    def structured_claim(self, item, required_report, version):
        statement = item.get('判断', '') if isinstance(item, dict) else ''
        citations = item.get('引用', []) if isinstance(item, dict) else []
        refs, issues = [], []
        for citation in citations if isinstance(citations, list) else []:
            if not isinstance(citation, dict):
                continue  # 类型错误由 Schema 定位。
            if version >= 6:
                if not COORDINATES.is_valid(citation):
                    issues.append(f'无效坐标 {citation}')
                    continue
                try:
                    ref = self.resolve_coordinate(citation)
                except ValueError as exc:
                    issues.append(f'{citation} {exc}')
                    continue
                ref['coordinate'] = citation
                ref['quote'] = (ref['source'] if ref.get('kind') == 'source'
                                else '\n'.join(line['text'] for line in ref['lines']))
                refs.append(ref)
                continue
            coordinate = citation.get('坐标')
            quote = citation.get('逐字引语')
            if not isinstance(coordinate, str) or not isinstance(quote, str):
                continue
            match = REFERENCE.fullmatch(coordinate)
            if not match:
                issues.append(f'{coordinate} 引用格式错误')
                continue
            try:
                ref = self.resolve(match)
            except ValueError as exc:
                issues.append(f'{coordinate} {exc}')
                continue
            ref.update(coordinate=coordinate, quote=quote)
            refs.append(ref)
            original = (ref['source'] if ref.get('kind') == 'source'
                        else '\n'.join(line['text'] for line in ref['lines']))
            if quote and (not quote.strip() or quote not in original):
                issues.append(f'{coordinate} 所选原文未匹配逐字引语 {quote!r}')
        if isinstance(statement, str):
            mentioned = set(re.findall(r'(?<![A-Za-z0-9])E[1-9][0-9]*(?![A-Za-z0-9])', statement))
            missing = mentioned - {r['evidence_id'] for r in refs}
            if missing:
                issues.append('正文证据编号未列入引用：' + '、'.join(sorted(missing)))
        order = item.get('先后引用') if version >= 8 and isinstance(item, dict) else None
        if isinstance(order, list) and len(order) == 2 and all(type(i) is int for i in order):
            if any(i < 0 or i >= len(refs) for i in order):
                issues.append('先后引用未指向两个有效引用')
            else:
                before, after = (refs[i] for i in order)
                def position(ref):
                    match = re.search(r'会话 ([\w-]+) 第 (\d+) 行', ref['source'])
                    if match and (ref.get('message_line') or ref['source'].count('行') == 1):
                        return match[1], ref.get('message_line') or int(match[2])
                a, b = position(before), position(after)
                if a and b and a[0] == b[0] and a[1] > b[1]:
                    issues.append('同一会话中所称先发生的事件归档位置更晚')
                dates = [re.findall(r'\b\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\b', r['source'])
                         for r in (before, after)]
                if all(len(d) == 1 for d in dates) and dates[0][0] > dates[1][0]:
                    issues.append('出处时间与所称先后顺序矛盾')
        lacking = (isinstance(statement, str) and statement.startswith('证据不足：')
                   and bool(statement[5:].strip()))
        if not refs and not issues and not lacking:
            issues.append('须给出判断和可定位证据，或说明缺少什么')
        if required_report and not lacking and not any(
                r['evidence_id'] == required_report and r['lines'] for r in refs):
            issues.append(f'此项判断须引用本轮报告 {required_report}')
        return dict(statement=statement, references=refs, issues=issues,
                    semantic_review='待核对判断与原文')

    def finalize(self, raw, version=CURRENT_VERSION):
        answer = json.loads(raw, object_pairs_hook=unique_fields)
        issues = [{'path': list(e.absolute_path), 'error': e.message} for e in
                  Draft202012Validator(self.schema(version)).iter_errors(answer)]
        if not isinstance(answer, dict):
            raise ValueError('第二步回答必须为 JSON 对象')
        questions = questions_for(version)
        review = REVIEW if version >= 7 else LEGACY_REVIEW
        answers = {}
        def checked_fields(title, row, path, report=None):
            result = {}
            if not isinstance(row, dict):
                return result
            for field in questions[title]:
                value = row.get(field)
                required = report if field in ('报告怎样使用材料', '评审发现、处置与原因', '报告发现') else None
                if version >= 5 and isinstance(value, list):
                    result[field] = [self.structured_claim(item, required, version) for item in value]
                elif version < 5 and isinstance(value, str):
                    result[field] = self.claims(value, required)
                else:
                    continue
                for i, claim in enumerate(result[field]):
                    if version >= 9 and field in SCOPE_FIELDS and isinstance(value[i], dict):
                        item = value[i]
                        positive, roles = SCOPE_FIELDS[field]
                        if item.get('性质') == positive:
                            indices = item.get('依据下标')
                            for role in roles:
                                index = indices.get(role) if isinstance(indices, dict) else None
                                if type(index) is not int or not 0 <= index < len(claim['references']):
                                    claim['issues'].append(f'{role}缺少有效引用下标')
                    if claim['issues']:
                        issues.append(dict(path=[*path, field, i], error=claim['issues']))
            return result
        for title in questions:
            if title != review:
                answers[title] = checked_fields(title, answer.get(title), [title])
                continue
            answers[title] = {}
            responses = answer.get(title)
            if version >= 7 and isinstance(responses, dict):
                coverage = responses.get(RULE_COVERAGE)
                if isinstance(coverage, list):
                    claims = [self.structured_claim(item, None, version) for item in coverage]
                    answers[title][RULE_COVERAGE] = claims
                    issues.extend(dict(path=[title, RULE_COVERAGE, i], error=c['issues'])
                                  for i, c in enumerate(claims) if c['issues'])
            for stage, reports in self.stages.items():
                group = responses.get(stage) if isinstance(responses, dict) else None
                answers[title][stage] = {
                    eid: checked_fields(title, group.get(eid) if isinstance(group, dict) else None,
                                        [title, stage, eid], eid) for eid in reports}
        queries = answer.get(SEARCH, [])
        for i, query in enumerate(queries if isinstance(queries, list) else []):
            if not isinstance(query, dict):
                continue
            pattern = query.get('检索正则表达式')
            if isinstance(pattern, str) and pattern:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    issues.append(dict(path=[SEARCH, i], error=str(exc)))
            elif not query.get('逐字检索词'):
                span = re.search(r' L(\d+)-L(\d+)$', str(query.get('要检索的对象或会话行段')))
                if span and int(span[1]) > int(span[2]):
                    issues.append(dict(path=[SEARCH, i], error='行段倒置'))
        result = dict(answers=answers, review_inputs=self.rounds, searches=queries, issues=issues,
                    semantic_review='待核对各判断是否由所引材料支持')
        if version >= 8:
            result['protocol_version'] = version
            result['search_results'] = self.search_frozen(queries)
        return result

    def search_frozen(self, queries):
        from .evidence_collection import _matcher
        logs = []
        validator = Draft202012Validator(search_schema()['items'])
        for query in queries if isinstance(queries, list) else []:
            if not validator.is_valid(query):
                continue
            target = query['要检索的对象或会话行段']
            log = dict(request=query, impact=query['检索要解决的疑问'], scope=target, hits=[])
            logs.append(log)
            span = re.fullmatch(r'(\S+) L([1-9]\d*)-L([1-9]\d*)', target)
            selector = span[1] if span else target
            scope = query['要检索的材料类别']
            candidates = []
            for eid, section in self.sections.items():
                source = section['source']
                sessions = re.findall(r'会话 ([\w-]+) 第 (\d+) 行', source)
                if scope == '卡内全部会话':
                    relevant = bool(sessions)
                elif scope == '指定会话':
                    relevant = eid == selector or any(sid == selector for sid, _ in sessions)
                else:
                    relevant = selector in (eid, source, section['title'])
                if relevant:
                    candidates.append((eid, section, sessions))
            if not candidates:
                log.update(status='unavailable', reason='指定材料不在冻结检索范围')
                continue
            terms, regex = query['逐字检索词'], query['检索正则表达式']
            try:
                match = _matcher({'regex': regex} if regex else {'terms': terms}) if regex or terms else None
            except (ValueError, re.error) as exc:
                log.update(status='unavailable', reason=str(exc))
                continue
            log['actual_scope'] = [eid for eid, _, _ in candidates]
            log['coverage'] = '仅检索冻结材料中提供的行段'
            covered = False
            for eid, section, sessions in candidates:
                for message, rows in section['lines'].items():
                    if span:
                        position = message or (int(sessions[0][1]) if len(sessions) == 1 else None)
                        if position is None or not int(span[2]) <= position <= int(span[3]):
                            continue
                    covered = True
                    for line, content in rows.items():
                        if match is None or match(content):
                            log['hits'].append(coordinate(eid, message, line, line))
            if not covered:
                log.update(status='unavailable', reason='冻结材料中没有所指定的消息行段')
                continue
            log['status'] = 'complete'
        return logs



def collect_case_replies(evidence, archive):
    """Freeze assistant replies to identifiable case messages until the next user turn."""
    from .extract import _line_text
    sections = index_pack(evidence)
    anchors = {}
    for eid, section in sections.items():
        match = re.match(r'会话 ([\w-]+) 第 (\d+) 行', section['source'])
        if match and match[1] == archive.stem and '用户' in section['title']:
            anchors[int(match[2])] = eid
    next_id = max(int(eid[1:]) for eid in sections) + 1
    logs = {line: dict(anchor=eid, replies=[], status='未匹配归档用户原话') for line, eid in anchors.items()}
    active = None
    with archive.open() as src:
        for number, raw in enumerate(src, 1):
            row = json.loads(raw)
            message = row.get('message') or {}
            text = _line_text(message.get('content'))
            if not text or row.get('isSidechain'):
                continue
            if row.get('type') == 'user':
                active = None
                if number in anchors:
                    values = sections[anchors[number]]['lines']
                    if len(values) == 1 and '\n'.join(next(iter(values.values())).values()).strip() == text.strip():
                        active = logs[number]
                        active['status'] = '已查本次用户消息之后的回复'
            elif active is not None and row.get('type') == 'assistant':
                eid = f'E{next_id}'
                next_id += 1
                evidence += f"\n### {eid}｜assistant 对 {active['anchor']} 的会话回复\n"
                evidence += f"出处：会话 {archive.stem} 第 {number} 行（{row.get('timestamp', '')}）\n"
                evidence += ''.join(f'L{i}| {line}\n' for i, line in enumerate(text.splitlines(), 1))
                active['replies'].append(eid)
    return evidence, list(logs.values())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prepare = sub.add_parser('prepare', help='Freeze inputs and render the second request offline')
    for arg in ('evidence', 'rounds', 'first', 'out'):
        prepare.add_argument('--' + arg, type=Path, required=True)
    prepare.add_argument('--relationship', default='', help='Optional case-specific relationship clue')
    prepare.add_argument('--collection', type=Path, help='Explicitly included collector evidence pack')
    refreeze = sub.add_parser('refreeze', help='Upgrade a verified frozen case and include archived replies')
    refreeze.add_argument('--run', type=Path, required=True)
    refreeze.add_argument('--out', type=Path, required=True)
    refreeze.add_argument('--reply-archive', type=Path, action='append', required=True)
    finalize = sub.add_parser('finalize', help='Check a raw response against the frozen request')
    finalize.add_argument('--run', type=Path, required=True)
    finalize.add_argument('--response', type=Path, required=True)
    replay = sub.add_parser('replay-v5', help='Read legacy coordinates from a frozen v5 response')
    replay.add_argument('--run', type=Path, required=True)
    replay.add_argument('--response', type=Path, required=True)
    replay.add_argument('--out', type=Path, required=True)
    review = sub.add_parser('review', help='Apply independent per-claim decisions to a checked response')
    review.add_argument('--run', type=Path, required=True)
    review.add_argument('--decisions', type=Path, required=True)
    score = sub.add_parser('score', help='Score independently labelled controls for one review round')
    score.add_argument('--config', type=Path, default=Path('config.yaml'))
    score.add_argument('--sample', type=Path, action='append', required=True,
                       help='JSON with items containing boolean expected and actual decisions')
    args = parser.parse_args(argv)
    if args.command == 'score':
        from .step2_review import score_controls
        import yaml
        with args.config.open() as config:
            settings = yaml.safe_load(config)
        items = [item for path in args.sample for item in json.loads(path.read_text())['items']]
        result = score_controls(items, settings['p1_step2_acceptance'])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result['status'] != '通过')
    if args.command == 'review':
        from .step2_review import apply_review, review_request
        result = json.loads((args.run/'step2.json').read_text())
        request = review_request(result)
        decisions = json.loads(args.decisions.read_text(), object_pairs_hook=unique_fields)
        if ('protocol_version' not in result and 'review_context' in result and isinstance(decisions, dict)
                and decisions.get('request_id') != request['request_id']):
            request = review_request(result, check_inferences=False)
            if decisions.get('request_id') != request['request_id']:
                request = review_request(result, legacy_kind=True)
        reviewed = apply_review(request, decisions)
        with (args.run/'review-result.json').open('x') as output:
            json.dump(reviewed, output, ensure_ascii=False, indent=2)
        return int(not reviewed['passed'])
    if args.command == 'prepare':
        evidence = args.evidence.read_text()
        rounds = json.loads(args.rounds.read_text())
        collection = json.loads(args.collection.read_text()) if args.collection else {}
        ctx = FrozenStep2(evidence, rounds, collection)
        first = args.first.read_text()
        prompt = ctx.prompt(first, args.relationship)
        frozen = dict(prompt_version=CURRENT_VERSION, evidence=evidence, rounds=ctx.rounds, first=first, relationship=args.relationship,
                      prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out/'prompt-2.txt').write_text(prompt)
        (args.out/'schema.json').write_text(json.dumps(ctx.schema(), ensure_ascii=False, indent=2))
        (args.out/'frozen.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2))
        return 0

    frozen = json.loads((args.run/'frozen.json').read_text())
    ctx = FrozenStep2(frozen['evidence'], [])
    ctx.rounds = frozen['rounds']
    for row in ctx.rounds:
        ctx.stages.setdefault(row['阶段'], []).append(row['报告编号'])
    version = frozen.get('prompt_version', 1)
    prompt = ctx.prompt(frozen['first'], frozen['relationship'], version)
    if (hashlib.sha256(prompt.encode()).hexdigest() != frozen['prompt_sha256']
            or prompt != (args.run/'prompt-2.txt').read_text()
            or ctx.schema(version) != json.loads((args.run/'schema.json').read_text())):
        raise ValueError('冻结输入与发送的提示词或 Schema 不一致')
    if args.command == 'refreeze':
        evidence, logs = frozen['evidence'], []
        for archive in args.reply_archive:
            evidence, found = collect_case_replies(evidence, archive)
            logs.append(dict(archive=str(archive), anchors=found))
        updated = FrozenStep2(evidence, [])
        updated.rounds, updated.stages = ctx.rounds, ctx.stages
        prompt = updated.prompt(frozen['first'], frozen['relationship'])
        frozen.update(prompt_version=CURRENT_VERSION, evidence=evidence, reply_searches=logs,
                      prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out/'prompt-2.txt').write_text(prompt)
        (args.out/'schema.json').write_text(json.dumps(updated.schema(), ensure_ascii=False, indent=2))
        (args.out/'frozen.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2))
        return 0
    raw = args.response.read_bytes()
    out = args.run
    if args.command == 'replay-v5':
        if version != 5:
            raise ValueError('此转换只适用于第五版冻结输入')
        answer = json.loads(raw, object_pairs_hook=unique_fields)
        Draft202012Validator(ctx.schema(5)).validate(answer)

        def convert(value):
            if isinstance(value, list):
                for item in value:
                    convert(item)
            elif isinstance(value, dict):
                for citation in value.get('引用', []):
                    code = citation['坐标']
                    location = replay_coordinate(code)
                    if location is not None:
                        citation.clear()
                        citation.update(location)
                for child in value.values():
                    convert(child)

        convert(answer)
        result = ctx.finalize(json.dumps(answer), 6)
        out = args.out
        out.mkdir(parents=True, exist_ok=False)
    else:
        result = ctx.finalize(raw.decode(), version)
    if version >= 7:
        result['review_context'] = dict(requirements=questions_for(version), rule_coverage=RULE_REQUIREMENT,
                                        evidence=frozen['evidence'], first=frozen['first'],
                                        full_answer=json.loads(raw))
        with (out/'response-original.txt').open('xb') as saved:
            saved.write(raw)
    result.update(prompt_sha256=frozen['prompt_sha256'], response_sha256=hashlib.sha256(raw).hexdigest())
    with (out/'step2.json').open('x', encoding='utf-8') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    if version >= 6 or args.command == 'replay-v5':
        from .step2_review import review_request
        (out/'review-request.json').write_text(json.dumps(review_request(result), ensure_ascii=False, indent=2))
    return int(bool(result['issues']))


if __name__ == '__main__':
    raise SystemExit(main())
