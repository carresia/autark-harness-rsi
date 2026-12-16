"""按授权工作目录采集。发布指针只引用写完且可复核的批次。"""
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from collector.scope import encode_workdir, _parse_ts


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode()


def _publish(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(_json(record))
    Path(tmp.name).replace(path)


def open_collection(data, pointer, skill):
    key = pointer.get("collection")
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("无效采集版本")
    batch = data / "collections" / key
    if batch.resolve() != data.resolve() / "collections" / key:
        raise ValueError("采集目录越界")
    raw = (batch / "manifest.json").read_bytes()
    if _digest(raw) != pointer.get("digest"):
        raise ValueError("采集清单已改变")
    manifest = json.loads(raw)
    if (skill is not None and manifest["skill"] != skill) or manifest["collection"] != key:
        raise ValueError("采集版本或技能不匹配")
    actual = {}
    for path in batch.rglob("*"):
        if path.is_symlink():
            raise ValueError("快照包含链接")
        if path.is_file() and path != batch / "manifest.json":
            actual[str(path.relative_to(batch))] = _digest(path.read_bytes())
    if actual != manifest["files"]:
        raise ValueError("采集文件缺失、增加或内容不匹配")
    return batch, manifest["workdirs"]


def historical_collections(batch, workdir):
    """从本轮清单沿同一工作目录逐版回查，拒绝跨目录和内容被替换的历史。"""
    cwd = str(Path(workdir).resolve())
    seen = set()
    while True:
        if batch.name in seen:
            raise ValueError("采集历史重复")
        seen.add(batch.name)
        manifest = json.loads((batch / "manifest.json").read_bytes())
        if cwd not in manifest["workdirs"]:
            raise ValueError("当前批次未授权该目录")
        previous = manifest["previous"].get(cwd)
        if not previous:
            return
        digest = manifest.get("previous_digest", {}).get(cwd)
        batch, selected = open_collection(batch.parent.parent, {"collection": previous, "digest": digest}, None)
        if cwd not in selected:
            raise ValueError("历史版本的目录与当前授权不一致")
        yield batch


# 用户原话以 event_msg 为准。response_item 还可能含开发指令和环境上下文。
def _codex_event(row, cwd):
    p = row.get("payload") or {}
    if not isinstance(p, dict):
        return {}
    kind = p.get("type")
    event = dict(timestamp=row.get("timestamp"), cwd=str(cwd), source="codex")
    if row.get("type") == "event_msg" and kind == "user_message":
        return dict(event, type="user", origin={"kind": "human"},
                    message={"role": "user", "content": p.get("message")})
    if row.get("type") != "response_item":
        return event
    role = "assistant"
    if kind == "message" and p.get("role") == "assistant":
        blocks = [dict(type="text", text=b["text"]) for b in p.get("content", [])
                  if isinstance(b, dict) and b.get("type") == "output_text" and "text" in b]
    elif kind in ("function_call", "custom_tool_call"):
        name, args = p.get("name"), p.get("arguments", p.get("input", ""))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"input": args}
        if not isinstance(args, dict):
            args = {"input": args}
        if name in ("exec_command", "shell_command") and isinstance(args.get("cmd", args.get("command")), str):
            name, args = "Bash", dict(args, command=args.get("cmd", args.get("command")))
        blocks = [dict(type="tool_use", name=name, id=p.get("call_id"), input=args)]
    elif kind in ("function_call_output", "custom_tool_call_output"):
        role = "user"
        output = p.get("output")
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        header = text.split("Output:", 1)[0]
        status = re.search(r"(?m)^Process exited with code (-?\d+)\s*$", header)
        running = re.search(r"(?m)^Process running with session ID ", header)
        code = int(status[1]) if status and not running else None
        try:
            structured = json.loads(text)
        except ValueError:
            structured = None
        if isinstance(structured, dict) and isinstance(structured.get("metadata"), dict):
            value = structured["metadata"].get("exit_code")
            if type(value) is int:
                code = value
        if code is None:
            blocks = [dict(type="unverified_result", tool_use_id=p.get("call_id"), content=text,
                           execution_status="running" if running else "unknown")]
        else:
            blocks = [dict(type="tool_result", tool_use_id=p.get("call_id"), content=text,
                           is_error=code != 0, exit_code=code)]
    else:
        return event
    return dict(event, type=role, message=dict(role=role, content=blocks))


