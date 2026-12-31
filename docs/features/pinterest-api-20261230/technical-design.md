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
| Verify turns: the agent checks scheduled pins in Chrome | The agent's upload turn reports which pins Pinterest accepted; an app job then confirms each pin in `GET /v5/pins` once its slot time comes | Not needed: the create call answers |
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

- `GET /v5/pins` does **not** list a pin a bulk CSV has scheduled until that pin publishes. A
  pin can only be confirmed through the API at or after its slot time (*The publish check*).
- The production `GET /v5/pins` list **does** include the account's sandbox pins. Every reader of
  that list skips them (*Sandbox pins in production lists*).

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
| `core/clients/pinterest/budget.py` | `DailyCalls`: the daily call count, each kind's limit, and when the next call may leave |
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
| `core/application/pinterest/checks.py` | The publish check and Monday's read-back as app jobs (replace the verify and readback turns) |
| `core/application/pinterest/inventory.py` | `read_sandbox`, and changing pins to match what `identity.py` says |
| `core/application/pinterest/lookup.py` | `Lookup`: what Pinterest has, listed at most once for each environment in a run, and the `Snapshot` a listing gives |
| `core/pinterest/matching.py` | `Listing.match()`: which listed pin each pin became, or why nobody can tell |
| `core/pinterest/identity.py` | `AccountIdentity`: whose a board or pin is, which board name holds a pin, and the tables behind both |
| `core/pinterest/forgetting.py` | `forget_pinterest`: everything a disconnect drops, in one transaction |
| `core/application/pinterest/creating.py` | `create()` and `settle()`: making a pin and finding an unanswered one, for either `CreateRoute` |
| `core/application/pinterest/locks.py` | `MAKING_LOCK`, `WEEK_LOCK`, the order of the locks, and why a pin is locked |
| `core/application/pinterest/sandbox.py` | `SandboxCreate`: copies in the sandbox and their records |
| `core/application/pinterest/shadow.py` | Shadow posting: what is owed, and catching up |
| `core/application/pinterest/trial.py` | What the shadow trial has shown: its copies and clean days |
| `core/application/pinterest/post_now.py` | Post now, in the sandbox and for real (`ProductionCreate`) |
| `core/pinterest/ledger.py` | `PostingLedger`: every posting attempt, from before it is sent until its outcome is saved ([ADR-0083](../../adr/0083-keep-every-pinterest-posting-attempt-in-one-ledger.md)) |
| `core/pinterest/lifecycle.py` | Every change to a pin's status and to what links it to the real pin, and the one state the page shows |
| `core/pinterest/csv_upload.py` | `CsvUploads`: what became of each CSV upload, with its pins' attempts and the week's post turn |
| `core/pinterest/shadow_copies.py` | `ShadowCopies`: the copies shadow posting owes and has made |
| `cli/pinterest.py` | New `auth` and `disconnect` commands, which run locally like `naturally-inked-workbench auth` |
| `server/api/pinterest*.py` | `POST /api/pinterest/pins/{id}/post-now`, `POST /api/pinterest/pins/{id}/posted`, `POST /api/pinterest/pins/{id}/check`, `GET /api/pinterest/shadow-history`, `GET /api/pinterest/connection`, the stats route changed |
| `src/ui/src/pages/pinterest/` | Post now, the connection banner and section, the stats changes |

`core/clients/pinterest` depends on nothing in `core/application`. The application modules are
the only callers of `PinterestClient`. Add the package to the Import Linter layers as
`core/clients/etsy` is.

## Credentials

**App key.** `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` in the workspace's `.env`, resolved
like the Etsy app key pair (`core/config/secrets.py`). `naturally-inked-workbench pinterest auth` asks for
them the first time, through `cli/prompts.py`, and stores them before opening the browser. The
secret isn't shown as it is typed: `questionary` masks it, and under a cygwin terminal the app
turns that terminal's echo off. A terminal that can't hide it isn't asked, and the message says to
use another or to edit `.env`.

**Tokens.** `PinterestTokens` holds `access_token`, `refresh_token`, `expires_at`,
`refresh_expires_at` (from `refresh_token_expires_in`, which Pinterest does return, unlike Etsy),
`scope` and `environment`. `PinterestTokenStore` follows `core/clients/etsy/tokens.py`:

- atomic write through a `.tmp` and `replace`, best-effort `chmod 600`;
- refresh 5 minutes before either token runs out, under a lock file beside the token file
  (`core/workspace/process_lock.py`) that the server and the CLI both honour. Whoever writes or
  deletes the token file holds it, a sign-in and a disconnect too, so an older refresh can't put
  back what they replaced;
- **persist before use**: the new pair is written before the new access token is used
  (ADR-0027);
- after `invalid_grant`, re-read the file once in case another process refreshed it, then give
  up with `PinterestAuthError`.

The Etsy store isn't generalised now; sharing one store is a follow-up.

**What is kept beside the tokens.** `KV_PINTEREST_AUTH` in `kv_state` has, for each environment on
its own (`core/pinterest/auth_state.py`):

| Field | Meaning |
|---|---|
| `generation` | Raised by every sign-in and every disconnect |
| `issue` | `{reason, at}` once Pinterest refused the sign-in |
| `pushed_at` | When the seller was told that this environment needs them |
| `paused_until` | No call before this (*Transport, limits and errors*) |

