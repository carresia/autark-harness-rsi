"""对象卡（targets/<skill>.yaml）加载与校验 —— FR-C1。"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import yaml

VALID_SINCE = {"T-1", "T-7", "T-30"}


class CardError(Exception):
    pass


@dataclass
class Card:
    skill: str
    install: Path
    workdirs: Optional[List[Path]] = None
    since: Optional[str] = None
    problems: List[dict] = field(default_factory=list)
    replay_runs: int = 3
    artifacts: str = ".pev"


def _expand(item: str) -> Path:
    return Path(item).expanduser()


def load_card(path: Path) -> Card:
    path = Path(path)
    if not path.is_file():
        raise CardError(f"对象卡不存在: {path}")
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise CardError(f"对象卡不是合法 YAML: {path}: {e}")
    if not isinstance(data, dict):
        raise CardError(f"对象卡内容不是键值表: {path}")

    for required in ("skill", "install"):
        if not data.get(required):
            raise CardError(f"对象卡缺必填字段 {required}: {path}")
    since = data.get("since")
    if since is not None and since not in VALID_SINCE:
        raise CardError(f"since 只能取 {'/'.join(sorted(VALID_SINCE))}，收到: {since}")

    workdirs = data.get("workdirs")
    return Card(
        skill=str(data["skill"]),
        install=_expand(str(data["install"])),
        workdirs=[_expand(str(w)) for w in workdirs] if workdirs else None,
        since=since,
        problems=data.get("problems") or [],
        replay_runs=int(data.get("replay_runs", 3)),
        artifacts=str(data.get("artifacts", ".pev")),
    )
