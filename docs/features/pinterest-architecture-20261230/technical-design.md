# Pinterest architecture technical design

Status: written 2026-12-30 against `fix/pinterest-review-ui` at `85943c156`. This document is the
spec for the refactor: it owns each module's interface, what the module owns and hides, and what
its callers stop doing. The [plan](plan.md) owns the delivery order and the exit conditions.

What the Pinterest feature does is unchanged, and stays with the
[Pinterest API spec](../pinterest-api-20261230/spec.md), its
[technical design](../pinterest-api-20261230/technical-design.md) and
[ADR-0082](../../adr/0082-talk-to-pinterest-through-the-api-with-sandbox-shadow-posting-on-trial.md).
[ADR-0083](../../adr/0083-keep-every-pinterest-posting-attempt-in-one-ledger.md) records the one
decision here that reverses an earlier one. `CONTEXT.md` has the words this document uses.

Paths under `src/etsy_listings/` are written from there: `core/pinterest/store.py`.

## Why

An architecture review of the code on 2026-12-30 found that most of the bugs from the first three
review rounds came back to the same few questions being answered in several places. It named the
questions that have no single owner, and the seller chose five of its candidates:

| Question | Where it is answered today | PR |
|---|---|---|
| Whose is this board or pin? | About 12 places, each with its own rule | 1 |
| Who is posting this pin, and how did it go? | The ledger keeps the rows, but each caller chooses which ids are taken, which claim to delete and which copy of the pin to save | 2 |
| What became of this CSV upload? | About 15 functions in `posting.py`, `weeks.py`, `ledger.py` and `locks.py`, with "unanswered" saved twice | 3 |
| What state is this pin in? | About 8 fields written from 6 modules, put together in `pinterest_review.py` and worked out again in `week.ts` | 4 |
| Does Pinterest have this pin? | Two matchers and two backoff records, with up to 5 full sandbox listings in one shadow run | 5 |

The matchers and the rows are already tested. The bugs are in how callers use them, so each module
below takes the calling order inside.

**Not in this refactor.** The review's fourth candidate, the sign-in session and what a disconnect
scrubs, was not chosen. `core/application/pinterest/connection.py`, `core/pinterest/auth_state.py`,
`core/pinterest/retention.py`, the sign-in number checks in `live_stats.py` and `checks.py`, and
`cli/pinterest_auth.py` keep their structure. They change only where a call they make has moved.

## The modules at a glance

| Module | File | Owns | Never does |
|---|---|---|---|
| Account identity | `core/pinterest/identity.py` | `pinterest_boards`, `pinterest_own_boards`, `pinterest_excluded`, `pinterest_sandbox_boards`, `pinterest_unresolved_boards` | Call Pinterest, change a pin |
| Posting ledger | `core/pinterest/ledger.py`, driven by `core/application/pinterest/creating.py` | `pinterest_claims`, the lock order | Know a route's own rules |
| CSV upload | `core/pinterest/csv_upload.py` | `pinterest_uploads`, the week's post turn | Write files, call T3 Code, push |
| Pin lifecycle | `core/pinterest/lifecycle.py` | A pin's status and link fields | Touch the database |
| Lookup | `core/application/pinterest/lookup.py` | One listing per environment for each run, matching, the look-again record | Decide what a match means for the pin |

Dependencies point one way. `lifecycle` and `identity` depend only on `model.py`, the database and
`core/clients/pinterest`. `ledger` depends on `store.py`, `identity` and `lifecycle`. `csv_upload`
depends on `ledger`. None of the four imports `core/application/pinterest/connection.py`, because
`connection.py` imports `trial.py`, the ledger and the store: an import back would be a cycle.
That is why these modules take listings and sign-in states as arguments.

### Who may name a table

One test holds the ownership for all five PRs: `tests/test_pinterest_table_owners.py`. It has a map
from table name to the one module under `src/etsy_listings/` that may contain that name.
`core/workspace/sqlite.py`, which creates the tables, is always allowed. Docstrings count too, so
`Pin.new_board` in `model.py` says "the account's boards" instead of the table's name. PR 1 adds
the test with the identity tables, and PRs 2 and 3 add theirs. An Import Linter contract can't do
this job, as many modules may import `AccountIdentity` and none of them may write its tables.

### Forgetting stays one transaction

`PinterestStore.forget_pinterest()` clears tables of three modules in one transaction, and that has
to stay true: a disconnect that stops half way would leave ids behind. `WorkspaceDb.write()` can't
be nested, so each owner gets a function that works on an open connection:

```python
# core/pinterest/forgetting.py
def forget_pinterest(workspace: Workspace) -> None:
    """Everything a disconnect drops, in one transaction."""
    with state_db(workspace).write() as conn:
        store.forget_in(conn)       # pins, sandbox tests, shadow copies
        identity.forget_in(conn)    # board ids; the lasting boards stay
        ledger.forget_in(conn)      # attempts whose sign-in was given up
```

`disconnect_workspace()` calls this instead of the store's method. What is dropped and what is kept
doesn't change.

## PR 1: account identity

### Interface

