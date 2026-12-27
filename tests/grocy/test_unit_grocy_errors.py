"""Grocy errors reach the caller without the URL, and never hide a booking that went through."""

from __future__ import annotations

import httpx
import pytest

from grocy_mcp.app import create_app
from grocy_mcp.client import GrocyClient, GrocyUnavailableError


def _app(monkeypatch, handler):
    # No Grocy needed: every request goes to the mock transport.
    monkeypatch.setenv("GROCY_URL", "http://grocy.invalid")
    monkeypatch.setenv("GROCY_API_TOKEN", "dummy")
    monkeypatch.setattr("grocy_mcp.config._settings", None)
    monkeypatch.setattr(
        GrocyClient,
        "_make_client",
        lambda self: httpx.Client(
            base_url=self._base_url, transport=httpx.MockTransport(handler)
        ),
    )
    return create_app()


async def _call(app, name, **kwargs):
    _content, meta = await app.call_tool(name, kwargs)
    return meta["result"] if set(meta) == {"result"} else meta


@pytest.mark.asyncio
async def test_bad_gateway_during_name_resolution(monkeypatch):
    app = _app(monkeypatch, lambda request: httpx.Response(502, text="<html>Bad Gateway</html>"))
    result = await _call(
        app,
        "create_quantity_unit_conversion",
        product_name="Tofu",
        from_unit_name="Pack",
        to_unit_name="g",
        factor=400,
    )
    assert result["status"] == "error", result
    assert "502" in result["error"]
    assert "grocy.invalid" not in result["error"]
    assert "suggestion" in result


@pytest.mark.asyncio
async def test_connection_refused(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("Connection refused", request=request)

    app = _app(monkeypatch, refuse)
    result = await _call(app, "get_stock")
    assert result["status"] == "error", result
    assert "not reachable" in result["error"]
    assert "grocy.invalid" not in result["error"]


@pytest.mark.asyncio
async def test_failed_read_after_a_booking_is_no_error(
    call_tool, monkeypatch, api_get, api_post, api_delete, create_product_api, name_factory
):
    """Status "error" after a booking that went through makes an agent book twice."""

    async def call(name, **kwargs):
        with monkeypatch.context() as patch:
            get, post = GrocyClient.get, GrocyClient.post
            posted = []

            def failing_get(self, path, params=None):
                if posted:
                    raise GrocyUnavailableError("Grocy is not reachable (ReadTimeout)")
                return get(self, path, params)

            def recording_post(self, path, body):
                response = post(self, path, body)
                posted.append(path)
                return response

            patch.setattr(GrocyClient, "get", failing_get)
            patch.setattr(GrocyClient, "post", recording_post)
            result = await call_tool(name, **kwargs)
        assert result["status"] == "success", result
        assert "do not repeat" in result["warning"]
        return result

    product = create_product_api(name_factory("flaky"))
    product_id = int(product["id"])
    recipe_id = int(
        api_post("/api/objects/recipes", {"name": name_factory("flaky")})["created_object_id"]
    )
    try:
        api_post(
            "/api/objects/recipes_pos",
            {"recipe_id": recipe_id, "product_id": product_id, "amount": 2},
        )
        await call("add_recipe_missing_to_shopping_list", recipe_id=recipe_id)
        purchase = await call("purchase_product", product_name=product["name"], amount=10)
        assert (purchase["product_name"], purchase["amount"]) == (product["name"], 10)
        await call("open_product", product_id=product_id)
        await call("consume_product", product_id=product_id, amount=3)
        await call("consume_recipe", recipe_id=recipe_id)

        assert api_get(f"/api/stock/products/{product_id}")["stock_amount"] == 10 - 3 - 2
    finally:
        api_delete(f"/api/objects/recipes/{recipe_id}")
        api_delete(f"/api/objects/products/{product_id}")
