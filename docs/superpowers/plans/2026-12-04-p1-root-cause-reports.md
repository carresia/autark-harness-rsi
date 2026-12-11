# P1 Root-Cause Reports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把当前仍生成旧版五件套的 P1 改为符合 SPEC 的根因调查系统：自动发现、按证据并案、输出 `report.md`、`case.json` 和总目录，并且只允许根因已定位的案卷进入 P2。

**Architecture:** 保留现有归档、逐条纠偏选材、缓存、每日 token 限额和严重问题通知。新增确定性证据目录、历史规则读取和调查结果校验；模型只选择证据编号、判断并案和起草根因，代码校验引用、截断不实状态并生成所有文件。跨会话路径只召回候选，不再直接传递闭包并案。

**Tech Stack:** Python 3.10、标准库、PyYAML、SQLite、pytest；不新增依赖。

**Spec:** `SPEC.md:91-123`（FR-D1~D7、P1 验收和实施约束）、`SPEC.md:238-282`（CON-4~CON-6）、`PLAN.md:83-139`。当前未提交的证据挑选改动是实施基线，不回退。

## Global Constraints

- 只读客户项目；分析只读取 `.data/archive/`、`.data/artifacts/` 和 skill 的历史规则来源，不把实时客户产物当作事故快照。
- `config.yaml` 是用户文件，只读；测试使用假模型客户端，禁止网络。
- 默认每日限额为 5,000,000 token；选材、缺陷分析、并案和根因调查共用限额，缓存命中不消耗也不受限额拦截。
- 每条纠偏的质疑前行为默认最多 12,000 字符，超出保留末尾并记录省略量；每份直接候选和选材候选最多选 3 份文档，选中文档整份带行号喂入。
- 模型给出的用户引文、路径、行号和证据编号必须能在当前材料中核对；无法核对就丢弃或降级，不由模型补写证据。
- 只有 `acknowledged == true && is_defect == true` 的纠偏启动独立立案；未认账材料仍可通过证据确认并入已有问题，不另改立案门槛。
- `partial`、`unresolved` 案卷保留并列出补证项；完整 P2 素材包仍属 P2，本计划只实现并测试 P2 的案卷入口筛选。
- 不实现已明确暂缓的豁免识别、跨项目模块编号关联、逐行补丁差异、五项检查逐项拆分和完整子代理解析。

## Review Focus

- 后续用户裁决推翻早期 AskUserQuestion 答案时，最终裁决只能指向后续证据；Task 1、Task 5 和 Task 8 分别测试提取、状态校验和 d4 实证。
- 两个会话只触碰同批文档但裁决指向不同问题时不得并案；Task 4 测试直接候选和传递候选都必须另有证据确认。
- 只有当前文件指纹而拿不到历史规则时不得标为 `located`；Task 2 和 Task 5 测试规则读取与状态降级。
- 删除最终裁决、错误产出、生成动作、执行步骤或规则中的任一环时，案卷必须保留并退出 P2；Task 5、Task 6 和 Task 8 覆盖五种删除。
- 材料不变时重跑零模型调用且全部案卷字节不变，材料变化时必须重写报告而不是沿用旧目录；Task 7 测试这两种情况，Task 8 对真实数据复核。

## Current Gap

以下是 2026-12-04 对当前工作树的静态核对。此次没有运行真实 `distill`，因此新版 P1 的真实归档验收状态是“未验证”，不是“已通过”或“已失败”。本次命令 `python3 -m pytest -q` 的结果为 `101 passed`，这些测试主要验证旧五件套，不能覆盖新版 SPEC。

