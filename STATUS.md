# RSI 进度与反馈

有效 · [首页](README.md) · [如何亲自验收](docs/验收.md) · [工作约定](docs/项目维护.md)

**P1 未通过。** [共同事实候选及下一批授权](#共同事实候选) · [实施基线](docs/superpowers/specs/2026-12-15-p1-independent-review-spec.md) · [执行与放行条件](docs/superpowers/plans/2026-12-15-p1-independent-review.md) · [本轮验证](#本轮验证)。仅完成离线检查的功能仍需真实验收。

|进度|优先级|用户能得到什么|证据或下一项验收|
|---|---|---|---|
|本地已实现|高|按工作目录采集 Claude、Codex 会话及产物，保留历史版本|[版本清单](collector/collection.py#L29) · [来源和权限反例](tests/test_collection.py)|
|本地已实现|高|按入口逐项调查，检查执行回执、单项裁决、修订及反证|[协议反例](tests/test_production_report.py) · 验收 5–10|
|正在推进|最高|让每个需求有进度、验收入口和反馈处理结果|[管理验收](docs/验收.md#项目维护验收) · 本机已注册，首次定时执行、桌面送达及合并待验|
|部分真实核对|最高|自动采集与回查历史|真实 Claude 目录已抽查。Codex、连续跨技能调查仍需真实样本。见下方记录|
|待真实验收|最高|从本批清单找到所有入口及中断原因|[批次结果](collector/batch.py#L23) · [命令行回归](tests/test_cli.py)|
|待真实验收|高|打开原问题报告并复核改进阶段收件资格|[案卷检查](collector/dossier.py#L573) · [收件反例](tests/test_dossier.py)|
|待前置能力达标|后续|获得改进建议、考题和新旧技能对比结果|[改进规格](docs/superpowers/specs/2026-12-07-p2-skill-improvement-and-evaluation-spec.md) · [评测规格](docs/superpowers/specs/2026-12-07-p3-skill-comparison-and-report-spec.md) · 验收 19–20|

## 反馈处理

|来源与诉求|收益、成本与判断|决定及结果|
|---|---|---|
|12 月 15 日用户要求只给工作目录和技能|影响每次调查。需要适配两类会话和证据发现，成本较高。避免漏证优先|采纳，计划 B，验收 1–4|
|同一目录跨技能追查后续问题|旧产物被覆盖后难以补救。版本保存有存储成本|采纳，计划 B 连续调查，验收 13–18|
|接管进度、反馈、验收和文档维护|减少用户反复追问和手工核对。优先复用本机调度|采纳，见管理验收|

## 运行与交付记录

每次有变化时记录北京时间、已结束或仍在运行、结果、命令或本地证据路径、PR 和下一步。只有用户场景通过才写“已交付”。本地结果、远端合并与真实验收分开记录。

### 2026-12-15 · 北京时间

- 14:50，全量离线测试已结束。`python -B -m pytest -q` 返回 0，342 项通过、1 项警告。本地记录 `.data/owner/baseline.log`。这不是 P1 真实验收。
- 14:52，本机 `launchctl print gui/$(id -u)/local.rsi.owner` 显示已注册。手动只读启动检查 14:52:49 结束，返回 0，结果为 `RSI_READY`。见 `.data/owner/runs.log`。定时工作轮、通知送达与真实反馈处理待首次核对。
- 14:54，临时仓库模拟新增反馈、重复读取、改写、未归类文档及错误链接的检查已通过。用 `/usr/bin/python3 "$HOME/Library/Application Support/RSI/runner.py" --scan` 可刷新本地 `.data/owner/scan.json`。该检查只核对文件、链接和反馈变化，内容一致性由维护任务另审。
- 14:54，远端核对已结束。`gh repo view` 连接失败，`git ls-remote --symref origin HEAD` 无法解析 github.com。尚未创建或合并 PR。恢复后先核对默认分支和权限，再隔离既有未提交工作。

- 15:02:11（北京时间），按[本机代理配置](docs/项目维护.md#本机-github-连接)执行 Git 和 gh 只读检查，两条命令均已结束。远端连接已恢复，默认分支为 `main`，仓库公开，账号权限为 ADMIN。推送、PR 和自动合并尚未验证。

## 本轮验证

以下时间为 2026-12-15 北京时间。真实数据、回包和配置仅保存在本机。

- 17:35:19，独立采集进程已结束。工作目录为 mechunit-memory，目标为 module-design。清单 `/private/tmp/rsi-collection.VQkjZN1X/collections/705b0a7101ab42f2a72431360b9c0332/manifest.json` 记录 11 份 Claude 主会话和 77 份产物。40 行及 2 个文件因敏感信息筛查排除。没有匹配的 Codex 样本。
- 17:39:07，第二版 1c3bcc97b7dd4c1199d990a1130c73ee 的历史补查已结束。以 session 范围和 history=true 回查首版，第 699、857 行与原验收归档一致。第 241 行返回部分读取。
- 17:46:23，`python -B -m pytest -q -p no:cacheprovider` 已结束，384 项通过，1 项依赖警告。17:57:50 新增双来源跨技能联测已结束，见 `tests/test_cli.py::test_unconfigured_two_source_project_switches_skill_without_overwriting`。使用模拟模型。
- 17:47:14，真实采集副本的零额度运行已结束。67 条发言待查，未调用模型。见本机 `/private/tmp` 之外的系统临时目录 `rsi-clean-eh2rzppw/runs/523d9fd7f99f438cb6a941ae52de4dc9/result.json`。该项只验证限额和入口对账。
- 17:48:37 启动受限回归。用户批准硬删除案 150 万词元。仅用脱敏会话中技能注入与硬删除相关片段，另取模块验证和状态文件的相关行。其他会话、评分答案及独立样本未纳入。目录 `.data/acceptance/rsi-authorized-8ambmwmu`，命令为 `python -B -u ./rsi distill --skill module-design --data-dir .data/acceptance/rsi-authorized-8ambmwmu --batch-token-limit 1500000`。18:06:30 执行 `shasum -a 256 -c` 核对 inputs.sha256 时未报告不一致。该批结果只计受限回归。
- 19:04:12，首轮受限回归已结束。[本批清单](.data/acceptance/rsi-authorized-8ambmwmu/latest.md)记录 5 个入口。系统对第 857 行立案，查到助手曾把未经用户同意的代价说成用户已接受。第 699 行按需求澄清处理，原输入漏掉第 680 行相关原文，不能据此认可该判断。正式报告和 P2 收件均为 0。20:52:51 核对完毕，[请求流水](.data/acceptance/rsi-authorized-8ambmwmu/runs/f37d46dde4ed4cf4bed93fa42c820569/requests.jsonl)共 13 笔，已结算 173,156 token。第 12、13 笔均因达到输出限制而截断。
- 20:41:32 至 20:47:03，补回原文后的[补验](.data/acceptance/rsi-authorized-8ambmwmu/supplement/latest.md)已结束。[请求流水](.data/acceptance/rsi-authorized-8ambmwmu/supplement/runs/74301a9b1a084ec78da1a0785e5cc923/requests.jsonl)仅第 1 笔发出，HTTP 请求失败。旧版未保留状态码，无法认定原因。旧版命令行把 4 次拦截也计入调用。用量未知，不能按零计。20:52:00 读取[共享日账](.data/usage-2026-12-15.json)时该笔仍待核对。已暂停外发。请求体 2,013 字节，最大输出 65,536 token。建议保守占用 70,000 token，等用户决定，尚未记成实耗。
- 20:52:42，执行 `python -B -m pytest -q -p no:cacheprovider` 已结束，390 项通过，1 项依赖警告，见本机 `/tmp/rsi-full8.log`。`git diff --check` 已结束，无输出。新增[真实回包与事后同意反例](tests/test_discover.py)和[请求失败记账反例](tests/test_cli.py)。新版本分别记录尝试、发出、已结算和未知用量。错误记录保留 HTTP 状态和脱敏诊断。更改尚未经过真实服务复验。
- 截至上述检查，下一项为在同一授权范围内重验硬删除案，逐项复核第 699、857、864 行、事实审核、正式报告与下游收件。独立事故、同目录跨技能连续调查和真实双来源覆盖仍未验收。用户本批授权不含这些材料。

## 硬删除案复验与费用核对

以下为北京时间。所列进程均已结束。该批仅覆盖脱敏的 mechunit-memory / module-design 硬删除案。

- 2026-12-15 20:57:58，按用户决定把 HTTP 错误的未知用量单列预留 70,000 token，仍保留原先已结算的 173,156 token。[调整前](.data/acceptance/rsi-authorized-8ambmwmu/retry/ledger-before.json) · [调整后](.data/acceptance/rsi-authorized-8ambmwmu/retry/ledger-approved.json) · [预留回归](tests/test_llm.py#L163)。
- 20:58:18 至 23:07:08，执行 `python -B -u ./rsi distill --skill module-design --data-dir .data/acceptance/rsi-authorized-8ambmwmu/retry --batch-token-limit 1256844`。[记录](.data/acceptance/rsi-authorized-8ambmwmu/retry/live.log)显示 20 次请求消耗 1,078,747 token。[清单](.data/acceptance/rsi-authorized-8ambmwmu/retry/latest.md)把第 684 行判为提问，第 696、699 行分别立案，第 857 行拆为两个调查对象。第 864 行是后续取舍。三案未收齐事实审核，一案未完成联合撰写。交付报告 0 份，P2 收件 0 份。启动版本见本地 retry/frozen，后续修正不追记到本轮成绩。
- 2026-12-16 09:06:25，[并案单项检查](.data/acceptance/rsi-authorized-8ambmwmu/retry/merge-check/groups.json)合并了共同引用第 680 行的两次纠偏。模型把第 864 行写入合并理由，本项拒收。09:35:04，[修正后复查](.data/acceptance/rsi-authorized-8ambmwmu/retry/merge-time/groups.json)只引用第 680、696、699 行，说明了第 699 行新增的免复审要求。仅验证并案，正式报告仍待验。见[时间顺序约束](collector/investigate.py#L195)和[反例](tests/test_investigate.py#L631)。
- 09:35:23 核对各批次 requests.jsonl 与 [15 日日账](.data/usage-2026-12-15.json)、[16 日日账](.data/usage-2026-12-16.json)。已知消耗为 173,156 + 1,078,747 + 2,935 + 1,463 = 1,256,301 token。另有一笔未知用量已预留 70,000 token。原授权剩余 173,699 token。
- 09:35:34，执行 `PYTHONPATH=. python -B .data/acceptance/rsi-authorized-8ambmwmu/retry/review-replay.py`，[离线回放](.data/acceptance/rsi-authorized-8ambmwmu/retry/review-replay.log)核对了三份真实初稿。去掉重复引文后，完整原文目录、当前回答及待审核项保持一致。最小审核提示仍有 288,579 字节，超过[客户端按字节预留输入的可用额度](collector/llm.py#L123)。字节数并非服务端计费量。此次未发出审核请求。下一轮优先减少重复补查，保留反证及每次查询的实际读取范围，重新估算后再申请整案额度。
- 09:07:11，`python -B -m pytest -q -p no:cacheprovider` 已结束，394 项通过，1 项依赖警告，见本机 `/tmp/rsi-full13.log`。09:35:10，`git diff --check` 已结束，无输出。独立事故、连续跨技能和真实双来源仍未验收。

## 重复补查与审核材料 · 2026-12-16 北京时间

本节均为已结束的本地离线检查。P1 仍未通过。此轮没有外发模型请求。

- 10:26:08，全量 `python -B -m pytest -q -p no:cacheprovider` 已结束，400 项通过，1 项依赖警告，见本机 `/tmp/rsi-owner22.log`。10:26:47 再次执行 `git diff --check`，无输出。
- 10:26:47，[真实补查回放](tests/test_collection.py#L260)和[审核材料回放](tests/test_production_report.py#L220)已结束。[本机结果](.data/acceptance/rsi-authorized-8ambmwmu/retry/owner-replay.log)显示 28 条原查询的完整回执逐条相同。检索条件各不相同，仍需要分别查找。同一份无锚点会话归档只解析 1 次。带产物锚点或历史版本的查询保留各自的范围校验。相同查询仅改变目的、关键词顺序或重复用词时可复用。审核者重复要求未解决的材料时，对应判断保持待查，见[矛盾回包反例](tests/test_production_report.py#L182)。
- 审核副本复用当前答案及证据原文，保留证据编号、空记录位置和检索回执。下表按历史停案文件名前缀标识。回放逐字核对了证据，重建了完整答案并核对待审位置。未用模拟判断替代真实审核。

|案卷前缀|旧提示字节|新提示字节|待审位置|证据条目|客户端输入预留 token|
|---|---:|---:|---:|---:|---:|
|39171b|365844|181634|79|185|193244|
|54802d|343610|187434|76|162|199267|
|5ac062|288579|181771|94|134|192712|

10:26:26，[断网预检](.data/acceptance/rsi-authorized-8ambmwmu/retry/owner-offline.log)已结束。按原顺序重组 11 份联合撰写请求，提示合计从 2,125,932 字节降到 1,808,719 字节。每条可选引用保持一致。审核按请求封装后的字节数另加包装开销保守预留，上表预留尚未包含输出。剩余 173,699 token 无法发送任一整案审核。客户端现在报告实际拦截原因和输入预留，见[限额反例](tests/test_llm.py#L182)。真实模型能否正确使用精简后的引用仍未验收。未追加额度，未改变证据要求或放行标准。

## 2026-12-16 · 共享调查材料第一阶段

用户已确认[调查结论和四项决定](docs/acceptance/p1-review-materials-2026-12-16.md)。[补充规格](docs/superpowers/specs/2026-12-16-p1-shared-evidence-spec.md)和[计划](docs/superpowers/plans/2026-12-16-p1-shared-evidence.md)已登记。[验收入口](docs/验收.md#同一句话中的独立问题)。P1 仍未通过。

北京时间 11:56:15 前以下本地检查均已结束。未访问付费服务，未外发真实材料。仅验证输入构造、路由、回放与保护条件。

- [离线统计](docs/acceptance/p1_review_replay.py)使用 Q17、20 两份真实请求。分别重组为合计 245,597 字节。只合并材料为 122,923 字节。加入[双问题完整输出模板](collector/production_report.py#L63)后为 125,060 字节，首轮减少约 49.1%。这不代表实际节省的词元或费用。旧答倒序装入新外层协议后仅 Q20 能唯一归属。Q17 涉及其他原话，应单独重取。两份历史回答合计输出 55,981 词元，共同输出可能触及上限。新模型回包及跨问题一致性未验。
- [命令行对照](tests/test_cli.py#L1023)默认关闭共享。实验选项 `--shared-drafts` 仅用于同一入口拆出的两个独立问题。两个问题分别查档、修订、审核和交付。存在退回任务时单独处理。未推广到跨入口，未实施局部免审。
- 三份历史初稿停案回放分别保留 79、76、94 个待审位置及 12、14、22 个预检问题。[新增范围即使零命中也触发整案复审](tests/test_production_report.py#L280)。[重开案卷时核对回执](collector/dossier.py#L514)。旧案若有补查但审核版本未绑定回执，不能沿用旧审核进入 P2，原文件保留。
- `python -B -m pytest -q -p no:cacheprovider` 共 405 项通过，1 项依赖警告。[测试日志](/private/tmp/rsi1216shared-final.log) · [回放日志](/private/tmp/rsi1216shared-final-replay.log)。`git diff --check` 无输出。下一步真实 A/B 对照仍需单独确认材料、服务和批次额度。工作区有此前未提交的生产文件与修改，本轮未混合提交或推送。

## 2026-12-16 · 共享撰写的跨问题审核

北京时间 12:18:52 前下列离线检查均已结束。P1 仍未通过。没有对外发送材料或调用付费模型。

- [实验模式的交付检查](collector/cli.py#L601)在两案分别完成事实与因果审核后，才让独立审核者比较同一原话下的裁决、时间、执行、缺口和解释。[核对材料及校验](collector/production_report.py#L771)绑定两份案号和事实版本。另一案中断时保留已审结果，暂停发布。未决、冲突或错版时两份均不发布。案卷重开时[检查审核记录](collector/dossier.py#L514)。不追溯修改旧报告。旧实验案缺交叉审核时不能直接沿用其 P2 资格。
- [历史回放](docs/acceptance/p1_review_replay.py#L88)以 Q17、Q20 旧初稿模拟比较输入，未填正式根因。两份独立首轮为 245,597 字节。共享首轮为 125,060 字节，加比较请求 37,480 字节共 162,540 字节。如果再单独重取 Q17，则为 285,355 字节，比原独立首轮多 39,758 字节。两种情景均未包含后续补查、单案审核和根因。不能据此确认真实节省。见[回放输出](/private/tmp/rsi-pair-replay.log)。
- [命令行反例](tests/test_cli.py#L1024)覆盖两侧正常、漏答单侧重取、冲突、缺审、错版和另一案中断。模拟判断只验证路由和交付约束。[全量测试](/private/tmp/rsi-pair-full.log)执行 `python -B -m pytest -q -p no:cacheprovider`，409 项通过，1 项依赖警告。真实对照须另获材料、服务和批次额度授权。默认模式保持不变。


## 共同事实候选

2026-12-16 北京时间。以下检查均已结束。用户已批准[共同事实计划](docs/superpowers/plans/2026-12-16-p1-common-facts-delivery.md)，与旧双初稿方向冲突时按共同事实计划执行。本轮没有外发真实材料、调用付费服务、提交或推送。既有未提交修改仍留在工作区。

|检查点|结果与复验入口|
|---|---|
|历史对照与材料|14:28:47 前三份回放完成。[旧版](.data/acceptance/p1-legacy-check.log#L16)和[现版](.data/acceptance/p1-view-check.log#L16)按原输入重组 11 份撰写分别为 1,808,719 和 1,731,121 字节。历史审核目录未补项目时反而增大。见[两种口径、原回包摘要、28 条回执、249 个待审位置及 48 个预检问题](docs/acceptance/p1-common-replay-2026-12-16.md)。[空位、原文和版本边界](tests/test_evidence_view.py)禁止拿空位作证|
|撰写和审核|[实际协议](collector/production_report.py#L102)按完整原话绑定同一入口的独立问题。程序保存同版逐项判断，审核可另查。范围或事实变化后重审。撰写及审核暂定合计五轮补查，依据见[历史记录](docs/acceptance/p1-review-materials-2026-12-16.md#8-补查与成本)。补查后的再次撰写仍可能生成全文。尚未实测模型节省量|
|交付和收件|[共同事实页](collector/dossier.py#L155)、[按问题装配归因材料](collector/production_report.py#L973)、[收件复核](collector/dossier.py#L575)。[模拟命令行](tests/test_cli.py#L1083)覆盖三问题、乱序、单案失败、具体缺口、整组退回与恢复、旧页和跨会话反证。针对[独立审查](docs/acceptance/p1-common-replay-2026-12-16.md#独立代码复查)修正了错版审核、同版退回和用户陈述转裁决后的回读|
|本地验证|14:28:47，`python -B -m pytest -q -p no:cacheprovider` 结束，返回 0。[429 项通过，1 项依赖警告](.data/acceptance/p1-owner-full.log)。`./rsi distill --help`、`git diff --check` 和历史回放差异检查通过。14:31:38，[隔离命令行](.data/acceptance/p1-common-cli.log#L11)按历史回包还原两份调查、三个案号，缺新回包时未发布。14:33:08 前已核对新增文档链接和[候选文件摘要](.data/acceptance/p1-candidate.sha256)，复查用 `shasum -a 256 -c .data/acceptance/p1-candidate.sha256`|
|真实验收|[场景 1–18](docs/验收.md#用户验收清单)本候选逐项均未检验。完整案与缺证案真实收件、盲评分母与重大错误率均未检验。没有正式硬删除报告。多问题共用仅覆盖同一入口。其他会话用户原话只取同一获准目录。大案分组与跨入口独立问题共用仍未验证|

**下一次运行须先获新增授权。** [预算与范围](docs/acceptance/p1-common-replay-2026-12-16.md#待授权的真实回归)仅含硬删除候选组。确认后先复核上列候选摘要及历史清单，再核对共享日账、配置和实际可发送材料。以全新目录运行 `./rsi distill --skill module-design --data-dir "$RUN_DIR" --common-facts --batch-token-limit 3000000`。禁止复用原目录及旧缓存。按[放行表](docs/superpowers/plans/2026-12-15-p1-independent-review.md#放行表)保留未交付和未判项。独立对照和未调试事故另行授权。

## 2026-12-16 · 硬删除候选组真实回归

用户已授权[候选组范围](docs/acceptance/p1-common-replay-2026-12-16.md#待授权的真实回归)，限 api.deepseek.com 的 deepseek-flash，单批 3,000,000 词元。独立对照和未调试事故不在本批范围内。运行目录为 `.data/acceptance/p1-common-1216-live`。本地留存 [候选摘要](.data/acceptance/p1-common-1216-live/candidate.sha256)、[开始前日账](.data/acceptance/p1-common-1216-live/ledger-before.json)、[运行日志](.data/acceptance/p1-common-1216-live/live.log)及[逐次请求](.data/acceptance/p1-common-1216-live/runs/99462b322d9349b89e1e8796d31c32b6/requests.jsonl)。原材料和回包不得提交。

北京时间 15:03:04，系统解释器缺少 yaml，首次启动已退出。15:05:03 使用 `/Users/jarlene/miniconda3/bin/python -u -B ./rsi distill --skill module-design --data-dir .data/acceptance/p1-common-1216-live --common-facts --batch-token-limit 3000000` 启动同一批次。15:05:32 快照中进程未结束，已结算 4 次共 12,630 词元。接续时先核对日志、日账和运行状态，不重复启动。

北京时间 15:29:09，[首次运行](.data/acceptance/p1-common-1216-live/runs/99462b322d9349b89e1e8796d31c32b6/result.json)已退出，返回 0，19 次请求共 859,003 词元，未交付。第 9 次回包的两个引文附有解释，H857 未进入撰写。第 14 次回包放过报错和日志全部被取代的判断。第 18、19 次只答子项，整问审核未收齐。见[请求流水](.data/acceptance/p1-common-1216-live/runs/99462b322d9349b89e1e8796d31c32b6/requests.jsonl#L9)。

我保留原回包，按唯一逐字原文分离括号解释。审核增加稳定编号。补查的归档调用及成功回执可在同一来源、同一版本下配对，执行不能单独证明产物内容。[修复测试](.data/acceptance/p1-common-1216-live/recovery-tests.log)于 15:30:36 前结束，435 项通过，1 项依赖警告。16:01:25 [历史复算](.data/acceptance/p1-common-1216-live/p1_common_replay.log)结束。原 249 项待审与 48 项预检仍按原摘要核对。39171b 的一项 Edit 由预检退回转为可送审，现为 250 项待审、47 项预检，28 条回执一致。

16:00:29 按同一授权的剩余额度 2,140,997 词元[续跑](.data/acceptance/p1-common-1216-live/runs/3ad1a37ecd6e4afeac110d22af6ebcb6/result.json)。[修复版摘要](.data/acceptance/p1-common-1216-live/recovery.sha256)。复用本批未改变的请求，优先 H857。属于修复后继续调查，不能作为独立盲评。16:00:34 快照中尚未结束。
