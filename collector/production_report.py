"""生产调查的时间线、六问和定向补查。"""
import copy
import json
import re

from .evidence_collection import new_searches, search_key
from .step2 import (COORDINATE_INSTRUCTION, CURRENT_VERSION, coordinate, coordinate_schema,
                    questions_for, replay_coordinate)


def _numbered(item, index):
    number = f"E{index}"
    lines = len(item["text"].splitlines())
    return dict(item, 证据编号=number, 可选引用=coordinate(number, None, 1 if lines else None, lines or None))


def _normalize_answer(answer, evidence):
    # 仅转换能唯一定位的表示形式。原文、行段和取代关系仍由预检核实。
    ids = {e["证据编号"]: e["id"] for e in evidence}

    # 同一条用户消息可能同时作为入口和裁决收录。只在唯一、逐字相同的情况下关联。
    verdict_ids = {}
    for entry in evidence:
        if entry.get("kind") != "entry" or not entry.get("session_id") or not entry.get("line_no"):
            continue
        matches = [e["id"] for e in evidence if e.get("kind") in ("user_statement", "user_verdict")
                   and all(e.get(k) == entry[k] for k in ("session_id", "line_no", "text"))]
        if len(matches) == 1:
            verdict_ids[entry["id"]] = matches[0]

    def original(value, verdict=False):
        if not isinstance(value, str):
            return value
        eid = ids.get(value, value)
        return verdict_ids.get(eid, eid) if verdict else eid

    for key in ("timeline", "verdicts"):
        for row in answer[key]:
            if isinstance(row, dict):
                row["evidence_id"] = original(row.get("evidence_id"), key == "verdicts")
                if key == "verdicts":
                    row["superseded_by"] = original(row.get("superseded_by"), True)
    for row in answer["verdicts"]:
        if isinstance(row, dict):
            row["decision_id"] = _version({k: row.get(k) for k in ("evidence_id", "change", "requirement", "quote")})
    answer["decision_sources"] = [original(v) for v in answer["decision_sources"]]
    for claims in answer["answers"].values():
        if not isinstance(claims, list):
            continue
        for claim in claims:
            refs = claim.get("引用") if isinstance(claim, dict) else None
            if not isinstance(refs, list):
                continue
            for i, ref in enumerate(refs):
                if isinstance(ref, str) and re.fullmatch(r"E[1-9]\d*#L[1-9]\d*(?:-L[1-9]\d*)?", ref):
                    refs[i] = replay_coordinate(ref.replace("#", " "))
                elif isinstance(ref, dict) and "起始行" in ref and "结束行" in ref:
                    if "coordinate_id" in ref and "证据编号" not in ref:
                        ref["证据编号"] = ref.pop("coordinate_id")
                    ref.setdefault("原会话消息行", None)


def _shared_prompt(task, entries):
    view = _writer_task(task)
    view["subjects"] = [dict(task["subjects"][0], entry=entry) for entry in entries]
    view["instruction"] += (
        "本次有两个独立问题，共用同一份原始证据。按 answer_template 作答，每份只回答对应入口。"
        "顶层只返回 drafts 数组。每份回答的 entry_answers 必须用对应的完整 entry 作为 question，"
        "不要引用另一入口的问题。共享事实须一致，分别列出各自所需的补查。")
    template = view.pop("answer_template")
    view["answer_template"] = {"drafts": [
        dict(template, entry_answers=[dict(template["entry_answers"][0], question=entry)]) for entry in entries]}
    return json.dumps(view, ensure_ascii=False)


def _separate_drafts(response, entries):
    # 不以数组顺序推断归属。重复、缺失或混入另一问题时只重取受影响的初稿。
    drafts = response.get("drafts") if isinstance(response, dict) else None
    result = {}
    for draft in drafts if isinstance(drafts, list) else []:
        rows = draft.get("entry_answers") if isinstance(draft, dict) else None
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            continue
        for entry in entries:
            if all(r.get("question") == entry for r in rows):
                result[entry] = None if entry in result else draft
    return result


# 硬删除回放中 39171b 有五轮补查。共同调查把相同上限用于撰写和审核的合计。
_COMMON_SEARCH_LIMIT = 5


def _begin_search(followup, queries):
    if followup.get("rounds", 0) >= _COMMON_SEARCH_LIMIT:
        followup["pending_searches"] = queries
        followup["stopped"] = "共同调查补查轮次达到上限，仍有未查请求"
        return False
    followup["rounds"] = followup.get("rounds", 0) + 1
    return True


