# Customer onboarding
> Revisit: when a second onboarding surface (CLI, Telegram) or a new source type is added. · Last touched: 2026-11-28.

One owner-led path for any business on a TTROS installation, from "who are you" to a first held, branded deliverable. It is
generic software; a business is data. It builds on, and never replaces, Brand01 ([BRAND_ONBOARDING.md](BRAND_ONBOARDING.md)),
the Business Brain writer, source intake, the Jobs runner and the Dashboard operator gate.

## What the owner sees
Dashboard → Company Home banner → **Set up your business assistant** (`/onboarding`), one column on a phone:

| Step | What happens | Derived from |
|---|---|---|
| Sign in and model connection | Owner identity and model sign-in state. Forms work without a model. | Verified operator principal; Codex readiness probe (no model call) |
| Your business | Name, website (or none), country, time zone, industry | `company/onboarding/state.json` |
| Website and files | Public site (home plus a few same-host pages) and chosen files are read; originals kept by hash | stored sources + durable intake status |
| Tell us how you work | Eleven plain questions, three optional (services, customers, difference, goals, boundaries, approval, tone, voice sample, and more) | confirmed facts |
| Review and approve | Confirm what was found, pick between conflicting values, preview brand and voice, approve both | candidate revisions |
| Connect your accounts | Optional; skip is a recorded choice | `context/account_connections.json` |
| First piece of work | One held, branded package (cover, carousel, PDF, summary article, outreach draft) | the Job's own verified artifacts |

Progress is never remembered separately: each step's state is derived from the records above, so a closed browser, a restart
or a second device resumes at the first open step. Setup is complete when the essential steps are done; skipped optional
items stay listed as skipped.

## Rules the code enforces (`tools/customer_onboarding.py`)
- **Observation is not fact.** Website and file text becomes a *candidate*. Only the owner's own answer or explicit choice makes
  it confirmed. Two different values for one question are a **conflict** until the owner picks one; a later observation never
  overrides an owner choice. Something David relays from chat is a *suggestion* until confirmed in the Dashboard.
- **Approval is one owner act** on exact brand and voice revision hashes, available only on the owner-only route. Jobs and David
  have no approve capability (`onboarding.status` and `onboarding.note` are read and suggest-only).
- **No overwrite of existing knowledge.** Brain notes are replaced only when absent, still the empty skeleton, or written by
  onboarding. Existing marketing settings are preserved.
- **Untrusted text is data.** Sentences addressed to an assistant are removed from observations and counted; fetched pages never
  trigger an action. Fetching uses the existing public-address-only fetcher (no private addresses, credentials, redirects off host);
  IP-literal websites are refused at save time.
- **Isolation.** Everything is under this installation's root and Business Brain; symlinked stores are refused; another
  installation's revisions are unknown. Intake runs against this installation's own vault, search index and graph.
- **No model call, no spend, no external effect.** Deterministic steps never call a model; the first package is produced from
  the owner's own answers (supplied-copy mode, zero model calls) and is held. Public copy cannot contain first person, numbers,
  links or contact details; the page names the answer to rewrite instead of failing silently.
- **Idempotent.** Same input, same hash, same revision, same Job (dedupe key).

## Voice (Human Language Profile)
`aos_icm.read("icm:human-language-profile")` reads the installation's own **approved** revision from
`company/hlp/` (hash-verified; a candidate or an installation with a state file but no approval is a refusal, never a fallback
to another operator's profile). An installation with no `company/hlp/state.json` keeps the existing configured profile path.

## Brand mapping
Brand01 stores six roles. The owner's *main* colour fills the required `olive` slot, the *accent* fills `gold` (defaults to main),
and muted and line colours are derived from text and background to keep 4.5:1 contrast; derivations are recorded in the
revision's `source_refs`. No hue is mandatory. Logo and fonts are optional: an absent asset means a text masthead and fallback
font, and an uploaded logo needs the owner to state a right (`owned`, `licensed`, `owner_approved`) and where it came from.

## HTTP (all owner-only, `/api/onboarding/*`)
`GET status` · `POST profile | website | upload | answer | choose | confirm | defer | asset | candidates | approve | deliverable | intake`.
Mutations require the same-origin proof the Dashboard already uses. Status polling resumes background intake after a restart.

## What this does not do
No provider data is read, no external message is sent, nothing is published, scheduled or paid for. Customer terms, data
location, business-only accounts, TLS, backup and the model entitlement for a hosted installation are owner and host
decisions outside this code.
