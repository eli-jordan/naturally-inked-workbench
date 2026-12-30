# ADR-0083: Keep every Pinterest posting attempt in one ledger

Status: accepted. First recorded 2026-12-30. Feature: [Pinterest architecture](../features/pinterest-architecture-20261230/technical-design.md).
Supersedes one clause of [ADR-0079](0079-build-pinterest-pin-weeks-with-an-agent-and-post-by-bulk-csv.md)
and builds on [ADR-0082](0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md).

ADR-0079 says: "When API access arrives, the posting and read-back code is rewritten; no posting
abstraction is built now." It assumed the app would have one way to post, and later another. API
access came in two steps instead, so the app now posts in three ways at once: the agent's CSV upload,
shadow copies in the sandbox, and Post now. Real posting after Standard is a fourth.

All of them have the same hard case. Pinterest's Create Pin has no idempotency key, and a CSV is
uploaded by an agent that may not report back, so the app often doesn't know whether a pin was made.
ADR-0082 has the rule for that: save who is posting the pin before anything is sent, and never send
it again blindly.

The rows that hold this are shared, but each way of posting has its own code around them. That code
chooses which Pinterest ids are already taken, which claim to delete, which lock to take first and
which copy of the pin to save. In three review rounds the matching itself held up, and the bugs were
in those choices.

**Decision.**

- **One ledger owns every attempt at posting a pin**, from before the request leaves until its
  outcome is saved. It is the only code that reads or writes `pinterest_claims`.
- **An attempt has its own id, and only that id ends it.** A late answer or a late release can't end a
  newer attempt at the same pin.
- **An attempt's copy of the pin is evidence of what was sent.** It is never written over the pin. An
  outcome is applied to the pin as it is when the outcome is saved.
- **One procedure makes and settles creates, and each way of posting is an adapter to it.** An adapter
  says where to list, which ids are taken, how to save an outcome, and whether the app may decide by
  itself that a create made nothing. The sandbox may, after two listings. The account may not: the
  seller is asked.
- **The CSV upload uses the ledger but not that procedure.** Chrome makes those pins, so there is no
  answer to wait for. Its pins are taken and released together, by the upload's id.
- **The ledger's design fixes the order of the locks** for all of the Pinterest code: making, listing
  the sandbox, the week, the sign-in's commit lock, the database.

**Alternatives considered.**

- *Keep ADR-0079's clause and rewrite at Standard.* The CSV would go sooner or later anyway. But
  the three ways run beside each other during Trial, which is when the evidence for Standard is
  collected, and the fourth would copy the same choices again.
- *Share helper functions, and leave the calls in each way of posting.* That is what the code does now.
  The helpers are right and the order they are called in is where it goes wrong.
- *One adapter interface for all three, the CSV too.* It would have looked even, but the CSV would have
  to refuse most of the methods.
- *Let each way of posting have its own table.* The rule that only one poster can hold a pin would
  then need a check across tables.

**Consequences.**

- Standard's posting is a new adapter and not a rewrite. When the CSV path goes, its adapter and its
  table go with it, and the ledger stays.
- The lock order is written down in one place, and code that calls Pinterest under the week's lock or
  the commit lock fails a test.
- Reading what the app is doing with a pin takes one more step, since a way of posting is now split
  between its adapter and the procedure.
- The other parts of ADR-0079 and all of ADR-0082 stand.
