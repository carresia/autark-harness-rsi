# P0 收集器实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `rsi collect --skill <name>` 一条命令按对象卡把会话日志原样归档 + 产物目录快照到 `.data/`，重复执行只补新增、无副作用（SPEC FR-C1~C6）。

**Architecture:** 纯本地 Python CLI：根目录可执行脚本 `rsi` + `collector/` 包（card / scope / archive / artifacts / cli 五个模块，各自单职责）。所有路径（projects_root / targets_dir / data_dir）显式参数化，CLI 只做装配，测试全用临时目录。归档是文件级三态：新增 / 追加补收 / 跳过，绝不改写已归档字节。

**Tech Stack:** Python 3.10（系统 python3，不用 3.11+ 语法）、stdlib + PyYAML；测试 pytest。

**Spec:** SPEC.md §3.1（FR-C1~C6 + P0 验收）、§5 CON-1/CON-2/CON-8；PLAN.md §2 第 1~2 步、附录 A（种子锚点）、附录 C（事件清单，P0 只用到注入行判定式）。

## 两处口径（2026-12-03 用户拍板）

1. **收集范围 = 工作目录级，不是会话级。** 卡内 `workdirs` 列出的目录（或全量发现命中的目录）下的**全部**会话 jsonl 都归档，不做"含该 skill 调用"的逐会话过滤。依据：实测三个种子会话里只有 `13d2408b` 有 skill 调用，审计会话 `d2ce7a04`、质询会话 `ed3b3db5` 均为 0 次调用，但 P0 验收要求三个种子全部入档、P1 验收要求审计会话入档（FR-D6 拼接）；FR-C2 原文的"出现信号 = skill 调用记录"定义的是**目录发现**条件，不是会话过滤条件。"含该 skill 调用"按此读为：目录入选（全量模式）需要调用信号；显式列出的目录天然入选。
2. **会话单元 = `<sid>.jsonl` + 同名 `<sid>/` 整目录**（含 `subagents/`、`tool-results/`）。实测两者都真实存在（`13d2408b/subagents/`、多个会话有 `tool-results/`），且 30 天清理是整目录删；子代理 jsonl 同样含 skill 注入（CON-3）。顶层 `memory/` 目录不是会话，不归档。

## Global Constraints

- 依赖只有 PyYAML（运行）+ pytest（测试）；不引入其他第三方库（requirements.txt 共两行）。
- Python 3.10 兼容：不用 3.11+ 语法；ISO 时间解析自己把 `Z` 换成 `+00:00`（3.10 的 `fromisoformat` 不认 `Z`）。
- `.data/` 永不入库（.gitignore 已含）；对 `~/.claude/projects/` 与客户仓**只读**；零网络调用；仓库内无部署代码（NFR-1/2/4）。
- 归档不可变（FR-C4）：已归档字节绝不改写；源增长只追加尾部；归档与源不一致且非前缀 → 报错退出，不静默覆盖。
- 摘要总结行格式按 FR-C5 原样：`新增 N 会话 / M 字节、跳过 K`；N = 本轮写入过字节的会话数（首次归档或追加），K = 内容无变化跳过的会话数。
- 对象卡 schema 按 CON-2；`since` 只收 T-1/T-7/T-30；CLI 覆盖项 `--since`/`--workdir`（可重复）替换卡内对应值。
- 每个任务收尾一个 commit，conventional commits。

## Review Focus

1. **会话文件持续增长**（收集时会话还在写，jsonl 追加写）→ 追加补收而非跳过或重抄。→ Task 4 `test_archive_file_new_skip_append`、`test_archive_workdir_appended_counts_session_once`
2. **归档被外部改动**（与源不等且不是源的前缀）→ 报错退出，绝不覆盖。→ Task 4 `test_archive_error_on_tampered_destination`
3. **日志正文提及 skill 名 ≠ 调用**（实测：审计会话正文提及 module-design 19 处、调用 0 次；质询会话提及 65 处、调用 0 次）→ 全量发现不凭正文提及误收目录。→ Task 3 `test_discovery_ignores_plain_mentions`
4. **卡内 workdir 无日志目录 / 路径带 `~` 或尾斜杠** → 空范围不算错误，正常收尾；路径统一 expanduser + abspath。→ Task 2 `test_list_sessions_missing_dir_returns_empty` / `test_encode_workdir_normalization`
5. **since 边界**：会话按"首个带 timestamp 的行 ≥ 本地零点往前 N 天"判；无任何 timestamp 的会话收进来（数据保全优先）；恰好等于 cutoff 收。→ Task 2 `test_since_boundary_*` / `test_session_without_timestamp_is_included`

