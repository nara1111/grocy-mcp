"""update_product unit changes, delete_product and merge_products."""

from __future__ import annotations

from typing import Any

import pytest

from grocy_mcp.client import GrocyAPIError, GrocyClient


def _unit_ids(api_get) -> dict[str, int]:
    units = {u["name"]: int(u["id"]) for u in api_get("/api/objects/quantity_units")}
    if not {"g", "ml", "pack"} <= set(units):
        pytest.skip("Units 'g', 'ml' and 'pack' required; seed data required")
    return units


@pytest.fixture
def make_product(api_post, api_delete, client, default_location_id, name_factory):
    created: list[int] = []

    def _make(unit_id: int, prefix: str = "Mustard") -> dict[str, Any]:
        name = name_factory(prefix)
        body: dict[str, Any] = {
            "name": name,
            "qu_id_stock": unit_id,
            "qu_id_purchase": unit_id,
            "qu_id_consume": unit_id,
            "qu_id_price": unit_id,
        }
        if default_location_id is not None:
            body["location_id"] = default_location_id
        pid = int(api_post("/api/objects/products", body)["created_object_id"])
        created.append(pid)
        return {"id": pid, "name": name}

    yield _make
    for pid in created:
        if client.get(f"/api/objects/products/{pid}").status_code == 404:
            continue  # deleted by the test
        api_delete(f"/api/objects/products/{pid}")


@pytest.mark.asyncio
async def test_update_product_changes_stock_unit_without_stock(
    call_tool, api_get, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["ml"])

    result = await call_tool("update_product", product_id=product["id"], qu_stock_name="g")

    assert result["status"] == "success", result
    # Purchase and consume units that were the old stock unit follow it.
    row = api_get(f"/api/objects/products/{product['id']}")
    assert (row["qu_id_stock"], row["qu_id_purchase"], row["qu_id_consume"]) == (
        units["g"],
        units["g"],
        units["g"],
    )
    assert result["product"]["qu_stock_name"] == "g"


@pytest.mark.asyncio
async def test_update_product_adjusts_amounts_to_the_new_stock_unit(
    call_tool, api_get, api_post, api_put, make_product
):
    units = _unit_ids(api_get)

    def rice() -> int:
        pid = make_product(units["g"], prefix="Rice")["id"]
        api_put(
            f"/api/objects/products/{pid}",
            {"min_stock_amount": 700, "quick_consume_amount": 100},
        )
        return pid

    def convert(pid: int) -> None:
        api_post(
            "/api/objects/quantity_unit_conversions",
            {"product_id": pid, "from_qu_id": units["pack"], "to_qu_id": units["g"], "factor": 500},
        )

    pid = rice()
    convert(pid)
    result = await call_tool("update_product", product_id=pid, qu_stock_name="pack")
    assert result["status"] == "success", result
    assert result["adjusted"] == {
        "min_stock_amount": {"old": 700, "new": 1.4},
        "quick_consume_amount": {"old": 100, "new": 1},
    }, result
    row = api_get(f"/api/objects/products/{pid}")
    assert (row["min_stock_amount"], row["quick_consume_amount"], row["quick_open_amount"]) == (
        1.4,
        1,
        1,
    )

    # Values given in the call are in the new unit and stay as given.
    pid = rice()
    convert(pid)
    given = {
        "min_stock_amount": 2,
        "quick_consume_amount": 0.5,
        "quick_open_amount": 2,
        "calories": 1800,
    }
    result = await call_tool("update_product", product_id=pid, qu_stock_name="pack", **given)
    assert "adjusted" not in result, result
    assert given.items() <= api_get(f"/api/objects/products/{pid}").items()

    # Without a real conversion (here only Grocy's 1:1 one) the minimum is not guessed.
    pid = rice()
    api_put(f"/api/objects/products/{pid}", {"qu_id_purchase": units["pack"]})
    result = await call_tool("update_product", product_id=pid, qu_stock_name="pack")
    assert result["status"] == "success", result
    assert set(result["adjusted"]) == {"quick_consume_amount"}, result
    assert any("700 pack instead of 700 g" in w for w in result["warnings"]), result
    assert api_get(f"/api/objects/products/{pid}")["min_stock_amount"] == 700

    # A factor given in the same call already counts for the amounts.
    pid = make_product(units["pack"], prefix="Rice")["id"]
    api_put(f"/api/objects/products/{pid}", {"min_stock_amount": 2, "calories": 1800})
    result = await call_tool(
        "update_product",
        product_id=pid,
        qu_stock_name="g",
        qu_purchase_name="pack",
        purchase_to_stock_factor=500,
    )
    assert result["adjusted"] == {"min_stock_amount": {"old": 2, "new": 1000}}, result
    assert "warnings" not in result, result
    row = api_get(f"/api/objects/products/{pid}")
    assert (row["min_stock_amount"], row["calories"]) == (1000, pytest.approx(3.6))


