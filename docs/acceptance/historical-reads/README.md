# 亲自验收历史文档回查

在仓库根目录运行。此命令会调用三次正式入口 `python -m collector.evidence_collection`，每次新建证据包，再独立读取原始 JSONL 逐条比对。依赖为项目的 Python 环境及本机已有的 `.data/archive/mechunit-memory`。

```sh
PYTHON=/Users/jarlene/miniconda3/bin/python3 sh docs/acceptance/historical-reads/run.sh
```

| 你在查什么 | 输入程序的线索 | 你应该看到什么 |
|---|---|---|
| 为什么有内容类型筛选？ | 原话 6ad991d6… L459；已定位的源码写入为同会话 L83/B1；关键词为“内容类型”和 `content_type`。 | 归档同会话 L30，读取 first-closed-loop.md。文档第 123 行列出“内容类型筛选”，第 226 行说明“按时间和内容类型缩小范围”。两处都要出现。 |
| 记忆版本校验引用了什么需求？ | 原话 3c4a9860… L311；已定位的架构稿写入为 03662a37… L246/B1；关键词仅为“版本”。 | 写入稿的主张与依据在同一条 write 证据内。依据指向 C03 和 C04；归档 03662a37… L48 是当时读取的 product-requirements.md。文档第 101、102 行分别写删除确认及目标歧义。 |

请求里给了写入位置。这是“已定位写入之后”的验收。输入没有指定要读哪个文件、需求编号、答案行号或答案片段。这两个请求都是普通 JSON，可直接查看或调整：[内容类型](content-type.json) · [记忆版本](version.json)。

## 不依赖检查脚本，亲眼核对

用下列命令打开事发 Read 返回的原文。开头的 123、226 等是文档自己的行号；sed 选择的是归档行号。第一个命令应显示两处命中；第二个命令应能读到 C03、C04 的完整约束。

```sh
sed -n '30p' .data/archive/mechunit-memory/6ad991d6-b28e-463b-aa48-8ac47c93f4e9.jsonl | jq -r '.message.content[0].content' | rg '内容类型'
sed -n '48p' .data/archive/mechunit-memory/03662a37-7137-497e-b48b-c6a7a870ed69.jsonl | jq -r '.message.content[0].content' | rg '^(101|102)\s'
```

脚本第一行会打印证据包目录。把下面的路径换成它打印的目录，可检查自己的运行结果。每条命中都应有同一写入者的会话、成功 Read 回执、写入前的归档位置、当时的文档路径、原文和命中词。原回执不带文档行号时，document_line 为 null，仍保留回执内的位置 result_line。

```sh
out='/替换为脚本打印的目录'
jq '.evidence[] | select(.kind=="historical_read_hit") | {locator,path,document_line,matched,text}' "$out/content-type.json"
jq '.evidence[] | select(.kind=="write") | {locator,claim,basis}' "$out/version.json"
```

**判失败的情形**包括漏掉第二处命中、把后读的文档算成写入依据、用当前文件覆盖当时的文字，或把匹配的 C03/C04 当作“用户要求版本校验”的结论。收集器交付的是候选证据；证据支持多强的结论，需要阅读者判断。默认运行时，selection.budget.changes 应为空，before_chars 和 after_chars 应相等。

## 转发评审与 RSI 案卷

同一脚本还会重放删除架构候选，逐字比较默认完整证据包中归档第 392、693、904 行的转发评审。用 `python -m pytest -q tests/test_cli.py -k delivers_archived_context` 可从 RSI 命令入口验收到 P2 读取案卷。该测试使用替身模型，检查分析和调查实际收到的提示词，并从 P2 可读取的案卷核对原文与行号。


## 原始请求的完整收集量

2026-12-09 11:55（上海时间），从仓库根目录用独立收集命令重跑 `.data/experiments/p1-evidence-2026-12-07-first` 下列三个案例的原始 request.json。三次命令均已结束。计数取自输出的 evidence 数组长度、selection.budget.after_chars 和 JSON 文件字节数。三个包的 before_chars 与 after_chars 各自相等，changes 均为空。

| 请求目录 | 证据条数 | 证据正文字符数 | JSON 字节数 |
|---|---:|---:|---:|
| entry-replay | 1,548 | 1,440,543 | 2,941,970 |
| deletion-architecture | 4,990 | 4,824,678 | 9,809,169 |
| deletion-d3-script | 2,324 | 2,098,328 | 4,351,892 |

删除架构包中，产物快照命中片段占 1,071,021 个正文字符，思考记录占 984,328 个，脚本返回占 898,321 个。上述统计衡量收集体积；本轮未重新逐项评定命中与问题的相关性。
