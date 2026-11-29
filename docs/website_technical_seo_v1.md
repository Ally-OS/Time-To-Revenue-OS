# SEO01 technical SEO runner (technical-seo-v1)

Extends `tools/aos_website_seo.py` (competitor comparator unchanged). `run_technical_seo(snapshot)` is a pure,
offline function over a public-only snapshot, schema `ttros.seo.acceptance-input.v1`
(`scope.domain`, `routes[{url,target,preview?,redirects?}]`, `target.robots`, `target.sitemap`).

Checks: HTTP/content-type, HTTPS, noindex (meta + X-Robots-Tag), robots.txt allow + Sitemap, title/description/H1/lang/viewport,
single absolute self-canonical on the scoped domain, JSON-LD syntax, image alt, redirects, preview non-indexable and metadata parity,
rendered-vs-source metadata parity, sitemap validity (DTD refused), scope, duplicates, coverage, robots conflict.

Boundaries: routes on other domains and protected application paths (`/admin`, `/api`, `/case(s)`, `/review`, `/intake`, ...)
are refused and never inspected; protected URLs in a sitemap fail the gate. No network, model, clock or filesystem access.

Use: `python tools/aos_website_seo.py --technical snapshot.json` or `POST /api/website/preparations/technical-seo`.
Receipt schema `ttros.seo.technical-receipt.v1`; verdict is `pass` only with zero failed checks. Limits: snapshot-based; no ranking,
indexation or rich-result eligibility claim.


A generic AF01 fixture for tests: `tests/fixtures/application_factory/af01.json`.
