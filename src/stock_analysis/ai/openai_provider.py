"""OpenAI（ChatGPT 的 API）。預設不啟用。"""

from __future__ import annotations

import json
import os

from .base import AIError, AIProvider, Usage, parse_json_text, strict_schema


class OpenAIProvider(AIProvider):
    name = "openai"

    def __init__(self, conf: dict):
        super().__init__(conf)
        import openai

        self._openai = openai
        self.client = openai.OpenAI(api_key=os.environ[conf.get("env_key", "OPENAI_API_KEY")])

    def generate_json(self, *, tier, system, user, schema, max_tokens=8000):
        model = self.model_for(tier)
        prompt = f"{user}\n\n請只輸出符合以下 JSON Schema 的 JSON：\n{json.dumps(schema, ensure_ascii=False)}"
        kwargs = dict(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": strict_schema(schema), "strict": True},
            },
            max_completion_tokens=max_tokens,
        )
        effort = self.conf.get(f"{tier}_effort")
        if effort:  # 只有推理模型支援；沒設定就不傳
            kwargs["reasoning_effort"] = effort
        usage = Usage(provider=self.name, model=model)
        try:
            resp = self.client.chat.completions.create(**kwargs)
            u = resp.usage
            cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
            usage.input_tokens = max(0, (getattr(u, "prompt_tokens", 0) or 0) - cached)
            usage.output_tokens = getattr(u, "completion_tokens", 0) or 0
            usage.cache_read_tokens = cached
            if not resp.choices:
                raise AIError("ChatGPT 沒有回傳內容", usage=usage)
            choice = resp.choices[0]
            if choice.finish_reason == "length":
                raise AIError("ChatGPT 回應超過長度上限", usage=usage)
            return parse_json_text(choice.message.content or ""), usage
        except AIError as e:
            raise AIError(str(e), usage=e.usage or usage) from e
        except self._openai.OpenAIError as e:
            raise AIError(f"OpenAI API 錯誤：{e}", usage=usage) from e
        except Exception as e:
            raise AIError(f"OpenAI 回應處理失敗：{e}", usage=usage) from e
