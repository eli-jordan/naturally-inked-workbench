"""Workspace configuration and shop discovery, called directly.

What ``setup`` does that is not asking: seeding the packaged prompts, reading
and writing ``shop.yaml`` and the token behind it, and finding the shops a
workspace publishes to. No Typer, no prompt -- the Etsy side is a
:class:`FakeEtsyShopClient` (module-structure plan, PR 10). The wizard's
sequencing, defaults and cancellation are ``test_setup_command.py``'s.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest

from etsy_listings.core.application import shop_discovery, workspace_setup
from etsy_listings.core.clients.etsy.fakes import FakeEtsyShopClient
from etsy_listings.core.clients.etsy.models import ReturnPolicy
from etsy_listings.core.clients.etsy.models import Shop as EtsyShop
from etsy_listings.core.clients.etsy.shops import EtsyShopClient
from etsy_listings.core.clients.printify.models import Shop
from etsy_listings.core.config.secrets import (
    ETSY_KEYSTRING_VAR,
    ETSY_SHARED_SECRET_VAR,
    PRINTIFY_TOKEN_VAR,
)
from etsy_listings.core.workspace import layout

from tests.support.source_files import crlf, identity

ANSWERS = workspace_setup.SetupAnswers(
    printify_shop_id=28819281,
    printify_shop_name="TakeAHikeTees",
    preferred_print_provider=None,
    currency="NOK",
    **workspace_setup.POD_DEFAULTS,
)

CONNECTED = Shop(id=1, title="TakeAHikeTees", sales_channel="etsy")
DISCONNECTED = Shop(id=1, title="My new store", sales_channel="disconnected")
ETSY_SHOP = EtsyShop(shop_id=12345678, shop_name="TakeAHikeTees", currency_code="USD")


@pytest.fixture(autouse=True)
def _no_ambient_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in (PRINTIFY_TOKEN_VAR, ETSY_KEYSTRING_VAR, ETSY_SHARED_SECRET_VAR):
        monkeypatch.delenv(variable, raising=False)


# ------------------------------------------------------------------ shop.yaml


def test_an_invalid_shop_document_is_still_read_so_setup_can_repair_it(tmp_path: Path) -> None:
    (tmp_path / layout.SHOP_FILE).write_text("etsy: {currency: 12}\n", encoding="utf-8")

    assert workspace_setup.read_shop_document(tmp_path) == {"etsy": {"currency": 12}}


HAND_EDITED_SHOP = """# My shop. Notes below are mine.
printify:
  shop_name: TakeAHikeTees
  shop_id: 28819281   # from the Printify dashboard
etsy:
  shop_name: 'TakeAHikeTees'
  shop_id: 7
  currency: NOK
  listing_defaults:
    who_made: someone_else
    when_made: made_to_order
    is_supply: false
    renewal: manual   # I renew by hand
    materials: [cotton]
