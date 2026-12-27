"""Recipe ingredient amounts: Grocy stores them in the product's stock unit.

The tools take and return amounts in the ingredient's unit and convert
through the product's unit conversions.
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture
def unit_ids(api_get) -> dict[str, int]:
    return {u["name"]: int(u["id"]) for u in api_get("/api/objects/quantity_units")}


@pytest.fixture
def canned_product(api_get, api_post, api_delete, unit_ids, name_factory):
    """A product stocked in packs, with 1 pack = 240 g (or as given)."""
    created: list[int] = []

    def _create(
        name: str,
        stock_unit: str = "pack",
        purchase_unit: str = "",
        grams: float | None = 240,
    ) -> dict[str, Any]:
        product_id = int(
            api_post(
                "/api/objects/products",
                {
                    "name": name_factory(name),
                    "qu_id_stock": unit_ids[stock_unit],
                    "qu_id_purchase": unit_ids[purchase_unit or stock_unit],
                    "qu_id_consume": unit_ids[stock_unit],
                    "location_id": int(api_get("/api/objects/locations")[0]["id"]),
                },
            )["created_object_id"]
        )
        created.append(product_id)
        if grams is not None:
            api_post(
                "/api/objects/quantity_unit_conversions",
                {
                    "from_qu_id": unit_ids[stock_unit],
                    "to_qu_id": unit_ids["g"],
                    "factor": grams,
                    "product_id": product_id,
                },
            )
        return api_get(f"/api/objects/products/{product_id}")

    yield _create
    # Deleting a product also deletes its conversions, stock and recipe positions.
    for product_id in created:
        api_delete(f"/api/objects/products/{product_id}")


@pytest.fixture
def recipe_cleanup(api_delete):
    recipe_ids: list[int] = []
    yield recipe_ids
    for recipe_id in recipe_ids:
        api_delete(f"/api/objects/recipes/{recipe_id}")


def _positions(api_get, recipe_id: int) -> list[dict[str, Any]]:
    return api_get(
        "/api/objects/recipes_pos", params={"query[]": f"recipe_id={recipe_id}"}
    )


@pytest.mark.asyncio
async def test_amounts_are_written_in_stock_unit_and_read_in_ingredient_unit(
    call_tool, api_get, unit_ids, canned_product, recipe_cleanup, name_factory
):
    beans = canned_product("beans")
    recipe_name = name_factory("chili")

    created = await call_tool(
        "create_recipe",
        name=recipe_name,
        ingredients=[{"product_id": int(beans["id"]), "amount": 250, "unit_name": "g"}],
    )
    recipe_cleanup.append(int(created["recipe_id"]))
    assert created["status"] == "success", created

    result = created["results"][0]
    # The input echo survives next to the result.
    assert result["ingredient"] == {
        "product_id": int(beans["id"]),
        "amount": 250,
        "unit_name": "g",
    }
    assert result["stock_amount"] == pytest.approx(250 / 240)
    assert result["stock_unit_name"] == "pack"

    [position] = _positions(api_get, int(created["recipe_id"]))
    assert position["amount"] == pytest.approx(250 / 240, rel=1e-6)
    assert int(position["qu_id"]) == unit_ids["g"]
    assert int(position["id"]) == result["ingredient_id"]

    [recipe] = await call_tool("get_recipes", query=recipe_name, details=True)
    [ingredient] = recipe["ingredients"]
    assert ingredient["amount"] == pytest.approx(250)
    assert ingredient["unit_name"] == "g"
    assert ingredient["stock_amount"] == pytest.approx(250 / 240, rel=1e-6)
    assert ingredient["stock_unit_name"] == "pack"
    assert ingredient["optional"] is False


@pytest.mark.asyncio
async def test_unit_without_conversion_is_rejected(
    call_tool, api_get, canned_product, recipe_cleanup, name_factory
):
    beans = canned_product("beans")

    created = await call_tool(
        "create_recipe",
        name=name_factory("chili"),
        ingredients=[{"product_id": int(beans["id"]), "amount": 250, "unit_name": "ml"}],
    )
    recipe_cleanup.append(int(created["recipe_id"]))

    failed = created["results"][0]
    assert failed["status"] == "error"
    assert "ml" in failed["error"] and "pack" in failed["error"]
    assert {u["name"] for u in failed["valid_units"]} == {"pack", "g"}
    assert _positions(api_get, int(created["recipe_id"])) == []


@pytest.mark.asyncio
async def test_update_and_remove_one_ingredient(
    call_tool, api_get, unit_ids, canned_product, recipe_cleanup, name_factory
):
    beans = canned_product("beans")
    created = await call_tool(
        "create_recipe",
        name=name_factory("chili"),
        ingredients=[
            {"product_id": int(beans["id"]), "amount": 1},
            {"product_id": int(beans["id"]), "amount": 100, "unit_name": "g"},
        ],
    )
    recipe_id = int(created["recipe_id"])
    recipe_cleanup.append(recipe_id)
    first, second = (r["ingredient_id"] for r in created["results"])

    updated = await call_tool(
        "update_recipe_ingredient",
        ingredient_id=first,
        amount=480,
        unit_name="g",
        note="drained",
        ingredient_group="Base",
        optional=True,
    )
    assert updated["status"] == "success", updated
    assert updated["stock_amount"] == pytest.approx(2)

    position = api_get(f"/api/objects/recipes_pos/{first}")
    assert position["amount"] == pytest.approx(2)
    assert int(position["qu_id"]) == unit_ids["g"]
    assert position["note"] == "drained"
    assert position["ingredient_group"] == "Base"
    assert int(position["not_check_stock_fulfillment"]) == 1

    # Only a note: the amount stays.
    await call_tool("update_recipe_ingredient", ingredient_id=first, note="rinsed")
    assert api_get(f"/api/objects/recipes_pos/{first}")["amount"] == pytest.approx(2)

    bad_unit = await call_tool(
        "update_recipe_ingredient", ingredient_id=first, amount=1, unit_name="ml"
    )
    assert bad_unit["status"] == "error"
    assert api_get(f"/api/objects/recipes_pos/{first}")["amount"] == pytest.approx(2)

    removed = await call_tool("remove_recipe_ingredient", ingredient_id=second)
    assert removed["status"] == "success", removed
    assert [int(p["id"]) for p in _positions(api_get, recipe_id)] == [first]

    missing = await call_tool("remove_recipe_ingredient", ingredient_id=second)
    assert missing["status"] == "error"


@pytest.mark.asyncio
async def test_replace_the_product_of_an_ingredient(
    call_tool, api_get, api_put, unit_ids, canned_product, recipe_cleanup, name_factory
):
    butter = canned_product("butter")
    margarine = canned_product("margarine", stock_unit="g", grams=None)
    ghee = canned_product("ghee", grams=250)
    # Purchased in g: Grocy adds a 1:1 g <-> piece conversion, a placeholder.
    tofu = canned_product("tofu", stock_unit="piece", purchase_unit="g", grams=None)
    recipe_name = name_factory("shortbread")
    created = await call_tool(
        "create_recipe",
        name=recipe_name,
        ingredients=[
            {
                "product_id": int(butter["id"]),
                "amount": 250,
                "unit_name": "g",
                "note": "soft",
                "ingredient_group": "Dough",
                "optional": True,
            }
        ],
    )
    recipe_cleanup.append(int(created["recipe_id"]))
    ingredient_id = created["results"][0]["ingredient_id"]
    path = f"/api/objects/recipes_pos/{ingredient_id}"

    async def replace(**kwargs: Any) -> dict[str, Any]:
        return await call_tool(
            "update_recipe_ingredient", ingredient_id=ingredient_id, **kwargs
        )

    before = api_get(path)
    assert before["amount"] == pytest.approx(250 / 240, rel=1e-6)  # packs of butter

    updated = await replace(product_name=margarine["name"])
    assert updated["status"] == "success", updated
    assert updated["product_name"] == margarine["name"]
    assert updated["stock_unit_name"] == "g"
    assert "product_id" in updated["updated_fields"]
    # Everything but the product and its stock amount stays. The amount is exact:
    # a rounding residue would count as missing with 250 g in stock.
    assert api_get(path) == {
        **before,
        "product_id": int(margarine["id"]),
        "amount": 250,
    }

    updated = await replace(product_id=int(ghee["id"]))
    assert updated["stock_amount"] == pytest.approx(1)
    assert updated["stock_unit_name"] == "pack"
    [recipe] = await call_tool("get_recipes", query=recipe_name, details=True)
    [ingredient] = recipe["ingredients"]
    assert ingredient["product_name"] == ghee["name"]
    assert (ingredient["amount"], ingredient["unit_name"]) == (pytest.approx(250), "g")

    unchanged = api_get(path)
    no_conversion = await replace(product_id=int(tofu["id"]))
    assert no_conversion["status"] == "error", no_conversion
    assert "piece" in {u["name"] for u in no_conversion["valid_units"]}
    ambiguous = await replace(product_name="-test-")
    assert ambiguous["status"] == "error", ambiguous
    assert ambiguous["matches"]
    # A new unit without an amount: 250 of what?
    no_amount = await replace(product_id=int(tofu["id"]), qu_id=unit_ids["piece"])
    assert no_amount["status"] == "error", no_amount
    assert "amount" in no_amount["suggestion"]
    assert api_get(path) == unchanged

    updated = await replace(
        product_id=int(tofu["id"]), amount=2, qu_id=unit_ids["piece"]
    )
    assert updated["status"] == "success", updated
    position = api_get(path)
    assert (position["amount"], position["qu_id"]) == (2, unit_ids["piece"])
    assert position["note"] == "soft"

    # "Only check a single unit in stock" keeps the amount as entered.
    api_put(path, {"only_check_single_unit_in_stock": 1})
    no_amount = await replace(product_id=int(ghee["id"]), qu_id=unit_ids["g"])
    assert no_amount["status"] == "error", no_amount
    updated = await replace(product_id=int(ghee["id"]))
    assert updated["status"] == "success", updated
    position = api_get(path)
    assert position["product_id"] == int(ghee["id"])
    assert (position["amount"], position["qu_id"]) == (2, unit_ids["piece"])
    # Cooking never deducts it.
    [recipe] = await call_tool("get_recipes", query=recipe_name, details=True)
    [ingredient] = recipe["ingredients"]
    assert (ingredient["amount"], ingredient["stock_amount"]) == (2, 0)


@pytest.mark.asyncio
async def test_optional_ingredient_and_missing_list(
    call_tool, api_post, canned_product, recipe_cleanup, name_factory
):
    beans = canned_product("beans")
    cheese = canned_product("cheese")
    onion = canned_product("onion")
    api_post(f"/api/stock/products/{int(beans['id'])}/add", {"amount": 0.5})

    recipe_name = name_factory("burger")
    created = await call_tool(
        "create_recipe",
        name=recipe_name,
        ingredients=[
            {"product_id": int(beans["id"]), "amount": 2},
            {"product_id": int(cheese["id"]), "amount": 1},
            {"product_id": int(onion["id"]), "amount": 1, "optional": True},
        ],
    )
    recipe_id = int(created["recipe_id"])
    recipe_cleanup.append(recipe_id)
    assert created["status"] == "success", created

    [entry] = await call_tool("get_recipes_fulfillment", recipe_id=recipe_id)
    assert entry["missing_products_count"] == 2
    assert sorted(entry["missing"], key=lambda m: m["product_id"]) == [
        {
            "product_id": int(beans["id"]),
            "product_name": beans["name"],
            "missing_amount": pytest.approx(1.5),
            "unit_name": "pack",
        },
        {
            "product_id": int(cheese["id"]),
            "product_name": cheese["name"],
            "missing_amount": pytest.approx(1),
            "unit_name": "pack",
        },
    ]

    [recipe] = await call_tool("get_recipes", query=recipe_name, details=True)
    optional = {i["product_id"]: i["optional"] for i in recipe["ingredients"]}
    assert optional == {
        int(beans["id"]): False,
        int(cheese["id"]): False,
        int(onion["id"]): True,
    }


@pytest.mark.asyncio
async def test_unit_with_only_grocys_placeholder_conversion_is_rejected(
    call_tool, api_get, api_post, api_delete, unit_ids, recipe_cleanup, name_factory
):
    # Purchase unit pack: Grocy adds a 1:1 pack <-> g conversion, a placeholder.
    spinach_id = int(
        api_post(
            "/api/objects/products",
            {
                "name": name_factory("spinach"),
                "qu_id_stock": unit_ids["g"],
                "qu_id_purchase": unit_ids["pack"],
                "qu_id_consume": unit_ids["g"],
                "location_id": int(api_get("/api/objects/locations")[0]["id"]),
            },
        )["created_object_id"]
    )
    try:
        created = await call_tool(
            "create_recipe",
            name=name_factory("spinach pie"),
            ingredients=[{"product_id": spinach_id, "amount": 2, "qu_id": unit_ids["pack"]}],
        )
        recipe_cleanup.append(int(created["recipe_id"]))

        failed = created["results"][0]
        assert failed["status"] == "error", failed
        assert "placeholder" in failed["error"]
        assert "create_quantity_unit_conversion" in failed["suggestion"]
        valid = {u["name"] for u in failed["valid_units"]}
        assert "g" in valid and "pack" not in valid
        assert _positions(api_get, int(created["recipe_id"])) == []
    finally:
        api_delete(f"/api/objects/products/{spinach_id}")


@pytest.mark.asyncio
async def test_ingredient_unit_without_conversion_shows_stored_unit_and_warning(
    call_tool, api_get, unit_ids, canned_product, recipe_cleanup, name_factory
):
    beans = canned_product("beans")
    recipe_name = name_factory("chili")
    created = await call_tool(
        "create_recipe",
        name=recipe_name,
        ingredients=[{"product_id": int(beans["id"]), "amount": 240, "unit_name": "g"}],
    )
    recipe_cleanup.append(int(created["recipe_id"]))
    assert created["status"] == "success", created

    # The conversion goes away after the ingredient was stored (as after a stock unit change).
    deleted = await call_tool(
        "delete_quantity_unit_conversion",
        from_unit_name="pack",
        to_unit_name="g",
        product_id=int(beans["id"]),
    )
    assert deleted["status"] == "success", deleted

    [recipe] = await call_tool("get_recipes", query=recipe_name, details=True)
    [ingredient] = recipe["ingredients"]
    assert ingredient["qu_id"] == unit_ids["g"]
    assert ingredient["unit_name"] == "g"
    assert ingredient["stock_amount"] == pytest.approx(1)
    assert ingredient["stock_unit_name"] == "pack"
    assert "create_quantity_unit_conversion" in ingredient["warning"]
    assert recipe["unit_warnings"] == 1
