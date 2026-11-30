# Brand onboarding and marketing production
> Revisit: when a brand input (logo, font, website observation) gets an automated intake. · Last touched: 2026-11-28.

One generic capability for every business on a TTROS installation. A business is data: a registered client scope, one
brand package and its approved sources. No code names a company. Layer 1 code (`tools/brand_package.py`,
`tools/brand_render.py`, the `package` input of `marketing.content`); layer 3 data (`company/brand/<scope>/`).

## What a brand package is
- `revisions/<sha256>.json`: an immutable revision. Its identity is the hash of its canonical JSON.
- `state.json`: which revision is **approved**, which is the **candidate**, and the history. Approval never changes a hash.
- `assets/<sha256>.<ext>`: logo and font bytes, each with a stated right (`owned`, `licensed`, `owner_approved`) and provenance.
- `BRAND.md`: readable projection of the approved revision. Derived, never authoritative.
- Positioning, voice and the Human Language Profile are **referenced** (`positioning_refs`, `hlp_ref`), never copied.

## Onboard a new business (target: under an hour of owner time)
1. Register the client scope in `context/client_scope_registry.json` (existing process). Set `brand_scope` in the
   installation's `context/marketing_linkedin.json` next to the company, audience, objective, pillar and CTA.
2. Collect: name, public domain, one-line positioning, a short direction note, six core colours
   (`ink, paper, olive, gold, muted, rule`; extra named colours allowed), the Human Language Profile reference.
   Optional: logo PNG/JPG, licensed heading and body font files, source records for each (brand PDF, website stylesheet).
3. `python3 tools/brand_package.py onboard --scope SCOPE --brand brand.json --by NAME` records a **candidate** and prints
   `blocking` problems (cannot be approved) and `gaps` (honest limits shown on every receipt).
   Same content gives the same revision, so re-running is safe. A website observation is only a candidate source.
4. The owner reviews, then `python3 tools/brand_package.py approve --scope SCOPE --revision SHA --by NAME`.
   Approval is a human act and is not reachable from a Job or David.
5. Ask David for a package (below). Until approval, a request must set `use_candidate_brand: true` and every image
   carries a `REVIEW DRAFT` marker.

## Ask David for a package
`marketing.content` takes an optional `package` input: `formats` (`cover, carousel, pdf, video, article, captions`),
`brand_revision` (pin an exact revision; a superseded or foreign hash is refused), `use_candidate_brand`, and an optional
`brief` of operator-authored copy.
- Without a `brief`: the existing writer drafts and verifies the post (one bounded model call), then code turns that
  verified post into slides. Rendering adds no model call.
- With a `brief`: no drafting call. Every slide cites one of the request's approved evidence refs; claims are **not**
  machine-verified and the receipt says so.
Either way: copy passes the existing public-copy rules (no first person, numbers, links, contact details, em dashes or
inflated words) and the request's confidential terms; output is held; nothing is published, sent or scheduled.
Files appear as Job artifacts (hash-verified) and download through the authenticated Dashboard route
`/api/david/jobs/<job>/artifacts/<name>`, owner only.

## Limits to state to a customer
No logo or font is invented: absent assets mean a text masthead and a fallback font. PDF uses a standard font. Video is
silent, text-led, vertical, 4 seconds per slide, and needs a host `ffmpeg`. Slide text is limited to Western European
characters. No platform publishing, scheduling or performance reading exists yet.

## Customer isolation
A scope can only read its own `company/brand/<scope>/`. The scope comes from the installation's settings, never from a
request. A revision hash from another scope is refused as unknown. Symlinks in the store are refused.
