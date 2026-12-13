"""Azure OpenAI chat: luna (fast) and terra (strong). Thin async wrapper over the openai SDK — no framework in the
hot path. When Azure is not configured, callers fall back to deterministic answers (`available()` is False)."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from functools import lru_cache

from app.config import get_settings

log = logging.getLogger(__name__)
_no_temperature: set[str] = set()      # deployments that reject `temperature` (reasoning models)


def available() -> bool:
    return get_settings().azure_configured


@lru_cache
def _client():
    from openai import AsyncAzureOpenAI
    s = get_settings()
    return AsyncAzureOpenAI(azure_endpoint=s.azure_openai_endpoint, api_key=s.azure_openai_api_key.get_secret_value(),
                            api_version=s.azure_openai_api_version, max_retries=1, timeout=30)


def deployment(kind: str) -> str:
    s = get_settings()
    return s.azure_deployment_strong if kind == "strong" else s.azure_deployment_fast


def _kwargs(dep: str, max_tokens: int) -> dict:
    kw = {"model": dep, "max_completion_tokens": max_tokens}
    if dep not in _no_temperature:
        kw["temperature"] = 0
    return kw


async def stream(messages: list[dict], kind: str = "strong", max_tokens: int = 700) -> AsyncIterator[str]:
    dep = deployment(kind)
    from openai import BadRequestError
    try:
        resp = await _client().chat.completions.create(messages=messages, stream=True, **_kwargs(dep, max_tokens))
    except BadRequestError as e:
        if "temperature" not in str(e):
            raise
        _no_temperature.add(dep)
        resp = await _client().chat.completions.create(messages=messages, stream=True, **_kwargs(dep, max_tokens))
    async for chunk in resp:
        if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


async def complete(messages: list[dict], kind: str = "fast", max_tokens: int = 200, json_mode: bool = False) -> str:
    dep = deployment(kind)
    kw = _kwargs(dep, max_tokens)
    if json_mode:
        kw["response_format"] = {"type": "json_object"}
    from openai import BadRequestError
    try:
        r = await _client().chat.completions.create(messages=messages, **kw)
    except BadRequestError as e:
        if "temperature" not in str(e):
            raise
        _no_temperature.add(dep)
        kw.pop("temperature", None)
        r = await _client().chat.completions.create(messages=messages, **kw)
    return r.choices[0].message.content or ""