| 需求 | 当前实现 | 差距 |
|---|---|---|
| FR-D1 事件抽取 | 归档事件、SQLite 幂等和 AskUserQuestion 配对已有实现（`collector/extract.py:60-204`、`collector/store.py:27-54`） | `patch.applied` 只识别 Write/Edit，漏掉 CON-3 写明的 MultiEdit（`collector/extract.py:113-126`）；其余暂缓项不改 |
| FR-D2 当时规则 | 只返回版本层级、值和说明（`collector/fingerprint.py:34-43`） | 没有读取部署快照、历史 git 内容或 skill 注入全文作为规则证据，无法支撑完整根因链 |
| FR-D3 有效裁决 | 纠偏、完整选项问答和验收词提取已有实现（`collector/extract.py:99-162`） | `done` 与“很好”等都进入 `user.acceptance`，报告又把它们统称为正向反馈（`collector/extract.py:15,193-198`、`collector/dossier.py:87-90`）；没有最终有效裁决和取代关系 |
| FR-D4 行为与产物 | 当前未提交改动已加入质疑前行为、逐条选材、整份文档和提示词指纹缓存（`collector/discover.py:173-218,430-516,592-670`） | 行为主要渲染成截断文本，没有形成可引用的生成动作与执行步骤证据；仍写死 `.pev`/`output/**/*.md`，未读取 skill 说明书的产物声明（`collector/discover.py:302-346`） |
| FR-D5 根因报告 | 当前写出 intent、behavior、discovery、verdict、scenario（`collector/dossier.py:41-57`） | 没有 SPEC 要求的 `report.md`、`case.json`、根因分类、证据编号和补证清单；README 的“P1 已完成”仍是旧口径（`README.md:13`） |
| FR-D6 同问题并案 | 显式会话编号或共享 `.pev` 键后直接做传递闭包（`collector/stitch.py:63-93`） | 共享文档本身就能并案，违反“候选关联不能单独决定并案”；一个会话的全部纠偏也会进入同一案卷（`collector/dossier.py:18-20,68-91`） |
| FR-D7 补证与放行 | 没有根因状态字段、证据链校验或 P2 案卷筛选 | 证据缺失时不会降级；已有目录直接跳过，材料变化后报告也不会更新（`collector/cli.py:173-179`） |
| P1 验收 | 旧版验收曾勾选，最新六项均未勾选（`SPEC.md:103-109`） | 新结构、d3/d4 根因链、裁决反转、删除证据降级和新版幂等都需重新验收 |

---

### Task 1: 分开验收与夸赞，并补齐事件来源

**Files:**
- Modify: `collector/extract.py:12-17,99-198`
- Test: `tests/test_extract.py:77-126`

**Interfaces:**
- Produces: `is_acceptance(text: str) -> bool`、`is_praise(text: str) -> bool`。
- Produces: 明确夸赞写入 `user.positive_feedback`；`user.acceptance` 只表示验收通过。
- Produces: `skill.invoke.payload["line_no"]` 和 `patch.applied` 的 MultiEdit 原始 `input`，供证据目录定位。

- [ ] **Step 1: 写失败测试**

把现有 `test_correction_severity_and_acceptance` 的断言改为：

```python
assert [e["dedupe_key"] for e in evs if e["kind"] == "user.acceptance"] == ["ok-1"]
assert [e["dedupe_key"] for e in evs if e["kind"] == "user.positive_feedback"] == ["good-1"]
```

新增 `test_multiedit_and_skill_invoke_have_source_locators`：MultiEdit 必须生成保留完整 `input` 的 `patch.applied`，skill 注入必须带实际归档行号。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_extract.py -q`
Expected: 新断言失败；当前代码把夸赞记为验收，且没有 MultiEdit 事件。

- [ ] **Step 3: 实现最小修改**

把验收词与夸赞词拆成两个词表。`done`、`继续` 只进入验收；“很好”“做得好”“比较好”“不错”等只进入 `user.positive_feedback`。同一 uuid 可同时产生纠偏和反馈事件，SQLite 仍按事件类型去重。MultiEdit 复用现有 `payload["input"]`，不新增逐行差异。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_extract.py tests/test_store.py -q`
Expected: PASS；重复插入仍零重复。

- [ ] **Step 5: 提交**

```bash
git add collector/extract.py tests/test_extract.py
git commit -m "fix: 分开验收与夸赞并补齐 P1 事件定位"
```

### Task 2: 读取事发版本的 skill 规则

**Files:**
- Create: `collector/rules.py`
- Test: `tests/test_rules.py`
- Modify: `collector/fingerprint.py` 仅在需要复用版本信息时调整，不改三级优先级。

**Interfaces:**
- Consumes: `resolve_fingerprint(...) -> dict` 和带 `text`、`line_no` 的 `skill.invoke` 事件。
- Produces: `load_historical_rules(install: Path, invokes: List[dict], fingerprint: dict) -> List[dict]`。
- 每个返回项固定为 `{"path": str, "text": str, "source": str, "locator": str, "historical": bool}`。
- Produces: `declared_artifact_root(override: Optional[str], rules: List[dict]) -> Optional[str]`；对象卡非空时优先，否则读取规则中明确写出的产物根路径。

- [ ] **Step 1: 写失败测试**

