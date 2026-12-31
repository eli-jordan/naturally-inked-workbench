# Pinterest API interactions

Status: written 2026-12-30, not built. This document records how the Pinterest page changes when
the app talks to Pinterest's API: **Post now**, stats that load, stats limited to the last 90
days, the state where Pinterest needs a new sign-in, and where the sandbox tests show. The
[spec](spec.md) owns what the feature does and the [technical design](technical-design.md) owns
the API; where this document disagrees with the spec, the spec wins and this document is
corrected. Everything not named here stays as the
[weekly pins interactions](../pinterest-pins-20261220/interactions.md) describe it.

## The mockup

The mockup is the marver scene `src/ui/design/scenes/pinterest-api/` on the branch
`prototype/pinterest-api-mockups`, which never merges. Its frames copy the markup and class names
of today's Pinterest page (`src/ui/src/pages/pinterest/`) with fixture data, so the screenshots
look like the real page with the changes drawn in. Screenshots are in [mockups/](mockups/):

| Screenshot | Shows |
|---|---|
| [desktop-01-post-now](mockups/desktop-01-post-now.png) | An approved pin in the panel with **Post now** during Trial, and the sandbox test line |
| [desktop-02-post-now-confirm](mockups/desktop-02-post-now-confirm.png) | The confirm step **Post now** gets after Standard access (a later PR) |
| [desktop-03-stats-loading](mockups/desktop-03-stats-loading.png) | Pin stats while the app reads Pinterest: "Loading Pinterest stats…" |
| [desktop-04-stats-90-days](mockups/desktop-04-stats-90-days.png) | Pin stats with the range menu open (last 90 days at most) and pending days |
| [desktop-05-needs-auth](mockups/desktop-05-needs-auth.png) | The page when Pinterest needs a new sign-in |
| [desktop-06-settings-connection](mockups/desktop-06-settings-connection.png) | Settings with the new **Pinterest connection** section |
| [phone-01-pin-page-post-now](mockups/phone-01-pin-page-post-now.png) | An approved pin's page on a phone with **Post now** |
| [phone-02-stats-90-days](mockups/phone-02-stats-90-days.png) | Pin stats on a phone, last 30 days, with pending days |
| [phone-03-needs-auth](mockups/phone-03-needs-auth.png) | The phone page when Pinterest needs a new sign-in |

To click through it, check out the branch and run `npx marver dev` in `src/ui`. Pins, listings,
dates and numbers are fixtures.

## What to copy and what not to

- **Copy** the markup of `PostNow` (with its sandbox test line), `ConnectionAlert`,
  `ConnectionSection`, `RangeMenu` and `DailyChart` (pending bars and legend) from the scene's
  `_parts.tsx` and `_api.css`, rewired to the API.
- **Don't copy** the fixtures, the frame harnesses or anything that redraws today's page: the
  real components already exist.

## Post now

**Where.** On every **approved** pin:

- **Desktop:** in the panel, under the picture, where Skip and Approve sit while a pin waits
  (`PinPaneActions`). A secondary button **Post now**.
- **Phone:** on the pin's page, directly under the status chip and above the details. A
  full-width secondary button **Post now**. Skip and Approve stay in the bottom bar as today.

Pins in any other status show no **Post now**.

![Post now on desktop](mockups/desktop-01-post-now.png)

**During Trial** (now):

- Under the button, a `.hint`: "Trial: makes a private test copy in Pinterest's sandbox. The real
  pin still posts Mon Dec 28, 8:00 pm ET."
- Pressing it disables the button and shows "Posting…" with a spinner in the button. The pin's
  status does not change.
- When the sandbox answers, the **sandbox test line** under the hint says "Sandbox test made
  8:14 pm" (today) or "Sandbox test made Dec 30, 8:14 pm". The button comes back; pressing it
  again makes another test copy.
- When the sandbox refuses: `<ErrorText>` under the button with Pinterest's reason ("The sandbox
  refused it: board name too long"). The button comes back.
- **A video pin**: the button is disabled with the hint "Videos can't be tested in the sandbox."
- **Not connected**: the button is disabled with the hint "Connect Pinterest first: run
  `naturally-inked-workbench pinterest auth`.", or, when only the sandbox sign-in is missing or refused, "Sign in
  to Pinterest's sandbox first: run `naturally-inked-workbench pinterest auth --sandbox-only`."