def draft_facts(subjects, catalog, ask, search_archive, previous=None, *, pair=None, common=False):
    questions = questions_for(CURRENT_VERSION)
    evidence = [_numbered(item, i) for i, item in enumerate(catalog, 1)]
    task = {
        "instruction": "联合撰写时间线、用户裁决和六问，只返回一个 JSON 对象。只调查事实和具体缺口。"
                       "所有证据编号均填 evidence 中的“证据编号”（如 E1），代码负责映射原 id。"
                       "timeline 每项给 evidence_id、actor、action；verdicts 每项给 evidence_id、"
                       "change、requirement、quote（该项用户逐字原话）、state（有效、已取代、未确定）、superseded_by（已取代时给后来的证据编号，其他填 null）。同一原话有多项要求时逐项判断，后续未交代的要求保留不确定性；decision_sources 列出具体决定的证据编号。"
                       "entry_answers 逐一覆盖 subjects 每条入口的每个关键疑问。相同原话分开列出。每项给 question（逐字摘自用户原话，歧义时给完整原话）、"
                       "claims（引用 answers 内的位置，格式为 [问题名, 序号]，序号从 0 开始）。冲突须解决或在主张中明确说明。answers 的键为六问名称，每问逐条给 判断、引用、性质（事实或具体缺口）。"
                       "每条判断用 execution_stage 区分意图、尝试、成功、内容变更或无关。成功和内容变更须在 execution_evidence 列出本条引用中的成功回执编号。内容变更另列 changed_artifacts 精确路径并引用写入正文或差异。其他阶段省略这两个字段。"
                       + COORDINATE_INSTRUCTION +
                       "复制对应证据的可选引用对象，按实际依据缩小行段。不要写字符串坐标。正文从第 1 行起算。"
                       "裁决及取代者仅选 user_statement 或 user_verdict。每条许可逐一对应具体改动与轮次，分开核实用户授权和实际执行。后来的同意不能追认此前已获授权。缺口解释查过什么、缺什么、影响什么。"
                       "searches 列出尚可查实的疑问，每项给 scope、purpose、terms 或 regex，"
                       "若入口带 returns，对每个退回编号在 resolved_returns 给出布尔值；仅在新原文解决对应冲突时填 true。"
                       "session 查询必填 session_id，可选 start_line 和 end_line。范围为 requirements、artifacts、reviews、skill、session、sessions。artifacts、session、sessions、reviews 可加 history=true 检索获准的历史采集版本。快照只证明采集时内容，不能直接当作事发版本。",
        "subjects": subjects, "questions": questions, "coordinate_schema": coordinate_schema(),
        "evidence": evidence,
    }
    if evidence:
        task["answer_template"] = {
            "timeline": [{"evidence_id": "E1", "actor": "执行者", "action": "动作"}],
            "verdicts": [{"evidence_id": "E1", "change": "所涉改动", "requirement": "单项要求",
                          "quote": "用户逐字原话", "state": "有效", "superseded_by": None}],
            "decision_sources": ["E1"],
            "answers": {q: [{"判断": "单条可核实的判断", "性质": "事实", "execution_stage": "无关", "引用": [evidence[0]["可选引用"]]}]
                        for q in questions},
            "entry_answers": [{"question": "逐字摘自入口", "claims": [[next(iter(questions)), 0]]}],
            "searches": [],
        }
        task["change_fields"] = {"execution_stage": "内容变更", "execution_evidence": ["E1"], "changed_artifacts": ["实际文件路径"]}
        task["instruction"] += "按 answer_template 的结构填写。示例编号和行段仅示意格式，逐条选取真实依据。"
    if common:
        entries = [s["entry"] for s in subjects]
        if (len(entries) < 2 or not all(isinstance(entry, str) and entry.strip() for entry in entries)
                or len(set(entries)) != len(entries) or not subjects[0].get("session_id")
                or type(subjects[0].get("line")) is not int or subjects[0]["line"] <= 0 or
                len({(s.get("session_id"), s.get("line")) for s in subjects}) != 1 or pair):
            return {"stopped": "共同调查要求同一入口拆出的不同问题", "task": task}
        task["common_questions"] = entries
        task["instruction"] += (
            "本次只写一份共同时间线、裁决和六问。每个入口只填一条 entry_answers，question 用完整入口，"
            "claims 列全该问题所有结论、必要前提和具体缺口，可共用同一判断。不要附带无关问题的判断。"
            "对照各问题中同一决定的时间、对象和适用范围，区分重申与改变。"
            "合并提出能改变结论的补查，逐项说明目的。收到回执后处理其影响，已有结论或明确缺口时 searches 填空数组。")
        if evidence:
            task["answer_template"]["entry_answers"] = [
                {"question": entry, "claims": [[next(iter(questions)), 0]]} for entry in entries]
    if previous:
        task["previous_answer"] = previous["answer"]
        task["instruction"] += ("针对退回问题保留无关事实原文和位置。affected_paths 必须列出受冲突影响的"
                                "全部原主张和依赖项，即使原文没有改动也列出。")
    def complete(answer):
        return (isinstance(answer, dict) and isinstance(answer.get("answers"), dict)
                and set(answer["answers"]) == set(questions)
                and all(isinstance(rows, list) for rows in answer["answers"].values())
                and all(isinstance(answer.get(key), list)
                        for key in ("timeline", "verdicts", "decision_sources", "searches", "entry_answers")))

    known = {e["id"] for e in catalog}
    queried = set()
    found = []
    followup = {"requests": [], "results": [], "added_evidence_ids": [], "reason": ""}
    if common:
        for subject in subjects:
            for task_return in subject.get("returns", {}).values():
                followup["results"].extend(task_return["receipts"])
    while True:
        prompt = json.dumps(_writer_task(task), ensure_ascii=False)
        answer = None
        if pair:
            entries, shared = pair
            joint = _shared_prompt(task, entries)
            key = _version(joint)
            if not shared:
                shared[key] = _separate_drafts(ask("facts-shared", joint), entries)
            answer = shared.get(key, {}).get(subjects[0]["entry"])
            followup["shared_draft"] = {"prompt_hash": key, "used": complete(answer)}
            pair = None
        if not complete(answer):
            answer = ask("facts", prompt)
        if not complete(answer):
            answer = ask("facts", prompt + "\n上一份回答缺少完整结构，请重交。")
        if not complete(answer):
            return {"stopped": "联合撰写未收到完整回答或模型额度已耗尽", "task": task, "followup": followup}
        # 缓存保留原回包。编号转换只作用于本案副本。
        answer = copy.deepcopy(answer)
        _normalize_answer(answer, evidence)
        searches = new_searches(answer["searches"], queried)
        if common and answer["searches"] and not searches:
            return {"stopped": "仍要求重复补查，未解决的问题不能放行", "task": task,
                    "answer": answer, "followup": followup, "found": found}
        if not searches:
            break
        if common and not _begin_search(followup, answer["searches"]):
            return {"stopped": followup["stopped"], "task": task, "answer": answer,
                    "followup": followup, "found": found}
        results, receipts = search_archive(searches)
        followup["requests"].extend(answer["searches"] if common else searches)
        followup["results"].extend(receipts)
        followup["reason"] = answer.get("reason", "")
        before = len(known)
        for e in results:
            if e["id"] not in known:
                known.add(e["id"])
                found.append(e)
                catalog.append(e)
                evidence.append(_numbered(e, len(evidence) + 1))
                followup["added_evidence_ids"].append(e["id"])
        if common and not receipts:
            return {"stopped": "补查未取得回执", "task": task, "answer": answer,
                    "followup": followup, "found": found}
        if not common and len(known) == before:
            break
        if "search_results" not in task:
            task["instruction"] += "根据补查回执和新增原文补答受影响的判断。保留无关内容，不要重复已完成的查询。"
        task["search_results"] = followup
        task["previous_answer"] = answer
    return {"task": task, "answer": answer, "found": found, "followup": followup}


def _version(value):
    import hashlib
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _fact_version(answer, evidence, receipts, common_questions=None):
    if common_questions is not None:
        return _version([common_questions, answer, evidence, receipts])
    # 无补查的案卷沿用原版本。零命中和不可读的范围也会改变缺口依据。
    return _version([answer, evidence, receipts] if receipts else [answer, evidence])


def _check_execution(claim, cited, references, issues):
    stage = claim.get("execution_stage")
    if stage is None and claim.get("性质") == "具体缺口":
        stage = "无关"
    if stage not in ("无关", "意图", "尝试", "成功", "内容变更"):
        issues.append("执行阶段无效")
    if stage not in ("成功", "内容变更"):
        if {"execution_evidence", "changed_artifacts"}.intersection(claim):
            issues.append("执行依据与执行阶段不符")
        return
    if stage == "成功" and "changed_artifacts" in claim:
        issues.append("声称产物变化须逐一核实变更内容")
    proven = {}
    lines = {}
    for ref in references:
        lines.setdefault(ref["evidence_id"], set()).update(r["number"] for r in ref["lines"])
    for e in cited:
        if e.get("source") != "归档会话" or not e.get("tool_use_id") or not e.get("session_id"):
            continue
        if e.get("kind") == "generation_action":
            result = e.get("result")
            if (not isinstance(result, dict) or result.get("is_error") is not False
                    or type(result.get("line_no")) is not int or type(e.get("line_no")) is not int
                    or result["line_no"] <= e["line_no"]):
                continue
            receipt_line = len(e["text"].split("\n")) - str(result.get("text") or "").count("\n")
            if receipt_line not in lines.get(e["证据编号"], set()):
                continue
            inp = e.get("input") or {}
            paths = [path for path in e.get("proven_paths", []) if path == inp.get("file_path")
                     and any(field in inp for field in ("content", "new_string", "edits"))]
        elif e.get("kind") in ("script_result", "write_result") and e.get("is_error") is False:
            calls = [c for c in cited if c.get("kind") in ("script", "write")
                     and c.get("session_id") == e["session_id"] and c.get("tool_use_id") == e["tool_use_id"]
                     and type(c.get("line_no")) is int and type(e.get("line_no")) is int
                     and all(c.get(k) == e.get(k) for k in ("project", "collection_id"))
                     and c["line_no"] < e["line_no"] and e.get("call_locator")
                     and c["locator"].split("/", 2)[:2] == e["call_locator"].split("/", 2)[:2]]
            if not calls:
                continue
            paths = [c.get("path") for c in calls if c.get("kind") == "write" and c.get("field") != "file_path"]
        else:
            continue
        proven[e["证据编号"]] = paths
    # 补查的整行原文没有顶层调用编号。只在本条判断实际引用的原文内配对。
    calls, receipts = {}, {}
    for item in cited:
        if (item.get("kind") != "search_context" or item.get("source") != "归档会话"
                or not item.get("session_id") or type(item.get("line_no")) is not int
                or lines.get(item["证据编号"]) != {1} or len(item["text"].splitlines()) != 1):
            continue
        try:
            record = json.loads(item["text"])
            role = record["type"]
            message = record["message"]
            blocks = message["content"]
            if (message["role"] != role or not isinstance(blocks, list)
                    or (role == "user" and len(blocks) != 1)):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if role == "assistant" and block.get("type") == "tool_use":
                store, call_id = calls, block.get("id")
            elif role == "user" and block.get("type") == "tool_result":
                store, call_id = receipts, block.get("tool_use_id")
            else:
                continue
            if not isinstance(call_id, str) or not call_id.strip():
                continue
            key = (item.get("project"), item.get("collection_id"), item["session_id"], call_id)
            store.setdefault(key, []).append((item, block))
    for key, results in receipts.items():
        if len(calls.get(key, [])) != 1 or len(results) != 1:
            continue
        before, call = calls[key][0]
        after, result = results[0]
        inp = call.get("input")
        if (before["line_no"] >= after["line_no"] or not isinstance(inp, dict)
                or not call.get("name") or result.get("is_error", False) is not False):
            continue
        path = inp.get("file_path")
        body = result.get("content")
        paths = []
        if call["name"] == "Bash":
            # 命令成功不证明命令中出现的文件被修改。
            if not isinstance(inp.get("command"), str) or not inp["command"].strip() or result.get("is_error") is not False:
                continue
        elif isinstance(path, str) and path.strip() and isinstance(body, str):
            if call["name"] == "Write" and isinstance(inp.get("content"), str) and inp["content"]:
                expected = f"File created successfully at: {path}"
            elif (call["name"] == "Edit" and isinstance(inp.get("old_string"), str)
                  and isinstance(inp.get("new_string"), str) and inp["old_string"] != inp["new_string"]):
                expected = f"The file {path} has been updated successfully."
            else:
                continue
            if body not in (expected, expected + " (file state is current in your context — no need to Read it back)"):
                continue
            paths.append(path)
        else:
            continue
        proven[after["证据编号"]] = paths
    ids = claim.get("execution_evidence")
    if isinstance(ids, list):
        normalized = []
        for value in ids:
            match = re.fullmatch(r"(E[1-9]\d*)#L([1-9]\d*)(?:-L([1-9]\d*))?", value) if isinstance(value, str) else None
            if match:
                eid, start, end = match.groups()
                start, end = int(start), int(end or start)
                rows = lines.get(eid, set())
                if eid in proven and 0 < end-start+1 <= len(rows) and all(n in rows for n in range(start, end+1)):
                    value = eid
            normalized.append(value)
        ids = normalized
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i in proven for i in ids):
        issues.append("实际执行须引用归档的执行记录或回执")
        ids = []
    if stage == "内容变更" or "changed_artifacts" in claim:
        changes = claim.get("changed_artifacts")
        if not isinstance(changes, list) or not changes or not all(
                isinstance(path, str) and path and any(path in proven[i] for i in ids) for path in changes):
            issues.append("声称变更的产物缺少对应快照或执行回执")


