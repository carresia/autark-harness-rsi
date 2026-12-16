"""保留每次调查的入口处置和交付结果，独立于历史案卷。"""
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4


def begin(data, card):
    run = data / "runs" / uuid4().hex
    run.mkdir(parents=True, mode=0o700)
    collection = getattr(card, "collection_id", None)
    gaps = []
    if collection:
        manifest = data / "collections" / collection / "manifest.json"
        gaps = json.loads(manifest.read_text())["gaps"]
    batch = dict(id=run.name, started=datetime.now().astimezone().isoformat(),
                skill=card.skill, workdirs=list(map(str, card.workdirs)), collection=collection,
                gaps=gaps, entries=[], status="调查中")
    (run / "result.json").write_text(json.dumps(batch, ensure_ascii=False, indent=2))
    with NamedTemporaryFile(mode="w", dir=data, delete=False) as f:
        f.write(f"# {card.skill} · 尚无本批结论\n\n启动于 {batch['started']}。"
                f"若进程已中断，请检查[运行记录](runs/{run.name}/result.json)。\n")
    Path(f.name).replace(data / "latest.md")
    return batch


def publish(data, batch, cases, eligible):
    rows = batch["entries"]
    counts = Counter(row["status"] for row in rows)
    batch["counts"] = dict(counts)
    batch["reports"] = len(cases)
    batch["eligible"] = len({(c["project"], c["case_id"]) for c in cases} &
                            {(c["project"], c["case_id"]) for c in eligible})
    allowed = {(c["project"], c["case_id"]) for c in eligible}
    for row in rows:
        if row.get("case_id"):
            row["p2_eligible"] = (row["project"], row["case_id"]) in allowed
    if not rows:
        status = "没有可分析的发言"
    elif counts["停止"] or counts["待查"] or batch.get("failure"):
        status = "调查未完成"
    elif batch["gaps"]:
        status = "采集覆盖有限，需核对缺口"
    elif cases:
        status = "已生成报告"
    else:
        status = "未发现需立案的问题"
    batch.update(status=status, ended=datetime.now().astimezone().isoformat())
    run = data / "runs" / batch["id"]
    (run / "result.json").write_text(json.dumps(batch, ensure_ascii=False, indent=2))
    lines = [f"# {batch['skill']} · {status}", "", f"批次 {run.name} · {batch['ended']}",
             "", f"本批 {len(rows)} 条入口记录，交付 {len(cases)} 份报告，符合 P2 条件 {batch['eligible']} 份。",
             "", " · ".join(f"{key} {n}" for key, n in counts.items()), ""]
    if "requests" in batch:
        lines.append(f"模型请求 {batch['requests']} 次，已结算 {batch['tokens']} token"
                     + ("，另有一笔用量未知。" if batch["unknown_usage"] else "。"))
    if batch.get("failure"):
        lines.append("本批调用停止　" + batch["failure"])
    for gap in batch["gaps"]:
        lines.append(f"- 采集缺口　{gap}")
    for row in rows:
        entry = row["entry"]
        lines += ["", f"## {row['status']} · {entry['session_id']} 第 {entry['line_no']} 行",
                  "", *("> " + line for line in entry["text"].splitlines()), "",
                  row.get("reason") or "请核对本批依据。"]
        if entry.get("focus"):
            lines.append("本案调查范围　" + entry["focus"])
        if row.get("common_page"):
            lines.append(f"[共同事实调查](common-facts/{row['common_page']}.md)")
        if row.get("report"):
            lines.append("P2 可收件" if row["p2_eligible"] else "P2 暂停收件，详见问题总目录")
            lines.append(f"[查看报告]({row['report']})")
        if row["status"] in ("停止", "待查"):
            lines.append("请核对上述缺口或额度，补齐后重新调查。")
    lines += ["", f"[本批记录](runs/{run.name}/result.json) · [全部历史案件](cases/index.md)"]
    with NamedTemporaryFile(mode="w", dir=data, delete=False) as f:
        f.write("\n".join(lines) + "\n")
    Path(f.name).replace(data / "latest.md")
    print(f"本次调查 → {data / 'latest.md'}（{status}）")
