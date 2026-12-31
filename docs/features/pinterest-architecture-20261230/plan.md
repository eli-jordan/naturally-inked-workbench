# Pinterest architecture implementation plan

Written 2026-12-30. Status: not started. This plan owns the delivery sequence:

- **[technical-design.md](technical-design.md)** is the spec: each module's interface, what it owns,
  the lock order, and every call site that changes. Read your PR's section there before you start.
- **[ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md)**
  owns the rules the refactor must keep, and
  **[ADR-0083](../../adr/0083-keep-every-pinterest-posting-attempt-in-one-ledger.md)** the posting
  ledger.
- The [Pinterest API spec](../pinterest-api-20261230/spec.md) and its
  [interactions document](../pinterest-api-20261230/interactions.md) own what the seller sees, which
  doesn't change.

The plan comes from an architecture review of the Pinterest code made on 2026-12-30. The report
isn't in the repo; the technical design's *Why* has the part of its reasoning this work rests on.

There are no mockups and no interactions document, because no screen changes. The one visible fix is
a label and a disabled button (finding 8).

## Decisions

The seller's, not to be reopened:

| Id | Decision |
|---|---|
| D1 | Build candidates 1, 2, 3, 5 and 6 of the review, as PRs 1 to 5. |
| D2 | Don't build candidate 4, the sign-in session and what a disconnect scrubs. `connection.py`, `auth_state.py`, `retention.py`, the sign-in checks in `live_stats.py` and `checks.py`, and `cli/pinterest_auth.py` change only where a call they make has moved. |
| D3 | Every rule of ADR-0082 stays: filtering by id, the `Sandbox · ` prefix with its cut to 50 characters and its code, vouching, the publish check's times, the 700, 900 and 950 call limits, the wait of 10 minutes doubling to a day, upload ids, "Not sure" and "Approved, waiting", and the clean-day rules. |
| D4 | The round-4 review findings 1, 2, 4, 5, 6 and 8 are fixed in the PR that takes over their code. Findings 3 and 7 are not. |

Delivery decisions:

| Id | Decision |
|---|---|
| P0 | Every PR is hard. Run each on `claudeAgent` `claude-opus-5-6` at medium effort, falling back to `antigravity` `gemini-4-neon` at high when its provider hits a limit, as the Pinterest API plan did. |
| P1 | Behaviour stays the same except for the findings named in a PR. A builder who finds another bug reports it and doesn't fix it. |
| P2 | Existing tests keep their rules. A test may be rewritten to go through a new interface, and then it asserts the same rule. The PR body lists each rewritten test with one line on what it still proves. Deleting a test needs the same line. |
| P3 | Tests don't write rows by hand. The exception is a row that an earlier version left behind, which goes through a named helper in `tests/support/pinterest.py`. |
| P4 | Migrations are appended to `STATE_MIGRATIONS`. No PR edits an entry that is already there. |
| P5 | Nothing calls Pinterest: `FakePinterest` stands in for both environments. Delegates never use the live workspace or a real token. |
| P6 | No PR touches deploy, the editor or the Images tab, so the e2e workflow runs once, on the top of the stack (G4). |
| P7 | A PR may change up to 2,500 lines, added and removed together, not counting `tests/`, `docs/`, `docs/openapi.json` and `src/ui/src/api/schema.ts`. One that can't fit splits at a seam the orchestrator agrees. The limit is above the API stack's 1,500 because each PR moves whole functions between files, which counts them twice. |

## The stack

The base is `fix/pinterest-review-ui` at `85943c156`, the top of the open stack #711, #712, #713,
#710. None of it is on `main`. PR 0 is this document's branch, and each later PR branches from the
one before.