_SECRET = re.compile(rb"(?i)(?:\b(?:api[_-]?key|access[_-]?token|password|secret[_-]?key)[\"']?\s*[:=]\s*[\"']?[^\s\"']+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[a-z0-9_-]{16,}|\bbearer\s+[a-z0-9._-]{10,})")
_EXCLUDED = {".data", ".git", ".ssh", ".aws", ".venv", "node_modules", "__pycache__", "config.yaml",
             "credentials", "credentials.json", "auth.json", "acceptance", "oracle", "holdout", "grading"}
_TEXT = {".md", ".json", ".txt", ".yaml", ".yml", ".csv", ".xml", ".html", ".toml",
         ".py", ".js", ".ts", ".sql", ".sh", ".rst"}


def _exclude(path):
    name = path.name.lower()
    return (path.is_symlink() or name in _EXCLUDED or name.startswith(".env")
            or name.endswith((".pem", ".key", ".p12")) or any(
                x in name for x in ("blind-notes", "blind-key", "oracle", "标准答案", "评分表")))


def _session(path, workdir, source, cutoff, gaps, inherited=False):
    # 保留原始行号。目录切换后不再继承前一目录的授权。
    active = inherited
    found = False
    rows, stamps = [], []
    codex_users, fallback = set(), []
    for n, raw in enumerate(path.read_bytes().splitlines(), 1):
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            rows.append(b"{}")
            if active:
                gaps.append(dict(file=path.name, line=n, reason="invalid_row"))
            continue
        cwd = obj.get("cwd")
        if source == "codex" and obj.get("type") in ("session_meta", "turn_context"):
            p = obj.get("payload")
            if not isinstance(p, dict):
                active = False
                rows.append(b"{}")
                continue
            cwd = p.get("cwd")
        if cwd is not None:
            active = isinstance(cwd, str) and Path(cwd).is_absolute() and Path(cwd).resolve() == workdir
        if not active:
            rows.append(b"{}")
            continue
        found = True
        stamp = _parse_ts(str(obj.get("timestamp", "")))
        if stamp and stamp.tzinfo:
            stamps.append(stamp)
        if source == "codex":
            p = obj.get("payload")
            if isinstance(p, dict) and obj.get("type") == "response_item" and p.get("role") == "user":
                text = "\n".join(b["text"] for b in p.get("content") or [] if isinstance(b, dict)
                                 and b.get("type") == "input_text" and isinstance(b.get("text"), str))
                if text and not text.lstrip().startswith(("<", "# AGENTS.md")):
                    fallback.append((n, text, obj.get("timestamp")))
            obj = _codex_event(obj, workdir)
            if obj.get("origin") and isinstance(obj["message"]["content"], str):
                codex_users.add(obj["message"]["content"])
            raw = _json(obj)
        elif cwd and cwd != str(workdir):
            raw = _json(dict(obj, cwd=str(workdir)))
        if _SECRET.search(raw):
            gaps.append(dict(file=path.name, line=n, reason="sensitive_row"))
            raw = b"{}"
        rows.append(raw)
    for n, text, ts in fallback:
        if text not in codex_users and not _SECRET.search(text.encode()):
            rows[n - 1] = _json(dict(type="user", cwd=str(workdir), source="codex", timestamp=ts,
                                     origin={"kind": "human"}, message=dict(role="user", content=text)))
    if not found:
        return None
    if cutoff and stamps and max(stamps) < cutoff:
        gaps.append(dict(file=path.name, reason="outside_time_range"))
        return None
    return b"\n".join(rows) + b"\n"


def _walk_error(error):
    raise error