```python
def test_git_rules_come_from_event_commit_not_worktree(tmp_path):
    # 历史提交里的 SKILL.md 为“旧规则”，工作树后来改成“新规则”。
    docs = load_historical_rules(repo, [], {"tier": 2, "value": old_commit})
    assert "旧规则" in docs[0]["text"]
    assert "新规则" not in docs[0]["text"]
    assert docs[0]["historical"] is True
```

另测：有 skill 注入时直接保留注入全文和 `会话#L行号`；tier 1 从对应 `releases/<id>/<skill>` 读取；tier 3 且无注入时返回空表；对象卡 `artifacts` 覆盖说明书，说明书只接受明确的路径声明，解析不出就返回 `None`。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_rules.py -q`
Expected: FAIL，模块尚不存在。

- [ ] **Step 3: 实现历史规则读取**

优先使用会话内的 skill 注入全文，因为它本身就是事发时直接证据。没有注入时，tier 1 读取匹配部署快照，tier 2 用 `git ls-tree` 和 `git show <commit>:<path>` 读取历史文本。tier 3 不读取当前工作树冒充历史规则。所有子进程设置超时，失败返回空表并保留版本说明。

说明书路径解析只支持当前真实 skill 能表达的明确声明，不建立通用自然语言解析器；无法确定时由后续补证清单报告。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_rules.py tests/test_fingerprint.py -q`
Expected: PASS；历史提交与工作树内容不会混用。

- [ ] **Step 5: 提交**

```bash
git add collector/rules.py tests/test_rules.py collector/fingerprint.py tests/test_fingerprint.py
git commit -m "feat: 读取事发版本 skill 规则与产物声明"
```

### Task 3: 建立可核对的证据目录

**Files:**
- Create: `collector/evidence.py`
- Modify: `collector/discover.py:141-218,325-346,592-641`
- Test: `tests/test_evidence.py`
- Modify: `tests/test_discover.py`，保留现有选材与缓存用例。

**Interfaces:**
- Consumes: 当前 `collect_packets(...)` 的选材结果和 Task 2 的规则文档。
- Produces: `collect_behavior_events(session_path: Path, typed_lines: List[int], corr_line: int) -> List[dict]`，保留助手文本、工具调用、工具结果及其归档行号。
- Produces: `build_packet_evidence(packet: dict, events: List[dict], rules: List[dict], artifacts_root: Path) -> List[dict]`，供并案前使用。
- Produces: `build_evidence_catalog(group: dict, packets: List[dict], events: List[dict], rules: List[dict], artifacts_root: Path) -> List[dict]`，合并组内证据并去重。
- 每条证据固定含 `id`、`kind`、`source`、`locator`、`text`；`kind` 覆盖 `user_verdict`、`error_output`、`generation_action`、`skill_step`、`skill_rule`、`acceptance`、`positive_feedback`。
- Produces: `resolve_snapshot_anchor(...)`，从 `dossier._resolve_anchor` 移入并保持只在快照、允许跨档、字面路径三项原则。

- [ ] **Step 1: 写失败测试**

```python
def test_catalog_links_verdict_action_output_step_and_rule(tmp_path):
    catalog = build_evidence_catalog(group, packets, events, rules, artifacts_root)
    assert {"user_verdict", "error_output", "generation_action", "skill_step", "skill_rule"} <= {
        item["kind"] for item in catalog
    }
    assert len({item["id"] for item in catalog}) == len(catalog)
```

另测：Write/Edit/MultiEdit/Bash 与结果按 `tool_use_id` 对应；工具证明的写入路径和助手声称的路径分字段保存；同一短路径跨项目命中不产生模糊证据；非文档命令行为没有 Markdown 时仍可作为错误行为证据；说明书未给出根路径且对象卡未覆盖时，不把实时目录当快照。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_evidence.py -q`
Expected: FAIL，证据目录尚不存在。

- [ ] **Step 3: 实现确定性证据目录**

将 `_prior_behavior` 改为消费结构化行为事件，保留现有 12,000 字符提示词预算。证据正文读取原始归档或快照，不复用截断后的提示词文本。证据编号由类型、来源和定位信息稳定计算，不使用随机数或遍历序号。

把现有锚点测试迁移到 `resolve_snapshot_anchor`，确保越界、通配字符和快照外绝对路径仍被拦截。产物候选范围使用 Task 2 的根路径声明；没有声明时只使用日志行为证据并记录缺失。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_evidence.py tests/test_discover.py tests/test_dossier.py -q`
Expected: 新证据测试通过；旧 dossier 中尚未迁移的测试允许在 Task 6 前按导入迁移，但不能删除锚点安全断言。

- [ ] **Step 5: 提交**

