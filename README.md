# skill-rsi

个人的 skill 进化平台：把日常使用中的用户纠偏变成考题，用"沙箱重考 + 三档建议书"数据驱动地进化 Claude Code skills。

独立仓库，不依附任何被进化的 skill 项目（铁律一）——pev-skills 是第一个客户。

- **计划书（唯一实施依据，大白话版）**：[PLAN.md](PLAN.md)
- 首个进化对象卡：[targets/module-design.yaml](targets/module-design.yaml)
- 运行数据在 `.data/`（gitignore，按工作目录/项目分档）

用法一句话：填对象卡 → 随时唤醒收集日志 → 整理成案例 → 出改法出考题 → 沙箱重考出建议书，人拍板才部署。

当前状态：P0（收集器）+ P1（整理器/卷宗）已完成——`./rsi collect` 归档种子会话与产物快照；`./rsi distill --skill module-design` 一条命令**全自动**发现立案（deepseek 判断，token 限额可配、缓存幂等），18 案五件套卷宗在 `.data/cases/`（d3/d4 零人工输入被自动发现并锚定 M1:53/M3:57）。severe 案通知落 `.data/notices/`。下一步 P2（出题出改法），见 PLAN.md §4 分期路线。