"""


def _rerun(root: Path, answers: workspace_setup.SetupAnswers) -> None:
    existing = workspace_setup.read_shop_document(root)
    workspace_setup.save_setup(root, printify_token="tok", answers=answers, existing=existing)


def test_rerunning_setup_changes_only_the_answers_that_differ(tmp_path: Path) -> None:
    """ADR-0055: the seller's comments, quotes, flow lists and CRLF stay, and
    with the same answers the file is not written at all."""
    path = tmp_path / layout.SHOP_FILE
    path.write_bytes(crlf(HAND_EDITED_SHOP).encode("utf-8"))
    before = identity(path)

    _rerun(tmp_path, ANSWERS)
    assert identity(path) == before

    _rerun(tmp_path, replace(ANSWERS, printify_shop_id=99, renewal="auto"))
    expected = HAND_EDITED_SHOP.replace("shop_id: 28819281", "shop_id: 99").replace(
        "renewal: manual", "renewal: auto"
    )
    assert path.read_bytes() == crlf(expected).encode("utf-8")


# ------------------------------------------------------------- shop discovery


def test_etsy_is_read_through_the_shop_client_given_once_an_app_key_is_stored(
    tmp_path: Path,
) -> None:
    """Setup builds no Etsy client of its own: the host's factory --
    ``connections``' in the CLI -- decides when the app key and bearer are
    resolved, for setup as for everything else. A stored app key gives access
    even before anyone signs in."""
    wired = FakeEtsyShopClient([])
    asked: list[Path] = []

    def shop_client(root: Path) -> EtsyShopClient:
        asked.append(root)
        return wired

    assert shop_discovery.etsy_access(tmp_path, shop_client) is None
    assert asked == []

    (tmp_path / layout.ENV_FILE).write_text(
        f"{ETSY_KEYSTRING_VAR}=k\n{ETSY_SHARED_SECRET_VAR}=s\n", encoding="utf-8"
    )
    access = shop_discovery.etsy_access(tmp_path, shop_client)

    assert access is not None
    assert access.client is wired
    assert access.user_id is None
    assert asked == [tmp_path]


@pytest.mark.parametrize(
    ("printify", "user_id", "route", "owners_asked"),
    [(CONNECTED, 99, "connected", []), (DISCONNECTED, 99, "owner", [99])],
)
def test_the_etsy_shop_is_the_connected_one_or_else_the_signed_in_owners(
    printify: Shop, user_id: int, route: Literal["connected", "owner"], owners_asked: list[int]
) -> None:
    client = FakeEtsyShopClient([ETSY_SHOP], owned=ETSY_SHOP)

    found = shop_discovery.find_etsy_shop(shop_discovery.EtsyAccess(client, user_id), printify)

    assert found == shop_discovery.FoundShop(ETSY_SHOP, route)
    assert client.owner_lookups == owners_asked


def test_with_no_route_left_the_shop_is_not_found() -> None:
    client = FakeEtsyShopClient(owned=ETSY_SHOP)

    found = shop_discovery.find_etsy_shop(shop_discovery.EtsyAccess(client, None), DISCONNECTED)

    assert found is None
    assert client.owner_lookups == []


def test_a_name_resolves_only_to_a_shop_of_exactly_that_name() -> None:
    """Etsy's shop search is built for buyers browsing, not for resolving an
    identifier. Taking the first row would point a workspace at a stranger's
    shop."""
    vintage = EtsyShop(shop_id=2, shop_name="TakeAHikeVintage")
    match = shop_discovery.exact_shop_match

    assert match([vintage, ETSY_SHOP], "takeahiketees") == ETSY_SHOP
    assert match([vintage], "TakeAHike") is None
    assert match([], "TakeAHike") is None

    client = FakeEtsyShopClient([ETSY_SHOP])
    assert shop_discovery.lookup_etsy_shop(client, "takeahiketees").exact == ETSY_SHOP
    unknown = shop_discovery.lookup_etsy_shop(client, "Nobody")
    assert (unknown.exact, unknown.candidates) == (None, ())


POLICY_A = ReturnPolicy(
    return_policy_id=1, accepts_returns=True, accepts_exchanges=False, return_deadline=30
)
POLICY_B = ReturnPolicy(
    return_policy_id=2, accepts_returns=False, accepts_exchanges=True, return_deadline=14
)


def test_return_policies_put_the_one_with_the_current_terms_first() -> None:
    client = FakeEtsyShopClient(policies=[POLICY_A, POLICY_B])
    current = shop_discovery.policy_terms(POLICY_B)
    assert current == {"accepts_returns": False, "accepts_exchanges": True, "within_days": 14}

    options = shop_discovery.return_policy_options(client, ETSY_SHOP, current)

    assert options.policies == (POLICY_B, POLICY_A)
    assert options.is_current(POLICY_B)
    assert not options.is_current(POLICY_A)


def test_the_etsy_shop_currency_wins_over_the_file_then_nok() -> None:
    assert shop_discovery.currency_default(ETSY_SHOP, {"currency": "EUR"}) == "USD"
    assert shop_discovery.currency_default(None, {"currency": "EUR"}) == "EUR"
    assert shop_discovery.currency_default(None, {}) == "NOK"