| PR | Title | Branch | Difficulty | Findings |
|---|---|---|---|---|
| 0 | Plan, technical design and ADR-0083 | `docs/pinterest-architecture-0-plan` | — | — |
| 1 | One owner for whose board or pin it is | `refactor/pinterest-arch-1-identity` | hard | 2, 5 |
| 2 | One ledger for every posting attempt | `refactor/pinterest-arch-2-ledger` | hard | 4, 6, 8 |
| 3 | One state machine for a CSV upload | `refactor/pinterest-arch-3-csv-upload` | hard | 1 |
| 4 | One writer for a pin's lifecycle | `refactor/pinterest-arch-4-pin-lifecycle` | hard | — |
| 5 | One look at Pinterest per run | `refactor/pinterest-arch-5-lookup` | hard | — |

## Shared gates

| Id | Gate |
|---|---|
| G1 | `env -u ETSY_LISTINGS_ROOT PYTEST_XDIST_AUTO_NUM_WORKERS=4 uv run poe check` passes. It runs ruff, mypy, Import Linter, the complexity, dead-code and duplicate checks, pytest with coverage, and the frontend and extension gates. Only one full suite runs on the machine at a time. |
| G2 | `env -u ETSY_LISTINGS_ROOT uv run pytest -m browser -k pinterest` passes after `npm run build` in `src/ui`. `poe check` doesn't build `src/ui/dist`. |
| G3 | CI is green on the PR's final head. |
| G4 | The GitHub e2e workflow passes on the final head of PR 5 only (`gh workflow run e2e --ref refactor/pinterest-arch-5-lookup`). If it fails, bisect down the stack. |
| G5 | `git diff <base>...HEAD \| tr -cd '\r' \| wc -c` prints 0. Python writes CRLF on Windows. Don't use `grep -c $'\r'`: in Git Bash it printed 0 for a file that had one. |
| G6 | Total coverage isn't lower than on the PR's base. The PR body gives both numbers. |
| G7 | Each acceptance test marked *red first* fails on the PR's base for the reason its finding gives. The PR body has the failure line for each. A test through an interface that the base lacks is shown red through the HTTP routes or the jobs. |
| G8 | When an HTTP model or route changes, `docs/openapi.json` and `src/ui/src/api/schema.ts` are regenerated and committed. In a PR that changes neither, their diff is empty. |
| G9 | The PR is within the limit of P7. The PR body gives the count. |

Every PR also updates the *Modules* section of the
[API technical design](../pinterest-api-20261230/technical-design.md) where a name in it has moved.

## PR 1: one owner for whose board or pin it is

Technical design: *PR 1: account identity*, *Who may name a table*, *Forgetting stays one
transaction*.

Scope:

- `core/pinterest/identity.py` with `AccountIdentity`, `UploadCheck`, `AccountBoards`, `SignIns`,
  `is_reserved`, `exclude_in` and `forget_in`, as the interface gives them.
- `core/pinterest/forgetting.py`, with the identity, store and claims parts of today's
  `forget_pinterest()`. The claims part becomes a function in today's `ledger.py`.
- The identity methods and SQL leave `core/pinterest/store.py`. The rules leave
  `core/application/pinterest/inventory.py`, which keeps the listing and the changes to pins.
- The migration for `pinterest_unresolved_boards`.
- `is_sandbox_name()` in `board_names.py` ignores all whitespace and case.
- Every call site in the design's table, the simulator, and the helpers in
  `tests/support/pinterest.py`.
- `tests/test_pinterest_table_owners.py`, with the five identity tables.

Files: new `identity.py`, `forgetting.py`; changed `store.py`, `ledger.py`, `inventory.py`,
`checks.py`, `post_now.py`, `sandbox.py`, `posting.py`, `review.py`, `weeks.py`, `live_stats.py`,
`connection.py`, `board_names.py`, `model.py` (a docstring), `core/workspace/sqlite.py`, `simulator/pin_week.py`,
`cli/pinterest_auth.py`, `server/api/pinterest_review.py`.

Exit when:

- `grep -rlE "pinterest_(boards|own_boards|excluded|sandbox_boards|unresolved_boards)" src/etsy_listings --include=*.py`
  prints only `core/pinterest/identity.py` and `core/workspace/sqlite.py`, and the owner test says
  the same;
