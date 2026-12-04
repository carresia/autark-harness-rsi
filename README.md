# skill-rsi

个人的 skill 进化平台：把日常使用中的用户纠偏变成考题，用"沙箱重考 + 三档建议书"数据驱动地进化 Claude Code skills。

独立仓库，不依附任何被进化的 skill 项目（铁律一）——pev-skills 是第一个客户。

- **计划书（唯一实施依据，大白话版）**：[PLAN.md](PLAN.md)
- 首个进化对象卡：[targets/module-design.yaml](targets/module-design.yaml)
- 运行数据在 `.data/`（gitignore，按工作目录/项目分档）

用法一句话：填对象卡 → 随时唤醒收集日志 → 整理成案例 → 出改法出考题 → 沙箱重考出建议书，人拍板才部署。

当前状态：P0（收集器）已完成。P1 输出根因调查报告（问题总目录 `.data/cases/index.md`，每案一份 `report.md` 和 `case.json`），**尚未完成**：2026-12-04 用真实归档验收，六项里通过三项，d3/d4 各自独立报告、d4 裁决反转、删除证据降级三项未通过或未验证，逐项结果见 SPEC 的「P1 验收」。`./rsi collect` 归档会话与产物快照；`./rsi distill --skill module-design` 一条命令全自动发现并调查（deepseek 判断，token 限额可配，缓存幂等）。现有 13 案全部是部分定位，没有案卷可以进入 P2。
