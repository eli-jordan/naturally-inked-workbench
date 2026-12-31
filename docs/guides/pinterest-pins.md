# Weekly Pinterest pins

Each week an agent picks next week's pins, you review them on the Pinterest page, and the
agent puts the approved ones on Pinterest's schedule with a bulk CSV. The app talks to
Pinterest's API for publish checks, Monday board and link refreshes, daily stats, and Trial
sandbox tests ([ADR-0082](../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)).
See the [weekly pins spec](../features/pinterest-pins-20261220/spec.md), the
[Pinterest API spec](../features/pinterest-api-20261230/spec.md), the
[technical design](../features/pinterest-api-20261230/technical-design.md), and the
[Trial go-live check](../features/pinterest-api-20261230/check.md).

You need:

- the live server running on the PC (the Servy service `etsy-listings-server`, port 8000);
- T3 Code, with the T3 project custom designs use set up (Admin → Custom designs → **T3
  project setup** reads Ready);
- Pinterest app credentials (`PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` from
  `developers.pinterest.com/apps`), connected on the PC with `naturally-inked-workbench pinterest auth`;
- Chrome with Claude in Chrome, signed in to the shop's Pinterest account;
- the Kittl connector in T3 Code, for AI scenes;
- a local clone of the GitHub Pages repo `eli-jordan/naturallyinkedstudio-pins`, with git
  able to push to it from a terminal.

## One-time setup

### 1. Write `pinterest.yaml`

The settings live in `pinterest.yaml` at the workspace root, beside `settings.yaml`. The app
writes the file the first time you save anything on the Pinterest page's **Settings** or
**This Year** tab. Do that first, then edit the file. The first save also copies the custom
designs agent (T3 project, provider, model and options) into the `agent` section.

Settings and This Year cover the schedule, the What to pin split, the AI scene budget and the
occasions. Set these keys in the file by hand:

| Key | Default | Set it to |
|---|---|---|
| `posting.pages_clone` | `null` | The folder of your local clone of the Pages repo, in quotes: `"C:/Users/Admin/code/naturallyinkedstudio-pins"`. While it is `null`, every post turn fails with "Pinterest posting needs the Pages site's folder on this PC". |
| `posting.pages_repo` | `eli-jordan/naturallyinkedstudio-pins` | Leave it, unless the repo moves. |
| `posting.pages_url` | `https://eli-jordan.github.io/naturallyinkedstudio-pins/` | The address the repo's Pages site serves. Pinterest fetches each pin's image from here. |
| `posting.link_base` | `https://naturallyinkedstudio.etsy.com/listing/` | Leave it: links on the shop's subdomain count for Share & Save. |
| `agent.t3_project` | the custom designs project | The T3 project the week's thread starts in. Empty means the workspace folder. |
| `agent.provider`, `agent.model`, `agent.options` | copied from custom designs | The agent that runs the week. |
| `agent.timeout_minutes` | `60` | How long a turn may run before the app stops waiting. |
| `api.sandbox_shadow.start` | `null` | The day you deploy. It is the first day of [shadow posting](#shadow-posting-and-post-now-during-trial), in US Eastern. `null` turns it off. |
| `api.sandbox_shadow.days` | `14` | How many days shadow posting runs, counting the first. |
| `logo` | `common-media/pinterest-logo.png` | The logo file, relative to the workspace. |

The app reads the file on each use, so there is no restart.

### 2. Add the logo

Put the shop's logo at `common-media/pinterest-logo.png` in the workspace (or where `logo`
points). Each pin gets it 120 × 120 px, 40 px from the top-left corner, fitted inside that
square, so a square PNG with a transparent background works best. Without the file, pins go
out with no logo.

### 3. Connect Pinterest with `naturally-inked-workbench pinterest auth`

Connecting is CLI only. There is no connect button in the web app. On the PC, run:

```sh
naturally-inked-workbench pinterest auth
```

The first time you run it, the command asks for `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET`
from `developers.pinterest.com/apps` (for Naturally Inked Workbench, App ID `1662703`) and
writes them into the workspace's gitignored `.env`. Later runs reuse them.

During Trial, the command opens Pinterest's consent page in your browser twice. Accept it both
times. Each time Pinterest sends you back to `http://localhost:8518/pinterest/callback`, where the
command is waiting:

1. **Production**, for the real account. It writes `.auth/pinterest-tokens.json` and checks
   `GET /v5/user_account`.
2. **Sandbox**, for private test copies. It exchanges the code at Pinterest's sandbox token
   endpoint, writes `.auth/pinterest-sandbox-tokens.json`, and checks `GET /v5/boards`.

Both halves request `boards:read`, `boards:write`, `pins:read`, `pins:write`, and
`user_accounts:read`. When sign-in finishes, the command notifies the running server so it
clears any needs-you banner and starts reading stats. If the server is stopped, it clears the
needs-you record on disk and the server picks up the tokens when it starts.

To redo one half without touching the other, pass `--production-only` or `--sandbox-only`. The
app counts as connected only when both halves are signed in.

If Pinterest has limited the app's calls, the command says when to run it again and doesn't open
the consent page. If the first half worked and the second didn't, the first is kept: run
`naturally-inked-workbench pinterest auth --sandbox-only`.

The sign-ins renew themselves. Each lasts 30 days and can be renewed for 60 days after its last
renewal, so a server that keeps running never needs the command again unless Pinterest refuses.

Until both halves are signed in, and whenever Pinterest refuses a renewal, the Pinterest page
shows the banner "Pinterest needs you: run `naturally-inked-workbench pinterest auth` on the PC", with a
copy button. Settings → **Pinterest connection** shows **Needs you**. A refused renewal also
sends one push, and no more until you sign in again. Meanwhile, the jobs that need that sign-in
wait. A pin never fails because you were signed out.

### 4. Set the shadow posting start date

In `pinterest.yaml`, set `api.sandbox_shadow.start` to the day you deploy, in US Eastern:

```yaml
api:
  sandbox_shadow:
    start: 2027-01-04
```

Settings → **Pinterest connection** then shows the last day of the 14, as "sandbox tests until
Jan 17". See [Shadow posting](#shadow-posting-and-post-now-during-trial) for what it does.

### 5. Sign Chrome in to Pinterest

During Trial, the agent still uses Claude in Chrome to upload the bulk CSV and look up
Pinterest search suggestions for `pinterest-seo`. Publish checks, Monday's read-back, and stats
go through Pinterest's API instead. Sign in to the shop's Pinterest account in that Chrome and
stay signed in. The agent never signs in or types a password. When Chrome is signed out, its
turn fails and you get a push saying so.

### 6. Check the agent can push to the Pages repo

In a terminal, run `git -C "<pages_clone>" pull --ff-only` and `git -C "<pages_clone>" push`.
Both must work without a prompt. The agent pushes with the shell's own git credentials; the
app holds no GitHub token.

### 7. Turn on Pinterest pushes

Admin → Notifications → **Pinterest pins** is on by default. It applies to every device that
has notifications on (see [Notifications on the iPhone](iphone-notifications.md)).

### The skills

The agent uses two skills from the repo: `pinterest-week` for each turn and `pinterest-seo`
for a listing with no unused wording. You don't link them into the T3 project. Each turn's
message names both `SKILL.md` files in the checkout that runs the server, and how to run
`naturally-inked-workbench` from it.

## Each week