**One sign-in's answers.** A client from `PinterestConnection.client` belongs to the generation it
was made in. Once that has changed it makes no call, and an answer to one under way is dropped with
`PinterestSignedOutError`. Checking and then saving would leave a gap for the CLI to disconnect in,
so whatever saves something read from Pinterest does it inside `client.committing()`, which holds a
second lock file and checks the generation there; `disconnect` raises the generation and clears the
records under the same lock. The one thing kept from a call that outlived its sign-in is the id of
a pin or board it made in the sandbox, which must stay out of the account's own lists.

**Refused.** `PinterestAuthError` sets that environment's `issue`, and jobs that need it skip their
run (they don't fail pins). It clears on the next call that works, or when that environment is
signed in to again; the other's is left alone.

**Telling the seller.** A refusal, or a sign-in that was never made, pushes "Pinterest needs you"
to `/pinterest` once: "Run naturally-inked-workbench pinterest auth on the PC.", or with `--sandbox-only` when
only the sandbox needs it. A missing sign-in pushes only where Pinterest was set up: the app key is
stored, or there has been a sign-in. A shop that doesn't use Pinterest hears nothing. The sandbox
adds no push of its own while production's is unanswered, since one command signs in to both.
Nothing is pushed after `disconnect`, which the seller chose.

**Unused sign-ins.** `pinterest_sign_in` runs daily and renews any token with 2 days or less left.
The sandbox is idle once its 14 days are over, and would otherwise pass its 60 days unnoticed.

## `naturally-inked-workbench pinterest auth`

Runs in the CLI process, not through the server, because it opens a browser and listens on the
loopback port (`cli/auth.py`'s shape):

1. Resolve or ask for the app key.
2. **Production:** a new `state`, open the authorize URL, `wait_for_redirect` on
   `http://localhost:8518/pinterest/callback`, check the state, exchange the code at the
   production token URL, write `.auth/pinterest-tokens.json`, call `GET /v5/user_account` and
   print "Connected to Pinterest as <username> (business account)".
3. **Sandbox:** the same authorize URL and redirect again (Pinterest shows the consent page a
   second time), and the code is exchanged at the **sandbox** token URL. Write
   `.auth/pinterest-sandbox-tokens.json`. Check it by listing every sandbox board and pin, whose
   ids are saved (*Sandbox pins in production lists*).
4. After each exchange, raise that environment's `generation` and clear its `issue`.
5. Tell the running server, if any, with `POST /api/pinterest/connection/refresh`, which starts a
   stats read. If no server answers, the next job run picks the tokens up from disk.

It keeps to the pause the server recorded (*Transport, limits and errors*): while one stands it
opens no consent page and exchanges no code, and says until when. An exchange that Pinterest limits,
or can't answer (a timeout, a 5xx, an answer the app can't read), pauses the server too, by the same
rule as any other call. A refused consent, code or app key doesn't: only the seller can fix those.

A failure is one line and exit code 1. What a redirect says went wrong is never repeated: anything
that can open the callback address writes it, so only OAuth's own error names are recognised and
the rest is the app's wording. A sign-in that was stored stays when a later step fails, and the
server is told of it.

`--production-only` and `--sandbox-only` redo one half. After Standard the sandbox half goes.

## `naturally-inked-workbench pinterest disconnect`

Waits for a refresh under way, then deletes both token files and `.cache/pinterest-stats.json`,
raises both generations in `KV_PINTEREST_AUTH`, and calls
`POST /api/pinterest/connection/forget` on the running server, which empties `LiveStats`. If the
server isn't running there is nothing in memory. `LiveStats` also drops its numbers on any tick
where the production token file is gone, so a server that missed the call still forgets within a
minute.

It also clears `pinterest_id` and `url` on every pin record (one `UPDATE` over `pinterest_pins`
with `json_remove`). Pin records keep their board names, which the seller chose in the app.
Statuses stay as they are: a `posted` pin stays posted, without its link, until the first stats read
after `auth` has looked for it (*Links after a sign-in*).

The boards go the same way. One rule (`AccountIdentity.lasting`) says which stay: those whose
id was verified, and those vouched for by name (*Sandbox pins in production lists*). They lose
their id and are vouched for from then on, and `pinterest_own_boards` is emptied. Any other is
deleted, with or without an id, as nothing would find it out later, and pins approved for it go
back to review, proposing it as a new one. After the next `auth` the account's boards are read in
full before an upload uses one.

Of the sandbox records it keeps only what tells the test pins apart: `pinterest_sandbox_boards`
(name and board id), and in each `pinterest_sandbox` row only `sandbox_pin_id`. The rest of the
payload goes, and Pin details show nothing for such a row. `pinterest_excluded` stays whole, and so
do the shadow copies still owed, which never hold a real pin's id or link. An unanswered sandbox
create is marked `forgotten`: once settled, only the copy's id is kept. A live post without an
answer can't be looked for any more, so the seller is asked. The sandbox ids stay because the
copies do:
disconnecting deletes nothing at Pinterest, and after a new `auth` the production pin and board
lists show the copies again. Without the ids the publish check and the read-back would take a
copy for the real pin, and a sandbox board would be created twice.

## Transport, limits and errors

`PinterestTransport` wraps one `httpx.Client` per environment, with the bearer token from its
store for each request.

- **429:** `PinterestRateLimitedError` at once, with `retry_at` from `Retry-After` (seconds or a
  date) counted from when the answer came. Nothing sleeps: the steps of
  one job run in turn, and a wait in one would make the others late.
- **Pauses:** after a 429, or when Pinterest couldn't be reached or failed, that environment's
  `paused_until` is set, to `retry_at` or else 10 minutes on, and never brought forward. Until then
  every client refuses with `PinterestPausedError` without calling: the timed jobs, Check again and
  Post now, before and after a restart. A refusal about one pin or board pauses nothing.
- **Counting:** `DailyCalls.take` runs before every request that leaves, in one transaction on
  `KV_PINTEREST_CALLS`. That covers each page of a list, the second try after a 401, and the token
  calls, which Pinterest's OpenAPI description puts in `org_write` with the creates. The server and
  the CLI share the record, so the limits below hold for both together.
- **Daily limits**, on the day's calls of all kinds. The kinds that matter most stop last, so
  whatever goes wrong with one leaves calls for the next:

  | Kind | Stops at | Pinterest a minute | Calls are apart by |
  |---|---|---|---|
  | `analytics` | 700 | 60 | 1.1 s |
  | `read` (boards, pins, account) | 900 | 1,000 | 0.07 s |
  | `write` (creates, tokens) | 950 | 100 | 0.7 s |

  A call past its limit isn't sent: `PinterestBudgetSpentError`, tried again on a later run, and it
  pauses nothing. The day is UTC. Pinterest doesn't say when its own day starts; if it isn't
  midnight UTC, its 429 and the pause above still apply.
- **Pacing:** the record also holds when the next call of each kind may leave. A caller takes its
  turn there and waits for it, about a second at most. This is the one wait in the transport. 90
  pins take about 1 min 40 s, in a job of their own.
- **Pages:** a list whose bookmark leads back to a page already read is given up with an error, so
  one bad answer can't spend the day's calls.
- **401 with code 3** ("restricted feature"): `PinterestError` with "Pinterest's Trial access
  doesn't allow this", logged; never retried.
- **401 otherwise:** refresh once, then `PinterestAuthError`.
- **Messages:** a refusal is told in the app's own words from the status and Pinterest's `code`
  ("pin not found (HTTP 404, code 50)"), and an answer the app can't read by the names of the wrong
  fields. Pinterest's own text is neither shown nor kept: it can quote what was sent, and these
  messages are saved with pins and shown on the page.
- **5xx and timeouts:** `PinterestError`; a read is tried on a later run. Its `may_have_worked` says
  whether a create may have gone through, and then it isn't sent again (*Creates with no answer*).

Budget for a usual worst day: stats ~90, publish checks ~30 (a day's 2–3 slots × up to 6 checks ×
1–2 pages of `pins`; one check serves every pin due in the same minute), the read-back 2–3,
sandbox ~2 a day (~15 a week). About 130 of 1,000.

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

**`pinterest_sandbox` payload:** `status` (`made`, `failed`, `skipped`, `uncertain`), `sandbox_pin_id`,
`board`, `error`, and the body sent (without media). Live pins and their statuses never read this
table.

A later migration adds `pinterest_excluded`, `pinterest_own_boards`, `pinterest_claims` and
`pinterest_shadow`. It fills the first from the two sandbox tables, claims the approved pins of every
upload that hasn't been answered, and deletes the shadow record that was kept in `kv_state`. What
such an upload's CSV said wasn't kept, so the claim has the pin as it is when the database is
upgraded: a pin changed after its upload was sent is recorded, and looked for, as changed. Where the
API was never used it vouches for the boards held by name, which the agent read in the seller's
account.

**`Pin` gains** `shows_model: bool = False` (*AI disclosures*), `checks: int = 0` (*The publish
check*) and `posted_early: bool = False` (after Standard, for Post now), whose
`published_at` is when it went up. It also gains `look_again` (*The publish check*) and `dispatch`
(*Creates with no answer*).

**`Upload` leaves the week's payload** for a table of its own, `pinterest_uploads`, with an `id` (a
UUID, or `legacy-<week>-<position>` for one sent before ids), a `state` (`sending`, `unanswered` or
`uploaded`) and `ended_at`. The migration moves each week's list there without `verify_due`, `checks`
and `verified_at`, gives the claims of an upload without an id the one it gets, and has the post
turn under way name its upload (`Turn.upload`).