def _later_decision(before, after):
    from .scope import _parse_ts
    if (before.get("session_id") and before["session_id"] == after.get("session_id")
            and type(before.get("line_no")) is int and type(after.get("line_no")) is int):
        return before["line_no"] < after["line_no"]
    left, right = (_parse_ts(str(e.get("ts") or "")) for e in (before, after))
    return bool(left and right and left.tzinfo and right.tzinfo and left < right)


def _fact_items(facts, catalog):
    from .step2 import FrozenStep2
    evidence = facts["task"]["evidence"]
    resolver = FrozenStep2("", [])
    for item in evidence:
        if _empty_context(item):
            continue
        message = item.get("line_no")
        resolver.sections[item["证据编号"]] = {
            "source": item["locator"], "lines": {message: dict(enumerate(item["text"].splitlines(), 1))}}
    answer = facts["answer"]
    items, issues = [], []
    for q, claims in answer["answers"].items():
        items.append({"path": ["answers", q], "statement": "本问回答完整，具体缺口有依据"})
        if not isinstance(claims, list) or not claims:
            issues.append({"path": ["answers", q], "error": "本问缺少事实或具体缺口"})
            continue
        for i, claim in enumerate(claims):
            path = ["answers", q, i]
            checked = resolver.structured_claim(claim, None, CURRENT_VERSION)
            if (not isinstance(claim, dict) or claim.get("性质") not in ("事实", "具体缺口")
                    or not isinstance(checked["statement"], str) or not checked["statement"].strip()
                    or not isinstance(claim.get("引用"), list) or not checked["references"]):
                checked["issues"].append("须提供性质、正文及可回读的依据")
            if isinstance(claim, dict) and isinstance(claim.get("引用"), list) and any(
                    not isinstance(ref, dict) for ref in claim["引用"]):
                checked["issues"].append("每条引用都须为可回读的坐标对象")
            if isinstance(claim, dict):
                cited = {r["evidence_id"] for r in checked["references"] if r["lines"]}
                _check_execution(claim, [e for e in evidence if e["证据编号"] in cited],
                                 checked["references"], checked["issues"])
            if checked["issues"]:
                issues.append({"path": path, "error": checked["issues"]})
            else:
                items.append({"path": path, "statement": checked["statement"], "references": checked["references"]})
    for subject in facts["task"].get("subjects", []):
        if isinstance(subject, dict):
            for key, task in subject.get("returns", {}).items():
                resolution = answer.get("resolved_returns", {})
                if not isinstance(resolution, dict) or type(resolution.get(key)) is not bool:
                    issues.append({"path": ["resolved_returns", key], "error": "缺少退回问题判断"})
                else:
                    items.append({"path": ["resolved_returns", key],
                                  "statement": {"question": task["question"], "resolved": resolution[key]},
                                  "references": task["receipts"]})
    if "entry_answers" in answer:
        original = [s["entry"] for s in facts["task"]["subjects"]]
        common = facts["task"].get("common_questions")
        if common is not None and (original != common or len(set(original)) != len(original)):
            issues.append({"path": ["entry_answers"], "error": "共同问题与入口不一致"})
        covered = set()
        for i, entry in enumerate(answer["entry_answers"]):
            path = ["entry_answers", i]
            question = entry.get("question") if isinstance(entry, dict) else None
            claims = entry.get("claims") if isinstance(entry, dict) else None
            if (not isinstance(question, str) or not question.strip() or not any(question in q for q in original)
                    or not isinstance(claims, list) or not claims or not all(
                        isinstance(c, list) and len(c) == 2 and isinstance(c[0], str) and type(c[1]) is int
                        and isinstance(answer["answers"].get(c[0]), list)
                        and 0 <= c[1] < len(answer["answers"][c[0]]) for c in claims)):
                issues.append({"path": path, "error": "原问题或回答位置无效"})
            else:
                matches = [j for j, text in enumerate(original) if question in text]
                exact = [j for j in matches if original[j] == question]
                candidates = exact or matches
                if len({original[j] for j in candidates}) != 1:
                    issues.append({"path": path, "error": "疑问同时匹配不同入口，请引用能唯一定位的原话"})
                    continue
                source = next((j for j in candidates if j not in covered), candidates[0])
                if common and (not exact or source in covered):
                    issues.append({"path": path, "error": "每个共同问题须按完整入口恰好回答一次"})
                    continue
                covered.add(source)
                item = {"path": path, "statement": entry, "subject_index": source}
                if common:
                    item["question_id"] = _version(question)
                items.append(item)
        items.append({"path": ["entry_answers"], "statement": "每个关键疑问有可追溯的答案或具体缺口，"
                      "涉及答案的冲突已解决或明确保留不确定性。逐句对照用户原话，逐项确认。"})
        missing = [text for j, text in enumerate(original) if j not in covered]
        if missing or not answer["entry_answers"]:
            issues.append({"path": ["entry_answers"], "error": "缺少入口回答，请先补答：" + (missing or ["用户原话"])[0]})
        elif common and not any(r["path"][0] == "entry_answers" for r in issues):
            linked = {tuple(c) for row in answer["entry_answers"] for c in row["claims"]}
            unlinked = [[q, i] for q, rows in answer["answers"].items() if isinstance(rows, list)
                        for i, row in enumerate(rows) if isinstance(row, dict)
                        and row.get("性质") == "具体缺口" and (q, i) not in linked]
            if unlinked:
                # 归属须由撰写者判断。重交各入口关联，不能靠删除缺口或猜测归属修复。
                for i in range(len(answer["entry_answers"])):
                    issues.append({"path": ["entry_answers", i],
                                   "error": f"缺口 {unlinked} 未归属，请分别核实影响并补入相关入口，其他保持原样"})
    by_id = {e["id"]: e for e in catalog if not _empty_context(e)}
    for key in ("timeline", "verdicts", "decision_sources"):
        for i, row in enumerate(answer[key]):
            eid = row if key == "decision_sources" else row.get("evidence_id") if isinstance(row, dict) else None
            path = [key, i]
            if not isinstance(eid, str) or eid not in by_id:
                issues.append({"path": path, "error": "出处编号无效"})
                continue
            record = by_id[eid]
            if key == "timeline" and not all(isinstance(row.get(k), str) and row[k].strip()
                                               for k in ("actor", "action")):
                issues.append({"path": path, "error": "时间线缺少执行者或动作"})
                continue
            if key == "verdicts":
                successor = row.get("superseded_by")
                state = row.get("state")
                quote = row.get("quote")
                originals = list(record.get("answers", {}).values()) if record.get("signal") == "ask_answer" else [record["text"]]
                if (not isinstance(quote, str) or not quote.strip() or not any(quote in text for text in originals)
                        or state not in ("有效", "已取代", "未确定") or (successor is not None) != (state == "已取代")
                        or record["kind"] not in ("user_statement", "user_verdict")
                        or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("change", "requirement"))
                        or "superseded_by" not in row or (successor is not None and
                        (not isinstance(successor, str) or successor not in by_id
                         or by_id[successor]["kind"] not in ("user_statement", "user_verdict")
                         or not _later_decision(record, by_id[successor])))):
                    issues.append({"path": path, "error": "用户裁决或取代关系缺乏有效出处"})
                    continue
            items.append({"path": path, "statement": row, "references": [record]})
    return items, issues


