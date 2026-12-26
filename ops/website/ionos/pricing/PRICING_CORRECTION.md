# /pricing metadata and wording correction (staged, not deployed)

Separate from the `.htaccess` routing/header work in PR #4436. Nothing here changes routing, headers or prices.

## Source provenance

- The React source for nijaaitrading.com is not in any branch of this repository. `Buy NIJA Lessons` and
  `Most Popular` occur only in the deployed build (`frontend/static/js/subscription-ui.js` is an older, unrelated page).
- `Pricing-CPMDxzMv.deployed.js` is the exact lazy chunk served at
  `https://nijaaitrading.com/assets/Pricing-CPMDxzMv.js` (SHA-256
  `8b2cec40b715b489bd5609e75d7f9ac4ab623633e6cabf3f13d614f98ade903f`), loaded by `assets/index-CSMKv-PY.js`.
- The canonical editable source is held in the IONOS site editor. An authenticated export has not been obtained.

## Change (3 spans)

| Before | After |
|---|---|
| Product JSON-LD `NIJA AI Trading` (no offers, review or rating; flagged invalid by Search Console) | WebPage JSON-LD from Issue #9 (name, description, url, isPartOf WebSite) |
| Badge `Most Popular` (rendered uppercase) | `Planned Founding 100` (renders `PLANNED FOUNDING 100`) |
| CTA `Buy NIJA Lessons` → `/trading-foundations` | `Explore Trading Foundations` → `/trading-foundations` |

Unchanged: `$99` one-time, `14 Days Free` then `$50/month`, `$99 per month (planned)`, both
`Join the Founding 100 Waitlist` → `/founding-waitlist` CTAs, all notes and disclaimers, the
`pricing_view` analytics call, and the `Organization`, `WebSite` and `BreadcrumbList` JSON-LD from `index.html`.

## Applying it

Preferred: make the same three edits in the IONOS editor source (the `Pricing` page component) and rebuild.

If only the build can be changed:

```bash
python3 ops/website/ionos/pricing/apply_pricing_correction.py \
  --chunk Pricing-CPMDxzMv.js --out Pricing-CPMDxzMv.js.new
```

The script refuses any chunk whose SHA-256 differs from the reviewed build, and each replacement must match exactly
once. Upload needs Dante's approval for the exact file. Rollback: re-upload the saved original chunk.

## Tests

`python3 -m unittest tests.test_ionos_pricing_correction`
