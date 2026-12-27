"""check_receipt and purchase_receipt: receipt import with receipt aliases (ADR-059).

Every test uses its own store name, so the receipt aliases (`<store>:<text>`)
of one test never resolve lines of another. Receipt lines are invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from grocy_mcp.tools.receipts import alias_for


def _unit_id(api_get, name: str) -> int:
    units = [u for u in api_get("/api/objects/quantity_units") if u["name"] == name]
    if not units:
        pytest.skip(f"No quantity unit named {name!r} in the test instance")
    return int(units[0]["id"])


@pytest.fixture
def make_product(api_get, api_post, api_delete, default_location_id, name_factory):
    """Create a product with stock and purchase unit by name; deleted after the test.

    The name gets a unique suffix; use the returned product's name.
    Grocy creates factor-1 conversions between purchase and stock unit by
    itself; with ``pack_factor`` they are replaced by 1 purchase unit =
    pack_factor stock units.
    """
    created: list[int] = []

    def _make(
        name: str,
        stock_unit: str = "piece",
        purchase_unit: str | None = None,
        pack_factor: float | None = None,
        parent_id: int | None = None,
    ) -> dict[str, Any]:
        stock = _unit_id(api_get, stock_unit)
        purchase = _unit_id(api_get, purchase_unit) if purchase_unit else stock
        body: dict[str, Any] = {
            "name": name_factory(name),
            "qu_id_stock": stock,
            "qu_id_purchase": purchase,
            "qu_id_consume": stock,
            "default_best_before_days": 0,
            "location_id": default_location_id,
        }
        if parent_id is not None:
            body["parent_product_id"] = parent_id
        pid = int(api_post("/api/objects/products", body)["created_object_id"])
        created.append(pid)
        if pack_factor is not None:
            # Deleting a conversion deletes its inverse too, so list again each time.
            while convs := [
                c
                for c in api_get("/api/objects/quantity_unit_conversions")
                if c["product_id"] == pid
            ]:
                api_delete(f"/api/objects/quantity_unit_conversions/{convs[0]['id']}")
            api_post(
                "/api/objects/quantity_unit_conversions",
                {
                    "from_qu_id": purchase,
                    "to_qu_id": stock,
                    "factor": pack_factor,
                    "product_id": pid,
                },
            )
        return api_get(f"/api/objects/products/{pid}")

    yield _make
    for pid in reversed(created):
        api_delete(f"/api/objects/products/{pid}")


@pytest.fixture
def store(api_get, api_delete, name_factory):
    """A unique store name; the Grocy store of that name is deleted after the test."""
    name = name_factory("Shop")
    yield name
    for s in api_get("/api/objects/shopping_locations"):
        if s["name"].casefold() == name.casefold():
            api_delete(f"/api/objects/shopping_locations/{s['id']}")


def _stock(api_get, product_id: int) -> list[dict[str, Any]]:
    return api_get("/api/objects/stock", params={"query[]": f"product_id={product_id}"})


def _barcodes(api_get, product_id: int) -> list[dict[str, Any]]:
    return api_get(
        "/api/objects/product_barcodes", params={"query[]": f"product_id={product_id}"}
    )


def _line(result: dict[str, Any], number: int) -> dict[str, Any]:
    return next(line for line in result["lines"] if line["line"] == number)


def test_alias_value_lowercases_store_and_collapses_whitespace():
    assert alias_for(" REWE ", "  BIO  FETA   45% ") == "rewe:BIO FETA 45%"


async def test_known_alias_with_package_amount_and_skipped_deposit(
    call_tool, api_get, api_post, make_product, store
):
    feta = make_product("Feta", stock_unit="g")
    api_post(
        "/api/objects/product_barcodes",
        {
            "product_id": feta["id"],
            "barcode": alias_for(store, "GREEK FETA"),
            "qu_id": feta["qu_id_stock"],
            "amount": 200,
        },
    )
    lines = [
        {"text": "greek  feta", "price": 6.00, "quantity": 3},
        {"text": "DEPOSIT 0,25", "price": 0.25, "skip": True},
    ]

    plan = await call_tool("check_receipt", store=store, total=6.25, lines=lines)
    assert plan["ok"] is True, plan
    first = _line(plan, 1)
    assert first["status"] == "alias"
    assert first["product_id"] == feta["id"] and first["product_name"] == feta["name"]
    assert first["amount"] == 600 and first["unit_name"] == "g"
    assert _line(plan, 2)["status"] == "skipped"
    assert plan["sum"] == {"lines": 6.25, "total": 6.25, "difference": 0.0, "ok": True}
    assert _stock(api_get, feta["id"]) == []  # check_receipt books nothing

    result = await call_tool(
        "purchase_receipt", store=store, total=6.25, lines=lines, note="Shop 2026-01-02"
    )
    assert result["status"] == "booked", result
    assert result["store_created"] is True
    assert result["aliases_learned"] == []
    entries = _stock(api_get, feta["id"])
    assert sum(float(e["amount"]) for e in entries) == 600
    assert {e["note"] for e in entries} == {"Shop 2026-01-02"}
    assert float(entries[0]["price"]) == pytest.approx(0.01)
    assert {e["shopping_location_id"] for e in entries} == {result["store"]["id"]}


async def test_receipt_alias_notes_and_last_purchase_unit_prices(
    call_tool, api_get, api_post, make_product, store
):
    jar = make_product("Willow jar", stock_unit="g")
    pear = make_product("Copper pear")
    pouch = make_product("Meadow pouch", stock_unit="g")
    alias_note = "Orchard series, 200 g jar"
    receipt_note = "Fictional Market 2026-04-18"
    for product, text, package, note in (
        (jar, "WILLOW JAR", 200, alias_note),
        (pear, "COPPER PEAR", 1, None),
    ):
        body = {
            "product_id": product["id"],
            "barcode": alias_for(store, text),
            "qu_id": product["qu_id_stock"],
            "amount": package,
        }
        if note is not None:
            body["note"] = note
        api_post("/api/objects/product_barcodes", body)

    products = [jar, pear, pouch]
    lines = [
        {"text": "willow  jar", "price": 6.00, "quantity": 3},
        {"text": "COPPER PEAR", "price": 3.50, "quantity": 2},
        {
            "text": "MEADOW POUCH",
            "price": 8.40,
            "quantity": 2,
            "product_id": pouch["id"],
            "amount": 800,
        },
    ]
    before = [_barcodes(api_get, p["id"]) for p in products]
    plan = await call_tool("check_receipt", store=store, total=17.90, lines=lines)
    assert plan["ok"] is True, plan
    assert [line["amount"] for line in plan["lines"]] == [600, 2, 800]
    assert [_barcodes(api_get, p["id"]) for p in products] == before
    assert all(not _stock(api_get, p["id"]) for p in products)

    booked = await call_tool(
        "purchase_receipt", store=store, total=17.90, lines=lines, note=receipt_note
    )
    assert booked["status"] == "booked", booked
    assert "alias_errors" not in booked, booked
    assert [entry["alias"] for entry in booked["aliases_learned"]] == [
        alias_for(store, "MEADOW POUCH")
    ]
    for product, stock_note, amount, stock_price, alias_price, saved_note in (
        (jar, f"{alias_note} · {receipt_note}", 600, 0.01, 2.00, alias_note),
        (pear, receipt_note, 2, 1.75, 1.75, None),
        (pouch, receipt_note, 800, 0.0105, 4.20, None),
    ):
        [entry] = _stock(api_get, product["id"])
        assert entry["note"] == stock_note
        assert float(entry["amount"]) == amount
        assert float(entry["price"]) == pytest.approx(stock_price)
        [barcode] = _barcodes(api_get, product["id"])
        assert float(barcode["last_price"]) == pytest.approx(alias_price)
        assert (barcode.get("note") or None) == saved_note


async def test_assigned_line_learns_alias_and_next_receipt_resolves_it(
    call_tool, api_get, make_product, store
):
    milk = make_product("Milk", stock_unit="ml")
    line = {"text": "UHT MILK 1.5", "price": 12.00, "quantity": 12}

    plan = await call_tool("check_receipt", store=store, total=12.0, lines=[line])
    assert plan["ok"] is False
    assert _line(plan, 1)["status"] == "unknown"

    assigned = {**line, "product_name": milk["name"].upper(), "amount": 12000}
    plan = await call_tool("check_receipt", store=store, total=12.0, lines=[assigned])
    assert plan["ok"] is True, plan
    first = _line(plan, 1)
    assert first["status"] == "assigned" and first["product_id"] == milk["id"]
    assert first["learns_alias"] == alias_for(store, "UHT MILK 1.5")

    first_receipt = await call_tool(
        "purchase_receipt", store=store, total=12.0, lines=[assigned]
    )
    assert first_receipt["status"] == "booked", first_receipt
    assert first_receipt["store_created"] is True
    assert [a["alias"] for a in first_receipt["aliases_learned"]] == [
        alias_for(store, "UHT MILK 1.5")
    ]
    [barcode] = _barcodes(api_get, milk["id"])
    assert barcode["qu_id"] == milk["qu_id_stock"] and float(barcode["amount"]) == 1000

    check = await call_tool(
        "check_receipt", store=f" {store.upper()} ", total=0.0, lines=[]
    )
    assert check["store_exists"] is True

    second_receipt = await call_tool(
        "purchase_receipt",
        store=store.upper(),
        total=6.0,
        lines=[{"text": "uht milk 1.5", "price": 6.0, "quantity": 6}],
    )
    assert second_receipt["status"] == "booked", second_receipt
    assert second_receipt["store_created"] is False
    assert second_receipt["store"]["id"] == first_receipt["store"]["id"]
    assert second_receipt["booked"][0]["amount"] == 6000
    assert sum(float(e["amount"]) for e in _stock(api_get, milk["id"])) == 18000
    assert len(_barcodes(api_get, milk["id"])) == 1


async def test_line_note_is_learned_with_the_alias_and_used_by_the_next_receipt(
    call_tool, api_get, make_product, store
):
    chocolate = make_product("Chocolate")
    line = {
        "text": "CHOC 0",
        "price": 1.50,
        "amount": 1,
        "product_name": chocolate["name"],
        "note": " dark, 70 % ",
    }
    plan = await call_tool("check_receipt", store=store, total=1.5, lines=[line])
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["note"] == "dark, 70 %"
    assert _barcodes(api_get, chocolate["id"]) == []

    first = await call_tool(
        "purchase_receipt", store=store, total=1.5, lines=[line], note="Shop 2026-01-02"
    )
    assert first["status"] == "booked", first
    [barcode] = _barcodes(api_get, chocolate["id"])
    assert barcode["note"] == "dark, 70 %"

    known = {"text": "CHOC 0", "price": 1.50}
    plan = await call_tool("check_receipt", store=store, total=1.5, lines=[known])
    assert _line(plan, 1)["note"] == "dark, 70 %"
    second = await call_tool(
        "purchase_receipt", store=store, total=1.5, lines=[known], note="Shop 2026-01-09"
    )
    assert second["status"] == "booked", second
    assert {e["note"] for e in _stock(api_get, chocolate["id"])} == {
        "dark, 70 % · Shop 2026-01-02",
        "dark, 70 % · Shop 2026-01-09",
    }


@pytest.mark.parametrize(
    ("alias_note", "remember", "saved"),
    [
        (None, True, "caramel"),
        (None, False, None),
        ("milk", True, "milk"),
    ],
)
async def test_line_note_on_known_alias_fills_only_a_missing_note(
    call_tool, api_get, api_post, make_product, store, alias_note, remember, saved
):
    chocolate = make_product("Chocolate")
    body = {
        "product_id": chocolate["id"],
        "barcode": alias_for(store, "CHOC CAR"),
        "qu_id": chocolate["qu_id_stock"],
        "amount": 1,
    }
    if alias_note:
        body["note"] = alias_note
    api_post("/api/objects/product_barcodes", body)
    line = {"text": "CHOC CAR", "price": 1.50, "remember_alias": remember}

    plan = await call_tool("check_receipt", store=store, total=1.5, lines=[line])
    assert _line(plan, 1)["note"] == alias_note

    result = await call_tool(
        "purchase_receipt", store=store, total=1.5, lines=[{**line, "note": "caramel"}]
    )
    assert result["status"] == "booked", result
    [entry] = _stock(api_get, chocolate["id"])
    assert entry["note"] == "caramel"
    [barcode] = _barcodes(api_get, chocolate["id"])
    assert (barcode["note"] or None) == saved


async def test_line_note_without_remembered_alias_only_marks_the_stock_entry(
    call_tool, api_get, make_product, store
):
    chocolate = make_product("Chocolate")
    line = {
        "text": "VARIOUS KINDS",
        "price": 1.50,
        "amount": 1,
        "product_name": chocolate["name"],
        "note": "hazelnut",
        "remember_alias": False,
    }
    result = await call_tool(
        "purchase_receipt", store=store, total=1.5, lines=[line], note="Shop 2026-01-02"
    )
    assert result["status"] == "booked", result
    [entry] = _stock(api_get, chocolate["id"])
    assert entry["note"] == "hazelnut · Shop 2026-01-02"
    assert _barcodes(api_get, chocolate["id"]) == []


async def test_piece_line_without_alias_uses_purchase_conversion(
    call_tool, make_product, store
):
    eggs = make_product("Eggs", stock_unit="piece", purchase_unit="pack", pack_factor=10)
    plan = await call_tool(
        "check_receipt",
        store=store,
        total=5.0,
        lines=[{"text": "EGGS L", "price": 5.0, "quantity": 2, "product_name": eggs["name"]}],
    )
    assert _line(plan, 1)["amount"] == 20, plan


async def test_piece_line_of_product_stocked_in_g_needs_package_size(
    call_tool, make_product, store
):
    cheese = make_product("Cheese", stock_unit="g")
    line = {"text": "CHEESE SLICES", "price": 1.99, "product_name": cheese["name"]}
    plan = await call_tool("check_receipt", store=store, total=1.99, lines=[line])
    assert plan["ok"] is False
    assert _line(plan, 1)["status"] == "assigned"
    assert "package size" in _line(plan, 1)["issue"]
    assert "remembered" in _line(plan, 1)["issue"]
    plan = await call_tool(
        "check_receipt", store=store, total=1.99, lines=[{**line, "remember_alias": False}]
    )
    assert "remembered" not in _line(plan, 1)["issue"]

    plan = await call_tool(
        "check_receipt", store=store, total=1.99, lines=[{**line, "amount": 150}]
    )
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["amount"] == 150


@pytest.mark.parametrize("known_alias", [False, True])
async def test_pack_count_is_asked_once_and_remembered(
    call_tool, api_get, api_post, make_product, store, known_alias
):
    rolls = make_product("Rolls")  # bought and stocked in pieces
    api_post(
        "/api/objects/quantity_unit_conversions",
        {
            "from_qu_id": _unit_id(api_get, "kg"),
            "to_qu_id": rolls["qu_id_stock"],
            "factor": 20,
            "product_id": rolls["id"],
        },
    )
    line: dict[str, Any] = {"text": "BREAD ROLLS", "price": 4.0, "quantity": 2}
    if known_alias:  # known text without a pack count, as a weight line leaves it
        api_post(
            "/api/objects/product_barcodes",
            {"product_id": rolls["id"], "barcode": alias_for(store, "BREAD ROLLS")},
        )
    else:
        line["product_name"] = rolls["name"]

    rejected = await call_tool("purchase_receipt", store=store, total=4.0, lines=[line])
    assert rejected["status"] == "rejected", rejected
    first = _line(rejected, 1)
    assert first["status"] == "needs_amount"
    assert "pass amount" in first["issue"]
    assert _stock(api_get, rolls["id"]) == []

    once = await call_tool(
        "purchase_receipt",
        store=store,
        total=4.0,
        lines=[{**line, "amount": 12, "remember_alias": False}],
    )
    assert once["status"] == "booked", once
    assert [b["amount"] for b in _barcodes(api_get, rolls["id"])] == [None] * known_alias

    # The weight line of the same text comes first and has no count to remember.
    lines = [{**line, "quantity": 0.5, "unit": "kg"}, {**line, "amount": 20}]
    learned = await call_tool("purchase_receipt", store=store, total=8.0, lines=lines)
    assert learned["status"] == "booked", learned
    assert [e["amount"] for e in learned["booked"]] == [10, 20]
    [barcode] = _barcodes(api_get, rolls["id"])
    assert float(barcode["amount"]) == 10 and barcode["qu_id"] == rolls["qu_id_stock"]

    later = {"text": "BREAD ROLLS", "price": 6.0, "quantity": 3}
    plan = await call_tool("check_receipt", store=store, total=6.0, lines=[later])
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["status"] == "alias" and _line(plan, 1)["amount"] == 30


@pytest.mark.parametrize(
    ("stock_unit", "purchase_unit", "first", "field", "size"),
    [
        # Bought by weight first, later sold as a tray.
        ("g", "g", {"quantity": 0.5, "unit": "kg"}, "issue", 400),
        # Booked 1 per piece once in spite of the warning (1:1 placeholder).
        ("piece", "pack", {}, "warning", 6),
    ],
)
async def test_known_alias_remembers_the_first_pack_size(
    call_tool, api_get, api_post, make_product, store, stock_unit, purchase_unit, first, field, size
):
    product = make_product("Snack", stock_unit=stock_unit, purchase_unit=purchase_unit)
    if stock_unit == "g":
        api_post(
            "/api/objects/quantity_unit_conversions",
            {
                "from_qu_id": _unit_id(api_get, "kg"),
                "to_qu_id": product["qu_id_stock"],
                "factor": 1000,
                "product_id": product["id"],
            },
        )
    line = {"text": "SNACK MIX", "price": 2.0}

    async def buy(**extra: Any) -> tuple[float, Any]:
        """Amount booked and the package size of the alias afterwards."""
        result = await call_tool(
            "purchase_receipt", store=store, total=2.0, lines=[{**line, **extra}]
        )
        assert result["status"] == "booked", result
        [barcode] = _barcodes(api_get, product["id"])
        return result["booked"][0]["amount"], barcode["amount"]

    async def check(**extra: Any) -> dict[str, Any]:
        plan = await call_tool(
            "check_receipt", store=store, total=2.0, lines=[{**line, **extra}]
        )
        return _line(plan, 1)

    assert (await buy(product_name=product["name"], **first))[1] is None
    asked = (await check())[field]
    if field == "issue":
        assert "remembered" in asked
        assert "remembered" not in (await check(remember_alias=False))[field]

    assert await buy(quantity=2, amount=2 * size, remember_alias=False) == (2 * size, None)
    assert await buy(quantity=2, amount=2 * size) == (2 * size, size)

    later = await check(quantity=3)
    assert later["amount"] == 3 * size
    assert "issue" not in later and "warning" not in later
    # Another amount counts for its line only, and a weight line goes by its weight.
    assert await buy(amount=size + 1) == (size + 1, size)
    if stock_unit == "g":
        assert await buy(quantity=0.25, unit="kg") == (250, size)


async def test_container_products_are_not_asked_for_a_count(call_tool, make_product, store):
    tea = make_product("Tea", stock_unit="pack")
    line = {"text": "HERBAL TEA", "price": 3.0, "quantity": 2, "product_name": tea["name"]}
    plan = await call_tool("check_receipt", store=store, total=3.0, lines=[line])
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["amount"] == 2 and "warning" not in _line(plan, 1)


async def test_kg_line_needs_conversion_then_books(
    call_tool, api_get, api_post, make_product, store
):
    banana = make_product("Banana", stock_unit="piece")
    line = {
        "text": "BANANAS",
        "price": 2.40,
        "quantity": 1.2,
        "unit": "kg",
        "product_name": banana["name"],
    }

    plan = await call_tool("check_receipt", store=store, total=2.4, lines=[line])
    assert plan["ok"] is False
    first = _line(plan, 1)
    assert first["status"] == "needs_conversion"
    assert "kg" in first["issue"] and "piece" in first["issue"]

    rejected = await call_tool("purchase_receipt", store=store, total=2.4, lines=[line])
    assert rejected["status"] == "rejected"
    assert _stock(api_get, banana["id"]) == []

    api_post(
        "/api/objects/quantity_unit_conversions",
        {
            "from_qu_id": _unit_id(api_get, "kg"),
            "to_qu_id": banana["qu_id_stock"],
            "factor": 6,
            "product_id": banana["id"],
        },
    )
    result = await call_tool("purchase_receipt", store=store, total=2.4, lines=[line])
    assert result["status"] == "booked", result
    assert result["booked"][0]["amount"] == 7
    assert result["booked"][0]["rounded_from"] == pytest.approx(7.2)
    [barcode] = _barcodes(api_get, banana["id"])
    assert barcode["barcode"] == alias_for(store, "BANANAS")
    assert barcode["amount"] is None  # weight lines remember the product only


async def test_kg_line_for_product_stocked_in_kg(call_tool, make_product, store):
    pumpkin = make_product("Pumpkin", stock_unit="kg")
    plan = await call_tool(
        "check_receipt",
        store=store,
        total=3.02,
        lines=[
            {
                "text": "PUMPKIN",
                "price": 3.02,
                "quantity": 1.379,
                "unit": "kg",
                "product_name": pumpkin["name"],
            }
        ],
    )
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["amount"] == pytest.approx(1.379)
    assert "rounded_from" not in _line(plan, 1)


async def test_kg_lines_book_whole_pieces(
    call_tool, api_get, api_post, api_delete, make_product, store
):
    # Purchase unit kg with a real factor: 1 kg = 5 pieces.
    banana = make_product("Banana", purchase_unit="kg", pack_factor=5)
    cherry = make_product("Cherry", purchase_unit="kg", pack_factor=25)

    def line(quantity: float, **extra: Any) -> dict[str, Any]:
        return {
            "text": "BANANAS",
            "price": 2.58,
            "quantity": quantity,
            "unit": "kg",
            "product_name": banana["name"],
            **extra,
        }

    plan = await call_tool(
        "check_receipt",
        store=store,
        total=15.48,
        lines=[
            line(1.27),
            line(1.3),
            line(0.05),
            line(1.2),
            line(1.27, amount=6.5),
            # 0.58 * 25 is 14.499999999999998 as a float.
            line(0.58, text="CHERRIES", product_name=cherry["name"]),
        ],
    )
    assert plan["ok"] is True, plan
    assert [(e["amount"], e.get("rounded_from")) for e in plan["lines"]] == [
        (6, 6.35),
        (7, 6.5),
        (1, 0.25),
        (6, None),
        (6.5, None),
        (15, 14.5),
    ]
    assert not any("warning" in e for e in plan["lines"])

    row = api_post(
        "/api/objects/shopping_list",
        {"product_id": banana["id"], "amount": 10, "shopping_list_id": 1},
    )["created_object_id"]
    try:
        result = await call_tool(
            "purchase_receipt", store=store, total=2.58, lines=[line(1.27)]
        )
        assert result["status"] == "booked", result
        [change] = result["shopping_list"]
        assert change["left"] == 4
    finally:
        api_delete(f"/api/objects/shopping_list/{row}")
    [entry] = _stock(api_get, banana["id"])
    assert float(entry["amount"]) == 6
    assert float(entry["price"]) == pytest.approx(0.43)
    [barcode] = _barcodes(api_get, banana["id"])
    assert float(barcode["last_price"]) == pytest.approx(2.58 / 1.27)  # per kg, not rounded


async def test_piece_line_keeps_part_of_a_container(call_tool, api_get, api_post, make_product, store):
    honey = make_product("Honey", stock_unit="pack", purchase_unit="g", pack_factor=0.002)
    api_post(
        "/api/objects/product_barcodes",
        {
            "product_id": honey["id"],
            "barcode": alias_for(store, "HONEY 300G"),
            "qu_id": _unit_id(api_get, "g"),
            "amount": 300,
        },
    )
    plan = await call_tool(
        "check_receipt", store=store, total=3.0, lines=[{"text": "HONEY 300G", "price": 3.0}]
    )
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["amount"] == pytest.approx(0.6)


async def test_sum_mismatch_books_nothing(call_tool, api_get, make_product, store):
    oats = make_product("Oats")
    lines = [
        {"text": "OAT FLAKES", "price": 1.69, "amount": 1, "product_name": oats["name"]},
        {"text": "BAG FEE", "price": 0.20, "skip": True},
    ]
    result = await call_tool("purchase_receipt", store=store, total=1.99, lines=lines)
    assert result["status"] == "rejected"
    assert result["sum"]["ok"] is False
    assert result["sum"]["difference"] == pytest.approx(0.10)
    assert _stock(api_get, oats["id"]) == []
    assert _barcodes(api_get, oats["id"]) == []
    stores = [
        s for s in api_get("/api/objects/shopping_locations") if s["name"] == store
    ]
    assert stores == []


async def test_unknown_line_returns_candidates(call_tool, make_product, name_factory, store):
    jam = make_product("Zorbleberry jam")
    name = jam["name"]
    plan = await call_tool(
        "check_receipt",
        store=store,
        total=2.49,
        lines=[{"text": "ZORBLEBERRY JAM", "price": 2.49}],
    )
    first = _line(plan, 1)
    assert first["status"] == "unknown"
    assert first["issue"]
    assert {"id": jam["id"], "name": name} in [
        {"id": c["id"], "name": c["name"]} for c in first["candidates"]
    ]
    assert len(first["candidates"]) <= 3


async def test_remember_alias_false_and_bare_number_learn_nothing(
    call_tool, api_get, make_product, store
):
    wafers = make_product("Wafers")
    lines = [
        {"text": "Mixed varieties", "price": 2.35, "amount": 6, "product_name": wafers["name"], "remember_alias": False},
        {"text": "0", "price": 1.40, "amount": 1, "product_name": wafers["name"]},
    ]
    result = await call_tool("purchase_receipt", store=store, total=3.75, lines=lines)
    assert result["status"] == "booked", result
    assert result["aliases_learned"] == []
    assert _barcodes(api_get, wafers["id"]) == []


async def test_alias_of_another_product_blocks_assignment(
    call_tool, api_post, make_product, store
):
    quince = make_product("Quince")
    papaya = make_product("Papaya")
    api_post(
        "/api/objects/product_barcodes",
        {"product_id": quince["id"], "barcode": alias_for(store, "GOLDEN FRUIT")},
    )
    line = {"text": "GOLDEN FRUIT", "price": 1.0, "product_name": papaya["name"]}
    plan = await call_tool("check_receipt", store=store, total=1.0, lines=[line])
    assert plan["ok"] is False
    first = _line(plan, 1)
    # The alias conflict and the open pack count are asked together.
    assert first["status"] == "needs_amount"
    assert quince["name"] in first["issue"] and "pass amount" in first["issue"]

    line["amount"] = 1
    plan = await call_tool("check_receipt", store=store, total=1.0, lines=[line])
    assert plan["ok"] is False and quince["name"] in _line(plan, 1)["issue"]
    plan = await call_tool(
        "check_receipt", store=store, total=1.0, lines=[{**line, "remember_alias": False}]
    )
    assert plan["ok"] is True, plan


@pytest.mark.parametrize("known_alias", [False, True])
async def test_parent_without_own_stock_offers_its_children(
    call_tool, api_get, api_post, client, make_product, store, known_alias
):
    flour = make_product("Flour", stock_unit="g")
    rye = make_product("Rye flour", stock_unit="g", parent_id=int(flour["id"]))
    oats = make_product("Oats", stock_unit="g")
    client.put(
        f"/api/objects/products/{flour['id']}", json={"no_own_stock": 1}
    ).raise_for_status()
    alias = alias_for(store, "FLOUR 1KG")
    line = {"text": "FLOUR 1KG", "price": 1.5, "amount": 1000}
    oat_line = {"text": "OATS", "price": 1.0, "amount": 500, "product_name": oats["name"]}
    requests = [
        {**line, "product_name": flour["name"]},
        {**line, "product_id": flour["id"]},
    ]
    if known_alias:
        api_post(
            "/api/objects/product_barcodes",
            {
                "product_id": flour["id"],
                "barcode": alias,
                "qu_id": flour["qu_id_stock"],
                "amount": 1000,
            },
        )
        requests.append(line)

    for request in requests:
        rejected = await call_tool(
            "purchase_receipt", store=store, total=2.5, lines=[oat_line, request]
        )
        assert rejected["status"] == "rejected", rejected
        parent_line = _line(rejected, 2)
        assert f"{flour['name']} is a parent product" in parent_line["issue"]
        assert parent_line["candidates"] == [{"id": rye["id"], "name": rye["name"]}]
        assert "learns_alias" not in parent_line
        assert ("remove_product_barcode" in parent_line["issue"]) is known_alias
        assert ("remembered 1000 g per article" in parent_line["issue"]) is known_alias
    assert _stock(api_get, oats["id"]) == []
    assert len(_barcodes(api_get, flour["id"])) == known_alias

    lines = [oat_line, {**line, "product_name": rye["name"]}]
    if known_alias:
        # The old alias still blocks learning; the issue names the way out.
        plan = await call_tool("check_receipt", store=store, total=2.5, lines=lines)
        assert "remove_product_barcode" in _line(plan, 2)["issue"], plan
        removed = await call_tool("remove_product_barcode", barcode=alias)
        assert removed["status"] == "success", removed
    result = await call_tool("purchase_receipt", store=store, total=2.5, lines=lines)
    assert result["status"] == "booked", result
    assert sum(float(e["amount"]) for e in _stock(api_get, rye["id"])) == 1000
    assert [b["barcode"] for b in _barcodes(api_get, rye["id"])] == [alias]


async def test_inactive_product_blocks_the_receipt(
    call_tool, api_get, api_post, client, make_product, store
):
    oats = make_product("Oats", stock_unit="g")
    muesli = make_product("Muesli", stock_unit="g")
    api_post(
        "/api/objects/product_barcodes",
        {"product_id": muesli["id"], "barcode": alias_for(store, "MUESLI")},
    )
    client.put(f"/api/objects/products/{muesli['id']}", json={"active": 0}).raise_for_status()
    oat_line = {"text": "OATS", "price": 1.0, "amount": 500, "product_name": oats["name"]}
    line = {"text": "MUESLI", "price": 2.0, "amount": 750}
    for request in (
        line,
        {**line, "product_id": muesli["id"]},
        {**line, "product_name": muesli["name"]},
    ):
        result = await call_tool(
            "purchase_receipt", store=store, total=3.0, lines=[oat_line, request]
        )
        assert result["status"] == "rejected", result
        assert "is inactive" in _line(result, 2)["issue"]
    assert _stock(api_get, oats["id"]) == []


async def test_shopping_list_reduced_and_deleted_including_parent(
    call_tool, api_get, api_post, api_delete, make_product, store
):
    fruit = make_product("Fruit")
    apple = make_product("Apple", parent_id=int(fruit["id"]))
    pear = make_product("Pear")
    rows = []
    for product, amount in ((fruit, 5), (apple, 2), (pear, 5)):
        rows.append(
            int(
                api_post(
                    "/api/objects/shopping_list",
                    {"product_id": product["id"], "amount": amount, "shopping_list_id": 1},
                )["created_object_id"]
            )
        )
    try:
        result = await call_tool(
            "purchase_receipt",
            store=store,
            total=4.0,
            lines=[
                {"text": "APPLES", "price": 3.0, "quantity": 3, "amount": 3, "product_name": apple["name"]},
                {"text": "PEAR", "price": 1.0, "quantity": 2, "amount": 2, "product_name": pear["name"]},
            ],
        )
        assert result["status"] == "booked", result
        left = {
            int(r["product_id"]): float(r["amount"])
            for r in api_get("/api/objects/shopping_list")
            if int(r["id"]) in rows
        }
        assert left == {int(fruit["id"]): 4, int(pear["id"]): 3}
        changes = {c["product_name"]: c for c in result["shopping_list"]}
        assert changes[apple["name"]]["left"] == 0
        assert changes[fruit["name"]]["left"] == 4
        assert changes[pear["name"]]["left"] == 3
        assert {c["unit_name"] for c in result["shopping_list"]} == {"piece"}
    finally:
        for row in api_get("/api/objects/shopping_list"):
            if int(row["id"]) in rows:
                api_delete(f"/api/objects/shopping_list/{row['id']}")


async def test_kg_line_with_placeholder_conversion_needs_real_one(
    call_tool, api_get, make_product, store
):
    # Purchase unit kg: Grocy creates a 1:1 kg <-> piece conversion by itself.
    melon = make_product("Melon", stock_unit="piece", purchase_unit="kg")
    line = {
        "text": "MELON",
        "price": 3.0,
        "quantity": 1.5,
        "unit": "kg",
        "product_name": melon["name"],
    }
    plan = await call_tool("check_receipt", store=store, total=3.0, lines=[line])
    first = _line(plan, 1)
    assert first["status"] == "needs_conversion", plan
    assert "placeholder" in first["issue"]

    fixed = await call_tool(
        "create_quantity_unit_conversion",
        product_id=melon["id"],
        from_unit_name="kg",
        to_qu_id=melon["qu_id_stock"],
        factor=0.5,
    )
    assert fixed["status"] in ("success", "updated"), fixed
    plan = await call_tool("check_receipt", store=store, total=3.0, lines=[line])
    assert plan["ok"] is True, plan
    assert _line(plan, 1)["amount"] == 1
    assert _line(plan, 1)["rounded_from"] == pytest.approx(0.75)


async def test_piece_line_with_placeholder_pack_conversion_warns(
    call_tool, api_get, make_product, store
):
    # Purchase unit pack: Grocy creates a 1:1 pack <-> piece conversion by itself.
    rolls = make_product("Rolls", stock_unit="piece", purchase_unit="pack")
    line = {"text": "ROLLS", "price": 2.0, "quantity": 2, "product_name": rolls["name"]}
    plan = await call_tool("check_receipt", store=store, total=2.0, lines=[line])
    assert plan["ok"] is True, plan
    first = _line(plan, 1)
    assert first["amount"] == 2 and "placeholder" in first["warning"]

    result = await call_tool("purchase_receipt", store=store, total=2.0, lines=[line])
    assert result["status"] == "booked", result
    [barcode] = _barcodes(api_get, rolls["id"])
    assert barcode["amount"] is None  # a placeholder is no package size to remember


async def test_kg_line_through_chained_placeholder_needs_real_conversion(
    call_tool, api_get, api_post, api_delete, make_product, store
):
    # Purchase unit g: Grocy adds a 1:1 g <-> piece placeholder. With a global
    # kg -> g conversion Grocy resolves kg -> piece = 1000 through it.
    kg, g = _unit_id(api_get, "kg"), _unit_id(api_get, "g")
    figs = make_product("Figs", stock_unit="piece", purchase_unit="g")
    existing = [
        c
        for c in api_get("/api/objects/quantity_unit_conversions")
        if c["product_id"] is None and {c["from_qu_id"], c["to_qu_id"]} == {kg, g}
    ]
    created = None
    if not existing:
        created = api_post(
            "/api/objects/quantity_unit_conversions",
            {"from_qu_id": kg, "to_qu_id": g, "factor": 1000},
        )["created_object_id"]
    try:
        line = {
            "text": "FRESH FIGS",
            "price": 2.0,
            "quantity": 0.5,
            "unit": "kg",
            "product_name": figs["name"],
        }
        plan = await call_tool("check_receipt", store=store, total=2.0, lines=[line])
        first = _line(plan, 1)
        assert first["status"] == "needs_conversion", plan
        assert "placeholder" in first["issue"]

        await call_tool(
            "create_quantity_unit_conversion",
            product_id=figs["id"],
            from_unit_name="kg",
            to_qu_id=figs["qu_id_stock"],
            factor=20,
        )
        plan = await call_tool("check_receipt", store=store, total=2.0, lines=[line])
        assert plan["ok"] is True, plan
        assert _line(plan, 1)["amount"] == pytest.approx(10)
    finally:
        if created is not None:
            api_delete(f"/api/objects/quantity_unit_conversions/{created}")


async def test_alias_in_placeholder_unit_needs_conversion(
    call_tool, api_post, make_product, store
):
    # Stocked in g, bought in packs: pack <-> g is Grocy's 1:1 placeholder.
    rice = make_product("Rice", stock_unit="g", purchase_unit="pack")
    api_post(
        "/api/objects/product_barcodes",
        {
            "product_id": rice["id"],
            "barcode": alias_for(store, "BASMATI RICE"),
            "qu_id": rice["qu_id_purchase"],
            "amount": 1,
        },
    )
    plan = await call_tool(
        "check_receipt", store=store, total=1.5, lines=[{"text": "BASMATI RICE", "price": 1.5}]
    )
    first = _line(plan, 1)
    assert first["status"] == "needs_conversion", plan
    assert "placeholder" in first["issue"] and "has no conversion" not in first["issue"]
    assert "create_quantity_unit_conversion" in first["issue"]


async def test_same_text_assigned_to_two_products_blocks_both(
    call_tool, api_get, make_product, store
):
    plums = make_product("Plums")
    kiwis = make_product("Kiwis")
    lines = [
        {"text": "EXOTIC FRUIT", "price": 1.0, "amount": 1, "product_name": plums["name"]},
        {"text": "EXOTIC  FRUIT", "price": 2.0, "amount": 1, "product_name": kiwis["name"]},
    ]
    plan = await call_tool("check_receipt", store=store, total=3.0, lines=lines)
    assert plan["ok"] is False
    assert "two products" in _line(plan, 1)["issue"]
    assert "two products" in _line(plan, 2)["issue"]

    lines[1]["remember_alias"] = False
    plan = await call_tool("check_receipt", store=store, total=3.0, lines=lines)
    assert plan["ok"] is True, plan


async def test_empty_store_is_rejected(call_tool, api_get, make_product):
    oats = make_product("Oats")
    lines = [{"text": "OAT FLAKES", "price": 1.0, "amount": 1, "product_name": oats["name"]}]
    plan = await call_tool("check_receipt", store="  ", total=1.0, lines=lines)
    assert plan["ok"] is False and "store" in plan["error"]
    result = await call_tool("purchase_receipt", store="", total=1.0, lines=lines)
    assert result["status"] == "rejected", result
    assert _stock(api_get, oats["id"]) == []


async def test_tare_weight_product_is_not_supported(
    call_tool, client, make_product, store
):
    flour = make_product("Flour jar", stock_unit="g")
    client.put(
        f"/api/objects/products/{flour['id']}",
        json={"enable_tare_weight_handling": 1, "tare_weight": 300},
    ).raise_for_status()
    plan = await call_tool(
        "check_receipt",
        store=store,
        total=1.0,
        lines=[{"text": "FLOUR", "price": 1.0, "amount": 1000, "product_name": flour["name"]}],
    )
    assert plan["ok"] is False
    assert "tare" in _line(plan, 1)["issue"]


async def test_purchase_receipt_is_marked_destructive(mcp_app):
    tools = {t.name: t for t in await mcp_app.list_tools()}
    assert tools["purchase_receipt"].annotations.destructiveHint is True