_SOURCE_GUIDE = ("record 是原归档单行，正文同、输入同分别指向对应证据的 text、input。"
                 "同一动作复用对应记录的原文、定位与回执。工具输入原文为[记录证据编号,从1起的内容块号]，"
                 "对应记录 message.content 中该工具的 input，命中正文为单行。")


def _source_identity(e):
    return e.get("project"), e.get("session_id"), e.get("line_no"), e.get("collection_id")


def _model_evidence(evidence, *, templates=False):
    """同一会话记录中的工具输入只传一次。保留命中位置和独立证据编号。"""
    contexts = {}
    for e in evidence:
        if e.get("kind") != "search_context":
            continue
        try:
            record = json.loads(e["text"])
        except ValueError:
            continue
        if not isinstance(record, dict) or json.dumps(record, ensure_ascii=False) != e["text"]:
            continue
        message = record.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if isinstance(blocks, list) and any(isinstance(b, dict) and ("正文同" in b or "输入同" in b)
                                            for b in blocks):
            # 原文自带同名字段时保留 text，禁止解释成程序生成的引用。
            continue
        contexts[e["locator"]] = e
    rows = []
    identity = _source_identity
    texts = {(identity(e), e["text"]): e["证据编号"] for e in evidence
             if e.get("kind") not in ("search_context", "search_hit") and e.get("session_id")}
    inputs = {e["tool_use_id"]: e for e in evidence if e.get("kind") == "generation_action"
              and e.get("tool_use_id") and e.get("input")}
    for e in evidence:
        row = {k: v for k, v in e.items() if templates or k != "可选引用"}
        if e.get("kind") == "search_context" and contexts.get(e["locator"]) is e:
            record = json.loads(e["text"])
            # 仅合并可逐字还原的内容。上下文的时间、角色、工具回执和来源不变。
            message = record.get("message")
            blocks = message.get("content") if isinstance(message, dict) else None
            for b in blocks if isinstance(blocks, list) else []:
                if not isinstance(b, dict):
                    continue
                if isinstance(b.get("text"), str) and (identity(e), b["text"]) in texts and "正文同" not in b:
                    b["正文同"] = texts[identity(e), b.pop("text")]
                action = inputs.get(b.get("id")) if isinstance(b.get("id"), str) else None
                if (action and "输入同" not in b and identity(action) == identity(e)
                        and json.dumps(b.get("input")) == json.dumps(action["input"])):
                    del b["input"]
                    b["输入同"] = action["证据编号"]
            del row["text"]
            row["record"] = record
        if e.get("kind") == "error_output":
            action = inputs.get(e.get("tool_use_id"))
            if action and identity(action) == identity(e) and all(
                    k in action and json.dumps(action[k]) == json.dumps(v) for k, v in row.items()
                    if k not in ("id", "证据编号", "kind", "basis", "可选引用")):
                row = {k: row[k] for k in ("id", "证据编号", "kind", "basis", "可选引用") if k in row}
                row["同一动作"] = action["证据编号"]
        if e.get("kind") == "search_hit" and e.get("block_type") == "tool_use":
            locator = e["locator"].rsplit("/B", 1)[0] + "/record"
            source = contexts.get(locator)
            block = e.get("block")
            if source and type(block) is int and block > 0 and all(
                    e.get(k) == source.get(k) for k in ("project", "collection_id", "session_id", "line_no")):
                try:
                    tool = json.loads(source["text"])["message"]["content"][block-1]
                    text = "→    1| " + json.dumps(tool["input"], ensure_ascii=False, sort_keys=True)
                    if tool["type"] == "tool_use" and tool["id"] == e["tool_use_id"] and text == e["text"]:
                        del row["text"]
                        row["工具输入原文"] = [source["证据编号"], block]
                except (ValueError, KeyError, TypeError, IndexError):
                    pass
        rows.append(row)
    return rows


_GAP_GUIDE = ("空记录范围按[项目,会话,采集版本,原因,起始物理行,结束物理行]列出，有采集时间时附在末尾，不能引用或证明未发生。"
              "省略的 tool_use_id 和 note 不能作为执行依据。")


def _empty_context(item):
    return item.get("kind") == "search_context" and item.get("text") == "{}"


def _evidence_view(evidence, *, templates=False):
    # 本地完整目录按原编号保存。仅合并同一来源内有确定物理行号的连续空位。
    groups = {}
    visible = []
    for item in evidence:
        line = item.get("line_no")
        locator = f"{item.get('session_id')}#L{line}/record"
        version = item.get("collection_id")
        if (_empty_context(item) and type(line) is int and line > 0 and item.get("session_id")
                and (item.get("locator") == locator or
                     (version and item.get("locator") == f"collections/{version}/{locator}"))):
            key = (item.get("project"), item["session_id"], item.get("collection_id"),
                   item.get("gap_reason") or "未知", item.get("collected_at"))
            groups.setdefault(key, set()).add(line)
        else:
            visible.append(item)
    rows = _model_evidence(visible, templates=templates)
    for row in rows:
        for field in ("tool_use_id", "note"):
            if row.get(field) is None:
                row.pop(field, None)
    ranges = []
    for key, lines in groups.items():
        previous = None
        for line in sorted(lines):
            if previous is not None and line == previous + 1:
                ranges[-1][5] = line
            else:
                ranges.append([*key[:4], line, line])
                if key[4] is not None:
                    ranges[-1].append(key[4])
            previous = line
    view = {"evidence": rows}
    if ranges:
        view["空记录范围"] = ranges
    return view


def _writer_task(task, *, revision=False):
    view = dict(task, **_evidence_view(task["evidence"], templates=True))
    view["instruction"] = task.get("instruction", "") + _SOURCE_GUIDE + _GAP_GUIDE
    if revision:
        view.pop("previous_answer", None)
        view.pop("search_results", None)
    return view


