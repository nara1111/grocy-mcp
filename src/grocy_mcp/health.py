"""
Health check endpoint for Grocy MCP server, and the check of Grocy at start-up.

/health answers 200 as long as this server serves, with Grocy's state in the
body: HA Supervisor restarts the add-on on any error status, and a restart
cannot fix Grocy.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .client import GrocyClient
from .config import get_settings

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

log = logging.getLogger("grocy_mcp")

PROBE_TIMEOUT = 5.0  # seconds; HA Supervisor gives /health 10 s


def _grocy_version() -> str:
    """Grocy's version; raises when Grocy is unreachable or rejects the token."""
    info = GrocyClient(timeout=PROBE_TIMEOUT).get("/api/system/info")
    if not isinstance(info, dict) or "grocy_version" not in info:
        raise ValueError("the answer does not come from Grocy's API")
    return info["grocy_version"]["Version"]


def _reason(exc: Exception) -> str:
    """Why the probe failed; the detail of a ConnectError (DNS, refused) is in the cause.

    Other causes stay out of the log: a LocalProtocolError quotes an invalid token.
    """
    cause = exc.__cause__ if isinstance(exc.__cause__, httpx.ConnectError) else None
    return str(cause or exc) or type(exc).__name__


def log_grocy_state() -> None:
    """Log Grocy's version or why Grocy cannot be used."""
    try:
        log.info("Connected to Grocy %s", _grocy_version())
    except Exception as e:
        log.error("Cannot use Grocy at %s: %s", get_settings().grocy_url, _reason(e))


def register(mcp: FastMCP) -> None:
    """Register health check endpoint."""

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(request: Request) -> JSONResponse:
        """Health check endpoint used by HA Supervisor."""
        try:
            # httpx's timeout is per phase (connect, read) and leaves out DNS; wait_for caps the sum.
            await asyncio.wait_for(asyncio.to_thread(_grocy_version), PROBE_TIMEOUT)
            return JSONResponse({"status": "ok", "grocy": "reachable", "version": __version__})
        except Exception as e:
            log.warning("Health check: cannot use Grocy: %s", _reason(e))
            return JSONResponse(
                {
                    "status": "degraded",
                    "grocy": "unreachable",
                    "error": type(e).__name__,
                    "version": __version__,
                }
            )
