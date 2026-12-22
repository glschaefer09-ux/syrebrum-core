# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""Opt-in remote model adapter for Nebius Token Factory (https://docs.tokenfactory.nebius.com).

Unlike the Ollama adapter, this one sends your prompt off the machine, to
Nebius. Nothing in Core uses it: you have to construct it yourself with a key
from your own Nebius account.

Safe defaults: only Nebius's own HTTPS address is accepted (or a loopback
address, for tests and local gateways). Redirects are never followed, because
one would forward your key. Proxy settings are ignored. There is a call budget
and prompts, output and replies have size caps. The key is read from
NEBIUS_API_KEY when it isn't passed in, and never appears in an error or in
repr().

Models are deny-by-default too: only the ones in allowed_models can be called.
The default list is short. Pass your own to change it.

Wire format: OpenAI-compatible Chat Completions, POST {base}/chat/completions
with "Authorization: Bearer <key>".
"""
from __future__ import annotations

import http.client
import json
import os
import re
import threading
import urllib.error
import urllib.request

from ..contracts import ContractError, json_depth_ok
from .ollama import (
    MAX_PROMPT_CHARS,
    MAX_REPLY_BYTES,
    BudgetExceeded,
    ProviderError,
    _canonical_base_url,
    _NoRedirect,
)

OFFICIAL_BASE_URL = "https://api.tokenfactory.nebius.com/v1"
KEY_ENV = "NEBIUS_API_KEY"
DEFAULT_MODELS = ("openai/gpt-oss-120b", "nvidia/nemotron-3-super-120b-a12b")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

__all__ = ["DEFAULT_MODELS", "KEY_ENV", "OFFICIAL_BASE_URL", "BudgetExceeded", "NebiusProvider", "ProviderError"]


class NebiusProvider:
    def __init__(self, api_key: str | None = None, *, allowed_models: tuple[str, ...] | list[str] = DEFAULT_MODELS,
                 base_url: str = OFFICIAL_BASE_URL, max_calls: int = 100, max_output_tokens: int = 4096,
                 timeout_s: float = 120.0) -> None:
        self.base_url = _base_url(base_url)
        key = api_key if api_key is not None else os.environ.get(KEY_ENV)
        if (not isinstance(key, str) or not 8 <= len(key) <= 4096
                or any(not 33 <= ord(c) <= 126 for c in key)):
            raise ContractError(f"an API key is required (pass api_key or set {KEY_ENV}); "
                                "it must be 8-4096 printable characters without spaces")
        self._key = key
        if (not isinstance(allowed_models, (tuple, list)) or not allowed_models
                or any(not isinstance(m, str) or not _MODEL_RE.fullmatch(m) for m in allowed_models)):
            raise ContractError("allowed_models must be a list of exact model names such as openai/gpt-oss-120b")
        self.allowed_models = frozenset(allowed_models)
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or not 1 <= max_calls <= 100_000:
            raise ContractError("max_calls must be between 1 and 100000")
        if (isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int)
                or not 1 <= max_output_tokens <= 100_000):
            raise ContractError("max_output_tokens must be between 1 and 100000")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 0 < timeout_s <= 600:
            raise ContractError("timeout_s must be a number from 0 to 600 seconds")
        self.max_calls, self.calls, self.timeout_s = max_calls, 0, float(timeout_s)  # timeout is per socket operation
        self.max_output_tokens = max_output_tokens
        self._budget_lock = threading.Lock()

    def __repr__(self) -> str:  # never show the key
        return f"NebiusProvider(base_url={self.base_url!r}, calls={self.calls}/{self.max_calls})"

    def generate(self, model: str, prompt: str, system: str | None = None) -> str:
        if not isinstance(model, str) or model not in self.allowed_models:
            raise ContractError("model is not in allowed_models")
        if not isinstance(prompt, str) or not prompt or len(prompt) > MAX_PROMPT_CHARS:
            raise ContractError(f"prompt must be 1-{MAX_PROMPT_CHARS} characters")
        if system is not None and (not isinstance(system, str) or not system or len(system) > MAX_PROMPT_CHARS):
            raise ContractError(f"system must be 1-{MAX_PROMPT_CHARS} characters")
        with self._budget_lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"call budget of {self.max_calls} used up")
            self.calls += 1
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        data = json.dumps({"model": model, "messages": messages, "stream": False,
                           "max_tokens": self.max_output_tokens}).encode("utf-8")
        req = urllib.request.Request(self.base_url + "/chat/completions", data=data,  # noqa: S310 - checked in __init__
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + self._key}, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        try:
            with opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as exc:  # status only: never echo the server's body or our headers
            code = exc.code
            exc.close()
            raise ProviderError(f"Nebius request failed: HTTP {code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise ProviderError(f"Nebius request failed: {type(exc).__name__}") from None
        if len(raw) > MAX_REPLY_BYTES:
            raise ProviderError("Nebius reply too large")
        try:
            body = raw.decode("utf-8")  # strict: the depth check and the parser must see the same text
        except UnicodeDecodeError:
            raise ProviderError("Nebius reply was not UTF-8") from None
        if not json_depth_ok(body, 16):
            raise ProviderError("Nebius reply is nested too deeply")
        try:
            choice = json.loads(body)["choices"][0]
            text, finish = choice["message"]["content"], choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            raise ProviderError("Nebius reply was not understood") from None
        if finish == "length":  # half an answer must not look like a whole one
            raise ProviderError("Nebius reply was cut off at max_output_tokens")
        if not isinstance(text, str):
            raise ProviderError("Nebius reply was not text")
        return text


def _base_url(base_url: str) -> str:
    """Nebius's own address exactly, or a loopback http(s)://host:port with an optional /v1."""
    if not isinstance(base_url, str):
        raise ContractError("base_url must be a string")
    if base_url == OFFICIAL_BASE_URL:
        return OFFICIAL_BASE_URL
    try:
        return _canonical_base_url(base_url.removesuffix("/v1"), allow_remote=False) + "/v1"
    except ContractError:
        raise ContractError(f"base_url must be {OFFICIAL_BASE_URL} or a loopback address") from None
