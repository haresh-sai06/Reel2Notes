from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, TypeVar

from pydantic import BaseModel

from reel2notes.llm.ollama_client import OllamaError
from reel2notes.llm.validate import run_with_retries

T = TypeVar("T", bound=BaseModel)


class ApiChatClient:
    """OpenAI-compatible /chat/completions client (stdlib urllib). No local GPU model.

    API key read from environment `api_key_env`; never hardcoded or logged.
    Used only for `deep_level_backend: api` (deep-level prompt only).
    """

    def __init__(self, base_url: str, model: str, api_key_env: str = "", timeout_seconds: float = 300.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = os.environ.get(api_key_env, "") if api_key_env else ""
        self._timeout = timeout_seconds

    def chat(self, messages: list[dict[str, Any]], *, temperature: float = 0.1) -> str:
        payload = {"model": self._model, "messages": messages, "temperature": temperature, "stream": False}
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        url = self._base_url + "/chat/completions"
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise OllamaError(f"API HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(f"API unreachable: {exc}") from exc
        try:
            parsed = json.loads(body)
            return str(parsed["choices"][0]["message"]["content"])
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise OllamaError(f"unexpected API response: {body[:500]!r}") from exc

    def chat_validated(
        self, messages: list[dict[str, Any]], schema: type[T], *, max_retries: int, temperature: float = 0.1
    ) -> T:
        """Schema-validated + retry (API providers vary; we validate ourselves)."""
        sys_msg = {"role": "system", "content": "Output ONLY a single JSON object matching the schema. No prose."}

        def _call(suffix: str) -> str:
            msgs = [sys_msg, *messages, *([{"role": "user", "content": suffix}] if suffix else [])]
            return self.chat(msgs, temperature=temperature)

        return run_with_retries(_call, "", schema, max_retries)