```python
# core/pinterest/identity.py

@dataclass(frozen=True)
class AccountBoards:
    """One reading of the account's list, without the boards known to be the sandbox's."""
    own: tuple[ApiBoard, ...]
    unplaced: tuple[ApiBoard, ...] = ()
    """May be the sandbox's. Nothing may be taken from them."""


@dataclass(frozen=True)
class SignIns:
    """Which environments can be read now."""
    production: bool
    sandbox: bool


class AccountIdentity:
    def __init__(self, workspace: Workspace) -> None: ...

    # What Pinterest listed or answered
    def saw_sandbox(self, boards: Mapping[str, str], pins: Iterable[str], *, now: datetime) -> None:
        """A full listing of the sandbox: names by board id, and pin ids."""
    def needs_sandbox(self, listed: Sequence[ApiBoard]) -> bool:
        """The list has a board that only a later listing of the sandbox can place."""
    def saw_account(
        self, listed: Sequence[ApiBoard], *, sandbox_listed_after: bool, now: datetime
    ) -> AccountBoards:
        """A full listing of the account's boards, sorted and recorded."""
    def keep_boards(self, boards: AccountBoards, *, now: datetime) -> None:
        """Replaces the boards the seller and the agent see with this reading."""
    def made_board(self, board: ApiBoard, *, now: datetime) -> None:
        """The app made it on the account, or found a pin of its own on it."""
    def made_sandbox_board(self, name: str, board_id: str, *, now: datetime) -> None: ...
    def made_in_sandbox(
        self, *, boards: Mapping[str, str] | None = None, pins: Iterable[str] = (), now: datetime
    ) -> None:
        """Ids only, kept even when the sign-in ended before the answer came."""
    def vouch(self, name: str) -> None:
        """The account's own, known by name before the app read the API."""
    def repair(self) -> bool:
        """Drops boards saved from the sandbox by mistake; whether there were any."""

    # Whose it is
    def offerable(self) -> list[Board]: ...
    def own_board_names(self) -> dict[str, str]:
        """Names by id."""
    def own_pins(self, listed: Iterable[ApiPin]) -> list[ApiPin]: ...
    def sandbox_pin_ids(self) -> frozenset[str]: ...
    def sandbox_only_names(self) -> frozenset[str]:
        """Names that some sandbox board has had and no board on record has."""
    def twin(self, board: str) -> str | None:
        """The id of the sandbox board that copies of pins on ``board`` go on."""
    def sandbox_boards(self) -> dict[str, str]: ...
    def upload_check(self, sign_ins: SignIns) -> UploadCheck: ...
    def boards_are_due(self, *, sandbox_readable: bool, now: datetime) -> bool: ...
    def lasting(self) -> list[Board]:
        """The boards a disconnect keeps, as it leaves them."""
    def fleeting_names(self) -> frozenset[str]:
        """Of the boards on record that a disconnect drops, as they were never told apart."""


class UploadCheck:
    """Read once for a week's pins."""
    def why_held(self, pin: Pin) -> str | None:
        """Why the pin may not go up on its board yet, or ``None`` when it may."""


def is_reserved(name: str) -> bool:
    """The name is kept for the sandbox's boards."""

def exclude_in(conn: sqlite3.Connection, *, pins: Iterable[str], now: datetime) -> None: ...
def forget_in(conn: sqlite3.Connection) -> None: ...
```

`boards()`, `verified_boards()`, `own_boards()`, `put_board()`, `put_own_boards()` and the rest
leave `PinterestStore`. `connection._send_back`, which asked for all boards on record, asks for
`lasting()` and `fleeting_names()`: a pin that proposes a name on record that was never told apart
goes back to review too, which `lasting()` alone can't tell.

### What it owns

- **Tables.** The four identity tables, and a new one added by an appended `STATE_MIGRATIONS` entry:

  ```sql
  CREATE TABLE IF NOT EXISTS pinterest_unresolved_boards (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, seen_at TEXT NOT NULL
  );
  ```

  `saw_account()` replaces its rows with `unplaced`. `saw_sandbox()` deletes the ones it names. A
  disconnect empties it, as it drops boards that were never told apart today.
- **Rules.** The kept prefix, vouching, "told apart only by a sandbox listing made afterwards",
  "a sandbox pin is always on a sandbox board", and which board name holds a pin.
- **Reading state.** The `boards_due`, `boards_read_at`, `read_at` and `seen` fields of
  `inventory_state.py`. That file stays, and nothing but `identity.py`, `inventory.py`,
  `connection.py` and the CLI's sign-in calls it for those fields.
- **Words.** `NOT_TOLD_APART`, `KEPT_NAME`, `_TWO_OF_A_NAME`, `_NOT_READ` and `_READING_BOARDS` move
  here from `inventory.py`, unchanged.

`core/clients/pinterest/board_names.py` stays with the client, as the client and `FakePinterest`
refuse a wrongly named board. Above the client only `identity.py` imports it, with two exceptions:
`sandbox.py` and the simulator need `sandbox_board_name()` to make a board.

### Two ways to compare a name

A comparison that **lets a pin up** is exact: the pin's board is the name of an offerable board. A
comparison that **holds a pin** uses the normal form (`same_words`: case folded, runs of whitespace
made one space). Holding too much costs the seller a look. Letting too much through puts a real pin
on a test board. `why_held()` asks in this order and stops at the first yes:

1. The name is kept for the sandbox.
2. A sandbox board on record has the name, by normal form.
3. An unresolved board has the name, by normal form, **whatever else has it**. This is new
   (finding 2): today an unfamiliar board that can't be told apart is thrown away unless the app
   already had a board of that name.
4. The name is an offerable board's, exactly: the pin may go up.
5. The pin doesn't propose a new board: held until the account's boards are read.

Case 3 uses the words of today's `BoardCheck.why()`: `_NOT_READ`, `_READING_BOARDS` or
`NOT_TOLD_APART`, depending on `SignIns`.

`is_sandbox_name()` drops all whitespace and folds case before it looks for `sandbox·`, so
`Sandbox· X` and `SANDBOX·Test` are kept names (finding 5). It is the only prefix rule. The SQL
`LIKE` in `store.py` (`_OF_SANDBOX`) goes, and `identity.py` filters in Python. When `saw_account()`
finds a board of the account under a kept name, it deletes that board's `pinterest_own_boards` row,
so a board renamed to a kept name stops being offered.

### What it hides

Four tables that have to agree, the order the two lists must be read in, vouching, and the
difference between "not the account's" and "not known yet". A caller sees `own`, `unplaced`, and one
sentence for a held pin.

### The reader that feeds it

`core/application/pinterest/inventory.py` stays as the only code that lists boards, and as the
place where a reading changes pins. After PR 1 it has:

| Function | Does |
|---|---|
| `read_sandbox`, `refresh_sandbox` | List the sandbox under `_READING`, then `saw_sandbox()` |
| `Production.boards()` | List the account's boards; when `needs_sandbox()`, list the sandbox **after** them; then `saw_account()` under `committing()` |
| `Production.pins()` | List, then `own_pins()` |
| `save_boards_locked`, `settle_new_boards`, `without_sandbox_boards_locked`, `repair_locked` | Change pins to match what identity now says |

The order inside `Production.boards()` is a correctness rule. A sandbox listed before the account
can't vouch for a board that appeared between the two.

### Call sites and what goes