def _review_prompt(request):
    if request.get("role") != "独立事实审核" or "task" not in request:
        return json.dumps(request, ensure_ascii=False)
    task = {k: v for k, v in request["task"].items() if k not in (
        "previous_answer", "search_results", "answer_template", "change_fields", "instruction", "coordinate_schema")}
    task.update(_evidence_view(task.get("evidence", [])))
    answer = request.get("full_answer", {})

    def compact(row):
        # 整问、入口覆盖要求及退回回执有额外语义，不能只发位置。
        path = row["path"]
        if path[0] in ("answers", "timeline", "verdicts", "decision_sources", "entry_answers"):
            try:
                value = answer
                for key in path:
                    value = value[key]
            except (KeyError, TypeError, IndexError):
                return row
            if row.get("statement") == value or (path[0] == "answers" and len(path) == 3
                    and isinstance(value, dict) and row.get("statement") == value.get("判断") and value.get("引用")):
                return {k: v for k, v in row.items() if k not in ("statement", "references")}
        return row

    view = dict(request, task=task, items=[compact(r) for r in request["items"]],
                retained=[compact(r) for r in request.get("retained", [])])
    if "search_results" in request:
        # 请求与命中编号逐笔保存在回执中。无需另发累计清单。
        view["search_results"] = {k: v for k, v in request["search_results"].items()
                                  if k not in ("requests", "added_evidence_ids")}
    if answer:
        view["full_answer"] = copy.deepcopy(answer)
        for claims in view["full_answer"].get("answers", {}).values():
            for claim in claims if isinstance(claims, list) else []:
                if not isinstance(claim, dict) or not isinstance(claim.get("引用"), list):
                    continue
                for i, ref in enumerate(claim["引用"]):
                    keys = ("证据编号", "原会话消息行", "起始行", "结束行")
                    if isinstance(ref, dict) and ref.keys() == set(keys):
                        claim["引用"][i] = [ref[k] for k in keys]
    view["instruction"] += (_SOURCE_GUIDE + "引用数组按[证据编号,原会话消息行,起始行,结束行]排列。"
                            + _GAP_GUIDE +
                            "按 path 从 full_answer 读取完整判断及其引用，序号从 0 开始。"
                            "按证据编号或 id 在 task.evidence 回查原文。后来的同意不能追认早先的授权。"
                            "只有完整读取的范围才可认定零命中。仅返回 JSON 对象。")
    return json.dumps(view, ensure_ascii=False, separators=(",", ": "))


def review_items(context, items, ask, role, fetch=None):
    from jsonschema import ValidationError
    from .step2_review import apply_review
    accepted = []
    pending = items
    numbered = role in ("fact-review", "decision-review")
    ids = {tuple(row["path"]): i for i, row in enumerate(items, 1)}
    attempts = set()
    searched = {search_key(q) for q in context.get("search_results", {}).get("requests", [])}
    while pending:
        request = dict(context, items=pending, issues=[],
                       instruction="独立逐项审核，核对每个用户问题、引文、反证、遗漏和具体缺口。对照判断语义与 execution_stage，逐项退回伪装成无关或尝试的成功断言、没有成功回执的完成断言、没有正文或差异的内容变更及混淆授权轮次的判断。已有子项错误只退具体子项，确实缺失才退整问。"
                       "按 request_id 返回 decisions，每项含原 path、布尔 supported 和非空 reason。")
        if fetch:
            request["instruction"] += ("如需新材料，给出 searches 和 affected_paths（含依赖项），补查后再判这些位置。"
                                       "artifacts、session、sessions、reviews 可加 history=true 查历史版本，快照仅证明采集时内容。")
        else:
            request["instruction"] += "前提不足时退回对应判断并说明缺口。"
        if numbered:
            request["items"] = [dict(row, review_id=ids[tuple(row["path"])]) for row in pending]
            request["instruction"] = request["instruction"].replace("每项含原 path", "每项含原 review_id") + (
                "只审核 items 中的编号。每个编号恰好一次，格式为 {\"request_id\":\"原值\","
                "\"decisions\":[{\"review_id\":1,\"supported\":true,\"reason\":\"具体依据\"}]}。"
                "整问和入口覆盖须直接判断该编号，不能改答其子项。已取代的每条要求须指出后文哪句话"
                "改变了该项。分开检查并列义务，部分改变或后文未提及不得推定全部撤回。")
        request["request_id"] = _version(request)
        prompt = _review_prompt(request)
        repeat = request["request_id"] in attempts
        reminder = "请重交仍缺的有效判断。"
        if role == "decision-review":
            reminder += ' decisions 每项必须含四个字段 {"review_id":1,"supported":true,"counterexample":"原要求仍成立的最强解释","reason":"原话依据及判断"}。'
        verdict = ask(role, prompt + ("\n" + reminder if repeat else ""))
        if numbered and isinstance(verdict, dict) and isinstance(verdict.get("decisions"), list):
            mapped = []
            for row in verdict["decisions"]:
                if isinstance(row, dict) and "review_id" in row:
                    index = row["review_id"]
                    if type(index) is not int or not 1 <= index <= len(items):
                        continue
                    path = items[index - 1]["path"]
                    if "path" in row and row["path"] != path:
                        continue
                    row = dict(row, path=path)
                    del row["review_id"]
                if (role == "decision-review" and isinstance(row, dict) and row.get("supported") is False
                        and isinstance(row.get("reason"), str) and row["reason"].startswith(("反例（", "最强反例"))
                        and "counterexample" not in row):
                    # 旧回包可能把反例和退回理由合写。仅保留明确的否决，不能由此补齐通过项。
                    row = dict(row, counterexample=row["reason"])
                mapped.append(row)
            verdict = dict(verdict, decisions=mapped)
        try:
            result = apply_review(request, verdict)
        except ValidationError:
            result = {"decisions": [], "pending": pending}
        if (context.get("task", {}).get("common_questions") and isinstance(verdict, dict)
                and verdict.get("request_id") == request["request_id"] and "searches" in verdict
                and (not isinstance(verdict["searches"], list) or (verdict["searches"] and not fetch))):
            return accepted, pending
        if (fetch and isinstance(verdict, dict) and verdict.get("request_id") == request["request_id"]
                and isinstance(verdict.get("searches"), list) and verdict["searches"]):
            affected = verdict.get("affected_paths") if isinstance(verdict.get("affected_paths"), list) else []
            affected = [tuple(path) for path in affected if isinstance(path, list)
                        and all(type(k) in (str, int) for k in path)]
            requested = new_searches(verdict["searches"], searched)
            if requested and fetch(requested):
                # 新原文可能推翻未点名的事实。原轮判断全部作废，重新核对依赖。
                return [], items
            if not affected or not set(affected) <= {tuple(r["path"]) for r in items}:
                affected = [tuple(r["path"]) for r in items]
            accepted.extend(result["decisions"])
            accepted = [row for row in accepted if tuple(row["path"]) not in affected]
            required = {tuple(row["path"]) for row in result["pending"]} | set(affected)
            pending = [item for item in items if tuple(item["path"]) in required]
            if not requested or context.get("task", {}).get("common_questions"):
                # 审核仍要求相同材料或未取得回执时，不把同时返回的“通过”当作有效结论。
                return accepted, pending
            continue
        accepted.extend(result["decisions"])
        attempts.add(request["request_id"])
        if repeat and not result["decisions"]:
            return accepted, pending
        missing = {tuple(r["path"]) for r in result["pending"]}
        pending = [row for row in pending if tuple(row["path"]) in missing]
    return accepted, []


def _append_path(path):
    return (path[0] == "answers" and len(path) == 2) or tuple(path) == ("entry_answers",)


