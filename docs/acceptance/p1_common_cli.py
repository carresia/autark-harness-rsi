"""在隔离目录回放硬删除入口。仅归一隔离目录前缀后匹配历史请求，不构造共同回答。"""
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from collector.cli import main
from collector.llm import DeepSeekClient, LLMConfig
from docs.acceptance.p1_review_replay import ROOT


def replay():
    log, = ROOT.glob("runs/*/requests.jsonl")
    replies = {}
    for path in (log, ROOT / "merge-time/requests.jsonl", ROOT / "merge-check/requests.jsonl"):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            row = json.loads(line)
            prompt = row["request"]["messages"][-1]["content"]
            replies[prompt] = (path.parent.name, n, row["response"]["choices"][0]["message"]["content"])

    drafts = []
    matched = []
    def offline(client, messages):
        prompt = messages[-1]["content"]
        if prompt.startswith('{"instruction": "联合撰写'):
            if "\n" not in prompt:
                task = json.loads(prompt)
                drafts.append(([r["line"] for r in task["subjects"]], bool(task.get("common_questions"))))
                print("撰写入口数、证据数、提示字节", drafts[-1], len(task["evidence"]), len(prompt.encode()))
            return "{}"
        prompt = prompt.replace(tmp + "/archive/", str(ROOT.relative_to(Path.cwd())) + "/archive/")
        if prompt not in replies:
            print("未匹配的请求摘要", sha256(prompt.encode()).hexdigest())
            return "{}"
        source, index, content = replies[prompt]
        matched.append((source, index))
        print("回放", source, index)
        return content

    with TemporaryDirectory() as tmp:
        data = Path(tmp)
        for line in (ROOT / "inputs.sha256").read_text().splitlines():
            digest, name = line.split("  ")
            if name.startswith("collector/"):
                continue
            src = ROOT.parents[3] / name
            dst = data / src.resolve().relative_to(ROOT.resolve())
            raw = src.read_bytes()
            if sha256(raw).hexdigest() != digest:
                raise ValueError("历史输入已改变")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
        with patch.object(DeepSeekClient, "chat", offline), patch(
                "collector.llm.load_llm_config", return_value=LLMConfig(api_key="offline", model="deepseek-flash")):
            rc = main(["distill", "--skill", "module-design", "--data-dir", tmp, "--common-facts"])
        result, = data.glob("runs/*/result.json")
        batch = json.loads(result.read_text())
        print("各入口行号与处置", [(r["entry"]["line_no"], r["status"]) for r in batch["entries"]])
        if (rc or batch["requests"] or batch["reports"]
                or matched != [(log.parent.name, i) for i in range(1, 10)] + [("merge-time", 1)]
                or drafts != [([857, 857], True), ([696, 699], False)]
                or [r["entry"]["line_no"] for r in batch["entries"] if r["status"] == "停止"] != [696, 699, 857, 857]):
            raise ValueError("未复现预期入口或错误发布")


if __name__ == "__main__":
    replay()