- `grep -rnE "BoardCheck|verified_boards|_OF_SANDBOX|put_own_boards" src tests` prints nothing;
- `grep -rn "is_sandbox_name" src/etsy_listings` prints only `core/clients/pinterest/` and
  `core/pinterest/identity.py`;
- **finding 2, red first**, in `tests/server/behaviour/test_pinterest_boards.py`, with production
  signed in and the sandbox not:
  - `test_a_verified_board_waits_while_an_unfamiliar_board_has_its_name`;
  - `test_a_proposed_board_waits_while_an_unfamiliar_board_has_its_name`, with "Workbench API test"
    and with a proposal that differs only in spacing and case;
  - each sends no post turn, shows "Approved, waiting" with the `--sandbox-only` command, and goes up
    once a sandbox sign-in places the board and the name is free;
- **finding 5, red first**:
  - `test_a_board_name_kept_for_the_sandbox_is_known_however_it_is_spaced`, for `Sandbox· X`,
    `SANDBOX·Test` and `sandbox · x`, through the pin edit route, `pin add` and a production listing;
  - `test_a_board_renamed_to_a_kept_name_stops_being_offered`;
- `tests/core/unit/test_pinterest_identity.py` covers each rule at the interface: told apart only by a
  sandbox listing made afterwards, vouched by name, a vouched name listed twice, a name the sandbox
  has too, a renamed board, the twin that is kept when the sandbox has two, and what a disconnect
  leaves;
- a migration test starts from the CSV days' database and finds the new table empty;
- `test_a_disconnect_drops_everything_or_nothing` makes the last step of `forget_pinterest()` raise
  and finds every table as it was;
- G1, G2, G3, G5 to G9 pass.

Must not change: the wording of any reason, the order of the two lists in `Production.boards()`, the
number of listings a run makes, or what a disconnect keeps.

## PR 2: one ledger for every posting attempt

Technical design: *PR 2: the posting ledger*. ADR-0083.

Scope:

- `core/pinterest/ledger.py`: `Attempt`, `PostingLedger`, `Listed` and the verdicts. The matching
  rules come in from `creating.py`.
- `core/application/pinterest/creating.py`: `CreateRoute`, `create()` and `settle()`.
- `SandboxCreate` in `sandbox.py`, `ProductionCreate` in `post_now.py`, and the CSV upload over the
  group calls.
- `core/application/pinterest/locks.py` holds `MAKING_LOCK` and `WEEK_LOCK`. `_READING` becomes
  `_READING_LOCK`. Functions that need one held are named `*_locked`.
- `core/pinterest/shadow_copies.py`, with the `pinterest_shadow` table.
- The migration that gives each claim an id.
- Findings 4, 6 and 8, as the design says.

Files: new `shadow_copies.py`; changed `ledger.py`, `forgetting.py`, `creating.py`, `sandbox.py`,
`post_now.py`, `shadow.py`, `posting.py`, `weeks.py`, `locks.py`, `inventory.py`, `checks.py`,
`trial.py`, `connection.py` (calls only), `remakes.py` and `seo.py` (imports of `WEEK_LOCK`),
`model.py` (`Dispatch.chosen`), `store.py`, `sqlite.py`, `server/api/pinterest_review.py`,
`AskPosted.tsx`, `weekPage.ts`.

Exit when:

- the owner test has `pinterest_claims` for `ledger.py` and `pinterest_shadow` for
  `shadow_copies.py`, and passes. `jobs.py` is allowed the second, as the timed job has the same name;
- `grep -rnE "finish_post|finish_copy|begin_upload|end_upload|claim_on" src tests` prints nothing;
- `grep -rnE "claim\.pin|attempt\.pin" src/etsy_listings` has no line that saves that pin with
  `put_pin` or moves it. The PR body lists the lines that are left and what each reads;