def collect(data, skill, workdirs, projects, codex, cutoff, declared):
    key = uuid4().hex
    batch = data / "collections" / key
    if batch.resolve() != data.resolve() / "collections" / key or (data / "collect-scope").is_symlink():
        raise ValueError("采集目标越界")
    batch.mkdir(parents=True)
    files, gaps, sources, previous, changes = {}, [], {}, {}, {}
    manifest = dict(collection=key, skill=skill, workdirs=list(map(str, workdirs)), files=files,
                    gaps=gaps, sources=sources, previous=previous, previous_digest={}, changes=changes,
                    since=cutoff.isoformat() if cutoff else None)
    changed = skipped = written = 0
    for wd in workdirs:
        if not wd.name or wd.is_relative_to(data.resolve()):
            raise ValueError("工作目录不能是根目录或运行目录")
        prior = None
        # 历史按规范目录匹配，不以同名文件夹或技能名推断归属。
        for record in sorted((data / "collections").glob("*/manifest.json"),
                             key=lambda p: p.stat().st_mtime_ns, reverse=True):
            if record.is_symlink() or record.parent.is_symlink():
                continue
            old = json.loads(record.read_bytes())
            if str(wd) in old["workdirs"]:
                prior = record.parent
                previous[str(wd)] = prior.name
                manifest["previous_digest"][str(wd)] = _digest(record.read_bytes())
                break

        def save(relative, content):
            dest = batch / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            digest = _digest(content)
            if str(relative) in files:
                raise ValueError(f"重复来源标识：{relative}")
            files[str(relative)] = digest
            if prior and old["files"].get(str(relative)) == digest and (prior / relative).is_file():
                if _digest((prior / relative).read_bytes()) != digest:
                    raise ValueError(f"历史版本内容改变：{relative}")
                dest.write_bytes(content)
                return 0
            changes[str(relative)] = "modified" if prior and str(relative) in old["files"] else "added"
            dest.write_bytes(content)
            return len(content)

        archive = Path("archive") / wd.name
        (batch / archive).mkdir(parents=True)
        count = 0
        for source, root in [("claude", projects / encode_workdir(wd)), ("codex", codex)]:
            if root.is_symlink() or not root.is_dir():
                gaps.append(dict(workdir=str(wd), source=source, reason="source_unavailable"))
                continue
            for path in sorted(root.glob("*.jsonl" if source == "claude" else "**/*.jsonl")):
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                    continue
                content = _session(path, wd, source, cutoff, gaps)
                if not content:
                    continue
                sid = path.stem if source == "claude" else "codex-" + path.stem
                relative = archive / (sid + ".jsonl")
                size = save(relative, content)
                sources[str(relative)] = dict(source=source, file=path.name)
                changed += bool(size)
                skipped += not size
                written += size
                count += 1
                nested = path.parent / sid
                if source == "claude" and nested.is_dir() and not nested.is_symlink():
                    for sub in sorted(nested.rglob("*.jsonl")):
                        if sub.is_symlink() or not sub.resolve().is_relative_to(nested.resolve()):
                            continue
                        payload = _session(sub, wd, source, None, gaps, inherited=True)
                        if payload:
                            written += save(archive / sid / sub.relative_to(nested), payload)
        print(f"收集 {wd.name}: 范围内 {count} 会话")
        nfiles = 0
        if not wd.is_dir():
            gaps.append(dict(workdir=str(wd), reason="workdir_unavailable"))
        for base, dirs, names in os.walk(wd, onerror=_walk_error) if wd.is_dir() else []:
            folder = Path(base)
            dirs[:] = [d for d in dirs if not _exclude(folder / d)
                       and (folder / d).resolve() not in {data.resolve(), projects.resolve(), codex.resolve()}]
            for name in names:
                path = folder / name
                if _exclude(path) or path.suffix.lower() not in _TEXT or not path.is_file():
                    continue
                rel = path.relative_to(wd)
                content = path.read_bytes()
                if _SECRET.search(content):
                    gaps.append(dict(workdir=str(wd), file=str(rel), reason="sensitive_file"))
                    continue
                try:
                    content.decode("utf-8")
                except UnicodeError:
                    gaps.append(dict(workdir=str(wd), file=str(rel), reason="unreadable_text"))
                    continue
                save(Path("artifacts") / wd.name / rel, content)
                nfiles += 1
        if prior:
            for path in old["files"].keys() - files.keys():
                if Path(path).parts[:2] == ("artifacts", wd.name):
                    original = wd.joinpath(*Path(path).parts[2:])
                    changes[path] = "deleted" if wd.is_dir() and not original.exists() and not original.is_symlink() else "unknown"
                elif Path(path).parts[:2] == ("archive", wd.name):
                    changes[path] = "unavailable"
        hint = "卡未声明产物目录" if not declared else declared
        if declared and not (wd / declared).is_dir():
            hint += " 跳过: 不存在"
        print(f"产物快照 {wd.name}: {hint}，自动发现 {nfiles} 文件")
    manifest["collected_at"] = datetime.now(timezone.utc).isoformat()
    _publish(batch / "manifest.json", manifest)
    _publish(data / "collect-scope" / f"{skill}.json", dict(collection=key, digest=_digest(_json(manifest))))
    print(f"新增 {changed} 会话 / {written} 字节、跳过 {skipped}")
    print(f"采集清单 → {batch / 'manifest.json'}，缺口或排除 {len(gaps)} 项")