```bash
git add collector/evidence.py collector/discover.py collector/dossier.py tests/test_evidence.py tests/test_discover.py tests/test_dossier.py
git commit -m "feat: 为 P1 根因链建立可核对证据目录"
```

### Task 4: 把跨会话拼接改为证据确认的并案

**Files:**
- Modify: `collector/stitch.py:50-93`
- Create: `collector/investigate.py`
- Test: `tests/test_stitch.py`
- Test: `tests/test_investigate.py`

**Interfaces:**
- Produces: `candidate_edges(seed_ids: List[str], graph: dict) -> List[dict]`，只返回候选边，不返回已并案会话。
- Consumes: 每个纠偏包先由 `build_packet_evidence(...)` 生成独立证据目录，因此并案不依赖分组结果。
- Produces: `group_same_problem(proposals: List[dict], packets: List[dict], graph: dict, evidence_by_hash: Dict[str, List[dict]], client, cache, usage, token_limit, stats) -> List[dict]`。
- 每组返回 `proposal_hashes`、`session_ids`、`edges`、`merge_evidence_ids`；非种子材料必须有用户裁决、错误产出或行为证据支持。

- [ ] **Step 1: 写失败测试**

```python
def test_shared_documents_alone_do_not_merge(fake_client):
    groups = group_same_problem([m1_case, m2_case], packets, shared_doc_graph,
                                evidence_by_hash, fake_client, cache, usage, limit, stats)
    assert len(groups) == 2
```

另测：模型返回 `same_problem=true` 但没有有效证据编号时仍不并案；有相同错误产出证据时可以并入未认账的审计材料；从已确认会话发现下一跳候选时仍需再次确认；同一会话的无关纠偏不进入组。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_stitch.py tests/test_investigate.py -q`
Expected: 旧传递闭包测试与新确认测试发生冲突，新测试失败。

- [ ] **Step 3: 实现候选召回与逐边确认**

保留 `build_graph` 的两种现有候选信号。并案模型只接收两边的证据目录，返回 `{"same_problem": bool, "evidence_ids": [...], "reason": str}`。代码要求理由中至少一条有效证据来自每一侧，否则拒绝并案。可以沿已确认会话继续发现候选，但每条新边都独立确认，不能自动传递合并。

并案结果使用实际提示词指纹缓存，调用计数和每日限额与现有分析共用。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_stitch.py tests/test_investigate.py tests/test_discover.py -q`
Expected: PASS；共享路径不再直接决定并案。

- [ ] **Step 5: 提交**

```bash
git add collector/stitch.py collector/investigate.py tests/test_stitch.py tests/test_investigate.py
git commit -m "fix: 跨会话候选须经同问题证据确认才并案"
```

### Task 5: 校验根因调查、最终裁决与 P2 状态

**Files:**
- Modify: `collector/investigate.py`
- Test: `tests/test_investigate.py`

**Interfaces:**
- Produces: `investigate_group(group: dict, catalog: List[dict], fingerprint: dict, client, cache, usage, token_limit, stats) -> dict`。
- Produces: `validate_investigation(response: dict, catalog: List[dict], fingerprint: dict) -> dict`，返回规范化调查结果和经代码限制后的 `root_cause.status`。
- 规范化结果另含组内最高的 `severity`，供严重问题通知使用。
- 模型输出字段为 `title`、`problem`、`cause_category`、`final_verdict_evidence_ids`、`superseded_verdicts`、`root_cause`、`inferred_adjustments`、`timeline_evidence_ids`。
- `cause_category` 只能是 `wrong_rule`、`conflicting_or_ambiguous_rule`、`missing_constraint`、`not_followed`。
- `root_cause` 固定含 `status`、`output_evidence_ids`、`action_evidence_ids`、`step_evidence_id`、`rule_evidence_ids`、`explanation`、`missing_evidence`。

- [ ] **Step 1: 写失败测试**

```python
def test_final_verdict_uses_later_reversal():
    result = validate_investigation(response_with_reversal, catalog, historical_fp)
    assert result["final_verdict_evidence_ids"] == ["E-later"]
    assert result["superseded_verdicts"] == [
        {"evidence_id": "E-earlier", "superseded_by": "E-later"}
    ]


def test_current_fingerprint_without_historical_rules_cannot_be_located():
    result = validate_investigation(complete_located_response, catalog, {"tier": 3})
    assert result["root_cause"]["status"] == "partial"
```

