# P1 第二步离线实验入口

[通用提示词全文](generic-prompt.txt)包含六问和案件输入占位符。每次 prepare 生成的 prompt-2.txt 还包含该案的冻结证据、第一步回答、评审轮次和可选坐标。上下游关系线索可以省略，证据包的分组标题随原始输入保留。

现行协议由 `collector.step2` 生成。模型在每项判断旁选择行段，代码回读原文。本目录原有的 `materials.py`、提示词、Schema 和示例保留用于复核旧版实验。[已批准设计](../../superpowers/specs/2026-12-10-p1-step2-evidence-and-review-inputs-design.md)

在仓库根目录运行以下命令。准备阶段只读取本地文件。每轮实验使用新的输出目录。

```sh
python -m collector.step2 prepare --evidence pack.md --rounds rounds.json \
  --first response-1.json --out run
python -m collector.step2 finalize --run run --response response-2.txt
```

`rounds.json` 按时间线顺序列出各轮的 `stage`（阶段标识）、`report`（冻结包内报告编号）和 `locator`（报告的归档位置）。已知本轮委派时可列 `prompt`（包内委派编号）。准备阶段可显式传入 `--collection` 和冻结的收集器 JSON 路径，把所列各轮配对的委派及读取记录纳入提示词。省略该参数可复现原包下的读取缺口。

准备阶段保存发送用提示词、输出 Schema 和冻结输入。核对阶段读取该次冻结输入及模型原始回答。坐标唯一时，程序保存各行的原文和出处。坐标有歧义或缺行时，程序在 `step2.json` 中记录对应判断及错误，保留其他回答。退出码 0 表示程序通过了该冻结版本的检查。判断是否由所引材料支持，另作语义验收。调用现有案卷写入函数时，将这份核对结果作为调查结果的 `step2` 字段交给 `build_case`。

新版提示词列出冻结包内每条消息的可选坐标和连续行段。正文可以在所列范围内选择更小的行段；跨缺行的选择会报错。引用会话位置或出处中记载的时间时，使用 `【E编号 出处】`，代码回读冻结包的出处原文。出处坐标不能单独支持关于评审报告正文的判断。每项判断单独保留语义复核状态，复核时将具体主张与实际选中的原文对照。

第 6 版的每项判断保留独立的引用数组。引用中原会话消息行用于区分同一证据里的多条消息，单条消息填 null。起止行是所选消息内部的行号。三个行号均填 null 时只引用出处。程序从冻结证据取回各行，并用换行连接生成逐字引文。

```json
[{"判断":"交付说明指定了图册排序方式","引用":[{"证据编号":"E2","原会话消息行":null,"起始行":1,"结束行":2}]}]
```

finalize 生成 step2.json 和 review-request.json。退出码 0 表示结构和坐标可核对。把 review-request.json 交给独立复核人或独立模型会话，逐项核对主张与所列原文。复核方返回 JSON 对象，包含本次 request_id 和 decisions 数组，每项填写原 path、布尔值 supported 及非空 reason。缺失、重复和其他请求的决定无法完成复核。

```sh
python -m collector.step2 review --run run --decisions verdict.json
```

review-result.json 保留复核决定和待修清单 repairs。修订按路径回到有问题的判断或字段。整体验收以 review 的退出码和 passed 为准。

旧实验的 finalize 仍按冻结版本执行。如需按新版重新检查第五版的回答，请另外指定新目录。此命令只转换可识别的旧坐标，保留原选行号；出处或行号含混时记录问题。原实验和原始回答保留在原处。

```sh
python -m collector.step2 replay-v5 --run old-run --response old-run/response-2.txt --out replay
```

### 第七版六问与整问复核

新版 prepare 按具体决定、评审、披露、承接、评审执行、纠偏生成六问。无轮次时仍需回答评审规则的适用情况。finalize 从冻结包取原文，并在复核请求中附完整回答、案件证据、轮次和调查要求。每问的完整性决定使用只含问题名的路径，与逐条主张的决定一并返回。旧版冻结包按其原提示词和字段重放。

单案授权后可在独立目录调用模型运行第二步。以下参数使用每百万 token 的人民币价格上限。运行器为每次生成与复核重新建立会话，将实际用量与按上限折算的费用分别留档。初审退回时合并修订一次。复核请求附上先前的退回理由。达到限额或请求失败时保存停止原因，result.json 的 passed 决定第二步能否放行。

```sh
python -m collector.step2_run --prepared prepared --out new-case-run --config config.yaml \
  --model deepseek-flash --input-rate 2 --output-rate 8 --max-tokens 32768
```

同一轮次的对照样本用 `python -m collector.step2 score --config config.yaml --sample sample.json` 评分。样本格式为 `{"items":[{"expected":false,"actual":true}]}`，其中 expected 是独立评分，actual 是复核决定，true 表示保留。可重复传入 --sample 汇总同轮次的不同样本。初审和修订后复查分别评分。输出记录两类判断各自的分子、分母和当次配置阈值。任一类缺样本时记“未检验”。

### 第八版事实调查

新准备的实验使用事实调查六问。独立复核同时检查每条事实、每问的用户问题和已识别的关键前提。返回对象必须包含本次 `request_id` 和 `decisions` 数组。复核请求里的 `items` 是待判断的路径。修订后复查涉及的问题和全部整问路径，其他已成立的事实沿用原决定。

每项先后陈述用可选的 `先后引用` 指定先后两条引用的下标。程序比较可定位的同会话消息顺序和出处时间。缺少这些结构化信息时，独立复核仍须检查时间依据。

关键补查在冻结包内执行。可以按证据编号、原始出处、标题或指定会话查找。结果保存在 `search_results` 中，包含实际涉及的证据编号及命中坐标。冻结材料未覆盖指定范围时保存原因和受影响的疑问。整问复核须检查命中是否补足了缺口。

单次输出额度须与授权批次一致。硬删除已知案件完整初答使用的上限是 65,536 token。
