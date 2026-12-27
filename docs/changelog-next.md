# Changes for the next release

Collects user-visible changes since the last release. Home Assistant shows
`CHANGELOG.md` from `main` in its update dialog, so pending entries live here
and move into `CHANGELOG.md` as a version section when the release is cut
(ADR-058, `grocy-mcp-build-release` skill). Sections, in this order, only when
they have an entry: `Added`, `Changed`, `Fixed`, `Removed`, `Internal`.

### Added

- `merge_products` merges a duplicate product into the one to keep: stock with best-before dates and prices, the journal, barcodes, conversions, recipe ingredients, meal plan and shopping list move over, then the duplicate is deleted. It refuses, without changing anything, when amounts would become wrong, e.g. with different stock units or package sizes. Skill `grocy-product-management` uses it instead of the manual steps (#39).
- `update_product` sets the quick consume and quick open amounts (`quick_consume_amount`, `quick_open_amount`). Its result and `get_products(details=True)` return them, together with `move_on_open`, the default consume location and `default_best_before_days_after_open` (#60).
- Receipt import: receipt lines take a `note` with the brand or variety. It goes on the stock entry and is remembered with the receipt alias, so the next receipt sets it on its own; `check_receipt` shows it per line. Known aliases without a note get one the same way, existing notes stay (#63).
- Recipes: `update_recipe_ingredient` takes `product_name` or `product_id` to replace an ingredient's product. The ingredient keeps its note, group and unit, and the amount is converted to the new product's stock unit (#52).
- Stock: `get_stock(query=...)` finds every product whose name contains the term (#59).
- Recipes: `get_recipes(recipe_id=...)` returns that one recipe with details (#59).
- Skills: `grocy-receipt-import` sets the note from what the user says or the receipt text makes clear.

### Changed

- **Breaking:** meal plan dates have one name in input and output: `get_meal_plan` takes `start_date` and `end_date` instead of `from_date` and `to_date`, `create_meal_plan_entry` takes `day` instead of `date`. The old names are rejected with the list of valid ones; reload the `grocy-meal-planning` skill and change the names in your own prompts (#59).
- **Breaking:** `consume_recipe` no longer takes `servings`: Grocy ignores the number and always books the recipe's own servings, which the result now names. For another number, the assistant books the scaled ingredients one by one with `consume_product`; reload the `grocy-meal-planning` skill (#78).
- Stock bookings, recipes and the meal plan: the tools answer with what they did instead of Grocy's raw response, so the `result` field is gone (#46). `purchase_product`, `open_product` and `transfer_product` name the product and the amount with its unit, the first two also the stock and opened amount afterwards; `consume_recipe` lists what was taken from stock (`consumed`), `add_recipe_missing_to_shopping_list` what was put on the list (`added`), and `create_meal_plan_entry` returns the new entry.
- Products: `get_products(details=True)` lists the unit conversions that apply to all products once, as `global_unit_conversions`; `unit_conversions` of a product holds only its own (#46).
- **Breaking:** `create_quantity_unit_conversion` leaves an existing conversion with another factor unchanged and returns it (`status: "exists"`); `overwrite=True` replaces the factor. Grocy's automatic 1:1 conversion is still replaced right away, and the same factor again returns `status: "unchanged"` (#61).
- Receipt import: `purchase_receipt` puts the note of the matched receipt alias before the receipt note on the stock entry (`organic, 400 g jar · REWE 2026-01-15`) and saves the last price per purchase unit on matched and newly learned aliases. Thanks to @Sinkleberg (#55).
- Receipt import: weight lines of products stocked in pieces (or another countable unit) book whole pieces, rounded half up and at least 1: 1.27 kg of bananas at 5 per kg book 6 instead of 6.35. `rounded_from` shows the exact amount (#35).
- Receipt import: a line of a product bought and stocked in pieces no longer books 1 per pack silently. `check_receipt` returns the new status `needs_amount` until the line has an `amount`; the receipt alias remembers the count (also 1 for single pieces), so each receipt text is asked only once. Receipt texts learned before keep their count of 1; correct it with `add_product_barcode(barcode="<store>:<text>", product_name=..., amount=...)` (#41).
- Stock: `get_stock` for a parent product also returns the rows of its child products. Before, "Flour" looked out of stock while "Rye flour" was there (#40).
- Skills: `grocy-recipe-import` adds ingredients without an amount ("salt to taste") as optional with a note, so they no longer count as missing.

### Fixed

- Receipt import: a line resolved to a parent product without own stock gets an `issue` with the parent's children as `candidates`, instead of failing in Grocy after half of the receipt is booked. A line of an inactive product gets an `issue` too (#40).
- Receipt import: a known receipt text without a package size remembers the first `amount` given for it. Before, a text first bought by weight, or booked as 1 per pack despite the warning, asked for the size again on every receipt (#41).
- Add-on: `/health` answers 200 while Grocy is down, with `"grocy": "unreachable"` in the body, so the Home Assistant watchdog no longer restarts the add-on for it. The check of Grocy takes at most 5 s and no longer holds up other requests (#29).
- The log says at start-up which Grocy version the server is connected to, or why Grocy cannot be used (unknown host, connection refused, wrong token) (#28).
- Standalone setup: the scanner page opens in a browser. Caddy asked for the bearer token on `/scan` too, which a browser cannot send; now the page and its API are limited to `MCP_ALLOWED_IPS` only, `/mcp` still needs the token. Anyone in the allowed networks can book stock there; the README says how to narrow that (#50).
- Open Food Facts: the search by product name uses the new Open Food Facts search service instead of the old endpoint, which timed out or answered with an error (#27).
- `consume_product` no longer reports an error after a successful booking when Grocy's new stock cannot be read, which made agents book twice. It answers with a warning, as do the other booking tools (#46).
- Inventory: `set_stock_amount` and `book_scan_list_as_inventory` book a lower count as an inventory correction instead of consumption, so a count no longer distorts Grocy's consumption statistics (#53).
- `update_product` with a new stock unit sets the quick consume and quick open amounts to 1 in the new unit, unless given: Grocy converts them too, so 1 g became 0.002 pack (#60).
- `update_product` with a new stock unit converts the minimum stock, which Grocy leaves as it is (500 g became 500 packs). Without a real conversion it keeps the number and warns. `calories` given in the same call are no longer converted by Grocy, and a `purchase_to_stock_factor` given in the same call is used for the conversion (#60).