| File: function | Now | Afterwards |
|---|---|---|
| `inventory.py`: `BoardCheck` | Four name sets, literal compare | Deleted. `identity.upload_check()` |
| `inventory.py`: `Production._vouched`, `_without_sandbox_names`, `own_pins`, `seen_board`, `boards_are_due` | Rules beside the calls | Deleted. Inside identity |
| `inventory.py`: `save_boards_locked` | Builds the kept list from names | `keep_boards()`, then pins |
| `checks.py`: `_listing`, `_post_found`, `_record_boards` | `store.own_boards()`, `own_pins(store, …)`, `store.put_board(seen_board(…))` | `own_board_names()`, `own_pins()`, `made_board()` |
| `post_now.py`: `_made` | `is_sandbox_name`, `put_own_boards`, `put_board` | `is_reserved()`, `made_board()`. Not `upload_check()`: this create names its board by id, so a sandbox board with the same name is no reason to hold it |
| `post_now.py`: `_addressed` | `store.sandbox_pin_ids()` | `identity.sandbox_pin_ids()` |
| `sandbox.py`: `_made`, `_settle` | `store.sandbox_board`, `put_sandbox_board` | `twin()`, `made_sandbox_board()` |
| `posting.py`: `_send_turn` | `BoardCheck(...)` | `upload_check()` |
| `review.py`: `options`, `_reworded`, `_check_own_name`, `fill` | `verified_boards()`, `is_sandbox_name` | `offerable()`, `is_reserved(name)` |
| `weeks.py`: `_board_refusal`, the brief's `boards.json` | The same two | The same two |
| `connection.py`: `made`, `_send_back` | `store.exclude`, `lasting_boards`, `boards` | `made_in_sandbox()`, `lasting()`, `fleeting_names()` |
| `live_stats.py`: `_unread` | `store.sandbox_pin_ids()` | `identity.sandbox_pin_ids()` |
| `cli/pinterest_auth.py`: `_verify_environment` | `store.sandbox_boards()` | `identity.sandbox_boards()` |
| `store.py`: `write_sandbox_test`, `sandbox_posted` | `_exclude(conn, …)`, a join on `pinterest_excluded` | `identity.exclude_in(conn, …)`. `sandbox_posted` moves to `repair_locked`, over `sandbox_pin_ids()` |
| `server/api/pinterest_review.py`: `_shown`, `_posting` | `BoardCheck` | `UploadCheck` |
| `core/application/simulator/pin_week.py` | Writes identity rows | `vouch()`, `made_board()`, `made_sandbox_board()`, `sandbox_boards()` |

`tests/support/pinterest.py` has two helpers that write rows, `PinWorld.own_board()` and
`record_sandbox()`. They go through the interface. Tests that need a row an earlier version saved
wrongly (a board under a sandbox id) use one new helper there, `saved_by_an_earlier_version()`,
which writes SQL.

## PR 2: the posting ledger

ADR-0079 assumed one way to post, so it decided against a posting abstraction. There are three now:
shadow copies, Post now and the CSV upload. Standard access adds a fourth.

### Interface

```python
# core/pinterest/ledger.py

AttemptKind = Literal["shadow", "post_now", "csv"]

class Attempt(PinModel):
    """One try at posting one pin in one environment, until its outcome is known."""
    id: str
    """Its own for good. Only this ends it."""
    environment: Environment
    kind: AttemptKind
    pin: Pin
    """What was sent. It is never written over the live pin."""
    # claimed_at, sent_at, board_id, unanswered, upload, before, absent_at, review, candidates
    # and forgotten, as in today's Claim


class PostingLedger:
    def __init__(self, workspace: Workspace) -> None: ...

    def attempt(
        self, kind: AttemptKind, environment: Environment, pin: Pin, *, now: datetime
    ) -> Attempt:
        """Takes the pin for one poster, or raises :class:`ClaimedError`."""
    def attempt_together(
        self, upload: str, pins: Sequence[Pin], *, now: datetime, also: InTransaction
    ) -> bool:
        """Every pin of a CSV and ``also``, or nothing when another poster has one of them."""

    # What is known of it, saved before and after each call
    def listed(self, attempt: Attempt, pins: Iterable[ApiPin]) -> Attempt: ...
    def sending(self, attempt: Attempt, *, now: datetime, board_id: str | None = None) -> Attempt: ...
    def unanswered(self, attempt: Attempt, why: str) -> Attempt: ...
    def ask_seller(self, attempt: Attempt, why: str, pins: Iterable[ApiPin] = ()) -> Attempt:
        """The app looks no more: the seller says what became of it, and which of ``pins`` it is."""
    def judge(self, attempt: Attempt, listing: Listed, *, may_repeat: bool) -> Verdict: ...

    # Ending it
    def finish(self, attempt: Attempt, write: InTransaction) -> bool:
        """``write`` and the end of the attempt in one transaction. False, writing nothing, when
        this attempt has already ended."""
    def release(self, attempt: Attempt) -> bool: ...
    def finish_together(
        self, upload: str, pin_ids: Iterable[str], write: InTransaction
    ) -> None: ...

    # Asking
    def open(self, environment: Environment, kind: AttemptKind | None = None) -> list[Attempt]: ...
    def on(self, environment: Environment, pin_id: str) -> Attempt | None: ...


@dataclass(frozen=True)
class Listed:
    pins: Sequence[ApiPin]
    looked_at: datetime
    """Before the listing was asked for."""
    taken: frozenset[str]
    """Ids that some other pin of this environment is already known by."""

InTransaction = Callable[[sqlite3.Connection], None]
Verdict = Made | Several | NotMade | NotYet | AskSeller
# Made(pin), Several(pins). NotYet: one look without it, so it needs another.
# AskSeller: one look without it, on a route that may not repeat.

def forget_in(conn: sqlite3.Connection) -> None: ...
```

`release`, `finish` and `finish_together` delete by attempt id or upload id. No caller can end an
attempt it doesn't hold.

### The procedure and its adapters

`core/application/pinterest/creating.py` is the only code that runs a create or settles one:

