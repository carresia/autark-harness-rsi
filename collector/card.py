"""对象卡（targets/<skill>.yaml）加载与校验 —— FR-C1。"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import sys

VALID_SINCE = {"T-1", "T-7", "T-30"}


class CardError(Exception):
    pass


@dataclass
class Card:
    skill: str
    workdirs: Optional[List[Path]] = None
    since: Optional[str] = None
    problems: List[dict] = field(default_factory=list)
    replay_runs: int = 3
    artifacts: Optional[str] = None
    collection_id: Optional[str] = None


def skill_names(value: str) -> list[str]:
    return [name.strip() for name in value.split(";") if name.strip()]


def _expand(item: str) -> Path:
    return Path(item).expanduser()


def target_card(targets: Path, name: str) -> Card:
    if not name.strip() or Path(name).name != name or name in {".", ".."}:
        raise CardError("技能名须为单个名称")
    path = targets / f"{name}.yaml"
    return load_card(path) if path.exists() else Card(skill=name)


def load_card(path: Path) -> Card:
    try:
        import yaml
    except ImportError as exc:
        raise CardError(f"缺少 PyYAML，请执行 {sys.executable} -m pip install -r requirements.txt") from exc
    path = Path(path)
    if not path.is_file():
        raise CardError(f"对象卡不存在: {path}")
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise CardError(f"对象卡不是合法 YAML: {path}: {e}")
    if not isinstance(data, dict):
        raise CardError(f"对象卡内容不是键值表: {path}")

    if not isinstance(data.get("skill"), str) or not skill_names(data["skill"]):
        raise CardError(f"对象卡缺必填字段 skill: {path}")
    since = data.get("since")
    if since is not None and since not in VALID_SINCE:
        raise CardError(f"since 只能取 {'/'.join(sorted(VALID_SINCE))}，收到: {since}")

    workdirs = data.get("workdirs")
    if workdirs is not None and (
            not isinstance(workdirs, list)
            or not all(isinstance(w, str) for w in workdirs)):
        raise CardError(f"workdirs 必须是路径列表（每项一个 '-'）: {path}")
    problems = data.get("problems")
    if problems is not None and not isinstance(problems, list):
        raise CardError(f"problems 必须是列表: {path}")
    try:
        replay_runs = int(data.get("replay_runs", 3))
    except (TypeError, ValueError):
        raise CardError(f"replay_runs 必须是整数: {path}")
    artifacts = data.get("artifacts")
    if artifacts is not None and (not isinstance(artifacts, str) or not artifacts.strip()):
        raise CardError(f"artifacts 必须是非空路径字符串: {path}")
    if artifacts is not None:
        pa = Path(artifacts)
        # "." 拼回工作目录本身、".." 越出一级、绝对路径整体替换（dest==src 会 rmtree 掉源），全拒
        if pa.is_absolute() or ".." in pa.parts or str(pa) in (".", ".."):
            raise CardError(f"artifacts 必须是工作目录内的相对子目录: {path}")

    return Card(
        skill=str(data["skill"]),
        workdirs=[_expand(w) for w in workdirs] if workdirs else None,
        since=since,
        problems=problems or [],
        replay_runs=replay_runs,
        artifacts=artifacts,
    )
