# ADR-0009: Keep writes synchronous and sequential

Status: accepted.

Keep the core synchronous and execute apply stages strictly in order. Remote ids and successful writes must be available to the next stage, and concurrent writes would complicate recovery from partial failure. The original decision allowed bounded fan-out for read-only live fetches; the current planner walks stages sequentially because progress and dependencies follow pipeline order. The remote reads a plan needs, one Etsy listing and one Printify product per listing, are independent, so a run starts them on a few threads ahead of the walk; the stages still run in order and wait for their own.

First recorded 2026-09-03 in [commit 3959ee0](https://github.com/eli-jordan/etsy-listing-automation/commit/3959ee0c08172195bc726d81d2c98ed4a4f4efef).

## Amendment (2026-12-28): up to three listings wait on Printify together

A publish returns at once and Printify then takes some 20 seconds to make the Etsy
listing. In a live deploy of six listings the engine slept through 132 of its 694
seconds, one listing after another. A stage may now answer that the other side is
still working, and the engine starts the next listing before it comes back to wait.

- At most three listings are open at a time (the owner's limit, 2026-12-28). The
  next three start when all of those have ended, so a deploy that dies leaves at
  most three listings part-way, each with its own lockfile saying how far it got.
- It is still one thread and one write at a time. Only the other side's work
  overlaps, never two requests of ours. Each listing's stages keep their order.
- One listing's failure leaves the others in its group running. A defect ends the
  run as before, and marks every listing that was still waiting incomplete.
- A stop starts no further listing. Those already published are waited for first,
  so their Etsy ids are recorded.

## Amendment (2026-12-28): a listing's images still upload one at a time

Uploading 109 images took 270 of that deploy's 694 seconds, so two at a time was
built and tried against the real API. Etsy refused the second with `409`: "The
Listing with listing_id ... is being edited by another process". It locks a listing
while it takes an image, so one listing's uploads cannot overlap.

What stays from it: each image's Etsy id and content hash reach the lockfile as it
lands, so an apply that dies part-way sends only the images that are missing.
