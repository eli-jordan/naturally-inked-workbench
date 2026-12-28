# ADR-0009: Keep writes synchronous and sequential

Status: accepted.

Keep the core synchronous and execute apply stages strictly in order. Remote ids and successful writes must be available to the next stage, and concurrent writes would complicate recovery from partial failure. The original decision allowed bounded fan-out for read-only live fetches; the current planner walks stages sequentially because progress and dependencies follow pipeline order. The remote reads a plan needs, one Etsy listing and one Printify product per listing, are independent, so a run starts them on a few threads ahead of the walk; the stages still run in order and wait for their own.

First recorded 2026-09-03 in [commit 3959ee0](https://github.com/eli-jordan/etsy-listing-automation/commit/3959ee0c08172195bc726d81d2c98ed4a4f4efef).