@pytest.mark.asyncio
async def test_update_product_sets_purchase_unit_with_factor(
    call_tool, api_get, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["g"])

    result = await call_tool(
        "update_product",
        product_id=product["id"],
        qu_purchase_name="pack",
        purchase_to_stock_factor=250,
    )

    assert result["status"] == "success", result
    assert "warnings" not in result, result
    conversions = api_get(
        "/api/objects/quantity_unit_conversions",
        params={"query[]": f"product_id={product['id']}"},
    )
    assert any(
        (c["from_qu_id"], c["to_qu_id"], float(c["factor"]))
        == (units["pack"], units["g"], 250.0)
        for c in conversions
    ), conversions

    # Without a factor the 1:1 placeholder is reported.
    other = make_product(units["g"])
    result = await call_tool("update_product", product_id=other["id"], qu_purchase_name="pack")
    assert result["status"] == "success", result
    assert any("1 pack = 1 g" in w for w in result["warnings"]), result


@pytest.mark.asyncio
async def test_update_product_refuses_stock_unit_change_with_stock(
    call_tool, api_get, api_post, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["ml"])
    api_post(f"/api/stock/products/{product['id']}/add", {"amount": 200})

    result = await call_tool("update_product", product_id=product["id"], qu_stock_name="g")

    assert result["status"] == "error", result
    assert "200 ml" in result["error"], result
    assert api_get(f"/api/objects/products/{product['id']}")["qu_id_stock"] == units["ml"]


@pytest.mark.asyncio
async def test_update_product_once_stocked_needs_a_conversion(
    call_tool, api_get, api_post, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["g"], prefix="Pickled radish")
    api_post(f"/api/stock/products/{product['id']}/add", {"amount": 300})
    api_post(f"/api/stock/products/{product['id']}/consume", {"amount": 300})

    result = await call_tool(
        "update_product", product_id=product["id"], qu_stock_name="pack"
    )
    assert result["status"] == "error", result
    assert "create_quantity_unit_conversion" in result["suggestion"], result

    created = await call_tool(
        "create_quantity_unit_conversion",
        from_unit_name="pack",
        to_unit_name="g",
        factor=300,
        product_id=product["id"],
    )
    assert created["status"] in {"success", "updated"}, created
    result = await call_tool(
        "update_product", product_id=product["id"], qu_stock_name="pack"
    )
    assert result["status"] == "success", result
    assert api_get(f"/api/objects/products/{product['id']}")["qu_id_stock"] == units["pack"]


@pytest.mark.asyncio
async def test_delete_product(call_tool, api_get, client, make_product):
    units = _unit_ids(api_get)
    product = make_product(units["g"], prefix="Duplicate")

    result = await call_tool("delete_product", product_name=product["name"])

    assert result["status"] == "success", result
    assert result["deleted"] == {"id": product["id"], "name": product["name"]}
    assert client.get(f"/api/objects/products/{product['id']}").status_code == 404


@pytest.mark.asyncio
async def test_delete_product_refuses_with_stock(
    call_tool, api_get, api_post, client, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["g"], prefix="Stocked")
    api_post(f"/api/stock/products/{product['id']}/add", {"amount": 5})

    result = await call_tool("delete_product", product_id=product["id"])

    assert result["status"] == "error", result
    assert "5 g" in result["error"], result
    assert client.get(f"/api/objects/products/{product['id']}").status_code == 200


