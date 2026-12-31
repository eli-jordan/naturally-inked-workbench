# ADR-0082: Talk to Pinterest through the API: sandbox shadow posting on Trial, stats in memory with a one-day cache

Status: accepted. First recorded 2026-12-30. Feature: [Pinterest API](../features/pinterest-api-20261230/spec.md).
Amends [ADR-0079](0079-build-pinterest-pin-weeks-with-an-agent-and-post-by-bulk-csv.md).

Pinterest approved the app ("Naturally Inked Workbench", App ID 1662703) for Trial access on
2026-12-30. With Trial the app can read the account's boards, pins and per-pin analytics through
the API, and create boards and pins in the sandbox. It can't post to the real account: that needs
Standard access, which Pinterest grants after reviewing a demo of the app posting.

ADR-0079 has an agent upload a bulk CSV in Chrome, check the upload in Chrome, and read links and
stats in Chrome every Monday. Pinterest's developer guidelines forbid automated means of
accessing Pinterest information, and the stats snapshots that read-back saves are a history of
data the guidelines say an app may not store.

**Decision.**

- **Only the app calls Pinterest.** `etsy-listings pinterest auth` signs in on the PC, once for
  production and once for the sandbox, with the loopback redirect
  `http://localhost:8518/pinterest/callback` (ADR-0026's pattern). Scopes: `boards:read`,
  `boards:write`, `pins:read`, `pins:write`, `user_accounts:read`. The tokens rotate on refresh
  and are persisted before use (ADR-0027). They live in the workspace's `.auth/`, outside git,
  and **are excluded from backups**. A failed refresh shows "Pinterest needs you: run
  `etsy-listings pinterest auth`" and pushes once. `disconnect` deletes both tokens and the
  stats, and clears the Pinterest pin ids and links on pin records; pins keep their board names.
  Of the sandbox records it keeps only the sandbox pin and board ids: the copies stay on
  Pinterest, whose production lists show them.
- **A sign-in owns what it reads.** The CLI signs in and disconnects beside a running server. So
  each environment's sign-in has a number that both raise, and what was read from Pinterest is
  saved only while the number is the one it was read under, checked in a lock the CLI takes too.
  Otherwise a check under way would put back the ids and links `disconnect` had just cleared. The
  two environments' refusals, pushes and pauses are kept apart.
- **Nobody sleeps on a rate limit.** After a 429 or a failure, no call goes to that environment
  before a saved time: Pinterest's own when it gives one, else 10 minutes on. A restart keeps it,
  and the seller's Check again and Post now respect it and say when they will work.
- **During Trial the CSV stays the live posting path.** The agent keeps uploading it in Chrome.
  Its upload turn's report of the pins Pinterest accepted confirms the upload. `GET /v5/pins`
  doesn't list a CSV pin until it publishes, so the app then confirms **each pin when it
  publishes**: from its slot time it looks for the pin at slot + 20 s, 1, 10, 30, 60 and 120
  minutes, marks it posted with its id and link when found, and puts the pin in needs-you if it
  isn't there 2 hours after its time. A pin is posted only once found. Monday's read-back moves
  to an app job too; the verify and readback turns go.
- **Sandbox pins are filtered out of production lists.** The production lists include the
  account's sandbox pins and boards, while the sandbox lists only its own. So the app lists the
  whole sandbox at sign-in, daily and after every create there, keeps each id it finds, and reads
  the account's boards and pins through one filter that drops them. The ids are kept after
  `disconnect` and after Standard. A board the app hasn't met is the account's own only once a
  sandbox listing made after it was seen doesn't have it; until then nothing is taken from it. A
  board the app already knew by name to be the account's, from before the API or a disconnect, is
  also confirmed when production alone lists it, unless the sandbox has that name too.
- **The app's sandbox boards are named `Sandbox · <board>`.** A bulk CSV picks its board by name, so a
  sandbox board of the same name could take a real pin. The app never makes a sandbox board without
  the prefix, and never takes a production board that has it for the account's own. Should a sandbox
  board still share a name with one of the account's, its pins aren't uploaded until the seller
  chooses another board.
- **A create with no answer is looked for, never sent again blindly.** Create Pin has no
  idempotency key. Who is posting a pin, and exactly what, is saved before the request leaves, and
  only one poster can hold a pin. When no answer comes, the environment's list says whether the pin
  was made: a pin that wasn't listed before the create and appeared just after it. A sandbox copy is
  made again only after two listings without it. For a real pin the app never decides that: with no
  single match in the first listing, the seller looks on Pinterest and says. A CSV upload holds its pins the same way:
  they are locked from the moment the post turn is sent until the agent, or the seller, answers for
  that upload, by its id.
- **Shadow posting in the sandbox.** For 14 days from a configured start date, the posting code
  also creates every approved image pin in the sandbox at its slot time, on a board of the
  sandbox's own, which it makes first if there is none. A
  slot missed while the PC was off is caught up on and stays on record as late; three posting days
  in a row with every copy on time are the evidence for Standard.
  Sandbox pins are recorded apart from live pins and never affect a pin's status or the stats.
  **Post now** on an approved pin creates it in the sandbox. This is the code that will post for
  real after Standard, exercised against Pinterest for two weeks before the request.
- **Stats are read daily, held in memory, and cached on disk for at most a day.** One call per
  pin published in the last 90 days returns its daily impressions, saves, pin clicks and outbound
  clicks for the whole 90 days, so everything shown is rebuilt from one read. The result is kept
  in memory and in one file under `.cache/` (excluded from backups), replaced by each read and
  deleted when a day old, on disconnect, and on a failed or partial read. No longer history: the
  snapshots and files the Chrome read-back saved since 2026-12-21 are deleted, and stats views stop
  at 90 days back. Days are UTC, as Pinterest's are; posting stays US Eastern.
- **Nothing made from a number is saved either.** Auto-adjust keeps the shares it arrived at, never
  the clicks or a sentence quoting them, since its record is backed up and outlives a disconnect.
  Settings works out why from the numbers held then. The simulator's copy of a workspace gets
  neither the numbers nor the app key.
- **Stats count only when they are whole.** After a sign-in the app first looks for the last 90
  days' pins again, whose ids `disconnect` cleared. Auto-adjust waits for every pin's numbers, and
  works a Monday out again when more turn up.
- **A hard stop under Trial's 1,000 calls a day.** Every request that leaves is counted first, in
  one record the server and the CLI share. Stats stop at 700, looking for pins and boards at 900,
  and creates and token calls at 950, so a fault in one leaves calls for what matters more.
- **Every pin carries an AI label.** `ai_disclosures` is `AI_MODIFIED` on every pin, plus
  `SYNTHETIC_PERFORMER` on pins showing a model.
- **The agent gets rankings, never Pinterest numbers.** Its brief carries strong, average or weak
  per listing and per pin type, and board names.
- **Going live after Standard is a code change**, in a later PR: posting moves to the production
  API, Post now publishes with a confirm step, and the CSV writer and Chrome upload go.

**Why the one-day cache.** Pinterest's Developer Guidelines say apps may not store information
accessed through the API, except campaign analytics: "Instead, call the API each time you need
to access information". They give no caching period. Reading live on every page view would mean
about 90 analytics calls, at 60 a minute, for each look at Pin stats, and nothing to show after a
restart for 1–2 minutes. A cache that lives at most a day is the seller's chosen trade-off: it
survives a restart and keeps the call count far under Trial's 1,000 a day, and it is far lower
risk than a history. If Pinterest objects, removing the file leaves memory only.

**Alternatives considered.**

- *Keep the Chrome read-back and snapshots until Standard.* Works today, but it is the automated
  access and the stored history the guidelines rule out, and it is what a reviewer would see.
- *Read stats live on every request, no cache.* Closest to the guideline's words, but a page view
  costs 90 calls and 1–2 minutes, and a restart shows nothing.
- *Keep a stats history in `state.db`.* Gives long ranges and This-year views, but it is stored
  API data with no end date.
- *Post through the sandbox only on demand (no shadow).* Less evidence for the Standard request,
  and the real posting code would first meet Pinterest after approval.
- *A connect button in the web app.* More code (a callback route on the server, state across
  requests) for a one-time step; the CLI already does Etsy's sign-in this way.
- *Back up the tokens like the Etsy token* (the 2026-12-23 plan). The published privacy page
  promises keys are kept private and says nothing of backups; re-running `auth` after a restore
  is cheap.
- *Retry a timed-out create on the next run.* Simpler, but Pinterest may have made the pin: the second one is a duplicate, and nothing records the first.
- *Keep auto-adjust's reasons as text.* Settings could show them at any time, but a sentence with
  clicks in it is stored API data, and it went into backups.
- *Skip sandbox pins only by the ids the app recorded when it made them.* A lost answer, a restored
  database or a board made by hand leaves an object without a record, and the app then takes it for
  a real one.

**Consequences.**

- What ADR-0079 says about verify and readback turns, weekly stats, and "the app never holds a
  Pinterest credential" no longer holds. The CSV upload in Chrome stays only until Standard.
- After a restart without a fresh cache, stats show "Loading Pinterest stats…" for 1–2 minutes.
- Stats can't show anything older than 90 days, and auto-adjust waits for a complete read when
  memory is empty.
- A restored workspace needs `etsy-listings pinterest auth` again.
- A usual worst day uses about 130 of Trial's 1,000 calls, and no fault can take the app past 950 in
  a UTC day.
- A pin shows Scheduled past its time until the publish check finds it, usually within minutes.
  A pin missing 2 hours after its time needs the seller, who can check again from Pin details.
- After `disconnect` and a new `auth`, stats stay on "Loading Pinterest stats…" until the links are
  back, which adds a call or two.
- While the sandbox can't be listed, a pin on a board the app hasn't met waits to be confirmed, and
  an approved pin on one isn't uploaded. Pins on the account's known boards don't wait.
- The seller can't use a board whose name starts with `Sandbox · `.
- After Standard, the sandbox token, shadow posting and the CSV path are removed in one PR.