---

### Task 1: 仓库基线 + 对象卡加载（FR-C1）

**Files:**
- Create: `requirements.txt`、`collector/__init__.py`（空）、`collector/card.py`
- Test: `tests/conftest.py`、`tests/test_card.py`

**Interfaces:**
- Produces: `collector.card.Card`（dataclass，字段：`skill: str`、`install: Path`、`workdirs: Optional[List[Path]]`、`since: Optional[str]`、`problems: List[dict]`、`replay_runs: int`、`artifacts: str`）；`load_card(path: Path) -> Card`；`CardError(Exception)`。路径字段做 expanduser，不 resolve（install 可能本身就是软链）。

- [ ] **Step 1: 提交仓库基线**

```bash
cd /Users/jarlene/project/pre-mechunit/autark-harness-rsi
printf 'pyyaml\npytest\n' > requirements.txt
python3 -m pip install -r requirements.txt
git add PLAN.md SPEC.md README.md .gitignore targets/ requirements.txt docs/
git commit -m "chore: 仓库基线（文档、对象卡、依赖清单、P0 实施计划）"
```

- [ ] **Step 2: 写失败测试**（`tests/conftest.py` + `tests/test_card.py`）

conftest 放公用构造器（后续任务都用）：

```python
# tests/conftest.py
import json, pytest
from pathlib import Path

DEFAULT_INVOKE = (
    "Base directory for this skill: {home}/.claude/skills/{skill}\n\n"
    "# {title}\n\n你是测试 skill。\n\nARGUMENTS: 测试参数"
)

def write_card(targets_dir: Path, name: str = "test-skill", **overrides) -> Path:
    fields = {"skill": name, "install": f"~/.claude/skills/{name}", **overrides}
    body = []
    for k, v in fields.items():
        if isinstance(v, list):
            body += [f"{k}:"] + [f"  - {item}" for item in v]
        else:
            body.append(f"{k}: {v}")
    p = targets_dir / f"{name}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(body) + "\n")
    return p

def make_session(projects_root: Path, workdir: Path, sid: str, *,
                 first_ts: str | None = "2026-11-28T10:55:00.735Z",
                 invoke_skill: str | None = None, cwd: str | None = None) -> Path:
    """在 projects_root 下按真实目录约定造一个会话 jsonl。
    首行是无时间戳的 meta 行（与真实日志一致），第二行起带 timestamp/cwd。"""
    encoded = str(workdir).replace("/", "-")
    d = projects_root / encoded
    d.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "meta", "mode": "primary", "sessionId": sid}]
    if first_ts:
        lines.append({"type": "user", "timestamp": first_ts,
                      "cwd": cwd or str(workdir),
                      "message": {"role": "user", "content": "普通消息"}})
    if invoke_skill:
        title = invoke_skill.replace("-", " ").title()
        lines.append({"type": "user", "isMeta": True, "timestamp": first_ts or "2026-11-28T10:56:00.000Z",
                      "cwd": cwd or str(workdir),
                      "message": {"role": "user", "content": [
                          {"type": "text", "text": DEFAULT_INVOKE.format(
                              home="/Users/tester", skill=invoke_skill, title=title)}]}})
    p = d / f"{sid}.jsonl"
    p.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines))
    return p
```

