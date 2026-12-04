"""rsi CLI：collect（P0 归档）+ distill（P1 发现组卷）。"""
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
    p = argparse.ArgumentParser(prog="rsi", description="个人 skill 进化平台（P0 收集器 + P1 整理器）")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="按对象卡收集会话日志与产物目录")
    c.add_argument("--skill", required=True, help="对象卡名（targets/<skill>.yaml）")
    c.add_argument("--since", choices=["T-1", "T-7", "T-30"], help="临时覆盖卡内 since")
    c.add_argument("--workdir", action="append", help="临时覆盖卡内 workdirs（可重复）")
    c.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"))
    c.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    c.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    d = sub.add_parser("distill", help="归档 → 事件 → LLM 自动发现立案 → 五件套卷宗")
    d.add_argument("--skill", required=True, help="对象卡名（targets/<skill>.yaml）")
    d.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    d.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    d.add_argument("--config", default=str(REPO_ROOT / "config.yaml"),
                   help="平台配置（模板 config.example.yaml，key 自填）")
    d.add_argument("--reanalyze", action="store_true", help="忽略 LLM 分析缓存强制重析")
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
        if args.command == "collect":
            return _collect(args)
        if args.command == "distill":
            return _distill(args)
    except (CardError, ArchiveError, SnapshotError) as e:
        print(f"rsi: 错误: {e}", file=sys.stderr)
        return 1
    return 2


def _distill(args) -> int:
    from collector.discover import collect_packets, judge_packets
    from collector.dossier import build_case
    from collector.extract import parse_session_file
    from collector.fingerprint import resolve_fingerprint
    from collector.llm import (AnalysisCache, DeepSeekClient, LLMError,
                               UsageTracker, load_llm_config)
    from collector.snapshots import iter_decisions
    from collector.stitch import build_graph, candidate_edges
    from collector.store import init_db, insert_events, load_events

    card = load_card(Path(args.targets_dir) / f"{args.skill}.yaml")
    data_dir = Path(args.data_dir)
    archive_root = data_dir / "archive"

    config = load_llm_config(Path(args.config))
    if config is None:
        print("rsi: 错误: 未配置 LLM——填好 config.yaml（模板 config.example.yaml）"
              "或设环境变量 DEEPSEEK_API_KEY；自动发现需要它", file=sys.stderr)
        return 1
    usage = UsageTracker(data_dir)
    try:
        client = DeepSeekClient(config, usage=usage)
    except LLMError as e:
        print(f"rsi: 错误: {e}", file=sys.stderr)
        return 1

    # 档位：卡内 workdirs 的目录名；无 workdirs 用 archive 下全部目录
    names = [w.name for w in card.workdirs] if card.workdirs else None
    proj_dirs = sorted(p for p in archive_root.iterdir() if p.is_dir()
                       and (names is None or p.name in names))

    conn = init_db(data_dir / "events.db")
    sessions_by_proj = {}
    for proj_dir in proj_dirs:
        files = sorted(proj_dir.glob("*.jsonl"))
        added = 0
        for f in files:
            added += insert_events(conn, parse_session_file(f))
        added += insert_events(conn, iter_decisions(data_dir / "artifacts" / proj_dir.name))
        print(f"解析 {proj_dir.name}: {len(files)} 会话，事件新增 {added}")
        sessions_by_proj[proj_dir.name] = [f.stem for f in files]
    all_events = load_events(conn)

    graph = build_graph(archive_root)
    cache = AnalysisCache(data_dir)
    select_cache = AnalysisCache(data_dir, filename="select-cache.jsonl")
    if args.reanalyze:
        cache._index.clear()                 # 只强制重析；选材材料没变时仍复用缓存

    packets = []
    stats = {"select_calls": 0, "analysis_calls": 0,
             "select_cache_hits": 0, "analysis_cache_hits": 0}
    for proj_dir in proj_dirs:
        for f in sorted(proj_dir.glob("*.jsonl")):
            packets.extend(collect_packets(
                load_events(conn, session_id=f.stem), f,
                artifacts_root=data_dir / "artifacts", project=proj_dir.name,
                select_client=client, select_cache=select_cache,
                usage=usage, token_limit=config.daily_token_limit, stats=stats))
    proposals = judge_packets(packets, client, cache,
                              usage=usage, token_limit=config.daily_token_limit,
                              stats=stats)

    fingerprint_cache = {}
    established = [p for p in proposals if p["established"]]
    built = 0
    for prop in established:
        seed = prop["session_id"]
        proj = next((n for n, sids in sessions_by_proj.items() if seed in sids), None)
        if proj is None:
            continue
        cand = candidate_edges([seed], graph)
        linked = {seed}
        for e in cand:
            linked.update((e["a"], e["b"]))
        cl = {"sessions": sorted(linked), "edges": cand}   # 候选边只作发现记录，不代表并案
        if seed not in fingerprint_cache:
            invokes = [e["payload"]["text"] for e in all_events
                       if e["kind"] == "skill.invoke" and e["session_id"] == seed]
            start = next((e for e in all_events
                          if e["kind"] == "session.start" and e["session_id"] == seed), None)
            fingerprint_cache[seed] = resolve_fingerprint(
                card.install, invokes, start["payload"].get("first_ts") if start else None)
        case_id = f"{seed[:8]}-{prop['hash'][:6]}"
        out = data_dir / "cases" / proj / case_id
        if out.exists():
            continue
        build_case(prop, case_id, proj, all_events, cl, graph,
                   data_dir / "artifacts", fingerprint_cache[seed],
                   data_dir / "cases")
        built += 1
        print(f"立案 {case_id} → {out}（5 文件，入案 {len(cl['sessions'])} 会话）")

    llm_calls = stats["select_calls"] + stats["analysis_calls"]
    print(f"纠偏包 {len(packets)} 个，LLM 调用 {llm_calls} 次"
          f"（选材 {stats['select_calls']} 次，分析 {stats['analysis_calls']} 次；"
          f"缓存命中：选材 {stats['select_cache_hits']} 次，"
          f"分析 {stats['analysis_cache_hits']} 次；"
          f"当日已用 {usage.tokens_today()}/{config.daily_token_limit} token）")
    print(f"立案 {len(established)}（新建 {built}）")
    notices = data_dir / "notices" / "severe.md"
    if notices.is_file():
        print(f"severe 通知 → {notices}")
    return 0
