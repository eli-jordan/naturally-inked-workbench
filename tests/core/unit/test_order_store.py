"""`OrderStore`: every receipt's order in ``.state/state.db`` (ADR-0063, ADR-0070, ADR-0078).

Each order's snapshot lives in the ``orders`` table and its append-only log in ``order_events``
with monotonic 1-based ``seq`` assigned inside ``BEGIN IMMEDIATE``. Binary attachment folders
remain under ``.state/orders/<receipt>/``. A custom order's design state is the snapshot's
``custom`` part; the follow-up's state is its ``follow_up`` part.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from etsy_listings.core.application.orders.retention import OLD_FOLLOW_UPS_DIR
from etsy_listings.core.follow_ups.model import FollowUp, Item, SentOrSkipped
from etsy_listings.core.orders import (
    CustomPart,
    Event,
    Order,
    OrderNotFoundError,
    OrderStore,
    ReceiptFields,
    StatusWriteError,
    UnreadableOrderError,
    Variant,
    new_event,
)
from etsy_listings.core.orders.runs import RunRecord, load_run, run_dir
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.follow_ups import FollowUps
from tests.support.orders import order_run

ORDERED = datetime(2026, 12, 1, 14, 12, tzinfo=UTC)
RECEIPT = 4271093384
REGULAR = 4269902218


@pytest.fixture
def store(workspace: Workspace) -> OrderStore:
    return OrderStore(workspace)


def _order(receipt: int = RECEIPT) -> CustomPart:
    return CustomPart(
        receipt=receipt,
        listing="western-pet-portrait-tee",
        variant=Variant(colour="Ivory", size="L"),
        answers={"photo": "photo/1.jpg", "name": ""},
    )


def _placed(store: OrderStore, receipt: int = RECEIPT) -> CustomPart:
    order = _order(receipt)
    fields = ReceiptFields(receipt=receipt, ordered_at=ORDERED, buyer_first_name="Hannah")
    assert store.create_custom(order, _paid(), fields=fields)
    return order


def _paid() -> Event:
    return new_event("status", ORDERED, to="paid", trigger="intake")


def _note(title: str, minutes: int = 0) -> Event:
    return new_event("app", ORDERED + timedelta(minutes=minutes), title=title)


def _picks(version: str) -> Callable[[CustomPart], CustomPart]:
    return lambda order: order.model_copy(update={"current_version": version})


def _row(workspace: Workspace, receipt: int) -> tuple[int, dict[str, Any]]:
    """Whether the stored row says the order is custom, and its snapshot."""
    with state_db(workspace).read() as conn:
        [row] = conn.execute(
            "SELECT has_custom, payload_json FROM orders WHERE receipt = ?", (receipt,)
        ).fetchall()
    return row[0], json.loads(row[1])


def _overwrite(workspace: Workspace, receipt: int, payload: str) -> None:
    with state_db(workspace).write() as conn:
        conn.execute("UPDATE orders SET payload_json = ? WHERE receipt = ?", (payload, receipt))


def _regular(workspace: Workspace, receipt: int = REGULAR) -> None:
    """An order whose follow-up part is all it has."""
    follow_up = FollowUp(
        receipt=receipt,
        ordered_at=ORDERED,
        buyer_first_name="Hannah",
        items=[Item(transaction_id=1, title="Western pet portrait tee")],
        shipped_at=ORDERED + timedelta(days=2),
    )
    FollowUps(workspace).save(follow_up)


def test_an_order_lives_in_its_own_folder_under_state_orders(workspace: Workspace) -> None:
    assert workspace.orders_dir() == workspace.root / ".state" / "orders"
    assert workspace.order_dir(RECEIPT) == workspace.root / ".state" / "orders" / "4271093384"
    assert workspace.conversation_file(RECEIPT) == (
        workspace.root / ".state" / "conversations" / "4271093384.jsonl"
    )


def test_a_created_order_loads_back_with_its_schema_version(
    store: OrderStore, workspace: Workspace
) -> None:
    order = _placed(store)

    assert store.load_custom(RECEIPT) == order
    has_custom, written = _row(workspace, RECEIPT)
    assert (has_custom, written["schema"], written["receipt"]) == (1, 2, RECEIPT)
    assert written["custom"]["status"] == "paid"
    assert "receipt" not in written["custom"]


def test_creating_an_order_that_exists_changes_nothing(store: OrderStore) -> None:
    _placed(store)
    again = _order().model_copy(update={"listing": "someone-elses-tee"})
    elsewhere = ReceiptFields(receipt=RECEIPT, ordered_at=ORDERED, buyer_first_name="Someone")

    assert not store.create_custom(again, _paid(), fields=elsewhere)
    assert store.require_custom(RECEIPT).listing == "western-pet-portrait-tee"
    assert store.require(RECEIPT).buyer_first_name == "Hannah"
    assert len(store.events(RECEIPT)) == 1


def test_an_order_is_created_only_with_its_status_event(store: OrderStore) -> None:
    with pytest.raises(StatusWriteError):
        store.create_custom(_order(), _note("Order placed"))
    assert store.load_custom(RECEIPT) is None


def test_a_missing_order_or_another_schema_does_not_load(
    store: OrderStore, workspace: Workspace
) -> None:
    assert store.load_custom(RECEIPT) is None
    with pytest.raises(OrderNotFoundError):
        store.require_custom(RECEIPT)

    _placed(store)
    _, stored = _row(workspace, RECEIPT)
    _overwrite(workspace, RECEIPT, json.dumps({**stored, "schema": 99}))

    assert store.load_custom(RECEIPT) is None
    with pytest.raises(UnreadableOrderError):
        store.upsert(RECEIPT, lambda: Order(receipt=RECEIPT, ordered_at=ORDERED), lambda o: o)
    with pytest.raises(UnreadableOrderError):
        store.update_custom(RECEIPT, lambda order: order)
    assert not store.create_custom(_order(), _paid())


def test_concurrent_appends_under_the_lock_keep_every_event(store: OrderStore) -> None:
    _placed(store)
    threads_count, each = 8, 25
    start = threading.Barrier(threads_count)

    def append_many(thread: int) -> None:
        start.wait()
        for n in range(each):
            store.append(RECEIPT, _note(f"{thread}-{n}"))

    threads = [threading.Thread(target=append_many, args=(t,)) for t in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    titles = [str(event.payload["title"]) for event in store.events(RECEIPT) if event.kind == "app"]
    assert sorted(titles) == sorted(f"{t}-{n}" for t in range(threads_count) for n in range(each))
    sequenced = store.events_after(RECEIPT, 0)
    assert [seq for seq, _ in sequenced] == list(range(1, threads_count * each + 2))


def test_events_come_back_in_order_and_replay_past_the_given_seq(store: OrderStore) -> None:
    _placed(store)
    second, third = _note("Photo checked", minutes=1), _note("Proof built", minutes=2)
    store.append(RECEIPT, second, third)

    placed, *noted = store.events(RECEIPT)
    assert (placed.kind, noted) == ("status", [second, third])
    assert store.events_after(RECEIPT, 1) == [(2, second), (3, third)]
    assert store.events_after(RECEIPT, 3) == []


def test_an_update_writes_the_snapshot_but_never_the_status(store: OrderStore) -> None:
    _placed(store)

    assert store.update_custom(RECEIPT, _picks("a")).current_version == "a"
    assert store.require_custom(RECEIPT).current_version == "a"

    with pytest.raises(StatusWriteError):
        store.update_custom(RECEIPT, lambda order: order.model_copy(update={"status": "shipped"}))
    assert store.require_custom(RECEIPT).status == "paid"


def test_an_event_round_trips_through_json() -> None:
    event = new_event("warning", ORDERED, title="Etsy refused tracking", detail="Try again.")

    assert Event.model_validate_json(event.model_dump_json()) == event
    assert event.id


def test_a_folder_a_crash_left_without_its_snapshot_is_created_again(
    store: OrderStore, workspace: Workspace
) -> None:
    (workspace.order_dir(RECEIPT) / "photo").mkdir(parents=True)

    assert store.create_custom(_order(), _paid())
    assert store.require_custom(RECEIPT).status == "paid"


def test_a_run_id_is_never_reused_when_an_earlier_record_is_unreadable(store: OrderStore) -> None:
    _placed(store)

    def run(job: str) -> RunRecord:
        return order_run(store.workspace, RECEIPT, job=job, notes="", at=ORDERED)

    first, second = run("generate"), run("edit")
    (run_dir(store.workspace, first.id) / "run.json").write_bytes(b"{torn")

    assert run("edit").id == f"{RECEIPT}-3"
    assert load_run(store.workspace, second.id).job == "edit"


def test_an_unreadable_order_is_logged_not_silently_dropped(
    store: OrderStore, workspace: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    _placed(store)
    _overwrite(workspace, RECEIPT, "{torn")

    assert store.load_custom(RECEIPT) is None
    assert str(RECEIPT) in caplog.text


def test_a_regular_order_is_an_order_with_no_custom_part(
    store: OrderStore, workspace: Workspace
) -> None:
    _regular(workspace)
    _placed(store)
    _placed(store, REGULAR - 1)

    has_custom, written = _row(workspace, REGULAR)
    assert (has_custom, written["schema"], written["custom"]) == (0, 2, None)
    assert written["shipped_at"] is not None
    assert not (workspace.root / OLD_FOLLOW_UPS_DIR).exists()
    assert store.load_custom(REGULAR) is None
    assert [order.receipt for order in store.all_custom()] == [REGULAR - 1, RECEIPT]
    assert [order.receipt for order in store.all()] == [REGULAR - 1, REGULAR, RECEIPT]


def test_all_custom_queries_has_custom_index_without_scanning_regular_orders(
    store: OrderStore,
    workspace: Workspace,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _regular(workspace)
    _placed(store)
    # An unreadable regular order proves all_custom never reads or parses has_custom = 0 rows.
    _overwrite(workspace, REGULAR, "{corrupt-regular")
    with state_db(workspace).read() as conn:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT receipt, payload_json FROM orders "
            "WHERE has_custom = 1 ORDER BY receipt"
        ).fetchall()

    assert any("idx_orders_custom" in str(row) for row in plan)

    validated: list[object] = []
    real_validate = Order.model_validate

    def spy_validate(raw: object) -> Order:
        validated.append(raw)
        return real_validate(raw)

    monkeypatch.setattr(Order, "model_validate", spy_validate)

    assert [order.receipt for order in store.all_custom()] == [RECEIPT]
    assert len(validated) == 1
    assert caplog.text == ""


def test_a_custom_order_and_its_follow_up_share_one_snapshot(
    store: OrderStore, workspace: Workspace
) -> None:
    follow_ups = FollowUps(workspace)
    _regular(workspace, RECEIPT)
    _placed(store)
    follow_ups.update(RECEIPT, lambda f: f.with_message("shipped", SentOrSkipped(sent_at=ORDERED)))
    store.update_custom(RECEIPT, _picks("a"))

    order = store.require(RECEIPT)
    assert order.custom is not None
    assert order.custom.current_version == "a"
    assert order.follow_up is not None
    assert order.follow_up.messages["shipped"].sent_at == ORDERED
    assert order.items[0].title == "Western pet portrait tee"
    assert follow_ups.require(RECEIPT).message("shipped").sent_at == ORDERED


def test_every_order_reads_with_its_follow_up_part(store: OrderStore, workspace: Workspace) -> None:
    """ADR-0070, *One intake*: no order is without its follow-up part, empty until it has
    something to say."""
    _placed(store)

    found = FollowUps(workspace).require(RECEIPT)
    assert (found.messages, found.replies, found.review) == ({}, [], None)
    order = store.require(RECEIPT)
    assert (order.ordered_at, order.buyer_first_name) == (ORDERED, "Hannah")