```python
# tests/test_card.py
import pytest
from pathlib import Path
from collector.card import load_card, CardError
from conftest import write_card

def test_load_full_card(tmp_path):
    p = write_card(tmp_path, workdirs=["~/project/a", "/tmp/b"], since="T-7",
                   replay_runs=5, artifacts=".custom")
    card = load_card(p)
    assert card.skill == "test-skill"
    assert card.install == Path("~/.claude/skills/test-skill").expanduser()
    assert card.workdirs == [Path("~/project/a").expanduser(), Path("/tmp/b")]
    assert card.since == "T-7" and card.replay_runs == 5 and card.artifacts == ".custom"

def test_defaults_on_minimal_card(tmp_path):
    card = load_card(write_card(tmp_path))
    assert card.workdirs is None and card.since is None
    assert card.replay_runs == 3 and card.artifacts == ".pev" and card.problems == []

@pytest.mark.parametrize("missing", ["skill", "install"])
def test_missing_required_field_raises(tmp_path, missing):
    full = {"skill": "test-skill", "install": "~/.claude/skills/test-skill"}
    full.pop(missing)
    p = tmp_path / "test-skill.yaml"
    p.write_text("".join(f"{k}: {v}\n" for k, v in full.items()))
    with pytest.raises(CardError, match=missing):
        load_card(p)

def test_bad_since_enum_raises(tmp_path):
    with pytest.raises(CardError, match="T-3"):
        load_card(write_card(tmp_path, since="T-3"))

def test_missing_card_file_raises(tmp_path):
    with pytest.raises(CardError, match="no-such"):
        load_card(tmp_path / "no-such.yaml")
```

（`pytest.raises(match=...)` 按 regex 匹配错误消息，实现时消息里带上字段名即可。）

- [ ] **Step 3: 跑测试确认失败**

Run: `python3 -m pytest tests/test_card.py -v`
Expected: FAIL（ModuleNotFoundError: collector.card）

- [ ] **Step 4: 实现 `collector/card.py`**

`@dataclass` 定义上述字段；`load_card` 用 `yaml.safe_load` 读文件（文件不存在/非合法 YAML → `CardError`，消息含路径）；必填 `skill`（非空字符串）、`install` 缺失 → `CardError` 消息含字段名；`since` 不在 {T-1, T-7, T-30} → `CardError`；缺省 `replay_runs=3`、`artifacts=".pev"`、`workdirs=None`、`since=None`、`problems=[]`；`install` 与 `workdirs` 逐项 `Path(...).expanduser()`。

- [ ] **Step 5: 跑测试确认通过**

Run: `python3 -m pytest tests/test_card.py -v`
Expected: 6 passed

- [ ] **Step 6: Commit**

```bash
git add collector/ tests/ requirements.txt
git commit -m "feat: 对象卡加载与校验（FR-C1）"
```

---

### Task 2: 范围解析——显式 workdirs + since（FR-C2 前半）

**Files:**
- Create: `collector/scope.py`
- Test: `tests/test_scope.py`

**Interfaces:**
- Consumes: 无（纯函数模块）。
- Produces:
  - `encode_workdir(workdir: Path) -> str` —— expanduser + abspath 后把 `/` 换成 `-`（保留前导 `-`，与 `~/.claude/projects/` 实际命名一致）
  - `list_sessions(projects_root: Path, workdir: Path) -> List[Path]` —— 编码目录下顶层 `*.jsonl`，按文件名排序；目录不存在 → `[]`（不进子目录，天然跳过 `memory/` 与 `<sid>/`）
  - `session_first_ts(path: Path) -> Optional[datetime]` —— 首个带 `timestamp` 字段的行，aware（`Z`→`+00:00` 再 `fromisoformat`）；整文件无 → `None`
  - `since_cutoff(since: str, now: Optional[datetime] = None) -> datetime` —— `now`（缺省取当前）转本地时区后取零点，往前 `{"T-1":1,"T-7":7,"T-30":30}[since]` 天，aware
  - `sessions_in_scope(projects_root: Path, workdir: Path, cutoff: Optional[datetime]) -> List[Path]` —— 列会话后按 `session_first_ts >= cutoff` 过滤；无时间戳的会话保留；`cutoff is None` 不过滤

- [ ] **Step 1: 写失败测试**