```python
class CreateRoute(Protocol):
    """Where a pin is created: what differs between the sandbox and the account."""
    workspace: Workspace
    environment: Environment
    kind: AttemptKind
    may_repeat: bool
    """The app may decide by itself that a create made nothing."""

    def body(self, pin: Pin) -> Body:
        """The pin as it is sent once its board's id is known, or raises when it can't be."""
    def list_pins(self, *, since: datetime) -> list[ApiPin]: ...
    def taken(self) -> frozenset[str]: ...
    def board_id(self, name: str, *, sending: Callable[[], None]) -> str:
        """The board's id, made first when there is none. ``sending`` is called before that."""
    def create(self, new: NewPin) -> ApiPin: ...
    def committing(self) -> AbstractContextManager[None]: ...
    def is_recorded(self, attempt: Attempt, exc: Exception) -> bool:
        """Whether a failure that made nothing is the pin's outcome. Otherwise the pin is free
        again and the caller hears of it."""
    def record_locked(self, ledger: PostingLedger, attempt: Attempt, outcome: Outcome) -> None:
        """Saves the outcome through ``ledger.finish``."""


def create(route: CreateRoute, current: Callable[[], Pin | None], *, clock: Clock) -> Outcome | None:
    """One pin: attempt, list, board, create, record. ``None`` when ``current`` has no pin."""

def settle(route: CreateRoute, *, clock: Clock) -> None:
    """What became of each of the route's attempts that had no answer."""
```

`Outcome` is a verdict, or `Failed(why)` when Pinterest refused the create. `kind` is what a new
attempt is recorded as. `settle()` takes every unanswered create of the route's environment, whatever
its kind, as the sandbox has shadow copies and the seller's own. `create()` takes
`WEEK_LOCK` around `current()` and `ledger.attempt()`, so a pin can't change between being read and
being claimed. Both functions hold `WEEK_LOCK` and `committing()` around `record_locked()`.

| Adapter | File | `taken()` | `may_repeat` | `record_locked()` writes |
|---|---|---|---|---|
| `SandboxCreate` | `sandbox.py` | Ids of the copies on record | Yes, after two listings without it at least 30 s apart | A `SandboxTest`; never the pin |
| `ProductionCreate` | `post_now.py` | `pinterest_id` of every pin, and the sandbox's pin ids | No: the seller is asked after one listing without it | The pin, posted |
| `CsvUpload` | `posting.py`, then `csv_upload.py` in PR 3 | Not used | No | The pins, scheduled |

`CsvUpload` isn't a `CreateRoute`. Chrome makes those pins, so there is no answer to wait for and
no listing to judge. It uses the ledger's group calls. The two halves are separate on purpose: a
`CreateRoute` with four methods that raise would be a false seam.

The Standard adapter will be a third `CreateRoute`, with `ProductionCreate`'s answers and a slot in
place of a button. PR 2 doesn't build it.

`SandboxCreate` also has the rule for a failure that may pass: a shadow copy refused for a busy
service is released and tried on a later run, and one the seller asked for is recorded as failed.
That is `_is_final()` today, and `is_recorded()` after.

### The live pin is never written from the attempt

`Attempt.pin` is what was sent. Between the send and the answer the live pin may have lost its
Pinterest ids to a disconnect, or its `new_board`. So an outcome is applied to the pin **as it is in
the database**, read in `finish`'s transaction. Only the fields Pinterest was sent (`_SENT` in
`model.py`) come from the attempt, and they are locked while an attempt is open. This goes for
`_finish_locked`, `_settle_locked`, `_not_found_locked`, `_end_waits`, `_as_sent`, `say_posted` and
`answer_upload`, which all save `claim.pin` today.

### Lock order

The ledger's PR fixes the order for all of the Pinterest code. Take them from the top, skip any that
aren't needed, and never go back up:

| Order | Lock | Held for | Calls to Pinterest inside |
|---|---|---|---|
| 1 | `MAKING_LOCK` (`MAKING` today) | One create or settle at a time, in either environment | Yes |
| 2 | `_READING_LOCK` in `inventory.py` (`_READING` today) | One sandbox listing at a time | Yes |
| 3 | `WEEK_LOCK` | Reading a week or its pins and writing them back | No |
| 4 | The commit lock, through `client.committing()` | Saving what a sign-in was used for | No |
| 5 | The database transaction | One `finish` | No |

2 and 3 are never held together. A call to Pinterest may renew the token, which takes that token's
rotation lock, and `disconnect_workspace()` takes the rotation locks and then 4. So a call made under
4 takes the two in the opposite order, and the server and the CLI can wait for each other until one
gives up after a minute. A call made under 3 keeps every edit of a pin waiting for Pinterest.

`MAKING_LOCK` and `WEEK_LOCK` move to `core/application/pinterest/locks.py`. The new name matters:
`tests/test_lock_naming.py` finds a lock by the word "lock" in the `with`, and doesn't see
`with MAKING:`. `lock_reason()` stays in `locks.py`, over `ledger.on()`.

### Findings fixed here

**Finding 4, the pasted address.** `Dispatch` gets `chosen: str | None`, the id the seller pasted or
picked. `_addressed()` sets it, clears `candidates` and keeps the rest of the dispatch. While it is
set, only a listed pin with exactly that id is the pin's, whatever else looks like it. The dispatch
goes once the id is verified, as today. A disconnect removes `chosen` with the other ids.

**Finding 6, the retried pin.** A pin with an open production attempt doesn't count in
`didnt_post`. Every outcome that says the pin is there clears `error`: `week_uploaded` does, and
`answer_upload` and `_end_waits` will. A second refusal still sends no second push, so `error` stays
while the pin waits for its next upload. In the page, `didntPost()` also asks that the pin isn't
locked for posting, so the chip and the count agree.

**Finding 8, the address field.** `AskPosted.tsx` says "(optional)" and leaves the button on only
while `pin.status !== "posted"`. For a posted pin the endpoint needs an address, so the field loses
the word and "It's on Pinterest" is off until the field has text.

### Storage

An appended migration gives each claim on record an id:

```sql
UPDATE pinterest_claims SET payload_json =
    json_set(payload_json, '$.id', lower(hex(randomblob(16))))
WHERE json_extract(payload_json, '$.id') IS NULL
```

The table keeps its name and its primary key `(environment, pin_id)`: one poster at a time is still
the rule, and the id only says which. The `pinterest_shadow` functions (`put_copy`, `cancel_copy`,
`copies`) are not about attempts. They move to `core/pinterest/shadow_copies.py`, which `shadow.py`,
`trial.py` and `pinterest_review.py` use.

