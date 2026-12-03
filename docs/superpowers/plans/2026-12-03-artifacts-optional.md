# artifacts 字段可选化（删缺省 .pev）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 对象卡 `artifacts:` 不再有 `.pev` 缺省值——声明了才快照磁盘产物目录，不声明 = 不快照（对话型 skill 的产出已由日志归档覆盖）。

**Architecture:** 纯收集器行为修正，不动快照函数本身。`card.py` 删默认值并加非空校验；`cli.py` 在卡未声明时输出一行跳过说明；`module-design.yaml` 显式补声明；SPEC/PLAN 措辞同步纠正。

**Tech Stack:** Python 3.10 标准库 + PyYAML，pytest。

**Spec:** 本文件自带已批准设计（2026-12-03 对话拍板）：① 删 `.pev` 默认；② 未声明时输出"跳过：卡未声明产物目录（对话型产出已由日志归档覆盖）"；③ module-design 卡显式加 `artifacts: .pev`；④ 有磁盘产出不填 = 漏收，责任在写卡人；⑤ 不做"读 SKILL.md 自动发现"。

## Global Constraints

- 用户可见文案与注释一律中文，风格与现有代码一致（如 `产物快照 <name> ← <dir>: ok: N 文件`）
- 只用标准库 + PyYAML；Python 3.10
- SPEC.md/PLAN.md 原地改写，不追加对照段；FR 行保持"系统能力"口径，不写一次性执行实例
- 测试沿用 `tests/conftest.py` 的 `write_card` / `make_session` 夹具

## Review Focus

1. `artifacts: ""`（YAML 显式空串）→ 若不校验，`Path(workdir) / ""` == workdir，会把**整个工作目录整树复制**进快照——灾难性误抄，必须校验拦截（Task 1 测试）
2. 卡不声明 `artifacts` 但工作目录真有磁盘产物 → 静默漏收；跳过必须**输出一行人能看见的说明**，漏收才可发现（Task 2 断言输出文案）
3. 遗留卡（module-design.yaml 从未写过 artifacts，靠旧默认生效）→ 改后快照消失；卡里显式补声明并重跑验证仍是 60 文件（Task 3）
4. `artifacts:` 给成 list/bool → 旧代码 `str()` 强转成 `"[‘a’, ‘b’]"` 垃圾路径静默快照失败/误抄 → 类型校验拦截（Task 1 测试）
5. 既有测试断言默认值 `== ".pev"` → 改动后必红 → 同步改断言为 `is None`（Task 1）

---

### Task 1: card.py——artifacts 可选化 + 非空校验

**Files:**
- Modify: `collector/card.py:23`（dataclass 字段）、`collector/card.py:61-69`（load_card 组装）
- Test: `tests/test_card.py`

**Interfaces:**
- Produces: `Card.artifacts: Optional[str]`（缺省 `None`；声明时为非空字符串）。Task 2 据此判 `card.artifacts is None`。

- [ ] **Step 1: 改默认值断言 + 写失败测试**

`tests/test_card.py` 两处：

改 `test_defaults_on_minimal_card` 最后一个断言：
```python
assert card.replay_runs == 3 and card.artifacts is None and card.problems == []
```

文件末尾加两个测试（`_raw_card` 已存在于该文件）：
```python
def test_empty_artifacts_raises(tmp_path):
    # 空串会让快照目标变成整个工作目录（Path(wd) / "" == wd），必须拦下
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, 'artifacts: ""\n'))


def test_non_string_artifacts_raises(tmp_path):
    # list/bool 会被 str() 强转成垃圾路径，静默误抄
    with pytest.raises(CardError, match="artifacts"):
        load_card(_raw_card(tmp_path, "artifacts: [a, b]\n"))
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_card.py -v`
Expected: `test_empty_artifacts_raises` / `test_non_string_artifacts_raises` FAIL（不抛错），`test_defaults_on_minimal_card` FAIL（artifacts 是 ".pev" 不是 None）

- [ ] **Step 3: 实现**

`collector/card.py`：
- dataclass 字段 `artifacts: str = ".pev"` → `artifacts: Optional[str] = None`
- `load_card` 在 replay_runs 校验后加：
```python
    artifacts = data.get("artifacts")
    if artifacts is not None and (not isinstance(artifacts, str) or not artifacts.strip()):
        raise CardError(f"artifacts 必须是非空路径字符串: {path}")
```
- 组装处 `artifacts=str(data.get("artifacts", ".pev"))` → `artifacts=artifacts`

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_card.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add collector/card.py tests/test_card.py
git commit -m "feat: artifacts 改为可选，删 .pev 缺省并加非空校验"
```

---

### Task 2: cli.py——未声明时跳过快照并说明

**Files:**
- Modify: `collector/cli.py:59-60`（_collect 主循环快照段）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1 的 `Card.artifacts: Optional[str]`
- Produces: 卡未声明时输出行 `产物快照 <name>: 跳过: 卡未声明产物目录（对话型产出已由日志归档覆盖）`；已声明路径行为不变

- [ ] **Step 1: 改既有断言 + 写失败测试**

`tests/test_cli.py`：

`test_collect_then_rerun_all_skipped` 中 `assert "跳过: 不存在" in out` → 改为：
```python
    assert "卡未声明产物目录" in out