- `grep -rnE "\bMAKING\b|\b_READING\b" src` prints nothing, and `tests/test_lock_naming.py` passes with
  no new exception;
- no test builds a claim or an attempt except through the ledger: `grep -rnE "\b(Claim|Attempt)\(" tests`
  prints nothing. Today `test_pinterest_checks.py`, `test_pinterest_posting.py` and
  `test_pinterest_shadow.py` build four and change one;
- `tests/core/unit/test_pinterest_ledger.py` has:
  - `test_only_the_attempt_itself_ends_it`: a second attempt at the same pin survives a late release
    and a late finish of the first;
  - `test_an_outcome_keeps_what_changed_on_the_pin_meanwhile`: ids dropped by a disconnect stay
    dropped;
  - `test_a_finish_writes_nothing_when_the_attempt_has_ended`;
  - `test_a_group_takes_every_pin_or_none`;
- `test_no_call_to_pinterest_is_made_under_the_week_or_commit_lock` runs a shadow copy, a live Post now
  and a settle against a `FakePinterest` that fails the test when either lock is held;
- one test file runs the same cases against both `CreateRoute` adapters: answered, refused, no answer
  and found, no answer and several found, no answer and none found. The last ends in a second try for
  the sandbox after two listings 30 s apart, and in a question to the seller for production;
- **finding 4, red first**: `test_a_pasted_address_is_never_swapped_for_a_pin_like_it` has 101 from
  before the post and 102 pasted, and after a stats read the pin is 102 and verified. A second case
  has only 101 listed, and the pin keeps 102, unverified;
- **finding 6, red first**: `test_a_refused_pin_that_is_sent_again_counts_once` finds the week with 1
  not sure and 0 that need you, and `test_a_confirmed_upload_clears_an_earlier_refusal` finds no
  error on the scheduled pin. The second covers the seller's answer and the slot passing;
- `test_a_refused_pin_goes_up_again_after_a_wait_with_no_second_push` still passes as it is;
- **finding 8, red first**: a new `AskPosted.test.tsx` finds the field without "(optional)" and the button off
  for a posted pin until an address is typed, and both as today for an approved one;
- `test_the_seller_picks_the_confirmed_post_of_several` changes one assertion: the dispatch stays, with
  `chosen`, until the id is verified, and the seller is asked nothing more;
- a migration test gives two old claims two different ids and changes nothing else in them;
- G1, G2, G3, G5 to G9 pass.

Must not change: which failures of a copy are final, `SETTLE`, `LOOKS_APART`, `CLOCKS_APART`, the
rule that the app never repeats a production create by itself, or what a disconnect does to an open
attempt.

## PR 3: one state machine for a CSV upload

Technical design: *PR 3: the CSV upload*.

Scope:

- `core/pinterest/csv_upload.py` with `CsvUploads`, `Upload` (from `model.py`) and `Ended`.
- The migration: the table, the rows from each week's `uploads`, `legacy-…` ids, the claims that go
  with them, and `turn.upload`.
- `posting.py` keeps choosing pins, the files, the brief, T3 Code and the pushes. `weeks.py` loses its
  upload functions.
- `UploadAnswer.upload` and `UnansweredUploadView.upload` become `str`.
- Finding 1.

Files: new `csv_upload.py`; changed `model.py`, `ledger.py`, `locks.py`, `posting.py`, `weeks.py`,
`store.py`, `sqlite.py`, `server/api/pinterest_review.py`, `docs/openapi.json`, `schema.ts`, and
`PostingAlerts.tsx` if the type needs it.

Exit when:

- the owner test has `pinterest_uploads` for `csv_upload.py`, and passes;
- `grep -rnE "\.uploads\b|sending_upload|open_upload|fail_post|\bunanswered_at\b" src/etsy_listings/core/pinterest src/etsy_listings/core/application/pinterest src/etsy_listings/server/api/pinterest*.py`
  prints nothing;
- `tests/core/unit/test_pinterest_csv_upload.py` has a case for every row of the design's state table,
  and one for each event that the state refuses;
