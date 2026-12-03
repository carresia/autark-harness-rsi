"""产物目录快照：整树复制，刷新式（快照是收集时刻状态）—— FR-C6。"""
import shutil
from pathlib import Path


def snapshot_artifacts(workdir: Path, artifacts_root: str, dest_root: Path) -> str:
    src = Path(workdir) / artifacts_root
    if not src.is_dir():
        return "跳过: 不存在"
    # 保留 artifacts 根目录名（.pev），与客户仓内相对路径一致，P1 提取零换算
    dest = Path(dest_root) / Path(workdir).name / artifacts_root
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    n = sum(1 for f in dest.rglob("*") if f.is_file())
    return f"ok: {n} 文件"
