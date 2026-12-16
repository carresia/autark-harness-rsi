# RSI · 从用户纠偏追查技能问题

**有效 · 项目入口**　[当前进度和优先级](STATUS.md)　|　[按场景验收](docs/验收.md)　|　[有效文档与历史索引](docs/目录.md)

RSI 的目标是从指定工作目录的会话和产物中还原问题，追查当时使用的技能及规则，再用独立案例比较改进前后的效果。是否部署被改进的技能由用户决定。

**第一次使用先看[进度](STATUS.md)。** 收集、调查、改进建议和对比评测分别验收。计划中的能力不等于已经交付。早期硬删除案的真实调查停在修订阶段，[验收记录](docs/superpowers/plans/2026-12-14-p1-production-report.md#L96)没有正式报告。

## 我想做什么

- **提意见**　直接编辑本机仓库中的 `.data/owner/反馈.txt`。一段写一件事即可。这里的原文不会提交到仓库。处理结论和复验入口记在[进度页](STATUS.md)。
- **试用采集**　准备好 Python 依赖后，按[采集验收](docs/验收.md#采集与调查)运行。工作目录和技能名即可启动采集。可选的[技能对象卡](targets/module-design.yaml)提供默认目录等线索。
- **核对报告**　成功交付后，从运行目录的 `latest.md` 查看本批结果，从 `cases/index.md` 打开历史报告，对照用户原话、实际执行与取代关系。未生成报告时查看本批清单的停止原因。
- **共同事实调查**　[当前实施方向](docs/superpowers/plans/2026-12-16-p1-common-facts-delivery.md) · [离线验收和预算](docs/acceptance/p1-common-replay-2026-12-16.md)。真实运行须另行授权。
- **查看下一版**　读[需求规格](docs/superpowers/specs/2026-12-15-p1-independent-review-spec.md)和[实施计划](docs/superpowers/plans/2026-12-15-p1-independent-review.md)。文档状态以[索引](docs/目录.md)为准。

运行材料保存在本机 `.data/`。不要提交会话、配置密钥或原始模型回包。真实调查可能向配置的模型服务发送选定材料并消耗额度。批次范围和额度见[调用约定](docs/acceptance/p1-step2-delivery-blockers-2026-12-12.md#L392)。
