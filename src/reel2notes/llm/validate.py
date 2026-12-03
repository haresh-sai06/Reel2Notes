from __future__ import annotations

import json
from typing import Callable, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class SchemaValidationError(RuntimeError):
    """LLM output failed schema validation after all attempts."""

    def __init__(self, message: str, *, attempts: int, last_error: str, raw_output: str) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.last_error = last_error
        self.raw_output = raw_output


def strip_code_fences(raw: str) -> str:
    """Remove surrounding ```json ... ``` fences if the model added them."""
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def validate_output(raw: str, schema: type[T]) -> T:
    """Parse JSON (tolerating code fences) and validate against `schema`.

    Raises json.JSONDecodeError on non-JSON, pydantic.ValidationError on
    schema mismatch.
    """
    payload = json.loads(strip_code_fences(raw))
    return schema.model_validate(payload)


def build_retry_prompt(original_prompt: str, raw_output: str, error: str) -> str:
    """Augment the original prompt with feedback after an invalid output."""
    return (
        f"{original_prompt}\n\n"
        "---\n"
        "Your previous output was invalid. Output ONLY a single JSON object "
        "matching the required schema. No prose, no code fences.\n"
        f"Validation error:\n{error}\n"
        f"Your previous (invalid) output:\n{raw_output}\n"
    )


def run_with_retries(
    call: Callable[[str], str],
    prompt: str,
    schema: type[T],
    max_retries: int,
) -> T:
    """Call `call(prompt)`, validate, retry up to `max_retries` times on invalid output.

    Total attempts = max_retries + 1. `call` receives the original prompt on
    attempt 1 and a feedback-augmented prompt on retries. Raises
    SchemaValidationError after the final attempt. Exceptions raised by `call`
    itself propagate (they are not schema-validation failures).
    """
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    attempts = max_retries + 1
    current_prompt = prompt
    last_error = ""
    raw_output = ""
    for attempt in range(1, attempts + 1):
        raw_output = call(current_prompt)
        try:
            return validate_output(raw_output, schema)
        except (json.JSONDecodeError, ValidationError) as exc:
            last_error = str(exc)
            current_prompt = build_retry_prompt(prompt, raw_output, last_error)
    raise SchemaValidationError(
        f"model output failed schema validation after {attempts} attempt(s): {last_error}",
        attempts=attempts,
        last_error=last_error,
        raw_output=raw_output,
    )