**`pinterest.yaml` gains:**

```yaml
api:
  sandbox_shadow:
    start: 2027-01-04     # the deploy day; null turns shadow posting off
    days: 14              # the window is [start, start + days)
```

A last migration removes what older versions kept of Pinterest's numbers: the click count and the
worded reasons in `KV_PINTEREST_AUTO`, and each board's `pin_count` (`Board` loses the field). The
daily `retention` job deletes the `readback-*.json` files in the run folders, where the agent wrote
every pin's numbers. `posting.account_time_zone` goes from `pinterest.yaml`; a file that still has
it reads as before.

**New `kv_state` keys:** `KV_PINTEREST_AUTH`, `KV_PINTEREST_CALLS`, `KV_PINTEREST_INVENTORY`.

## Stats

### The read

The `pinterest_stats` job looks each minute whether a read is due: 23 hours after the last one, after
a sign-in, or when nothing is held.

0. After a sign-in, the links first (*Links after a sign-in*). A pin without its id has no stats,
   so a read before that would look whole and not be.
   A read belongs to the production sign-in it began under, by its `generation`. After another
   sign-in or a disconnect it is dropped, whether it is under way, cut short, held or in the file,
   so numbers from two sign-ins never mix.
1. Pins to read: every `posted` pin with a verified id whose slot is in the last 90 days.
   Never a sandbox pin id (*Sandbox pins in production lists*).