```python
# tests/test_scope.py
from datetime import datetime, timezone
from pathlib import Path
from collector.scope import (encode_workdir, list_sessions, session_first_ts,
                             since_cutoff, sessions_in_scope)
from conftest import make_session

WD = Path("/Users/tester/project/proj-a")

def test_encode_workdir_normalization():
    assert encode_workdir(WD) == "-Users-tester-project-proj-a"
    assert encode_workdir(Path("/Users/tester/project/proj-a/")) == "-Users-tester-project-proj-a"

def test_list_sessions_sorted_and_missing_dir(tmp_path):
    b = make_session(tmp_path, WD, "bbbb1111"); a = make_session(tmp_path, WD, "aaaa2222")
    assert list_sessions(tmp_path, WD) == [a, b]
    assert list_sessions(tmp_path, Path("/Users/tester/project/never")) == []

def test_session_first_ts_skips_meta_lines(tmp_path):
    p = make_session(tmp_path, WD, "sid00001", first_ts="2026-11-28T10:55:00.735Z")
    assert session_first_ts(p) == datetime(2026, 11, 28, 10, 55, tzinfo=timezone.utc)
    assert session_first_ts(make_session(tmp_path, WD, "sid00002", first_ts=None)) is None

def test_since_boundary_and_inclusion(tmp_path):
    cutoff = since_cutoff("T-7", now=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc))
    old = make_session(tmp_path, WD, "old00001", first_ts="2026-11-20T00:00:00.000Z")
    edge = make_session(tmp_path, WD, "edge0001", first_ts=cutoff.isoformat())
    new = make_session(tmp_path, WD, "new00001", first_ts="2026-11-27T00:00:00.000Z")
    no_ts = make_session(tmp_path, WD, "nots0001", first_ts=None)
    got = {p.name for p in sessions_in_scope(tmp_path, WD, cutoff)}
    assert old.name not in got and {edge.name, new.name, no_ts.name} <= got
    assert len(sessions_in_scope(tmp_path, WD, None)) == 4
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_scope.py -v`
Expected: FAIL（ModuleNotFoundError）

- [ ] **Step 3: 实现 `collector/scope.py`**

逐行读 jsonl（`json.loads` 失败的行跳过——真实日志可能尾行未写完）；其余按 Interfaces 签名直译，无额外机制。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_scope.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add collector/scope.py tests/test_scope.py
git commit -m "feat: 收集范围解析——workdir 编码、会话列举、since 过滤（FR-C2）"
```

---

### Task 3: 注入检测 + 全量发现（FR-C2 后半）

**Files:**
- Modify: `collector/scope.py`
- Test: `tests/test_scope.py`（追加）

**Interfaces:**
- Consumes: Task 2 的 `list_sessions`。
- Produces:
  - `skill_names_in_session(path: Path) -> Set[str]` —— 扫 `type=user ∧ isMeta` 且注入文本含 `"Base directory for this skill"` 的行，对每行取 `skill_name_from_injection`，汇总去重
  - `skill_name_from_injection(text: str) -> Optional[str]` —— 三级取名（取到即止）：① 多行 `^name:\s*(\S+)`（frontmatter，新格式）；② `<command-name>` 标签内去掉前置 `/` 与 `插件名:` 前缀（斜杠命令，如 `/superpowers:writing-plans` → `writing-plans`）；③ `Base directory for this skill: (\S+)` 的 basename（老格式，实测种子即此：路径 `~/.claude/skills/module-design` → `module-design`）
  - `read_session_cwd(path: Path) -> Optional[str]` —— 首个带 `cwd` 字段的行
  - `discover_workdirs(projects_root: Path, skill: str) -> List[Path]` —— 遍历 `projects_root` 一级子目录；任一会话的 `skill_names_in_session` 含 `skill` → 目录入选，workdir 路径取该目录任一会话的 `read_session_cwd`（读不到 cwd 的目录跳过并继续）；返回按路径排序去重

- [ ] **Step 1: 写失败测试**

```python
# tests/test_scope.py 追加
from collector.scope import skill_names_in_session, skill_name_from_injection, \
    read_session_cwd, discover_workdirs
from conftest import DEFAULT_INVOKE

