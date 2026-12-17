"""Chat LLM: GPT-6.2 luna, on its own key (CHAT_API_KEY), separate from the embedding key. Thin async wrapper over
the openai SDK — no framework in the hot path. Works with an Azure OpenAI resource or an OpenAI-compatible endpoint.
When no chat key is set, callers fall back to deterministic answers (`available()` is False)."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from functools import lru_cache

from openai import Timeout

from app.config import get_settings
from app.llm import usage

log = logging.getLogger(__name__)
_no_temperature: set[str] = set()      # deployments that reject `temperature` (reasoning models)
_no_reasoning: set[str] = set()        # deployments that reject `reasoning_effort` (non-reasoning models)


def available() -> bool:
    return get_settings().chat_configured


def describe_error(e: Exception) -> str:
    """Short, key-free reason for a failed chat call, shown to the user and logged."""
    from openai import APIConnectionError, APITimeoutError, AuthenticationError, NotFoundError, PermissionDeniedError, RateLimitError
    if isinstance(e, AuthenticationError):
        return "the chat API key (CHAT_API_KEY) was rejected by the provider — check it is a valid, active key"
    if isinstance(e, NotFoundError):
        return f"the chat model '{get_settings().chat_model}' (CHAT_MODEL) does not exist or this key has no access to it"
    if isinstance(e, PermissionDeniedError):
        return "the chat API key has no permission for this model or project"
    if isinstance(e, RateLimitError):
        return "the chat model is rate-limited or out of quota"
    if isinstance(e, (APIConnectionError, APITimeoutError)):
        return "the chat model could not be reached (network or endpoint)"
    return f"the chat model call failed ({type(e).__name__})"


# Fail fast so a network blip costs seconds, not minutes: 4 s to connect, 12 s max between streamed chunks (low
# reasoning effort gives the first token in ~2 s). With one retry the worst case is ~30 s, then the grounded fallback.
_TIMEOUT = Timeout(12.0, connect=4.0)


@lru_cache
def _client():
    s = get_settings()
    key = s.chat_api_key.get_secret_value()
    if s.chat_is_azure:
        from openai import AsyncAzureOpenAI
        return AsyncAzureOpenAI(azure_endpoint=s.chat_endpoint, api_key=key, api_version=s.chat_api_version,
                                max_retries=1, timeout=_TIMEOUT)
    from openai import AsyncOpenAI
    return AsyncOpenAI(api_key=key, base_url=s.chat_endpoint or None, max_retries=1, timeout=_TIMEOUT)


def deployment(kind: str) -> str:
    s = get_settings()
    return (s.chat_model_strong or s.chat_model) if kind == "strong" else s.chat_model


def _kwargs(dep: str, max_tokens: int, effort: str | None = None) -> dict:
    kw = {"model": dep, "max_completion_tokens": max_tokens}
    if dep not in _no_temperature:
        kw["temperature"] = 0
    effort = (effort or get_settings().chat_reasoning_effort).strip()
    if effort and dep not in _no_reasoning:
        kw["reasoning_effort"] = effort
    return kw


async def _create(dep: str, max_tokens: int, effort: str | None = None, **extra):
    """chat.completions.create, dropping parameters the deployment rejects (remembered per deployment)."""
    from openai import BadRequestError
    for _ in range(3):
        try:
            return await _client().chat.completions.create(**_kwargs(dep, max_tokens, effort), **extra)
        except BadRequestError as e:
            msg = str(e)
            # no "already known" check: two calls made at the same time can both be rejected, and the second must
            # retry without the parameter too (it is dropped from the next request either way)
            if "temperature" in msg:
                _no_temperature.add(dep)
            elif "reasoning_effort" in msg and effort:
                effort = None             # this call's value is unsupported: use the configured one, remember nothing
            elif "reasoning_effort" in msg:
                _no_reasoning.add(dep)
            else:
                raise
    return await _client().chat.completions.create(**_kwargs(dep, max_tokens, effort), **extra)


async def stream(messages: list[dict], kind: str = "strong", max_tokens: int = 700) -> AsyncIterator[str]:
    dep = deployment(kind)
    resp = await _create(dep, max_tokens, messages=messages, stream=True, stream_options={"include_usage": True})
    async for chunk in resp:
        if getattr(chunk, "usage", None):                     # last chunk carries the token counts
            usage.record_chat(dep, chunk.usage)
        if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


async def complete(messages: list[dict], kind: str = "fast", max_tokens: int = 200, json_mode: bool = False,
                   effort: str | None = None) -> str:
    """effort overrides CHAT_REASONING_EFFORT for this call (e.g. "minimal" for form filling)."""
    extra = {"response_format": {"type": "json_object"}} if json_mode else {}
    dep = deployment(kind)
    r = await _create(dep, max_tokens, effort, messages=messages, **extra)
    usage.record_chat(dep, getattr(r, "usage", None))
    return r.choices[0].message.content or ""


async def warm() -> None:
    """One tiny call at startup so parameter probing (temperature / reasoning_effort) and the TLS connection are
    done before the first user question."""
    if available():
        await complete([{"role": "user", "content": "ok"}], max_tokens=16)