2. For each, `GET /v5/pins/{pin_id}/analytics?start_date=<today-89>&end_date=<today>&metric_types=IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK`
   on production, paced as above. Pinterest's days are UTC, both those asked for and those
   answered, so everything that reads the numbers groups by UTC days too (`stats_day`). Slots, the
   shadow window and the clean days stay US Eastern.
3. Each answer carries `all.daily_metrics`: one entry per day with `date`, `data_status`
   and the four metrics. Every number the app shows comes from this one read; nothing is added up
   across reads. What the status means:

   | `data_status` | The app |
   |---|---|
   | `READY` | Counts it |
   | `PROCESSING` (about the last 3 days) | Counts it and marks the day pending |
   | `ESTIMATE` | Counts it and says that the day is an estimate |
   | Any other, such as `BEFORE_PIN_CREATED` | Leaves the day out: Pinterest has no numbers for it |
4. **Complete:** every pin answered. `LiveStats` swaps its in-memory set for the new one, then
   writes `.cache/pinterest-stats.json` (atomic, through `.tmp`).
5. **Failed or partial** (an auth error, the budget, a 5xx, the server stopping): delete the
   cache file. Memory keeps the last complete set while it is less than a day old, then drops it.
   The job tries again in 30 minutes. The pins that did answer stay in memory, and that try goes
   on with the rest if it is still the same UTC day: starting over each time could use up the
   day's calls without ever finishing. The read's age counts from its first pin.
6. **Added to:** when a pin posted inside the read's days gets its id later, from the publish check
   or the read-back, only that pin is read, for the same days, and added to the numbers held. Their
   age doesn't change.

### In memory

`LiveStats` holds `{sign_in, read_at, start, end, pins: {pin_id: [PinDay…]}}` and a `loading` flag. It is
created in the server lifespan, like the render queue, and is the only reader and writer of the
cache file.

### The cache file

`.cache/pinterest-stats.json`: `{sign_in, read_at, start, end, pins}`. One file, replaced by each
complete read. Deleted when:

- it is more than a day old (`LiveStats` checks on every tick of `pinterest_turns`, and at
  startup);
- `disconnect` runs, or the seller signs in again;
- a read fails or is cut short.

At startup `LiveStats` loads the file when `now - read_at < 1 day` and its sign-in is still the
current one, otherwise deletes it and
starts a read; `loading` is true until it ends.

### What reads the numbers

| Reader | Uses |
|---|---|
| `GET /api/pinterest/stats?from=&to=` | Refuses a `from` before today − 89 days. Answers `{loading, read_at, tiles, series, granularity, pending_days, top}`. `granularity` is `day` up to 31 days, else `week`. `loading: true` and no numbers while the first read runs |
| Pin details | `GET /api/pinterest/weeks*` adds each posted pin's 90-day totals, or `loading` |
| `adjust.py` | Outbound clicks per pin over the last 8 weeks, summed from the days (*Auto-adjust*) |
| Settings | Why auto-adjust's values are what they are, in numbers |
| `ranking.py` | Outbound clicks and saves per pin, for the brief |

`core/pinterest/stats.py` loses the snapshot gains and works from days: totals over the range,
a series per day or per Monday-week (by pattern type, as now), the top 5 pins by outbound clicks,
and the days in range that are pending or estimated.

### Auto-adjust

`adjust_if_due` runs with `pinterest_turns`, once for each finished read-back, from
`LiveStats.complete()`. That is the numbers held once they have every pin whose id is known, the
links have been looked for since the sign-in and no pin is owed another look; until then it waits. A read that missed pins would
otherwise count them as pins without clicks.

- `KV_PINTEREST_AUTO` keeps the shares and the mix, whether there were 20 clicks, what the values
  were moved from (`before`), and this app's ids of the pins that counted. It keeps no number of
  Pinterest's and no text made from one: the record is backed up and outlives a disconnect.
- **Corrections:** when more of a Monday's pins have numbers later, that Monday is worked out again
  from `before`. Working from the moved values would move them twice.
- The balance and the mix each move only on their own evidence. A pin the seller put in a slot has
  no reason, so it counts for the mix. When no pin with a reason has a click, the balance stays.
- `explain` words the reasons each time Settings asks, from the numbers held then.

## The publish check and Monday's read-back

Both move from agent turns to `core/application/pinterest/checks.py`, run from the
`pinterest_turns` minute job. The agent's `verify` and `readback` turns, `week verified`,
`week readback`, their routes and the skill sections go.

### The upload

The CSV is written from the pins as they are when the post turn is sent, and Pinterest publishes
what the CSV says. So the `Upload`, the week's turn and a production posting attempt for every pin in it are
saved in one transaction before the turn goes to T3 Code. A pin with an open attempt is locked: no edit, image,
move, swap, remake, Undo or Remove, for the seller or the agent. Pin details say "It's being
uploaded to Pinterest".

How the upload ends:

| What happened | The pins |
|---|---|
| `week uploaded` | Those named go `approved → scheduled` as they were sent, without any earlier error; the rest are free again, with an error and a push |
| `turn failed`, or T3 Code refused the turn | All free again: nothing was uploaded, and the job tries again in 30 minutes |
| T3 Code didn't answer | The turn may be running, so it is treated as sent |
| The turn's time ran out | Nobody knows (below) |

