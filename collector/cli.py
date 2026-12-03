"""rsi collect 单命令串联：对象卡 → 范围 → 归档 → 产物快照 → 摘要 —— FR-C5，CON-8。"""
import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

from collector.archive import ArchiveError, WorkdirStats, archive_workdir
from collector.artifacts import SnapshotError, snapshot_artifacts
from collector.card import CardError, load_card
from collector.scope import discover_workdirs, since_cutoff, sessions_in_scope

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rsi", description="个人 skill 进化平台（P0 收集器）")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="按对象卡收集会话日志与产物目录")
    c.add_argument("--skill", required=True, help="对象卡名（targets/<skill>.yaml）")
    c.add_argument("--since", choices=["T-1", "T-7", "T-30"], help="临时覆盖卡内 since")
    c.add_argument("--workdir", action="append", help="临时覆盖卡内 workdirs（可重复）")
    c.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"))
    c.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    c.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    return p


def _collect(args) -> int:
    card = load_card(Path(args.targets_dir) / f"{args.skill}.yaml")
    workdirs = [Path(w).expanduser() for w in args.workdir] if args.workdir else card.workdirs
    since = args.since or card.since
    projects_root = Path(args.projects_root)
    data_dir = Path(args.data_dir)

    if not workdirs:
        workdirs = discover_workdirs(projects_root, card.skill)

    # 档位按目录名分档（SPEC CON-1/FR-D5 的示例即 basename）；
    # 同名不同路径会静默合并会话、产物快照互相覆盖毁证据，必须事前拦下
    dups = [name for name, n in Counter(w.name for w in workdirs).items() if n > 1]
    if dups:
        print(f"rsi: 错误: 档位目录名冲突: {', '.join(sorted(dups))}"
              f"——不同工作目录同名，归档/产物会互相覆盖，请检查 workdirs", file=sys.stderr)
        return 1

    cutoff = since_cutoff(since) if since else None

    total = WorkdirStats()
    artifact_lines = []
    for workdir in workdirs:
        sessions = sessions_in_scope(projects_root, workdir, cutoff)
        print(f"收集 {workdir.name}: 范围内 {len(sessions)} 会话")
        stats = archive_workdir(projects_root, workdir, data_dir / "archive", sessions)
        total.new_sessions += stats.new_sessions
        total.appended_sessions += stats.appended_sessions
        total.skipped_sessions += stats.skipped_sessions
        total.bytes_written += stats.bytes_written
        if card.artifacts is None:
            artifact_lines.append(
                f"产物快照 {workdir.name}: 跳过: 卡未声明产物目录（对话型产出已由日志归档覆盖）")
        else:
            status = snapshot_artifacts(workdir, card.artifacts, data_dir / "artifacts")
            artifact_lines.append(f"产物快照 {workdir.name} ← {card.artifacts}: {status}")

    changed = total.new_sessions + total.appended_sessions
    print(f"新增 {changed} 会话 / {total.bytes_written} 字节、跳过 {total.skipped_sessions}")
    for line in artifact_lines:
        print(line)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return _collect(args)
    except (CardError, ArchiveError, SnapshotError) as e:
        print(f"rsi: 错误: {e}", file=sys.stderr)
        return 1
