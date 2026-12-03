from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, TypeVar

from pydantic import BaseModel

from reel2notes.llm.validate import run_with_retries

T = TypeVar("T", bound=BaseModel)


def _messages_with_feedback(base_messages: list[dict[str, Any]], feedback: str) -> list[dict[str, Any]]:
    """Append a user message carrying schema-validation feedback on retries."""
    if not feedback:
        return list(base_messages)
    return [*base_messages, {"role": "user", "content": feedback}]


class OllamaError(RuntimeError):
    """Ollama request failed or returned an unexpected payload."""


class OllamaClient:
    """Minimal Ollama HTTP client (stdlib only).

    Uses POST /api/generate with structured output (`format` = JSON schema)
    and `keep_alive` to control model residency. `unload` sends keep_alive=0.
    """

    def __init__(self, base_url: str, timeout_seconds: float = 300.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def generate(
        self,
        model: str,
        prompt: str,
        *,
        system: str | None = None,
        format_schema: dict[str, Any] | None = None,
        temperature: float = 0.1,
        keep_alive: str | int = "5m",
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "temperature": temperature,
            "keep_alive": keep_alive,
        }
        if system is not None:
            payload["system"] = system
        if format_schema is not None:
            payload["format"] = format_schema
        response = self._post("/api/generate", payload)
        text = response.get("response")
        if not isinstance(text, str):
            raise OllamaError(f"Ollama response missing 'response' string: {response!r}")
        return text

    def embed(self, model: str, text: str, keep_alive: str | int = "5m") -> list[float]:
        """POST /api/embeddings -> embedding vector. One model at a time (caller unloads)."""
        response = self._post(
            "/api/embeddings",
            {"model": model, "prompt": text, "keep_alive": keep_alive},
        )
        vector = response.get("embedding")
        if not isinstance(vector, list) or not vector or not all(isinstance(x, (int, float)) for x in vector):
            raise OllamaError(f"Ollama embeddings response missing 'embedding': {response!r}")
        return [float(x) for x in vector]

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        format_schema: dict[str, Any] | None = None,
        keep_alive: str | int = "5m",
        temperature: float = 0.1,
    ) -> str:
        """POST /api/chat. Messages may include `images` (base64) for vision models.

        Returns the assistant message content. Raises OllamaError on transport
        failure or unexpected payload.
        """
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": keep_alive,
            "options": {"temperature": temperature},
        }
        if format_schema is not None:
            payload["format"] = format_schema
        response = self._post("/api/chat", payload)
        message = response.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise OllamaError(f"Ollama chat response missing message.content: {response!r}")
        return message["content"]

    def chat_validated(
        self,
        model: str,
        messages: list[dict[str, Any]],
        schema: type[T],
        *,
        max_retries: int,
        format_schema: dict[str, Any] | None = None,
        keep_alive: str | int = "5m",
        temperature: float = 0.1,
    ) -> T:
        """chat + JSON-schema `format` + validate; retry up to max_retries on invalid output."""
        schema_dict = format_schema if format_schema is not None else schema.model_json_schema()
        base_messages = list(messages)
        return run_with_retries(
            lambda p: self.chat(
                model,
                _messages_with_feedback(base_messages, p),
                format_schema=schema_dict,
                keep_alive=keep_alive,
                temperature=temperature,
            ),
            "",
            schema,
            max_retries,
        )

    def unload(self, model: str, keep_alive: int = 0) -> None:
        """Ask Ollama to unload the model (keep_alive=0). Never raises."""
        try:
            self._post("/api/generate", {"model": model, "prompt": "", "keep_alive": keep_alive})
        except OllamaError:
            pass  # cleanup best-effort

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = self._base_url + path
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise OllamaError(f"Ollama HTTP {exc.code} at {url}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(f"Ollama unreachable at {url}: {exc}") from exc
        except TimeoutError as exc:
            raise OllamaError(f"Ollama request timed out at {url}: {exc}") from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Ollama returned non-JSON body: {body[:500]!r}") from exc
        if not isinstance(parsed, dict):
            raise OllamaError(f"Ollama returned non-object JSON: {parsed!r}")
        return parsed
