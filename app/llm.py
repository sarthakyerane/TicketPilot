"""Bounded Groq -> Ollama requests with validation, cooldown and safe diagnostics."""

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx
from groq import Groq

logger = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    """Both providers are unavailable or could not produce a valid response."""


@dataclass(frozen=True)
class LLMResult:
    content: str
    provider: str
    model: str
    value: Any = None


class LLMService:
    """Shared chain with explicit retry budgets and per-provider cooldown.

    Missing credentials never prevent startup. Invalid structured responses
    receive a repair attempt, then fall through to the next provider.
    """

    def __init__(self, groq_api_key: str | None = None):
        key = os.getenv("GROQ_API_KEY", "") if groq_api_key is None else groq_api_key
        if "PASTE" in key.upper() or "YOUR_" in key.upper():
            key = ""
        self.offline = os.getenv("LLM_OFFLINE", "false").lower() == "true"
        self.groq_model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
        self.ollama_model = os.getenv("OLLAMA_MODEL", "llama3.2:latest")
        self.ollama_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        self.ollama_enabled = os.getenv("OLLAMA_ENABLED", "true").lower() == "true"
        self.timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
        self.ollama_timeout = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "60"))
        self.retries = int(os.getenv("LLM_MAX_RETRIES", "1"))
        self.cooldown = float(os.getenv("LLM_COOLDOWN_SECONDS", "30"))
        if not (0 < self.timeout <= 120 and 0 < self.ollama_timeout <= 300):
            raise ValueError("LLM timeouts must be positive (Groq <=120s, Ollama <=300s).")
        if not (0 <= self.retries <= 2 and 0 <= self.cooldown <= 3600):
            raise ValueError("LLM_MAX_RETRIES must be 0..2 and cooldown 0..3600 seconds.")
        self.groq = Groq(api_key=key, timeout=self.timeout, max_retries=0) if key and not self.offline else None
        self.http = httpx.Client(timeout=self.ollama_timeout, trust_env=False)
        self._lock = threading.Lock()
        self._until = {"groq": 0.0, "ollama": 0.0}
        self._state = {"groq": "unverified", "ollama": "unverified"}

    def _configured(self, provider: str) -> bool:
        return not self.offline and (self.groq is not None if provider == "groq" else self.ollama_enabled)

    def _request(self, provider: str, messages: list[dict], json_mode: bool, max_tokens: int, schema: dict | None = None) -> str:
        if provider == "groq":
            kwargs = {"response_format": {"type": "json_object"}} if json_mode else {}
            if self.groq_model.startswith("openai/gpt-oss"):
                kwargs["reasoning_effort"] = "low"
            response = self.groq.chat.completions.create(
                model=self.groq_model, messages=messages, temperature=0.1,
                max_tokens=max_tokens, **kwargs,
            )
            return response.choices[0].message.content or ""
        payload = {
            "model": self.ollama_model, "messages": messages, "stream": False,
            "options": {"temperature": 0.1, "num_predict": max_tokens},
        }
        if json_mode:
            payload["format"] = schema or "json"
        response = self.http.post(f"{self.ollama_url}/api/chat", json=payload)
        response.raise_for_status()
        return response.json()["message"]["content"]

    def complete(self, messages: list[dict], *, json_mode: bool = False,
                 max_tokens: int = 2048, validator: Callable | None = None, schema: dict | None = None) -> LLMResult:
        if schema:
            messages = [dict(message) for message in messages]
            messages[0]["content"] += "\nOutput JSON schema: " + json.dumps(schema)
        for provider in ("groq", "ollama"):
            with self._lock:
                skip = not self._configured(provider) or time.monotonic() < self._until[provider]
            if skip:
                continue
            attempts = list(messages)
            for attempt in range(self.retries + 1):
                content = ""
                try:
                    content = self._request(provider, attempts, json_mode, max_tokens, schema) if schema else self._request(provider, attempts, json_mode, max_tokens)
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError("Empty model response")
                    value = validator(content) if validator else None
                    with self._lock:
                        self._state[provider] = "available"
                        self._until[provider] = 0
                    model = self.groq_model if provider == "groq" else self.ollama_model
                    return LLMResult(content.strip(), provider, model, value)
                except Exception as exc:
                    # Never log provider bodies, API keys, prompts or ticket contents.
                    logger.warning("LLM provider %s attempt %s failed (%s)", provider, attempt + 1, type(exc).__name__)
                    invalid = isinstance(exc, (ValueError, KeyError, TypeError))
                    if invalid:
                        attempts = list(messages) + [
                            {"role": "assistant", "content": content[:2000] if isinstance(content, str) else ""},
                            {"role": "user", "content": (
                                "Correct the previous response. Validation error: " + str(exc)[:1500] +
                                ". Return only the requested JSON schema, use existing columns and one read-only SQLite query."
                            )},
                        ]
                    status = getattr(exc, "status_code", None)
                    if status is None and isinstance(exc, httpx.HTTPStatusError):
                        status = exc.response.status_code
                    if status in (400, 401, 403, 404):
                        break
                    if attempt < self.retries and not invalid:
                        time.sleep(0.25 * (2 ** attempt))
            with self._lock:
                self._state[provider] = "unavailable"
                self._until[provider] = time.monotonic() + self.cooldown
        raise LLMUnavailable(
            "Groq and Ollama could not answer this question. Check provider settings or try again shortly. "
            "Offline mode supports the documented ticket questions; dashboards and statistical anomalies remain available."
        )

    def status(self) -> dict:
        with self._lock:
            providers = {
                name: {"model": self.groq_model if name == "groq" else self.ollama_model,
                       "state": self._state[name] if self._configured(name) else "disabled",
                       "cooldown_seconds": max(0, round(self._until[name] - time.monotonic(), 1))}
                for name in ("groq", "ollama")
            }
        states = [p["state"] for p in providers.values()]
        state = "available" if "available" in states else "unverified" if "unverified" in states else "unavailable"
        return {"status": state, "chain": ["groq", "ollama"], "providers": providers,
                "offline_catalog_available": True}

    def close(self):
        self.http.close()
        if self.groq:
            self.groq.close()
