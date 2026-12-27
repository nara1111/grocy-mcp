"""/health and the start-up check, with Grocy replaced by a mock transport."""

from __future__ import annotations

import asyncio
import logging
import threading
import time

import httpx
import pytest
from mcp.server.fastmcp import FastMCP

from grocy_mcp import health
from grocy_mcp.client import GrocyClient

URL = "http://grocy.invalid"
TOKEN = "secret-test-token"


@pytest.fixture
def api(monkeypatch):
    """Client for a server with only /health and /ping; api(handler) sets what Grocy answers."""
    monkeypatch.setenv("GROCY_URL", URL)
    monkeypatch.setenv("GROCY_API_TOKEN", TOKEN)
    monkeypatch.setattr("grocy_mcp.config._settings", None)
    mcp = FastMCP(name="test-health")
    health.register(mcp)

    @mcp.custom_route("/ping", methods=["GET"])
    async def ping(request):
        return health.JSONResponse("pong")

    def _api(handler) -> httpx.AsyncClient:
        monkeypatch.setattr(
            GrocyClient,
            "_make_client",
            lambda self: httpx.Client(
                base_url=self._base_url, headers=self._headers, transport=httpx.MockTransport(handler)
            ),
        )
        transport = httpx.ASGITransport(app=mcp.streamable_http_app())
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    return _api


def _ok(request):
    return httpx.Response(200, json={"grocy_version": {"Version": "4.7.1"}})


def _unknown_host(request):
    raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)


def _invalid_token(request):
    # h11 quotes the header value, e.g. for a token with a trailing space
    raise httpx.LocalProtocolError(f"Illegal header value {TOKEN!r}", request=request)


def _unauthorized(request):
    return httpx.Response(401)


def _other_site(request):
    return httpx.Response(200, html="<html>Not Grocy</html>")


@pytest.mark.asyncio
async def test_health_with_grocy(api):
    res = await api(_ok).get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.json()["grocy"] == "reachable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (_unknown_host, "GrocyUnavailableError"),
        (_unauthorized, "GrocyAPIError"),
        (_other_site, "ValueError"),
    ],
)
async def test_health_stays_200_without_grocy(api, handler, error):
    res = await api(handler).get("/health")
    assert res.status_code == 200
    assert res.json()["grocy"] == "unreachable"
    assert res.json()["error"] == error


@pytest.mark.asyncio
async def test_health_gives_up_on_a_hanging_grocy(api, monkeypatch):
    monkeypatch.setattr(health, "PROBE_TIMEOUT", 0.05)

    def hang(request):
        time.sleep(1)
        return _ok(request)

    res = await api(hang).get("/health")
    assert res.status_code == 200
    assert res.json()["error"] == "TimeoutError"


@pytest.mark.asyncio
async def test_health_does_not_block_other_requests(api):
    other_served = threading.Event()

    def wait_for_other(request):
        assert other_served.wait(3), "the event loop was blocked"
        return _ok(request)

    server = api(wait_for_other)
    pending = asyncio.create_task(server.get("/health"))
    await asyncio.sleep(0.05)  # /health is waiting for Grocy now
    assert (await server.get("/ping")).json() == "pong"
    other_served.set()
    assert (await pending).json()["grocy"] == "reachable"


def test_startup_logs_the_grocy_version(api, caplog):
    api(_ok)
    with caplog.at_level(logging.INFO, "grocy_mcp"):
        health.log_grocy_state()
    assert [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "grocy_mcp"] == [
        ("INFO", "Connected to Grocy 4.7.1")
    ]


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (_unknown_host, "Name or service not known"),
        (_invalid_token, "LocalProtocolError"),
        (_unauthorized, "401"),
        (_other_site, "Grocy's API"),
    ],
)
def test_startup_logs_one_error_with_url_and_reason(api, caplog, handler, reason):
    api(handler)
    with caplog.at_level(logging.INFO, "grocy_mcp"):
        health.log_grocy_state()
    (record,) = [r for r in caplog.records if r.name == "grocy_mcp"]
    assert record.levelname == "ERROR"
    assert URL in record.getMessage()
    assert reason in record.getMessage()
    assert TOKEN not in caplog.text
