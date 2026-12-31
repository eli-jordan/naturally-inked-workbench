# Pinterest API: Trial and the path to Standard

Status: agreed with the seller 2026-12-30, not built. Pinterest approved the app for **Trial**
access on 2026-12-30. This feature connects the app to Pinterest's API for everything Trial
allows, tests posting in Pinterest's sandbox, and prepares the request for **Standard** access,
which posting to the real account needs.

- The [interactions document](interactions.md) owns the screens, with [mockups](mockups/).
- The [technical design](technical-design.md) owns how it is built, with
  [ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md).
- The [plan](plan.md) owns the delivery order.
- [standard-access.md](standard-access.md) is the checklist and demo-video script for the
  Standard request.
- It changes the [weekly Pinterest pins](../pinterest-pins-20261220/spec.md) feature. Where the
  two disagree, this spec wins.

## Why

Today an agent does three jobs in the seller's Chrome: it uploads the weekly CSV, checks the
upload worked, and reads back links and stats each Monday. Pinterest's developer guidelines
forbid automated reading of Pinterest pages, and the Chrome steps break when the PC or Chrome is
off. Trial access lets the app read the account through the API instead. Posting through the API
needs Standard access, and Pinterest asks for a demo video of the app posting before it grants
that. Sandbox posting gives the app real posting code to show and two weeks of evidence that it
works.

## The app

Pinterest app "Naturally Inked Workbench", App ID 1662703, Trial access approved 2026-12-30.
Redirect URI: `http://localhost:8518/pinterest/callback`. The account is a business account.

## Connecting

- The seller connects once, on the PC, with **`naturally-inked-workbench pinterest auth`**. There is no
  connect button in the web app.
- The command opens Pinterest's consent page in the browser **twice** during Trial: once for the
  real account, once for the sandbox. Pinterest keeps the two sign-ins apart.
- It asks for: read and write boards, read and write pins, and read the user account.
- The sign-ins renew themselves. A sign-in lasts 30 days and renews for up to 60 days after each
  use, so a running app never needs the command again unless Pinterest refuses a renewal.
- When a renewal fails, or before the first sign-in, the Pinterest page shows **"Pinterest needs
  you: run `naturally-inked-workbench pinterest auth`"**, and a push says the same once. The push waits
  until Pinterest is set up (its app key is stored, or there was a sign-in), so a shop that never
  uses Pinterest gets none. The two sign-ins are separate: the banner says which one it is and what
  waits for it.
- The sign-ins are stored in the workspace like the Etsy one, never in git, and **are not in
  backups**. After restoring a backup the seller runs `naturally-inked-workbench pinterest auth` again.
- **`naturally-inked-workbench pinterest disconnect`** deletes both sign-ins, the stats the app holds, the
  Pinterest pin ids and **On Pinterest** links saved on pins, and the sandbox test records,
  keeping only the ids that tell its test pins apart. Pins keep their boards. After signing in
  again, the app looks for the last 90 days of pins and fills their links back in before it reads
  their stats.

## Posting during Trial

Nothing changes for the seller. The weekly CSV stays the live path: the agent uploads it in
Chrome as today, and approved pins post at their times.

What changes is what happens after:

- **The upload** is confirmed by the agent's upload turn, which reports which pins Pinterest
  accepted, as today. Those pins show **Scheduled**.
- **Each pin is confirmed when it publishes.** Pinterest's API doesn't list a scheduled pin until
  it goes live, so the app looks for each pin from its posting time: 20 seconds after, then 1,
  10, 30, 60 and 120 minutes after. When it finds the pin, the pin shows **Posted** with its
  **On Pinterest** link. This replaces today's verify turns in the agent's thread.
- **A pin not on Pinterest 2 hours after its time** needs the seller: it shows "Didn't post: not
  on Pinterest 2 hours after its time", a push says so, and Pin details offer **Check again**.
- A pin is **Posted** only once the app has found it, not just because its time passed.
- **Monday's read-back** (today a readback turn) becomes an app job too: it fills any links still
  missing, catches a late pin, and lists the boards. No agent turn.
- The test pins the app makes in the sandbox also show up in the account's pin list. The app
  ignores them everywhere it reads that list, so they never pass for a real pin, add a board or
  count in stats. A new board it can't tell from the sandbox's, because the sandbox needs a
  sign-in, waits: nothing is posted on it or taken from it until the app can. The page says which
  approved pins wait, why, and what to do before their upload is too late.
- The app's test boards are named `Sandbox · <board>`, so none has the name of a real board, which is
  all a CSV has to go by. The app never uses a board of the account that has that prefix.
- When the app can't tell whether a pin is on Pinterest, it says that. **Didn't post** is only for a
  pin it knows isn't there, and a pin or upload that may be there is never sent again without the
  seller's word.

## Sandbox tests

Pinterest's sandbox is a private copy of Pinterest: pins made there are visible only to the
account that made them, and never reach the public site or the real account's stats.