def test_skill_name_three_sources():
    old = DEFAULT_INVOKE.format(home="/Users/tester", skill="module-design", title="Module Design")
    assert skill_name_from_injection(old) == "module-design"                # 老格式：路径 basename
    assert skill_name_from_injection("---\nname: api-design\n---\nBase directory for this skill: /x/y\n") == "api-design"
    assert skill_name_from_injection("<command-name>/superpowers:writing-plans</command-name>") == "writing-plans"

def test_session_skill_names_and_cwd(tmp_path):
    p = make_session(tmp_path, WD, "inv00001", invoke_skill="module-design")
    assert skill_names_in_session(p) == {"module-design"}
    assert read_session_cwd(p) == str(WD)

def test_discovery_ignores_plain_mentions(tmp_path):
    # 目录 A：真实注入（isMeta 行）→ 入选；目录 B：只在普通 assistant/user 正文里提及 → 不入选
    make_session(tmp_path, WD, "aaa00001", invoke_skill="module-design")
    wd_b = Path("/Users/tester/project/proj-b")
    p = make_session(tmp_path, wd_b, "bbb00001", first_ts="2026-11-28T10:00:00.000Z")
    with p.open("a") as f:
        f.write('{"type": "user", "timestamp": "2026-11-28T11:00:00.000Z", "cwd": "%s", '
                '"message": {"role": "user", "content": "我们去查 module-design 的日志吧"}}\n' % wd_b)
    assert discover_workdirs(tmp_path, "module-design") == [WD]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_scope.py -v`
Expected: 新增 3 条 FAIL

- [ ] **Step 3: 实现（scope.py 追加四个函数）**

注入行判定与取名规则按 Interfaces；正文提及因为不满足 `isMeta` + 标记行条件天然排除，不做任何"提及也算"的分支。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_scope.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add collector/scope.py tests/test_scope.py
git commit -m "feat: skill 注入检测与全量目录发现（FR-C2）"
```

---

### Task 4: 增量归档（FR-C3 + FR-C4）

**Files:**
- Create: `collector/archive.py`
- Test: `tests/test_archive.py`

**Interfaces:**
- Consumes: 无。
- Produces:
  - `archive_file(src: Path, dst: Path) -> Tuple[str, int]` —— 返回 `("new", n)` / `("appended", n)` / `("skipped", 0)`：dst 不存在 → 全量复制；内容相等 → skipped；dst 的字节是 src 的前缀 → 追加尾部 `n = len(src) - len(dst)`；否则 `ArchiveError`（消息含两个路径）
  - `ArchiveError(Exception)`
  - `@dataclass WorkdirStats`: `new_sessions: int`、`appended_sessions: int`、`skipped_sessions: int`、`bytes_written: int`
  - `archive_workdir(projects_root: Path, workdir: Path, archive_root: Path, sessions: List[Path]) -> WorkdirStats` —— 目标目录 `archive_root / workdir.name`；每个会话归档 `<sid>.jsonl`（`sid = path.stem`）加同名 `<sid>/` 整目录（`path.parent / sid` 下所有文件按相对路径逐个 `archive_file`，目录不存在就只有 jsonl）；会话状态以 `<sid>.jsonl` 的状态为准，`bytes_written` 累加该会话全部文件写入字节

- [ ] **Step 1: 写失败测试**

