"""Hardening: local-only API (DNS rebinding, cross-site writes), log redaction, link safety."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.logging_setup import RedactingFormatter, redact
from app.marketdata.codal import _abs


def test_host_header_must_be_local(client: TestClient) -> None:
    assert client.get("/api/health").status_code in (200, 503)
    r = client.get("/api/health", headers={"host": "attacker.example"})
    assert r.status_code == 403 and "host" in r.json()["detail"].lower()
    assert client.get("/api/health", headers={"host": "127.0.0.1:8000"}).status_code != 403


@pytest.mark.parametrize(
    ("headers", "blocked"),
    [
        ({}, False),  # scripts / curl: no Origin
        ({"origin": "http://localhost:5173"}, False),  # the app's own UI (via the Vite proxy)
        ({"origin": "http://127.0.0.1:5173"}, False),
        ({"origin": "https://attacker.example"}, True),
        ({"origin": "null"}, True),  # sandboxed iframes / data: pages
        ({"sec-fetch-site": "cross-site"}, True),
    ],
)
def test_cross_site_writes_are_refused(client: TestClient, headers, blocked) -> None:
    r = client.post("/api/alerts/acknowledge", headers=headers)
    assert (r.status_code == 403) is blocked, r.text
    # Reads stay allowed (CORS decides whether a page may see them).
    assert client.get("/api/alerts", headers=headers).status_code == 200


def test_redaction_covers_bearer_tokens_keys_and_tracebacks() -> None:
    text = redact("Authorization: Bearer sk-abcdefghijklmnop; gsk_123456789abc; api_key=zz9")
    assert "abcdefghijklmnop" not in text and "123456789abc" not in text and "zz9" not in text
    assert redact("socks5://user:hunter2@proxy:1080") == "socks5://user:***@proxy:1080"
    try:
        raise RuntimeError("proxy https://u:topsecret@h failed")
    except RuntimeError:
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "boom", None, None)
        import sys

        rec.exc_info = sys.exc_info()
    out = RedactingFormatter("%(message)s").format(rec)
    assert "topsecret" not in out and "boom" in out


def test_codal_links_are_https_codal_only() -> None:
    assert _abs("/Reports/Decision.aspx?LetterSerial=x") == (
        "https://www.codal.ir/Reports/Decision.aspx?LetterSerial=x"
    )
    for bad in ("javascript:alert(1)", "data:text/html,x", "https://evil.example/x",
                "http://www.codal.ir/x", "https://codal.ir.evil.example/x"):  # fmt: skip
        assert _abs(bad) is None, bad