参数化删除 `user_verdict`、`error_output`、`generation_action`、`skill_step`、`skill_rule`：只有用户裁决和错误行为可确认时为 `unresolved`，已有更后面的链条但缺环时为 `partial`。另测未知证据编号、错误的取代时间顺序和缺失约束没有检查范围时都不能保持 `located`。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_investigate.py -q`
Expected: 新增调查校验测试失败。

- [ ] **Step 3: 实现模型调查与代码限制**

调查提示词只提供带编号的证据，模型引用编号，不生成用户引文或文件行号。代码按时间戳和同会话行号排序时间线并检查取代关系。模型可以给出三档状态，但代码发现缺环、引用错误或只有当前指纹时必须降级；代码不把模型给出的 `partial` 擅自提升为 `located`。

认定 `missing_constraint` 时，必须同时有执行步骤和已检查的规则证据，并在 `missing_evidence` 或因果说明中记录本应覆盖该约束的步骤。无法满足就保留案卷并降级。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_investigate.py tests/test_evidence.py -q`
Expected: PASS；五类必需证据任一缺失都会阻止 `located`。

- [ ] **Step 5: 提交**

```bash
git add collector/investigate.py tests/test_investigate.py
git commit -m "feat: 校验最终裁决与根因证据链状态"
```

### Task 6: 生成单篇报告、机器状态和问题总目录

**Files:**
- Modify: `collector/dossier.py`
- Test: `tests/test_dossier.py`

**Interfaces:**
- Consumes: Task 5 的调查结果和 Task 3 的证据目录。
- Produces: `build_case(case_id: str, project: str, investigation: dict, catalog: List[dict], fingerprint: dict, selection_records: List[dict], out_root: Path) -> Path`。
- Produces: `write_case_index(cases: List[dict], out_root: Path) -> Path`。
- Produces: `p2_eligible_cases(cases_root: Path) -> List[dict]`，这是后续 P2 素材包唯一案卷入口。
- Produces: `write_severe_notices(cases: List[dict], data_dir: Path) -> Path`，内容由案卷时间决定，不写当前时间。

- [ ] **Step 1: 用新契约替换旧五件套测试**

```python
assert sorted(p.name for p in case_dir.iterdir()) == ["case.json", "report.md"]
assert case["final_verdict_evidence_ids"] == ["E-later"]
assert case["root_cause"]["status"] == "partial"
assert "## 补证清单" in report
assert "用户明确要求" in report and "模型推断" in report
```

