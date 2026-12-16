"""LLM 客户端、配置与分析缓存（deepseek，OpenAI 兼容）——发现环节专用。

配置文件是程序的一部分：仓库根 `config.yaml`（gitignore，key 由用户自填；模板见 config.example.yaml）。
"""
import hashlib
import fcntl
from tempfile import NamedTemporaryFile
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


# 缓存键的用途前缀：缺陷分析、并案（investigate.py）、根因调查（investigate.py）各用各的键，
# 避免不同用途共用同一个键。实施前写入的分析缓存行没有前缀，读取时回退查一次（见 cached_analysis）。
ANALYSIS_PREFIX = "analysis"


@dataclass
class LLMConfig:
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    daily_token_limit: int = 5_000_000   # 每日 token 上限（输入+输出合计）；缓存命中不计入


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
                     daily_token_limit=int(llm.get("daily_token_limit", 5_000_000)))


class UsageTracker:
    """当日 token 计数（输入+输出合计），落 .data/llm-usage.json（运行数据归 .data/）。"""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "llm-usage.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.today = datetime.now().strftime("%Y-%m-%d")
        self._tokens = 0
        if self.path.is_file():
            try:
                row = json.loads(self.path.read_text())
                if row.get("date") == self.today:
                    self._tokens = int(row.get("tokens", 0))
            except (json.JSONDecodeError, OSError, ValueError):
                pass

    def tokens_today(self) -> int:
        return self._tokens

    def record_tokens(self, n: int) -> None:
        self._tokens += int(n)
        self.path.write_text(json.dumps({"date": self.today, "tokens": self._tokens}))


def extract_usage(data: dict) -> Optional[int]:
    usage = data.get("usage") if isinstance(data, dict) else None
    n = usage.get("total_tokens") if isinstance(usage, dict) else None
    return n if type(n) is int and n > 0 else None


