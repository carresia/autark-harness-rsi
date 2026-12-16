"""产物目录快照：整树复制，刷新式（快照是收集时刻状态）—— FR-C6。"""
import shutil
from pathlib import Path


class SnapshotError(Exception):
    pass


def snapshot_artifacts(workdir: Path, artifacts_root: str, dest_root: Path) -> str:
    src = Path(workdir) / artifacts_root
    if Path(artifacts_root).is_absolute() or ".." in Path(artifacts_root).parts or not Path(artifacts_root).parts:
        raise SnapshotError("快照源须为工作目录内的子目录")
    if not src.resolve().is_relative_to(Path(workdir).resolve()) or src.is_symlink():
        raise SnapshotError("快照源越界或为链接")
    if not src.is_dir():
        return "跳过: 不存在"
    # 保留 artifacts 根目录名（.pev），与客户仓内相对路径一致，P1 提取零换算
    dest = Path(dest_root) / Path(workdir).name / artifacts_root
    # 防御：绝不在数据根之外做 rmtree（artifacts 为绝对路径时 dest 会被整体替换成源本身）
    if not dest.resolve().is_relative_to(Path(dest_root).resolve()):
        raise SnapshotError(f"快照目标越界，拒绝删除/写入: {dest}")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=lambda base, names: [n for n in names if (Path(base) / n).is_symlink()])
    n = sum(1 for f in dest.rglob("*") if f.is_file())
    return f"ok: {n} 文件"