另测：`located` 报告不出现补证清单；报告八个规定章节顺序正确；总目录按项目和三档状态分组且链接可打开；标题、状态和证据编号在三个文件中一致；只触碰同批文档的无关会话不出现在时间线；P2 入口只返回 `located`；严重问题通知重复写出不追加重复行。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_dossier.py -q`
Expected: 旧五件套断言被替换后，新文件和筛选断言失败。

- [ ] **Step 3: 从同一份案卷数据生成所有输出**

删除五个旧写入函数，不再生成 `scenario.md`。`case.json` 至少包含 SPEC CON-4 的字段，并保存选材候选、选中、未选、候选外路径、读取失败、截断和理由。报告中的用户明确要求直接渲染最终裁决证据原文，模型只负责 `inferred_adjustments`。

JSON 使用固定缩进和排序键，报告、目录、通知都按稳定顺序写出。`p2_eligible_cases` 不信任额外布尔字段，只检查 `root_cause.status` 和必需证据引用。

- [ ] **Step 4: 运行测试并确认通过**

Run: `python3 -m pytest tests/test_dossier.py tests/test_investigate.py -q`
Expected: PASS；旧锚点安全测试已在 Task 3 保留。

- [ ] **Step 5: 提交**

```bash
git add collector/dossier.py tests/test_dossier.py
git commit -m "feat: 输出根因报告、机器状态与问题总目录"
```

### Task 7: 串接 CLI，并让重跑与材料变化都正确

**Files:**
- Modify: `collector/cli.py:93-193`
- Modify: `collector/llm.py` 仅复用现有提示词指纹缓存，不新增缓存机制。
- Test: `tests/test_cli.py:89-213`
- Test: `tests/test_llm.py`

**Interfaces:**
- Consumes: Task 1~6 的全部接口。
- Produces: `rsi distill` 的完整流程：解析当前归档 → 自动发现 → 证据确认并案 → 历史规则与证据目录 → 根因调查 → 两文件案卷和总目录。
- Produces: 模型调用统计区分选材、缺陷分析、并案和根因调查；缓存键都包含实际提示词指纹；缺陷分析、并案和根因调查分别使用 `analysis:`、`merge:`、`investigation:` 前缀，避免不同用途共用同一键。

- [ ] **Step 1: 写 CLI 失败测试**

更新 `test_distill_writes_dossier_and_idempotent`：首次生成 `report.md`、`case.json`、`index.md`，第二次事件新增 0、模型调用 0、所有案卷与目录字节不变。更新材料变化测试：第二次不仅重新分析，还必须把新证据写进报告。

新增：只有验收或夸赞而没有缺陷时不建立问题案；调查缓存命中不受当日限额拦截；已有案卷在证据删除后重写为 `partial` 或 `unresolved`，而不是因目录存在而跳过。

- [ ] **Step 2: 运行测试并确认失败**

Run: `python3 -m pytest tests/test_cli.py tests/test_llm.py -q`
Expected: 当前五件套和目录跳过逻辑使新断言失败。

- [ ] **Step 3: 替换 CLI 装配逻辑**

报告分析使用本次从归档和快照读出的事件，不让 SQLite 中尚未清理的旧行继续支撑已删除证据；事件仍按现有方式幂等入库。移除 `if out.exists(): continue`，每次根据当前材料确定性重写。组内每个会话解析对应规则，事发会话的规则优先于审计或质询会话。

所有新模型调用走现有 `AnalysisCache` 和 `UsageTracker`。`--reanalyze` 可强制缺陷与根因分析，材料未变的选材缓存仍复用。真实命令仍只在最后验收运行。

- [ ] **Step 4: 运行完整测试**

Run: `python3 -m pytest -q`
Expected: 全部 PASS，无网络测试。

- [ ] **Step 5: 提交**

```bash
git add collector/cli.py collector/llm.py tests/test_cli.py tests/test_llm.py
git commit -m "feat: rsi distill 生成可补证、可放行的根因案卷"
```

### Task 8: 用 d3/d4 做新版 P1 验收并回写状态

**Files:**
- Modify after evidence passes: `SPEC.md:103-109`
- Modify after evidence passes: `README.md:13`
- No production code unless a test first reproduces an acceptance failure.

**Interfaces:**
- Consumes: 完整 `rsi distill` 和 `p2_eligible_cases`。
- Produces: 六项 P1 验收的实际结果；任何一项未验证都保持未勾选。

- [ ] **Step 1: 保留旧运行数据并建立验收起点**

先备份现有 `.data/cases/` 和 `.data/notices/`，避免旧五件套与新案卷混在一起。不得改动归档、产物快照或 `config.yaml`。记录验收开始时间和每条命令退出码。

- [ ] **Step 2: 零人工清单重建真实案卷**

Run: `./rsi distill --skill module-design`
Expected: 退出码 0；没有向程序提供 d3/d4 清单；输出包含实际模型调用与缓存统计。若每日限额不足或材料不足，停止并保留补证案卷，不宣称通过。

用只输出案号、状态和证据编号的脚本核对：d3、d4 是不同案卷；最终裁决分别对应 d3/d4；错误产出分别能定位到 `M1/module-design.md:53` 和 `M3/module-design.md:57`；两案都有生成动作、skill 步骤和事发规则证据。

- [ ] **Step 3: 核对裁决反转、并案、目录与删除降级**

d4 案卷必须保留问题、全部 3 个选项、自由输入原文和后续取代关系；早期决定不出现在 `final_verdict_evidence_ids`。审计或质询会话每次入案都必须有对应 `merge_evidence_ids`，d3/d4 不得混入同一案。

在真实案卷数据副本上分别移除五类必需证据并调用调查校验与 P2 入口：案卷仍存在，状态不得保持 `located`，`p2_eligible_cases` 不含该案。恢复完整材料并复核后才允许恢复 `located`。

- [ ] **Step 4: 复核严重通知与幂等**

Run: 再次执行 `./rsi distill --skill module-design`
Expected: 相同材料下事件新增 0、模型调用 0；比较重跑前后 `.data/cases` 和 `.data/notices/severe.md` 的哈希，内容不变。

Run: `python3 -m pytest -q`
Expected: 全部 PASS。

- [ ] **Step 5: 只在证据齐全时回写文档并提交**

逐项把实际通过的 `SPEC.md:103-109` 勾选。README 改为“P1 根因调查报告已完成”，不再写 18 案五件套。若真实验收未完成，只记录未完成项，不修改完成状态。

```bash
git add SPEC.md README.md
git commit -m "docs: 记录 P1 根因调查报告验收结果"
```
