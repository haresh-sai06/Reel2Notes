from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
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

    def chat(
        self,
        model_or_messages: Any,
        messages_or_none: Any = None,
        *,
        images: list[Path] | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
        **_kw: Any,
    ) -> str:
        messages = messages_or_none if messages_or_none is not None else model_or_messages
        prepared = list(messages)
        if images:
            content_parts: list[dict[str, Any]] = []
            for img in images:
                b64 = base64.b64encode(Path(img).read_bytes()).decode("ascii")
                content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
            if prepared and isinstance(prepared[-1].get("content"), str):
                content_parts.insert(0, {"type": "text", "text": prepared[-1]["content"]})
                prepared[-1] = {**prepared[-1], "content": content_parts}
            else:
                prepared.append({"role": "user", "content": content_parts})
        payload: dict[str, Any] = {"model": self._model, "messages": prepared, "temperature": temperature, "stream": False}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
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
        self,
        model_or_messages: Any,
        messages_or_schema: Any = None,
        schema_or_none: Any = None,
        *,
        images: list[Path] | None = None,
        max_retries: int = 2,
        temperature: float = 0.1,
        **_kw: Any,
    ) -> Any:
        """Schema-validated + retry. Accepts (messages, schema) or Ollama-style (model, messages, schema)."""
        if schema_or_none is not None:
            messages: list[dict[str, Any]] = messages_or_schema
            schema: type[T] = schema_or_none
        else:
            messages = model_or_messages
            schema = messages_or_schema

        sys_msg = {"role": "system", "content": "Output ONLY a single JSON object matching the schema. No prose."}
        prepared = list(messages)
        if images:
            content_parts: list[dict[str, Any]] = []
            for img in images:
                b64 = base64.b64encode(Path(img).read_bytes()).decode("ascii")
                content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
            if prepared and isinstance(prepared[-1].get("content"), str):
                content_parts.insert(0, {"type": "text", "text": prepared[-1]["content"]})
                prepared[-1] = {**prepared[-1], "content": content_parts}
            else:
                prepared.append({"role": "user", "content": content_parts})

        def _call(suffix: str) -> str:
            msgs = [sys_msg, *prepared, *([{"role": "user", "content": suffix}] if suffix else [])]
            return self.chat(msgs, temperature=temperature, json_mode=True)

        return run_with_retries(_call, "", schema, max_retries)

    def embed(self, model: str, text: str, **_kw: Any) -> list[float]:
        """Generate an embedding vector via OpenAI-compatible /embeddings endpoint."""
        payload: dict[str, Any] = {"model": model, "input": text}
        if "gemini-embedding" in model:
            payload["dimensions"] = 768
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        url = self._base_url + "/embeddings"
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
            return [float(x) for x in parsed["data"][0]["embedding"]]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise OllamaError(f"unexpected embeddings response: {body[:500]!r}") from exc

    def unload(self, *_a: Any, **_kw: Any) -> None:
        return None