@pytest.mark.asyncio
async def test_delete_product_names_references_and_force_deletes(
    call_tool, api_get, api_post, client, make_product
):
    units = _unit_ids(api_get)
    product = make_product(units["g"], prefix="Referenced")
    child = make_product(units["g"], prefix="Referenced child")
    client.put(
        f"/api/objects/products/{child['id']}", json={"parent_product_id": product["id"]}
    ).raise_for_status()
    entry = api_post("/api/objects/shopping_list", {"product_id": product["id"], "amount": 1})

    result = await call_tool("delete_product", product_id=product["id"])
    assert result["status"] == "error", result
    assert result["references"] == {
        "shopping_list_entries": 1,
        "child_products": [child["name"]],
    }, result
    assert client.get(f"/api/objects/products/{product['id']}").status_code == 200

    result = await call_tool("delete_product", product_id=product["id"], force=True)
    assert result["status"] == "success", result
    assert client.get(f"/api/objects/products/{product['id']}").status_code == 404
    assert (
        client.get(f"/api/objects/shopping_list/{entry['created_object_id']}").status_code
        == 404
    )
    assert api_get(f"/api/objects/products/{child['id']}")["parent_product_id"] is None


def _rows(api_get, entity: str, pid: int) -> list[dict[str, Any]]:
    return api_get(f"/api/objects/{entity}", params={"query[]": f"product_id={pid}"})


def _factors(api_get, pid: int) -> set[tuple[int, int, float]]:
    return {
        (c["from_qu_id"], c["to_qu_id"], float(c["factor"]))
        for c in _rows(api_get, "quantity_unit_conversions", pid)
    }


