"""rsi CLI：collect（P0 归档）+ distill（P1 根因调查报告）。"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

from collector.archive import ArchiveError, WorkdirStats, archive_workdir
from collector.artifacts import SnapshotError, snapshot_artifacts
from collector.card import CardError, load_card
from collector.evidence import read_snapshot_lines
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
    d = sub.add_parser("distill", help="归档 → 自动发现 → 证据确认并案 → 根因调查 → 案卷与问题总目录")
    d.add_argument("--skill", required=True, help="对象卡名（targets/<skill>.yaml）")
    d.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    d.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    d.add_argument("--config", default=str(REPO_ROOT / "config.yaml"),
                   help="平台配置（模板 config.example.yaml，key 自填）")
    d.add_argument("--reanalyze", action="store_true",
                   help="忽略缺陷分析与根因调查的缓存、强制重跑（材料未变的选材缓存仍复用）")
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


def _attach_anchors(packet: dict, proposal: dict, artifacts_root: Path) -> None:
    """把缺陷分析给出的锚点交给证据目录。锚点必须能在快照里解析出行来；核对不上的丢弃并记进选材记录。"""
    kept, dropped = [], []
    for anchor in ((proposal.get("response") or {}).get("anchors") or []):
        if (isinstance(anchor, dict)
                and read_snapshot_lines(artifacts_root, str(anchor.get("file") or ""), anchor.get("line"),
                                        project=packet.get("project")) is not None):
            kept.append({"file": anchor.get("file"), "line": anchor.get("line"),
                         "note": anchor.get("note") or ""})
        else:
            dropped.append(anchor)
    packet["anchors"] = kept
    if isinstance(packet.get("evidence"), dict):
        packet["evidence"]["anchors_dropped"] = dropped


def _selection_record(packet: dict) -> dict:
    record = {"hash": packet["hash"], "session_id": packet["session_id"], "line_no": packet["line_no"],
              "behavior_note": packet.get("behavior_note")}
    record.update(packet.get("evidence") or {})
    return record


def _group_rules(group: dict, rules_of: dict) -> list:
    """事发（种子）会话解析出的规则优先；事发会话拿不到规则时，才用组内其他会话的规则。"""
    for sid in group.get("session_ids") or []:
        if rules_of.get(sid):
            return rules_of[sid]
    return []


def _distill(args) -> int:
    from collector.discover import collect_packets, judge_packets
    from collector.dossier import STATUS_LABEL, build_case, p2_eligible_cases, write_case_index, write_severe_notices
    from collector.evidence import build_evidence_catalog, build_packet_evidence
    from collector.extract import parse_session_file
    from collector.fingerprint import resolve_fingerprint
    from collector.investigate import group_same_problem, investigate_group
    from collector.rules import declared_artifact_root, load_historical_rules
    from collector.llm import (AnalysisCache, DeepSeekClient, LLMError,
                               UsageTracker, load_llm_config)
    from collector.snapshots import iter_decisions
    from collector.stitch import build_graph
    from collector.store import init_db, insert_events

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

    # 1. 解析归档。报告只用这一次从归档读出的事件：事件库只增不删，库里可能还留着归档里已经没有的旧行。
    conn = init_db(data_dir / "events.db")
    events_of, project_of, session_files = {}, {}, {}
    for proj_dir in proj_dirs:
        files = sorted(proj_dir.glob("*.jsonl"))
        added = 0
        for f in files:
            events_of[f.stem] = parse_session_file(f)
            project_of[f.stem] = proj_dir.name
            session_files[f.stem] = f
            added += insert_events(conn, events_of[f.stem])       # 事件仍按原方式幂等入库
        added += insert_events(conn, iter_decisions(data_dir / "artifacts" / proj_dir.name))
        print(f"解析 {proj_dir.name}: {len(files)} 会话，事件新增 {added}")
    all_events = [e for events in events_of.values() for e in events]
    artifacts_root = data_dir / "artifacts"

    # 2. 自动发现：每个会话先定版本指纹与事发规则，再逐条纠偏建包、判定是否立案
    graph = build_graph(archive_root)
    cache = AnalysisCache(data_dir)
    select_cache = AnalysisCache(data_dir, filename="select-cache.jsonl")
    if args.reanalyze:
        cache._index.clear()                 # 强制缺陷分析、并案与根因调查；选材材料没变时仍复用缓存
    stats = {"select_calls": 0, "analysis_calls": 0, "merge_calls": 0, "investigation_calls": 0,
             "select_cache_hits": 0, "analysis_cache_hits": 0, "merge_cache_hits": 0,
             "investigation_cache_hits": 0}
    fingerprints, rules_of, packets = {}, {}, []
    for sid, f in sorted(session_files.items()):
        events = events_of[sid]
        invokes = [e for e in events if e["kind"] == "skill.invoke"]
        start = next((e for e in events if e["kind"] == "session.start"), None)
        fingerprints[sid] = resolve_fingerprint(
            card.install, [e["payload"]["text"] for e in invokes],
            start["payload"].get("first_ts") if start else None)
        rules_of[sid] = load_historical_rules(card.install, invokes, fingerprints[sid])
        packets.extend(collect_packets(
            events, f, artifacts_root=artifacts_root, project=project_of[sid],
            select_client=client, select_cache=select_cache,
            usage=usage, token_limit=config.daily_token_limit, stats=stats,
            artifact_root=declared_artifact_root(card.artifacts, rules_of[sid])))
    proposals = judge_packets(packets, client, cache,
                              usage=usage, token_limit=config.daily_token_limit,
                              stats=stats)

    # 3. 并案之前：每条纠偏各自的证据目录（锚点先在快照里核对）
    packet_of = {p["hash"]: p for p in packets}
    evidence_of = {}
    for prop in proposals:
        pkt = packet_of.get(prop["hash"])
        if pkt is None:
            continue
        _attach_anchors(pkt, prop, artifacts_root)
        evidence_of[prop["hash"]] = build_packet_evidence(
            pkt, all_events, rules_of.get(prop["session_id"]) or [], artifacts_root)

    # 4. 证据确认并案 → 根因调查 → 两文件案卷。每次按当前材料重写，不因案卷目录已存在而跳过。
    groups = group_same_problem(proposals, packets, graph, evidence_of, client, cache,
                                usage, config.daily_token_limit, stats)
    cases = []
    for group in groups:
        seed = packet_of[group["seed_hash"]]
        sid = seed["session_id"]
        catalog = build_evidence_catalog(group, packets, all_events,
                                         _group_rules(group, rules_of), artifacts_root)
        investigation = investigate_group(group, catalog, fingerprints[sid], client, cache,
                                          usage, config.daily_token_limit, stats)
        case_id = f"{sid[:8]}-{group['seed_hash'][:6]}"
        out = build_case(case_id, project_of[sid], investigation, catalog, fingerprints[sid],
                         [_selection_record(packet_of[h]) for h in group["proposal_hashes"]],
                         data_dir / "cases")
        cases.append(json.loads((out / "case.json").read_text(encoding="utf-8")))
        status = investigation["root_cause"]["status"]
        print(f"立案 {case_id} → {out}（{STATUS_LABEL[status]}，"
              f"{len(group['proposal_hashes'])} 条纠偏，{len(group['session_ids'])} 个会话）")

    index_path = write_case_index(cases, data_dir / "cases")
    notices = write_severe_notices(cases, data_dir)
    eligible = p2_eligible_cases(data_dir / "cases")
    by_status = {status: sum(1 for c in cases if c["root_cause"]["status"] == status)
                 for status in STATUS_LABEL}

    calls = sum(stats[k] for k in ("select_calls", "analysis_calls", "merge_calls", "investigation_calls"))
    print(f"纠偏包 {len(packets)} 个，LLM 调用 {calls} 次"
          f"（选材 {stats['select_calls']} 次，分析 {stats['analysis_calls']} 次，"
          f"并案 {stats['merge_calls']} 次，根因调查 {stats['investigation_calls']} 次；"
          f"缓存命中：选材 {stats['select_cache_hits']} 次，分析 {stats['analysis_cache_hits']} 次，"
          f"并案 {stats['merge_cache_hits']} 次，根因调查 {stats['investigation_cache_hits']} 次；"
          f"当日已用 {usage.tokens_today()}/{config.daily_token_limit} token）")
    print(f"立案 {len(cases)} 案（已定位 {by_status['located']}、部分定位 {by_status['partial']}、"
          f"未定位 {by_status['unresolved']}；可进入 P2 {len(eligible)} 案）")
    print(f"问题总目录 → {index_path}")
    severe = [c for c in cases if c["severity"] == "severe"]
    if severe:
        print(f"severe 通知 → {notices}（{len(severe)} 案）")
    return 0