- **Shadow posting.** For **14 days** from a start date set at deploy, every approved pin is also
  made in the sandbox at its posting time, by the same code that will post for real after
  Standard. Its board there is `Sandbox · <board>`, made first if there is none. A time missed
  because the PC was off or the sandbox needed a sign-in is caught up on, oldest first, and shown
  as late.
- **Video pins are skipped** in the sandbox: it doesn't take video.
- Sandbox pins are kept apart from the real ones. They never change a pin's status, the week's
  counts or the stats.
- **Post now.** Every approved pin has a **Post now** button on desktop and phone. During Trial
  it makes that pin in the sandbox now and leaves the pin's status alone: the real pin still
  goes up from the CSV at its time.
- Pin details show the latest sandbox test: when it was made, or why it failed. One that was late
  or went wrong stays there after the 14 days.
- When Pinterest doesn't answer, the app looks for the copy before it makes another. If several
  pins could be it, the test shows as uncertain.

## AI labels

Every pin is declared to Pinterest as **AI-modified**: the designs are made with AI. Pins that
show a model (model shots, and slideshows with a model in them) are also declared as having a
**synthetic performer**. The labels go on sandbox pins now and on real pins once posting moves
to the API.

## Stats

- **Once a day** the app reads, for every pin posted in the last 90 days (never a sandbox pin), its impressions,
  saves, pin clicks and outbound clicks for each day of those 90 days.
- The numbers are **held in memory** and in **one cache file** that the next day's read
  replaces. The app throws the file away once it is a day old, on disconnect, and when a read
  fails or is cut short.
- **After a restart** the app uses the file if it is less than a day old. Otherwise it reads
  Pinterest again, which takes 1–2 minutes, and the stats show "Loading Pinterest stats…".
- **No history is kept.** Stats only go back 90 days, so **Pin stats** offers the last 7, 30 or
  90 days, or custom dates inside those 90. The weekly snapshots Monday's Chrome read-back has
  saved since 2026-12-21 are deleted.
- **Daily bars** return. The last few days, which Pinterest is still counting, show as
  **pending**. A day Pinterest only estimates is said to be an estimate, and a day it has nothing
  for, such as one before the pin existed, is left out.
- **Days are UTC**, because Pinterest's are. An evening pin at 8 pm Eastern counts on the next
  day. Posting times and the shadow window stay US Eastern.
- **Auto-adjust** keeps its 8-week window and reads the numbers in memory. It waits until every pin
  it counts has its numbers, and works a Monday's answer out again if more pins turn up later. Only
  the resulting shares are saved. Settings says why in numbers while the app holds them, and in
  words without any when it doesn't. Pins the seller chose have no reason, so their clicks move the
  pin types and leave the balance alone.

Why only a day: Pinterest's developer guidelines say an app may not store information it gets
from the API, except campaign analytics, and should call the API each time it needs the
information. The guidelines give no grace period. A one-day cache is the seller's trade-off: the
stats survive a restart without hammering the API, and nothing older than a day is kept
(ADR-0082).

## The weekly agent

The agent that builds each pin week runs on an outside AI service, and Pinterest's guidelines
forbid sharing API data with third parties. So its brief gets **rankings only**: strong, average
or weak for each listing and each pin type, plus the board names. Never a Pinterest number.
A listing is ranked once 2 of its pins in the last 90 days have numbers, because a pinned listing
rests for 4 weeks. A pin type needs 3 pins in the last 8 weeks.

## Standard access

- The seller applies after **3 clean days** of shadow posting: three posting days in a row, US
  Eastern, with every approved image pin made in the sandbox within 5 minutes of its time, at the
  first try. A day counts once all its posting times have passed. A late or failed copy starts the
  count again. Copies made with **Post now** neither count nor start it again. Settings show the
  count, and a history of every copy.
- The request includes a demo video, scripted in [standard-access.md](standard-access.md):
  `naturally-inked-workbench pinterest auth` showing Pinterest's consent screen, the week page, approving a
  pin, **Post now**, the pin on the profile, and Pin stats.
- Going live after approval is a **code change in a later PR**, not a setting: posting moves to
  the production API at each pin's time, **Post now** publishes for real with a confirm step,
  and the CSV writer and the agent's Chrome upload go. That PR is a follow-up of this feature's
  plan.

## Limits

Trial allows 1,000 calls a day. A usual worst day is about 130: about 90 for stats, 30 for the
publish checks, and a few for boards, links and the sandbox. Whatever goes wrong, the app stops
before 1,000: stats at 700 calls, looking for pins and boards at 900, and posting and signing in at
950. The count starts again at midnight UTC. Pinterest also limits analytics to 60 calls a minute,
which is why the stats read takes 1–2 minutes.

## Out of scope

- Posting to the real account through the API (after Standard, a follow-up).
- Removing the CSV writer and the agent's Chrome upload (the same follow-up).
- A connect button in the web app.
- Any change to the public site or its privacy page.
- Stats older than 90 days, or any stats history.
- Pinterest data for listings not pinned by this app.
