# 交接：证据挑选与未认账兜底（P1.5 优化项）

> 写给接手的模型（更高级 Claude）。日期 2026-12-03。前序实现：P1 整理器（分支 `p1-distill`，基于 main，17 提交，未合并）。
> **本文档所有断言都要你亲自验证后再信**——数据全在仓库里，验证命令在 §6。
> 你的服务对象是仓库所有者 jarlene（下称"用户"），单人使用，中文交流。

## 0. 一句话任务

P1 已能自动从对话归档发现 skill 缺陷并立案组卷，但有两处质量关键机制是"翻车后临时补的"，需要你重新设计并解决：

1. **证据挑选**：给 LLM 分析师喂哪些材料——现在是"频次优先 + 最多 12 个文件"的拍脑袋截断，会静默丢证据；
2. **未认账兜底**：立案门槛是"模型承认 ∧ 是缺陷"——模型嘴硬时，用户明确判错的真案子会被漏掉（现存 3 例实证）。

## 1. 系统现状（5 分钟读懂）

rsi = 个人 skill 进化平台。两个命令：

```bash
./rsi collect --skill module-design   # P0：归档会话日志+产物快照到 .data/
./rsi distill --skill module-design   # P1：发现→立案→组卷（本项优化的对象）
```

distill 流程（代码入口 `collector/cli.py:_distill`）：

1. 解析 `.data/archive/<项目>/*.jsonl` → 事件入 sqlite（`.data/events.db`，幂等）；
2. 每条**用户纠偏/愤怒/质疑**（关键词三档，`collector/extract.py:correction_tier`）打成一个"纠偏包"（`collector/discover.py:collect_packets`）；
3. 每包配四样材料：用户原话 + 模型紧随的回应 + 窗口内 Read/Grep 的文件 + **触碰阶段的快照产出文档**（`_phase_outputs`，问题一所在地）；
4. 发 deepseek 判断（`collector/llm.py`，结果缓存 `.data/analysis-cache.jsonl`，重跑零调用）；判 `acknowledged ∧ is_defect` → 立案（问题二所在地：`discover.py:judge_packets`）；
5. 立案 → 五件套案卷 `.data/cases/<项目>/<案号>/`（`collector/dossier.py:build_case`）。

需求权威：`SPEC.md`（§3.2 + "P1 实施修正"节）；背景：`PLAN.md`；实施记录：`docs/superpowers/plans/2026-12-03-p1-distill.md`。

## 2. 问题一：证据挑选（材料名额）

### 为什么需要喂产出文档

错误产出（如 M1 设计文档里的全面禁令）多为**脚本渲染生成**，对话里从未被 Read 过——只喂"对话里读过的文件"时 LLM 永远指不出错误在第几行（P1 实现中锚点连续三次全空，最后靠喂快照文档才通）。

### 现状实现（`collector/discover.py:_phase_outputs`）

- 阶段键 = 会话全文中 `.pev/<轮次>/<阶段>` 路径（`stitch.py:pev_key`，已过滤伪键），按**提及频次**排序；
- 每个阶段取快照 `output/**/*.md`，**上限 12 个文件、每个截前 200 行**，带行号 `N|` 前缀喂给 LLM；
- 本项目快照没有该阶段 → 回落其他项目档（跨档质询是常态）。

### 已知缺陷（都有实证）

1. **12 是拍脑袋数**，唯一依据是 token 成本；历史上第一次定 8，恰好把出事的 module 文档挤掉（字典序 api 占满名额）——数字错误的现场证据；
2. **静默截断**：事故会话触碰 16 个候选文档，后 4 个（api C4~C7）被截，无任何日志或卷宗提示；
3. 频次 ≠ 相关：提得多的阶段未必是涉案阶段；
4. 缓存键 = `md5(session_id, line_no, text)`，**不含材料内容**——改喂入规则后旧缓存不会失效，必须 `--reanalyze` 才重判（成本注意：喂文件后单轮全量重析约 100 万 token，喂文件前仅约 9 万）。

### 未决设计点（需先给用户列清单拍板，再动手）

- 名额口径：文件数上限 vs 总量预算（如每包 ≤15 万字符）vs 不设限 + 事后审计；
- 超预算时按什么裁（阶段频次？纠偏文本与文档的词重叠？）；
- 截断必须可见（输出/卷宗标注"已截去 N 个文件"）是否纳入验收；
- 缓存键是否应包含材料指纹（避免规则改动后新旧判定混用）。

## 3. 问题二：未认账兜底（嘴硬漏判）

### 现状

`judge_packets`：`established = acknowledged ∧ is_defect`。两个都真才立案。