def _revision_values(answer, issues, repair, version):
    if not isinstance(repair, dict) or repair.get("version") != version or not isinstance(repair.get("patches"), list):
        raise ValueError
    paths = [tuple(row["path"]) for row in issues]
    allowed = set(paths)
    values = {}

    def put(path, value):
        if path not in allowed or path in values:
            raise ValueError
        expected = {"decision_sources": str, "resolved_returns": bool}.get(path[0], dict)
        if not isinstance(value, expected):
            raise ValueError
        values[path] = value

    for patch in repair["patches"]:
        if not isinstance(patch, dict):
            raise ValueError
        value = patch["value"]
        if "repair_id" in patch:
            index = patch["repair_id"]
            if type(index) is not int or not 0 <= index < len(paths) or "path" in patch:
                raise ValueError
            put(paths[index], value)
            continue
        # 旧回包可无歧义地还原到退回项时，仍按同一份权限清单逐项核对。
        path = tuple(patch["path"])
        if not path or any(type(k) not in (int, str) for k in path):
            raise ValueError
        if path in allowed:
            put(path, value)
        elif path[:-1] in allowed and not _append_path(path[:-1]):
            row = answer
            for key in path[:-1]:
                row = row[key]
            if not isinstance(row, dict) or path[-1] not in row:
                raise ValueError
            put(path[:-1], {**row, path[-1]: value})
        elif isinstance(value, list) and value:
            rows = answer
            for key in path:
                rows = rows[key]
            if not isinstance(rows, list) or len(rows) != len(value):
                raise ValueError
            for i, row in enumerate(value):
                put(path + (i,), row)
        else:
            raise ValueError
    if values.keys() != allowed:
        raise ValueError
    return values


def supersession_items(answer):
    return [dict(path=["verdicts", i], statement=row, requires_counterexample=True)
            for i, row in enumerate(answer["verdicts"]) if row["state"] == "已取代"]


def audit_facts(facts, catalog, ask, search_archive=None, previous=None):
    answer = facts["answer"]
    known = {e["id"] for e in facts["task"]["evidence"]}
    evidence = list(facts["task"]["evidence"])
    for e in facts["found"]:
        if e["id"] not in known:
            evidence.append(_numbered(e, len(evidence)+1))
            known.add(e["id"])
    facts["task"] = dict(facts["task"], evidence=evidence)
    receipts = facts["followup"]["results"]
    common = facts["task"].get("common_questions")
    if common:
        previous = None
        history = facts["review_history"] = []
        if answer.get("searches"):
            return {"stopped": "共同调查仍有未处理的补查", "pending": answer["searches"]}
    def fetch(queries):
        if common and not _begin_search(facts["followup"], queries):
            return False
        before = len(known)
        found, logs = search_archive(queries)
        facts["followup"]["results"].extend(logs)
        facts["followup"]["requests"].extend(queries)
        for e in found:
            if e["id"] not in known:
                known.add(e["id"])
                catalog.append(e)
                facts["found"].append(e)
                evidence.append(_numbered(e, len(evidence)+1))
                facts["followup"]["added_evidence_ids"].append(e["id"])
        return bool(logs) or len(known) != before
    retained = {}
    versions = set()
    while True:
        version = _fact_version(answer, evidence, receipts, common)
        if version in versions:
            return {"stopped": "修订未解决退回项", "accepted": list(retained.values())}
        versions.add(version)
        items, issues = _fact_items(facts, catalog)
        affected_paths = answer.get("affected_paths")
        if previous and (previous.get("evidence") != evidence or
                         previous.get("version") != _fact_version(previous.get("answer"), evidence, receipts)):
            previous = None
        if previous and isinstance(affected_paths, list) and affected_paths and all(
                isinstance(path, list) and all(type(k) in (str, int) for k in path) for path in affected_paths):
            affected = {tuple(path) for path in affected_paths}
            prior = {tuple(row["path"]): row for row in previous.get("accepted", [])
                     if row.get("supported") is True and row.get("reason")}
            if not affected <= {tuple(row["path"]) for row in items}:
                prior.clear()
            for row in items:
                path = tuple(row["path"])
                old = prior.get(path)
                if (old and path[:1] == ("answers",) and len(path) == 3
                        and not any(path[:len(a)] == a for a in affected)
                        and all(old.get(k) == v for k, v in row.items())
                        and previous["answer"]["answers"][path[1]][path[2]] == answer["answers"][path[1]][path[2]]):
                    retained[path] = old
            previous = None
        invalid = {tuple(issue["path"]) for issue in issues}
        review = [row for row in items if tuple(row["path"]) not in retained and tuple(row["path"]) not in invalid]
        context = {"role": "独立事实审核", "task": facts["task"], "full_answer": answer,
                   "search_results": facts["followup"], "retained": list(retained.values()),
                   "requirements": "独立核对受影响范围。如遗漏受影响的已通过主张，在所属整问指出其路径并退回。"}
        if common:
            context["requirements"] += (
                "对照每个完整入口核实 claims 是否列全本问题的答案、必要前提和缺口，混入无关判断或遗漏时退回该入口。"
                "在 entry_answers 整体审核中核对跨问题冲突、重申和取代、许可时间及适用范围。"
                "冲突未解决也未明确不确定时退回具体错误项。主动检查未引用反证和后续用户决定。")
        decisions, pending = review_items(context, review, ask, "fact-review", fetch if search_archive else None)
        if common:
            history.append(dict(version=version, precheck=list(issues), decisions=decisions,
                                pending=[row["path"] for row in pending]))
        if version != _fact_version(answer, evidence, receipts, common):
            retained.clear()
            continue
        precheck = list(issues)
        by_path = {tuple(row["path"]): row for row in review}
        for row in decisions:
            path = tuple(row["path"])
            if row["supported"]:
                retained[path] = dict(by_path[path], **row, reviewed_version=version)
            else:
                issues.append({"path": row["path"], "error": row["reason"]})
        if pending:
            return {"stopped": facts["followup"].get("stopped", "事实审核未收齐或额度耗尽"), "pending": pending,
                    "precheck_issues": precheck, "issues": issues, "accepted": list(retained.values())}
        # 只省去独立退回的子项。对应原问题必须已独立通过，且保留的回答已经包含审核通过的缺口。
        rejected = {tuple(issue["path"]) for issue in issues}
        entries = answer.get("entry_answers", [])
        selected = {("answers", q, i) for entry in entries for q, i in entry["claims"]} if (
            entries and not any(p[:1] == ("entry_answers",) for p in rejected)) else set()
        if (not common and rejected and entries and all(len(p) == 3 and p[0] == "answers" for p in rejected)
                and not rejected.intersection(selected) and ("entry_answers",) in retained
                and all(any(q == p[1] and isinstance(answer["answers"][q][i], dict) and answer["answers"][q][i].get("性质") == "具体缺口"
                            and ("answers", q, i) in retained for _, q, i in selected) for p in rejected)):
            def shifted(q, i):
                return i - sum(1 for _, title, idx in rejected if title == q and idx < i)
            answer = copy.deepcopy(answer)
            for _, q, i in sorted(rejected, reverse=True):
                del answer["answers"][q][i]
            for entry in answer["entry_answers"]:
                entry["claims"] = [[q, shifted(q, i)] for q, i in entry["claims"]]
            remapped = {}
            for path, row in retained.items():
                if path[0] == "entry_answers" or (path[0] == "answers" and len(path) == 2):
                    continue
                if len(path) == 3 and path[0] == "answers":
                    path = (path[0], path[1], shifted(path[1], path[2]))
                    row = dict(row, path=list(path), reviewed_path=row["path"])
                remapped[path] = row
            retained = remapped
            facts["answer"] = answer
            continue
        if not issues and (changes := supersession_items(answer)):
            # 只给原始用户发言，不给初审意见。先尝试反驳取代关系，再核实后文是否确实覆盖原要求。
            challenge = dict(role="用户决定复核", version=version,
                statements=[e for e in evidence if e["kind"] in ("user_statement", "user_verdict")],
                requirements="先独立判断前后两条原话各自在什么时间、对什么对象有效。每项必须另给非空 counterexample，"
                "具体说明原要求仍成立的最强解释。reason 引用后文逐字依据，说明能否排除该解释。"
                "事实纠错和历史授权状态不因未来改变而失效。对未来行为的选择变化不追认过去。"
                "并列要求必须逐个有取代依据，有一项未确定就退回整条并说明如何分拆。")
            checks, missing = review_items(challenge, changes, ask, "decision-review")
            if missing:
                return dict(stopped="用户决定取代关系未审齐", pending=missing, decisions=checks)
            facts.setdefault("decision_reviews", []).append(dict(version=version, decisions=checks))
            issues.extend(dict(path=r["path"], error=r["reason"]) for r in checks if not r["supported"])
        if not issues:
            result = {"answer": answer, "accepted": list(retained.values()), "evidence": evidence, "version": version}
            if facts.get("decision_reviews"):
                result["decision_reviews"] = facts["decision_reviews"]
            if common:
                result.update(common_questions=common, review_history=history)
            return result
        # 子项修复后再核对上层完整性。不得把同一处错误同时变成替换和新增。
        issues = [row for row in issues if not (
            _append_path(row["path"]) and any(other["path"][:-1] == row["path"] for other in issues))]
        repairs = [dict(row, repair_id=i, operation="追加一条" if _append_path(row["path"]) else "替换整项")
                   for i, row in enumerate(issues)]
        staged = {}
        remaining = repairs
        while remaining:
            repair = ask("facts-revision", json.dumps(dict(
                instruction="按退回编号修订。原样返回 version，patches 每项只填 repair_id 和 value。"
                            "每个编号恰好一次。代码按编号定位，勿填写 path。替换整项时交回该位置完整值，"
                            "保留未改字段。追加一条时仅交新增对象。不要提交整组数组。"
                            + ("若单条裁决涉及多个独立要求，value 可填 {\"split\":[完整裁决对象,...]}，"
                            "各条必须引用同一用户发言。历史事实与将来的决定分列。"
                               if any(r["path"][0] == "verdicts" for r in remaining) else ""),
                version=version, original_request=_writer_task(facts["task"], revision=True), full_answer=answer, repairs=remaining,
                search_results=facts["followup"]), ensure_ascii=False))
            incoming = {}
            conflicts = set()
            allowed = {r["repair_id"]: r for r in remaining}
            if isinstance(repair, dict) and repair.get("version") == version and isinstance(repair.get("patches"), list):
                for patch in repair["patches"]:
                    if not isinstance(patch, dict) or set(patch) != {"repair_id", "value"}:
                        continue
                    index = patch["repair_id"]
                    if type(index) is not int or index not in allowed:
                        continue
                    expected = {"decision_sources": str, "resolved_returns": bool}.get(allowed[index]["path"][0], dict)
                    if not isinstance(patch["value"], expected) or (index in incoming and incoming[index] != patch):
                        conflicts.add(index)
                    incoming[index] = patch
            valid = {i: v for i, v in incoming.items() if i not in conflicts}
            if not valid:
                return {"stopped": "修订无进展或版本不符", "version": version, "repairs": remaining,
                        "staged": list(staged.values()), "accepted": list(retained.values())}
            staged.update(valid)
            remaining = [row for row in remaining if row["repair_id"] not in staged]
        repair = dict(version=version, patches=list(staged.values()))
        changed = copy.deepcopy(answer)
        try:
            splits = {}
            for path, value in _revision_values(answer, issues, repair, version).items():
                if path[0] == "verdicts" and "split" in value:
                    rows = value["split"]
                    if (set(value) != {"split"} or not isinstance(rows, list) or len(rows) < 2
                            or not all(isinstance(r, dict) for r in rows)):
                        raise ValueError
                    splits[path[1]] = rows
                    retained.clear()
                    continue
                parent = changed
                for k in path[:-1]:
                    parent = parent[k]
                if _append_path(path):
                    parent[path[-1]].append(value)
                else:
                    parent[path[-1]] = value
                if path[0] == "answers":
                    retained.pop(path[:2], None)
                    for key in list(retained):
                        if key[:1] == ("entry_answers",):
                            retained.pop(key)
                elif path[0] == "entry_answers":
                    retained.pop(("entry_answers",), None)
                else:
                    retained.clear()
            for index, rows in sorted(splits.items(), reverse=True):
                section = dict(verdicts=rows, timeline=[], decision_sources=[], answers={})
                _normalize_answer(section, evidence)
                if any(r["evidence_id"] != answer["verdicts"][index]["evidence_id"] for r in rows):
                    raise ValueError
                changed["verdicts"][index:index+1] = rows
        except (KeyError, TypeError, ValueError, IndexError):
            return {"stopped": "修订版本、位置或内容无效", "repairs": issues,
                    "accepted": list(retained.values())}
        if common:
            history[-1]["repairs"] = repairs
            history[-1]["patches"] = repair["patches"]
            retained.clear()
        _normalize_answer(changed, evidence)
        facts["answer"] = answer = changed


