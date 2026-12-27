# Changes for the next release

Collects user-visible changes since the last release. Home Assistant shows
`CHANGELOG.md` from `main` in its update dialog, so pending entries live here
and move into `CHANGELOG.md` as a version section when the release is cut
(ADR-058, `grocy-mcp-build-release` skill). Sections, in this order, only when
they have an entry: `Added`, `Changed`, `Fixed`, `Removed`, `Internal`.

### Changed

- Skills: `grocy-product-management` reminds the user to reset the quick consume and quick open amounts after a stock unit change, because Grocy converts them too (1 g becomes 0.004 jar).
- Receipt import: `purchase_receipt` puts the note of the matched receipt alias before the receipt note on the stock entry (`organic, 400 g jar · REWE 2026-01-15`) and saves the last price per purchase unit on matched and newly learned aliases. Thanks to @Sinkleberg (#55).
