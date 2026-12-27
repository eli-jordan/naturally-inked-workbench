"""The decisions `setup` makes, with no terminal and no network in sight.

Everything here is a pure function of its inputs or a small, checkable file
operation, kept out of the wizard for one reason: the
sequencing of questions is the part that cannot be tested cheaply, so as
little as possible should live there.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from etsy_listings.core.application import workspace_setup as logic
from etsy_listings.core.workspace import layout

ANSWERS = logic.SetupAnswers(
    printify_shop_id=28819281,
    printify_shop_name="My new store",
    preferred_print_provider="Monster Digital",
    currency="NOK",
    who_made="someone_else",
    when_made="made_to_order",
    is_supply=False,
    renewal="manual",
)


def test_creating_the_skeleton_reports_what_it_made_and_is_idempotent(tmp_path: Path) -> None:
    """A directory the tool writes to but `setup` never creates is a
    first-run failure waiting to happen."""
    (tmp_path / layout.DESIGNS_DIR).mkdir()

    created = logic.create_directories(tmp_path)

    assert {
        layout.LISTINGS_DIR,
        layout.GARMENT_PROFILES_DIR,
        layout.PRICING_PLANS_DIR,
        layout.MOCKUP_TEMPLATES_DIR,
        layout.COMMON_MEDIA_DIR,
        layout.COMMON_COPY_DIR,
        layout.TEST_DESIGNS_DIR,
    } <= set(created)
    assert layout.DESIGNS_DIR not in created
    # `.cache/` is created on demand by whatever writes into it, and is the
    # one directory a user is invited to delete.
    assert layout.CACHE_DIR not in created
    assert {path.name for path in tmp_path.iterdir()} == {*created, layout.DESIGNS_DIR}
    assert all(list((tmp_path / name).iterdir()) == [] for name in created)

    assert logic.create_directories(tmp_path) == ()


# ---------------------------------------------------------------- shop.yaml


def test_what_is_not_known_is_omitted_rather_than_faked() -> None:
    """A placeholder id is worse than an absent one: it looks real enough to
    be published against in Phase 3."""
    nothing_known = replace(ANSWERS, preferred_print_provider=None)

    document = logic.shop_yaml_document(nothing_known, None)

    assert document == {
        "printify": {"shop_name": "My new store", "shop_id": 28819281},
        "etsy": {
            "currency": "NOK",
            "listing_defaults": {
                "who_made": "someone_else",
                "when_made": "made_to_order",
                "is_supply": False,
                "renewal": "manual",
            },
        },
    }


def test_merging_keeps_what_setup_did_not_ask_or_could_not_find() -> None:
    """Anything a later phase or a human added is theirs, and a wizard that
    drops it is a wizard nobody re-runs. ``None`` means "not found", not
    "delete it": an Etsy lookup that failed -- no credentials, a network
    problem -- must not clear what a previous run resolved."""
    names = {
        "shipping_profile": "NOK standard tee",
        "production_partner": "The Print Provider",
        "return_policy": {"accepts_returns": True, "accepts_exchanges": True},
    }
    existing = {
        "etsy": {"a_later_key": 1, "shop_id": 999, "shop_name": "Old", "listing_defaults": names},
        "something_later": {"a": 1},
    }

    document = logic.shop_yaml_document(ANSWERS, existing)

    etsy = document["etsy"]
    assert (etsy["a_later_key"], document["something_later"]) == (1, {"a": 1})
    assert (etsy["shop_id"], etsy["shop_name"]) == (999, "Old")
    assert names.items() <= etsy["listing_defaults"].items()


def test_an_answer_the_user_just_gave_wins_over_the_file() -> None:
    """The complement of the rule above, and the half that is easy to get
    backwards. `setup` protects what it never asked about; what it *did* ask
    about, the answer wins. Asking a question and then discarding the answer
    is worse than either -- the caller seeds the prompt with the current value,
    so pressing enter already means "leave it"."""
    existing = {"etsy": {"shop_id": 999, "currency": "USD"}}

    etsy = logic.shop_yaml_document(replace(ANSWERS, etsy_shop_id=12345678), existing)["etsy"]

    assert (etsy["shop_id"], etsy["currency"]) == (12345678, "NOK")


def test_the_rendered_file_says_where_it_and_the_credentials_come_from() -> None:
    """`shop.yaml` is the file people open looking for their tokens, and it is
    the one file in the workspace that must never hold them."""
    rendered = logic.render_shop_yaml(logic.shop_yaml_document(ANSWERS, None))

    assert rendered.startswith("#")
    assert "setup" in rendered.splitlines()[0]
    assert ".env" in rendered
    assert "auth" in rendered
    assert list(yaml.safe_load(rendered)) == ["printify", "etsy"]


def test_every_field_written_carries_a_comment() -> None:
    """The point of the comments is that a reader never meets a bare number.
    A field added later without one would go unnoticed, so the check walks
    every level the document actually has -- including `listing_defaults`,
    two deep."""
    answers = replace(
        ANSWERS,
        etsy_shop_name="TakeAHikeTees",
        etsy_shop_id=12345678,
        etsy_shipping_profile="NOK standard tee",
        etsy_production_partner="The Print Provider",
    )
    document = logic.shop_yaml_document(answers, None)
    lines = logic.render_shop_yaml(document).splitlines()

    def check(mapping: dict[str, Any], path: str) -> None:
        for field, value in mapping.items():
            index = next(i for i, line in enumerate(lines) if line.strip().startswith(f"{field}:"))
            assert lines[index - 1].strip().startswith("#"), f"{path}.{field} has no comment"
            if isinstance(value, dict):
                check(value, f"{path}.{field}")

    for section, fields in document.items():
        check(fields, section)