**After Standard access** (a later PR, drawn now so the component is built for it):

![Post now confirm](mockups/desktop-02-post-now-confirm.png)

- The hint goes. Pressing **Post now** opens the app's `ConfirmDialog`
  (`components/ConfirmDialog.tsx`): title "Post this pin
  now?", body "It goes on Pinterest at once, on the board Programmer Shirts, and won't post again
  Mon Dec 28 at 8:00 pm ET.", buttons **Cancel** and **Post now**.
- When Pinterest doesn't answer and the app can't find the pin there, or finds more than one it
  could be, the pin is locked and the note under its status says so: "Pinterest didn't answer when
  this was posted, and the app can't find it there. Look on Pinterest." with **It's on Pinterest**
  and **It isn't there**. The app never posts it again by itself.
- After it posts, the pin's status is **Posted · Wed Dec 30**, its slot is shown as "Posted early"
  and **On Pinterest ↗** links to the pin. The slot stays filled; nothing else moves into it.

## Sandbox tests: where they show

Sandbox pins are not pins of the week. They never appear in the week list, the counts ("0 of 7
approved"), the statuses, Pin stats or the Dashboard card.

The only place they show is the **sandbox test line** in Pin details, as a fact row under
**Posts**, while the shadow window is open or after **Post now**:

- **Sandbox test**: "Made Dec 30, 8:14 pm" for the latest copy, shadow or Post now;
- "Made Dec 31, 9:02 am, 13 h late" for a shadow copy the app caught up on;
- or "Failed Dec 30, 8:00 pm: <reason>";
- or "Uncertain Dec 30, 8:00 pm: <why the app can't tell>";
- or "Not made yet: <reason>" for a copy whose time has come without one;
- or "Skipped: videos can't go in the sandbox".

No link: a sandbox pin is visible only to the account that made it, and the seller checks it on
pinterest.com signed in. Once the shadow window has ended and no Post now was pressed, the row
stays only for a copy that was late, failed, is uncertain or isn't made yet.

## Pinterest needs you

When a refresh of either token fails, or before the first `naturally-inked-workbench pinterest auth`, every
tab of the Pinterest page shows one banner under the tabs (`<Alert tone="danger">`, or `info`
before the first sign-in):

![Needs auth](mockups/desktop-05-needs-auth.png)

- Text: "Pinterest needs you: run `naturally-inked-workbench pinterest auth` on the PC." and a second line:
  "Until then an approved pin waits if the app hasn't confirmed its board, and the app can't check
  that pins posted, read Monday's links or load stats." With the sandbox missing too it ends "…, or
  make test copies."
- When only the sandbox needs a sign-in, the command is `naturally-inked-workbench pinterest auth
  --sandbox-only` and the second line "Until then the app can't make test copies in Pinterest's
  sandbox, and an approved pin waits if the app hasn't confirmed its board. Checks and stats still
  work."
- The command is in `<code>` with a small copy button (an `IconButton` that writes it to the
  clipboard).
- No button to sign in from the page: connecting is CLI only.
- The banner goes on the next page load after a successful sign-in.

The same text goes out once as a push ("Pinterest needs you", body "Run naturally-inked-workbench pinterest
auth on the PC.", or with `--sandbox-only`), opening `/pinterest`. Before the first
sign-in it goes out only once the app key is stored.

On the phone the banner sits under the tabs the same way, wrapped:

![Needs auth on a phone](mockups/phone-03-needs-auth.png)

## Pin stats

![Pin stats](mockups/desktop-04-stats-90-days.png)

**The range menu** offers **Last 7 days**, **Last 30 days** (the default), **Last 90 days** and
**Custom dates…**, each labelled with the dates it covers. Custom dates' pickers allow only days
from 89 days ago to today. **Last month**, **Last 3 months** and **Last year** go.

**The tiles** stay: **Pins**, **Impressions**, **Outbound clicks**, **Saves**.

**The chart** draws outbound clicks by type as **daily** bars for ranges up to 31 days, and
**weekly** bars for longer ones. The note "Weekly until Pinterest's API is connected" goes.

**Pending days.** Pinterest still counts the last few days (it marks them processing). Their bars
are drawn pale and hatched with a legend entry "Pending", and a `.hint` under the tiles says
"Includes 3 days Pinterest is still counting." Days Pinterest answered with an estimate keep their
usual bars and get a line of their own: "Includes 1 day Pinterest has only estimated." The dates
offered and drawn are UTC days, as Pinterest's are.

**Why auto-adjust moved** (Settings, *What to pin* and *Pin types*). The numbers behind it aren't
saved, so the line depends on what the app holds when Settings opens:

| When | The line says |
|---|---|
| The app has the numbers | "Seasonal pins earned 3× the clicks of best sellers in 8 weeks" |
| It has none | "Set from the outbound clicks on the last 8 weeks' pins" |
| Too few clicks to move | "Fewer than 20 outbound clicks in 8 weeks, which is too few to move anything" |
| No clicks on pins that count for this one | "None of the clicks in 8 weeks were on pins that count here, so it stays" |

**Clicks per pin**, the inset, stays, each pin led by its type's colour from the chart's legend.

**Loading.** While the app reads Pinterest (after a restart with no fresh cache, about 1–2
minutes), the range menu shows and the tiles, chart and inset are replaced by
`<LoadingLine>Loading Pinterest stats…</LoadingLine>`. The page polls and fills in when the read
ends.

![Loading](mockups/desktop-03-stats-loading.png)

**Other states:**

| State | Shows |
|---|---|
| Not connected or needs auth, no numbers in memory | The banner above, and `<EmptyState>`: "Stats load once Pinterest is connected." |
| No pin posted in the last 90 days | `<EmptyState>`: "No pins posted in the last 90 days." |
| The read failed and nothing is in memory | `<ErrorText>`: "Couldn't load Pinterest stats: <reason>. The app tries again in 30 minutes." |

On a phone the tab is the same, stacked, with weekly bars from 31 days up as on desktop:

![Pin stats on a phone](mockups/phone-02-stats-90-days.png)

## Pin details: stats

Once posted, a pin's details show **Impressions**, **Saves**, **Pin clicks** and **Outbound
clicks** for the last 90 days (or since it was posted), from memory. While stats load the row
says "Loading Pinterest stats…". A pin posted more than 90 days ago says "Stats only go back 90
days." **On Pinterest ↗** now arrives within minutes of the pin's time, when the publish check
finds it, not the next Monday, so "Link arrives with Monday's read-back" goes.

## Scheduled, then Posted

The status chip and Pin details follow the publish check:

| State | Shows |
|---|---|
| Accepted by the upload, before its time | "Scheduled · Thu Dec 31", as today |
| Its time has passed, not found yet (up to 2 hours) | "Scheduled · Thu Dec 31", and in details a `.hint` under the status: "Checking Pinterest…", or "Waiting for you to sign in to Pinterest." while production's sign-in is missing or refused |
| Found | "Posted · Thu Dec 31" with **On Pinterest ↗** |
| Not found 2 hours after its time | Status "Didn't post", the reason under it: "Not on Pinterest 2 hours after its time.", and **Check again** (one more check now; while it runs the button reads "Checking…" with `aria-busy`). The week's needs-you count includes it, and the push "Didn't post" opens this pin |
| Check again doesn't find it | The same, with "Still not on Pinterest at 9:14 pm." under the reason |
| Pinterest takes no calls for now | The same with **Check again** off and "Pinterest is busy. Check again after 3:12 pm." **Post now** does the same |
| A pin like it is there, but the app can't tell whether it's this one | Status **Not sure**, never "Didn't post", with the reason ("The app can't tell whether it posted: …") and **Check again**; still so after it: "Still not sure at 9:14 pm." The week's heading counts it apart: "1 not sure". No push, and the app looks again by itself |
| A similar pin was made more than a day late | The same, and the reason names that pin's day and asks the seller to check whether it's this one. The push "Check a Pinterest pin" goes once |
| Approved, but its board isn't confirmed as the account's | Status **Approved, waiting**, with why and what to run |
| The post turn is uploading it | Locked: the edit controls, Undo and Remove are off, with "It's being uploaded to Pinterest" |
| The upload never answered | Status **Not sure**, locked with "It may be on Pinterest already" until the seller answers in the week's banner (below), or its time comes and the check finds it |

This is today's "Failed" row from the weekly pins interactions with **Check again** instead of
**Try again**: the pin was uploaded, so sending it again would risk a duplicate. A pin the
Monday read-back finds later moves to Posted and the reason goes.

An open page follows by itself: it reads the weeks again at the next pin's time, then every 30
seconds while the app looks, and at least hourly. The week's counts change with the pin a button
answered with.

**A notification's link**, `/pinterest/pin/<id>`, opens the pin's page on a phone. On a desktop it
selects the pin's slot, unfolds the earlier pins when it is among them and scrolls it into view;
opening another one, or the same one again, does it again. A pin no week on show has leaves the
usual selection, under "That pin isn't here any more: its week is over, or it was removed."

### Uploads nobody answered for

Each has its own `warn` alert above the week's list, beside any other: "Upload of 2 pins on Mon Dec
28 at 3:05 pm ET may already be on Pinterest: check your scheduled pins, then confirm.", the pins'
titles, and two buttons, **They're scheduled there** and **None is there: upload again**. A line
under them says to leave it when only some are there, as the app looks for each pin at its time. It
stays until the seller answers; **Try again** on another turn's failure doesn't touch it.

### Pins held for their board

A `warn` alert for each reason: "**1 approved pin can't go up yet**", why, what to run ("The app
can't tell whether the board Trail Shirts is yours or the sandbox's. Run naturally-inked-workbench pinterest
auth --sandbox-only on the PC."), and "Pinterest needs the upload by Thu Dec 31 at 5:00 pm ET."

Two reasons ask for another board instead of a command:

- The sandbox has a board of that name, which the app itself never makes: "Pinterest's sandbox has a
  board named Trail Shirts too, so the pin could go up on the wrong one. Choose another board."
- The name is one of the app's test boards: "Sandbox · Trail Shirts can't be used: names that start
  with Sandbox · are for the app's test boards. Choose another board." The board picker never lists
  such a board, and typing one as a new board is refused with the same words.

### A live post without an answer

After Standard. Pin details ask whether it is on Pinterest: **It's on Pinterest**, with a field for
the pin's address (optional), or **It isn't there**. When several pins there could be it, each is
listed with its time, a link and **It's this one**.

## Settings: Pinterest connection

![Settings connection](mockups/desktop-06-settings-connection.png)

A fourth section at the top of Settings, read only:

- **Account**: "Connected" or "Needs you" (with the command);
- **Access**: "Trial: pins post by bulk CSV; sandbox tests until Jan 13" (the shadow window's
  last day), or after Standard "Standard";
- **Clean days**: "2 of 3", once the first copy is due. When the latest day added nothing it says
  why: "0 of 3 · Dec 29: A copy was late or failed", or "1 of 3 · Dec 29: No automatic copies that
  day" when only Post now made any. Gone after Standard;
- **Next call**, only while the app waits: "Waiting until 3:12 pm before it calls Pinterest again";
- **Stats**: "Read today at 6:02 am · 87 pins" or "Loading…";
- **Shadow test history**, folded away under the facts: every copy the trial has owed so far, the
  latest first, each with its pin's title, its time and how it went ("Made on time", "Made 3 h late:
  <reason>", "Uncertain: <reason>");
- a `.hint`: "Disconnect with `naturally-inked-workbench pinterest disconnect`. It deletes the sign-in, the
  stats and the pins' Pinterest links."

## Removed

- **Daily bars are not offered** and **Weekly until Pinterest's API is connected**: daily bars
  are back.
- **Stats arrive after Monday's first read-back**: stats come from the daily read.
- **Last month**, **Last 3 months**, **Last year** in the range menu.
- **Link arrives with Monday's read-back**.

## Accessibility

- **Post now** is a real button; while posting it has `aria-busy` and its label stays "Post now"
  for screen readers with the visible "Posting…".
- Pending bars carry the word "Pending" in their tooltip and the legend, not only the hatching.
- The banner is an `Alert`, so it is announced.
