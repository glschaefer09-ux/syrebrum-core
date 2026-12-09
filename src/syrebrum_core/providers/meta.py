# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""Opt-in remote model adapter for Meta Model API (https://dev.meta.ai/docs).

Unlike the Ollama adapter this one sends your prompt off the machine, to
api.meta.ai. Nothing uses it unless you construct it yourself and supply a key.

Safe defaults: the only remote host accepted is the official one over HTTPS
(a loopback address is accepted for tests and local gateways), redirects are
never followed (a redirect would forward your key to another host), proxies
are ignored unless you opt in, there is a call budget, and prompts and replies
have size caps. The key is read from MODEL_API_KEY when not passed in, and is
never placed in an error message or in repr().

Wire format: OpenAI-compatible Chat Completions, POST {base}/chat/completions
with "Authorization: Bearer <key>".
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import urllib.error
import urllib.request

from ..contracts import ContractError, check_id, json_depth_ok
from .ollama import (
    MAX_PROMPT_CHARS,
    MAX_REPLY_BYTES,
    BudgetExceeded,
    ProviderError,
    _canonical_base_url,
    _NoRedirect,
)

OFFICIAL_BASE_URL = "https://api.meta.ai/v1"
KEY_ENV = "MODEL_API_KEY"

__all__ = ["OFFICIAL_BASE_URL", "KEY_ENV", "MetaModelProvider", "BudgetExceeded", "ProviderError"]


class MetaModelProvider:
    def __init__(self, api_key: str | None = None, *, base_url: str = OFFICIAL_BASE_URL, max_calls: int = 100,
                 timeout_s: float = 120.0, allow_proxy: bool = False) -> None:
        if type(allow_proxy) is not bool:
            raise ContractError("allow_proxy must be True or False (parse config strings yourself)")
        self.base_url = _base_url(base_url)
        key = api_key if api_key is not None else os.environ.get(KEY_ENV)
        if (not isinstance(key, str) or not 8 <= len(key) <= 512
                or any(not 33 <= ord(c) <= 126 for c in key)):
            raise ContractError(f"an API key is required (pass api_key or set {KEY_ENV}); "
                                "it must be 8-512 printable characters without spaces")
        self._key = key
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or not 1 <= max_calls <= 100_000:
            raise ContractError("max_calls must be between 1 and 100000")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 0 < timeout_s <= 600:
            raise ContractError("timeout_s must be a number from 0 to 600 seconds")
        self.max_calls, self.calls, self.timeout_s = max_calls, 0, float(timeout_s)
        # A proxy is only ever used for the official HTTPS host, never for loopback.
        self._proxy = allow_proxy and self.base_url == OFFICIAL_BASE_URL
        self._budget_lock = threading.Lock()

    def __repr__(self) -> str:  # never show the key
        return f"MetaModelProvider(base_url={self.base_url!r}, calls={self.calls}/{self.max_calls})"

    def generate(self, model: str, prompt: str, system: str | None = None) -> str:
        check_id("model", model)
        if not isinstance(prompt, str) or not prompt or len(prompt) > MAX_PROMPT_CHARS:
            raise ContractError(f"prompt must be 1-{MAX_PROMPT_CHARS} characters")
        if system is not None and (not isinstance(system, str) or not system or len(system) > MAX_PROMPT_CHARS):
            raise ContractError(f"system must be 1-{MAX_PROMPT_CHARS} characters")
        with self._budget_lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"call budget of {self.max_calls} used up")
            self.calls += 1
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        try:
            data = json.dumps({"model": model, "messages": messages, "stream": False}).encode("utf-8")
        except UnicodeEncodeError:
            raise ContractError("prompt is not valid Unicode") from None
        req = urllib.request.Request(self.base_url + "/chat/completions", data=data,  # noqa: S310 - checked in __init__
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + self._key}, method="POST")
        handlers = [_NoRedirect] if self._proxy else [urllib.request.ProxyHandler({}), _NoRedirect]
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as exc:  # status only: never echo the server's body or our headers
            raise ProviderError(f"Meta Model API request failed: HTTP {exc.code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise ProviderError(f"Meta Model API request failed: {type(exc).__name__}") from None
        if len(raw) > MAX_REPLY_BYTES:
            raise ProviderError("Meta Model API reply too large")
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ProviderError("Meta Model API reply was not UTF-8") from None
        if not json_depth_ok(body, 16):
            raise ProviderError("Meta Model API reply is nested too deeply")
        try:
            text = json.loads(body)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            raise ProviderError("Meta Model API reply was not understood") from None
        if not isinstance(text, str):
            raise ProviderError("Meta Model API reply was not text")
        return text


def _base_url(base_url: str) -> str:
    """The official URL exactly, or a loopback http(s)://host:port with an optional /v1."""
    if base_url == OFFICIAL_BASE_URL:
        return OFFICIAL_BASE_URL
    if not isinstance(base_url, str):
        raise ContractError("base_url must be a string")
    root = base_url[:-3] if base_url.endswith("/v1") else base_url
    try:
        return _canonical_base_url(root, allow_remote=False) + "/v1"
    except ContractError:
        raise ContractError(f"base_url must be {OFFICIAL_BASE_URL} or a loopback address") from None