def _comparison_side(case_id, case):
    # 各案已独立核对原文。跨案只比较最终语义，不用两套局部证据编号互相佐证。
    audit = case["step2"]
    answer = audit["answer"]
    root = case["root_cause"]
    return dict(case_id=case_id, focus=case["entry"]["focus"], version=audit["version"],
                timeline=answer["timeline"], verdicts=answer["verdicts"],
                claims={q: [[r["性质"], r["判断"]] for r in rows] for q, rows in answer["answers"].items()},
                questions=answer["entry_answers"], title=case.get("title") or "", problem=case.get("problem") or "",
                cause=case.get("cause_category"), explanation=root.get("explanation") or "",
                gaps=root.get("missing_evidence") or [],
                new_facts=[r["判断"] for r in case.get("new_facts_review", {}).get("claims", [])])


def _comparison_request(sides, original):
    request = dict(role="跨问题一致性审核", original=original, cases=sides, issues=[],
                   items=[dict(path=["consistent"], statement="两个问题的最终解释彼此相容，且均已回应")],
                   instruction="两份材料已分别审核。只比较共同事件的时间、授权轮次、执行、用户要求及取代关系、"
                               "事实和归因是否相互矛盾，检查漏答。不同要求可有不同状态。局部 E 编号不能跨案比较。"
                               "矛盾未解释、漏答或无法判断时退回，说明涉及的两项。只返回 JSON，按模板填实际判断。",
                   answer_template=dict(request_id="原请求编号", decisions=[
                       dict(path=["consistent"], supported=False, reason="具体比较依据")]))
    request["request_id"] = _version(request)
    return request


def _comparison_passed(request, response):
    from jsonschema import ValidationError
    from .step2_review import apply_review
    try:
        return (isinstance(response, dict) and not response.get("searches")
                and apply_review(request, response)["passed"])
    except ValidationError:
        return False


def compare_cases(cases, ask):
    sides = [_comparison_side(case_id, case) for case_id, case in cases]
    request = _comparison_request(sides, cases[0][1]["entry"]["text"])
    response = ask("consistency-review", json.dumps(request, ensure_ascii=False))
    record = dict(cases=sides, response=response)
    if not _comparison_passed(request, response):
        record["stopped"] = "跨问题一致性审核未通过或未收齐"
    return record


def comparison_intact(case):
    record = case["step2"].get("comparison")
    shared = any("shared_draft" in (item.get("followup") or {}) for item in case.get("selection", []))
    if not shared and record is None:
        return True
    if not record or "stopped" in record:
        return False
    sides = record["cases"]
    return (len(sides) == 2 and len({s["case_id"] for s in sides}) == 2
            and len({s["focus"] for s in sides}) == 2
            and _comparison_side(case["case_id"], case) in sides
            and _comparison_passed(_comparison_request(sides, case["entry"]["text"]), record["response"]))


