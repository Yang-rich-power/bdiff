"""OpenAI 兼容 chat completions 客户端：urllib 实现、超时、带上限重试。零第三方依赖。"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, api_base: str, api_key: str, model: str, timeout: int = 120, max_retries: int = 2):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries

    def chat(self, system: str, user: str, response_json: bool = True) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
        }
        if response_json:
            payload["response_format"] = {"type": "json_object"}
        body = json.dumps(payload).encode("utf-8")
        url = f"{self.api_base}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                return self._once(url, body)
            except LLMError as e:
                last_err = e
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
        raise LLMError(f"LLM请求失败(重试{self.max_retries}次后): {last_err}")

    def _once(self, url: str, body: bytes) -> str:
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            raise LLMError(f"HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LLMError(f"网络错误: {e}") from e
        except json.JSONDecodeError as e:
            raise LLMError(f"响应非JSON: {e}") from e

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"响应结构异常: {json.dumps(data, ensure_ascii=False)[:300]}") from e
        if not isinstance(content, str) or not content.strip():
            raise LLMError("响应content为空")
        return content

    @staticmethod
    def parse_json_object(text: str) -> dict:
        """剥掉可能的 markdown 代码围栏后解析 JSON 对象。"""
        t = text.strip()
        if t.startswith("```"):
            t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
            t = re.sub(r"\s*```$", "", t)
        try:
            obj = json.loads(t)
        except json.JSONDecodeError as e:
            raise LLMError(f"JSON解析失败: {e}: {t[:200]}") from e
        if not isinstance(obj, dict):
            raise LLMError("顶层不是JSON对象")
        return obj