- **finding 1, red first**, in `test_pinterest_posting.py`:
  - `test_confirming_an_older_upload_leaves_the_running_one_s_time_limit`: A is unanswered, B runs, the
    seller confirms A, and B's deadline then leaves B waiting for an answer;
  - `test_late_word_of_an_older_upload_leaves_a_later_turn_alone`: after that, C runs, B's late success
    schedules B's pins, and C's turn stands;
- `test_an_upload_from_before_uploads_had_ids_is_still_answered` starts from a migrated database, not a
  hand-made row, for a named and an unnamed callback;
- migration tests start from the CSV days' database, for a week with an uploaded, an unanswered and a
  running upload, all without ids;
- `test_an_upload_s_id_is_never_used_again` and both `test_a_late_…_leaves_a_later_…_alone` tests keep
  their assertions;
- G1, G2, G3, G5 to G9 pass.

Must not change: the brief's text, the CSV, the callbacks' refusals, `LEAD`, `DEBOUNCE`, `RETRY_AFTER`
or the pushes.

## PR 4: one writer for a pin's lifecycle

Technical design: *PR 4: the pin lifecycle*.

Scope:

- `core/pinterest/lifecycle.py`: the moves, `shown()`, `may_edit()`, `counts_as_pinned()` and
  `may_turn_up()`. `_MOVES` and `moved()` leave `model.py`.
- Every writer in the design's table goes through a move.
- `ReviewPin.state`, `why` and `due_at` replace `posting`. The page reads them and its own versions go.
- `tests/test_pinterest_pin_writer.py`.

Files: new `lifecycle.py`; changed `model.py`, `store.py`, `checks.py`, `post_now.py`, `posting.py`,
`csv_upload.py`, `inventory.py`, `connection.py` (calls only), `review.py`, `remakes.py`, `weeks.py`,
`server/api/pinterest_review.py`, `docs/openapi.json`, `schema.ts`, and in
`src/ui/src/pages/pinterest/` `week.ts`, `weekPage.ts`, `weekActions.ts`, `pieces.tsx` and the
components that read `posting`.

Exit when:

- the pin writer test passes, and a planted write in another module makes it fail;
- `grep -rnE "\b(notFound|didntPost|pinDue|UPLOAD_LEAD_MS)\b" src/ui/src` prints nothing, and
  `grep -rnE "posting\??\.state" src/ui/src/pages/pinterest` prints nothing;
- `tests/core/unit/test_pinterest_lifecycle.py` has every legal move and refuses every other, has each
  `PinState` once, and has the precedence cases: uncertain over held, held over didn't post, and a
  sent pin with an old refusal;
- `test_what_was_saved_from_the_sandbox_by_mistake_is_undone` keeps its assertions, with the pin
  going back through `unlinked()`;
- the chip and the note for each state are pinned by the existing Vitest cases in `Posting.test.tsx`,
  with only their fixtures changed. "Checking Pinterest…" still appears when the slot passes with no
  new read;
- screenshots of the week on desktop and phone, from the simulator on the PR's base and on its head,
  show no difference. They are in the PR body;
- G1, G2, G3, G5 to G9 pass.

Must not change: how anything looks, the poll times, or which pins keep a listing out of the shortlist
(`counts_as_pinned()` is `scheduled` or `posted`).

## PR 5: one look at Pinterest per run

Technical design: *PR 5: one lookup*.

Scope:

- `core/application/pinterest/lookup.py`: `Lookup` and `Snapshot`. `core/pinterest/matching.py`:
  `Sought`, the match types and the one matcher.
- `Pin.look_again` replaces `Pin.unsure` and `inventory_state`'s `looks`, with its migration.
- Each job run and each request makes one `Lookup` and hands it on. The routes of PR 2 take it.
- `checks.py` and the ledger lose their matchers, and `Production` goes.