@pytest.mark.asyncio
async def test_merge_products_moves_everything(
    call_tool, api_get, api_post, api_put, api_delete, client, make_product, name_factory
):
    units = _unit_ids(api_get)
    keep = make_product(units["g"], prefix="Oat flakes")
    remove = make_product(units["g"], prefix="Rolled oats")
    for product in (keep, remove):
        # Both get Grocy's 1:1 conversion, over which Grocy's own merge fails.
        api_put(f"/api/objects/products/{product['id']}", {"qu_id_purchase": units["pack"]})
    api_post(f"/api/stock/products/{keep['id']}/add", {"amount": 100})
    api_post(
        f"/api/stock/products/{remove['id']}/add",
        {"amount": 500, "best_before_date": "2031-05-01", "price": 0.004},
    )
    api_post(f"/api/stock/products/{remove['id']}/open", {"amount": 500})
    code = name_factory("merge-code")
    api_post(
        "/api/objects/product_barcodes",
        {"product_id": remove["id"], "barcode": code, "qu_id": units["g"], "amount": 500, "note": "whole grain"},
    )
    recipe = int(
        api_post("/api/objects/recipes", {"name": name_factory("Porridge")})["created_object_id"]
    )
    try:
        for product, amount in ((keep, 20), (remove, 80)):
            api_post(
                "/api/objects/recipes_pos",
                {"recipe_id": recipe, "product_id": product["id"], "amount": amount, "qu_id": units["g"]},
            )
        journal = [r["id"] for p in (keep, remove) for r in _rows(api_get, "stock_log", p["id"])]

        result = await call_tool(
            "merge_products",
            keep_product_name=keep["name"],
            remove_product_name=remove["name"],
        )

        assert result == {
            "status": "success",
            "kept": keep,
            "removed": remove,
        }
        assert client.get(f"/api/objects/products/{remove['id']}").status_code == 404
        moved = next(r for r in _rows(api_get, "stock", keep["id"]) if r["amount"] == 500)
        assert (moved["best_before_date"], moved["price"], moved["open"]) == ("2031-05-01", 0.004, 1)
        assert api_get(f"/api/stock/products/{keep['id']}")["stock_amount"] == 600
        assert sorted(r["id"] for r in _rows(api_get, "stock_log", keep["id"])) == sorted(journal)
        barcode = _rows(api_get, "product_barcodes", keep["id"])[0]
        assert (barcode["barcode"], barcode["amount"], barcode["note"]) == (code, 500, "whole grain")
        assert sorted(r["amount"] for r in _rows(api_get, "recipes_pos", keep["id"])) == [20, 80]
        assert _factors(api_get, keep["id"]) == {
            (units["pack"], units["g"], 1.0),
            (units["g"], units["pack"], 1.0),
        }
    finally:
        api_delete(f"/api/objects/recipes/{recipe}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kept, removed",
    [
        # 1 g is Grocy's 1:1 placeholder; 0.5 kg reaches g through kg -> g.
        ((500, "g"), (1, "g")),
        ((500, "g"), (500, "g")),
        ((0.5, "kg"), (1, "g")),
        ((0.5, "kg"), (500, "g")),
    ],
)
async def test_merge_products_keeps_the_real_conversion(
    call_tool, api_get, api_post, make_product, kept, removed
):
    units = _unit_ids(api_get)
    keep, remove = make_product(units["g"]), make_product(units["g"])
    for product, (factor, unit) in ((keep, kept), (remove, removed)):
        for from_unit, to_unit, value in (("pack", unit, factor), ("kg", "g", 1000)):
            api_post(
                "/api/objects/quantity_unit_conversions",
                {
                    "product_id": product["id"],
                    "from_qu_id": units[from_unit],
                    "to_qu_id": units[to_unit],
                    "factor": value,
                },
            )

    result = await call_tool(
        "merge_products", keep_product_id=keep["id"], remove_product_id=remove["id"]
    )

    assert result["status"] == "success", result
    resolved = {
        (r["from_qu_id"], r["to_qu_id"]): r["factor"]
        for r in _rows(api_get, "quantity_unit_conversions_resolved", keep["id"])
    }
    assert resolved[units["pack"], units["g"]] == 500
    assert resolved[units["g"], units["pack"]] == 0.002


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["stock unit", "package size", "placeholder", "child", "inactive", "same", "grocy error"]
)
async def test_merge_products_refused_changes_nothing(
    call_tool, api_get, api_post, api_put, make_product, monkeypatch, case
):
    units = _unit_ids(api_get)
    keep = make_product(units["g"], prefix="Passata")
    remove = make_product(units["pack" if case == "stock unit" else "g"], prefix="Tomato puree")
    child = make_product(units["g"], prefix="Chunky passata")
    kept_factor = {"package size": 400, "placeholder": 1}.get(case, 500)
    for product, factor in ((keep, kept_factor), (remove, 500)):
        api_post(
            "/api/objects/quantity_unit_conversions",
            {"product_id": product["id"], "from_qu_id": units["pack"], "to_qu_id": units["g"], "factor": factor},
        )
    api_post(f"/api/stock/products/{remove['id']}/add", {"amount": 3})
    if case == "child":
        api_put(f"/api/objects/products/{child['id']}", {"parent_product_id": remove["id"]})
    elif case == "inactive":
        api_put(f"/api/objects/products/{keep['id']}", {"active": 0})
    elif case == "grocy error":
        post = GrocyClient.post

        def failing_merge(self, path, body):
            if "/merge/" in path:
                raise GrocyAPIError("database is locked", request=None, response=None)  # type: ignore[arg-type]
            return post(self, path, body)

        monkeypatch.setattr(GrocyClient, "post", failing_merge)

    def state() -> list[Any]:
        return [
            (
                api_get(f"/api/objects/products/{p['id']}"),
                _rows(api_get, "stock", p["id"]),
                _factors(api_get, p["id"]),
            )
            for p in (keep, remove, child)
        ]

    before = state()
    result = await call_tool(
        "merge_products",
        keep_product_id=keep["id"],
        remove_product_id=keep["id"] if case == "same" else remove["id"],
    )

    assert result["status"] == "error", result
    expected = {
        "stock unit": "is stocked in g",
        "package size": "1 pack is 400 g",
        "placeholder": "1 pack is 1 g",
        "child": child["name"],
        "inactive": "not two different, active",
        "same": "not two different, active",
        "grocy error": "database is locked",
    }
    assert expected[case] in result["error"], result
    assert state() == before
