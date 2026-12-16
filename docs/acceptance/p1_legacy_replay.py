"""离线复算 12 月 16 日空行压缩前的提示。只在回放期间恢复旧证据格式。"""
from unittest.mock import patch

from collector import production_report as report
from p1_review_replay import replay


def legacy_view(evidence, *, templates=False):
    rows = report._model_evidence(evidence, templates=templates)
    if templates:
        return dict(evidence=rows)
    view = dict(evidence=[])
    for row in rows:
        if row.get("kind") == "search_context" and row.get("record") == {}:
            view.setdefault("空记录", []).append([row["证据编号"], row["id"], row["locator"],
                                                  row.get("project"), row.get("collection_id")])
        else:
            view["evidence"].append(row)
    return view


if __name__ == "__main__":
    writer = report._writer_task

    def legacy_writer(*args, **kwargs):
        with patch.object(report, "_GAP_GUIDE", ""):
            return writer(*args, **kwargs)

    def legacy_identity(row):
        return row.get("session_id"), row.get("line_no"), row.get("collection_id")

    check = report._check_execution

    def old_execution(claim, cited, references, issues):
        check(claim, [r for r in cited if r.get("kind") != "search_context"], references, issues)

    def old_review(context, items, ask, role, fetch):
        return report.review_items(context, items, ask, "legacy-review", fetch)

    with patch.object(report, "_check_execution", old_execution), patch(
            "p1_review_replay.review_items", old_review), patch.object(report, "_source_identity", legacy_identity), patch.object(
            report, "_evidence_view", legacy_view), patch.object(
            report, "_GAP_GUIDE", "空记录按[证据编号,id,定位,项目,版本]列出，原文为 {}，不能证明未发生。"), patch.object(
            report, "_writer_task", legacy_writer), patch("p1_review_replay._writer_task", legacy_writer):
        replay()
