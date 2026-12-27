"""`ConversationStore`: one receipt's conversation in ``.state/state.db`` (ADR-0069, ADR-0078):
each Etsy message once by its id, each send the app recorded, each reading in either vocabulary,
a hand-marked send linked to the message the extension later reads, and the retention job's
in-place redaction."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from etsy_listings.core.conversations import (
    ConversationStore,
    CustomRead,
    FollowUpRead,
    Message,
    Redacted,
    Sent,
)
from etsy_listings.core.conversations.model import ThreadOrder
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

AT = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
RECEIPT = 4271093384
AI_READ = CustomRead(
    at=AT, recorded_at=AT, messages=["m1", "m2"], by="ai", value="changes", change_notes="Greener"
)


@pytest.fixture
def store(workspace: Workspace) -> ConversationStore:
    return ConversationStore(workspace)


def _message(message_id: str, text: str, sender: Literal["buyer", "seller"] = "buyer") -> Message:
    return Message(message_id=message_id, sender=sender, text=text, at=AT, recorded_at=AT)


def _marked(text: str) -> Sent:
    return Sent(at=AT, recorded_at=AT, kind="delivered", text=text, how="marked")


def _rows(store: ConversationStore) -> list[tuple[int, str, str | None, str]]:
    with state_db(store.workspace).read() as conn:
        return conn.execute(
            "SELECT seq, entry_kind, message_id, payload_json "
            "FROM conversations WHERE receipt = ? ORDER BY seq",
            (RECEIPT,),
        ).fetchall()


def test_entries_round_trip_in_order_through_state_db(store: ConversationStore) -> None:
    assert store.load(RECEIPT).entries == ()

    entries = (_message("m1", "Greener eyes?"), AI_READ)
    store.append(RECEIPT, *entries)

    assert store.load(RECEIPT).entries == entries
    assert store.size(RECEIPT) == 2
    rows = _rows(store)
    assert [row[:3] for row in rows] == [(1, "message", "m1"), (2, "reading", None)]
    assert all('"schema":1' in payload for *_, payload in rows)


def test_a_message_or_reported_send_is_recorded_once_by_its_id(store: ConversationStore) -> None:
    first, second, third = (_message(f"m{n}", "Hi") for n in (1, 2, 3))
    send = Sent(at=AT, recorded_at=AT, kind="proof", message_id="s1", how="extension")

    assert store.append(RECEIPT, first, second, send) == [first, second, send]

    edited = _message("m1", "Hi, edited on Etsy")
    proof = _message("s1", "Here's your proof", "seller")
    resent = send.model_copy(update={"id": "other"})
    assert store.append(RECEIPT, edited, third, proof, resent) == [third]
    assert store.load(RECEIPT).messages() == [first, second, third]


def test_a_hand_marked_send_is_linked_to_the_message_read_later(store: ConversationStore) -> None:
    marked = _marked("Hi Sam, did your tee arrive safely?")
    store.append(RECEIPT, marked, _message("s8", "Thanks for the photo!", "seller"))
    assert store.load(RECEIPT).unmatched_sends() == [marked]

    store.append(RECEIPT, _message("s9", "Hi Sam, did your tee arrive safely? :)", "seller"))

    conversation = store.load(RECEIPT)
    unlike, alike = conversation.messages()
    assert (unlike.sent, alike.sent) == (None, marked.id)
    assert conversation.send_of(alike) == marked
    assert conversation.unmatched_sends() == []


def test_the_latest_reading_of_each_vocabulary_is_how_the_message_reads(
    store: ConversationStore,
) -> None:
    seller = CustomRead(at=AT, recorded_at=AT, messages=["m2"], by="seller", value="question")
    happy = FollowUpRead(at=AT, recorded_at=AT, messages=["m2"], by="ai", value="happy")
    store.append(RECEIPT, AI_READ, seller, happy)

    conversation = store.load(RECEIPT)
    assert [conversation.custom_reading(m) for m in ("m1", "m2")] == [AI_READ, seller]
    assert [conversation.follow_up_reading(m) for m in ("m1", "m2")] == [None, happy]


def test_who_spoke_last(store: ConversationStore) -> None:
    store.append(RECEIPT, _message("m1", "Greener?"))
    assert store.load(RECEIPT).buyer_spoke_last()

    store.append(RECEIPT, _message("s1", "Sure", "seller"))
    assert not store.load(RECEIPT).buyer_spoke_last()


def test_redaction_empties_every_word_and_keeps_who_wrote_when(store: ConversationStore) -> None:
    message, send = _message("m1", "Red collar?"), _marked("On its way")
    store.append(RECEIPT, message, send, AI_READ)
    later = AT + timedelta(days=90)

    assert store.redact(RECEIPT, at=later)
    assert not store.redact(RECEIPT, at=later + timedelta(days=1))

    conversation = store.load(RECEIPT)
    assert conversation.redacted
    assert conversation.entries[:-1] == (
        message.model_copy(update={"text": ""}),
        send.model_copy(update={"text": None}),
        AI_READ.model_copy(update={"change_notes": None}),
    )
    assert isinstance(conversation.entries[-1], Redacted)
    assert [row[:3] for row in _rows(store)] == [
        (1, "message", "m1"),
        (2, "sent", None),
        (3, "reading", None),
        (4, "redacted", None),
    ]
    assert store.append(RECEIPT, message) == []


def test_observing_a_thread_orders_its_messages_and_records_a_change_only(
    store: ConversationStore,
) -> None:
    store.append(RECEIPT, _message("m1", "Hi"), _message("m2", "Again"))
    observation = ThreadOrder(
        at=AT,
        recorded_at=AT,
        conversation_id=77,
        message_ids=["m2", "m1"],
        times={"m1": AT, "m2": AT},
        verified=True,
    )

    observed = store.observe(RECEIPT, observation)

    assert [m.message_id for m in observed.messages()] == ["m2", "m1"]
    assert store.observe(RECEIPT, observation).entries == observed.entries
    assert [row[:3] for row in _rows(store)][2:] == [(3, "thread_order", None)]


def test_concurrent_appends_of_the_same_message_record_it_once(store: ConversationStore) -> None:
    message = _message("m1", "Hi")
    with ThreadPoolExecutor(8) as pool:
        written = list(pool.map(lambda _: store.append(RECEIPT, message), range(8)))

    assert [entry for new in written for entry in new] == [message]
    assert store.load(RECEIPT).messages() == [message]