### 实证漏判（27 包中 9 个未立案，其中 3 例疑似真案漏掉）

判定数据在 `.data/analysis-cache.jsonl`（27 条，字段 acknowledged/is_defect/summary），可复核：

| 位置 | 用户原话（节选） | LLM 判定 | 疑点 |
|---|---|---|---|
| `13d2408b` L857 | 「…这是用户明确接受的代价" - **错误！**…只报错，记入日志，但不作为新保存！！」 | acknowledged=False, is_defect=True | 用户推翻自己先前拍板的反转裁决，模型未认账 |
| `d2ce7a04` L230 | 「好，我去问这个傻逼Module-design 为啥这么设计」 | acknowledged=False, is_defect=True | 审计会话里的质问，被质问对象不在场，无人认账 |
| `d35c48f1` L2641 | 质疑查询结果不提供下一页，要求改 | acknowledged=False, is_defect=True | 模型只评估改动成本，未认错也未改 |

（另 `6ad991d6` L1823「你的最终prd产出是哪份文档？」为边界例：产出归属不清算不算缺陷，可一并考虑。）

### 未决设计点

- 兜底判据：什么算"用户明确判错"——`severity ∈ {severe}`？文本含"错误！"？还是两者；
- 兜底案的呈现：立案但卷宗标"待核实"（低置信度）vs 单独"待核实"名单不立案；
- 误报成本：兜底放宽后 false positive 会涨，抽查清单怎么给用户（现行 severe 通知落 `.data/notices/severe.md` 可复用）；
- 与 P3 的关系：将来沙箱重考会独立验证缺陷真伪——兜底案是否可以"立案但不进考题"。

## 4. 硬约束（SPEC 护栏 + 用户拍板，不许破）

- **缓存幂等**：已判定的包重跑零 LLM 调用；改动判定逻辑用 `--reanalyze`；
- **引文防幻觉**：LLM 给的 verdict_quotes 必须逐字 ∈ 归档用户原话，否则丢弃并记录（`dossier._validated_quotes`，不许放松）；
- **锚点三原则**：只在快照内、跨档搜索、字面路径（`dossier._resolve_anchor`，评审 I-1/I-2/I-5 的修复，不许回退）；
- **token 预算**：每日 ≤500 万（`config.yaml` 的 `daily_token_limit`，用户已填 key 和模型名 deepseek-flash）；**config.yaml 是用户的文件，只读，绝不改**（模板才可动：`config.example.yaml`）；
- 测试零网络（FakeClient/monkeypatch 注入）；Python 3.10；依赖仅 stdlib+PyYAML；
- **工作方式（用户明确要求）**：任何质量关键决定——数字、门槛、词表——必须**先列清单让用户拍板再动手**；实现走 TDD（先看测试失败）；给用户的清单和报告必须说人话（禁术语电报体）。

## 5. 已排查、不用再查的

- 关键词表召回：用宽口径疑似不满词（不对/矛盾/自作主张/多余/瞎/乱…）反查 16 个会话全部人类发言，**0 条漏捞**——词表现在够用，出现第一例漏捞再补；
- 假人类行混入（命令回显/isMeta/peer 帧）：已防住，有测试；
- 已知缓修 Minor（不影响本项，别顺手修除非用户点头）：M-1 网络故障中程裸 traceback、M-3 答案含裸英文引号截断、M-4 四处读文件未显式 utf-8、M-5 测试死代码。

## 6. 验证命令（动手前先跑一遍建立基线）

```bash
cd /Users/jarlene/project/pre-mechunit/autark-harness-rsi
python3 -m pytest -q                      # 基线：82 passed
./rsi distill --skill module-design       # 缓存全命中，零 token，重建 18 案卷宗
# 改判定/喂入逻辑后：
./rsi distill --skill module-design --reanalyze   # 全量重判（约 100 万 token，留意当日额度）
# 核对锚点底线（修复后现状，不许劣化）：
grep -l "不实现保存、删除、防重放" .data/cases/*/*/behavior.md | wc -l   # =3（d3, M1:53）
grep -l "M3-C7" .data/cases/*/*/behavior.md | wc -l                     # =4（d4, M3:57）
```

## 7. 验收建议（两项各自的"做完"标准，最终由用户定）

- **问题一**：任何包的材料截断要么不发生、要么在输出/卷宗中可见且可解释；27 个真实包重放后 d3/d4 锚点不劣化（底线见 §6）；单包成本有上限且口径经用户拍板。
- **问题二**：§3 三条疑似漏判各有明确归宿（立案/不立案 + 理由）；兜底案有置信度标注；重放后新增案数量合理，附人工抽查清单给用户。
