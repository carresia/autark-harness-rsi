"""读取事发版本的 skill 规则（FR-D2、CON-5）：会话注入全文 → 部署快照 → git 历史提交。

三个来源都不拿“当前安装目录”冒充历史规则：只有当前文件指纹（tier 3）又没有注入时返回空表，
根因状态由调查校验降级（SPEC CON-5）。子进程一律带超时，失败返回空表，不抛异常。
"""
import re
import subprocess
from pathlib import Path
from typing import List, Optional

from collector.collection import _SECRET, _exclude

_GIT_TIMEOUT = 30
_BASE_DIR_RE = re.compile(r"Base directory for this skill:\s*(\S+)")
# 明确的产物根目录声明，只有一种写法算数：“`.pev/` 是 PEV 家族 skill 共享的根目录”。
# 正文里举例提到一条路径（如 .pev/<轮次>/arch/output/）不算声明。
_ROOT_DECL_RE = re.compile(r"`((?:\.{1,2}/)?[\w.\-]+/)`\s*是[^\n。]{0,60}?根目录")


def _git(install: Path, *args: str) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-C", str(install), *args], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=_GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _injection_doc(inv: dict) -> Optional[dict]:
    payload = inv.get("payload") or {}
    text = payload.get("text") or ""
    if not text:
        return None
    m = _BASE_DIR_RE.search(text)
    path = f"{m.group(1).rstrip('/')}/SKILL.md" if m else "SKILL.md"
    locator = f"{inv.get('session_id')}#L{payload['line_no']}" if payload.get("line_no") \
        else str(inv.get("session_id"))
    return {"path": path, "text": text, "source": "会话注入", "locator": locator,
            "historical": True}


def _skill_dir_in_tree(listing: str, skill: Optional[str]) -> Optional[str]:
    """提交树里含 SKILL.md 的目录即 skill 目录：按安装目录名取；认不出且不止一个时不猜。"""
    dirs = sorted({p[:-len("SKILL.md")].rstrip("/") for p in listing.splitlines()
                   if p == "SKILL.md" or p.endswith("/SKILL.md")})
    if not dirs:
        return None
    named = [d for d in dirs if skill and Path(d).name == skill]
    if named:
        return min(named, key=lambda d: (d.count("/"), d))
    return dirs[0] if len(dirs) == 1 else None


def _git_docs(install: Path, commit: str, skill: Optional[str]) -> List[dict]:
    # ls-tree/show 的路径相对 -C 所在目录；统一从仓库根执行，路径才是仓库相对路径
    top = (_git(install, "rev-parse", "--show-toplevel") or "").strip()
    if not top:
        return []
    repo = Path(top)
    listing = _git(repo, "ls-tree", "-r", "--name-only", commit)
    if listing is None:
        return []
    skill_dir = _skill_dir_in_tree(listing, skill)
    if skill_dir is None or not (repo / skill_dir).resolve().is_relative_to(install.resolve()):
        return []
    prefix = f"{skill_dir}/" if skill_dir else ""
    files = sorted((p for p in listing.splitlines()
                    if p.startswith(prefix) and p.endswith(".md")),
                   key=lambda p: (p != f"{prefix}SKILL.md", p))
    docs = []
    for path in files:
        text = _git(repo, "show", f"{commit}:{path}")
        if text is None or _SECRET.search(text.encode()) or any(_exclude(Path(part)) for part in Path(path).parts):
            continue
        docs.append({"path": path, "text": text, "source": f"git {commit[:12]}",
                     "locator": f"{commit}:{path}", "historical": True})
    return docs


def _release_dir(install: Path, release_id: str, skill: Optional[str]) -> Optional[Path]:
    if not release_id or "/" in release_id or ".." in release_id or not skill:
        return None
    cur = Path(install).expanduser().resolve()
    for d in [cur, *cur.parents]:
        if (d / "releases").is_dir():
            cand = d / "releases" / release_id / skill
            return cand if cand.is_dir() and cand.resolve() == cand else None
    return None


def authorized_install(path, workdirs):
    if not path.is_absolute():
        return None
    try:
        install = path.resolve()
        for wd in workdirs or []:
            root = Path(wd).resolve()
            if (install.is_relative_to(root) and not any(
                    _exclude(part) for part in (install, *install.parents) if part.is_relative_to(root))
                    and not (install / "SKILL.md").is_symlink() and (install / "SKILL.md").is_file()):
                return install
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def current_rules(root: Path):
    """从获准安装目录读取规则。子目录、符号链接和敏感内容遵从采集边界。"""
    for file in sorted(root.rglob("*")):
        if (file.suffix.lower() not in (".md", ".json") or not file.is_file()
                or not file.resolve().is_relative_to(root.resolve())
                or any(_exclude(p) or p.name in {"scripts", "tests"}
                       for p in (file, *file.parents) if p != root and p.is_relative_to(root))):
            continue
        try:
            raw = file.read_bytes()
            if _SECRET.search(raw):
                continue
            text = raw.decode()
        except (OSError, UnicodeError):
            continue
        yield dict(path=str(file), text=text, source="现行规则", locator=str(file), historical=False)


def _release_docs(root: Path, release_id: str, skill: str) -> List[dict]:
    label = f"releases/{release_id}/{skill}"
    docs = []
    for doc in current_rules(root):
        rel = Path(doc["path"]).relative_to(root).as_posix()
        if rel.endswith(".md"):
            docs.append(dict(path=f"{label}/{rel}", text=doc["text"], source="部署快照",
                             locator=f"{label}/{rel}", historical=True))
    return docs


def load_historical_rules(install: Path, invokes: List[dict], fingerprint: dict) -> List[dict]:
    """事发版本 skill 的规则文档，每项 {path, text, source, locator, historical}。

    优先用会话里的 skill 注入全文——它就是当时模型读到的规则。没有注入时：tier 1 读标记
    对应的部署快照 releases/<id>/<skill>，tier 2 用 git 读事发前最后一个提交里的文本，
    tier 3 不读（当前文件指纹说明拿不到历史内容）。任何一步失败都返回空表。
    """
    docs = [d for d in (_injection_doc(inv) for inv in invokes or []) if d]
    if docs:
        return docs
    if install is None:
        return []
    install = Path(install).expanduser()
    tier, value = fingerprint.get("tier"), str(fingerprint.get("value") or "")
    skill = install.name
    if tier == 1:
        root = _release_dir(install, value, skill)
        return _release_docs(root, value, skill) if root else []
    if tier == 2:
        return _git_docs(install, value, skill)
    return []


def declared_artifact_root(override: Optional[str], rules: List[dict]) -> Optional[str]:
    """产物根目录：对象卡 artifacts 非空时优先；否则只认规则文本里明确的“`X/` 是…根目录”。

    解析不出返回 None——此时产物证据缺失，进补证清单，不去猜，也不拿工作目录顶替。
    """
    if override and override.strip():
        return override
    for doc in rules or []:
        m = _ROOT_DECL_RE.search(doc.get("text") or "")
        if m:
            root = m.group(1)
            path = Path(root)
            if path.is_absolute() or ".." in path.parts:
                return None
            return root
    return None
