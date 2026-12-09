# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from syrebrum_core.contracts import ContractError
from syrebrum_core.providers.meta import (
    OFFICIAL_BASE_URL,
    BudgetExceeded,
    MetaModelProvider,
    ProviderError,
)

KEY = "test-key-not-real-0001"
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
    assert MetaModelProvider(KEY).base_url == OFFICIAL_BASE_URL == "https://api.meta.ai/v1"


@pytest.mark.parametrize("url", ["http://api.meta.ai/v1", "https://api.meta.ai", "https://api.meta.ai/v1/",
                                 "https://api.meta.ai.evil.example/v1", "https://evil.example/v1",
                                 "https://api.meta.ai@127.0.0.1/v1", "http://10.0.0.2:8080/v1",
                                 "http://127.0.0.1.nip.io:8080/v1", "http://127.0.0.1:8080/v2",
                                 "http://127.0.0.1:8080/v1?x=1", "ftp://127.0.0.1/v1", 5, None])
def test_other_hosts_refused(url):
    with pytest.raises(ContractError):
        MetaModelProvider(KEY, base_url=url)


@pytest.mark.parametrize("key", ["", "short", "has space in it", "line\nbreak-key", "k" * 513, 12345678])
def test_bad_keys_refused(key, monkeypatch):
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    with pytest.raises(ContractError):
        MetaModelProvider(key)


def test_key_required_and_read_from_env(monkeypatch):
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    with pytest.raises(ContractError):
        MetaModelProvider()
    monkeypatch.setenv("MODEL_API_KEY", KEY)
    assert KEY not in repr(MetaModelProvider())


def test_generate_sends_bearer_key_and_respects_budget():
    srv, url, seen = _fake(GOOD)
    p = MetaModelProvider(KEY, base_url=url, max_calls=1)
    assert p.generate("muse-spark-1.3", "hello", system="be brief") == "hi"
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer " + KEY
    assert seen["body"] == {"model": "muse-spark-1.3", "stream": False,
                            "messages": [{"role": "system", "content": "be brief"},
                                         {"role": "user", "content": "hello"}]}
    with pytest.raises(BudgetExceeded):
        p.generate("muse-spark-1.3", "hello")
    srv.shutdown()


@pytest.mark.parametrize("body", [b"nope", b"{}", b'{"choices": []}', b'{"choices": [{"message": {"content": 5}}]}',
                                  b'{"choices": [{"message": {"content": null}}]}', b"\xff\xfe",
                                  b"[" * 40 + b"]" * 40])
def test_bad_replies(body):
    srv, url, _ = _fake(body)
    with pytest.raises(ProviderError):
        MetaModelProvider(KEY, base_url=url).generate("m", "x")
    srv.shutdown()


def test_http_error_never_leaks_key_or_body():
    srv, url, _ = _fake(("your key " + KEY + " is invalid").encode(), status=401)
    with pytest.raises(ProviderError) as e:
        MetaModelProvider(KEY, base_url=url).generate("m", "x")
    assert str(e.value) == "Meta Model API request failed: HTTP 401"
    assert e.value.__cause__ is None and KEY not in repr(e.value)
    srv.shutdown()


def test_redirect_not_followed():
    other, other_url, other_seen = _fake(GOOD)
    srv, url, _ = _fake(b"", status=307, location=other_url + "/chat/completions")
    with pytest.raises(ProviderError):
        MetaModelProvider(KEY, base_url=url).generate("m", "x")
    assert other_seen == {}  # the key was not forwarded
    srv.shutdown()
    other.shutdown()


def test_proxy_ignored_by_default(monkeypatch):
    srv, url, seen = _fake(GOOD)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert MetaModelProvider(KEY, base_url=url, allow_proxy=True).generate("m", "x") == "hi"  # loopback: never proxied
    assert MetaModelProvider(KEY, base_url=url).generate("m", "x") == "hi"
    srv.shutdown()


@pytest.mark.parametrize("kwargs", [{"max_calls": 0}, {"max_calls": True}, {"timeout_s": 0}, {"timeout_s": 601},
                                    {"allow_proxy": "yes"}])
def test_bad_settings(kwargs):
    with pytest.raises(ContractError):
        MetaModelProvider(KEY, **kwargs)


@pytest.mark.parametrize("args", [("bad model!", "x"), ("m", ""), ("m", "x" * 32_001), ("m", "x", "")])
def test_bad_inputs(args):
    with pytest.raises(ContractError):
        MetaModelProvider(KEY, base_url="http://127.0.0.1:9/v1").generate(*args)