1. At the prepare time (Saturday 9:00 by default, on the PC's clock) the app builds next
   week's shortlist and starts the week's T3 thread, "Pinterest pins · Dec 28 – Jan 3".
2. The agent adds one pin per slot and ends the build. You get "Next week's 7 pins are
   ready".
3. On the Pinterest page, approve, skip, change images, words or boards, and fill empty days.
   Until Sunday's pin posts, this week's last pins stay on show above next week's.
4. About 10 minutes after your last approval, the agent copies the images to the Pages repo
   and uploads the CSV. The pins Pinterest accepts show Scheduled.
5. Each pin posts at its slot time (8 pm US Eastern by default). The app then checks
   Pinterest for it and marks it **Posted** with its link once it appears.
6. Monday at 9:00 the app reads your boards, and fills in any link still missing from the last
   4 weeks.

Steps 5 and 6 need Pinterest connected. Until it is, the pins stay Scheduled.

A pin that isn't approved more than 3 hours before its slot doesn't post that week.

### The publish check

The agent uploads the bulk CSV in Chrome and reports which pins Pinterest accepted. Those pins
show **Scheduled**.

Pinterest's API lists a scheduled pin only once it is live. So the app looks for each pin from
its slot time: after 20 seconds, then 1, 10, 30, 60 and 120 minutes. It looks once a minute at
most, so the first look can come up to a minute late. Until the pin turns up, Pin details show
"Checking Pinterest…". When the app finds it, the pin shows **Posted** with its
**On Pinterest ↗** link. The time passing is never enough to mark a pin Posted.

A pin still missing after 2 hours shows **Didn't post** and you get a push. Pin details say
"Not on Pinterest 2 hours after its time." Tap **Check again** for one more look now. Monday's
read-back also looks for it, for 4 weeks after its slot.

The account's pin list includes the test copies the app makes in the sandbox. The app keeps
their ids and ignores them, so a copy never passes for the real pin. A pin on a board the app
hasn't seen before is confirmed only while the sandbox is signed in too, because the app has to
check that the board isn't a sandbox one. A pin the app can't tell shows **Not sure**, and Pin
details say why. When it's the sandbox that can't be read, run
`naturally-inked-workbench pinterest auth --sandbox-only`; the app then looks again.

### Pins that wait for their board

The app puts a pin only on a board it knows is yours, or on a new one you named. Boards from before
you signed in to the API are confirmed by the first read of your account, a minute or so after
`naturally-inked-workbench pinterest auth`. Until then their approved pins show **Approved, waiting**, and the
week's banner says what to do and by when. The usual reason is a sandbox that isn't signed in: run
`naturally-inked-workbench pinterest auth --sandbox-only`.

**Never name a board of your own "Sandbox · …".** The app gives that name to the test boards it
makes, and it ignores every board that has it. A pin also waits when the sandbox has a board with
the same name as yours, because the CSV has only the name to go by. The app never makes one, so
this happens only when you made it by other means. Choose another board for the pin.

### An upload that may be on Pinterest already

When the agent runs out of time without saying whether it uploaded the CSV, the week asks you:
"Upload of 2 pins on … may already be on Pinterest". Look at your scheduled pins on Pinterest, then
tap **They're scheduled there** or **None is there: upload again**. **Try again** never uploads
those pins. If only some are there, leave it: the app looks for each pin at its time.

### Shadow posting and Post now during Trial

Pinterest's sandbox is a private copy of Pinterest. Only your account sees the pins in it, and
they never count in Pin stats. Trial access can create pins only there
([ADR-0082](../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)).
A sandbox copy never changes the real pin's status or the week's counts.

**Shadow posting** runs for 14 days from `api.sandbox_shadow.start`. At each approved pin's slot
time the app also makes that pin in the sandbox, on a board named after yours: "Sandbox · Hiking
Shirts" for "Hiking Shirts". Pin details show how it went under **Sandbox test**:

- "Made", with the time, and how late it was if the app was off or signed out at the slot time.
- "Not made yet", with the reason. The app makes the copy as soon as it can, however late.
- "Failed", with Pinterest's reason. The app doesn't retry a refusal.
- "Uncertain": Pinterest didn't answer, and several pins in the sandbox could be the copy. The app
  doesn't make another.
- "Skipped" for a video. The sandbox doesn't take video.

Settings → **Pinterest connection** shows **Clean days**, "2 of 3" for example. A clean day is one
where every image pin's copy was made within 5 minutes of its slot, at the first try. It counts
once all the day's slots have passed. A late or failed copy starts the count again. A day with only
copies you made with **Post now** changes nothing. **Shadow test history**, below it, lists every
copy, also after the 14 days.

After 3 clean days, apply for [Standard access](../features/pinterest-api-20261230/standard-access.md).

**Post now** is on every Approved pin, under the image on desktop and under the status chip on
the phone. During Trial it makes a sandbox copy at once and leaves the pin Approved. The real pin
still posts from the CSV at its time. The button goes when the pin uploads, about 10 minutes
after your last approval, so press it soon after approving. It is off for videos, and while the
sandbox is signed out.

### Pin stats

Once a day the app reads the impressions, saves, pin clicks and outbound clicks of every pin
posted in the last 90 days. **Pin stats** shows the last 7, 30 or 90 days, or custom dates inside
those 90. There is no older history. Up to 31 days you get a bar a day, and past that a bar a
week. Striped **Pending** bars are days Pinterest is still counting. The days are UTC, as
Pinterest's are, so an 8 pm Eastern pin counts on the next day.

The app keeps one day's read, in memory and in `.cache/pinterest-stats.json`, and deletes it once
it is a day old
([ADR-0082](../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)).
After a restart, a file less than a day old loads at once. Without one the app reads Pinterest
again. That takes 1 to 2 minutes, and the page says "Loading Pinterest stats…". A read that fails
deletes the file, and the app goes on with it after 30 minutes.

The app makes at most 950 of the 1,000 calls a day that Trial allows. If something uses up the
part meant for stats, Pin stats says so, and the count starts again at midnight UTC.

The weekly agent never sees these numbers. Its brief gets board names and a ranking for each
listing and pin type: strong, average, weak or unknown. A listing stays unknown until 2 of its pins
in the last 90 days have numbers.

## Disconnecting

```sh
naturally-inked-workbench pinterest disconnect
```

This deletes:

- both sign-ins;
- the stats, in memory and in the cache file;
- the sandbox test records, except the ids of the sandbox pins and boards;
- the Pinterest ids and **On Pinterest ↗** links saved on pins, and the ids of your boards.

It deletes nothing on Pinterest. Your boards and live pins stay up, and so do the sandbox copies.
That is why the app keeps the sandbox ids: after you sign in again, they still tell a test copy
from a real pin. Pins in the app keep their status, board name, image and wording. The app key
stays in `.env`.

To reconnect, run `naturally-inked-workbench pinterest auth`. The app then looks for the last
90 days of pins, fills in their ids and links, and reads their stats. Until that is done, a minute
or two, Pin stats says "Loading Pinterest stats…".

## After restoring a backup

Backups leave out both sign-ins and the stats file. They include `.env`, so the app key comes
back. After you switch to a [restored workspace](restore-a-backup.md), run
`naturally-inked-workbench pinterest auth` again, both halves. The app then reads the last 90 days of stats
from Pinterest.

Backups made before the app read stats from Pinterest's API still hold the click numbers of those
weeks. The app doesn't edit old backups, so delete them if you want the numbers gone.

## What each push means

A push about one pin opens that pin's page; the others open the Pinterest page.

| Title | Text | Means |
|---|---|---|
| Pinterest | Next week's 7 pins are ready | The agent finished the build. Review the week. |
| Pinterest | 5 of 7 pins ready, 2 days to fill | The build ran past `agent.timeout_minutes`. Review what's there and fill the empty days. It says "slots" instead of "days" when some days have two pins. |
| Pinterest | 3 Pinterest pins still to review | Sunday 6 pm on the PC's clock, once, while any pin still waits for you. |
| Pinterest needs you | Run naturally-inked-workbench pinterest auth on the PC. | Pinterest refused a token refresh in production or the sandbox. Sent once, until you sign in again. |
| Didn't post | *Pin title*: Pinterest didn't take it from the upload | The agent's upload left this pin out. It is still Approved, and a later upload tries it again while its slot is more than 3 hours away. |
| Didn't post | *Pin title*: not on Pinterest 2 hours after its time | The app looked for this pin six times and didn't find it. If it turns up later, **Check again** on the pin, or Monday's read of Pinterest, marks it Posted. |
| Check a Pinterest pin | *Pin title*: The app can't tell whether it posted: a similar pin went up on … | A pin with the same words went up more than a day after this one's time. Look whether it's this one. |
| Pinterest posting needs you | The agent didn't say in time whether it uploaded 2 pins, so they may be on Pinterest already. Check your scheduled pins there, then confirm on the Pinterest page. | A post turn ran past `agent.timeout_minutes`. |
| Pinterest posting needs you | T3 Code didn't take the post turn | The app couldn't send the turn to the week's thread. Check T3 Code is running. |
| Pinterest posting needs you | *the agent's reason* | The agent couldn't finish a post turn: Chrome signed out, `pages_clone` not set, a refused git push, images the Pages site didn't serve. Fix it, then tap **Try again** on the Pinterest page, or wait: the app tries again by itself after 30 minutes. |
| Next week's Pinterest pins need you | *the agent's reason* | The agent couldn't finish the build. The week goes to review as it stands when the build times out. |
| A Pinterest remake needs you | *the agent's reason* | The agent couldn't make the new AI scene you asked for (Kittl failed its check twice, or couldn't be reached). The pin keeps its image. |
| A Pinterest remake needs you | The new AI scene didn't arrive in time. The pin keeps its image. | A remake ran past `agent.timeout_minutes`. |