When the time runs out the agent may already have uploaded the CSV. The pins stay locked ("It may
be on Pinterest already") and aren't uploaded again by themselves. The week shows each such upload
on its own, whatever happens to later ones: "Upload of 2 pins on Mon Dec 28 at 3:05 pm ET may
already be on Pinterest: check your scheduled pins, then confirm." The seller's answer
(`POST /api/pinterest/weeks/{week}/unanswered`) names the upload and every pin it is about, and one
transaction schedules those pins or gives them back. **Try again** is for a turn that failed; it
says nothing of an uncertain upload, whose pins stay out of the next CSV. Until the seller answers,
a late `week uploaded` or `turn failed` still settles the upload, and a pin whose slot comes goes
to `scheduled`, so that the publish check finds out.

A second upload can be under way by the time the first is heard of, so each has an id. The brief
and `upload-<id>.json` name it, both answers carry it as `--upload`, and each attempt holds it: an
answer ends that upload and its attempts, and touches no other. The week's turn names its upload
too, and only that upload's end ends the turn. The id is a UUID, so that
word of an upload the seller gave up can't be taken for a later one, even once its files are gone. An answer without the id is
refused, but for an upload whose agent was told none, sent before uploads had one.

The minute job ends an overdue turn before it looks at the pins' times, and a week isn't done while
one of its pins has an open attempt in production. So a restart after the last slot still settles the upload,
and a week that ended with a pin still being posted goes on.

### The publish check

`GET /v5/pins` only lists a CSV pin once it publishes, so the app confirms each `scheduled` pin
on its own, from its slot time. `PUBLISH_CHECKS` replaces `VERIFY_BACKOFF` with the same six
numbers, now measured from the slot rather than spaced after an upload: checks at slot + 20 s,
1, 10, 30, 60 and 120 minutes. The turns job runs each minute, so the first two land in the first
minute or two.

A pin's next check is `slot_at + PUBLISH_CHECKS[pin.checks]`; `Pin` gains
`checks: int = 0`. When any pin is due:

1. `GET /v5/pins` (`page_size=100`, following `bookmark`), stopping at the first page whose pins
   were all created more than a day before the oldest due pin's slot. The list goes through the
   sandbox filter.
2. Match each due pin to an API pin with the same `link` (the Share & Save URL carries the Etsy
   listing id), the same board, and the same title (`same_words`), created between an hour before
   the slot and 24 hours after it. A listing is pinned again with the same words weeks later, so
   without the end a missed pin would take a later pin's id. Ties go to the pin created closest to the slot. An API pin already
   recorded on another pin doesn't match, and neither does one on a board not known to be the
   account's own (*Sandbox pins in production lists*).
3. **Found:** `scheduled → posted`, record `pinterest_id` and `url`
   (`https://www.pinterest.com/pin/<id>/`), clear `error`.
4. **Not found:** `checks += 1`. After the last check (slot + 2 hours) the pin stays `scheduled`
   and gets `error` "Didn't post: not on Pinterest 2 hours after its time", with the push
   "Didn't post" to `/pinterest/pin/<id>` (`PinterestPushes`, as today's failed verify). A pin
   with this error counts in the week's needs-you count. Monday's read-back, or **Check again**
   in Pin details (`POST /api/pinterest/pins/{id}/check`, one more check now), still moves it to
   `posted` and clears the error if the pin turns up.
5. **Can't tell.** `error` is only for a pin known not to be there. When the last check found a pin
   like it, `Pin.look_again` says why the app can't tell, and the pin counts as uncertain, not as one
   that didn't post:

   | `reason` | What was found | Looked for again |
   |---|---|---|
   | `sandbox_unread` | One on a board that may be the sandbox's, which can't be listed | At once after a sandbox sign-in, else as below |
   | `board_unknown` | One on a board that the account's list of boards doesn't have | After 10 minutes, then twice as long each time, a day at most, until 7 days after the slot |
   | `went_up_late` | One made more than a day after the slot: the text names the day, and the push "Check a Pinterest pin" goes once | No: only the seller can tell |

   The time of the next look is saved with it, so a pin nobody can settle doesn't use up the day's
   calls. A look counts only when its listing began at or after the time it was due. Monday's
   read-back and **Check again** look for all three.
6. A match is on one of the account's own boards, where no sandbox copy can be. So neither an
   unanswered sandbox create of the same pin nor a sandbox that is down keeps a pin from it.
7. Boards seen on matched pins are recorded (`_record_boards`, `settle_new_boards`).

A pin no longer becomes `posted` just because its slot time passed; only a match does. A check
skipped because of `KV_PINTEREST_AUTH` doesn't count against `checks`, so a pin whose checks ran
out while signed out gets its remaining checks after `auth`, late, rather than an error.

### Monday's read-back

Monday 9 am local, once (the `Readback` record on the week stays, without a thread):

1. `GET /v5/boards`, through the sandbox filter, replaces `pinterest_boards`. A pin not yet posted
   whose board isn't among them proposes it as a new board from now on, and the other way round.
2. `GET /v5/pins`, through the sandbox filter, fills any missing `pinterest_id` and `url` on the
   last 4 weeks' `scheduled` and `posted` pins, matched as above; a `scheduled` pin it finds
   becomes `posted`.

Auto-adjust follows as soon as the numbers are complete (*Auto-adjust*).

### Links after a sign-in, and ids nobody verified

A pin's numbers are asked for, and counted, under `Pin.verified_id` alone. `Pin.id_verified` is set
when Pinterest answers a production create with the id, or when the account's list has the pin on
one of its own boards. An id saved before the app told the sandbox's pins apart, or pasted by the
seller, isn't verified: it may be a sandbox copy's, whose numbers must not count.

`disconnect` clears every id and link, and the read-back only looks 4 weeks back, while stats go 90
days back. So `recover_links` looks before each stats read: `GET /v5/pins` back to the oldest of the
last 90 days' pins without a verified id or a link, matched as in the publish check from when each
went up. An id a pin has already is taken when the list has it on one of the account's boards,
whatever its title says now; otherwise a match on such a board replaces it. All those pins are
looked for once for each production sign-in, and the first read after the upgrade is one. After that
a pin posted, or given another id, since the last look is due at once. One listing serves them all.

`KV_PINTEREST_INVENTORY` keeps the `generation` this was done for. `Pin.look_again` keeps how the
last look for each pin still without an id went. It is the record the publish check uses too, so a
pin waits on one clock whichever job looks:

| `reason` | Next look | The numbers are complete without it |
|---|---|---|
| `absent`: Pinterest doesn't list it any more | None | Yes |
| `sandbox_unread`: one like it, or its id, is on a board that may be the sandbox's | At once after a sandbox sign-in, else as below | No |
| `board_unknown`: the same, on a board the account's list doesn't have | After 10 minutes, then twice as long each time, a day at most | No |
| `unlisted`: the seller says it is there, but it isn't listed | The same | No |
| `asked`: several could be it, for the seller to pick from | When the seller has | No |

So a pin nobody can tell costs a listing a day, not one a minute. Neither an unanswered sandbox
create nor a sandbox that is down keeps a pin on a verified board from its id, or the numbers from
being read. When production can't be asked, the stats read fails with that reason and is tried
again.

### Sandbox pins in production lists

What each environment lists goes one way. The sandbox's `GET /v5/boards` and `/v5/pins` answer
with sandbox objects only, and don't know a real pin's id (404, code 50). Production's lists have
both, with the same links and nothing on an entry that says which it is. So
everything the sandbox lists can be kept, by id, as something production must never use.

`pinterest_excluded` (`kind`, `id`, `name`, `seen_at`) holds those ids. They are never deleted:
not by `disconnect`, and not after Standard, because the objects stay in the production lists.
`pinterest_sandbox_boards` is separate. It holds the boards the sandbox had at its last listing, one
per name, so two sandbox boards of one name are both excluded while one is used.

**Sandbox boards have names of their own.** A bulk CSV picks its board by name, and how Pinterest
routes a row whose name is both a real board's and a sandbox board's isn't known. So no two may
share one (`core/clients/pinterest/board_names.py`):

- The sandbox board for copies of pins on "Hiking Shirts" is **`Sandbox · Hiking Shirts`**.
  `create_board` refuses a sandbox board without the prefix, and a production board with it.
- A name over 50 characters is cut, and ends in `#` and 6 characters of a hash of the whole name.
  So boards whose long names start alike each get their own, and the same one every time. This needs
  no record of the real board's id, which a proposed board doesn't have yet. Pinterest's OpenAPI
  description gives no limit for a board's name; 50 is what published guides say.
- **A production board whose name starts with `Sandbox · ` is never one of the account's.**
  `AccountIdentity` leaves it out, so the picker, `boards.json` and Fill don't have it. `pin add`,
  `pin replace`, an edit, Fill and a live Post now refuse the name, and a pin that has it anyway is
  held. Case and spacing make no difference. The seller must not name a real board that way.
- A sandbox board that an earlier version made under the real board's name stays excluded by its
  id. New copies go on a new one with the prefix. The live workspace has none, as it never ran
  this code.

`read_sandbox` in `application/pinterest/inventory.py` lists every sandbox board and pin and
saves their ids. It runs:

- in `naturally-inked-workbench pinterest auth`, as the check that the sandbox sign-in works;
- after a sign-in, when a day has passed since the last listing, and when a create has been sent
  to the sandbox since then, answered or not (`KV_PINTEREST_INVENTORY` counts the creates before
  they leave);
- before a create that had no answer is settled (*Creates with no answer*), and before the first copy
  of a run is made. Later copies of the run use that listing, unless something else was sent to the
  sandbox meanwhile;
- whenever the account's list has a board the app hasn't met, even minutes after the last listing:
  the board may have been made in the sandbox since, by other means.

**A board is the account's own only when that is verified.** `pinterest_own_boards` holds the ids
of boards that the account's list had and a sandbox listing made afterwards didn't. While the
sandbox can't be listed, one more way counts: a board that `pinterest_boards` holds by name and
**vouches** for (`Board.vouched`), as the agent read it there before the app used the API or it was
verified before a disconnect, is verified once the account's list has it. That is the state of a
workspace that has never run the API. The name must be in the list once only, and not among the
sandbox boards on record: a name both have tells nothing without the ids. A sandbox pin
is always on a sandbox board, so a pin's board tells whose it is. When the sandbox isn't signed in
or doesn't answer, boards the app hasn't met are **unsure**: the known ones go on being used, and
nothing is taken from the others. They aren't saved as the account's, a pin on one is neither
matched nor counted as missing, and a live post on a board of that name is refused.
`pinterest_unresolved_boards` holds them, replaced by each read of the account's list.

`Lookup` is the only reader of the account's lists: the publish check, Check again, the
read-back, the board list and Post now all go through it. Each run of a job, and each request, makes
one of its own and lists each environment at most once. The account's boards are listed before the
sandbox. The sandbox is listed a second time when the account turns out to have a board the app
hasn't met. What it gives leaves out every excluded pin and board, and every pin on an excluded
board, and splits the boards into own and unsure.

**Only a verified board is offered or uploaded to.** `pinterest_boards` also holds boards that
aren't resolved yet, so the board picker, the agent's `boards.json`, `pin add` and Fill read
`AccountIdentity.offerable`. An approved pin goes in a CSV when its board is verified, or when
it proposes a new board, unless an unresolved board has the name in any case and spacing: a verified
board waits too while an unfamiliar one shares its name (`UploadCheck`). Any other is **held**: the
seller's words for the board stay on the pin, and the pin and the week's heading say why, what to
run, and by when Pinterest needs the upload. The account's boards are read as soon as one is
unresolved; while the sandbox can't be listed, once a day after that.

**A name that a sandbox board has too holds its pins**, verified or proposed as new: the ids tell
the two boards apart, but the CSV has only the name. The pin and the week's heading say to choose
another board. The prefix means this normally never happens. It ends when a listing of the sandbox
no longer has the board. A live post isn't affected, as it names its board by id.

Analytics leaves out excluded pin ids. Before a CSV is written, an approved pin on a board that only the sandbox has goes back to review,
proposing it as a new board: Pinterest would otherwise make, on the real account, a board the
seller took for an existing one.

**Repair.** Each `pinterest_turns` run undoes what an id saved before it was known to be the
sandbox's has caused. A board saved under an excluded id is deleted, and the account's boards are
read again. A posted pin linked to an excluded pin goes back to `scheduled` without its id and
link, and the publish check looks for the real one.

## Sandbox posting

### Shadow posting

`pinterest_shadow` holds the one copy owed to each pin, from the pin's approval until the copy is
made, refused or skipped: the pin as approved, its slot, when the copy was made, and `missed`, why
an earlier try or its time passed without one. The `pinterest_shadow` job runs each minute, apart
from `pinterest_turns`, whose reads could make a copy late:

1. **What is owed.** Every `approved`, `scheduled` or `posted` pin whose slot falls on one of the
   window's Eastern days is owed a copy, and so is one `dropped` because it was too late for a
   CSV: the API has no such limit. A waiting copy follows its pin's edits, and is cancelled when
   the pin loses its approval, is removed or moves out of the window. The window's end cancels
   nothing, so a slot missed on its last day is still caught up on. `start: null` stops it all.
   The record's copy of the pin leaves out its Pinterest id and link.
2. **Making them.** The slots that have just come go first, then the missed ones, the oldest
   first, five a run, so that catching up after two weeks away leaves calls for today's. Video pins
   get a `skipped` row.
3. **Failures.** A refusal is a `failed` row and final. After a 429, or when Pinterest couldn't
   be reached, nothing was made: the job tries again after the pause. After anything else,
   see *Creates with no answer*. The first reason stays in `missed` when a later try works, for
   every slot that had come, and a refused sign-in counts as one.
4. **A copy the seller already made.** A Post now copy of the same content (`Pin.revision`, a
   hash of everything Pinterest is sent) stands for the shadow copy, marked `by_hand`. It follows
   the pin: a new slot moves it, a change to the content before the slot makes a copy owed again,
   and a withdrawn approval cancels it. The `pinterest_sandbox` row stays as history.

A copy is **on time** when it is made within 5 minutes of its slot, at the first try, by the app.
The time is read as the copy is recorded, not when the run began. Pin details say how late a
later one was.

**Clean days** (`core/pinterest/clean_days.py`) are counted back from the latest posting day,
Eastern, over the days `pinterest.yaml` sets. A day adds one when every slot of its week has passed,
empty ones too, and every image copy was on time. A late, failed, uncertain or retried copy ends
the run at once. A day with only the seller's own copies is `manual`: it neither adds nor ends. A
day with no image copy is passed over. Settings show the count out of three, which is the evidence
the Standard request needs, and how the latest day went.

**What stays visible.** Pin details show a late, failed or uncertain copy after the window too, and
a copy whose time came without one, with the reason. `GET /api/pinterest/shadow-history` answers
every copy the trial has owed so far, for Settings, where it outlives the weeks on the page.

### Creates with no answer

`POST /v5/pins` and `/v5/boards` have no idempotency key. A read timeout, a 5xx or an answer the
app can't read may each come after Pinterest made the object, so the app never sends such a create
again without looking.

`pinterest_claims` (`environment`, `pin_id`, `payload_json`) has at most one row for a pin in each
environment: who is posting it (`shadow`, `post_now` or `csv`), the pin exactly as sent, and, once
a create is about to leave, when and to which board. That is a **posting attempt**. It has an id of
its own, and only that id ends it. It is written before the request and deleted in the same
transaction that records the outcome, which changes the pin as it is by then. A second poster finds the row and is refused.

Just before a pin's create leaves, the environment is listed, and the pins like it that are there
already are saved in the attempt (`before`).

An attempt is unanswered when its create was, or when it is 5 minutes old because the app stopped
halfway. Then the list is read again. A **candidate** is a pin on that board with that title and
link that isn't in `before`, isn't on record for another pin, and was created from 10 seconds before
the create was sent (the two clocks may differ) to 5 minutes after:

- **One** is what it made, and is recorded as such.
- **Two or more** leave it uncertain. A sandbox copy is recorded as `uncertain` and isn't tried
  again.
- **None** proves little the first time in the sandbox: Pinterest usually lists a pin within 2
  seconds, but may take longer. After a second listing without it, 30 seconds or more after the
  first, a shadow copy is tried again and a Post now copy is recorded as failed.
- If only the board had been sent, the listing has put it on record and the next try uses it.

**A live post is never sent again by the app.** With several candidates, or none in the **first**
listing, the attempt gets a `review` reason and the pin stays locked. Pin details ask the seller to
look on Pinterest and to say **It's on Pinterest** or **It isn't there**
(`POST /api/pinterest/pins/{id}/posted`). The second gives the pin back. The first makes the pin
`posted`, with the address when the seller picks one of the candidates or pastes it. Without an
address, what the attempt knew (when the create left, its board, and `before`) stays on the pin as
`Pin.dispatch` until the id is known, and the next read-back looks by the same rules for a
candidate, not for the pin closest to the slot. Several then are the seller's to pick from again.
With an address, `Pin.dispatch` stays too, with the id as `chosen`, until Pinterest lists the pin
under that id: no pin like it is taken instead. A pasted address is refused when that pin was there
before, is on record for another, or is the sandbox's.

### Post now

`POST /api/pinterest/pins/{id}/post-now`:

- Refuses unless the pin is `approved`; refuses a video during Trial; refuses with the needs-you
  text when the sandbox token is missing or `KV_PINTEREST_AUTH` is set for it.
- **Trial:** makes the pin in the sandbox now and writes a `post_now` row. The pin itself is not
  changed. Answers the row.
- **After Standard** (behind `STANDARD_ACCESS`): opens an attempt in production, makes the pin, and in one
  transaction moves it `approved → posted` with `posted_early`, `published_at`, `pinterest_id` and
  `url`, and ends the attempt. The slot keeps its time and the CSV leaves the pin out; stats,
  auto-adjust and the rankings count it from `published_at`. The board is looked up in the
  account's own boards each time, never by a saved id. Pressing Post now on a pin whose last try
  had no answer looks for that one first.

### Making a pin

`creating.py` holds what shadow posting, Post now and, after Standard, real posting share:

1. **Board.** Production after Standard: the account's own boards, read then (`Lookup.boards()`).
   Sandbox: look up `Sandbox · <board>` in `pinterest_sandbox_boards`; if missing, `POST /v5/boards`
   `{name, description: "", privacy: "PUBLIC"}` with that name and record its id. This is how a pin with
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

`ranking.py` scores posted pins from memory, by outbound clicks per pin with saves per pin as the
tie-break:

- each listing, over the last 90 days, from 2 pins with data;
- each pattern type (app-made, AI scene, video), over the last 8 weeks, from 3.

The listings' window is longer and their count lower because of the shortlist: a listing rests 4
weeks after a pin, so it is pinned every fifth week at most, and 8 weeks never hold 3 of its pins.

Each is `strong` (top third), `average` or `weak` (bottom third); with fewer pins it is
`unknown`. `shortlist.json` gets `pinterest: strong|average|weak|unknown` per listing, and
`mix.json` gets the per-type ranking. `boards.json` keeps names only (drop `pin_count` and `url`
from what the run folder gets). No impressions, saves or clicks reach the run folder, the brief
or any turn. A test asserts the run folder holds no number taken from `LiveStats`.

## Timed jobs

| Job | Every | Change |
|---|---|---|
| `pinterest_turns` | 1 min | No longer sends verify or readback turns, and no longer marks pins posted when the slot passes; runs the sandbox repair, the publish checks, Monday's read-back and the cache-age check |
| `pinterest_sign_in` | 1 day | New: renews unused sign-ins, and tells the seller of a missing one |
| `pinterest_shadow` | 1 min | New: settles unanswered sandbox creates, makes the copies due, lists the sandbox daily and in the run after a create |
| `pinterest_stats` | 1 min | New: the stats read, when one is due |
| `pinterest_build`, `pinterest_signals` | as before | Unchanged |

The steps of `pinterest_turns` run in turn, and each runs whatever happened to the one before. The
job then fails with all their errors, so the log has them. Otherwise one step that fails each
minute would keep the ones after it from ever running.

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
state tells the seller to run `naturally-inked-workbench pinterest auth`.

## Simulator and tests

- The simulator uses `FakePinterest` for both environments, seeded with the sim week's posted
  pins, 90 days of metrics with the last 3 days `PROCESSING`, and one board. `KV_PINTEREST_AUTH`
  can be set from the simulator to show the needs-you banner.
- The simulator's copy of a workspace leaves out `.auth/`, the stats file with any unfinished write
  of it, and `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` in `.env`. A copy made earlier loses
  the key and those files the next time the simulator starts.
- Contract tests replay recorded answers (cassettes, ADR-0010) for `user_account`, `boards`,
  `pins` with a bookmark, `pins/{id}/analytics`, `boards` create and `pins` create in the
  sandbox, a 429 with `Retry-After`, a 401 code 3 and a refresh. Recorded with the real account
  once, with tokens and ids scrubbed.
- Nothing in CI reaches Pinterest.

## Security and privacy

- Tokens and the app secret never leave the workspace: not in git, briefs, turns, logs or
  backups (the secret lives in `.env`, which is backed up like the Etsy app key).
- Agents never see a token or a Pinterest number.
- Stats live at most a day on disk and are deleted on disconnect, which also clears the
  Pinterest ids and links on pin records.
- Sandbox pins are visible only to the account.

## After Standard (a follow-up PR, not in this plan)

- Real posting: the same ledger and `create()` on production at each approved pin's slot time; video through
  `POST /v5/media` first.
- **Post now** with the confirm step publishes and skips the slot.
- Remove `core/pinterest/bulk_csv.py`, the post turn, the publish check, the Pages push and the
  `pinterest-week` skill's post section.
- Drop the sandbox token, shadow posting and the `pinterest_sandbox*` tables, but keep
  `pinterest_excluded` for as long as the sandbox's objects are in the production lists.