Files: new `lookup.py` and `matching.py`; changed `model.py`, `inventory_state.py`,
`lifecycle.py`, `ledger.py`, `creating.py`, `inventory.py`, `checks.py`, `sandbox.py`, `shadow.py`, `post_now.py`, `live_stats.py`,
`jobs.py`, `sqlite.py`, `server/api/pinterest_review.py`, `docs/openapi.json`, `schema.ts`.

Exit when:

- tests count the calls of `FakePinterest`, for each environment:
  - `test_a_shadow_run_lists_the_sandbox_once`: an unanswered copy to settle and five copies due make
    one listing of its pins and one of its boards. The next run lists it again, as ADR-0082 asks
    after a create;
  - `test_a_turns_run_lists_the_account_once`: an unanswered live post, a publish check and Monday's
    read-back in one run make one listing of its pins and one of its boards;
  - `test_a_board_met_after_the_sandbox_was_read_has_it_read_again`: the one case of two;
- tests hold the rules of the design:
  - `test_the_account_is_listed_before_the_sandbox`: a board made between the two lists isn't taken for
    the account's;
  - `test_a_look_begun_before_a_check_was_due_doesn_t_count`;
  - `test_two_looks_in_one_run_are_one_look`: a copy isn't repeated on the word of one listing;
  - `test_a_copy_made_meanwhile_has_the_sandbox_listed_again`;
  - `test_a_snapshot_saves_nothing_after_its_sign_in_ended`;
  - `test_a_pin_waits_on_one_clock`: a scheduled pin nobody can tell is looked for after waits
    of 10, 20 and 40 minutes by whichever job is due, and no more often;
- each publish check in `test_pinterest_checks.py` still happens at slot + 20 s, 1, 10, 30, 60 and 120
  minutes, and those tests change only where they read `unsure`;
- `grep -rnE "LinkLook|\.unsure\b|\b_Listing\b|may_have_made|class Production\b" src/etsy_listings/core/pinterest src/etsy_listings/core/application/pinterest`
  prints nothing;
- a migration test keeps an `unsure` pin's reason, count and time, and finds no `looks` in the
  inventory record;
- after a disconnect, no `look_again` in `pinterest_pins` has a production pin id in it, and the
  inventory record has no `looks`;
- G1 to G9 pass, with G4 on this PR's head.

Must not change: the call limits, the order of the steps in a run, shadow posting as a job of its own,
or the clean-day rules.

## Left for the seller

Two findings of the round-4 review are about what a disconnect keeps, which D2 leaves out:

- **Finding 3.** The seller makes a copy with Post now, disconnects, and signs in again before the
  pin's slot. The app then makes a second copy by itself and counts the day as clean. A false clean
  day is evidence for Standard, so decide this one before applying.
- **Finding 7.** A disconnect leaves production pin ids in the `looks` list of `inventory_state`, which
  is backed up. PR 5 removes that list for its own reasons. Whether anything else stays hasn't been
  checked.

Three more came up while this plan was written:

- **A listing can be picked twice.** `counts_as_pinned()` doesn't count an approved pin that is being
  uploaded or held, so the next week's shortlist can take its listing again.
- **`etsy-listings pinterest auth` raises the sign-in number without the commit lock.** A save under
  way at that moment can pass its check and commit under the old sign-in.
- **A disconnect forgets the boards that were never told apart.** A pin proposing a board with one of
  their names can go up before the next sign-in, as it can today.

## Follow-ups

- Going live after Standard ([#715](https://github.com/eli-jordan/naturally-inked-workbench/issues/715)):
  one PR switches live posting to the production API, and removes the sandbox token, shadow posting
  and the CSV path, as ADR-0082 says. `csv_upload.py`, its table and the publish check go with the CSV
  path. The issue also lists the ids in `pinterest_excluded`. ADR-0082 keeps them after Standard, as
  the production lists go on having the sandbox's boards and pins, so that PR keeps them or amends
  the ADR.
- Candidate 4 of the review, if the seller wants it after findings 3 and 7.