```python
# tests/test_archive.py
import pytest
from pathlib import Path
from collector.archive import archive_file, archive_workdir, ArchiveError
from conftest import make_session

WD = Path("/Users/tester/project/proj-a")

def test_archive_file_new_skip_append(tmp_path):
    src = tmp_path / "src.jsonl"; dst = tmp_path / "dst.jsonl"
    src.write_bytes(b"line1\n")
    assert archive_file(src, dst) == ("new", 6)
    assert dst.read_bytes() == b"line1\n"
    assert archive_file(src, dst) == ("skipped", 0)
    src.write_bytes(b"line1\nline2\n")            # 源增长（追加写）
    assert archive_file(src, dst) == ("appended", 7)
    assert dst.read_bytes() == b"line1\nline2\n"
    assert archive_file(src, dst) == ("skipped", 0)

def test_archive_error_on_tampered_destination(tmp_path):
    src = tmp_path / "src.jsonl"; dst = tmp_path / "dst.jsonl"
    src.write_bytes(b"line1\nline2\n"); dst.write_bytes(b"line1\nTAMPER\n")
    with pytest.raises(ArchiveError):
        archive_file(src, dst)

def test_archive_workdir_includes_session_dir_and_is_incremental(tmp_path):
    proj_root = tmp_path / "projects"; arch = tmp_path / "archive"
    p = make_session(proj_root, WD, "sid00001")
    sid_dir = p.parent / "sid00001" / "subagents"
    sid_dir.mkdir(parents=True); (sid_dir / "agent-1.jsonl").write_text("{}\n")
    stats = archive_workdir(proj_root, WD, arch, [p])
    assert (stats.new_sessions, stats.skipped_sessions) == (1, 0)
    assert (arch / "proj-a" / "sid00001.jsonl").read_bytes() == p.read_bytes()
    assert (arch / "proj-a" / "sid00001" / "subagents" / "agent-1.jsonl").exists()
    stats2 = archive_workdir(proj_root, WD, arch, [p])
    assert (stats2.new_sessions, stats2.skipped_sessions, stats2.bytes_written) == (0, 1, 0)

def test_archive_workdir_appended_counts_session_once(tmp_path):
    proj_root = tmp_path / "projects"; arch = tmp_path / "archive"
    p = make_session(proj_root, WD, "sid00001")
    archive_workdir(proj_root, WD, arch, [p])
    with p.open("a") as f:
        f.write('{"type": "user", "timestamp": "2026-11-29T00:00:00.000Z"}\n')
    stats = archive_workdir(proj_root, WD, arch, [p])
    assert (stats.new_sessions, stats.appended_sessions, stats.skipped_sessions) == (0, 1, 0)
    assert stats.bytes_written > 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_archive.py -v`
Expected: FAIL（ModuleNotFoundError）

- [ ] **Step 3: 实现 `collector/archive.py`**

`archive_file` 读两边字节后整块比较/追加（会话日志是 MB 级，整读可接受）；`archive_workdir` 用 `sorted(Path.rglob("*"))` 遍历会话目录、`is_file()` 过滤、`mkdir(parents=True, exist_ok=True)` 建目标。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_archive.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add collector/archive.py tests/test_archive.py
git commit -m "feat: 增量原样归档——新增/追加/跳过三态（FR-C3/C4）"
```

---

### Task 5: 产物目录快照（FR-C6）

**Files:**
- Create: `collector/artifacts.py`
- Test: `tests/test_artifacts.py`

**Interfaces:**
- Consumes: 无。
- Produces: `snapshot_artifacts(workdir: Path, artifacts_root: str, dest_root: Path) -> str` —— 源 = `workdir / artifacts_root`；不存在 → 返回 `"跳过: 不存在"`；存在 → 目标 `dest_root / workdir.name`，先 `rmtree` 再 `copytree`（快照是收集时刻状态，刷新式），返回 `"ok: N 文件"`。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_artifacts.py
from pathlib import Path
from collector.artifacts import snapshot_artifacts

WD = Path("/Users/tester/project/proj-a")

def test_skip_when_missing(tmp_path):
    assert snapshot_artifacts(tmp_path, ".pev", tmp_path / "dest") == "跳过: 不存在"
    assert not (tmp_path / "dest").exists()

def test_snapshot_tree_and_refresh_semantics(tmp_path):
    (tmp_path / "proj-a" / ".pev" / "round1").mkdir(parents=True)
    f = tmp_path / "proj-a" / ".pev" / "round1" / "state.json"; f.write_text("{}")
    assert "ok: 1 文件" in snapshot_artifacts(tmp_path, ".pev", tmp_path / "dest")
    assert (tmp_path / "dest" / "proj-a" / ".pev" / "round1" / "state.json").read_text() == "{}"
    f.unlink()                                    # 源删了文件，快照刷新后不再有
    snapshot_artifacts(tmp_path, ".pev", tmp_path / "dest")
    assert not (tmp_path / "dest" / "proj-a" / ".pev" / "round1" / "state.json").exists()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_artifacts.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 `collector/artifacts.py`**

按签名直译；文件数 = `copytree` 后 `rglob` 计数。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m pytest tests/test_artifacts.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add collector/artifacts.py tests/test_artifacts.py
git commit -m "feat: 产物目录快照，刷新式整树复制（FR-C6）"
```