class DeepSeekClient:
    def __init__(self, config: LLMConfig, usage: Optional[UsageTracker] = None):
        self.config = config
        self.usage = usage
        self.batch_limit = None
        self.spent = 0
        self.sent = 0
        self.unknown_usage = False
        self.blocked = None
        self.case_id = None
        self.run = usage.path.parent if usage else None
        self.daily_dir = self.run
        self.failure = None

    def chat(self, messages: List[dict]) -> str:
        from collector.collection import _SECRET
        self.blocked = None
        if not self.run or not self.daily_dir:
            raise LLMError("未指定调用记录目录")
        if self.failure:
            raise LLMError(self.failure)
        if not any("json" in m["content"].lower() for m in messages):
            messages = [{"role": "system", "content": "请仅返回一个 JSON 对象。"}, *messages]
        request = {"model": self.config.model, "messages": messages,
                   "response_format": {"type": "json_object"}}
        encoded = json.dumps(request, ensure_ascii=False).encode()
        if self.config.api_key.encode() in encoded or _SECRET.search(encoded):
            raise LLMError("请求包含疑似凭据，已阻止发送")
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        # 单机各运行目录共享日账。先落盘预留，再发送；进程中断后保留未结记录。
        with (self.daily_dir / "usage.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            day = datetime.now().date().isoformat()
            ledger = self.daily_dir / f"usage-{day}.json"
            state = json.loads(ledger.read_text()) if ledger.exists() else {"used": 0}
            if state.get("pending"):
                self.failure = "上一请求用量未知，核对日账后再试"
                raise LLMError(self.failure)
            reserved = sum(state.get("reservations", {}).values())
            remaining = self.config.daily_token_limit - state["used"] - reserved
            if self.batch_limit is not None:
                remaining = min(remaining, self.batch_limit - self.spent)
            # 以 UTF-8 字节数保守预留输入，外加消息包装开销。
            output = min(65536, remaining - len(encoded) - 256)
            if output <= 0:
                self.blocked = (f"剩余额度 {remaining} token，本次输入按字节保守预留 {len(encoded) + 256} token，"
                                "未发送，未计费")
                raise LLMError(self.blocked)
            request["max_tokens"] = output
            record = dict(started=datetime.now().astimezone().isoformat(), case_id=self.case_id,
                          request=request, service=self.config.base_url)
            def save():
                with NamedTemporaryFile(mode="w", dir=self.daily_dir, delete=False) as tmp:
                    json.dump(state, tmp)
                Path(tmp.name).replace(ledger)
            state["pending"] = dict(started=record["started"], run=self.run.name, reserved=len(encoded) + 256 + output)
            save()
            try:
                req = urllib.request.Request(
                    f"{self.config.base_url.rstrip('/')}/chat/completions",
                    data=json.dumps(request, ensure_ascii=False).encode(),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.config.api_key}"})
                self.sent += 1
                self.unknown_usage = True
                with urllib.request.urlopen(req, timeout=120) as response:
                    data = json.loads(response.read())
                used = extract_usage(data)
                record.update(response=data, tokens=used)
                if used is None:
                    raise LLMError("回包缺少有效用量")
                self.unknown_usage = False
                state["used"] += used
                self.spent += used
                del state["pending"]
                save()
                self.usage.record_tokens(used)
                if used > remaining:
                    raise LLMError("实际消耗超出预留，停止本批")
                if data["choices"][0].get("finish_reason") == "length":
                    raise LLMError("模型输出达到上限，回包不完整")
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise LLMError("响应正文无效")
                return content
            except (LLMError, OSError, ValueError, TypeError, KeyError, IndexError) as exc:
                self.failure = str(exc) if isinstance(exc, LLMError) else f"模型请求失败（{type(exc).__name__}）"
                if isinstance(exc, urllib.error.HTTPError):
                    self.failure = f"模型请求失败（HTTP {exc.code}）"
                    record["http_status"] = exc.code
                    # 服务端可能回显输入。只在本地记录脱敏后的结构化诊断。
                    try:
                        error = json.loads(exc.read(8192))["error"]
                        if isinstance(error, dict):
                            record["diagnostic"] = {
                                k: _SECRET.sub(b"[redacted]", str(error[k]).encode()).decode()[:240]
                                for k in ("type", "code", "message") if error.get(k)}
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                record["error"] = self.failure
                raise LLMError(self.failure) from exc
            finally:
                record["ended"] = datetime.now().astimezone().isoformat()
                with (self.run / "requests.jsonl").open("a") as log:
                    log.write(json.dumps(record, ensure_ascii=False).replace(self.config.api_key, "[已隐藏]") + "\n")


class AnalysisCache:
    """JSONL 响应缓存，默认用于分析；选材通过独立 filename 使用同一实现。

    2026-12-04 起分析缓存键 = packet hash + 实际发出提示词的内容指纹；同日起键带用途前缀
    （analysis: / merge: / investigation:），见 ANALYSIS_PREFIX。

    提示词内容变了（选中的文档不同、行为记录不同等）→ 指纹变 → 自动判定未命中、
    重新调用；提示词没变 → 零调用。旧缓存行没有 prompt_fp 字段时，视为与任何新
    提示词都不匹配（不会误命中旧版本的回答）。
    """

    def __init__(self, data_dir: Path, filename: str = "analysis-cache.jsonl", *, scope=""):
        self.scope = scope
        self.path = data_dir / filename
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._index: dict = {}          # hash -> {"prompt_fp": str, "response": dict}
        if self.path.is_file():
            for line in self.path.open():
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(row, dict) and "hash" in row and row.get("scope", "") == scope:
                    self._index[row["hash"]] = {
                        "prompt_fp": row.get("prompt_fp"), "response": row.get("response")}

    @staticmethod
    def fingerprint(prompt: str) -> str:
        return hashlib.md5(prompt.encode("utf-8")).hexdigest()

    def get(self, packet_hash: str, prompt: Optional[str] = None) -> Optional[dict]:
        """prompt 省略时只按 hash 查（供选材等单哈希键缓存使用）。
        prompt 给出时必须指纹一致才算命中——这是分析材料变化自动失效的唯一判据。"""
        row = self._index.get(packet_hash)
        if row is None:
            return None
        if prompt is None:
            return row.get("response")
        if row.get("prompt_fp") == self.fingerprint(prompt):
            return row.get("response")
        return None

    def put(self, packet_hash: str, response: dict, prompt: str = "") -> None:
        fp = self.fingerprint(prompt)
        self._index[packet_hash] = {"prompt_fp": fp, "response": response}
        with self.path.open("a") as f:
            f.write(json.dumps({"scope": self.scope, "hash": packet_hash, "prompt_fp": fp, "response": response},
                               ensure_ascii=False) + "\n")


def cached_analysis(cache: AnalysisCache, packet_hash: str, prompt: str) -> Optional[dict]:
    """读分析缓存：先查带 analysis: 前缀的键，没有再查不带前缀的旧行。两种都必须提示词指纹一致才算命中。"""
    return (cache.get(f"{ANALYSIS_PREFIX}:{packet_hash}", prompt=prompt)
            or cache.get(packet_hash, prompt=prompt))


def analyze_packet(packet: dict, client, cache: AnalysisCache) -> dict:
    from collector.discover import render_prompt      # 延迟导入避免环
    prompt = render_prompt(packet)
    cached = cached_analysis(cache, packet["hash"], prompt)
    if cached is not None:
        return cached
    messages = [{"role": "user", "content": prompt}]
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
        cache.put(f"{ANALYSIS_PREFIX}:{packet['hash']}", response, prompt=prompt)
        return response
    return {"error": raw[:500]}
