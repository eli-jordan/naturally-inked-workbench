# Pinterest API implementation plan

Written 2026-12-30 from the [spec](spec.md), the [technical design](technical-design.md) and the
[interactions document](interactions.md). Status: not started. This plan owns the delivery
sequence:

- **spec.md** owns what the feature does;
- **technical-design.md** owns how it is built, with
  [ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md);
- **interactions.md** owns UI behaviour, and its *What to copy and what not to* says which mockup
  markup to lift;
- **[standard-access.md](standard-access.md)** owns the Standard request.

Cite their sections rather than restating them.

The UI mockup is the marver scene `src/ui/design/scenes/pinterest-api/` on the branch
`prototype/pinterest-api-mockups` (never merges), with screenshots in [mockups/](mockups/).

## Decisions

The seller's decisions of 2026-12-30, not to be reopened:

| Id | Decision |
|---|---|
| D1 | Connecting is CLI only. `etsy-listings pinterest auth` runs Pinterest's consent twice during Trial, production then sandbox (same authorize URL; the sandbox code is exchanged at the sandbox token URL). Tokens are stored outside git like the Etsy token, persisted before use (ADR-0027), refreshed automatically and **not backed up**. `disconnect` deletes both tokens and the stats cache file, clears `pinterest_id` and `url` on pin records (board names stay), and keeps only the sandbox pin and board ids of the sandbox records. A failed refresh shows "Pinterest needs you: run `etsy-listings pinterest auth`" and pushes. Scopes: `boards:read`, `boards:write`, `pins:read`, `pins:write`, `user_accounts:read`. |
| D2 | Stats: a daily job reads `GET /v5/pins/{pin_id}/analytics` for every pin published in the last 90 days (IMPRESSION, SAVE, PIN_CLICK, OUTBOUND_CLICK, today − 89 to today), held in memory and in one `.cache/` file replaced daily, deleted when a day old, on disconnect and on a failed or partial read, and excluded from backups. Startup loads a fresh file or re-reads with "Loading Pinterest stats…". No history: the Chrome read-back's snapshots are deleted. Stats views stop at 90 days back. PROCESSING days show as pending. Auto-adjust (8 weeks) uses memory. |
| D3 | The weekly agent's brief gets rankings only (strong / average / weak per listing and per pin type, and board names), never Pinterest numbers. |
| D4 | During Trial the bulk CSV stays the live path and the agent keeps uploading it in Chrome. The agent's upload turn, reporting which pins Pinterest accepted, confirms the upload (pins go `scheduled`). The app then confirms **each pin when it publishes**: from its slot time it looks for the pin in `GET /v5/pins` at slot + 20 s, 1, 10, 30, 60 and 120 min; found → `posted` with its id and link; not found by slot + 2 h → the pin needs you ("Didn't post", push, **Check again**). This replaces the verify turns; Monday's read-back becomes an app job too. The production pin and board lists skip the account's sandbox pins and boards everywhere (seller's decision and live probe, 2026-12-30). |
| D5 | Shadow posting: for 14 days from a start date in `pinterest.yaml`, every approved pin is also created in the sandbox at its slot time, its new board first. Videos are skipped. Sandbox pins are recorded apart and never affect stats or week status. |
| D6 | **Post now** on every approved pin, desktop and phone. During Trial it creates the pin in the sandbox and doesn't change its status. After Standard it publishes with a confirm step, marks the pin posted and skips its slot (built for, switched on in a later PR). |
| D7 | Every pin gets `ai_disclosures` `AI_MODIFIED`; pins showing a model also `SYNTHETIC_PERFORMER`. |
| D8 | Apply for Standard after 3 clean days of shadow posting. Going live after approval is a code change in a later PR (*Follow-ups*). |
| D9 | The site and its privacy page stay as they are. |
| D10 | Route: this docs PR first, then `implement-stack`. |

Delivery decisions:

| Id | Decision |
|---|---|
| P0 | Hard PRs run on `claudeAgent` `claude-opus-5-6` at **medium** effort; standard and mechanical PRs on `antigravity` `gemini-4-neon` at **high** thought level. Each falls back to the other when its provider hits a limit (the seller's choice, 2026-12-30). |
| P1 | Nothing in CI reaches Pinterest. `FakePinterest` stands in for both environments; contract tests replay scrubbed cassettes. |
| P2 | The simulator uses `FakePinterest` from PR 2 on, so every UI PR can be clicked through on the simulator port and screenshotted beside the mockups. |
| P3 | No PR touches deploy, the editor or the Images tab, so the GitHub e2e workflow runs once, on the top of the stack (G4). If it fails, bisect down the stack. |
| P4 | Delegates never use the live workspace or a real Pinterest token. The first real `auth` runs in PR 8, with the seller, after the stack is merged and deployed. |
| P5 | No PR writes a token, the app secret or a token path from the seller's machine into the repo, a log or a brief. |

## Delivery sequence

| PR | Title | Difficulty |
|---|---|---|
| 0 | Stack base: docs, ADR and mockups | — |
| 1 | The Pinterest client: OAuth, tokens, transport and the fake | hard |
| 2 | Connecting: `auth`, `disconnect`, needs-you, backups and the connection section | standard |
| 3 | Live stats: the daily read, memory, the cache file and Pin stats | hard |
| 4 | Per-pin publish check, Monday's read-back and the sandbox filter | hard |
| 5 | Rankings in the brief | standard |
| 6 | Sandbox: making a pin, AI labels and shadow posting | hard |
| 7 | Post now | standard |
| 8 | Going live on Trial: guide, check and the first sign-in | mechanical |

Size: aim for under about 1,500 changed lines per PR, not counting regenerated OpenAPI and
client files, cassettes and lockfiles. A PR that can't fit splits at a seam the orchestrator
agrees.

### PR 0 — Stack base: docs, ADR and mockups

Not implemented by a delegate; the design agent opens it on a branch from `main`.

Scope:

- `docs/features/pinterest-api-20261230/`: `spec.md`, `technical-design.md`, `interactions.md`,
  this plan, `standard-access.md`, `mockups/*.png`.
- `docs/adr/0082-…` and its row in `docs/adr/README.md`; ADR-0079's status line amended.
- The weekly pins docs brought in line: `technical-design.md` *When the API arrives*, the spec's
  *Posting* and *After posting*, `spikes.md` S1.
- A row in `docs/README.md`'s features table.
- Not the marver scene: it stays on `prototype/pinterest-api-mockups`.

Exit when: the PR is open and G3 passes on it.

### PR 1 — The Pinterest client: OAuth, tokens, transport and the fake

Technical design: *Endpoints and tokens*, *Modules* (the `core/clients` rows), *Credentials*,
*Transport, limits and errors*.

Scope:

- Move `core/clients/etsy/callback.py` to `core/clients/oauth_callback.py`; Etsy imports it from
  there. No behaviour change.
- `core/clients/pinterest/`: `oauth.py`, `tokens.py`, `transport.py`, `models.py`, `client.py`,
  `fakes.py`, with `__all__` and the package docstring; Import Linter layers updated.
- `PINTEREST_APP_ID_VAR`, `PINTEREST_APP_SECRET_VAR` in `core/config/secrets.py`; the three
  layout names in `core/workspace/layout.py`; `KV_PINTEREST_AUTH` and `KV_PINTEREST_CALLS`.
- Contract cassettes for `user_account`, `boards`, `pins` (two pages), one pin's analytics,
  sandbox `boards` and `pins` create, a 429 with `Retry-After`, a 401 code 3 and a refresh, all
  scrubbed.

Exit when:

- tests cover: the authorize URL's exact query (client id, redirect, comma-joined scopes, state);
  the code and refresh forms with HTTP Basic; `TokenResponse` reading `expires_in` and
  `refresh_token_expires_in`; the token file written before the new access token is used (a
  refresh whose save raises leaves the old file and doesn't call the API); a second store
  refreshing the same file under the lock; `invalid_grant` re-reading the file once, then
  `PinterestAuthError`; production and sandbox bases and token URLs never crossed; `pins()`
  following `bookmark` to the end; analytics parsing `daily_metrics` with `READY` and
  `PROCESSING`; 429 waiting `Retry-After`, then the 2–32 s backoff, then `PinterestRateLimited`
  after 5 tries; 401 code 3 not retried; the daily count rolling over at UTC midnight and
  refusing reads at 900; the Etsy callback tests passing unchanged from the new module;
- `lint-imports` passes with the new package;
- G1 and G3 pass.

### PR 2 — Connecting: `auth`, `disconnect`, needs-you, backups and the connection section

Technical design: *Credentials* (refresh failure), *`etsy-listings pinterest auth`*,
*`etsy-listings pinterest disconnect`*, *Backups*. Interactions: *Pinterest needs you*,
*Settings: Pinterest connection*. Mockups: `desktop-05-needs-auth`, `phone-03-needs-auth`,
`desktop-06-settings-connection`.

Scope:

- `core/application/pinterest/connection.py` (`PinterestConnection`).
- `cli/pinterest.py`: `auth` (with `--production-only`, `--sandbox-only`) and `disconnect`,
  running locally; the app key prompt through `cli/prompts.py`. `disconnect` also clears
  `pinterest_id` and `url` on pin records and keeps board names (the sandbox tables arrive in
  PR 4, which adds them to `disconnect`).
- `GET /api/pinterest/connection`, `POST /api/pinterest/connection/refresh`,
  `POST /api/pinterest/connection/forget`; export OpenAPI, regenerate the client.
- The three `EXCLUDES` and their writer pins in `test_backup_excludes.py`.
- UI: `ConnectionAlert` on every Pinterest tab; `ConnectionSection` at the top of Settings.
- Simulator: `FakePinterest` wired for both environments; a switch to set `KV_PINTEREST_AUTH`.

Exit when:

- tests cover: `auth` with fake backends doing production then sandbox, each code exchanged at
  its own token URL, both files written, the state checked, the server told; `--sandbox-only`
  leaving the production file alone; `auth` asking for and storing the app key only when
  missing; `disconnect` deleting both token files and the stats file and calling `forget`, and
  working with no server; `disconnect` clearing `pinterest_id` and `url` on every pin record
  while keeping its board, status and everything else; a refresh failure writing `KV_PINTEREST_AUTH` and pushing once, a
  second failure not pushing again, a success clearing it; the backup excludes matching the
  three files and nothing else under `.auth/` or `.cache/`;
- Vitest covers the banner (info before the first sign-in, danger after a failure, the command's
  copy button) and the connection section's states;
- a browser test on the simulator shows the banner on Pins and Pin stats;
- screenshots beside `mockups/desktop-05`, `desktop-06` and `phone-03` in the PR body;
- G1, G2 and G3 pass.

### PR 3 — Live stats: the daily read, memory, the cache file and Pin stats

Technical design: *Stats* (all), *Data model* (the migration's first statement). Interactions:
*Pin stats*, *Pin details: stats*. Mockups: `desktop-03-stats-loading`,
`desktop-04-stats-90-days`, `phone-02-stats-90-days`.

Scope:

- The state migration's `json_remove` of `$.stats`; `Pin.stats` and `PinStats` removed;
  `week readback` stops writing snapshots (its turn goes in PR 4).
- `core/application/pinterest/live_stats.py` (`LiveStats`) created in the server lifespan; the
  `pinterest_stats` job (daily, and at startup without a fresh cache); the cache-age check on the
  `pinterest_turns` tick.
- `core/pinterest/stats.py` rewritten over `PinDay`s; `adjust.py` reading clicks from
  `LiveStats`.
- `GET /api/pinterest/stats` with `loading`, `granularity`, `pending_days`, and the 90-day
  refusal; per-pin totals on the week routes.
- UI: the range menu (7, 30, 90, custom within 90), daily or weekly bars, pending bars and the
  hint, the loading line, the empty and error states; per-pin stats in Pin details; the removed
  texts gone.

Exit when:

- tests cover: the migration on a database with snapshots (payloads lose `stats`, nothing else
  changes); the read calling analytics once per pin in the 90 days, with today − 89 and today in
  the account's zone, at least 1.1 s apart (fake clock); a complete read replacing memory and
  writing the file; a failed and a partial read deleting the file and keeping memory under a day
  old; the file deleted at a day old, on `forget`, and at startup when stale; startup loading a
  fresh file without calling Pinterest; `loading` true during the first read; totals, daily and
  weekly series, top 5 and pending days for a fixture; the route refusing a range starting 90
  days back; auto-adjust from memory moving the balance as before and waiting when memory is
  empty;
- Vitest covers the range menu's four choices and the custom pickers' limits, daily versus weekly
  bars at 31 and 32 days, pending bars and their hint, the loading line, and the three states;
- screenshots beside `mockups/desktop-03`, `desktop-04` and `phone-02` in the PR body;
- G1, G2 and G3 pass.

### PR 4 — Per-pin publish check, Monday's read-back and the sandbox filter

Technical design: *The publish check and Monday's read-back* (all, including *Sandbox pins in
production lists*), *Data model* (the sandbox tables, `Pin.checks`, `Upload`'s removed fields),
*Timed jobs*. Interactions: *Scheduled, then Posted*.

Two facts from the 2026-12-30 probe shape this PR: `GET /v5/pins` lists a CSV pin only once it
publishes, and the production list includes the account's sandbox pins.

Scope:

- The migration's sandbox tables (`pinterest_sandbox`, `pinterest_sandbox_boards`), empty until
  PR 6 writes them; `disconnect` deletes their rows.
- `core/application/pinterest/checks.py`: `production_only` (drops pins whose id is a recorded
  `sandbox_pin_id`, pins on a sandbox board id, and sandbox boards); the publish check on
  `PUBLISH_CHECKS` from each pin's slot time, matching by link, board and title; **Check again**
  (`POST /api/pinterest/pins/{id}/check`); Monday's read-back (boards, missing ids and links, a
  late pin to `posted`, `run_adjust`). The stats job's pin list also goes through the filter.
- `week uploaded` moves accepted pins to `scheduled` (no checks scheduled); `Upload.verify_due`,
  `checks` and `verified_at` removed with a before-validator for old weeks; `Pin.checks`; the
  turns job no longer moves `scheduled → posted` when the slot passes.
- Remove the verify and readback turns: their briefs, `week verified`, `week readback`, their
  routes and CLI commands, `FAILED_TITLES["verify"]` and `["readback"]`, and the `pinterest-week`
  skill's *Turn: verify* and *Turn: readback* sections (with the `writing-for-agents` skill).
- UI: "Checking Pinterest…" past the slot, Posted with **On Pinterest ↗** from the check, the
  "Didn't post" state with **Check again**; "Link arrives with Monday's read-back" gone. Export
  OpenAPI, regenerate the client.

Exit when:

- tests cover: `week uploaded` moving accepted pins to `scheduled` and the rest to `approved`
  with a push; no check before the slot; checks due at slot + 20 s, 1, 10, 30, 60 and 120 min
  and not between; one `pins` listing serving every pin due in the same minute, stopping paging
  at pins created a day before the oldest due slot; a found pin moving `scheduled → posted` with
  its id and URL; a scheduled pin past its slot and not found staying `scheduled`; two pins of
  the same listing told apart by title; a pin on another board not matched; an API pin already
  recorded on another pin not matched; a pin missing at the sixth check getting the error and one
  push and counting in the week's needs-you; **Check again** finding it (posted, error cleared)
  and not finding it (error kept, checked time shown); the read-back moving a late pin to
  `posted`; boards recorded and a new board settled; a check skipped while `KV_PINTEREST_AUTH`
  is set not counting; the read-back on Monday at 9 am once, replacing boards and filling links;
  no T3 turn sent for any of these (the fake T3 client records none); an old week with
  `verify_due` and `checks` on its uploads loading;
- tests cover the sandbox filter with a production fake that lists a pin recorded in
  `pinterest_sandbox` (same link, board name and title as a live pin) and a pin on a board in
  `pinterest_sandbox_boards`: the publish check and the read-back match neither and record no id
  or link from them; the board replacement leaves out the sandbox board; the stats job never
  reads a sandbox pin id; `disconnect` keeps only the sandbox pin and board ids, and after a new
  `auth` the publish check, the read-back and the board replacement still leave those pins and
  boards out;
- Vitest covers "Checking Pinterest…", Posted with the link, and "Didn't post" with **Check
  again** and its busy state;
- the skill no longer mentions verify or readback turns;
- G1, G2 and G3 pass.

### PR 5 — Rankings in the brief

Technical design: *The brief: rankings, not numbers*.

Scope:

- `core/pinterest/ranking.py`.
- `shortlist.json` gains `pinterest` per listing; `mix.json` the per-type ranking; `boards.json`
  names only.
- The `pinterest-week` skill's build section says how to use the rankings.

Exit when:

- tests cover: thirds for 9 listings, ties broken by saves, `unknown` under 3 pins, per-type
  ranking; a build's run folder holding rankings and board names; a test that fills `LiveStats`
  with distinctive numbers and asserts none of them appears anywhere in the run folder or the
  brief;
- G1 and G3 pass.

### PR 6 — Sandbox: making a pin, AI labels and shadow posting

Technical design: *Sandbox posting* (*Shadow posting*, *Making a pin*, *AI disclosures*),
*Data model* (`shows_model`, `api.sandbox_shadow`). Interactions: *Sandbox
tests: where they show*.

Scope:

- `Pin.shows_model`; `pin add --shows-model`; the `api` section of `pinterest.yaml` (the sandbox
  tables came in PR 4).
- `core/pinterest/pin_payload.py`; `core/application/pinterest/sandbox.py` with `make_pin` and
  shadow posting on the `pinterest_turns` tick.
- UI: the sandbox test line and the AI label row in Pin details.
- The `pinterest-week` skill: when to pass `--shows-model`.

Exit when:

- tests cover: the body for each pattern (title, description, link, alt text cut at 500,
  `image_base64` of the pin's JPEG, `AI_MODIFIED` always, `SYNTHETIC_PERFORMER` for a model shot
  and a `shows_model` video, not for a plain mockup); a new board created in the sandbox once and
  reused; shadow posting at the slot time and not before, once per pin, only inside
  `[start, start + 14 days)`, none with `start: null`; a video recorded as skipped; a sandbox
  refusal recorded as failed and not retried; a 429, 5xx or timeout retried within the hour
  after the slot, and failed only when still failing at its end; the pin's status, the week's
  counts and the stats route unchanged by any sandbox row; the sandbox client used, never
  production; end to end with one fake account serving both lists, a shadow pin made at a slot
  then listed by production `pins` is skipped by the publish check (the live pin found instead),
  the read-back and the stats job, and its sandbox board never enters `pinterest_boards`;
- Vitest covers the sandbox line's made, failed and skipped texts and its absence outside the
  window;
- G1, G2 and G3 pass.

### PR 7 — Post now

Technical design: *Post now*. Interactions: *Post now*. Mockups: `desktop-01-post-now`,
`desktop-02-post-now-confirm`, `phone-01-pin-page-post-now`.

Scope:

- `POST /api/pinterest/pins/{id}/post-now` (Trial branch live; the Standard branch behind a
  constant that is false, with `posted_early` on `Pin`); export OpenAPI, regenerate the client.
- UI: `PostNow` in the desktop panel and under the phone pin page's status chip, with the Trial
  hint, Posting…, the sandbox line, the refusal, the video and not-connected states; the confirm
  dialog built and shown only when the Standard flag is on.

Exit when:

- tests cover: an approved pin made in the sandbox and left `approved`; a `post_now` row written;
  refusal for a pending, skipped, uploading, scheduled and posted pin; refusal for a video;
  refusal with the needs-you text without a sandbox token; with the Standard flag forced on in a
  test, the pin made on the production fake, moved to `posted` with `posted_early`, and left out
  of the next CSV;
- Vitest covers the button only on approved pins, Posting…, the made line, the error, the
  disabled video and not-connected states, and the confirm dialog with the flag on;
- a browser test on the simulator presses Post now on desktop and at 390 × 844;
- screenshots beside `mockups/desktop-01`, `desktop-02` and `phone-01` in the PR body;
- G1, G2 and G3 pass.

### PR 8 — Going live on Trial: guide, check and the first sign-in

Scope:

- `docs/guides/pinterest-pins.md`: connecting with `etsy-listings pinterest auth` (both halves),
  the app key in `.env`, the needs-you push, `disconnect`, what restoring a backup means, and
  setting `api.sandbox_shadow.start` to the deploy day.
- Root `AGENTS.md`: `pinterest auth` and `disconnect` in the CLI list.
- `docs/features/pinterest-api-20261230/check.md`: the steps the seller runs with the
  orchestrator after deploy, and a place to record the result:
  1. `etsy-listings pinterest auth` connects production and the sandbox;
  2. Pin stats show "Loading Pinterest stats…", then numbers; after a restart within the day they
     appear at once;
  3. after the week's CSV upload, the accepted pins show Scheduled; within minutes of each pin's
     time the app marks it Posted with its link, with no verify turn in the thread, and the
     sandbox copies never pass for live pins;
  4. at a pin's time, its sandbox copy is made; Pin details show it;
  5. **Post now** on an approved pin makes a sandbox copy and leaves the pin approved;
  6. Monday's read-back runs without a turn;
  7. the stats snapshot rows are gone from `state.db`.

Exit when: G1 and G3 pass, G4 passes on this PR's head before the stack merges (P3), the guide
and check are merged, and the seller has run the check and its result is recorded. A failed step
goes back to the PR that owns it.

## Shared gates

| Id | Gate |
|---|---|
| G1 | `uv run poe check` passes (with `PYTEST_XDIST_AUTO_NUM_WORKERS=4` and `env -u ETSY_LISTINGS_ROOT`); only one full suite on the machine at a time. |
| G2 | `uv run pytest -m browser` passes, after `npm run build` in `src/ui` (`poe check` doesn't build `src/ui/dist`). |
| G3 | CI is green on the PR's final head. |
| G4 | The GitHub e2e workflow passes on the PR's final head (`gh workflow run e2e --ref <branch>`), one run at a time. Only PR 8, the top of the stack (P3). |

## Follow-ups

- **Going live after Standard** (D8), one PR once Pinterest approves: posting through the
  production API at each approved pin's slot time (video through `POST /v5/media`); **Post now**
  publishing with the confirm step, marking the pin posted and skipping its slot; removing the CSV
  writer (`core/pinterest/bulk_csv.py`), the post turn, the publish check, the Pages push and the
  agent's Chrome upload; dropping the sandbox token, shadow posting and the sandbox tables.
- The seller applies for Standard after 3 clean days of shadow posting, using
  [standard-access.md](standard-access.md).
- One token store for Etsy and Pinterest, if the two stay alike.
- Delete the `prototype/pinterest-api-mockups` branch once PR 7 merges.