---

### Task 6: CLI 串联（FR-C5，CON-8）

**Files:**
- Create: `collector/cli.py`、`rsi`（仓库根，`#!/usr/bin/env python3`，`chmod +x`；内容三行：shebang、把脚本目录插进 `sys.path`、`from collector.cli import main; sys.exit(main())`）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1~5 全部 Produces。
- Produces: `main(argv: Optional[List[str]] = None) -> int`。参数：子命令 `collect`；`--skill`（必需）；`--since {T-1,T-7,T-30}`、`--workdir`（可重复，替换卡内 workdirs）；`--projects-root` / `--targets-dir` / `--data-dir`（缺省 `~/.claude/projects`、`<repo>/targets`、`<repo>/.data`，`<repo> = collector/..`）。返回码：0 正常（含空范围）；1 卡或归档异常（`CardError`/`ArchiveError` → stderr 消息）。

流程：`load_card(targets_dir/<skill>.yaml)` → 应用覆盖（`--workdir` 有则替换 workdirs；`--since` 有则替换 since）→ workdirs 为空则 `discover_workdirs` → 每个 workdir：`list_sessions` + `since_cutoff` 过滤 → `archive_workdir` → `snapshot_artifacts` → 输出。输出格式：

```text
收集 mechunit-memory: 范围内 8 会话
收集 pev-skills: 范围内 8 会话
新增 16 会话 / 58312416 字节、跳过 0
产物快照 mechunit-memory ← .pev: ok: 41 文件
产物快照 pev-skills ← .pev: 跳过: 不存在
```

总结行是全流程最后一行会话汇总（FR-C5 原样格式），N = new + appended 会话数。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_cli.py
import subprocess
from pathlib import Path
from collector.cli import main
from conftest import write_card, make_session

REPO = Path(__file__).resolve().parent.parent
WD_A = Path("/Users/tester/project/proj-a"); WD_B = Path("/Users/tester/project/proj-b")

def run_collect(tmp_path, capsys, *extra):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "sid00001", invoke_skill="test-skill")
    make_session(projects, WD_B, "sid00002")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data), *extra])
    out = capsys.readouterr().out
    return rc, out, data

