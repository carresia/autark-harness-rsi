import json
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