### Call sites and what goes

| File: function | Afterwards |
|---|---|
| `ledger.py`: `claim`, `update`, `release`, `claim_on`, `claims`, `finish_post`, `finish_copy`, `begin_upload`, `end_upload` | Replaced by the interface above |
| `creating.py`: `Attempt`, `made_by`, `dispatch_of`, `is_unanswered`, `is_absent`, `_alike` | Into the ledger as `judge()` and its private helpers. `may_have_made` stays public there until PR 5, for `checks.py` |
| `sandbox.py`: `make_copy`, `_is_final`, `_made`, `_record`, `settle_copies`, `_settle` | `SandboxCreate`, with `make_copy()` and `settle_copies()` as short calls to `create()` and `settle()` |
| `post_now.py`: `_post_live`, `_made`, `_finish_locked`, `settle_posts`, `_settle_locked`, `_not_found_locked` | `ProductionCreate`, the same way |
| `post_now.py`: `say_posted`, `asked_about`, `_addressed` | Stay, over `ledger.on()` and `finish()` |
| `posting.py`: `_send_turn`, `_csv_claim`, `_overdue`, `_end_waits`, `_as_sent`, `week_uploaded`, `answer_upload`; `weeks.py`: `fail_post` | The group calls, by upload id. `_overdue` marks by upload id, not by pin id |
| `inventory.py`: `save_boards_locked`; `connection.py`: `_send_back`; `posting.py`: `run_turns`, `_advanced` | `ledger.open(PRODUCTION)` |

## PR 3: the CSV upload

### Interface

```python
# core/pinterest/csv_upload.py

UploadState = Literal["sending", "unanswered", "uploaded"]

class Upload(PinModel):
    id: str
    week_id: date
    csv: str
    sent_at: datetime
    pin_ids: tuple[str, ...]
    state: UploadState = "sending"
    ended_at: datetime | None = None
    """When it was uploaded, or when its time ran out."""


@dataclass(frozen=True)
class Ended:
    upload: Upload
    scheduled: tuple[Pin, ...] = ()
    left_out: tuple[Pin, ...] = ()
    """The pins the agent said it couldn't upload, as they were before."""


@dataclass(frozen=True)
class UnansweredUpload:
    upload: Upload
    pins: tuple[Pin, ...]
    """Those still waiting for an answer, as they were sent."""


@dataclass(frozen=True)
class UploadRefusal:
    """An agent's callback is about no upload that waits for one."""
    why: str


class CsvUploads:
    def __init__(self, workspace: Workspace) -> None: ...

    def send_locked(
        self, week: PinWeek, upload: Upload, pins: Sequence[Pin], *, deadline: datetime
    ) -> bool:
        """The upload, its pins' attempts and the week's post turn, or nothing."""

    # How it ended
    def answered_locked(self, upload_id: str, pin_ids: Sequence[str], *, now: datetime) -> Ended: ...
    def failed_locked(self, upload_id: str, reason: str, *, now: datetime) -> Ended:
        """The agent said so, or T3 Code never took the turn."""
    def timed_out_locked(self, week_id: date, *, now: datetime) -> Upload | None: ...
    def seller_says_locked(
        self, upload_id: str, pin_ids: Sequence[str], *, uploaded: bool, now: datetime
    ) -> Ended: ...
    def slots_passed_locked(self, week_id: date, *, now: datetime) -> tuple[Pin, ...]:
        """The pins whose time has come of every upload but the one under way, now scheduled: the
        publish check looks for them."""

    # Asking
    def sending(self, week_id: date) -> Upload | None:
        """The one the week's post turn names."""
    def waiting(self, week_id: date) -> tuple[UnansweredUpload, ...]:
        """Those nobody has said the outcome of, with their pins still waiting."""
    def named(self, week_id: date, upload_id: str | None) -> Upload | UploadRefusal:
        """The one an agent's callback is about."""
    def state(self, upload_id: str) -> UploadState | None: ...
    def last_unanswered_at(self, week_id: date) -> datetime | None: ...
    def last_uploaded_at(self, week_id: date) -> datetime | None: ...
```

Every method that writes needs `WEEK_LOCK`, as other code reads the week's row and writes it back
under that lock. Their names say so.

### The state machine

| From | Event | To | Its pins |
|---|---|---|---|
| (none) | `send` | sending | Attempts opened, the week's turn names it |
| sending | `answered` | uploaded | Scheduled; those left out are free, with the reason |
| sending | `failed` | deleted | Free; the week needs the seller |
| sending | `timed_out` | unanswered | Locked; the turn ends |
| unanswered | `answered` | uploaded | As from sending, but no turn changes |
| unanswered | `failed` | deleted | Free; the week needs the seller unless another turn runs |
| unanswered | `seller_says` | uploaded or deleted | Scheduled, or free |
| unanswered | `slots_passed` | unanswered | Each pin whose slot has come is scheduled |

A late `answered` after `slots_passed` is still accepted, as today. `answered`, `failed` and
`seller_says` raise `UploadOverError` in any other state, and change nothing. `timed_out` and
`slots_passed` find nothing to do there. `slots_passed` also schedules a pin whose attempt names no
upload on record, as an earlier version could leave one, so that no pin stays locked for good.

### What it owns

- **The active upload by id.** `Turn` gets `upload: str | None`. `sending()` reads the turn, so an
  older upload that ends, late or by the seller's word, can't become "the last one" (finding 1).
  An event ends the week's turn only when `week.turn.upload` is its own id.
- **"Unanswered", once.** It is `Upload.state`. `Attempt.unanswered` stays for creates and is never
  set on a CSV attempt. `lock_reason()` in `locks.py` asks `CsvUploads` for the state of the upload
  that a CSV attempt names, so there are no longer two marks that can disagree.
- **Its table.**

  ```sql
  CREATE TABLE IF NOT EXISTS pinterest_uploads (
      id TEXT PRIMARY KEY,
      week_id TEXT NOT NULL REFERENCES pinterest_weeks(id) ON DELETE CASCADE,
      sent_at TEXT NOT NULL,
      state TEXT NOT NULL,
      payload_json TEXT NOT NULL
  )
  ```

  `PinWeek.uploads` goes. A week and its uploads still change in one transaction.

