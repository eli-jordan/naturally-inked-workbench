# Pinterest API: going live on Trial

The seller runs these steps with the orchestrator after the Pinterest API stack merges and
deploys to the live app (plan, *PR 8*, P4,
[ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)).
Delegates never touch the live workspace or a real Pinterest token (P4), so the first real
sign-in happens here.

Each step says what to look at. Write what happened on its **Result:** line with the date, and
fill in the summary table at the end. A failed step goes back to the PR that owns it.

Steps 3 to 5 follow one pin week. Step 5 comes first in time: **Post now** is only there between
approving a pin and its upload, about 10 minutes after the last approval.

Before starting:

- pull `main` and restart the live server with `scripts/restart_server.ps1 -Update`;
- have `PINTEREST_APP_ID` (`1662703`) and `PINTEREST_APP_SECRET` ready from
  `developers.pinterest.com/apps`;
- set `api.sandbox_shadow.start` in the workspace's `pinterest.yaml` to the deploy day in US
  Eastern (`YYYY-MM-DD`, see the [guide](../../guides/pinterest-pins.md)).

- check on Pinterest that no board of the account starts with `Sandbox · `. The app keeps that prefix
  for its test boards and ignores any board that has it.

Never paste a token or the app secret into this file (P5).

## The seven steps

### 1. `naturally-inked-workbench pinterest auth` connects production and the sandbox

Run `naturally-inked-workbench pinterest auth` on the PC in a terminal. Enter `PINTEREST_APP_ID` and
`PINTEREST_APP_SECRET` when prompted, then approve Pinterest's consent page twice: first for the
real account, then for the sandbox.

Look at:

- `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` written to the workspace's `.env`, and the secret
  not shown in the terminal as it was typed;
- `.auth/pinterest-tokens.json` and `.auth/pinterest-sandbox-tokens.json` created on disk;
- the terminal printing `Connected to Pinterest as <username> (business account)` and
  `Connected to Pinterest sandbox (<n> board(s)).`;
- the **Pinterest needs you** banner gone on the Pinterest page;
- Settings → **Pinterest connection** showing **Connected**, **Trial: pins post by bulk CSV;
  sandbox tests until <date>** and a stats status.

**Result:**

### 2. Pin stats load, then survive a restart within the day

Open **Pin stats** right after step 1 finishes. Once numbers appear, restart the live server
with `scripts/restart_server.ps1` and reload **Pin stats** within the same day.

Look at:

- right after `auth`, **Pin stats** shows `Loading Pinterest stats…` for 1 to 2 minutes, then
  replaces it with tiles, daily bars for 30 days, **Pending** bars for the last few days, and
  clicks per pin;
- `.cache/pinterest-stats.json` exists in the workspace;
- the range menu stops at **Last 90 days** and **Custom dates…** within the last 90 days;
- after restarting the server within the day, **Pin stats** loads immediately from the cache
  file with no `Loading Pinterest stats…` wait.

**Result:**

### 3. Uploaded pins show Scheduled, then Posted with links and no verify turn

Let the week's post turn upload the bulk CSV in Chrome as usual, then watch one or more pins
through their slot time.

Look at:

- after the post turn calls `week uploaded`, accepted pins show **Scheduled**;
- no verify turn is sent into the week's T3 thread;
- right after a pin's slot time, Pin details show `Checking Pinterest…`;
- within a few minutes of the slot time, the pin moves to **Posted** with its **On Pinterest ↗**
  link opening the real pin on Pinterest;
- the sandbox copy created in step 4 never matches as the live pin, never supplies the live
  pin's link, and never adds a sandbox board to `pinterest_boards`;
- the pin is on the account's own board, not on the one named `Sandbox · <board>`;
- no approved pin waits because the sandbox has a board of the same name.

**Result:**

### 4. Shadow posting makes a sandbox copy at a pin's slot time

With `api.sandbox_shadow.start` set to the deploy day in `pinterest.yaml`, let an uploaded image
pin pass its slot time. If the week includes a video pin, check that pin too.

Look at:

- within a few minutes of the image pin's slot time, Pin details show the **Sandbox test** row
  as `Made <date>, <time>` and the **AI label** row as `AI-modified` (plus
  `synthetic performer` on model pins);
- the copy's board on Pinterest is named `Sandbox · <the pin's board>`, and no board there has the
  same name as one of the account's (a name over 50 characters is cut and ends in `#` and a code);
- the pin's status, the week's counts and **Pin stats** are unchanged by the sandbox row;
- the live server was running, with the sandbox signed in, during the 5 minutes after the slot. If
  not, the copy is made once it is running again and its row says how late it was;
- if a video pin reaches its slot time, its **Sandbox test** row shows
  `Skipped: videos can't go in the sandbox`.

**Result:**

### 5. Post now makes a sandbox copy and leaves the pin approved

Approve an image pin and press **Post now** within 10 minutes, before the upload takes it. Do it
once on desktop and once on the phone: the Standard request needs both
([standard-access.md](standard-access.md)).

Look at:

- under the button, the Trial hint explains it makes a private test copy in Pinterest's sandbox
  while the real pin still posts at its slot time;
- the button switches to `Posting…`, then shows `Sandbox test made <time>`;
- the pin stays **Approved**, with its slot unchanged, so the bulk CSV still posts it at its
  time;
- Pin details show the copy under **Sandbox test**, and its board is `Sandbox · <the pin's board>`;
- `pinterest_sandbox` in `.state/state.db` has a `post_now` row for the pin.

**Result:**

### 6. Monday's read-back runs without a turn

Wait for Monday 9:00 on the PC's clock after a week has posted pins.

Look at:

- no readback turn is sent into the week's T3 thread;
- `pinterest_boards` in `.state/state.db` reflects the real account's boards, with no sandbox
  boards mixed in: neither `Workbench API test` nor any that starts with `Sandbox · `;
- any posted or late pin from the last 4 weeks that was missing its id or **On Pinterest ↗**
  link gets it filled in;
- the newest week's `readback` record in `pinterest_weeks` has `done_at` set for that Monday.

**Result:**

### 7. The stats snapshot rows are gone from `state.db`

Inspect `.state/state.db` on the PC after the server has started on the new code:

```sql
SELECT count(*) FROM pinterest_pins WHERE json_extract(payload_json, '$.stats') IS NOT NULL;
```

Look at:

- the query returns `0`, confirming the state migration stripped the old Chrome read-back stats
  snapshots from every pin row.

**Result:**

## Results

| Step | Owning PR | Date | Result | Notes |
|---|---|---|---|---|
| 1. `pinterest auth` connects production and sandbox | PR 1, PR 2 | | | |
| 2. Pin stats load and survive a same-day restart | PR 3 | | | |
| 3. CSV pins go Scheduled to Posted, no verify turn, sandbox filtered | PR 4 | | | |
| 4. Shadow posting makes a sandbox copy at slot time | PR 6 | | | |
| 5. Post now makes a sandbox copy and leaves pin Approved | PR 7 | | | |
| 6. Monday's read-back runs without a turn | PR 4 | | | |
| 7. Old stats snapshots gone from `state.db` | PR 3 | | | |
