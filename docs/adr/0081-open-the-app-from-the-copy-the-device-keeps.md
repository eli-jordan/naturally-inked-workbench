# ADR-0081: Open the app from the copy the device keeps

Status: accepted. First recorded 2026-12-28.

The seller opens the app on a phone, over mobile data and Tailscale. Every page needs the app's
own code first: about 430 KB as sent, which took 2 seconds on a slow link. Releases are frequent
(15 in one fortnight), each renames every file of the build, and so each made the next opening
wait for all of it.

**Decision.** The service worker (`src/ui/public/sw.js`) keeps the app's page, scripts and
styles on the device and opens the app from them.

- **A whole version at a time.** The build writes `app-files.json`: a version and the files it
  is made of. The worker keeps each version in a cache of its own and stores the page last, so a
  cache that has the page has everything. Half a download is never opened, and the next opening
  finishes it.
- **Updated behind the page.** Opening the app answers from the newest whole version, then asks
  the server for its list and downloads only the files it lacks. **After a release the app opens
  once more in the version before it**; the seller accepted that. The version before is kept as
  well, for pages still open on it.
- **The worker updates, not the page.** A release whose page fails to start would otherwise
  never fetch its own fix.
- **Only the app's own files.** Nothing under `/api` passes through the worker: the seller's
  data is always the server's.
- **Not on the PC itself.** `localhost` and `127.0.0.1` read the files from their own disk. There
  the worker keeps nothing, and a new build shows at once.
- **Admin → App files clears it.** *Clear and download again* has the server send
  `Clear-Site-Data: "cache"`, which empties the browser's own cache, pictures included. The
  worker then drops its versions and downloads the current one, and the page reloads in it.
  Notifications stay on: neither step touches the worker's registration or its subscription.

Two changes make each download smaller. The build compresses every script and style with Brotli
at its highest level, which is too slow to do per request, and the server sends that to browsers
that take it. The libraries the app is built on go in a file apart from the app's own code, so a
release that changes no library doesn't send them again.

**Considered.**

- *Ask the server first, and use the kept copy when it doesn't answer.* It never shows an old
  version, and it waits for the network on every opening, which is the wait to remove. The app
  can do nothing without its server, so working offline is worth little.
- *Reload the page when the new version has arrived.* It would end the one stale opening by
  taking the page from under the seller's hands.
- *Keep files as pages ask for them.* It downloads less, but a page not opened since a release
  would ask for a file the server no longer has.
- *Workbox.* A build plugin and a runtime for what is about a hundred lines here.

**Consequences.** For one opening after a release, a phone may run the previous version's page
against the new server, as a page left open through a release always could. An API change that
breaks the page before it needs both forms for one release. The simulator serves no
`app-files.json`, so its pages are always its own.
