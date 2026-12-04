from __future__ import annotations

from typing import TYPE_CHECKING

from reel2notes.llm.api_client import ApiChatClient  # noqa: F401
from reel2notes.llm.ollama_client import OllamaClient, OllamaError  # noqa: F401
from reel2notes.llm.validate import SchemaValidationError, run_with_retries, validate_output

if TYPE_CHECKING:
    from reel2notes.config import AppConfig


def make_llm_client(cfg: AppConfig) -> OllamaClient | ApiChatClient:
    """Return ApiChatClient when `llm.backend == 'api'`, else local OllamaClient."""
    if cfg.llm.backend == "api":
        return ApiChatClient(
            base_url=cfg.llm.api_base_url,
            model=cfg.llm.api_model,
            api_key_env=cfg.llm.api_key_env,
            timeout_seconds=cfg.ollama.request_timeout_seconds,
        )
    return OllamaClient(base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds)


def effective_embedding_model(cfg: AppConfig) -> str:
    return cfg.llm.api_embedding_model if cfg.llm.backend == "api" else cfg.ollama.embedding_model


__all__ = [
    "ApiChatClient",
    "OllamaClient",
    "OllamaError",
    "SchemaValidationError",
    "effective_embedding_model",
    "make_llm_client",
    "run_with_retries",
    "validate_output",
]
