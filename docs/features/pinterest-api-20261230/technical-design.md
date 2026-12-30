# Pinterest API technical design

Status: written 2026-12-30 against `main` at `b2585094b`. The [spec](spec.md) owns what the
feature does, the [interactions document](interactions.md) owns the screens, and the
[plan](plan.md) owns the delivery order. This document owns how it is built.
[ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)
records the main choices. It builds on the
[weekly pins technical design](../pinterest-pins-20261220/technical-design.md), whose words
(pin week, slot, pin, turn) it uses.

## What changes, in one table

| Today (ADR-0079) | After this feature, during Trial | After Standard (later PR) |
|---|---|---|
| The agent uploads the CSV in Chrome | Unchanged | The app creates each pin at its slot time |
| Verify turns: the agent checks scheduled pins in Chrome | App job over `GET /v5/pins` and `GET /v5/boards`, same backoff | Not needed: the create call answers |
| Monday readback turn: links, boards, stats from Chrome | App job: links and boards from the API; stats from the daily read | Same |
| Stats snapshots on each pin, weekly | Daily metrics for 90 days, in memory and a one-day cache file | Same |
| No sandbox | Shadow posting for 14 days, **Post now** to the sandbox | **Post now** to production |
| No Pinterest credential | Two tokens in `.auth/`, not backed up | One token (sandbox dropped) |

## What the probes showed (2026-12-30)

With the production token from a Trial sign-in:

- `GET /v5/user_account`, `/v5/boards`, `/v5/pins` and `/v5/pins/{pin_id}/analytics` work.
- `GET /v5/pins/analytics` (several pins in one call) answers 401 with code 3, "restricted
  feature". Stats are read one pin at a time.
- Rate headers: `org_read` 1,000 a minute, `org_analytics` 60 a minute, `org_write` 100 a
  minute, plus Trial's 1,000 calls a day in all.
- Pin analytics is production only (`x-sandbox` disabled in the OpenAPI spec). `pins/create`
  and `boards/create` are sandbox-enabled.
- A sandbox pin's page, opened signed out, is empty: sandbox entities are visible only to their
  creator.

Not yet checked, and checked first in PR 4 (see the plan): whether `GET /v5/pins` lists pins a
bulk CSV has **scheduled** but not yet published. If it doesn't, the upload check can only find a
pin once it publishes.

## Endpoints and tokens

| | Production | Sandbox |
|---|---|---|
| API base | `https://api.pinterest.com/v5` | `https://api-sandbox.pinterest.com/v5` |
| Token URL | `POST https://api.pinterest.com/v5/oauth/token` | `POST https://api-sandbox.pinterest.com/v5/oauth/token` |
| Authorize | `https://www.pinterest.com/oauth/` | the same |
| Token file | `.auth/pinterest-tokens.json` | `.auth/pinterest-sandbox-tokens.json` |
| Used for | boards, pins, analytics (reads) | boards and pins (creates) |

The tokens are not interchangeable. Each is an access token for 30 days (`expires_in` 2592000)
and a continuous refresh token for 60 days (`refresh_token_expires_in` 5184000). Every refresh
returns a new refresh token.

**Authorize URL:** `https://www.pinterest.com/oauth/?client_id=1662703&redirect_uri=http://localhost:8518/pinterest/callback&response_type=code&scope=boards:read,boards:write,pins:read,pins:write,user_accounts:read&state=<random>`.

**Token calls:** HTTP Basic with `client_id:client_secret`, form body
`grant_type=authorization_code&code=…&redirect_uri=…` or
`grant_type=refresh_token&refresh_token=…`. The probe's first exchange already returned the
60-day continuous refresh token.

## Modules