`posting.py` keeps what isn't state: choosing the pins, writing the CSV and the media list, the
brief, T3 Code, the pushes and `use_variant()`.

### Moving what is saved

The migration copies each entry of a week's `uploads` into the table and removes the field.

- An entry with no id gets `legacy-<week>-<position>`. Claims of kind `csv` with no `upload` get the
  id of the week's latest open entry that has their pin.
- `state` is `uploaded` when `uploaded_at` is set, else `unanswered` when `unanswered_at` is set,
  else `sending`. The dropped fields `verify_due`, `checks` and `verified_at` are left behind.
- A post turn in flight gets `turn.upload`: the id of the last entry, when that one is `sending`.

An agent started before the upgrade was told no id. `named(week, None)` finds only a `legacy-…`
upload that is still open, and refuses otherwise, as `open_upload()` does today. The seller's page
always sends an id, so `UploadAnswer.upload` and `UnansweredUploadView.upload` become `str`.

These rows matter. The live app has not run any of the Pinterest API code, so uploads without ids
and boards without ids are what the first start after the deploy will find.

### Call sites and what goes

| File: function | Afterwards |
|---|---|
| `weeks.py`: `sending_upload`, `open_upload`, `upload_refusal`, `fail_post` | Deleted. `sending()`, `named()`, `failed_locked()` |
| `weeks.py`: `turn_failed` | Asks `named()`, then `failed_locked()`. Builds and remakes stay |
| `posting.py`: `_overdue`, `_end_waits`, `unanswered_uploads`, `_as_sent`, `_refuse`, `_just_uploaded` | Deleted or one line over the interface |
| `posting.py`: `_send_turn`, `week_uploaded`, `answer_upload`, `_may_send` | Keep validation, pushes and T3. State goes through `CsvUploads` |
| `ledger.py`: `attempt_together`, `finish_together` | Called by `csv_upload.py` alone |
| `server/api/pinterest_review.py`: `_unanswered` | `waiting()` |

The module is deleted with the CSV after Standard, together with its table.

## PR 4: the pin lifecycle

### Interface

`lifecycle.py` has only pure functions. They work inside the ledger's transactions, and a test needs
no database.

```python
# core/pinterest/lifecycle.py

PinState = Literal[
    "pending", "approved", "held", "sending", "uncertain", "didnt_post",
    "scheduled", "posted", "skipped", "missed", "removed",
]

# Moves: each returns the pin after it, or raises IllegalPinMoveError
def approved(pin: Pin, *, now: datetime) -> Pin: ...
def skipped(pin: Pin) -> Pin: ...
def back_to_review(pin: Pin, *, proposing_board: bool = False) -> Pin: ...
def removed(pin: Pin) -> Pin: ...
def missed(pin: Pin, why: str) -> Pin: ...
def scheduled(pin: Pin) -> Pin: ...
def refused(pin: Pin, why: str) -> Pin: ...
def retried(pin: Pin) -> Pin: ...
def posted_now(pin: Pin, made: ApiPin, *, at: datetime) -> Pin: ...
def said_posted(pin: Pin, sent: Dispatch) -> Pin: ...
def several(pin: Pin, candidates: tuple[Candidate, ...]) -> Pin:
    """Several pins there could be it: the seller picks."""
def chosen(pin: Pin, pinterest_id: str) -> Pin: ...
def found(pin: Pin, made: ApiPin) -> Pin: ...
def not_found(pin: Pin, look: Look) -> Pin: ...
def unlinked(pin: Pin) -> Pin:
    """Its id was a sandbox copy's: it is looked for again."""

@dataclass(frozen=True)
class Look:
    """A search of the account's pins that didn't find this one."""
    at: datetime
    sandbox_signed_in: bool
    reason: Literal["sandbox_unread", "board_unknown"] | None = None
    late_twin_at: datetime | None = None
    by_seller: bool = False
    """Check again, which uses up none of the publish checks."""

# Answers
@dataclass(frozen=True)
class Shown:
    state: PinState
    why: str | None = None
    due_at: datetime | None = None
    """When the app next changes the pin by itself."""

def shown(pin: Pin, *, locked: str | None, asked: str | None, held: str | None) -> Shown: ...
def may_edit(pin: Pin, *, locked: str | None) -> bool: ...
def counts_as_pinned(status: PinStatus) -> bool: ...
def may_turn_up(pin: Pin, *, now: datetime) -> bool: ...
```

### What it owns

- **Fields.** `status`, `pinterest_id`, `id_verified`, `url`, `error`, `unsure`, `checks`,
  `checked_again_at`, `posted_early`, `published_at` and `dispatch` of `Pin`. The words, picture,
  board and slot stay with `review.py`, `weeks.py`, `remakes.py` and `renders.py`.
- **The status diagram.** `_MOVES` moves here from `model.py` and lists, for each move, the statuses
  it starts from and where each ends. `moved()` becomes private. `scheduled → pending` stays
  illegal, and `scheduled()` can't take a posted pin back, as only `unlinked()` may.
- **The words and waits of a look that failed.** `not_found()` counts the look, says why the pin is
  missing or can't be told, and works out when to look again. `checks.py` says only what the listing
  had. `LEAD` and `PUBLISH_CHECKS` are here too, as `due_at` and `not_found()` read them.
- **Unlinking as a move.** `repair_locked()` sets `scheduled` on a posted pin with `model_copy`,
  past the diagram. `unlinked()` makes that `posted → scheduled` step a legal one, and the only way
  to take it. A pin still `scheduled` can have a wrong id too, as the seller may have pasted it. Reopening the finished week stays with `repair_locked()`.
- **The precedence of states.** `shown()` answers in the order the page uses now: uncertain, held,
  didn't post, then the plain status. `sending` is an approved pin with an open production attempt,
  or one left at `uploading` by a version from before the API, until the next run moves it on.

