"""LLM 客户端、配置与分析缓存（deepseek，OpenAI 兼容）——发现环节专用。

配置文件是程序的一部分：仓库根 `config.yaml`（gitignore，key 由用户自填；模板见 config.example.yaml）。
"""
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import yaml


class LLMError(Exception):
    pass


@dataclass
class LLMConfig:
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    daily_call_limit: int = 100      # 每天最多调用次数；缓存命中不计入


def load_llm_config(config_path: Path) -> Optional[LLMConfig]:
    """读 <repo>/config.yaml（模板 config.example.yaml）；env DEEPSEEK_API_KEY 优先覆盖 key。"""
    raw = {}
    if Path(config_path).is_file():
        try:
            raw = yaml.safe_load(Path(config_path).read_text()) or {}
        except yaml.YAMLError:
            raw = {}
    llm = raw.get("llm") or {}
    if not isinstance(llm, dict):
        llm = {}
    env_key = os.environ.get("DEEPSEEK_API_KEY")
    api_key = env_key or str(llm.get("api_key") or "")
    if not api_key:
        return None
    return LLMConfig(api_key=api_key,
                     base_url=str(llm.get("base_url", "https://api.deepseek.com")),
                     model=str(llm.get("model", "deepseek-chat")),
                     daily_call_limit=int(llm.get("daily_call_limit", 100)))


class UsageTracker:
    """当日调用计数，落 .data/llm-usage.json（运行数据归 .data/）。"""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "llm-usage.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.today = datetime.now().strftime("%Y-%m-%d")
        self._count = 0
        if self.path.is_file():
            try:
                row = json.loads(self.path.read_text())
                if row.get("date") == self.today:
                    self._count = int(row.get("calls", 0))
            except (json.JSONDecodeError, OSError, ValueError):
                pass

    def calls_today(self) -> int:
        return self._count

    def record_call(self) -> None:
        self._count += 1
        self.path.write_text(json.dumps({"date": self.today, "calls": self._count}))


class DeepSeekClient:
    def __init__(self, config: LLMConfig):
        self.config = config

    def chat(self, messages: List[dict]) -> str:
        body = json.dumps({"model": self.config.model, "messages": messages},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.config.base_url.rstrip('/')}/chat/completions", data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.config.api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise LLMError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            raise LLMError(f"网络/响应错误: {e}") from e
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"响应结构异常: {json.dumps(data, ensure_ascii=False)[:300]}") from e


class AnalysisCache:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "analysis-cache.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._index: dict = {}
        if self.path.is_file():
            for line in self.path.open():
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(row, dict) and "hash" in row:
                    self._index[row["hash"]] = row.get("response")

    def get(self, packet_hash: str) -> Optional[dict]:
        return self._index.get(packet_hash)

    def put(self, packet_hash: str, response: dict) -> None:
        self._index[packet_hash] = response
        with self.path.open("a") as f:
            f.write(json.dumps({"hash": packet_hash, "response": response},
                               ensure_ascii=False) + "\n")


def analyze_packet(packet: dict, client, cache: AnalysisCache) -> dict:
    cached = cache.get(packet["hash"])
    if cached is not None:
        return cached
    from collector.discover import render_prompt      # 延迟导入避免环
    messages = [{"role": "user", "content": render_prompt(packet)}]
    raw = client.chat(messages)
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")                          # 剥围栏
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        response = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return {"error": raw[:500]}
    if isinstance(response, dict):
        cache.put(packet["hash"], response)
        return response
    return {"error": raw[:500]}
