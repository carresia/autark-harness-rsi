"""增量原样归档：文件级三态（新增/追加/跳过），不可变 —— FR-C3/C4。"""
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple


class ArchiveError(Exception):
    pass


@dataclass
class WorkdirStats:
    new_sessions: int = 0
    appended_sessions: int = 0
    skipped_sessions: int = 0
    bytes_written: int = 0


def archive_file(src: Path, dst: Path) -> Tuple[str, int]:
    src_bytes = src.read_bytes()
    if dst.exists():
        dst_bytes = dst.read_bytes()
        if dst_bytes == src_bytes:
            return ("skipped", 0)
        if src_bytes.startswith(dst_bytes):
            with open(dst, "ab") as f:
                f.write(src_bytes[len(dst_bytes):])
            return ("appended", len(src_bytes) - len(dst_bytes))
        raise ArchiveError(
            f"归档与源不一致且非前缀，拒绝改写: dst={dst} src={src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src_bytes)
    return ("new", len(src_bytes))


def archive_workdir(projects_root: Path, workdir: Path, archive_root: Path,
                    sessions: List[Path]) -> WorkdirStats:
    stats = WorkdirStats()
    dest_dir = Path(archive_root) / Path(workdir).name
    for session in sessions:
        if session.is_symlink() or not session.resolve().is_relative_to(Path(projects_root).resolve()):
            raise ArchiveError("归档来源越界或为链接")
        sid = session.stem
        status, nbytes = archive_file(session, dest_dir / f"{sid}.jsonl")
        if status == "new":
            stats.new_sessions += 1
        elif status == "appended":
            stats.appended_sessions += 1
        else:
            stats.skipped_sessions += 1
        stats.bytes_written += nbytes
        sid_dir = session.parent / sid
        if sid_dir.is_dir() and not sid_dir.is_symlink():
            for f in sorted(sid_dir.rglob("*")):
                if f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(sid_dir.resolve()):
                    rel = f.relative_to(sid_dir)
                    _, n = archive_file(f, dest_dir / sid / rel)
                    stats.bytes_written += n
    return stats