`tests/test_pinterest_pin_writer.py` holds the ownership. It parses `core/pinterest/` and
`core/application/pinterest/` and fails on a dict literal with the key `pinterest_id`, `id_verified`,
`checks`, `checked_again_at`, `posted_early`, `published_at`, `dispatch` or `unsure`, and on any
import of `_MOVES`, outside `lifecycle.py`. One function is let off by name: the validator of
`ShadowCopy` in `model.py`, which takes the ids off its own record of the pin. `status`, `error` and
`url` are keys of other records too, so the test can't look for those, and the PR's review does. The
simulator builds whole `Pin` records and is not covered.

### The page

`ReviewPin` gets `state`, `why` and `due_at`, and loses `posting`. `PinWeekView.didnt_post` and
`uncertain` count `state`. In `src/ui/src/pages/pinterest/`:

| Today | Afterwards |
|---|---|
| `week.ts`: `checking(pin, now)` | `pin.state === "scheduled"` and `due_at` has passed |
| `week.ts`: `pinDue()`, `UPLOAD_LEAD_MS` | Deleted. `untilDue()` reads `due_at` |
| `weekPage.ts`: `notFound()`, `didntPost()` | Deleted. `state`, with `status` telling an upload's refusal from a pin that isn't there |
| `weekPage.ts`: `needYou()`, `weekView()`; `weekActions.ts`: `withSlots()` | Count `state` |
| `pieces.tsx`: `PinStatusTag`, `PostingNote` | Look up `state`. `sending` shows the "Approved" chip, as today, or "Uploading" for a pin left at that status |

The clock stays in the page for one thing, whether `due_at` has passed, so that "Checking
Pinterest…" still appears on the minute without a read. Nothing looks different.

`due_at` has today's `pinDue()` answers: the slot less `LEAD` for an approved pin nothing has sent,
the slot for a pending, sent or scheduled one, and nothing for a pin that is done or whose looks are
over.

### Call sites and what goes

| File: function | Afterwards |
|---|---|
| `checks.py`: `_posted`, `_missed`, `_Look.outcome`, `check_again`, `_ask_which` | `found()`, `not_found()` |
| `post_now.py`: `ProductionCreate.record`, `say_posted`, `_addressed` | `posted_now()`, `said_posted()`, `chosen()` |
| `posting.py`: `_timed`, `retry_pin`; `csv_upload.py`: its endings | `missed()`, `scheduled()`, `refused()`, `retried()` |
| `posting.py`: `_may_turn_up` | `may_turn_up()` |
| `inventory.py`: `repair_locked`, `without_sandbox_boards_locked`; `connection.py`: `_send_back` | `unlinked()`, `back_to_review(proposing_board=True)` |
| `review.py`: `_moved`, `approved`, `editable`, `unlocked`, `EDITABLE`; `weeks.py`: `replace_pin` | The moves and `may_edit()` |
| `store.py`: `PINNED`, `last_pinned` | `counts_as_pinned()` defines the set, and the SQL uses it |
| `pinterest_review.py`: `_posting`, `_held`, `_titled_week` | `shown()` |

`counts_as_pinned()` keeps today's answer, `scheduled` or `posted`. An approved pin that is being
uploaded, or that is held, doesn't count, so the shortlist can pick its listing again the next week.
That may be wrong, but changing it is a decision for the seller and not part of this refactor.

## PR 5: one lookup

### Interface

```python
# core/application/pinterest/lookup.py

class Lookup:
    """What Pinterest has, read at most once for each environment in one run."""

    def __init__(
        self, workspace: Workspace, connection: PinterestConnection, *,
        clock: Clock, back_to: datetime | None = None,
    ) -> None:
        """``back_to``: the earliest day any step of this run needs."""

    def production(self, *, since: datetime) -> Snapshot: ...
    def sandbox(self) -> Snapshot: ...
    def boards(self) -> AccountBoards: ...
    def fresh_sandbox(self) -> None:
        """Reads the sandbox when something was sent since the last time, or a day has passed."""


class Snapshot:
    environment: Environment
    looked_at: datetime
    """Before the first page was asked for."""

    def committing(self) -> AbstractContextManager[None]:
        """Of the sign-in it was read under."""
    def add(self, made: ApiPin) -> None:
        """A create of this run that Pinterest answered."""
    def match_locked(self, sought: Sequence[Sought]) -> Mapping[str, Match]:
        """Each pin's answer, by the pin's id. No listed pin is two pins' answer."""


@dataclass(frozen=True)
class Sought:
    """A pin and how to tell it: by its id, by what was known when it was sent, or by its slot."""
    pin: Pin
    sent: Dispatch | None = None

Match = Found | Absent | Several | Unsure
# Found(pin: ApiPin), Absent(), Several(pins: tuple[ApiPin, ...]),
# Unsure(reason: LookReason, alike: ApiPin)
```

```python
# core/pinterest/model.py: one record, on the pin
LookReason = Literal[
    "sandbox_unread", "board_unknown", "went_up_late", "unlisted", "asked", "absent"
]

class LookAgain(PinModel):
    reason: LookReason
    looks: int = 1
    retry_at: datetime | None = None
    sandbox_signed_in: bool = False
    sign_in: int
    """The production sign-in it was made under. A new one makes every pin due."""
```

### Rules it owns

- **Listing order.** The account's lists come first and the sandbox's second, always. A run that
  needs both boards and the sandbox reads the boards, then the sandbox. If a board nobody has met
  turns up after the sandbox was read, `boards()` reads the sandbox again. That is the one case of
  two listings in a run.
- **How far back.** `jobs.py` asks each step which pins are due, and gives the earliest day to
  `back_to`. A step that asks for an earlier day than the snapshot has gets a new, longer listing.
- **When a look counts.** Only when `looked_at` is at or after the time the check was due. A pin
  whose check comes due during the run waits for the next one.
- **Fresh enough to create.** Before a copy, `sandbox()` compares `inventory_state.writes` with the
  number the snapshot accounts for: those at its start plus this run's own answered creates. Any
  other write, such as the seller's Post now in another thread, makes it list again. A create with
  no answer does too.
- **After a create.** ADR-0082 has the sandbox listed after every create there. Today a shadow run
  ends with that listing. It moves to the start of the next run, a minute later: the run's own
  creates leave `writes` ahead of `seen`, so `fresh_sandbox()` lists again. In between, an answered
  create's id is already kept out by `made_in_sandbox()`.
- **Two absences.** They come from two runs. A snapshot can't be both looks, so `judge()` still
  needs `looked_at` 30 s after the first.
