# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import syrebrum_core
from syrebrum_core.contracts import ContractError
from syrebrum_core.providers.nebius import (
    DEFAULT_MODELS,
    OFFICIAL_BASE_URL,
    BudgetExceeded,
    NebiusProvider,
    ProviderError,
)

KEY = "test-key-not-real-0001"
M = DEFAULT_MODELS[0]
GOOD = json.dumps({"choices": [{"message": {"role": "assistant", "content": "hi"}}]}).encode()


def _fake(body, status=200, location=None):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/v1", seen


def test_official_url_is_the_default():
    assert NebiusProvider(KEY).base_url == OFFICIAL_BASE_URL == "https://api.tokenfactory.nebius.com/v1"


@pytest.mark.parametrize("url", ["http://api.tokenfactory.nebius.com/v1", "https://api.tokenfactory.nebius.com", "https://api.tokenfactory.nebius.com/v1/",
                                 "https://api.tokenfactory.nebius.com.evil.example/v1", "https://evil.example/v1",
                                 "https://api.tokenfactory.nebius.com@127.0.0.1/v1", "http://10.0.0.2:8080/v1",
                                 "http://127.0.0.1.nip.io:8080/v1", "http://127.0.0.1:8080/v2",
                                 "http://127.0.0.1:8080/v1?x=1", "ftp://127.0.0.1/v1", 5, None])
def test_other_hosts_refused(url):
    with pytest.raises(ContractError):
        NebiusProvider(KEY, base_url=url)


@pytest.mark.parametrize("key", ["", "short", "has space in it", "line\nbreak-key", "k" * 4097, 12345678])
def test_bad_keys_refused(key, monkeypatch):
    monkeypatch.delenv("NEBIUS_API_KEY", raising=False)
    with pytest.raises(ContractError):
        NebiusProvider(key)


def test_key_required_and_read_from_env(monkeypatch):
    monkeypatch.delenv("NEBIUS_API_KEY", raising=False)
    with pytest.raises(ContractError):
        NebiusProvider()
    monkeypatch.setenv("NEBIUS_API_KEY", KEY)
    assert KEY not in repr(NebiusProvider())


def test_generate_sends_bearer_key_and_respects_budget():
    srv, url, seen = _fake(GOOD)
    p = NebiusProvider(KEY, base_url=url, max_calls=1)
    assert p.generate("openai/gpt-oss-120b", "hello", system="be brief") == "hi"
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer " + KEY
    assert seen["body"] == {"model": "openai/gpt-oss-120b", "stream": False, "max_tokens": 4096,
                            "messages": [{"role": "system", "content": "be brief"},
                                         {"role": "user", "content": "hello"}]}
    with pytest.raises(BudgetExceeded):
        p.generate("openai/gpt-oss-120b", "hello")
    srv.shutdown()


@pytest.mark.parametrize("body", [b"nope", b"{}", b'{"choices": []}', b'{"choices": [{"message": {"content": 5}}]}',
                                  b'{"choices": [{"message": {"content": null}}]}', b"\xff\xfe",
                                  b"[" * 40 + b"]" * 40])
def test_bad_replies(body):
    srv, url, _ = _fake(body)
    with pytest.raises(ProviderError):
        NebiusProvider(KEY, base_url=url).generate(M, "x")
    srv.shutdown()


def test_http_error_never_leaks_key_or_body():
    srv, url, _ = _fake(("your key " + KEY + " is invalid").encode(), status=401)
    with pytest.raises(ProviderError) as e:
        NebiusProvider(KEY, base_url=url).generate(M, "x")
    assert str(e.value) == "Nebius request failed: HTTP 401"
    assert e.value.__cause__ is None and KEY not in repr(e.value)
    srv.shutdown()


def test_redirect_not_followed():
    other, other_url, other_seen = _fake(GOOD)
    srv, url, _ = _fake(b"", status=307, location=other_url + "/chat/completions")
    with pytest.raises(ProviderError):
        NebiusProvider(KEY, base_url=url).generate(M, "x")
    assert other_seen == {}  # the key was not forwarded
    srv.shutdown()
    other.shutdown()


def test_proxy_ignored(monkeypatch):
    srv, url, seen = _fake(GOOD)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert NebiusProvider(KEY, base_url=url).generate(M, "x") == "hi"
    srv.shutdown()


@pytest.mark.parametrize("kwargs", [{"max_calls": 0}, {"max_calls": True}, {"timeout_s": 0}, {"timeout_s": 601},
                                    {"max_output_tokens": 0}, {"max_output_tokens": True},
                                    {"allowed_models": ()}, {"allowed_models": "openai/gpt-oss-120b"},
                                    {"allowed_models": ["*"]}, {"allowed_models": ["openai/*"]}, {"allowed_models": [5]}])
def test_bad_settings(kwargs):
    with pytest.raises(ContractError):
        NebiusProvider(KEY, **kwargs)


@pytest.mark.parametrize("args", [("bad model!", "x"), (M, ""), (M, "x" * 32_001), (M, "x", "")])
def test_bad_inputs(args):
    with pytest.raises(ContractError):
        NebiusProvider(KEY, base_url="http://127.0.0.1:9/v1").generate(*args)


def test_default_models_are_openai_and_nvidia_only():
    assert {m.split("/")[0] for m in DEFAULT_MODELS} == {"openai", "nvidia"}


@pytest.mark.parametrize("model", ["deepseek-ai/DeepSeek-V3.2", "openai/gpt-oss-120b ", "OPENAI/gpt-oss-120b", "", None, ["x"]])
def test_unlisted_model_is_refused_before_anything_is_sent(model):
    srv, url, seen = _fake(GOOD)
    p = NebiusProvider(KEY, base_url=url)
    with pytest.raises(ContractError):
        p.generate(model, "x")
    assert seen == {} and p.calls == 0
    srv.shutdown()


def test_you_can_list_your_own_models():
    srv, url, seen = _fake(GOOD)
    p = NebiusProvider(KEY, base_url=url, allowed_models=["nvidia/some-model"])
    assert p.generate("nvidia/some-model", "x") == "hi"
    with pytest.raises(ContractError):
        p.generate(M, "x")
    srv.shutdown()


def test_cut_off_reply_is_an_error():
    srv, url, _ = _fake(json.dumps({"choices": [{"message": {"content": "half"}, "finish_reason": "length"}]}).encode())
    with pytest.raises(ProviderError, match="cut off"):
        NebiusProvider(KEY, base_url=url).generate(M, "x")
    srv.shutdown()


def test_oversized_reply_refused():
    srv, url, _ = _fake(b"x" * 1_000_001)
    with pytest.raises(ProviderError, match="too large"):
        NebiusProvider(KEY, base_url=url).generate(M, "x")
    srv.shutdown()


def test_nothing_in_core_turns_it_on():
    src = Path(syrebrum_core.__file__).parent
    users = [f.name for f in src.rglob("*.py") if "nebius" in f.read_text(encoding="utf-8").lower()]
    assert sorted(users) == ["__init__.py", "nebius.py"]  # __init__ only names it in its docstring
