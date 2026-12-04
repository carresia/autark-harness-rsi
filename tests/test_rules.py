"""事发版本 skill 规则读取（FR-D2 / CON-5）：注入全文 → 部署快照 → git 历史提交。"""
import subprocess
from pathlib import Path

import collector.rules as rules
from collector.rules import declared_artifact_root, load_historical_rules

FIELDS = {"path", "text", "source", "locator", "historical"}


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True)


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()


def _repo_with_two_versions(tmp_path):
    """一个 skill 仓库：历史提交里是“旧规则”，工作树之后改成“新规则”（未提交）。"""
    repo = tmp_path / "pev-skills"
    skill = repo / "module-design"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Module Design\n\n旧规则\n", encoding="utf-8")
    (skill / "references" / "fields.md").write_text("旧字段表\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "old")
    old = _head(repo)
    (skill / "SKILL.md").write_text("# Module Design\n\n新规则\n", encoding="utf-8")
    return repo, old


def test_git_rules_come_from_event_commit_not_worktree(tmp_path):
    # 根因要引用事发那一版的规则；工作树后来改过，拿现在的内容就是拿新规则冒充旧规则
    repo, old_commit = _repo_with_two_versions(tmp_path)
    docs = load_historical_rules(repo, [], {"tier": 2, "value": old_commit})
    assert "旧规则" in docs[0]["text"]
    assert "新规则" not in "".join(d["text"] for d in docs)
    assert docs[0]["historical"] is True
    assert docs[0]["path"].endswith("module-design/SKILL.md")
    assert old_commit in docs[0]["locator"]
    assert all(set(d) == FIELDS for d in docs)
    assert [d["path"] for d in docs] == [
        "module-design/SKILL.md", "module-design/references/fields.md"]


def test_git_rules_pick_skill_by_install_dir_name(tmp_path):
    # 仓库里有多个 skill 时按安装目录名取事发那个（安装地址是软链），不读别的 skill 的规则
    repo, _ = _repo_with_two_versions(tmp_path)
    other = repo / "api-design"
    other.mkdir()
    (other / "SKILL.md").write_text("# API\n\n别的 skill 的规则\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "two skills")
    link = tmp_path / "skills" / "module-design"
    link.parent.mkdir()
    link.symlink_to(repo / "module-design")
    docs = load_historical_rules(link, [], {"tier": 2, "value": _head(repo)})
    assert {d["path"] for d in docs} == {
        "module-design/SKILL.md", "module-design/references/fields.md"}


def test_git_rules_ambiguous_skill_returns_empty(tmp_path):
    # 认不出是哪个 skill 时宁可不给：给错 skill 的规则比没有更糟
    repo, _ = _repo_with_two_versions(tmp_path)
    other = repo / "api-design"
    other.mkdir()
    (other / "SKILL.md").write_text("# API\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "two skills")
    assert load_historical_rules(repo, [], {"tier": 2, "value": _head(repo)}) == []


def test_release_rules_read_from_matching_snapshot(tmp_path):
    # 部署快照标记指向某一版发布目录：读那一版，不是安装软链当前指向的版本
    repo = tmp_path / "pev-skills"
    for rid, body in (("r-old", "旧版规则"), ("r-new", "新版规则")):
        d = repo / "releases" / rid / "module-design"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"# Module Design\n\n{body}\n", encoding="utf-8")
    link = tmp_path / "skills" / "module-design"
    link.parent.mkdir()
    link.symlink_to(repo / "releases" / "r-new" / "module-design")
    docs = load_historical_rules(link, [], {"tier": 1, "value": "r-old"})
    assert ["旧版规则" in d["text"] for d in docs] == [True]
    assert docs[0]["historical"] is True
    assert "releases/r-old/module-design/SKILL.md" in docs[0]["locator"]


def test_missing_release_snapshot_returns_empty(tmp_path):
    repo = tmp_path / "pev-skills"
    d = repo / "releases" / "r-only" / "module-design"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("仅有的版本\n", encoding="utf-8")
    # 标记对应的发布目录已不存在：不能退回读别的版本
    assert load_historical_rules(d, [], {"tier": 1, "value": "r-gone"}) == []


def test_injection_kept_verbatim_with_session_line(tmp_path):
    # 注入全文是事发当时模型实际读到的规则，最直接；原样保留并记下会话与归档行号，
    # 有注入时不再去读安装目录（那里现在是别的版本）
    text = ("Base directory for this skill: /Users/t/.claude/skills/module-design\n\n"
            "# Module Design\n\n当时规则\n\n\nARGUMENTS: 进行模块设计")
    inv = {"kind": "skill.invoke", "session_id": "sid-1234",
           "payload": {"skill": "module-design", "line_no": 42, "text": text}}
    install = tmp_path / "module-design"
    install.mkdir()
    (install / "SKILL.md").write_text("现在的规则\n", encoding="utf-8")
    docs = load_historical_rules(install, [inv], {"tier": 3, "value": "md5x"})
    assert docs == [{"path": "/Users/t/.claude/skills/module-design/SKILL.md", "text": text,
                     "source": "会话注入", "locator": "sid-1234#L42", "historical": True}]


def test_tier3_without_injection_reads_nothing(tmp_path):
    # 只有当前文件指纹就说明拿不到事发版本：读安装目录会把现在的规则冒充成当时的
    install = tmp_path / "module-design"
    install.mkdir()
    (install / "SKILL.md").write_text("现在的规则\n", encoding="utf-8")
    assert load_historical_rules(install, [], {"tier": 3, "value": "md5x"}) == []


def test_git_failures_return_empty(tmp_path, monkeypatch):
    repo, old_commit = _repo_with_two_versions(tmp_path)
    # 提交不存在、安装地址根本不是 git 仓库
    assert load_historical_rules(repo, [], {"tier": 2, "value": "0" * 40}) == []
    assert load_historical_rules(tmp_path, [], {"tier": 2, "value": "abc"}) == []
    # 子进程超时：不能挂住，也不能拿半截结果
    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
    monkeypatch.setattr(rules.subprocess, "run", hang)
    assert load_historical_rules(repo, [], {"tier": 2, "value": old_commit}) == []


def test_artifact_root_card_override_wins():
    # 对象卡 artifacts 是用户明确声明的产物位置，优先于说明书里的写法
    rules_ = [{"text": "`.pev/` 是 PEV 家族 skill 共享的根目录,按需求目标分轮次。"}]
    assert declared_artifact_root("artifacts-out", rules_) == "artifacts-out"


def test_artifact_root_only_from_explicit_declaration():
    # 只认“`X/` 是…根目录”这种明确写法；正文里举例提到一条路径不算声明产物位置
    declared = [{"text": "`.pev/` 是 PEV 家族 skill 共享的根目录,按需求目标分轮次。"}]
    assert declared_artifact_root(None, declared) == ".pev/"
    assert declared_artifact_root("", declared) == ".pev/"
    mention_only = [{"text": "上游通常 .pev/<轮次>/arch/output/;校验 python3 scripts/validate.py"}]
    assert declared_artifact_root(None, mention_only) is None
    assert declared_artifact_root(None, []) is None
    # 声明成越出工作目录的路径不采信（产物只能在快照内取）
    assert declared_artifact_root(None, [{"text": "`../x/` 是共享的根目录"}]) is None