- **What isn't kept.** Recorded ids, the ids another pin is known by, and the sandbox's ids are read
  when `match_locked()` runs, under the locks. The snapshot holds only what Pinterest listed.
- **One matcher.** Same words, link and board, in time. The time window is `may_have_made` for a pin
  with a dispatch, and one hour before to 24 hours after its slot for the others. A pin with a
  `chosen` id has only that id.

### One look-again record

`Pin.unsure` and the `looks` in `inventory_state` become `Pin.look_again`. Both have the same wait,
10 minutes doubling to a day, so a pin can wait on two clocks today. The words the seller reads come
from `lifecycle.py`, by reason. The rest stays as it is: publish checks stop 7 days after the slot,
the stats job's link pass goes on for 90 days, a sandbox sign-in since the last look makes a
`sandbox_unread` pin due at once, and a new production sign-in makes all of them due.

Today the page shows only the publish check's record, never the link pass's. Two rules keep that
true with one record:

- `shown()` says `uncertain` for a record only on a `scheduled` pin without an `error`, and only for
  `sandbox_unread`, `board_unknown` and `went_up_late`.
- The link pass writes no record on a `scheduled` pin whose publish checks aren't over.

`LinkLook.pinterest_id` was there to notice that a pin had got another id. On the pin the record
goes with the id: `lifecycle.found()`, `chosen()` and `unlinked()` clear it. Nothing may put a
production pin id into this record or into any other new place.

An appended migration turns `unsure` into `look_again` on each pin, with `sign_in` 0, drops `looks` from the
`pinterest_inventory` record, and leaves `linked` alone. Pins that had a record get one extra look.

### As built

The interface above is the plan. The code differs in these ways:

- **The matcher is `core/pinterest/matching.py`.** The ledger judges by a `Match` and can't import the
  application layer, so `Sought`, the match types and the matching rules are there.
- **`Lookup.look_for(pins)`** lists the account's pins and, when one like them is on a board the app
  doesn't know, its boards too. It runs before any lock is taken, as no call to Pinterest is made
  under `WEEK_LOCK` or the commit lock.
- **`Lookup.made_in_sandbox()`** counts the run's own answered creates, a board's as well as a pin's.
- **`Several.candidates`** has the ids and times to pick from, not whole pins.
- **`LookAgain.went_up_on`** keeps the day that the words for `went_up_late` name.
- **The link pass on a scheduled pin.** While its publish checks go on, the link pass looks for it only
  after a new sign-in, and may only put the next look off. What became of the pin is the publish
  check's to say, as that also tells the seller.
- **Two attempts that one listed pin could answer:** the nearest in time gets it, not the first asked.

### Runs and their snapshots

| Run | One `Lookup` for |
|---|---|
| `pinterest_turns` | `keep_to_own`, `settle_posts_if_due`, `check_published`, `read_back` |
| `pinterest_shadow` | `settle_copies`, the refresh, and every copy it makes (`BATCH` of 5) |
| `pinterest_stats` | `recover_links`, `refresh_exclusions` |
| `POST …/check` and `POST …/post-now` | The request |
| `naturally-inked-workbench pinterest auth` | Not used: it keeps calling `read_sandbox` |

The jobs run beside each other, so a `Lookup` is never shared between them. Shadow posting stays a
job of its own because the turns' reads could make a copy late.

### Call sites and what goes

| File: function | Afterwards |
|---|---|
| `checks.py`: `_Listing`, `_listing`, `_Look`, `_matches`, `_is_same`, `_in_time`, `_apart`, `_same_words`, `_late_twin`, `_ask_which`, `_wait` | Deleted. `Lookup` and `Snapshot` |
| `checks.py`: `_Links`, `_why_unlinked`, `LinkLook`, `set_linked` | `look_again` on the pin; `linked` stays |
| `ledger.py`: `may_have_made`, the matching half of `judge()` | `judge()` takes a `Match` |
| `inventory.py`: `Production`, `refresh_sandbox` | Into `Lookup`; `refresh_exclusions` into `live_stats.py`. `read_sandbox` and the functions that change pins stay |
| `sandbox.py`, `post_now.py`: `list_pins` of each route | A `Lookup` given to the route |
| `jobs.py`: `turns`, `shadow` | Make the run's `Lookup` |
| `live_stats.py`: the calls to `recover_links` and `Production` | Take the run's `Lookup`. The sign-in checks stay |

## Findings and where they go

From the fourth review round of #710 to #713:

| Finding | What | Where |
|---|---|---|
| 1 | Confirming an older upload hides the running one's timeout and ends a later turn | PR 3 |
| 2 | A sandbox board that can't be told apart gets into a production CSV | PR 1 |
| 3 | A disconnect between a manual copy and its slot gives a second copy and a false clean day | Open, for the seller |
| 4 | A pasted address is replaced by an older pin that looks the same | PR 2 |
| 5 | Kept names with other spacing get past the prefix check | PR 1 |
| 6 | A retried pin counts twice, and its old refusal stays | PR 2 |
| 7 | A disconnect leaves production pin ids in `inventory_state` | Open, for the seller |
| 8 | The address field says optional where it is required | PR 2 |

3 and 7 are about what a disconnect keeps, which belongs to the candidate that wasn't chosen. PR 5
removes the `looks` list that finding 7 is about, because the record moves. It must not claim to
close the finding: the rest of what a disconnect keeps hasn't been looked at.

## What could go wrong

- **The first start after the deploy.** The live database comes from before the API work, so every
  migration of both stacks runs at once. Each migration test starts from the database the CSV days
  left, not only from the version before it.
- **Rows written by hand.** The simulator and `tests/support/pinterest.py` write identity, claim and
  copy rows. A new rule that only the interface keeps would be missing there, so they move with
  each PR.
- **The order of the two lists.** Reading the sandbox once per run is easy to get wrong by reading it
  first. PR 5 has a test in which a board appears between the two.
- **A disconnect during a run.** A snapshot must commit through the sign-in it was read under, not
  the one in force when it is saved.
- **A known gap that stays.** `cli/pinterest_auth.py` raises the sign-in number without the commit
  lock. It belongs to the candidate that wasn't chosen, so no PR here changes it or relies on it.
