from __future__ import annotations

import json
import logging
from typing import Any, Generic, TypeVar

import httpx
from pydantic import BaseModel

from app.config import settings

log = logging.getLogger("leadforge.llm")

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLMResult(Generic[T]):
    def __init__(self, obj: T | None, raw: str, provider: str, tokens: int = 0, cost_usd: float = 0.0):
        self.obj = obj
        self.raw = raw
        self.provider = provider
        self.tokens = tokens
        self.cost_usd = cost_usd


def _extract_json(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)
        raw = raw[1] if len(raw) > 1 else raw[0]
        if raw.startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        return raw[start : end + 1]
    return raw


async def call_json(
    system: str,
    user: str,
    schema: type[T],
    *,
    provider: object = None,
) -> LLMResult[T]:
    provider = provider or settings.LLM_PROVIDER
    raw = ""
    tokens = 0
    cost = 0.0

    # AI provider from the system vault: OpenAI-compatible endpoints and the
    # legacy Ollama native API both work here.
    provider_kind = getattr(provider, "kind", "") if not isinstance(provider, str) else ""
    if provider_kind in {"llm", "ai"}:
        config = dict(getattr(provider, "config", {}) or {})
        flavor = str(config.get("provider") or config.get("type") or "custom").lower()
        base_url = (getattr(provider, "base_url", "") or "").rstrip("/")
        if not base_url and flavor == "openai":
            base_url = "https://api.openai.com/v1"
        if not base_url:
            raise LLMError("AI provider has no Base URL")
        headers = {"Content-Type": "application/json"}
        api_key = getattr(provider, "api_key", None)
        if api_key and flavor != "ollama":
            headers["Authorization"] = f"Bearer {api_key}"
        model = getattr(provider, "model", None) or "default"
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        use_ollama_api = flavor == "ollama" and not base_url.endswith("/v1")
        url = f"{base_url}/api/chat" if use_ollama_api else f"{base_url}/chat/completions"
        request_json: dict[str, object] = {"model": model, "messages": messages}
        if use_ollama_api:
            request_json.update({"stream": False, "format": "json"})
        else:
            request_json["temperature"] = 0.2
        last_err: str | None = None
        for attempt in range(settings.LLM_MAX_RETRIES):
            try:
                async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT) as client:
                    resp = await client.post(url, headers=headers, json=request_json)
                    resp.raise_for_status()
                    payload = resp.json()
                if use_ollama_api:
                    raw = str(payload.get("message", {}).get("content") or "")
                    tokens = 0
                else:
                    raw = str(payload["choices"][0]["message"]["content"] or "")
                    tokens = int(payload.get("usage", {}).get("total_tokens", 0) or 0)
                data = json.loads(_extract_json(raw))
                return LLMResult(schema.model_validate(data), raw, flavor or "custom", tokens, 0.0)
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                log.warning("custom AI attempt %s failed: %s", attempt + 1, last_err)
        raise LLMError(f"custom AI failed after {settings.LLM_MAX_RETRIES} attempts: {last_err}")

    if provider == "openai":
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=settings.LLM_TIMEOUT)
        last_err: str | None = None
        for attempt in range(settings.LLM_MAX_RETRIES):
            try:
                resp = await client.chat.completions.create(
                    model=settings.OPENAI_MODEL,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.2,
                )
                raw = resp.choices[0].message.content or ""
                tokens = getattr(resp.usage, "total_tokens", 0) or 0
                cost = tokens * 0.00000015  # rough placeholder
                data = json.loads(_extract_json(raw))
                return LLMResult(schema.model_validate(data), raw, "openai", tokens, cost)
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                log.warning("openai attempt %s failed: %s", attempt + 1, last_err)
        raise LLMError(f"openai failed after {settings.LLM_MAX_RETRIES} attempts: {last_err}")

    if provider == "ollama":
        last_err = None
        for attempt in range(settings.LLM_MAX_RETRIES):
            try:
                async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT) as client:
                    resp = await client.post(
                        f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/chat",
                        json={
                            "model": settings.OLLAMA_MODEL,
                            "messages": [
                                {"role": "system", "content": system},
                                {"role": "user", "content": user},
                            ],
                            "stream": False,
                            "format": "json",
                        },
                    )
                resp.raise_for_status()
                raw = resp.json().get("message", {}).get("content", "")
                data = json.loads(_extract_json(raw))
                return LLMResult(schema.model_validate(data), raw, "ollama", 0, 0.0)
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                log.warning("ollama attempt %s failed: %s", attempt + 1, last_err)
        raise LLMError(f"ollama failed after {settings.LLM_MAX_RETRIES} attempts: {last_err}")

    # provider == "none": deterministic placeholder, no LLM call
    return LLMResult(None, "", "none", 0, 0.0)


async def call_json_with_failover(
    system: str,
    user: str,
    schema: type[T],
    *,
    db=None,
    provider: object = None,
    providers: list[object] | None = None,
    rotate: bool = True,
) -> LLMResult[T]:
    """Call the rotated AI provider, falling back to the rest of the vault pool.

    A single-provider installation behaves exactly like `call_json`. When the
    vault has multiple configured providers, the first candidate rotates on
    every call and a failed candidate is skipped before the error reaches the
    job planner or the lead scorer.
    """
    if providers is not None:
        candidates: list[object] = list(providers)
    elif provider is not None:
        candidates = [provider]
    elif db is not None:
        from app.services.provider_vault import ai_provider_candidates

        candidates = list(ai_provider_candidates(db, rotate=rotate))
    else:
        candidates = [settings.LLM_PROVIDER]

    errors: list[str] = []
    for candidate in candidates:
        try:
            return await call_json(system, user, schema, provider=candidate)
        except LLMError as exc:
            errors.append(str(exc))
            log.warning("AI candidate failed, trying next provider: %s", exc)
    raise LLMError("All configured AI providers failed: " + " | ".join(errors[-3:]))