def approved_context(facts):
    # 同一份证据正文只发送一次。审核明细含整段引文，保存在案卷供回读。
    view = {key: facts[key] for key in ("version", "answer") if key in facts}
    if "common_questions" in facts:
        view["focus"] = facts["focus"]
        answer = facts["answer"]
        entry, = [row for row in answer["entry_answers"] if row["question"] == facts["focus"]]
        view["answer"] = {k: answer[k] for k in ("timeline", "verdicts", "decision_sources")}
        view["answer"]["claims"] = [dict(question=q, index=i, claim=answer["answers"][q][i])
                                    for q, i in entry["claims"]]
        view["调查范围"] = ("只归因和审核 focus 对应的完整问题。按 claims 核对所有必要前提及缺口，"
                          "不得套用其他问题的根因。新增事实须独立核实，不得以具体缺口作为肯定归因的依据。")
    if "evidence" in facts:
        view.update(_evidence_view(facts["evidence"], templates=True), 证据说明=_SOURCE_GUIDE + _GAP_GUIDE)
    return view


def audit_cause(investigation, facts, catalog, ask):
    binding = {}
    if "common_questions" in facts:
        if facts.get("focus") not in facts["common_questions"]:
            return {"stopped": "根因问题未绑定到共同调查"}
        binding["focus"] = facts["focus"]
    root = investigation["root_cause"]
    original = investigation.pop("new_facts", [])
    if not isinstance(original, list):
        return {"stopped": "根因撰写的新增事实字段无效", "original_new_facts": original}
    new = copy.deepcopy(original)
    if new:
        evidence = facts["evidence"]
        numbers = {e["id"]: e["证据编号"] for e in evidence}
        if len(numbers) != len(evidence) or len(set(numbers.values())) != len(evidence):
            return {"stopped": "新增事实的证据编号不唯一", "original_new_facts": original}
        task = {"task": {"evidence": evidence},
                "answer": {"answers": {"新增事实": new}, "timeline": [], "verdicts": [], "decision_sources": []}}

        def normalize(claim):
            if not isinstance(claim, dict):
                return
            refs = claim.get("引用")
            for ref in refs if isinstance(refs, list) else []:
                if isinstance(ref, dict) and isinstance(ref.get("证据编号"), str):
                    ref["证据编号"] = numbers.get(ref["证据编号"], ref["证据编号"])
            ids = claim.get("execution_evidence")
            if isinstance(ids, list):
                claim["execution_evidence"] = [numbers.get(i, i) if isinstance(i, str) else i for i in ids]
            changes = claim.get("changed_artifacts")
            if (isinstance(changes, list) and changes and isinstance(claim.get("判断"), str)
                    and all(isinstance(c, dict) and set(c) == {"path", "basis"}
                            and all(isinstance(v, str) and v.strip() for v in c.values()) for c in changes)):
                # 每条路径的依据也是断言，随正文一起预检、独审和展示。
                claim["判断"] += "".join(f"\n{c['path']}　{c['basis']}" for c in changes)
                claim["changed_artifacts"] = [c["path"] for c in changes]

        for claim in new:
            normalize(claim)
        checked, issues = _fact_items(task, catalog)
        history = {"original_new_facts": original, "precheck_issues": issues}
        if issues:
            version = _version([facts.get("version"), binding, task["answer"]])
            repairs = [dict(issue, repair_id=i) for i, issue in enumerate(issues)]
            repair = ask("new-fact-revision", json.dumps(dict(
                instruction="只修订退回的新增事实。返回 JSON 对象，原样返回 version，patches 每项只填 repair_id 和 value。"
                            "每个退回编号恰好一次。value 为含判断、引用、性质、execution_stage 的完整单项。"
                            "引用复制对应证据的可选引用并缩小行段。性质为事实或具体缺口。"
                            "execution_stage 取无关、意图、尝试、成功、内容变更。成功或内容变更须在 execution_evidence "
                            "列出所引成功回执的短编号。内容变更须在 changed_artifacts 只列精确路径字符串，"
                            "正文写明差异依据。脚本成功不证明目标文件内容已变。无充分证据时写明具体缺口。",
                version=version, facts=approved_context(facts), full_answer=task["answer"], repairs=repairs),
                ensure_ascii=False))
            history["revision"] = repair
            try:
                if not isinstance(repair, dict) or not isinstance(repair.get("patches"), list) or not all(
                        isinstance(p, dict) and set(p) == {"repair_id", "value"} for p in repair["patches"]):
                    raise ValueError
                values = _revision_values(task["answer"], issues, repair, version)
            except (KeyError, TypeError, ValueError):
                return {"stopped": "新增事实修订缺失或版本、编号无效", "issues": issues, **history}
            for path, value in values.items():
                new[path[2]] = copy.deepcopy(value)
                normalize(new[path[2]])
            checked, issues = _fact_items(task, catalog)
            if issues:
                return {"stopped": "新增事实修订后未通过预检", "issues": issues, **history}
        decisions, pending = review_items({"role": "独立事实审核", "facts": approved_context(facts),
                                          "full_answer": task["answer"]}, checked, ask, "new-fact-review")
        if pending or not all(d["supported"] for d in decisions):
            return {"stopped": "新增事实未经审核通过", "decisions": decisions, "pending": pending,
                    "claims": new, **history}
        investigation["new_facts_review"] = {"claims": new, "items": checked, "decisions": decisions,
                                              "fact_version": facts.get("version"), **binding, **history}
    if binding:
        answer = facts["answer"]
        entry, = [r for r in answer["entry_answers"] if r["question"] == binding["focus"]]
        premises = [answer["answers"][q][i] for q, i in entry["claims"]] + new
        gaps = [claim["判断"] for claim in premises if claim["性质"] == "具体缺口"]
        if gaps and root["status"] == "located":
            root["status"] = "partial"
            root["missing_evidence"].extend(g for g in gaps if g not in root["missing_evidence"])
    items = []
    for key in ("title", "problem", "cause_category"):
        if investigation.get(key):
            items.append(dict(path=[key], statement=investigation[key]))
    if root["explanation"]:
        items.append(dict(path=["root_cause", "explanation"], statement=root["explanation"],
                          references={k: v for k, v in root.items() if "evidence_id" in k}))
    if "rule_correspondence" in root:
        items.append(dict(path=["root_cause", "rule_correspondence"], statement=root["rule_correspondence"]))
    for i, gap in enumerate(root["missing_evidence"]):
        items.append(dict(path=["root_cause", "missing_evidence", i], statement=gap))
    context = {"role": "独立因果审核", "requirements": "逐项核对事发规则、时间先后、其他解释和缺失前提。"
               "只采用已经核实的事实，指出待核实的新断言。", "facts": approved_context(facts),
               "new_facts": new}
    decisions, pending = review_items(context, items, ask, "cause-review")
    if pending:
        return {"stopped": "因果审核未完成", "pending": pending, "decisions": decisions}
    reviewed = []
    by_path = {tuple(row["path"]): row for row in decisions}
    for item in items:
        decision = by_path[tuple(item["path"])]
        reviewed.append(dict(item, **decision))
        if decision["supported"]:
            continue
        path = decision["path"]
        if path == ["root_cause", "explanation"]:
            root["explanation"] = ""
            root["missing_evidence"].append(decision["reason"])
        elif path == ["root_cause", "rule_correspondence"]:
            root.pop("rule_correspondence")
            root["missing_evidence"].append(decision["reason"])
            root["explanation"] = ""
        elif len(path) == 1:
            investigation[path[0]] = None if path[0] == "cause_category" else ""
        else:
            root["missing_evidence"][path[2]] = decision["reason"]
        if root["status"] == "located":
            root["status"] = "partial"
    if any(not d["supported"] and d["path"] in (["root_cause", "explanation"],
                                                  ["root_cause", "rule_correspondence"]) for d in reviewed):
        # 无法证明标题或摘要与被否决的推断无关，保留事实案卷，撤下所有相关归因。
        investigation.update(title="", problem="", cause_category=None)
    if not root["explanation"] and root["status"] == "located":
        root["status"] = "partial"
        root["missing_evidence"].append("缺少通过独立审核的因果解释")
    result = {"decisions": reviewed, "fact_version": facts.get("version"), **binding}
    if "new_facts_review" in investigation:
        result["new_facts_version"] = _version(investigation["new_facts_review"])
    return result
