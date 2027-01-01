# Changes for the next release

Collects user-visible changes since the last release. Home Assistant shows
`CHANGELOG.md` from `main` in its update dialog, so pending entries live here
and move into `CHANGELOG.md` as a version section when the release is cut
(ADR-058, `grocy-mcp-build-release` skill). Sections, in this order, only when
they have an entry: `Added`, `Changed`, `Fixed`, `Removed`, `Internal`.

### Fixed

- `get_master_data`, `get_recipes`, `get_shopping_list` and `get_meal_plan` report a Grocy error (wrong API key, Grocy not reachable) as `status: "error"` with Grocy's message, as the other tools do. Before, the message was hidden behind an output validation error.
- Receipt import and scan list: products with a short Korean, Japanese or Chinese name (`얼음`, `牛乳`) are proposed as `candidates`. Words under 4 letters were ignored, which in these scripts left out most everyday products.
### Added

- Products: `create_product` and `update_product` set the default store with `store_name` (`""` clears it in `update_product`). `get_products(details=True)` and the result of `update_product` return it as `store_id` and `store_name` (#37).