def test_collect_then_rerun_all_skipped(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc == 0
    assert "新增 2 会话 / " in out and "、跳过 0" in out
    assert (data / "artifacts" / "proj-a").exists() is False       # 无 .pev → 跳过且不建目录
    assert "跳过: 不存在" in out
    rc2, out2, _ = run_collect(tmp_path, capsys, "--workdir", str(WD_A), "--workdir", str(WD_B))
    assert rc2 == 0 and "新增 0 会话 / 0 字节、跳过 2" in out2

def test_workdir_override_limits_scope(tmp_path, capsys):
    rc, out, data = run_collect(tmp_path, capsys, "--workdir", str(WD_A))
    assert rc == 0 and (data / "archive" / "proj-b").exists() is False

def test_since_override_excludes_old_sessions(tmp_path, capsys):
    projects, targets, data = tmp_path / "p", tmp_path / "t", tmp_path / "d"
    write_card(targets)
    make_session(projects, WD_A, "old00001", first_ts="2020-01-01T00:00:00.000Z")
    rc = main(["collect", "--skill", "test-skill", "--projects-root", str(projects),
               "--targets-dir", str(targets), "--data-dir", str(data),
               "--workdir", str(WD_A), "--since", "T-1"])
    out = capsys.readouterr().out
    assert rc == 0 and "新增 0 会话 / 0 字节、跳过 0" in out

def test_card_error_returns_1(tmp_path, capsys):
    targets = tmp_path / "t"; targets.mkdir()
    (targets / "bad.yaml").write_text("skill: bad\n")             # 缺 install
    rc = main(["collect", "--skill", "bad", "--projects-root", str(tmp_path),
               "--targets-dir", str(targets), "--data-dir", str(tmp_path / "d")])
    assert rc == 1 and "install" in capsys.readouterr().err

def test_rsi_script_help_smoke():
    assert subprocess.run([str(REPO / "rsi"), "collect", "--help"],
                          capture_output=True).returncode == 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m pytest tests/test_cli.py -v`
Expected: FAIL（ModuleNotFoundError）

- [ ] **Step 3: 实现 `collector/cli.py` + `rsi` 脚本**

argparse 子命令装配，按 Interfaces 流程直译；无新机制。

- [ ] **Step 4: 跑全量测试确认通过**

Run: `python3 -m pytest -v`
Expected: 全部 passed（此前任务用例不回归）

- [ ] **Step 5: Commit**

```bash
git add collector/cli.py rsi tests/test_cli.py
git commit -m "feat: rsi collect 单命令串联与摘要输出（FR-C5，CON-8）"
```

---

### Task 7: 真实数据验收（P0 DoD，SPEC §3.1 验收清单）

**Files:**
- Modify: `README.md`（当前状态行）、`SPEC.md`（勾选 §3.1 四个验收框）

**Interfaces:**
- Consumes: Task 6 的 `rsi`。
- Produces: 无代码；验收通过即 P0 交付。

- [ ] **Step 1: 首跑收集**

Run: `./rsi collect --skill module-design`
Expected: 收集 mechunit-memory / pev-skills 各一行（范围内约 8 + 8 会话，期间有新会话则更多）；总结行 `新增 N 会话 / M 字节、跳过 0`；产物快照 mechunit-memory 为 `ok:`，pev-skills 为 `跳过: 不存在`。退出码 0。

- [ ] **Step 2: 种子逐字节一致（验收框 1）**

```bash
for pair in \
  "mechunit-memory 13d2408b-f972-4288-a7ac-1851c959e014" \
  "mechunit-memory d2ce7a04-26a6-4c34-b345-d3ed95469006" \
  "pev-skills ed3b3db5-afbd-4538-b17c-601dce6ba659"; do
  set -- $pair
  enc="-Users-jarlene-project-pre-mechunit-$1"
  test "$(md5 -q ~/.claude/projects/$enc/$2.jsonl)" = "$(md5 -q .data/archive/$1/$2.jsonl)" \
    && echo "OK $2" || echo "MISMATCH $2"
done
```

Expected: 三行全 OK。

- [ ] **Step 3: 范围与无副作用（验收框 2、3）**

```bash
ls .data/archive/                    # 预期恰好两个目录：mechunit-memory、pev-skills
find .data/archive -type f | sort | xargs md5 -q > /tmp/rsi-before.md5
./rsi collect --skill module-design  # 预期总结行：新增 0 会话 / 0 字节、跳过 N
find .data/archive -type f | sort | xargs md5 -q > /tmp/rsi-after.md5
diff /tmp/rsi-before.md5 /tmp/rsi-after.md5 && echo "归档无变化"
```

Expected: 目录集合正确；diff 无输出 + 「归档无变化」。

- [ ] **Step 4: 产物快照（验收框 4）**

Run: `du -sh .data/artifacts/mechunit-memory`
Expected: ≈1.8M（与 `~/project/pre-mechunit/mechunit-memory/.pev` 同量级）；`.data/artifacts/pev-skills` 不存在且首跑无报错。

- [ ] **Step 5: 勾选验收 + 更新 README + Commit**

SPEC.md §3.1 四个 P0 验收框打勾；README「当前状态」改为：P0（收集器）已完成，种子会话已归档，下一步 P1 卷宗。
```bash
git add README.md SPEC.md
git commit -m "docs: P0 验收通过——种子归档、范围正确、重复执行无副作用、产物快照"
```

---

## 后续（不在本计划内）

P1（整理器/卷宗）、P2（出题出改法）、P3（沙箱）各自在上一阶段落地后另写计划——P1 的判定式要对着真实归档调，P2/P3 按 SPEC §6 与 CON-8「随落地再定」推进。
