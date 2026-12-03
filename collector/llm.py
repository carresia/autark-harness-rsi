"""LLM 客户端与分析缓存（deepseek，OpenAI 兼容）——发现环节专用（拍板点 2 修订版）。"""
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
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


def load_llm_config(data_dir: Path) -> Optional[LLMConfig]:
    env_key = os.environ.get("DEEPSEEK_API_KEY")
    if env_key:
        return LLMConfig(api_key=env_key)
    cfg_file = data_dir / "config.yaml"
    if cfg_file.is_file():
        try:
            raw = yaml.safe_load(cfg_file.read_text()) or {}
        except yaml.YAMLError:
            return None
        llm = raw.get("llm") or {}
        if isinstance(llm, dict) and llm.get("api_key"):
            return LLMConfig(api_key=str(llm["api_key"]),
                             base_url=str(llm.get("base_url", "https://api.deepseek.com")),
                             model=str(llm.get("model", "deepseek-chat")))
    return None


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