| Path | Holds |
|---|---|
| `core/clients/oauth_callback.py` | The one-request loopback server, moved from `core/clients/etsy/callback.py` (its `wait_for_redirect` already takes the redirect URI); Etsy imports it from here |
| `core/clients/pinterest/oauth.py` | Pure functions: `AUTHORIZE_URL`, `REDIRECT_URI`, `SCOPES`, `Environment` (`production`, `sandbox`) with each base URL, `authorize_url`, the code and refresh forms, `TokenResponse` |
| `core/clients/pinterest/tokens.py` | `PinterestTokens` and `PinterestTokenStore`: the token file, persist before use, the refresh lock (ADR-0027) |
| `core/clients/oauth_grant.py` | What both vendors' OAuth modules share: `OAuthError`, the `state` round trip |
| `core/clients/pinterest/transport.py` | `PinterestTransport`: httpx per environment, the bearer token, 429 backoff; `PinterestOAuthClient`: the token endpoint |
| `core/clients/pinterest/budget.py` | `DailyCalls`: the daily call count and the analytics limit |
| `core/clients/pinterest/models.py` | `ApiPin`, `ApiBoard`, `PinDay` (one day's metrics and its `data_status`), `NewPin`, `NewBoard`, `PinterestError` |
| `core/clients/pinterest/client.py` | `PinterestClient`: `user_account()`, `boards()`, `pins()` (all pages), `pin_analytics(pin_id, start, end)`, `create_board(NewBoard)`, `create_pin(NewPin)` |
| `core/clients/pinterest/fakes.py` | `FakePinterest`: in-memory boards, pins and daily metrics, scripted failures and 429s; used by tests and the simulator |
| `core/config/secrets.py` | `PINTEREST_APP_ID_VAR`, `PINTEREST_APP_SECRET_VAR` in `.env` |
| `core/workspace/layout.py` | `PINTEREST_TOKENS_FILE`, `PINTEREST_SANDBOX_TOKENS_FILE` (in `AUTH_DIR`), `PINTEREST_STATS_FILE` (in `CACHE_DIR`) |
| `core/application/backup_run.py` | Three new `EXCLUDES` (*Backups*) |
| `core/pinterest/stats.py` | Rewritten: totals, the daily or weekly series, top pins and pending days from `PinDay`s |
| `core/pinterest/ranking.py` | Strong, average or weak per listing and per pattern type, for the brief |
| `core/pinterest/pin_payload.py` | A `Pin` to Create Pin's body: title, description, link, alt text, media, AI disclosures |
| `core/application/pinterest/connection.py` | `PinterestConnection`: which tokens exist, the needs-you record and its push, `client(env)` |
| `core/application/pinterest/live_stats.py` | `LiveStats`: the in-memory stats, the cache file, the daily read |
| `core/application/pinterest/checks.py` | The upload check and Monday's read-back as app jobs (replaces the verify and readback turns) |
| `core/application/pinterest/sandbox.py` | Shadow posting and Post now, and their records |
| `cli/pinterest.py` | New `auth` and `disconnect` commands, which run locally like `etsy-listings auth` |
| `server/api/pinterest*.py` | `POST /api/pinterest/pins/{id}/post-now`, `GET /api/pinterest/connection`, the stats route changed |
| `src/ui/src/pages/pinterest/` | Post now, the connection banner and section, the stats changes |

`core/clients/pinterest` depends on nothing in `core/application`. The application modules are
the only callers of `PinterestClient`. Add the package to the Import Linter layers as
`core/clients/etsy` is.

## Credentials

**App key.** `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` in the workspace's `.env`, resolved
like the Etsy app key pair (`core/config/secrets.py`). `etsy-listings pinterest auth` asks for
them the first time, through `cli/prompts.py`, and stores them before opening the browser.

**Tokens.** `PinterestTokens` holds `access_token`, `refresh_token`, `expires_at`,
`refresh_expires_at` (from `refresh_token_expires_in`, which Pinterest does return, unlike Etsy),
`scope` and `environment`. `PinterestTokenStore` follows `core/clients/etsy/tokens.py`:

- atomic write through a `.tmp` and `replace`, best-effort `chmod 600`;
- refresh 5 minutes before expiry, under the keyed lock on the file's path;
- **persist before use**: the new pair is written before the new access token is used
  (ADR-0027);
- after `invalid_grant`, re-read the file once in case another process refreshed it, then give
  up with `PinterestAuthError`.

The Etsy store isn't generalised now; sharing one store is a follow-up.

**Refresh failure.** `PinterestAuthError` from either environment makes `PinterestConnection`
write `KV_PINTEREST_AUTH` in `kv_state`: `{environment, reason, at, pushed_at}`. The first time it
is written it pushes "Pinterest needs you" / "Run etsy-listings pinterest auth on the PC." to
`/pinterest` through `PinterestPushes`. The record clears on the next successful call in that
environment. While it is set, jobs that need that token skip their run (they don't fail pins).

## `etsy-listings pinterest auth`

Runs in the CLI process, not through the server, because it opens a browser and listens on the
loopback port (`cli/auth.py`'s shape):

1. Resolve or ask for the app key.
2. **Production:** a new `state`, open the authorize URL, `wait_for_redirect` on
   `http://localhost:8518/pinterest/callback`, check the state, exchange the code at the
   production token URL, write `.auth/pinterest-tokens.json`, call `GET /v5/user_account` and
   print "Connected to Pinterest as <username> (business account)".
3. **Sandbox:** the same authorize URL and redirect again (Pinterest shows the consent page a
   second time), and the code is exchanged at the **sandbox** token URL. Write
   `.auth/pinterest-sandbox-tokens.json`. Check it with `GET /v5/boards` on the sandbox base.
4. Tell the running server, if any, with `POST /api/pinterest/connection/refresh`, which clears
   `KV_PINTEREST_AUTH` and starts a stats read. If no server answers, the next job run picks the
   tokens up from disk.

`--production-only` and `--sandbox-only` redo one half. After Standard the sandbox half goes.

## `etsy-listings pinterest disconnect`

Deletes both token files and `.cache/pinterest-stats.json`, clears `KV_PINTEREST_AUTH`, and calls
`POST /api/pinterest/connection/forget` on the running server, which empties `LiveStats`. If the
server isn't running there is nothing in memory. `LiveStats` also drops its numbers on any tick
where the production token file is gone, so a server that missed the call still forgets within a
minute.

It also clears `pinterest_id` and `url` on every pin record (one `UPDATE` over `pinterest_pins`
with `json_remove`). Pin records keep their board names, which the seller chose in the app.
Statuses stay as they are: a `posted` pin stays posted, without its link, and a later read-back
after `auth` fills the id and link again.

Of the sandbox records it keeps only what tells the test pins apart: `pinterest_sandbox_boards`
(name and board id), and in each `pinterest_sandbox` row only `sandbox_pin_id`. The rest of the
payload goes, and Pin details show nothing for such a row. The ids stay because the copies do:
disconnecting deletes nothing at Pinterest, and after a new `auth` the production pin and board
lists show the copies again. Without the ids the publish check and the read-back would take a
copy for the real pin, and a sandbox board of the same name would be created twice.

## Transport, limits and errors

`PinterestTransport` wraps one `httpx.Client` per environment, with the bearer token from its
store for each request.

- **429:** wait `Retry-After` when given, else 2, 4, 8, 16 seconds between tries; at most 5 tries, then
  `PinterestRateLimitedError`. A `Retry-After` over 2 minutes (the day's limit) gives up at once. The job that called gives up for this run and tries on its next.
- **Analytics pacing:** the stats read spaces its calls at least 1.1 seconds apart (under 60 a
  minute), so 90 pins take about 1 min 40 s.
- **Daily budget:** a call count per UTC day in `kv_state` (`KV_PINTEREST_CALLS`, `{day,
  count}`). At 900 the stats read stops (partial, so the cache file is deleted, *Stats*); upload
  checks and posting keep the last 100.
- **401 with code 3** ("restricted feature"): `PinterestError` with "Pinterest's Trial access
  doesn't allow this", logged; never retried.
- **401 otherwise:** refresh once, then `PinterestAuthError`.
- **5xx and timeouts:** `PinterestError`; the job tries on its next run.

Budget for the worst day: stats ~90, upload checks ~12 (6 checks × `pins` + `boards`), the
read-back 2–3, sandbox ~2 a day (~15 a week). About 120 of 1,000.

## Data model

**State migration** (the next entry in `STATE_MIGRATIONS`):

```sql
UPDATE pinterest_pins SET payload_json = json_remove(payload_json, '$.stats');
CREATE TABLE IF NOT EXISTS pinterest_sandbox (
    id TEXT PRIMARY KEY,            -- <pin id>-<n>
    pin_id TEXT NOT NULL,
    kind TEXT NOT NULL,             -- shadow | post_now
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pinterest_sandbox_pin ON pinterest_sandbox(pin_id);
CREATE TABLE IF NOT EXISTS pinterest_sandbox_boards (
    name TEXT PRIMARY KEY,
    board_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

The first statement deletes the stats snapshots the Chrome read-back has saved since 2026-12-21.
`Pin.stats` and `PinStats` leave `core/pinterest/model.py` in the same PR (the model is
`extra="forbid"`, so the migration has to land with it).

**`pinterest_sandbox` payload:** `status` (`made`, `failed`, `skipped`), `sandbox_pin_id`,
`board`, `error`, and the body sent (without media). Live pins and their statuses never read this
table.

**`Pin` gains** `shows_model: bool = False` (*AI disclosures*) and `posted_early: bool = False`
(after Standard, for Post now).

**`pinterest.yaml` gains:**

```yaml
api:
  sandbox_shadow:
    start: 2027-01-04     # the deploy day; null turns shadow posting off
    days: 14              # the window is [start, start + days)
```

**New `kv_state` keys:** `KV_PINTEREST_AUTH`, `KV_PINTEREST_CALLS`.

## Stats

### The read

The `pinterest_stats` timed job runs daily, and once at startup when there is no fresh cache:

1. Pins to read: every pin with a `pinterest_id` whose slot is in the last 90 days, status
   `posted` (and `scheduled` pins whose slot has passed).
2. For each, `GET /v5/pins/{pin_id}/analytics?start_date=<today-89>&end_date=<today>&metric_types=IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK`
   on production, paced as above. Dates are in the account's time zone
   (`posting.account_time_zone`).
3. Each answer carries `all.daily_metrics`: one entry per day with `date`, `data_status`
   (`READY`, or `PROCESSING` for about the last 3 days) and the four metrics. Every number the
   app shows comes from this one read; nothing is added up across reads.
4. **Complete:** every pin answered. `LiveStats` swaps its in-memory set for the new one, then
   writes `.cache/pinterest-stats.json` (atomic, through `.tmp`).
5. **Failed or partial** (an auth error, the budget, a 5xx, the server stopping): delete the
   cache file. Memory keeps the last complete set while it is less than a day old, then drops it.
   The job tries again in 30 minutes.

### In memory

`LiveStats` holds `{read_at, start, end, pins: {pin_id: [PinDay…]}}` and a `loading` flag. It is
created in the server lifespan, like the render queue, and is the only reader and writer of the
cache file.

### The cache file

`.cache/pinterest-stats.json`: `{read_at, start, end, pins}`. One file, replaced by each
complete read. Deleted when:

- it is more than a day old (`LiveStats` checks on every tick of `pinterest_turns`, and at
  startup);
- `disconnect` runs;
- a read fails or is cut short.

At startup `LiveStats` loads the file when `now - read_at < 1 day`, otherwise deletes it and
starts a read; `loading` is true until it ends.

### What reads the numbers

| Reader | Uses |
|---|---|
| `GET /api/pinterest/stats?from=&to=` | Refuses a `from` before today − 89 days. Answers `{loading, read_at, tiles, series, granularity, pending_days, top}`. `granularity` is `day` up to 31 days, else `week`. `loading: true` and no numbers while the first read runs |
| Pin details | `GET /api/pinterest/weeks*` adds each posted pin's 90-day totals, or `loading` |
| `adjust.py` | Outbound clicks per pin over the last 8 weeks, summed from the days. Runs after Monday's read-back as today, from memory; when memory is empty it waits for the next complete read |
| `ranking.py` | Outbound clicks and saves per pin, for the brief |

`core/pinterest/stats.py` loses the snapshot gains and works from days: totals over the range,
a series per day or per Monday-week (by pattern type, as now), the top 5 pins by outbound clicks,
and the days in range whose `data_status` isn't `READY` (counted in the totals, flagged as
pending).

## The upload check and Monday's read-back

Both move from agent turns to `core/application/pinterest/checks.py`, run from the
`pinterest_turns` minute job. The agent's `verify` and `readback` turns, `week verified`,
`week readback`, their routes and the skill sections go.

### The upload check

After `week uploaded`, each `Upload` keeps `verify_due` and `checks` as today, with the same
`VERIFY_BACKOFF` (20 s, 1, 10, 30, 60 and 120 minutes). When a check is due:

1. `GET /v5/boards` (one page of up to 250; more pages if any) and `GET /v5/pins` (every page,
   `page_size=100`, following `bookmark`).
2. Match each uploaded pin to an API pin with the same `link` (the Share & Save URL carries the
   Etsy listing id), the same board, and the same title (`same_words`). Ties go to the pin
   created closest to the upload.
3. Found: `uploading → scheduled`, record `pinterest_id` and `url`
   (`https://www.pinterest.com/pin/<id>/`). Not found: stays `uploading` for the next check; at
   the last check it goes back to `approved` with "The check after the upload didn't find it"
   and a push, as today.
4. Boards seen are recorded (`_record_boards`, `settle_new_boards`).

A check skipped because of `KV_PINTEREST_AUTH` keeps its `verify_due`, so the backoff resumes
after the seller signs in; it doesn't use up checks.

### Monday's read-back

Monday 9 am local, once (the `Readback` record on the week stays, without a thread):

1. `GET /v5/boards` replaces `pinterest_boards`.
2. `GET /v5/pins` fills any missing `pinterest_id` and `url` on the last 4 weeks' scheduled and
   posted pins, matched as above.
3. `run_adjust` with the numbers in memory.

## Sandbox posting

### Shadow posting

In each `pinterest_turns` tick, while `today` is inside `[start, start + days)`:

- For each pin whose slot time has come (`slot_at <= now < slot_at + 1 hour`), whose status is
  `uploading`, `scheduled` or `posted` (it was approved and went to an upload), and which has no
  `shadow` row: make it in the sandbox (*Making a pin*) and write a `shadow` row.
- Video pins get a `skipped` row with "Videos can't go in the sandbox".
- A 429, a 5xx or no answer is tried again on each tick of the pin's hour, with nothing written
  but `KV_PINTEREST_SHADOW`, `{failing: {pin id: why}}`. When the hour is over a pin in it gets a
  `failed` row with the last message.
- Any other failure writes a `failed` row with Pinterest's message at once and is not retried:
  a refusal would be refused again, and after an answer the app couldn't read the pin may exist.
- A `failed` row counts against the "3 clean days".

### Post now

`POST /api/pinterest/pins/{id}/post-now`:

- Refuses unless the pin is `approved`; refuses a video during Trial; refuses with the needs-you
  text when the sandbox token is missing or `KV_PINTEREST_AUTH` is set for it.
- **Trial:** makes the pin in the sandbox now and writes a `post_now` row. The pin itself is not
  changed. Answers the row.
- **After Standard** (a later PR): makes the pin on production, moves it `approved → posted`
  with `posted_early`, records `pinterest_id` and `url`, and its slot is skipped by the CSV writer
  and the slot-time creator. The route is written so this branch is a flag check and a different
  environment, not a new route.

### Making a pin

The same function serves shadow, Post now and, after Standard, real posting
(`sandbox.make_pin(client, pin)`):

1. **Board.** Production after Standard: `pinterest_boards` holds the board's id once read.
   Sandbox: look up `pinterest_sandbox_boards` by name; if missing, `POST /v5/boards`
   `{name, description: "", privacy: "PUBLIC"}` and record its id. This is how a pin with
   `new_board` gets its board first.
2. **Body** from `pin_payload.py`:

| Field | Value |
|---|---|
| `board_id` | From step 1 |
| `title` | The pin's title (≤ 100) |
| `description` | The pin's description (≤ 800; ours are ≤ 500) |
| `link` | The Share & Save link |
| `alt_text` | "<pattern words> of the <listing's Etsy title>", e.g. "Plain mockup of the Vintage Cat Mom T-Shirt", cut to 500 |
| `media_source` | `{source_type: "image_base64", content_type: "image/jpeg", data: <the pin's JPEG>}` from `.state/pinterest/<week>/media/`. `image_url` with the Pages URL is the alternative once Pages holds the file; base64 doesn't depend on the agent's push |
| `ai_disclosures` | `{values: ["AI_MODIFIED"]}`, plus `"SYNTHETIC_PERFORMER"` when the pin shows a model |

3. `POST /v5/pins`. The answer's `id` is the sandbox (or production) pin id.

### AI disclosures

Allowed values (Pinterest OpenAPI spec): `AI_MODIFIED`, `SYNTHETIC_PERFORMER`.

- Every pin: `AI_MODIFIED` (the designs are AI-made).
- `SYNTHETIC_PERFORMER` when `shows_model` is true. `pattern == "model"` sets it. For a
  `video`, the agent sets it with `pin add --shows-model` when a slide shows a person; the
  `pinterest-week` skill says when. Pin details show the labels as a fact row ("AI label:
  AI-modified, synthetic performer").

## The brief: rankings, not numbers

`ranking.py` scores, over the last 8 weeks of posted pins and from memory:

- each listing: outbound clicks per pin, saves per pin as the tie-break;
- each pattern type (app-made, AI scene, video): the same.

Each is `strong` (top third), `average` or `weak` (bottom third); fewer than 3 pins with data is
`unknown`. `shortlist.json` gets `pinterest: strong|average|weak|unknown` per listing, and
`mix.json` gets the per-type ranking. `boards.json` keeps names only (drop `pin_count` and `url`
from what the run folder gets). No impressions, saves or clicks reach the run folder, the brief
or any turn. A test asserts the run folder holds no number taken from `LiveStats`.

## Timed jobs

| Job | Every | Change |
|---|---|---|
| `pinterest_turns` | 1 min | No longer sends verify or readback turns; runs the upload checks, Monday's read-back, shadow posting and the cache-age check |
| `pinterest_stats` | daily, and at startup without a fresh cache | New: the stats read |
| `pinterest_build`, `pinterest_signals` | as before | Unchanged |

## Backups

Add to `EXCLUDES` in `core/application/backup_run.py`, each pinned to its writer in
`tests/core/behaviour/test_backup_excludes.py`:

```
.auth/pinterest-tokens.json
.auth/pinterest-sandbox-tokens.json
.cache/pinterest-stats.json
```

(`*.tmp` already covers the atomic-write temporaries.) The Etsy token stays backed up; the
Pinterest tokens don't, which matches the published privacy page. After a restore, the needs-you
state tells the seller to run `etsy-listings pinterest auth`.

## Simulator and tests

- The simulator uses `FakePinterest` for both environments, seeded with the sim week's posted
  pins, 90 days of metrics with the last 3 days `PROCESSING`, and one board. `KV_PINTEREST_AUTH`
  can be set from the simulator to show the needs-you banner.
- Contract tests replay recorded answers (cassettes, ADR-0010) for `user_account`, `boards`,
  `pins` with a bookmark, `pins/{id}/analytics`, `boards` create and `pins` create in the
  sandbox, a 429 with `Retry-After`, a 401 code 3 and a refresh. Recorded with the real account
  once, with tokens and ids scrubbed.
- Nothing in CI reaches Pinterest.

## Security and privacy

- Tokens and the app secret never leave the workspace: not in git, briefs, turns, logs or
  backups (the secret lives in `.env`, which is backed up like the Etsy app key).
- Agents never see a token or a Pinterest number.
- Stats live at most a day on disk and are deleted on disconnect.
- Sandbox pins are visible only to the account.

## After Standard (a follow-up PR, not in this plan)

- Real posting: `make_pin` on production at each approved pin's slot time; video through
  `POST /v5/media` first.
- **Post now** with the confirm step publishes and skips the slot.
- Remove `core/pinterest/bulk_csv.py`, the post turn, the upload check, the Pages push and the
  `pinterest-week` skill's post section.
- Drop the sandbox token, shadow posting and `pinterest_sandbox*` tables.
