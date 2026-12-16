"""授权来自工作目录。归档注入只提供定位和当时的原文。"""
from collector.card import Card
from collector.cli import _group_rules, _session_rules


def _invoke(skill, path, line):
    return dict(kind="skill.invoke", session_id="a", payload=dict(
        skill=skill, line_no=line, text=f"Base directory for this skill: {path}\n当时的 {skill}"))


def test_injection_does_not_authorize_reading_install_or_external_links(tmp_path):
    wd, other = tmp_path / "allowed", tmp_path / "other"
    wd.mkdir()
    other.mkdir()
    (other / "SKILL.md").write_text("范围外原文")
    (wd / "SKILL.md").write_text("当前规则")
    (wd / "leak.md").symlink_to(other / "SKILL.md")
    (wd / "oracle.md").write_text("评分原文")
    (wd / "secret.json").write_text('{"password":"test-only-mark"}')
    card = Card(skill="target", workdirs=[wd])
    _, docs = _session_rules(card, [_invoke("target", other, 1)])
    assert [r["source"] for r in docs] == ["会话注入"]
    _, docs = _session_rules(card, [_invoke("target", wd, 1)])
    assert [r["text"] for r in docs if not r["historical"]] == ["当前规则"]


def test_peer_and_target_have_independent_versions_and_injections(tmp_path, monkeypatch):
    for name in ("peer", "target"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(name)
    monkeypatch.setattr("collector.cli.resolve_fingerprint",
                        lambda root, texts, ts: dict(tier=3, value=root.name))
    card = Card(skill="target", workdirs=[tmp_path])
    invocations = [_invoke(name, tmp_path / name, i) for i, name in enumerate(("target", "peer"), 1)]
    fp, docs = _session_rules(card, invocations)
    assert fp["value"] == "target"
    assert {(r["skill"], r["locator"]) for r in docs if r["historical"]} == {
        ("target", "a#L1"), ("peer", "a#L2")}
    fp_other, _ = _session_rules(card, invocations[1:])
    assert fp_other["tier"] is None
    merged, version = _group_rules({"session_ids": ["late", "a"]},
                                   {"late": [dict(historical=False)], "a": docs},
                                   {"late": fp_other, "a": fp})
    assert version["tier"] is None and sum(r["historical"] for r in merged) == 2
