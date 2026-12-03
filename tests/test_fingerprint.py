import subprocess
from pathlib import Path
from collector.fingerprint import resolve_fingerprint

def test_tier1_release_marker(tmp_path):
    fp = resolve_fingerprint(tmp_path, ["xx <!-- pev-skill-release: r-2026.12.02 --> yy"], None)
    assert fp == {"tier": 1, "value": "r-2026.12.02", "note": "部署快照标记"}

def _git_repo(tmp_path):
    repo = tmp_path / "skill-repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "SKILL.md").write_text("v1\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True)
    return repo

def test_tier2_git_commit(tmp_path):
    repo = _git_repo(tmp_path)
    link = tmp_path / "link"; link.symlink_to(repo)
    # before_ts 须晚于提交日期（--before 语义=会话时刻之前最后一个提交）
    fp = resolve_fingerprint(link, ["无标记"], "2030-01-01T00:00:00+00:00")
    assert fp["tier"] == 2 and len(fp["value"]) == 40

def test_tier2_no_commit_before_session_falls_to_tier3(tmp_path):
    repo = _git_repo(tmp_path)                                   # 提交在今天
    fp = resolve_fingerprint(repo, ["无标记"], "2020-01-01T00:00:00+00:00")
    assert fp["tier"] == 3                                       # 会话早于仓库→诚实回退

def test_fallback_to_tier3_without_git(tmp_path):
    d = tmp_path / "plain"; d.mkdir(); (d / "SKILL.md").write_text("v1\n")
    fp = resolve_fingerprint(d, ["无标记"], None)
    assert fp["tier"] == 3 and len(fp["value"]) == 32
    assert "事发" in fp["note"]
