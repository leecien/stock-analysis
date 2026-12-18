from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass


class AIError(Exception):
    """AI 呼叫失敗（金鑰錯誤、拒答、回傳格式錯誤等）。

    usage：呼叫已產生用量但解析失敗時附上，讓呼叫端照樣入帳（付了錢不能不記）。
    """

    def __init__(self, message: str, usage: "Usage | None" = None):
        super().__init__(message)
        self.usage = usage


def coerce_float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def coerce_int(v, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def coerce_str_list(v, limit: int = 8) -> list[str]:
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()][:limit]


@dataclass
class Usage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


class AIProvider(ABC):
    """所有 AI 供應商共用的介面：給系統提示、使用者內容、JSON Schema，回傳 dict。"""

    name: str = "base"
    is_mock: bool = False

    def __init__(self, conf: dict | None = None):
        self.conf = conf or {}

    def model_for(self, tier: str) -> str:
        return self.conf.get(f"{tier}_model", "")

    @abstractmethod
    def generate_json(
        self, *, tier: str, system: str, user: str, schema: dict, max_tokens: int = 8000
    ) -> tuple[dict, Usage]:
        ...


class MockProvider(AIProvider):
    """模擬 AI：不呼叫任何外部服務。各分析模組看到 is_mock 會改用規則式邏輯。"""

    name = "mock"
    is_mock = True

    def model_for(self, tier: str) -> str:
        return "rule-based"

    def generate_json(self, **kwargs) -> tuple[dict, Usage]:
        raise AIError("MockProvider 不產生 AI 回應，請改用規則式邏輯")


def strict_schema(schema: dict) -> dict:
    """把 schema 轉成 OpenAI strict json_schema 需要的形狀（物件加 additionalProperties: false）。"""
    import copy

    s = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(s)
    return s


def parse_json_text(text: str) -> dict:
    """解析 AI 回傳的 JSON（容忍 ```json 區塊）。"""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise AIError(f"AI 回傳的不是合法 JSON：{e}") from e
    if not isinstance(data, dict):
        raise AIError("AI 回傳的 JSON 不是物件")
    return data
