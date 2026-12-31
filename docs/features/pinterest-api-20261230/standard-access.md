# Applying for Standard access

Status: written 2026-12-30. Pinterest grants Standard access after reviewing the app and a demo
video. The seller applies once shadow posting has run **3 clean days** ([spec](spec.md),
*Standard access*). Going live after approval is a code change in a later PR
([plan](plan.md), *Follow-ups*).

## Checklist

Before applying:

- [ ] PR 8's check is recorded: `naturally-inked-workbench pinterest auth` connected both production and the
      sandbox on the live workspace.
- [ ] Settings show **Clean days** "3 of 3" under Pinterest connection. A late copy starts the
      count again; **Shadow test history** there says which.
- [ ] At least one pin with a new board went through: its board, `Sandbox · <board>`, was made in
      the sandbox first.
- [ ] **Post now** made a sandbox pin from the desktop week and from the phone.
- [ ] Stats loaded after a restart ("Loading Pinterest stats…", then numbers), and the cache file
      was gone the next day before the new read.
- [ ] `naturally-inked-workbench pinterest disconnect` deleted both tokens and the stats, emptied the sandbox
      records down to their ids, cleared the pins' Pinterest ids and links, and `auth` connected
      again; afterwards no sandbox copy was taken for a live pin.
- [ ] Every live pin of those days went Posted through the publish check, and no sandbox pin was
      taken for a live one.
- [ ] Every sandbox pin carries `AI_MODIFIED`, and model shots also `SYNTHETIC_PERFORMER`.
- [ ] The day's call count stayed under 200 (`KV_PINTEREST_CALLS`), sign-ins and repeated requests
      included. The app stops itself at 950.
- [ ] The app page on developers.pinterest.com still lists the redirect URI
      `http://localhost:8518/pinterest/callback`, and the website and privacy policy links work.

In the request:

- **What the app does:** a seller's own tool that prepares a week of pins for their Etsy shop's
  listings. The seller approves every pin one by one; nothing posts without that. Each pin links
  to the seller's own listing.
- **Who uses it:** one business account, the seller's own. No other users.
- **Data:** stats are read daily for the seller's own pins, held in memory and in a cache file
  for at most a day, and never shared. Tokens stay on the seller's PC, outside backups.
- **AI:** every pin is labelled AI-modified, and pins with a model also synthetic performer.
- **The demo video** (below).

## Demo video script

Record the screen at 1440 × 900 with the terminal and the browser side by side. About 3 minutes.
No narration needed; captions name each step. Use the live workspace on the day, with a pin week
that has an approved pin. During Trial, **Post now** makes the pin in the sandbox, so the profile
shown is the sandbox view while signed in; say so in a caption.

1. **Connect.** In the terminal, run `naturally-inked-workbench pinterest auth`. The browser opens
   Pinterest's consent screen for "Naturally Inked Workbench" with the scopes listed. Accept it. The terminal prints "Connected to Pinterest as …". (Caption: "The seller
   connects their own Pinterest business account. The sign-in stays on their PC.") Repeat for
   the sandbox half when the command opens the page again.
2. **The week.** Open the app's Pinterest page: next week's pins in a list, each with its image,
   title, reason and board. (Caption: "The app prepares next week's pins for the seller's own
   Etsy listings.")
3. **Review a pin.** Select a pin, open **Details**: why it was picked, the title and
   description, the board, the time, the AI label. (Caption: "Every pin is reviewed by the
   seller.")
4. **Approve.** Click **Approve**. The status changes to Approved. (Caption: "Nothing is posted
   unless the seller approves it, one pin at a time.")
5. **Post now.** Click **Post now** on the approved pin. The line under it says "Sandbox test
   made …". (Caption: "The app creates the pin through the API, with the seller's chosen board,
   link and AI label.")
6. **On the profile.** Switch to pinterest.com signed in, open the board and the new pin: image,
   title, description, link to the Etsy listing, AI label. (Caption: "During Trial the pin is in
   the sandbox, visible only to the seller.")
7. **Pin stats.** Back in the app, open **Pin stats**: last 30 days, the four tiles, daily bars,
   the pending days, clicks per pin. (Caption: "Stats for the seller's own pins, read daily and
   kept for at most a day.")
8. **Disconnect** (optional). Run `naturally-inked-workbench pinterest disconnect`; the Pinterest page shows
   "Pinterest needs you". (Caption: "Disconnecting deletes the sign-in, the stats and the saved pin links.")

## After approval

Don't change a setting: the switch to production is the follow-up PR in the [plan](plan.md).
Until it merges and deploys, the CSV keeps posting.
