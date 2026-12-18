"""Google Gemini。"""

from __future__ import annotations

import json
import os

from .base import AIError, AIProvider, Usage, parse_json_text


class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(self, conf: dict):
        super().__init__(conf)
        from google import genai

        self.client = genai.Client(api_key=os.environ[conf.get("env_key", "GEMINI_API_KEY")])

    def generate_json(self, *, tier, system, user, schema, max_tokens=8000):
        from google.genai import types

        model = self.model_for(tier)
        prompt = f"{user}\n\n請只輸出符合以下 JSON Schema 的 JSON：\n{json.dumps(schema, ensure_ascii=False)}"
        config_kwargs = dict(
            system_instruction=system,
            response_mime_type="application/json",
            max_output_tokens=max_tokens,
        )
        try:
            config = types.GenerateContentConfig(response_json_schema=schema, **config_kwargs)
        except TypeError:
            config = types.GenerateContentConfig(**config_kwargs)
        usage = Usage(provider=self.name, model=model)
        try:
            resp = self.client.models.generate_content(model=model, contents=prompt, config=config)
            meta = resp.usage_metadata
            cached = getattr(meta, "cached_content_token_count", 0) or 0
            # prompt_token_count 已含 cached 部分，扣掉避免重複計費
            usage.input_tokens = max(0, (getattr(meta, "prompt_token_count", 0) or 0) - cached)
            usage.output_tokens = (getattr(meta, "candidates_token_count", 0) or 0) + (
                getattr(meta, "thoughts_token_count", 0) or 0
            )
            usage.cache_read_tokens = cached
            text = resp.text  # 被安全機制擋下時 SDK 在這裡拋 ValueError
            if not text:
                raise AIError("Gemini 沒有回傳內容", usage=usage)
            return parse_json_text(text), usage
        except AIError as e:
            raise AIError(str(e), usage=e.usage or usage) from e
        except Exception as e:  # google-genai 的錯誤類別依版本不同
            raise AIError(f"Gemini API 錯誤：{e}", usage=usage) from e
