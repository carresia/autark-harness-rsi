"""rsi CLI：collect（P0 归档）+ distill（P1 根因调查报告）。"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

from collector.archive import ArchiveError
from collector.artifacts import SnapshotError
from collector.card import CardError, target_card, skill_names
from collector.evidence import _evidence_id, read_snapshot_lines
from collector.fingerprint import resolve_fingerprint
from collector.rules import _BASE_DIR_RE, load_historical_rules
from collector.scope import discover_workdirs, read_session_cwd, since_cutoff

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rsi", description="个人 skill 进化平台（P0 收集器 + P1 整理器）")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="按授权工作目录采集会话及产物")
    c.add_argument("--skill", required=True, help="目标技能名（对象卡可选）")
    c.add_argument("--since", choices=["T-1", "T-7", "T-30"], help="显式限制会话时间，默认全部历史")
    c.add_argument("--workdir", action="append", help="临时覆盖卡内 workdirs（可重复）")
    c.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"))
    c.add_argument("--codex-root", help="Codex 会话目录，默认 ~/.codex/sessions")
    c.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    c.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    d = sub.add_parser("distill", help="归档 → 自动发现 → 证据确认并案 → 根因调查 → 案卷与问题总目录")
    d.add_argument("--skill", required=True, help="目标技能名（对象卡可选）")
    d.add_argument("--targets-dir", default=str(REPO_ROOT / "targets"))
    d.add_argument("--data-dir", default=str(REPO_ROOT / ".data"))
    d.add_argument("--config", default=str(REPO_ROOT / "config.yaml"),
                   help="平台配置（模板 config.example.yaml，key 自填）")
    modes = d.add_mutually_exclusive_group()
    modes.add_argument("--common-facts", action="store_true", help="同一入口的独立问题共用事实调查和审核，逐案归因")
    modes.add_argument("--shared-drafts", action="store_true", help="对照实验：同一入口拆出的两个独立问题共用首轮撰写材料")
    d.add_argument("--batch-token-limit", type=int, help="本批模型额度上限，默认使用当日剩余额度")
    d.add_argument("--reanalyze", action="store_true",
                   help="忽略缺陷分析与根因调查的缓存、强制重跑（材料未变的选材缓存仍复用）")
    return p


def _collect(args) -> int:
    card = target_card(Path(args.targets_dir), args.skill)
    workdirs = [Path(w).expanduser() for w in args.workdir] if args.workdir else card.workdirs
    since = args.since
    workdirs = [w.resolve() for w in workdirs or []]
    projects_root = Path(args.projects_root)
    data_dir = Path(args.data_dir)

    if not workdirs:
        for candidate in discover_workdirs(projects_root, card.skill):
            print(candidate)
        print("请通过 --workdir 或对象卡 workdirs 选定本批目录后重新收集")
        return 1

    # 档位按目录名分档（SPEC CON-1/FR-D5 的示例即 basename）；
    # 同名不同路径会静默合并会话、产物快照互相覆盖毁证据，必须事前拦下
    dups = [name for name, n in Counter(w.name for w in workdirs).items() if n > 1]
    if dups:
        print(f"rsi: 错误: 档位目录名冲突: {', '.join(sorted(dups))}"
              f"——不同工作目录同名，归档/产物会互相覆盖，请检查 workdirs", file=sys.stderr)
        return 1

    cutoff = since_cutoff(since) if since else None

    from collector.collection import collect
    codex = Path(args.codex_root).expanduser() if args.codex_root else Path.home() / ".codex/sessions"
    try:
        collect(data_dir, args.skill, workdirs, projects_root, codex, cutoff, card.artifacts)
    except (OSError, ValueError) as exc:
        raise ArchiveError(f"采集未完成，未发布本批：{exc}") from exc
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "collect":
            return _collect(args)
        if args.command == "distill":
            return _distill(args)
    except (CardError, ArchiveError, SnapshotError, ValueError, OSError) as e:
        print(f"rsi: 错误: {e}", file=sys.stderr)
        return 1
    return 2


def _attach_anchors(packet: dict, proposal: dict, artifacts_root: Path) -> None:
    """把缺陷分析给出的锚点交给证据目录。锚点必须能在快照里解析出行来；核对不上的丢弃并记进选材记录。"""
    kept, dropped = [], []
    for anchor in ((proposal.get("response") or {}).get("anchors") or []):
        if (isinstance(anchor, dict)
                and read_snapshot_lines(artifacts_root, str(anchor.get("file") or ""), anchor.get("line"),
                                        project=packet.get("project"), authorized_projects=packet.get("authorized_projects")) is not None):
            kept.append({"file": anchor.get("file"), "line": anchor.get("line"),
                         "note": anchor.get("note") or ""})
        else:
            dropped.append(anchor)
    packet["anchors"] = kept
    if isinstance(packet.get("evidence"), dict):
        packet["evidence"]["anchors_dropped"] = dropped


def _attach_collector_evidence(packet, session_file, archive_root, artifacts_root, card, things=()):
    from collector.evidence_collection import collect_candidate_evidence

    root = packet.get("artifact_root")
    project = packet["project"]
    cwd = read_session_cwd(session_file)
    if not cwd or (card.workdirs and Path(cwd) not in card.workdirs):
        return
    scope = {"project": project, "workdirs": [cwd], "artifact_root": root,
             "entry": {"session_id": packet["session_id"], "line": packet["line_no"]},
             "skills": skill_names(card.skill),
             "authorized_workdirs": [str(w) for w in card.workdirs or [cwd]]}
    if card.collection_id:
        scope["collection_id"] = card.collection_id
    packet["collector_scope"] = scope
    packet["authorized_workdirs"] = [str(w) for w in card.workdirs or [cwd]]
    if not root:
        return
    candidates = {}
    for anchor in [*packet["anchors"], *packet["evidence"].get("quote_hits", [])]:
        source = anchor.get("file") or anchor.get("path")
        got = read_snapshot_lines(artifacts_root, source, anchor["line"], project=project,
                                  authorized_projects=packet.get("authorized_projects"))
        if not got or not got["file"].is_relative_to(artifacts_root / project / root):
            continue
        path = got["file"].relative_to(artifacts_root / project).as_posix()
        line = next(row.split("|", 1)[1].strip() for row in got["text"].splitlines()
                    if row.startswith("→ "))
        if not line:
            continue
        term = anchor.get("quote") or anchor.get("note")
        terms = candidates.setdefault((path, got["line"]), [])
        term = term if term and isinstance(term, str) and term in line else line
        if term not in terms:
            terms.append(term)
    checked = {(c["file"], c["line"], c["name"]): c for c in things}
    for (path, line), terms in candidates.items():
        if not any(c["file"] == path and c["line"] == line for c in things):
            checked[(path, line, terms[0])] = dict(name=terms[0], terms=terms, file=path, line=line)
    for candidate in checked.values():
        request = dict(scope, candidate=candidate)
        pack = collect_candidate_evidence(request, archive_root, artifacts_root)
        packet.setdefault("collector_evidence", []).extend(pack["evidence"])
        packet["evidence"].setdefault("collector_runs", []).append({
            "candidate": candidate, "artifact_links": pack["selection"].get("artifact_links", []),
            "upstream_writes": pack["selection"].get("upstream_writes", []), "gaps": pack["gaps"], "budget": pack["selection"].get("budget"),
            "evidence_ids": [item["id"] for item in pack["evidence"]]})


def _case_searches(packets, archive_root, artifacts_root, searches, receipt_cache=None):
    from collector.evidence_collection import collect_followup_searches, search_key

    items, receipts = {}, []
    if receipt_cache is None:
        receipt_cache = {}
    for packet in packets:
        scope = packet.get("collector_scope")
        if not scope:
            receipts.append({"status": "unavailable", "detail": "archive workdir unavailable",
                             "session_id": packet["session_id"]})
            continue
        candidates = [run["candidate"] for run in packet["evidence"].get("collector_runs", [])]
        for query in searches:
            selected = [] if isinstance(query, dict) and query.get("history") is True else candidates
            requests = [dict(scope, candidate=c) for c in selected or [None]]
            if isinstance(query, dict) and query.get("scope") in ("session", "sessions", "reviews"):
                requests.extend(dict(scope, project=Path(w).name, workdirs=[w], candidate=None)
                                for w in packet.get("authorized_workdirs", []) if w not in scope["workdirs"])
                if query.get("project"):
                    requests = [r for r in requests if r["project"] == query["project"]]
            if not requests:
                receipts.append(dict(request=query, status="unavailable", detail="目录未获本批授权"))
            for request in requests:
                identity = dict(request)
                if not request["candidate"] and not (isinstance(query, dict) and query.get("history")):
                    identity.pop("entry", None)
                key = (archive_root, artifacts_root, json.dumps(identity, sort_keys=True), search_key(query))
                cached = receipt_cache.get(key)
                reused = cached is not None
                if cached is None:
                    cached = collect_followup_searches([query], request, archive_root, artifacts_root,
                                                       scan_cache=receipt_cache)
                    receipt_cache[key] = cached
                evidence, logs = cached
                remap = {}
                for item in evidence:
                    if request["project"] != scope["project"]:
                        locator = f"{request['project']}/{item['locator']}"
                        eid = _evidence_id(item["kind"], item["source"], locator)
                        remap[item["id"]] = eid
                        item = dict(item, id=eid, locator=locator)
                    items[item["id"]] = dict(item, project=request["project"])
                for log in logs:
                    receipts.append(dict(log, request=query, reused=reused, entry=scope["entry"], candidate=request["candidate"],
                                         workdirs=request["workdirs"],
                                         evidence_ids=[remap.get(i, i) for i in log.get("evidence_ids", [])]))
    return list(items.values()), receipts


def _session_rules(card, events: List[dict], project_invokes=()) -> tuple:
    """一个会话的（版本指纹, 规则文档）。

    - 会话运行过对象卡 skill：按它的注入全文（或注入里的发布标记）定版本、取规则。
    - 会话只调用了别的 skill：不拿对象卡 skill 的版本指纹给它标版本；规则取那些 skill 的注入全文。
    - 会话没有调用任何 skill（审计、质询会话）：按对象卡 skill 的版本指纹读规则，但这时的提交只保证
      早于该会话，不保证是产出错误文档时生效的版本。这样的规则标成“不是事发版本”：可以进证据目录
      供人核对，不能凭它把根因标成已定位（定位到事发版本要靠并入真正运行过 skill 的事发会话）。
    """
    from collector.rules import current_rules, authorized_install
    invokes = [e for e in events if e["kind"] == "skill.invoke" and not e["payload"].get("is_sidechain")]
    start = next((e for e in events if e["kind"] == "session.start"), None)
    first_ts = start["payload"].get("first_ts") if start else None
    targets = skill_names(card.skill)
    names = list(dict.fromkeys(e["payload"].get("skill") for e in invokes))
    fingerprint = {"tier": None, "value": None, "note": "未找到唯一的授权安装目录"}
    if invokes and not set(names).intersection(targets):
        fingerprint["note"] = f"会话调用的是 {'、'.join(filter(None, names))}，没有调用对象卡 skill（{card.skill}）"
    rules = []
    for name in names or targets:
        batch = [e for e in invokes if e["payload"].get("skill") == name]
        # 日志只证明当时收到什么，不能授权程序读取其中提及的任意目录。
        dirs = {Path(match[1]) for e in (invokes or project_invokes) if e["payload"].get("skill") == name
                and (match := _BASE_DIR_RE.search(e["payload"].get("text", "")))}
        install = authorized_install(next(iter(dirs)), card.workdirs) if len(dirs) == 1 else None
        fp = {}
        if install:
            fp = resolve_fingerprint(install, [e["payload"]["text"] for e in batch], first_ts)
            if len({e["payload"].get("release_id") for e in batch}) > 1:
                fp = {"tier": None, "value": None, "note": "同一会话有不同部署版本，请逐次核对注入原文"}
            if name in targets and len(set(names or targets).intersection(targets)) == 1:
                fingerprint = fp
        docs = load_historical_rules(install, batch, fp)
        if not invokes:
            docs = [dict(r, historical=False, note="会话没有运行对象卡 skill，不能确认是事发规则") for r in docs]
        if install:
            docs.extend(current_rules(install))
        rules.extend(dict(doc, skill=name) for doc in docs)
    return fingerprint, rules


def _selection_record(packet: dict) -> dict:
    record = {"hash": packet["hash"], "session_id": packet["session_id"], "line_no": packet["line_no"],
              "behavior_note": packet.get("behavior_note")}
    record.update(packet.get("evidence") or {})
    return record


def _group_rules(group: dict, rules_of: dict, fingerprints: dict) -> tuple:
    """并案保留每次调用的规则。不同会话的版本不合并成一个版本。"""
    sessions = group.get("session_ids") or []
    sources = [sid for sid in sessions if rules_of.get(sid)]
    if not sources:
        return [], (fingerprints.get(sessions[0]) if sessions else None) or {}
    rules = [r for sid in sources for r in rules_of[sid]]
    fp = fingerprints.get(sources[0]) or {}
    if any(fingerprints.get(sid) != fp for sid in sources[1:]):
        fp = {"tier": None, "value": None, "note": "会话版本不同，请按各会话的规则来源核对"}
    return rules, fp


def _distill(args) -> int:
    try:
        import yaml
        import jsonschema
    except ImportError as exc:
        raise CardError(f"缺少 {exc.name}，请执行 {sys.executable} -m pip install -r requirements.txt") from exc
    from collector.dossier import STATUS_LABEL, indexed_cases, p2_eligible_cases, write_case_index, write_severe_notices
    from collector.llm import AnalysisCache, DeepSeekClient, LLMError, UsageTracker, load_llm_config
    from collector.store import init_db

    card = target_card(Path(args.targets_dir), args.skill)
    data_dir = Path(args.data_dir)
    archive_root = data_dir / "archive"

    scope_file = data_dir / "collect-scope" / f"{args.skill}.json"
    if scope_file.exists():
        try:
            selected = json.loads(scope_file.read_text())
            if isinstance(selected, dict):
                from collector.collection import open_collection
                batch, selected = open_collection(data_dir, selected, args.skill)
                archive_root = batch / "archive"
                card.collection_id = batch.name
                card.artifacts = "."
            if not isinstance(selected, list) or not all(isinstance(w, str) and Path(w).is_absolute() for w in selected):
                raise ValueError("目录清单格式错误")
            card.workdirs = [Path(w) for w in selected]
        except (ValueError, OSError) as exc:
            print(f"rsi: 读取本批目录失败：{exc}", file=sys.stderr)
            return 1
    if not card.workdirs:
        print("rsi: 请先通过 collect 选定本批目录", file=sys.stderr)
        return 1
    if args.batch_token_limit is not None and args.batch_token_limit < 0:
        print("rsi: 本批额度不能为负数", file=sys.stderr)
        return 1
    config = load_llm_config(Path(args.config))
    if config is None:
        print("rsi: 错误: 未配置 LLM——填好 config.yaml（模板 config.example.yaml）"
              "或设环境变量 DEEPSEEK_API_KEY；自动发现需要它", file=sys.stderr)
        return 1
    usage = UsageTracker(data_dir)
    token_limit = config.daily_token_limit
    if args.batch_token_limit is not None:
        token_limit = min(token_limit, usage.tokens_today() + args.batch_token_limit)
    try:
        client = DeepSeekClient(config, usage=usage)
    except LLMError as e:
        print(f"rsi: 错误: {e}", file=sys.stderr)
        return 1

    proj_dirs = sorted({archive_root / w.name for w in card.workdirs
                        if (archive_root / w.name).is_dir()})

    # 1. 解析归档。报告只用这一次从归档读出的事件：事件库只增不删，库里可能还留着归档里已经没有的旧行。
    from collector.batch import begin, publish
    from collector.dossier import pause_case
    batch = begin(data_dir, card)
    run = data_dir / "runs" / batch["id"]
    batch.update(model=config.model, shared_drafts=args.shared_drafts, common_facts=args.common_facts,
                 limit=token_limit - usage.tokens_today())
    client.run = run
    client.batch_limit = args.batch_token_limit
    client.daily_dir = REPO_ROOT / ".data"
    scope = json.dumps([config.base_url, config.model, card.skill, batch["workdirs"], batch["collection"], "p1-v3"])
    conn = init_db(data_dir / "events.db")
    cache = AnalysisCache(data_dir, scope=scope)
    select_cache = AnalysisCache(data_dir, filename="select-cache.jsonl", scope=scope)
    if args.reanalyze:
        cache._index.clear()                 # 强制缺陷分析、并案与根因调查；选材材料没变时仍复用缓存
    stats = {"batch": batch, "screen_calls": 0, "select_calls": 0, "analysis_calls": 0, "merge_calls": 0, "investigation_calls": 0,
             "select_cache_hits": 0, "analysis_cache_hits": 0, "merge_cache_hits": 0,
             "investigation_cache_hits": 0}
    cases = []
    try:
        for proj_dir in proj_dirs:
            cases.extend(_distill_project(proj_dir, card, client, cache, select_cache, usage,
                                          token_limit, stats, conn, data_dir))
    finally:
        conn.close()

    all_cases = {(c["project"], c["case_id"]): c for c in indexed_cases(data_dir / "cases")}
    # 同一入口复查后不再立案或改归其他问题时，旧报告仍可读，不能继续自动收件。
    delivered = {(c["project"], c["case_id"]): c for c in cases}
    touched = {(r.get("project"), r["entry"]["session_id"], r["entry"]["line_no"])
               for r in batch["entries"]}
    for key, prior in all_cases.items():
        if key in delivered or prior.get("target_skill") != card.skill or prior.get("workdir") not in batch["workdirs"]:
            continue
        if any((key[0], e["session_id"], e["line_no"]) in touched for e in prior.get("entries", [])):
            pause_case(data_dir / "cases" / key[0] / key[1], "原问题已重新调查，旧版等待核对")
    all_cases.update(delivered)
    index_path = write_case_index(list(all_cases.values()), data_dir / "cases")
    notices = write_severe_notices(list(all_cases.values()), data_dir)
    eligible = p2_eligible_cases(data_dir / "cases")
    batch.update(tokens=client.spent, requests=client.sent, unknown_usage=client.unknown_usage,
                 calls={k: v for k, v in stats.items() if k.endswith(("_calls", "_hits"))})
    if client.failure:
        batch["failure"] = client.failure
    publish(data_dir, batch, cases, eligible)
    by_status = {status: sum(1 for c in cases if c["root_cause"]["status"] == status)
                 for status in STATUS_LABEL}

    calls = stats["screen_calls"] + stats.get("tracking_calls", 0) + sum(stats[k] for k in ("select_calls", "analysis_calls", "merge_calls", "investigation_calls"))
    print(f"纠偏包 {stats.get('packet_count', 0)} 个，LLM 调用 {client.sent} 次，流程尝试 {calls} 次"
          f"（选材 {stats['select_calls']} 次，分析 {stats['analysis_calls']} 次，"
          f"并案 {stats['merge_calls']} 次，根因调查 {stats['investigation_calls']} 次；"
          f"另有 {stats.get('merge_skipped', 0)} 对候选没有共有的定位产出、未问模型；"
          f"缓存命中：选材 {stats['select_cache_hits']} 次，分析 {stats['analysis_cache_hits']} 次，"
          f"并案 {stats['merge_cache_hits']} 次，根因调查 {stats['investigation_cache_hits']} 次；"
          f"本批已结算 {client.spent} token{'，另有一笔用量未知' if client.unknown_usage else ''}）")
    print(f"立案 {stats.get('opened', 0)} 案（已定位 {by_status['located']}、部分定位 {by_status['partial']}、"
          f"未定位 {by_status['unresolved']}；本批交付 {len(cases)} 案，可进入 P2 {batch['eligible']} 案，全库可收 {len(eligible)} 案）")
    print(f"问题总目录 → {index_path}")
    severe = [c for c in cases if c["severity"] == "severe"]
    if severe:
        print(f"severe 通知 → {notices}（{len(severe)} 案）")
    return 0


def _distill_project(proj_dir, card, client, cache, select_cache, usage, token_limit,
                     stats, conn, data_dir):
    from collector.discover import collect_packets, judge_packets, screen_entries
    from collector.dossier import pending_returns, resolved_return_keys, pause_case, published_report
    from collector.dossier import STATUS_LABEL, build_case
    from collector.evidence import build_evidence_catalog, build_packet_evidence, other_session_statements
    from collector.evidence_collection import collect_packet_context
    from collector.extract import parse_session_file
    from collector.investigate import _chat_json, investigate_group, group_same_problem
    from collector.production_report import audit_cause, audit_facts, compare_cases, draft_facts
    from collector.rules import declared_artifact_root
    from collector.snapshots import iter_decisions
    from collector.store import insert_events

    client.case_id = None
    archive_root = proj_dir.parent
    events_of, project_of, session_files, directories = {}, {}, {}, {}
    files = sorted(proj_dir.glob("*.jsonl"))
    added = 0
    for f in files:
        if f.is_symlink() or proj_dir.is_symlink():
            continue
        directory = read_session_cwd(f)
        if not directory or Path(directory) not in card.workdirs:
            continue
        directories[f.stem] = directory
        events_of[f.stem] = parse_session_file(f)
        project_of[f.stem] = proj_dir.name
        session_files[f.stem] = f
        added += insert_events(conn, events_of[f.stem], project=proj_dir.name)       # 事件仍按原方式幂等入库
    added += insert_events(conn, iter_decisions(archive_root.parent / "artifacts" / proj_dir.name), project=proj_dir.name)
    print(f"解析 {proj_dir.name}: {len(files)} 会话，事件新增 {added}")
    all_events = [e for events in events_of.values() for e in events]
    artifacts_root = archive_root.parent / "artifacts"

    # 2. 自动发现：每个会话先定版本指纹与事发规则，再逐条纠偏建包、判定是否立案

    fingerprints, rules_of, packets = {}, {}, []
    project_invokes = {}
    for sid, events in events_of.items():
        project_invokes.setdefault(project_of[sid], []).extend(
            e for e in events if e["kind"] == "skill.invoke")
    for sid, f in sorted(session_files.items()):
        events = events_of[sid]
        fingerprints[sid], rules_of[sid] = _session_rules(card, events, project_invokes[project_of[sid]])
        rows = stats["batch"]["entries"]
        first = len(rows)
        screened = screen_entries(events, f, lambda prompt: _chat_json(
            "screen", prompt, client, cache, usage, token_limit, stats, "screen"), rows)
        for i in range(first, len(rows)):
            rows[i]["project"] = proj_dir.name
        session_packets = collect_packets(
            screened, f, screened=True, artifacts_root=artifacts_root, project=project_of[sid],
            select_client=client, select_cache=select_cache,
            usage=usage, token_limit=token_limit, stats=stats,
            authorized_projects=[w.name for w in card.workdirs],
            artifact_root=declared_artifact_root(card.artifacts, rules_of[sid]))
        collect_packet_context(session_packets, f)
        packets.extend(session_packets)
    stats["packet_count"] = stats.get("packet_count", 0) + len(packets)
    catalogs = {}
    def collect_evidence(pkt, proposal):
        _attach_anchors(pkt, proposal, artifacts_root)
        sid = pkt["session_id"]
        _attach_collector_evidence(pkt, session_files[sid], archive_root, artifacts_root, card,
                                   proposal["things"])
        catalogs[pkt["hash"]] = build_packet_evidence(pkt, all_events, rules_of[sid], artifacts_root)
        return catalogs[pkt["hash"]]

    receipt_cache = {}
    proposals = judge_packets(packets, client, cache, usage=usage, token_limit=token_limit, stats=stats,
                              collect_evidence=collect_evidence,
                              search_evidence=lambda pkt, queries: _case_searches(
                                  [pkt], archive_root, artifacts_root, queries, receipt_cache))
    # 一句纠偏可以有多个调查对象。保留完整原话供取证，只拆分调查范围。
    original = {p["hash"]: p for p in packets}
    expanded = []
    pairs = {}
    common = {}
    for prop in proposals:
        issues = prop.get("issues", [])
        if not prop["established"] or len(issues) < 2:
            expanded.append(prop)
            continue
        shared = {}
        siblings = []
        for focus in issues:
            h = hashlib.sha256((prop["hash"] + "\0" + focus).encode()).hexdigest()
            expanded.append(dict(prop, hash=h, entry=dict(prop["entry"], focus=focus)))
            source = original[prop["hash"]]
            packets.append(dict(source, hash=h, focus=focus, evidence=dict(source["evidence"])))
            siblings.append(h)
            catalogs[h] = catalogs[prop["hash"]]
        if stats["batch"]["common_facts"] or (stats["batch"]["shared_drafts"] and len(issues) == 2):
            sid = source["session_id"]
            workdir = read_session_cwd(session_files[sid])
            project_dir = data_dir / "cases" / proj_dir.name
            disputes = {q: pending_returns(project_dir / _entry_case_id(project_dir, sid, h, card.skill, workdir))
                        for q, h in zip(issues, siblings)}
            for h in siblings:
                if stats["batch"]["common_facts"]:
                    common[h] = (issues, shared, disputes)
                elif not any(disputes.values()):
                    pairs[h] = (prop["hash"], (issues, shared))
    proposals = expanded
    tracking = data_dir / "tracking" / proj_dir.name
    history = client.run / proj_dir.name
    history.mkdir(parents=True, exist_ok=True)
    tracking.mkdir(parents=True, exist_ok=True)
    for proposal in proposals:
        for directory in (tracking, history):
            (directory / (proposal["hash"] + ".json")).write_text(
                json.dumps(proposal, ensure_ascii=False, indent=2))
    packet_of = {p["hash"]: p for p in packets}
    entries = {}
    for prop in proposals:
        row = dict(entry=prop["entry"], status={"defect": "立案", "ordinary": "普通提问",
                   "explained": "已解释"}.get(prop["tracking_status"], "待查"),
                   reason=prop.get("tracking_reason"), project=proj_dir.name, hash=prop["hash"])
        stats["batch"]["entries"].append(row)
        entries[prop["hash"]] = row
    groups = group_same_problem([p for p in proposals if p["established"]], packets, {},
                                catalogs, client, cache, usage, token_limit, stats)
    # 先完成共用调查，避免独立问题的多轮补查耗尽整批额度。
    if common:
        groups.sort(key=lambda group: group["seed_hash"] not in common)
    stats["opened"] = stats.get("opened", 0) + len(groups)
    cases = []
    waiting = {}

    def stop(result, group, case_id, failure=None):
        if failure:
            result = dict(result, stopped=f"{result['stopped']}（{failure}）")
        pause_case(data_dir / "cases" / proj_dir.name / case_id, result["stopped"])
        for h in group["proposal_hashes"]:
            entries[h].update(status="停止", reason=result["stopped"])
        for directory in (tracking, history):
            (directory / (group["seed_hash"] + "-report.json")).write_text(json.dumps(result, ensure_ascii=False))

    def publish_case(group, case_id, investigation, catalog, fingerprint):
        sid = packet_of[group["seed_hash"]]["session_id"]
        out = build_case(case_id, project_of[sid], investigation, catalog, fingerprint,
                         [_selection_record(packet_of[h]) for h in group["proposal_hashes"]],
                         data_dir / "cases", target_skill=card.skill)
        cases.append(json.loads((out / "case.json").read_text(encoding="utf-8")))
        report = published_report(cases[-1])
        for h in group["proposal_hashes"]:
            entries[h].update(status="已交付", report=report, case_id=case_id)
        if "common_page" in cases[-1]:
            entries[group["seed_hash"]].update(common_page=cases[-1]["common_page"],
                                                fact_version=cases[-1]["step2"]["version"])
        status = investigation["root_cause"]["status"]
        print(f"立案 {case_id} → {out}（{STATUS_LABEL[status]}，"
              f"{len(group['proposal_hashes'])} 条纠偏，{len(group['session_ids'])} 个会话）")

    for group in groups:
        seed = packet_of[group["seed_hash"]]
        sid = seed["session_id"]
        rules, fingerprint = _group_rules(group, rules_of, fingerprints)
        catalog = build_evidence_catalog(group, packets, all_events, rules, artifacts_root)
        if seed["hash"] in common:
            scoped = (e for e in all_events if directories.get(e["session_id"]) == directories[sid])
            catalog.extend(other_session_statements(scoped, sid))
        for item in catalog:
            if item.get("session_id") in project_of and not item.get("collection_id"):
                item.setdefault("project", project_of[item["session_id"]])
        members = [packet_of[h] for h in group["proposal_hashes"]]
        def search_archive(searches):
            return _case_searches(members, archive_root, artifacts_root, searches, receipt_cache)
        subjects = [{"entry": p.get("focus", p["text"]), "session_id": p["session_id"], "line": p["line_no"],
                     "candidates": [run["candidate"] for run in p["evidence"].get("collector_runs", [])]}
                    for p in members]
        client.blocked = None
        def ask(role, prompt):
            if client.blocked or client.failure:
                return None
            return _chat_json(role, prompt, client, cache, usage, token_limit, stats, "investigation")
        workdir = read_session_cwd(session_files[sid])
        case_id = _entry_case_id(data_dir / "cases" / proj_dir.name, sid, seed["hash"], card.skill, workdir)
        client.case_id = case_id
        case_dir = data_dir / "cases" / proj_dir.name / case_id

        def check_returns(tasks):
            returns = {}
            for key, task in tasks.items():
                found, receipts = search_archive(task["sources"])
                existing = {e["id"] for e in catalog}
                catalog.extend(e for e in found if e["id"] not in existing)
                returns[key] = dict(task, receipts=receipts)
            return returns

        parent, pair = pairs.get(seed["hash"], (None, None))
        joint = common.get(seed["hash"])
        if joint:
            issues, shared, disputes = joint
            if not shared:
                original_catalog = list(catalog)
                targets = [dict(subjects[0], entry=q) for q in issues]
                for target in targets:
                    tasks = disputes[target["entry"]]
                    if tasks:
                        target["returns"] = check_returns(tasks)
                facts = draft_facts(targets, catalog, ask, search_archive, common=True)
                if "stopped" not in facts:
                    facts["audit"] = audit_facts(facts, catalog, ask, search_archive)
                shared.update(original=original_catalog, facts=facts, catalog=catalog)
            elif shared["original"] != catalog:
                stop(dict(stopped="同一入口的证据目录不一致，须重新核对"), group, case_id)
                continue
            facts = dict(shared["facts"])
            returns = {k: v for sub in facts["task"]["subjects"] for k, v in sub.get("returns", {}).items()}
            # 归因会把已生效的用户陈述标为裁决，不能改写其余问题的审核输入。
            catalog = [dict(e) for e in shared["catalog"]]
            if "audit" in facts:
                facts["audit"] = dict(facts["audit"], focus=seed["focus"])
                if returns and "stopped" not in facts["audit"] and set(returns) != set(
                        resolved_return_keys(returns, facts["audit"], catalog)):
                    facts["stopped"] = "共同事实的退回问题尚未核实，暂停关联问题"
        else:
            returns = check_returns(pending_returns(case_dir))
            previous = None
            if returns:
                subjects[0]["returns"] = returns
                previous = json.loads((case_dir / "case.json").read_text()).get("step2")
            facts = draft_facts(subjects, catalog, ask, search_archive, previous, pair=pair)
            if "stopped" not in facts:
                facts["audit"] = audit_facts(facts, catalog, ask, search_archive, previous)
        if "stopped" in facts.get("audit", {}):
            facts["stopped"] = facts["audit"]["stopped"]
        if "stopped" in facts:
            stop(facts, group, case_id, client.blocked or client.failure)
            continue
        seed["evidence"]["followup"] = facts["followup"]
        investigation = investigate_group(group, catalog, fingerprint, client, cache, usage, token_limit,
                                          stats, subjects=subjects, fact_context=facts)
        if "stopped" in investigation:
            stop(dict(investigation, facts=facts) if joint else investigation, group, case_id, client.blocked or client.failure)
            continue
        audit = audit_cause(investigation, facts["audit"], catalog, ask)
        if "stopped" in audit:
            stop(dict(audit, facts=facts, investigation=investigation) if joint else audit, group, case_id, client.blocked or client.failure)
            continue
        investigation["cause_review"] = audit
        investigation["inferred_adjustments"] = []
        investigation["step2"] = facts["audit"]
        by_id = {e["id"]: e for e in catalog}
        def sourced(row):
            item = by_id[row["evidence_id"]]
            return dict(row, timestamp=item.get("ts"), session_id=item.get("session_id"),
                        line=item.get("line_no"), locator=item["locator"], quote=row.get("quote", item["text"]))

        investigation["timeline"] = sorted(map(sourced, facts["answer"]["timeline"]),
                                           key=lambda r: (r["timestamp"] or "", r["locator"]))
        investigation["verdicts"] = [dict(sourced(row), effective={"有效": True, "已取代": False, "未确定": None}[row["state"]])
                                     for row in facts["answer"]["verdicts"]]
        investigation["decision_sources"] = [by_id[i] for i in facts["answer"]["decision_sources"]]
        investigation["entry"] = dict(entries[seed["hash"]]["entry"], project=proj_dir.name)
        investigation.update(entries=[entries[h]["entry"] for h in group["proposal_hashes"]],
                             workdir=workdir, collection_id=card.collection_id, return_tasks=returns,
                             resolved_returns=resolved_return_keys(returns, facts["audit"], catalog))
        if joint and returns:
            investigation["common_returns"] = returns
            returns = {k: t for k, t in returns.items() if t["case_id"] == case_id}
            investigation.update(return_tasks=returns, resolved_returns=list(returns))
        if returns.keys() - set(investigation["resolved_returns"]):
            root = investigation["root_cause"]
            if root["status"] == "located":
                root["status"] = "partial"
            root["missing_evidence"].extend(task["question"] for key, task in returns.items()
                                            if key not in investigation["resolved_returns"])
        if not pair:
            publish_case(group, case_id, investigation, catalog, fingerprint)
            continue
        current = (group, case_id, investigation, catalog, fingerprint)
        if parent not in waiting:
            waiting[parent] = current
            continue
        first = waiting.pop(parent)
        comparison = compare_cases([(first[1], first[2]), (case_id, investigation)], ask)
        for prepared in (first, current):
            other_group, other_id, other, _, _ = prepared
            other["step2"]["comparison"] = comparison
            if "stopped" in comparison:
                stop(dict(stopped=comparison["stopped"], investigation=other), other_group, other_id,
                     client.blocked or client.failure)
            else:
                publish_case(*prepared)

    for group, case_id, investigation, _, _ in waiting.values():
        stop(dict(stopped="另一问题未完成，待跨问题一致性审核", investigation=investigation), group, case_id)

    return cases

def _entry_case_id(project_dir, session_id, entry_hash, skill=None, workdir=None):
    if skill:
        identity = json.dumps([workdir, skill, entry_hash]).encode()
        return hashlib.sha256(identity).hexdigest()[:24]
    for length in range(6, len(entry_hash) + 1):
        case_id = f"{session_id[:8]}-{entry_hash[:length]}"
        path = project_dir / case_id / "case.json"
        if not path.exists():
            return case_id
        previous = json.loads(path.read_text())
        if previous.get("proposal_hashes") == [entry_hash]:
            return case_id
    raise ArchiveError("已有案号与当前入口无法区分")