```

文件末尾（`test_rsi_script_help_smoke` 前）加：
```python
def test_declared_artifacts_missing_dir_skips(tmp_path, capsys):
    # 声明了 artifacts 但目录不存在：仍走 snapshot_artifacts 的"跳过: 不存在"
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets, artifacts=".pev")
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A)])
    out = capsys.readouterr().out
    assert rc == 0 and "跳过: 不存在" in out and ".pev" in out
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_cli.py -v`
Expected: `test_collect_then_rerun_all_skipped` FAIL（输出里没有"卡未声明产物目录"），新测试 PASS（声明路径行为未变）

- [ ] **Step 3: 实现**

`collector/cli.py` `_collect` 循环内，快照段改为：
```python
        if card.artifacts is None:
            artifact_lines.append(
                f"产物快照 {workdir.name}: 跳过: 卡未声明产物目录（对话型产出已由日志归档覆盖）")
        else:
            status = snapshot_artifacts(workdir, card.artifacts, data_dir / "artifacts")
            artifact_lines.append(f"产物快照 {workdir.name} ← {card.artifacts}: {status}")
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_cli.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add collector/cli.py tests/test_cli.py
git commit -m "feat: 卡未声明 artifacts 时跳过目录快照并输出说明"
```

---

### Task 3: 对象卡 + SPEC/PLAN 纠正 + 全量验证

**Files:**
- Modify: `targets/module-design.yaml`（since 注释块后加一行）
- Modify: `SPEC.md:77`（FR-C6）、`SPEC.md:194`（字段表 artifacts 行）、`SPEC.md:83` 后（验收清单加一行）
- Modify: `PLAN.md:78`、`PLAN.md:95-98`（产物从哪收块）

**Interfaces:**
- Consumes: Task 1/2 的行为（声明才快照）

- [ ] **Step 1: module-design.yaml 显式声明**

`since:` 注释块之后、`problems:` 之前加：
```yaml
artifacts: .pev           # 磁盘型产物根目录；不声明 = 不做目录快照（对话型 skill 不用填，产出已在日志归档里）
```

- [ ] **Step 2: SPEC.md 三处原地改写**

FR-C6 整行改为：
```markdown
| FR-C6 | **产物目录快照**：对范围内每个工作目录，对象卡 `artifacts:` **声明了**才把该产物根目录整树复制到 `.data/artifacts/<workdir>/`；**不声明 = 不快照**（对话型 skill 的产出在会话日志里，已由 FR-C3 归档覆盖）。声明了但目录不存在则跳过。不做日志-产物关联解析——那是 FR-D4 的活。快照是收集时刻状态而非事故时刻，不为恢复旧版预建机制 | §2-2、2026-12-03 拍板；同日纠正：删缺省 `.pev` |
```

字段表 `artifacts` 行改为：
```markdown
| `artifacts` | path | ✗ | 不声明=不快照 | 磁盘型产物根目录：声明了 P0 才整树快照（FR-C6）、P1 才能从 `.data/artifacts/` 提取（FR-D4）。对话型产出不用填（日志归档已覆盖）；有磁盘产出就必须填，漏填=漏收 |
```

验收清单该行后加一行：
```markdown
- [x] 卡未声明 `artifacts`：不做目录快照，输出一行跳过说明；`artifacts:` 空串/非字符串被校验拦截（防整树误抄工作目录）
```

- [ ] **Step 3: PLAN.md 两处原地改写**

第 78 行改为：
```markdown
- 范围内工作目录的**产物目录也整树快照一份**（对象卡 `artifacts:` **声明才抄，不声明 = 不快照**——对话型 skill 的产出在会话日志里、已被归档覆盖；存 `.data/artifacts/<workdir>/`）：产物不随日志归档，却有同样的被后续轮次改动/清理风险，收集时顺手一并抄；快照是收集时刻状态而非事故时刻，不为恢复旧版预建机制（2026-12-03 拍板；同日纠正：删"缺省 `.pev`"）
```

"产物从哪收"块（95-98 行）改为：
```markdown
**产物从哪收——不写死任何路径**：会话日志是通用主源（写文件的全文、你的每次问答、skill 注入的版本全在里面）；但"skill 产物"的位置**每个 skill 不一样**，不假设人人都有 `.pev/`：

- P0 收集：对象卡**声明了** `artifacts:` 才整树快照；**不声明 = 不快照**——对话型 skill（如 grill-me）的产出就在日志里、已被归档覆盖。有磁盘产出就得声明，漏声明 = 漏收
- P1 提取：默认**读 skill 自己的说明书**——pev-skills 的 SKILL.md 写明了每轮产物放在 `.pev/<轮次>/<阶段>/`，照它说的去找；对象卡 `artifacts:` 可覆盖（说明书没写或写得不对时）
```

- [ ] **Step 4: 全量测试 + 真卡冒烟**

Run: `python3 -m pytest tests/ -v && ./rsi collect --skill module-design`
Expected: 测试全 PASS；真卡输出仍含 `产物快照 mechunit-memory ← .pev: ok: 60 文件`（显式声明生效，行为不回退）

- [ ] **Step 5: Commit**

```bash
git add targets/module-design.yaml SPEC.md PLAN.md
git commit -m "docs: 纠正产物采集口径——artifacts 声明才快照，删缺省 .pev"
```
